# -*- coding: utf-8 -*-
"""订单好友 Agent（Custom 动作）

本地状态 config/orders_state.json（长期保留，拉黑不删条目）：
  {
    "friends": [
      { "uid": "123", "type": "8-1", "status": "held" },      # 已加、还占着
      { "uid": "456", "type": "6-1", "status": "released" }   # 已拉黑，记录仍在
    ]
  }

每人 status：
  held     → 还占着（加了未拉黑）
  released → 已拉黑（记录保留；该 type 可再接新单）

流程（独立任务「订单」）：
  订单_前置_添加订单群好友 → 未配置 UID/链接 → 跳过加好友，直接进 订单_加好友后衔接
  取下一单     → 面板填 UID 则直接登记；否则网站取 type 尚无 held 的单；没有 →「加好友完毕」
  加好友完毕   →「订单_加好友后衔接」→ 订单交付/订单库
  输入当前UID  → 输入最后一条 held 的 uid
  订单_后置_拉黑订单群好友 → 没有 held → 直接回首页
  取下一待删   → 第一条 held 绑 OCR；没有 held →「清理完毕退出」
  删除登记完成 → 该条改为 released（不删列表）

配置来源（优先级从高到低）：
  1. GUI 面板输入框（「订单」任务的 订单好友_好友ID，存实例配置 TaskItems[订单].option[].data）
  2. 节点 param.url
  3. config/orders_source.json 的 url

跳过（skip）：
  早退一律走 skip()：同一句原因同时进 task_steps.jsonl（result="skip"）、
  agent 日志（WARNING）与壳面板（warn: 行）；code 取自 SKIP_CODES，
  归档后可用 task_runs.stages[].result=="skip" 与正常阶段区分。
"""

import json
import logging
import re
import urllib.request
from pathlib import Path

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import diag

log = logging.getLogger("laa.order_fetch")

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "config" / "orders_state.json"
SOURCE_PATH = ROOT / "config" / "orders_source.json"

# GUI 面板里的任务名与输入项名（须与 interface.json 保持一致）
TASK_NAME = "订单"
OPT_FRIEND = "订单好友_好友ID"
UID_RE = re.compile(r"\d{4,20}")
URL_RE = re.compile(r"https?://")

# 跳过码白名单：一个码对应一个确定的早退点。只增不改名（P-147 靠它区分原因），
# 未登记的码直接 ValueError —— 拼错的码没有消费方，别让它静默进归档。
SKIP_CODES = frozenset(
    {
        "CHECK_NO_CONFIG",  # 订单_检查好友配置：面板 UID 与订单页链接都没配
        "CHECK_UID_DONE",  # 订单_检查好友配置：该 UID 已在 orders_state 里处理过
        "CHECK_SOURCE_NOT_READY",  # 订单_检查好友配置：订单源配置缺失/不可访问
        "BLACKLIST_NO_PENDING",  # 订单好友_拉黑检查：没有 held 好友，不用进拉黑流程
        "TAKE_NO_CONFIG",  # 取下一单：未配置好友 ID / 订单链接
        "TAKE_UID_DONE",  # 取下一单：面板 UID 已处理过
        "TAKE_FETCH_FAILED",  # 取下一单：订单页拉取失败
        "TAKE_NO_NEW_TYPE",  # 取下一单：没有可加的新订单类型
        "INPUT_NO_HELD",  # 输入当前UID：本地没有待添加的好友记录
        "DELETE_NO_PENDING",  # 取下一待删好友：没有 held 好友，清理结束
        "FINISH_NO_HELD",  # 删除登记完成：没有可登记的 held 记录
    }
)


# Android KEYCODE_* — MuMu/ADB 上 Ctrl+A 常无效或映射错误，改用退格清空。
KEYCODE_MOVE_END = 123
KEYCODE_DEL = 67
SEARCH_FIELD_CLEAR_DEL_COUNT = 16


def _clear_search_field(ctrl):
    """Clear the focused search box without Ctrl+A (unreliable on emulators)."""
    ctrl.post_click_key(KEYCODE_MOVE_END).wait()
    for _ in range(SEARCH_FIELD_CLEAR_DEL_COUNT):
        ctrl.post_click_key(KEYCODE_DEL).wait()


def _norm_friends(raw):
    """统一每条带 status；旧数据没有 status 的一律当 held。"""
    out = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("uid") or "").strip()
        typ = str(item.get("type") or "").strip()
        if not typ:
            continue
        st = item.get("status")
        if st not in ("held", "released"):
            st = "held"
        out.append({"uid": uid, "type": typ, "status": st})
    return out


def load_state():
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return {"friends": _norm_friends(data.get("friends"))}
    except Exception:
        return {"friends": []}


def save_state(state):
    """只写 friends；旧文件里的 phase 等多余字段不再保留。"""
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(
        json.dumps(
            {"friends": _norm_friends(state.get("friends"))},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def orders_url(param):
    url = str((param or {}).get("url") or "").strip()
    if url:
        return url
    try:
        return str(json.loads(SOURCE_PATH.read_text(encoding="utf-8")).get("url") or "").strip()
    except Exception:
        return ""


def _walk_options(items):
    for item in items or []:
        if not isinstance(item, dict):
            continue
        yield item
        yield from _walk_options(item.get("option") or item.get("sub_options"))


def panel_friend_input(task_name=TASK_NAME, option_name=OPT_FRIEND):
    """读实例配置里指定任务的输入框；未填/读不到返回空串。"""
    try:
        from chip_filter_flow import instance_config_path

        data = json.loads(instance_config_path().read_text(encoding="utf-8-sig"))
    except Exception:
        return ""
    item = next((i for i in data.get("TaskItems", []) if i.get("name") == task_name), None)
    if not item:
        return ""
    for option in _walk_options(item.get("option")):
        if option.get("name") != option_name:
            continue
        for value in (option.get("data") or {}).values():
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def order_config(param=None, task_name=TASK_NAME, option_name=OPT_FRIEND):
    """返回 ("uid", 纯数字) / ("url", 链接) / ("", "")。面板填写优先。"""
    raw = panel_friend_input(task_name, option_name)
    if raw:
        if UID_RE.fullmatch(raw):
            return "uid", raw
        if URL_RE.match(raw):
            return "url", raw
        log.warning(
            "[订单好友] 面板填写的「%s」既不是纯数字 UID 也不是 http 链接，按未配置处理。",
            raw,
        )
        return "", ""
    url = orders_url(param)
    return ("url", url) if url else ("", "")


def fetch_page(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; LAA-order-fetch/1.0)"},
    )
    return urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="replace")


def fetch_uid_type_list(url):
    """Return (parsed (uid, type) rows, note).

    note 只在「页面对了但读不到正文」时非空（内容警告页），其余情况是空串；
    调用方把它当跳过原因的 detail，面板/日志/归档三处看到的是同一句话。

    Raises only on network/HTTP failure. Content-warning / empty body returns []
    so callers can treat it as「没有可加的单」and continue to 基建.
    """
    html = fetch_page(url)
    note = ""
    if re.search(
        r"content warnings|Do you wish to continue\?",
        html,
        flags=re.I,
    ) and not re.search(r"\d{6,}\s*\|\s*\S+", html):
        note = (
            "订单页带内容警告（Content Warning），正文未展开，读不到 uid|类型；"
            "将跳过添加好友，继续基建。若要加好友，请去掉 rentry 警告或换可直读的订单页。"
        )
        log.warning("[订单好友] %s", note)
        return [], note

    m = re.search(r'<div class="entry-text"[\s\S]*?<p>([\s\S]*?)</p>', html)
    text = m.group(1) if m else html
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        uid, typ = [x.strip() for x in line.split("|", 1)]
        if uid.isdigit() and typ:
            rows.append((uid, typ))
    if not rows:
        for uid, typ in re.findall(r"(\d{6,})\s*\|\s*([^\s|<]+)", html):
            rows.append((uid, typ.strip()))
    return rows, note


def held_types(friends):
    return {f["type"] for f in friends if f.get("status") == "held"}


def held_friends(friends):
    return [f for f in friends if f.get("status") == "held" and f.get("uid")]


def tip(msg: str) -> None:
    """正常路径的用户可见提示：只落 agent 日志。

    §24：壳面板只认行首 info:/warn:/err: 前缀，logging 行匹配不上前缀，
    因此这类「正常路径」提示只做留痕；要用户看见的早退/跳过原因必须走 skip()。
    """
    log.info("[订单好友] %s", msg)


def skip(context, argv, code, reason, detail="", go_next=None):
    """记录一次「跳过」：结构化 stage + 文件日志 + 面板 warn 三处同时产出。

    ① 结构化 stage（result="skip"）落 logs/task_steps.jsonl，由 log_archive
       收进 task_runs.stages[]（不新建 report.json，订单任务没有 report 生产方）；
    ② log.warning 进 logs/agent-*.log，带 code 便于按原因聚合；
    ③ 面板通知出一行 warn:（唯一能上壳面板的通道，§24）。

    code 必须在 SKIP_CODES 白名单内：拼错的码没有消费方，抛 ValueError 拦住。
    go_next 非空时按给定目标改道并返回 True；不给 go_next 只留痕、返回 False，
    调用方不得直接 return 它的返回值。
    """
    if code not in SKIP_CODES:
        raise ValueError("未登记的跳过码 %r，必须在 SKIP_CODES 白名单内" % (code,))
    text = reason if not detail else "%s（%s）" % (reason, detail)
    diag.stage("订单好友·SKIP_" + code, text, result="skip")
    log.warning("[订单好友][%s] %s", code, text)
    diag.notify("订单好友 跳过（%s）：%s" % (code, text))
    if not go_next:
        return False
    context.override_next(argv.node_name, go_next)
    return True


def order_source_ready():
    """Only require config file + url. Empty/unreadable order pages still allow 基建."""
    if not SOURCE_PATH.is_file():
        return (
            False,
            "缺少订单源配置文件 config/orders_source.json。"
            "请复制 config/orders_source.example.json 为 orders_source.json，并填写订单页 url。",
        )
    url = orders_url({})
    if not url:
        return (
            False,
            "config/orders_source.json 里没有有效的 url 字段，无法使用「添加订单群好友」。",
        )
    try:
        fetch_page(url)
    except Exception as e:
        return False, f"无法访问订单页（{e}）。url={url}"
    return True, url


@AgentServer.custom_action("订单_检查好友配置")
class OrderGroupCheckConfig(CustomAction):
    """订单任务加好友前置：填了 UID 就只加这一位；否则用订单页链接；都没配则跳过加好友继续交付。"""

    def run(self, context, argv):
        mode, value = order_config()
        if not mode:
            return skip(
                context,
                argv,
                "CHECK_NO_CONFIG",
                "订单：未配置好友 UID / 订单页链接，跳过加好友，继续订单交付。",
                go_next=["订单_加好友后衔接"],
            )
        if mode == "uid":
            state = load_state()
            if any(f.get("uid") == value for f in state["friends"]):
                return skip(
                    context,
                    argv,
                    "CHECK_UID_DONE",
                    "订单：UID %s 已处理过，跳过加好友，继续订单交付。" % (value,),
                    go_next=["订单_加好友后衔接"],
                )
            tip(f"订单：使用面板 UID {value}，只添加这一位。")
            return True
        ok, detail = order_source_ready()
        if not ok:
            return skip(
                context,
                argv,
                "CHECK_SOURCE_NOT_READY",
                "订单·添加订单群好友失败：%s" % (detail,),
                detail="跳过加好友，继续订单交付；修好配置后重新勾选再试。",
                go_next=["订单_加好友后衔接"],
            )
        tip(f"订单：使用订单页链接 {detail}，开始加好友。")
        return True


@AgentServer.custom_action("订单好友_拉黑检查")
class OrderFriendBlacklistCheck(CustomAction):
    """加好友结束后进入拉黑阶段；没有待拉黑的人就直接回首页。"""

    def run(self, context, argv):
        pending = held_friends(load_state()["friends"])
        if not pending:
            return skip(
                context,
                argv,
                "BLACKLIST_NO_PENDING",
                "订单好友：没有需要拉黑的好友，跳过拉黑。",
                go_next=["子任务_进入首页"],
            )
        tip(f"订单好友：开始拉黑，剩余 {len(pending)} 人。")
        return True


@AgentServer.custom_action("取下一单")
class TakeNextOrder(CustomAction):
    def run(self, context, argv):
        try:
            param = json.loads(argv.custom_action_param or "{}")
        except json.JSONDecodeError:
            param = {}

        mode, value = order_config(param)
        if not mode:
            return skip(
                context,
                argv,
                "TAKE_NO_CONFIG",
                "订单好友：未配置好友 ID / 订单链接，跳过添加。",
                go_next=["加好友完毕"],
            )

        state = load_state()
        friends = state["friends"]

        if mode == "uid":
            if any(f.get("uid") == value for f in friends):
                return skip(
                    context,
                    argv,
                    "TAKE_UID_DONE",
                    "订单好友：UID %s 已处理过，跳过添加。" % (value,),
                    go_next=["加好友完毕"],
                )
            friends.append({"uid": value, "type": "manual", "status": "held"})
            state["friends"] = friends
            save_state(state)
            tip(f"订单好友：已登记面板 UID {value}，准备搜索添加。")
            return True

        used = held_types(friends)
        # 只打数量：friends 全表含 UID，不允许整表进日志。
        log.debug("[取下一单] friends=%d held_types=%s", len(friends), sorted(used))

        try:
            orders, note = fetch_uid_type_list(value)
        except Exception as e:
            save_state(state)
            return skip(
                context,
                argv,
                "TAKE_FETCH_FAILED",
                "订单好友：拉取订单页失败（%s），跳过添加。" % (e,),
                go_next=["加好友完毕"],
            )
        log.debug("[取下一单] orders=%d", len(orders))

        pick = next(((u, t) for u, t in orders if t not in used), None)
        if not pick:
            save_state(state)
            return skip(
                context,
                argv,
                "TAKE_NO_NEW_TYPE",
                "订单好友：当前没有可加的新订单类型，跳过添加。",
                detail=note,
                go_next=["加好友完毕"],
            )

        uid, typ = pick
        friends.append({"uid": uid, "type": typ, "status": "held"})
        state["friends"] = friends
        save_state(state)
        tip(f"订单好友：已取到 {uid}|{typ}，准备搜索添加。")
        return True


@AgentServer.custom_action("输入当前UID")
class InputCurrentUid(CustomAction):
    def run(self, context, argv):
        held = held_friends(load_state()["friends"])
        if not held:
            return skip(
                context,
                argv,
                "INPUT_NO_HELD",
                "订单好友：本地没有待添加的好友记录，跳过添加。",
                go_next=["加好友完毕"],
            )
        uid = str(held[-1]["uid"])

        ctrl = context.tasker.controller
        _clear_search_field(ctrl)

        tip(f"订单好友：正在输入 UID {uid}")
        ctrl.post_input_text(uid).wait()
        return True


@AgentServer.custom_action("取下一待删好友")
class TakeNextFriendToDelete(CustomAction):
    def run(self, context, argv):
        state = load_state()
        pending = held_friends(state["friends"])

        if not pending:
            save_state(state)
            return skip(
                context,
                argv,
                "DELETE_NO_PENDING",
                "拉黑订单群好友：没有需要拉黑的 held 好友，清理结束。",
                go_next=["清理完毕退出"],
            )

        target = pending[0]
        uid = target["uid"]
        save_state(state)
        context.override_pipeline(
            {
                "找到指定好友了": {
                    "recognition": {"type": "OCR", "param": {"expected": [uid]}},
                }
            }
        )
        tip(
            f"拉黑订单群好友：开始处理 {uid}|{target.get('type')} "
            f"（剩余 held {len(pending)} 人）"
        )
        return True


@AgentServer.custom_action("删除登记完成")
class FinishDeleteClaim(CustomAction):
    """拉黑成功：把第一条 held 标成 released，条目保留。"""

    def run(self, context, argv):
        state = load_state()
        friends = state["friends"]
        for f in friends:
            if f.get("status") == "held" and f.get("uid"):
                f["status"] = "released"
                tip(
                    f"拉黑订单群好友：{f['uid']}|{f.get('type')} 已登记为 released"
                    f"（仍 held={len(held_friends(friends))}）"
                )
                break
        else:
            skip(
                context,
                argv,
                "FINISH_NO_HELD",
                "拉黑订单群好友：没有可登记的 held 记录（可能已被清理）。",
            )

        state["friends"] = friends
        save_state(state)
        remaining = len(held_friends(friends))
        log.debug("[删除登记完成] 仍 held=%d", remaining)
        return True
