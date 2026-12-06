# -*- coding: utf-8 -*-
"""异星灰域购买分派：一次整屏 OCR 决定「点哪张卡 / 滑哪边 / 收工」。

P-191（2026-11-24 用户 m05762 批准根治）之前，分派是 pipeline 里的一条 43 项 next：
每件商品各有三个识别节点（买不起 / 售罄跳过 / 购买），一轮 13 个勾选项要跑
26 次整屏 OCR（每次 2–3 s，实机 66 s 一轮）；全部买不起时还要靠来回横滑把
5 次预算耗光（约 5 分钟）才收工，滑哪边完全由静态节点顺序决定。

现在把「逐项分派」搬进一个自定义动作：本地解析全部勾选项 -> 有可买的直接点卡
（余下交给既有的 数量最大 / 点购买 / 获得物品链路）；没有可买的就在动作内部
自己决定横滑方向并重扫（先左后右，各限 MAX_SWIPES_PER_DIRECTION 次，每滑一次
在本动作内重扫一轮，两边都到底 -> 收工），不再回 pipeline 空转一轮。

判据一律是屏幕上的真识别结果（名字 + 单价 / 售罄 / 剩余），没有盲点、没有兜底延时：
  * 单价 <= 余额 才点（P-190 方案②：余量合计超不超余额交给游戏弹窗兜底）；
  * 单价 > 余额 -> 本轮暂缓该商品，继续看后面几件；
  * 余额读不到 -> 一件都不点，收工并显式失败（fail-safe，绝不盲买）；
  * 名字在屏幕上但价格读不出 / 状态不明 -> 按「没出现」处理，交给翻页找；
  * 待买项连单件都买不起 -> 不为它翻页（否则会把横滑预算空滑光）。

动作恒返回 True，本轮做到哪一步记在 _OUTCOME（clicked / done / error），
由 pipeline 的三个阳性判据节点（alien_shop_dispatch_state / alien_shop_dispatch_error）分流。
不用返回值 False 表示「收工」：MAAFW 会把自定义动作返回 False 记成节点 Failed 并沿父链
传播，实机 22:22 就出现过「买成功、标记也写了，整轮却报失败」。
"""

import json
import time

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import alien_shop
import alien_shop_marker as marker

# 翻页手势（1280 基准，与旧 pipeline 的 Swipe 参数一致）：
# 左滑看后续页 begin(1070,290) -> end(220,290)；右滑回上一页反向。
SWIPE_DURATION = 500
SWIPE_LEFT = ((1070, 290), (220, 290))
SWIPE_RIGHT = ((220, 290), (1070, 290))
MAX_SWIPES_PER_DIRECTION = 2
SWIPE_SETTLE = 0.9
CLICK_SETTLE = 0.8
# 一次分派内部最多走几轮「OCR -> 判 -> 滑」：4 次滑屏的上限都花掉也用不到 6 轮；
# 给个硬上限只是防呆，正常收工远早于它（每轮 2–3 s 的整屏 OCR）。
MAX_STEPS = 8

_SWIPE_STATE = {}
_OUTCOME = {}


def log(message):
    alien_shop.log("[" + "分派" + "] " + message)


def _task_id(argv):
    return alien_shop._task_id(argv)


def _param(raw):
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _finish(task_id, outcome):
    """记下本轮结局并返回 True（动作不靠返回值表达成败，见模块 docstring）。"""
    _OUTCOME[task_id] = outcome
    if outcome != "clicked":
        reset_state(task_id)
    return True


def price_of_case(case):
    """case 名 -> 单价（分档商品取档位）；无价返回 None（调用方 fail-closed）。"""
    item, tier = marker.case_tier(case)
    return alien_shop.price_of(item, tier)


def scan_round(results, cases):
    """纯函数：解析「本轮屏幕上每件勾选商品的处境」。

    返回 {
      "buyable": [{"case","item","tier","price","box","remain"}...],
      "soldout": [(item, tier)...],   # 名字在、价格位置是「售罄」或剩余 0
      "missing": [case...],           # 本轮屏幕上没认到（可能在前/后一页）
      "unknown_price": [case...],     # 档位缺失等 -> 无价可用，跳过
    }
    """
    buyable, soldout, missing, unknown = [], [], [], []
    for case in cases:
        item, tier = marker.case_tier(case)
        price = alien_shop.price_of(item, tier)
        if price is None:
            log("⛔ %s 没有可用的单价（档位缺失/非法）-> 跳过（fail-closed）" % case)
            unknown.append(case)
            continue
        card = alien_shop._find_card(results, item, str(price))
        if card is None:
            state, _box = alien_shop._row_state(results, item, str(price))
            if state is True:
                soldout.append((item, tier))
            else:
                missing.append(case)
            continue
        box, remain, unit = card
        if remain == 0:
            soldout.append((item, tier))
            continue
        buyable.append({"case": case, "item": item, "tier": tier,
                        "price": unit, "box": box, "remain": remain})
    return {"buyable": buyable, "soldout": soldout, "missing": missing,
            "unknown_price": unknown}


def _state(task_id):
    state = _SWIPE_STATE.get(task_id)
    if state is None:
        state = {"swipes": {"left": 0, "right": 0}, "last_dir": None,
                 "last_sig": None, "stalled": set()}
        _SWIPE_STATE[task_id] = state
    return state


def reset_state(task_id=None):
    if task_id is None:
        _SWIPE_STATE.clear()
        return
    _SWIPE_STATE.pop(int(task_id or 0), None)


def page_signature(results):
    """当前商品区的页面签名（归一化文本集合，不含位置）。

    只用来发现「滑了一屏但画面没变 = 已经到底」；方向本身由预算与停滞判定决定，
    不靠滑后比对翻页方向（旧实现 page_signature 只比文字集合、受 OCR 抖动影响，
    实机出现了停在最左端还连续右滑 4 次）。
    """
    texts = set()
    for r in results:
        text = alien_shop._text_of(r)
        if text:
            texts.add(alien_shop._norm_name(text))
    return tuple(sorted(texts))


def _note_progress(state, sig):
    """上一轮滑过一屏后画面没变 -> 该方向判到底，不再重复滑。"""
    last_dir = state.get("last_dir")
    if last_dir and state.get("last_sig") == sig:
        state["stalled"].add(last_dir)
        log("%s 之后画面没有变化 -> 该方向已到底" % last_dir)
    state["last_dir"] = None
    state["last_sig"] = sig


def pick_direction(state):
    """还要翻页时选方向：先左（后续页）后右（回上一页），各限次数、各判停滞。"""
    for direction in ("left", "right"):
        if state["swipes"][direction] >= MAX_SWIPES_PER_DIRECTION:
            continue
        if direction in state["stalled"]:
            continue
        return direction
    return None


def _pick_buyable(rows, tokens, argv):
    """从可买候选里挑第一件「单价 <= 余额」的；买不起的记入暂缓集合。"""
    for row in rows:
        if row["price"] <= tokens:
            return row
        log("%s 单价 %d > 代币 %d -> 本轮暂缓（连一件都买不起）"
            % (row["item"], row["price"], tokens))
        alien_shop._defer_item(argv, row["item"])
    return None


@AgentServer.custom_action("alien_shop_dispatch")
class AlienShopDispatch(CustomAction):
    """异星灰域购买分派：一次 OCR 决定点哪张卡 / 滑哪边 / 收工。

    恒返回 True；本轮结局记在 _OUTCOME：
      * "clicked" -> 刚点了一张卡（pipeline 走 分派已点击 -> 数量最大/点购买）；
      * "done"    -> 没有可买的了（走 分派完成 -> 本周已完成 / 购买完成）；
      * "error"   -> 代币读不到 / 点击或滑屏失败（走 分派出错 -> 显式失败）。
    不从返回值表达成败，避免「动作成功收工」被 MAAFW 记成节点 Failed。
    """

    def run(self, context, argv) -> bool:
        task_id = _task_id(argv)
        state = _state(task_id)
        cases = marker.actionable_missing(argv)
        if not cases:
            log("勾选项本周已全部完成（或一件都没勾）-> 收工")
            return _finish(task_id, "done")

        for step in range(1, MAX_STEPS + 1):
            cases = marker.actionable_missing(argv)
            if not cases:
                log("勾选项本周已全部完成（或一件都没勾）-> 收工")
                return _finish(task_id, "done")

            results = alien_shop._ocr(context, argv, alien_shop.DEFAULT_ROI)
            sig = page_signature(results)
            _note_progress(state, sig)
            scan = scan_round(results, cases)
            log("第 %d 轮：OCR %d 条；待买 %d 件（%s）；可买 %d / 售罄 %d / 未出现 %d；"
                "已滑 左%d/右%d"
                % (step, len(results), len(cases), "、".join(cases),
                   len(scan["buyable"]), len(scan["soldout"]),
                   len(scan["missing"]), state["swipes"]["left"],
                   state["swipes"]["right"]))

            for item, tier in scan["soldout"]:
                log("%s%s 已售罄 -> 记入本周完成"
                    % (item, "" if tier is None else "@%s 档" % tier))
                marker.mark_item(item, tier)

            tokens = None
            if scan["buyable"] or scan["missing"]:
                tokens = alien_shop.read_tokens(context, argv)

            if scan["buyable"]:
                if tokens is None:
                    log("⛔ 屏幕上有可买商品，但代币读不到 -> 一件都不点（fail-safe）")
                    return _finish(task_id, "error")
                pick = _pick_buyable(scan["buyable"], tokens, argv)
                if pick is not None:
                    clicked = self._buy(context, argv, state, pick)
                    return _finish(task_id, "clicked" if clicked else "error")

            pending = self._affordable_missing(scan["missing"], tokens, argv)
            if pending:
                direction = pick_direction(state)
                if direction is not None:
                    if not self._swipe(context, state, direction, sig):
                        return _finish(task_id, "error")
                    continue
                log("未确定的 %s 已把左右都滑到底仍未出现 -> 收工"
                    % "、".join(pending))
            else:
                log("屏幕上勾选项都已处理（本周完成 / 售罄 / 连单件都买不起）-> 收工")
            return _finish(task_id, "done")

        log("分派到达硬上限 %d 轮，收工（避免无进展空转）" % MAX_STEPS)
        return _finish(task_id, "done")

    def _affordable_missing(self, missing, tokens, argv):
        """未出现的待买项里剔掉「连单件都买不起」的：为它们翻页纯属空滑。

        代币读不到时不做剔除（无法判断），仍按预算翻页；剔除后为空即收工。
        """
        pending = []
        for case in missing:
            item, tier = marker.case_tier(case)
            price = alien_shop.price_of(item, tier)
            if tokens is not None and price is not None and price > tokens:
                log("%s 单价 %d > 代币 %d -> 本轮暂缓（为它翻页也买不起，不再空滑）"
                    % (case, price, tokens))
                alien_shop._defer_item(argv, item)
                continue
            pending.append(case)
        return pending

    def _buy(self, context, argv, state, row):
        x, y, w, h = row["box"]
        cx, cy = int(x + w / 2.0), int(y + h / 2.0)
        try:
            context.tasker.controller.post_click(cx, cy).wait()
        except Exception as exc:
            log("⛔ 点击 %s 失败：%s" % (row["item"], exc))
            return False
        time.sleep(CLICK_SETTLE)
        marker.remember_pending_purchase(_task_id(argv), row["item"], row["tier"])
        state.update({"swipes": {"left": 0, "right": 0}, "stalled": set(),
                      "last_dir": None, "last_sig": None})
        log("点击 %s%s（单价 %d，剩余 %r）-> 交给 数量最大/点购买/获得物品 链"
            % (row["item"], "" if row["tier"] is None else "@%s 档" % row["tier"],
               row["price"], row["remain"]))
        return True

    def _swipe(self, context, state, direction, sig):
        (x1, y1), (x2, y2) = SWIPE_LEFT if direction == "left" else SWIPE_RIGHT
        try:
            context.tasker.controller.post_swipe(x1, y1, x2, y2, SWIPE_DURATION).wait()
        except Exception as exc:
            log("⛔ %s 滑屏失败：%s" % (direction, exc))
            state["stalled"].add(direction)
            return False
        time.sleep(SWIPE_SETTLE)
        state["swipes"][direction] += 1
        state["last_dir"] = direction
        state["last_sig"] = sig
        log("没有可买的 -> %s 滑一屏（该方向第 %d 次）"
            % ("左滑看后续页" if direction == "left" else "右滑回上一页",
               state["swipes"][direction]))
        return True


@AgentServer.custom_recognition("alien_shop_dispatch_state")
class AlienShopDispatchState(CustomRecognition):
    """分派动作这一轮做到了哪一步（阳性判据，不是盲分流）。

    custom_recognition_param = {"expected": "clicked" | "done"}：
      * clicked -> 动作刚点了一张卡，交给 数量最大 / 点购买 / 获得物品 链；
      * done    -> 没有可买的了（本周已完成 / 全部售罄 / 全部买不起），收工。
    只有 _OUTCOME 与 expected 完全一致才命中；动作报错由
    alien_shop_dispatch_error 负责，这里不吞。
    """

    def analyze(self, context, argv):
        expected = str(_param(getattr(argv, "custom_recognition_param", None))
                       .get("expected", ""))
        if expected not in ("clicked", "done"):
            return None
        outcome = _OUTCOME.get(_task_id(argv))
        if outcome != expected:
            return None
        log("分派状态：%s（命中 expected=%s）" % (outcome, expected))
        return CustomRecognition.AnalyzeResult(
            box=marker.STATE_BOX, detail={"outcome": outcome}
        )


@AgentServer.custom_recognition("alien_shop_dispatch_error")
class AlienShopDispatchError(CustomRecognition):
    """分派动作确实出错（代币读不到 / 点击或滑屏失败）时才命中。

    这不是 DirectHit 盲分流：它读的是上一个动作刚刚记录的真实结果，
    只有动作报错才命中；正常收工时未命中，由 on_error 走「异星灰域购买_完成」。
    """

    def analyze(self, context, argv):
        if _OUTCOME.get(_task_id(argv)) != "error":
            return None
        log("⛔ 上一轮分派出错 -> 转显式失败")
        return CustomRecognition.AnalyzeResult(
            box=marker.STATE_BOX, detail={"outcome": "error"}
        )
