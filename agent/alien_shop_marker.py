# -*- coding: utf-8 -*-
"""异星灰域购买的「本周已完成」标记。

需求（用户确认）：
  1. 「买不起」不算完成 —— 货币本周累积，周一买不起周三可能就买得起
  2. 「全部完成」以【勾选的商品】为准
  3. 周一 03:00 为界；识别到上周的标记就清空并正常执行

组成：
  alien_shop_week_done —— 自定义识别。本周勾选项已全部完成 -> 命中 -> 父节点直接跳"完成"
  alien_shop_mark      —— 自定义动作。购买成功 / 售罄 时把商品记入本周
  alien_shop_reset     —— 自定义动作。手动清空标记（调试用）

2026-11-24 P-191：翻页改由 alien_shop_dispatch 在代码里决定方向与次数，
原先的 alien_shop_has_missing / alien_shop_has_actionable_missing 两个翻页闸门
连同页面签名停滞判定一并删除（签名只比文字集合、受 OCR 抖动影响，实机停在最左端
仍连续右滑 4 次）。

注意：MCC 调 agent 时 print 不进 MFA 日志，所以日志落文件（与 alien_shop.py 一致）。
"""

import hashlib
import json
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import diag

_ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = _ROOT / "logs" / "alien_shop_week.log"

# 状态标记类识别（本周已完成 / 是否还有未确定项）没有真实目标框。
# MaaFW 里 box=None 会被当作「未命中」，所以不能回 None；也绝不回 (0,0,0,0)
# （否则一旦被误接到 Click 就点左上角）。这里回异星灰域页底部空白栏
# （刷新剩余时间右侧、? 按钮左侧）的中性小框：调用方必须是
# DoNothing / 只用它的命中与否，禁止用它的框做点击。
STATE_BOX = (561, 689, 2, 2)

_PENDING_PURCHASES = {}

# 「数据协议」是唯一的分档商品：两档同名、只能靠单价区分。
# 无限池单价 30（无「剩余」）、有限池单价 10（带「剩余」）——2026-11-24 P-169 取证帧
# 里同屏出现「数据协议 剩余20 =10」与「数据协议 剩余20 =30」，故两档都必须可买。
DATA_PROTOCOL = "数据协议"
DATA_PROTOCOL_TIERS = (10, 30)
TIERED_ITEMS = {DATA_PROTOCOL: DATA_PROTOCOL_TIERS}

# interface「异星灰域_购买物品选择」的 case 顺序（与 pipeline 节点一一对应）。
# 分档商品按档位拆成独立 case：勾 10 档不会连带标记 30 档完成。
ALL_ITEMS = [
    "传说星尘券", "构建蓝图", "赤狼星源", "破碎程式x50", "稀有礼物箱",
    "家具币x10", "装饰券x5", "总队长星源", "罕见星尘券x20", "高纯硅化剂",
    "进化之息", "数据协议（10）", "数据协议（30）",
]

# case 名 -> (商品真名, 档位单价)；非分档商品的档位为 None
CASE_TIERS = {
    "数据协议（10）": (DATA_PROTOCOL, 10),
    "数据协议（30）": (DATA_PROTOCOL, 30),
}

# case 名 -> pipeline 节点后缀（10 档沿用原节点名，30 档加 _30）
CASE_NODE_SUFFIX = {
    "数据协议（10）": "数据协议",
    "数据协议（30）": "数据协议_30",
}

OPTION_CASES = ALL_ITEMS


def case_tier(case_name):
    """case 名 -> (商品真名, 档位单价)；非分档商品档位为 None。"""
    return CASE_TIERS.get(str(case_name), (str(case_name), None))


def node_suffix(case_name):
    """case 名 -> pipeline 节点后缀（interface 的 pipeline_override 靠它对上节点）。"""
    return CASE_NODE_SUFFIX.get(str(case_name), str(case_name))


def valid_tier(value):
    """档位参数 -> int；非法（缺省/非 10、30）返回 None（调用方必须 fail-closed）。"""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number in DATA_PROTOCOL_TIERS else None


def done_key(item, price=None):
    """本周完成项的键：分档商品「名@档位」，其它商品沿用名字（旧存档格式）。"""
    if item in TIERED_ITEMS:
        return "%s@%s" % (item, int(price))
    return str(item)


def parse_done_key(key):
    """完成键 -> (商品真名, 档位)。旧存档只存名字：分档商品视为 10 档（P-169 迁移）。"""
    name, _, tier = str(key).partition("@")
    if name not in TIERED_ITEMS:
        return name, None
    if tier:
        parsed = valid_tier(tier)
        if parsed is not None:
            return name, parsed
    return name, TIERED_ITEMS[name][0]


ITEM_NAMES = tuple(dict.fromkeys(case_tier(case)[0] for case in ALL_ITEMS))


def log(message):
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message))
    except Exception:
        pass


def current_week(now=None):
    """ISO 周标识，形如 2026-W38（周一 03:00 为界）。"""
    if now is None:
        now = datetime.now()
    shifted = (now - timedelta(hours=3)).date()
    iso = shifted.isocalendar()
    return "%04d-W%02d" % (iso[0], iso[1])


def this_monday(now=None):
    if now is None:
        now = datetime.now()
    shifted = (now - timedelta(hours=3)).date()
    return shifted - timedelta(days=shifted.weekday())


def instance_config_path():
    """返回当前 MFA 实例配置，避免从多个配置中误取第一个启用项。"""
    configured = (
        os.environ.get("MAA_INSTANCE_CONFIG", "").strip()
        or os.environ.get("MFA_INSTANCE_CONFIG_PATH", "").strip()
    )
    instance_id = os.environ.get("MFA_INSTANCE_ID", "").strip()
    candidates = [
        Path(configured) if configured else None,
        _ROOT / "config" / "instances" / (instance_id + ".json") if instance_id else None,
        _ROOT / "config" / "instances" / "default.json",
    ]
    for path in candidates:
        if path and path.is_file():
            return path
    files = sorted((_ROOT / "config" / "instances").glob("*.json"))
    return files[0] if len(files) == 1 else None


def _load_instance():
    path = instance_config_path()
    if not path:
        return None, {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return path, data if isinstance(data, dict) else {}
    except Exception as exc:
        log("读取当前实例配置失败：%s" % exc)
        return path, {}


def marker_scope():
    """配置文件、资源服和模拟器实例共同构成周标记作用域。"""
    path, cfg = _load_instance()
    device = cfg.get("AdbDevice") or {}
    parts = [
        str(path.resolve()) if path else "unknown-config",
        str(cfg.get("Resource") or "unknown-resource"),
        str(device.get("AdbSerial") or device.get("Name") or "unknown-device"),
    ]
    return "|".join(parts)


def marker_file():
    digest = hashlib.sha256(marker_scope().encode("utf-8")).hexdigest()[:12]
    return _ROOT / "config" / ("alien_shop_week_%s.json" % digest)


def migrate_done(entries):
    """把 done 列表归一化成 (item, price) 键；旧的纯名字视为 10 档（P-169 迁移）。"""
    if not isinstance(entries, list):
        return []
    return list(dict.fromkeys(done_key(*parse_done_key(entry)) for entry in entries))


def load_marker():
    path = marker_file()
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if "done" in data:
                    data["done"] = migrate_done(data.get("done"))
                return data
    except Exception as exc:
        log("标记读取失败（按未完成处理）：%s" % exc)
    return {}


def save_marker(data):
    path = marker_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        payload["scope"] = marker_scope()
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        temporary.replace(path)
        return True
    except Exception as exc:
        log("标记写入失败：%s" % exc)
        return False


def selected_items():
    """读实例配置里「异星灰域_购买物品选择」勾选的商品名。

    该选项是 checkbox 多选，值存在 selected_cases（case 名字列表）里，形如：
        {"name": "异星灰域_购买物品选择", "index": 0,
         "selected_cases": ["传说星尘券", "构建蓝图", "数据协议（10）"]}
    分档商品（数据协议）的 case 名带档位，「（10）」与「（30）」互不连带。
    注意：没有 selected_cases 键时按【全部商品】保守判定；
          有该键但为空列表，表示用户一件都没勾 -> 返回空列表（无事可做）。
    """
    try:
        _, cfg = _load_instance()
        for task in cfg.get("TaskItems", []) or []:
            if task.get("entry") != "异星灰域购买":
                continue
            for option in task.get("option", []) or []:
                if option.get("name") != "异星灰域_购买物品选择":
                    continue
                if "selected_cases" in option:
                    raw = option.get("selected_cases") or []
                    picked = [c for c in raw if c in ALL_ITEMS]
                    log("勾选项（selected_cases %d 项）：%s"
                        % (len(picked), "、".join(picked) or "（空）"))
                    return picked
                log("选项里没有 selected_cases 键，按全部商品判定")
                return list(ALL_ITEMS)
    except Exception as exc:
        log("读取勾选项失败（按全部商品判定）：%s" % exc)
    return list(ALL_ITEMS)


def actionable_missing(argv):
    """本周尚未完成、且本次运行没有因余额不足而暂缓的【case】（分档商品带档位）。"""
    marker = load_marker()
    done = set(marker.get("done") or []) if marker.get("week") == current_week() else set()
    try:
        from alien_shop import deferred_items
        deferred = deferred_items(_task_id(argv))
    except Exception:
        deferred = set()
    missing = []
    for case in selected_items():
        item, price = case_tier(case)
        if done_key(item, price) in done or item in deferred:
            continue
        missing.append(case)
    return missing


@AgentServer.custom_recognition("alien_shop_week_done")
class AlienShopWeekDone(CustomRecognition):
    """本周（周一为界）勾选的商品是否已全部完成。

    命中 -> 说明本周无事可做，父节点直接跳「异星灰域购买_完成」。
    未命中 -> 顺带把过周的标记清掉，让后续正常执行。
    """

    def analyze(self, context, argv):
        week = current_week()
        marker = load_marker()

        if marker.get("week") != week:
            if marker:
                log("标记属于 %s，本周是 %s —— 清空并重新执行" % (marker.get("week"), week))
            save_marker({"week": week, "done": []})
            return None

        items = selected_items()
        done = set(marker.get("done") or [])
        missing = [i for i in items if done_key(*case_tier(i)) not in done]

        if not missing:
            log("本周（%s）勾选项已全部完成 -> 跳过任务：%s" % (week, "、".join(items)))
            return CustomRecognition.AnalyzeResult(
                box=STATE_BOX, detail={"week": week, "items": items, "skipped": True}
            )

        log("本周（%s）还差 %d 件：%s" % (week, len(missing), "、".join(missing)))
        return None


@AgentServer.custom_action("alien_shop_mark")
class AlienShopMark(CustomAction):
    """购买成功 / 售罄时调用：把商品记入本周。

    custom_action_param = {"item": "商品名", "price": "10"}；分档商品（数据协议）
    必须带档位，缺档位/档位非 10、30 一律不落标记（fail-closed，不猜档位）。
    """

    def run(self, context, argv) -> bool:
        item = None
        price = None
        try:
            param = json.loads(getattr(argv, "custom_action_param", "") or "{}")
            item = param.get("item") or param.get("name")
            price = param.get("price")
        except Exception:
            item = None

        if item not in ITEM_NAMES:
            log("标记参数无效：%r" % (item,))
            return False

        if item in TIERED_ITEMS:
            tier = valid_tier(price)
            if tier is None:
                log("标记参数缺少有效档位：%s price=%r -> 拒绝标记（fail-closed）" % (item, price))
                diag.notify("异星灰域：%s 标记缺档位/档位非法（price=%r），跳过标记" % (item, price),
                            "warn")
                return False
            return mark_item(item, tier)

        return mark_item(item)


def mark_item(item, price=None):
    """把 (商品, 档位) 记入本周。分档商品缺档位直接拒绝，不落任何标记。"""
    if item not in ITEM_NAMES:
        log("标记参数无效：%r" % (item,))
        return False
    if item in TIERED_ITEMS and valid_tier(price) is None:
        log("标记缺少有效档位：%s price=%r -> 拒绝标记（fail-closed）" % (item, price))
        return False
    key = done_key(item, price)
    week = current_week()
    marker = load_marker()
    if marker.get("week") != week:
        marker = {"week": week, "done": []}
    done = marker.setdefault("done", [])
    if key not in done:
        done.append(key)
        if not save_marker(marker):
            return False
    selected = {done_key(*case_tier(case)) for case in selected_items()}
    selected_done = len(selected.intersection(done))
    log("已标记完成：%s（本周勾选项 %d/%d）" % (key, selected_done, len(selected)))
    return True


def _task_id(argv):
    return int(getattr(getattr(argv, "task_detail", None), "task_id", 0) or 0)


def remember_pending_purchase(task_id, item, price=None):
    if item not in ITEM_NAMES:
        return
    if item in TIERED_ITEMS and valid_tier(price) is None:
        log("待购买商品缺少有效档位：%s price=%r -> 不记忆（fail-closed）" % (item, price))
        return
    _PENDING_PURCHASES[int(task_id or 0)] = {
        "item": item,
        "price": valid_tier(price) if item in TIERED_ITEMS else None,
        "ts": time.time(),
    }
    log("已识别待购买商品，等待购买成功弹窗确认：%s%s"
        % (item, ("@%s" % price) if item in TIERED_ITEMS else ""))


@AgentServer.custom_action("alien_shop_confirm_purchase")
class AlienShopConfirmPurchase(CustomAction):
    """关闭「获得物品」奖励弹窗并清理待确认记录（不在此提前落周标记，由下一轮货架售罄判定）。"""

    def run(self, context, argv) -> bool:
        task_id = _task_id(argv)
        pending = _PENDING_PURCHASES.get(task_id) or {}
        item = pending.get("item")
        if item not in ITEM_NAMES:
            log("识别到购买成功弹窗，但当前任务没有待确认商品；交给通用弹窗处理")
            return False
        try:
            x, y, w, h = argv.box
            context.tasker.controller.post_click(int(x + w / 2), int(y + h / 2)).wait()
        except Exception as exc:
            log("购买成功后关闭获得物品弹窗失败：%s" % exc)
            return False
        _PENDING_PURCHASES.pop(task_id, None)
        log("购买成功弹窗已关闭：%s%s（是否售罄由下一轮货架扫描判定）"
            % (item, ("@%s" % pending.get("price")) if item in TIERED_ITEMS else ""))
        return True


@AgentServer.custom_action("alien_shop_reset")
class AlienShopReset(CustomAction):
    """清空本周标记（调试 / 需要重跑时用）。"""

    def run(self, context, argv) -> bool:
        save_marker({"week": current_week(), "done": []})
        log("标记已手动清空")
        return True
