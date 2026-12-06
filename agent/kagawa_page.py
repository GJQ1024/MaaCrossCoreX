# -*- coding: utf-8 -*-
"""香川大典推关自定义：按卡面状态选下一关 + 卡面条带判定翻页。

要点：
- 卡片横向位置每帧从「右下角深蓝色对勾条」实测得到，不写死卡坐标。
  实测列表一次左滑约 357px、卡距 343px，偏移会逐页累积（5 页后约 70px），
  固定 ROI 到后面必然错位，01~04 会被读成 1/None/None/0 这类结果。
- 选关只看卡面状态：金色星标 或 蓝条上的金色对勾 = 已通关；白色挂锁 = 未解锁。
  普通模式的 01 是剧情关，没有星、只有金勾（实测 star=0 / check=271），只数星会把它当可打。
  页内从左到右第一张「未通关且未锁定」的卡就是下一关（列表本身按关卡升序），
  不再用卡号 OCR 推断起点；OCR 只用来拦 09（卡号=9 或卡名含临界/挑战）。
  09 拦截按 fail-closed：卡号与卡名都读不出来时宁可不点，按保守出口收尾，不凭猜测下点。
  锁定的关卡一律不点，所以 08 打完后不会把 09（临界挑战）当可打。
- 翻页是否生效：比较「卡面条带」平均绝对差（MAD），阈值 5.0。
  实测真翻页 13~35、同页静止 0.05（整帧平均亮度不再参与判断）。
- 是否到末页：左滑后条带无变化即认为到底；末页若只剩锁定关卡同样正常收尾。
"""

import inspect
import json
import logging
import os
import re
import time
from pathlib import Path

import numpy as np

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import diag
import ui_common
from ui_mask import _close_mask, _probe_preset, _save_frame, _shot

log = logging.getLogger("kagawa_page")

CARD_PITCH = 343          # 卡距（实测 33→376→719→1062）
BAR_TO_CARD_LEFT = 247    # 卡左缘 = 蓝条右缘 - 247
NUM_OFF = (18, 592, 64, 66)     # 卡号大数字，相对卡左缘（仅 OCR 日志/指定起点用）
NAME_OFF = (70, 583, 230, 44)   # 关卡名（数字右侧），相对卡左缘；只用来识别 09 临界挑战
STAR_OFF = (88, 626, 52, 26)    # 三颗星，相对卡左缘
ICON_OFF = (198, 634, 46, 32)   # 蓝条上的金勾/白锁，相对卡左缘
LAST_NORMAL_STAGE = 8           # 08 是困难最后一关，09「临界挑战」不是普通推关关卡
CLICK_DX, CLICK_Y = 110, 600
STRIP_Y0, STRIP_Y1 = 560, 715
GOLD_MIN = 25             # 金星像素：已通关实测 291~295，未通关 0
CHECK_MIN = 50            # 金勾像素：已通关实测 78~271（剧情关仅金勾无星），未通关 0
WHITE_MIN = 150           # 白锁像素：锁定实测 322~324，空条（未通关未锁定）80 左右
PAGE_DIFF = 5.0           # 卡面条带 MAD：真翻页 13~35，同页 0.05
MAX_SCREENS = 10          # 单轮扫描最多翻 10 屏，超出按失败（不再静默当全部通关）
MIN_CLICK_X = 20          # 卡面基本在屏外则不点

RIGHT = ((215, 635), (1095, 635))
LEFT = ((1095, 635), (765, 635))

_STATE = {"page": 0, "diff": 0.0, "strip": None, "at_end": False,
          "found": False, "last_num": None, "reason": None, "no_target": False}


def _swipe(context, pair, wait=1.0):
    context.tasker.controller.post_swipe(pair[0][0], pair[0][1], pair[1][0], pair[1][1], 650).wait()
    time.sleep(wait)


def _strip(image):
    """卡面条带灰度（y 560~715），作为「这一页」的指纹。"""
    return image[STRIP_Y0:STRIP_Y1, :, :].mean(axis=2)


def _mad(a, b) -> float:
    return float(np.abs(a.astype(np.float32) - b.astype(np.float32)).mean())


def _bars(image):
    """找每张卡右下角深蓝色对勾条的横向区间（会被金勾/白锁从中间截断，按 ≤32px 合并）。"""
    p = image.astype(int)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    mask = (b >= 95) & ((b - r) >= 80) & ((b - g) >= 55) & (r <= 45)
    cols = mask[652:667, :].sum(axis=0)
    runs = []
    start = None
    for x, v in enumerate(cols):
        if v >= 8 and start is None:
            start = x
        elif v < 8 and start is not None:
            if x - start >= 6:
                runs.append((start, x - 1))
            start = None
    if start is not None and len(cols) - start >= 6:
        runs.append((start, len(cols) - 1))
    merged = []
    for x0, x1 in runs:
        if merged and x0 - merged[-1][1] <= 32:
            merged[-1] = (merged[-1][0], x1)
        else:
            merged.append((x0, x1))
    return merged


def _count_gold(image, left) -> int:
    x, y, w, h = left + STAR_OFF[0], STAR_OFF[1], STAR_OFF[2], STAR_OFF[3]
    p = image[y:y + h, x:x + w].astype(int)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    return int(((r >= 180) & (g >= 150) & (b <= 120) & ((r - b) >= 80)).sum())


def _count_check(image, left) -> int:
    """蓝条上的金色对勾：普通模式剧情关不点星，只在这里给金勾。"""
    x, y, w, h = left + ICON_OFF[0], ICON_OFF[1], ICON_OFF[2], ICON_OFF[3]
    p = image[y:y + h, x:x + w].astype(int)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    return int(((r >= 180) & (g >= 150) & (b <= 120) & ((r - b) >= 80)).sum())


def _count_white(image, left) -> int:
    x, y, w, h = left + ICON_OFF[0], ICON_OFF[1], ICON_OFF[2], ICON_OFF[3]
    p = image[y:y + h, x:x + w].astype(int)
    b, g, r = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    return int(((r >= 200) & (g >= 200) & (b >= 200)).sum())


def _cards(image):
    """返回本帧可见的卡：[{left, cleared, locked}]，按屏幕从左到右。

    判定优先级：金星/金勾 = 已通关 → 白锁 = 未解锁 → 其余可打。
    """
    bars = _bars(image)[:4]
    if not bars:
        return []
    lefts = [x1 - BAR_TO_CARD_LEFT for _, x1 in bars]
    # 第 4 张卡贴屏幕右缘时蓝条被裁短，右缘不可信，按前一卡 + 卡距外推
    if len(lefts) == 4 and bars[3][1] >= 1220:
        lefts[3] = lefts[2] + CARD_PITCH
    out = []
    width = image.shape[1]
    for left in lefts:
        if left + CLICK_DX < MIN_CLICK_X:
            continue  # 卡面基本在屏外，读出来的状态不可信也不该点
        # 右缘第 4 张卡常被屏幕裁切：图标区读数会偏小（实测白锁只剩 137），不能当开放处理
        unknown = left + ICON_OFF[0] + ICON_OFF[2] > width
        star = _count_gold(image, left)
        check = 0 if star >= GOLD_MIN else _count_check(image, left)
        cleared = star >= GOLD_MIN or check >= CHECK_MIN
        white = 0 if cleared else _count_white(image, left)
        out.append({
            "left": left,
            "cleared": cleared,
            "locked": (not cleared) and white >= WHITE_MIN,
            "unknown": unknown,
            "star": star,
            "check": check,
            "white": white,
        })
    return out


def _ocr_challenge(context, image, left):
    """卡名 OCR 三态：True=09 临界挑战；False=读到文本但不像 09；None=读不到（不确定）。"""
    x, y, w, h = left + NAME_OFF[0], NAME_OFF[1], NAME_OFF[2], NAME_OFF[3]
    if x < 0:
        w += x
        x = 0
    if w <= 0:
        return None
    reco = context.run_recognition(
        "KagawaNameOCR",
        image,
        pipeline_override={
            "KagawaNameOCR": {"recognition": "OCR", "roi": [x, y, w, h], "expected": ["临界", "挑战"]}
        },
    )
    if not reco or not reco.best_result:
        return None
    text = str(getattr(reco.best_result, "text", "") or "").strip()
    if not text:
        return None
    hit = ("临界" in text) or ("挑战" in text)
    if hit:
        log.info("扫卡：卡名 OCR=%s，判定为 09 临界挑战", text)
    return hit


def _ocr_number(context, image, left):
    x, y, w, h = left + NUM_OFF[0], NUM_OFF[1], NUM_OFF[2], NUM_OFF[3]
    if x < 0:
        w += x
        x = 0
    if w <= 0:
        return None
    reco = context.run_recognition(
        "KagawaNumOCR",
        image,
        pipeline_override={
            "KagawaNumOCR": {"recognition": "OCR", "roi": [x, y, w, h], "expected": [r"\d{1,2}"]}
        },
    )
    if not reco or not reco.best_result or not hasattr(reco.best_result, "text"):
        return None
    m = re.search(r"\d{1,2}", str(reco.best_result.text))
    return int(m.group(0)) if m else None


def _reset_left(context):
    """连续右滑直到条带不再变化（最多 5 次），把列表顶到最左端。"""
    for _ in range(5):
        before = _strip(_shot(context))
        _swipe(context, RIGHT, wait=0.8)
        after = _strip(_shot(context))
        if _mad(before, after) < PAGE_DIFF:
            log.info("复位：条带不再变化，已到最左端")
            return
    log.info("复位：5 次右滑后仍有位移，按最左端处理")


def _scan_and_pick(context, start=None):
    """从最左端逐屏左扫：页内第一张「未通关且未锁定」的卡就是下一关。

    滑动带惯性（实测一次左滑约 1.5 张卡），所以不按「页序号」定位，每屏都重新识别。
    退出按 kind 分类（正常收尾 / 失败），由 _FAIL_KINDS 决定任务成败：
      正常：picked / end / locked / challenge / unsure
      失败：error（0 卡、屏数上限）/ no_target（目标关不存在）/ invalid_target（09、未解锁）
    start 非空时按卡号定位目标关（填几打几，已通关也打）：锁定/09 永不点，
    目标不存在即失败。
    """
    _STATE.update({"found": False, "last_num": None, "reason": None, "kind": None})
    target = None if start is None else int(start)
    _SWEEP["target"] = target  # 扫荡沿用同一个目标关卡；留空时扫荡会在设次数处明确失败
    if target is not None and target > LAST_NORMAL_STAGE:
        _STATE.update({"kind": "invalid_target",
                       "reason": f"目标关卡 {target} 不存在：推关范围只有 01~08，09 是特殊卡"})
        log.info("扫描：%s，按失败收尾", _STATE["reason"])
        return
    if target is not None:
        log.info("扫描：按用户指定目标关卡 %d（已通关也打）", target)
    _reset_left(context)
    for step in range(MAX_SCREENS):
        image = _shot(context)
        cards = _cards(image)
        log.info("扫描第 %d 屏：识别到 %d 张卡", step + 1, len(cards))
        if not cards:
            _STATE.update({"kind": "error", "reason": f"第 {step + 1} 屏一张卡都没识别到，按失败收尾"})
            log.info("扫描：%s", _STATE["reason"])
            return
        for idx, card in enumerate(cards):
            if card["unknown"]:
                log.info("扫描：第 %d 张卡右缘被屏幕裁切，状态未知，不点（下一屏再判）", idx + 1)
                continue
            if target is not None:
                num = _ocr_number(context, image, card["left"])
                if num != target:
                    continue
                challenge = _ocr_challenge(context, image, card["left"])
                if challenge or num == 9:
                    _STATE.update({"kind": "invalid_target",
                                   "reason": f"目标关卡 {target} 是 09 临界挑战特殊卡，不点"})
                    log.info("扫描：%s，按失败收尾", _STATE["reason"])
                    return
                if card["locked"]:
                    _STATE.update({"kind": "invalid_target",
                                   "reason": f"目标关卡 {target} 未解锁，无法开战"})
                    log.info("扫描：%s，按失败收尾", _STATE["reason"])
                    return
                x = card["left"] + CLICK_DX
                log.info("扫描：目标关卡 %d 命中（left=%d star=%d check=%d cleared=%s），点击 x=%d",
                         num, card["left"], card["star"], card["check"], card["cleared"], x)
                context.tasker.controller.post_click(x, CLICK_Y, 5).wait()
                time.sleep(1.3)
                _STATE.update({"kind": "picked", "found": True, "last_num": num})
                return
            if card["cleared"]:
                continue
            if card["locked"]:
                _STATE.update({"kind": "locked",
                               "reason": f"第 {idx + 1} 张未通关卡处于锁定状态，后续不可打"})
                log.info("扫描：%s，正常收尾", _STATE["reason"])
                return
            num = _ocr_number(context, image, card["left"])
            challenge = _ocr_challenge(context, image, card["left"])
            if challenge:
                _STATE.update({"kind": "challenge", "reason": "命中 09 临界挑战（卡名），不点"})
                log.info("扫描：%s，正常收尾", _STATE["reason"])
                return
            if num == 9:
                _STATE.update({"kind": "challenge", "reason": "卡号 OCR=9，判为 09 临界挑战，不点"})
                log.info("扫描：%s，正常收尾", _STATE["reason"])
                return
            if num is None and challenge is None:
                # fail-closed：卡号与卡名都没读出来，无法排除 09，宁可不点
                _STATE.update({"kind": "unsure",
                               "reason": "卡号与卡名 OCR 均未识别，无法排除 09，保守不点并收尾"})
                log.info("扫描：%s", _STATE["reason"])
                return
            x = card["left"] + CLICK_DX
            log.info(
                "扫描：第 %d 张未通关且未锁定（left=%d star=%d check=%d white=%d OCR=%s），点击 x=%d",
                idx + 1, card["left"], card["star"], card["check"], card["white"], num, x,
            )
            context.tasker.controller.post_click(x, CLICK_Y, 5).wait()
            time.sleep(1.3)
            _STATE.update({"kind": "picked", "found": True, "last_num": num})
            return
        moved = False
        for attempt in range(3):
            before = _strip(image)
            _swipe(context, LEFT, wait=0.9)
            image = _shot(context)
            if _mad(before, _strip(image)) >= PAGE_DIFF:
                moved = True
                break
            log.info("扫描：第 %d 屏第 %d 次左滑无位移", step + 1, attempt + 1)
        if not moved:
            if target is not None:
                _STATE.update({"kind": "no_target",
                               "reason": f"目标关卡 {target} 不在列表里（未开放或超出当前范围）"})
                log.info("扫描：%s，按失败收尾", _STATE["reason"])
                return
            _STATE.update({"kind": "end",
                           "reason": "连续 3 次左滑无位移，确认已到列表右端且本屏无可打卡"})
            log.info("扫描：%s，正常收尾", _STATE["reason"])
            return
    if target is not None:
        _STATE.update({"kind": "no_target", "reason": f"翻了 {MAX_SCREENS} 屏仍未找到目标关卡 {target}"})
    else:
        _STATE.update({"kind": "error", "reason": f"扫描达到 {MAX_SCREENS} 屏上限仍有位移，按失败收尾"})
    log.info("扫描：%s", _STATE["reason"])


_FAIL_KINDS = {"error", "no_target", "invalid_target"}


def _fail(context, reason):
    """失败收尾：原因写回选卡节点的 focus（MAA 任务详情里可读），再停任务。"""
    log.info("选卡失败：%s", reason)
    try:
        context.override_pipeline({"香川大典_祭典_选卡": {"focus": f"选卡失败：{reason}"}})
    except Exception:
        log.warning("失败原因写回 pipeline 失败（不影响停止任务）", exc_info=True)
    context.tasker.post_stop()


@AgentServer.custom_action("kagawa_scan_and_pick")
class KagawaScanAndPick(CustomAction):
    """一轮完整扫描：复位→逐屏识别→点第一张可打卡（或判定到末页/只剩 09）。

    custom_action_param: {"target": "N"} 由界面「目标关卡」覆盖写入，填几就打第几关
    （已通关也照打）；留空则按卡面金标与白锁自动挑第一张可打的卡。
    异常与「无可打关卡 / 目标关不可打」都会 post_stop 让任务按失败结束，不再静默 succeeded。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            # 没写 custom_action_param 时引擎给的是 JSON "null"，解析出来是 None
            param = json.loads(argv.custom_action_param or "{}") or {}
            given = str(param.get("target") or "").strip()
            target = int(given) if given.isdigit() else None
            _scan_and_pick(context, target)
        except Exception:
            log.exception("选卡异常：按失败停止任务，不带着未知状态继续")
            context.tasker.post_stop()
            return False
        kind = _STATE.get("kind")
        if kind in _FAIL_KINDS:
            _fail(context, _STATE.get("reason") or kind)
            return False
        log.info("选卡结束：kind=%s reason=%s", kind, _STATE.get("reason"))
        return True


@AgentServer.custom_recognition("kagawa_found")
class KagawaFound(CustomRecognition):
    """本轮是否扫到并点了可打的卡。"""

    def analyze(self, context: Context, argv):
        if _STATE.get("found"):
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail={"found": True})
        return None


@AgentServer.custom_recognition("kagawa_last_is_8")
class KagawaLastIs8(CustomRecognition):
    """上一场打的是 08（卡号 OCR=8）→ 困难最后一关已清，直接收尾，不再去碰 09。"""

    def analyze(self, context: Context, argv):
        last = _STATE.get("last_num")
        if last is not None and int(last) == LAST_NORMAL_STAGE:
            log.info("收尾：上一场打的是 08（OCR=%s），不再扫描后续关卡", last)
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail={"last": int(last)})
        return None


@AgentServer.custom_action("kagawa_reset")
class KagawaReset(CustomAction):
    """两次右滑把列表顶回最左端，并清空页序号。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        _swipe(context, RIGHT)
        _swipe(context, RIGHT)
        _STATE.update({"page": 0, "diff": 0.0, "strip": _strip(_shot(context)), "at_end": False})
        log.info("复位：回到最左页")
        return True


@AgentServer.custom_action("kagawa_next_page")
class KagawaNextPage(CustomAction):
    """进到下一页：复位后左滑 page+1 次；每次左滑校验位移，翻不动即认为到末页。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        prev = _STATE.get("strip")
        _swipe(context, RIGHT)
        _swipe(context, RIGHT)
        page = int(_STATE.get("page") or 0) + 1
        moved_all = True
        for idx in range(page):
            moved = False
            for attempt in range(3):
                before = _strip(_shot(context))
                _swipe(context, LEFT)
                after = _strip(_shot(context))
                if _mad(before, after) >= PAGE_DIFF:
                    moved = True
                    break
                log.info("第 %d 次左滑未产生位移（第 %d 次重试）", idx + 1, attempt + 1)
            if not moved:
                moved_all = False
                log.info("第 %d 次左滑连续无位移，判定已到列表末端", idx + 1)
                break
        cur = _strip(_shot(context))
        diff = 0.0 if prev is None else _mad(cur, prev)
        _STATE.update({"page": page, "strip": cur, "diff": float(diff), "at_end": not moved_all})
        log.info("翻页：page=%d diff=%.2f at_end=%s", page, diff, not moved_all)
        return True


@AgentServer.custom_recognition("kagawa_page_moved")
class KagawaPageMoved(CustomRecognition):
    """翻页是否真的产生了新页：卡面条带相对差，不再用整帧平均亮度。"""

    def analyze(self, context: Context, argv):
        try:
            param = json.loads(argv.custom_recognition_param or "{}") or {}
        except json.JSONDecodeError:
            param = {}
        threshold = float(param.get("threshold") or PAGE_DIFF)
        diff = float(_STATE.get("diff") or 0.0)
        if diff < threshold:
            log.info("翻页校验：卡面条带差 %.2f < %.1f，判为翻不动", diff, threshold)
            return None
        log.info("翻页校验：卡面条带差 %.2f >= %.1f，翻页生效", diff, threshold)
        return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail={"diff": diff})


@AgentServer.custom_recognition("kagawa_pick_next")
class KagawaPickNext(CustomRecognition):
    """页内从左到右选第一张「未通关且未锁定」的卡；n 填了则按 n+1 找卡号。"""

    def analyze(self, context, argv):
        try:
            param = json.loads(argv.custom_recognition_param or "{}") or {}
        except json.JSONDecodeError:
            param = {}

        image = argv.image
        cards = _cards(image)
        given = str(param.get("n") or "").strip()

        if given.isdigit():
            target = int(given) + 1
            for card in cards:
                num = _ocr_number(context, image, card["left"])
                if num == target:
                    log.info("扫卡：指定起点 %s，命中 %d，点 x=%d", given, target, card["left"] + CLICK_DX)
                    return CustomRecognition.AnalyzeResult(
                        box=(card["left"] + CLICK_DX, CLICK_Y, 4, 4),
                        detail={"card": num, "given": int(given)},
                    )
            log.info("扫卡：指定起点 %s，本页 %d 张卡中无 %d", given, len(cards), target)
            return None

        for idx, card in enumerate(cards):
            if card["cleared"]:
                continue
            if card["locked"]:
                log.info("扫卡：第 %d 张起为锁定关卡（white=%d），本节不可打", idx + 1, card["white"])
                return None
            stage = int(_STATE.get("page") or 0) + idx + 1
            challenge = _ocr_challenge(context, image, card["left"])
            if challenge is not False or stage > LAST_NORMAL_STAGE:
                log.info(
                    "扫卡：第 %d 张是 09 临界挑战（序号推断=%d，名字命中=%s），不是普通推关关卡，停止",
                    idx + 1, stage, challenge,
                )
                return None
            num = _ocr_number(context, image, card["left"])
            log.info(
                "扫卡：第 %d 张未通关且未锁定（left=%d star=%d white=%d OCR=%s），点 x=%d",
                idx + 1, card["left"], card["star"], card["white"], num, card["left"] + CLICK_DX,
            )
            return CustomRecognition.AnalyzeResult(
                box=(card["left"] + CLICK_DX, CLICK_Y, 4, 4),
                detail={"card": num, "left": card["left"]},
            )

        log.info("扫卡：本页 %d 张卡均无「未通关且未锁定」，继续翻页", len(cards))
        return None

# ---------------- 扫荡 ----------------

# 读数策略（弹窗宽度会浮动，不能拿固定 ROI 硬套）：
#   0. 用完票模式（until_empty 且 次数=0）**不调次数**：面板默认就是「全部」
#      （2026-11-28 21:25 实机帧 dist/B/screenshots/2026-11-28/香川大典/212531-074.png：
#      次数气泡=5、现在 10 / 扫荡后 0、入场券-10、单价 2 = 5×2）。只核对一次
#      「面板是全部」，核对不出也照默认继续，绝不点「−」把全部压成 1 次（P-235）。
#   1. OCR 定位「现在」「扫荡后」两个标签，以标签框为锚点读它右侧的数字；
#   2. 同时读顶部入场券计数与确认按钮「入场券-N」，用「顶部券数 - 本次消耗 == 扫荡后」
#      交叉核对（并核对弹窗「现在」== 顶部券数），一致才采信；
#   3. 不一致重读一次；仍不一致/读不出时不猜数字，降级为「每轮只扫 1 次、
#      每轮重新打开弹窗确认」的保守循环，并在日志里写明降级原因。

# 次数气泡跟着滑块走（实测 2026-11-21 00:16 帧：7 次时气泡在 x≈318~403），
# 固定窄 ROI 只在次数=1 时碰巧读到；这里横跨整条滑轨读气泡里的数字。
# 右侧「现在 / 扫荡后」的数值在 x≈650 之后，不在本 ROI 内。
SWEEP_COUNT_ROI = (240, 492, 350, 48)   # 滑块上方的次数气泡（整条滑轨跨度）
SWEEP_ROWS_ROI = (420, 470, 900, 130)   # 「现在 / 扫荡后」两行：只在这里找标签，值按标签锚定
SWEEP_VALUE_W = 150                     # 标签右侧读数值的宽度（值距标签右缘约 120px）
SWEEP_TOP_ROI = (1170, 22, 100, 40)     # 顶部入场券计数（弹窗遮罩下仍可读）
SWEEP_BTN_ROI = (800, 515, 300, 70)     # 确认按钮「入场券-N 开始战斗」
SWEEP_SETTLE_ROI = (15, 10, 430, 135)   # 结算页标题「扫荡成功」
SETTLE_TITLE = "扫荡成功"
SETTLE_TITLE_MIN_RATIO = 0.75   # 4 字标题允许错 1 个字（1/4=0.25），再多判「不是结算页」
SWEEP_PLUS = (540, 560)                 # 次数「+」
SWEEP_MINUS = (252, 560)                # 次数「−」
# 1280×720 扫荡滑轨实测像素几何（P-284 对齐 daily_stamina_pipeline.py）：
# 减号右缘 287 与滑轨左缘 299 之间是 12px 死区，滑轨右缘在 495。
SWEEP_SLIDER_LEFT = (306, 560)          # 滑轨左端有效区（299..495 内，避开 287..299 死区，点击即吸附到 1）
SWEEP_SLIDER_MID = (365, 560)           # 中段左拉起点（覆盖中低次数手柄）
SWEEP_SLIDER_RIGHT = (485, 560)         # 右端左拉起点（在滑轨右缘 495 内，覆盖高次数手柄）
SWEEP_SLIDER_DRAG_END = (265, 560)      # 左拉终点（越过左缘确保归 1）
SWEEP_MINUS_FALLBACK = 5                # 减号微调兜底上限
SWEEP_FAST_RESET_DIFF = 4               # 减量 >= 4 时走左拉归 1 快路再补加号
SWEEP_STEP_MAX_DELTA = 3                # 单次点击允许的合理跳变上限（过滤 18->7 等气泡单帧误读）
SWEEP_MISS_LIMIT = 3                    # 连续未更新/异常跳变容忍次数
SWEEP_MAX_ROUNDS = 30                   # 降级单次循环的硬上限，防止死循环

# 收尾关结算页的节奏（P-173 定序 + P-202 加固）：结算页标题在入场动画期就能
# 读到，这时按 BACK 会被吞（2026-11-25 实机 case 20261125-212719：连按 2 次都判
# 「仍能看到结算页」，手工在页面稳定后按 1 次即回详情页）。所以先等「连续 2 次
# 读到标题」再按；每次按后轮询最长 3.0s、间隔 0.2s，仍可见才再按，最多 3 次。
# 旧实现是固定连按 3 次 + sleep(1.0)，第 4 次落在主界面 = 按出「确认退出？」弹窗
# （P-173 的成因），故上限只许加到 3 次且必须先等页面稳定。
SETTLE_CLOSE_TIMEOUT = 3.0
SETTLE_CLOSE_POLL = 0.2
SETTLE_CLOSE_MAX_PRESS = 3
# P-202：等结算页入场动画结束再按 BACK（连续 need 次读到标题 = 稳定）。
SETTLE_STABLE_NEED = 2
SETTLE_STABLE_POLL = 0.4
SETTLE_STABLE_TIMEOUT = 5.0
# P-183：按 BACK 前先探系统级「确认退出？」。弹窗只许点 ui_common 账本里的取消点，
# 本模块不写坐标；同一轮里最多关这么多次，超过即判「反复出现」并明确失败。
SETTLE_CLOSE_MAX_CLOSE = 2
EXIT_CONFIRM_PRESET = "exit_confirm"
EXIT_MASK_LABEL = "kagawa_exit_confirm"
EXIT_MASK_CLEAR = "clear"      # 没有弹窗：可以按 BACK
EXIT_MASK_CLOSED = "closed"    # 弹窗刚被关掉：这一下不要再按 BACK
EXIT_MASK_FAILED = "failed"    # 读不到/关不掉：调用方必须明确失败

# 页面层级判据（模块自写 ROI + expected，不改 assets）：用来判断「现在是不是
# 已经回到祭典页/活动页」，在活动页面里不再补按 BACK。
FESTIVAL_PAGE_ROI = (20, 90, 240, 330)    # 祭典关卡页：普通/困难模式、排行榜
ACTIVITY_PAGE_ROI = (560, 70, 240, 50)    # 活动探索页标题「活动探索」
ACTIVITY_HOME_ROI = (940, 575, 170, 55)   # 活动首页「前往祭典」按钮
ACTIVITY_HOME_TEMPLATE = "活动/香川大典_前往祭典.png"
ACTIVITY_HOME_THRESHOLD = 0.95

_SWEEP = {"want": 0, "until_empty": False, "set": 0, "max": 0, "now": None,
          "per": 0, "left": None, "degraded": False, "done": 0, "rounds": 0,
          "reason": None, "stop": None, "degrade": None, "target": None,
          # P-235：用完票模式沿用面板默认次数（不调次数）时置 True
          "panel_default": False, "panel_warned": False, "cost": 0}


def _ocr_items(context, image, roi, name, expected=None):
    """在 ROI 里跑一次 OCR，返回全部结果（不用 best_result，避免被高置信噪声截断）。"""
    x, y, w, h = (int(v) for v in roi)
    x, y = max(0, x), max(0, y)
    w, h = min(w, image.shape[1] - x), min(h, image.shape[0] - y)
    if w <= 0 or h <= 0:
        return []
    reco = context.run_recognition(
        name, image,
        pipeline_override={name: {"recognition": "OCR", "roi": [x, y, w, h],
                                  "expected": list(expected or []), "threshold": 0.2}},
    )
    return list(getattr(reco, "all_results", None) or [])


def _digits(text):
    m = re.search(r"\d{1,3}", str(text or ""))
    return int(m.group(0)) if m else None


def _cost_label_digits(text):
    """只认「入场券-<N>」里减号后面的 N。

    确认按钮上的 N 是「本次扫荡消耗的入场券数」，语义上不等于次数（单价未知），
    所以这里只认带减号的写法，避免把别处的数字当成消耗（如买入/持有张数）。
    """
    m = re.search(r"[-−－]\s*(\d{1,3})", str(text or ""))
    return int(m.group(1)) if m else None


def _box_of(item):
    box = getattr(item, "box", None)
    if not box or len(box) < 4:
        return None
    return tuple(int(v) for v in box[:4])


def _label_value(context, image, keyword, name):
    """OCR 定位标签（如「现在」），再以标签框为锚点读它右侧的数字。"""
    for item in _ocr_items(context, image, SWEEP_ROWS_ROI, name):
        text = str(getattr(item, "text", "") or "")
        if keyword not in text:
            continue
        same = _digits(text)
        if same is not None:
            return same
        box = _box_of(item)
        if not box:
            continue
        x, y, w, h = box
        roi = (x + w + 2, y - 8, SWEEP_VALUE_W, h + 16)
        for sub in _ocr_items(context, image, roi, name + "V"):
            value = _digits(getattr(sub, "text", ""))
            if value is not None:
                return value
    return None


def _read_count(context, image):
    for item in _ocr_items(context, image, SWEEP_COUNT_ROI, "KagawaSweepCount"):
        value = _digits(getattr(item, "text", ""))
        if value is not None:
            return value
    return None


def _read_top_tickets(context, image):
    for item in _ocr_items(context, image, SWEEP_TOP_ROI, "KagawaSweepTop"):
        value = _digits(getattr(item, "text", ""))
        if value is not None:
            return value
    return None


def _button_cost(context, image):
    """确认按钮「入场券-N」：返回 (N, 原文, 券标签框)。

    N 优先按「-N」解析（_cost_label_digits）；OCR 把减号吞掉时退回 _digits，
    保持既有交叉核对（消耗 = 次数 × 单价）不因少一个减号而整轮降级。
    """
    items = _ocr_items(context, image, SWEEP_BTN_ROI, "KagawaSweepBtn")
    anchor = None
    for item in items:
        if "券" in str(getattr(item, "text", "") or ""):
            anchor = item
            break
    if anchor is None:
        return None, "", None
    text = str(getattr(anchor, "text", "") or "").strip()
    cost = _cost_label_digits(text)
    if cost is None:
        cost = _digits(text)
    box = _box_of(anchor)
    if cost is not None:
        return cost, text, box
    if not box:
        return None, text, None
    # 数字被拆成单独一项时，去「券」标签右侧 150px 内找
    for item in items:
        b = _box_of(item)
        if not b:
            continue
        if b[0] >= box[0] + box[2] - 4 and b[0] <= box[0] + box[2] + 150 and abs(b[1] - box[1]) < 30:
            sub = str(getattr(item, "text", "") or "").strip()
            value = _digits(sub)
            if value is not None:
                return value, (text + sub), box
    return None, text, box


def _read_button_cost(context, image):
    """确认按钮上的「入场券-N」：返回 (N, 券标签框)。"""
    cost, _, box = _button_cost(context, image)
    return cost, box


def _read_cost_label(context, image):
    """确认按钮「入场券-N」的 (N, 原文)。N 是本次消耗的入场券数，不是次数。"""
    cost, text, _ = _button_cost(context, image)
    return cost, text


def _read_count_evidence(context, image, per=None):
    """读取次数并返回旁证；单价已知时，券消耗等于单价也证明次数为 1。"""
    bubble = _read_count(context, image)
    if bubble is not None:
        return bubble, "bubble", f"次数气泡 OCR={bubble}"
    cost, text = _read_cost_label(context, image)
    if cost is None:
        return None, "none", "次数气泡 0 条，确认按钮也读不到「入场券-N」"
    if cost == 1 or (per is not None and per > 0 and cost == per):
        return 1, "cost_label_1", f"确认按钮「{text}」（消耗 {cost} 张，单价={per or 1}，等价次数=1）"
    return None, "cost_label_gt1", (
        f"确认按钮「{text}」显示消耗 {cost} 张入场券，单价未知，不能当次数")


def _sweep_numbers_ok(cur, now, after, top, cost):
    """交叉核对：消耗 = 次数 × 单价，且 顶部券数 - 消耗 == 扫荡后、弹窗现在 == 顶部券数。"""
    if not cur or cur <= 0:
        return False, "次数读不出"
    if top is None:
        return False, "顶部入场券/弹窗「现在」读不出"
    if cost is None:
        return False, "确认按钮「入场券-N」读不出"
    if cost % cur != 0:
        return False, f"消耗 {cost} 不是次数 {cur} 的整数倍"
    if now is not None and now != top:
        return False, f"弹窗「现在」{now} 与顶部券数 {top} 不一致"
    if after is not None and after != top - cost:
        return False, f"「扫荡后」{after} ≠ 顶部 {top} - 消耗 {cost}"
    if after is None and now is None:
        return False, "「现在 / 扫荡后」都读不出，无法核对"
    return True, ""


def _read_sweep_checked(context):
    """读次数/现在/扫荡后/顶部券数/按钮消耗；不一致重读一次，仍不一致返回 None。"""
    for attempt in (1, 2):
        image = _shot(context)
        cur = _read_count(context, image)
        now = _label_value(context, image, "现在", "KagawaSweepNow")
        after = _label_value(context, image, "扫荡后", "KagawaSweepAfter")
        hud = _read_top_tickets(context, image)
        # 弹窗遮罩下的顶部 HUD 会被压暗，且右侧同一行还混有货币数字（实测 00:19 把 12 读成 2），
        # 只把 HUD 当兜底：弹窗里的「现在」才是本次扫荡的权威券数。
        top = now if now is not None else hud
        cost, _ = _read_button_cost(context, image)
        ok, why = _sweep_numbers_ok(cur, now, after, top, cost)
        if ok:
            log.info("扫荡：读数核对通过（次数=%s 现在=%s 扫荡后=%s 顶部HUD=%s 采用券数=%s 消耗=%s）",
                     cur, now, after, hud, top, cost)
            return {"cur": cur, "now": now, "after": after, "top": top, "cost": cost}
        log.info("扫荡：第 %d 次读数未通过核对（次数=%s 现在=%s 扫荡后=%s 顶部HUD=%s 采用券数=%s 消耗=%s）：%s",
                 attempt, cur, now, after, hud, top, cost, why)
    return None


def _sweep_click(context, point, wait=0.35):
    context.tasker.controller.post_click(*point, 5).wait()
    time.sleep(wait)


def _infer_count_from_frame(context, image, per=None):
    """P-284：从单帧推断当前次数；已知单价时优先采信大号黑字「入场券-N」折算值。"""
    btn_count = None
    btn_text = ""
    if per is not None and per > 0:
        try:
            cost, btn_text = _read_cost_label(context, image)
        except Exception:
            log.debug("扫荡：读按钮消耗异常，退回气泡读数", exc_info=True)
            cost, btn_text = None, ""
        if cost is not None and cost > 0 and cost % per == 0:
            btn_count = cost // per
    bubble = _read_count(context, image)
    if btn_count is not None:
        if bubble is not None and bubble != btn_count:
            log.info("扫荡：气泡读数=%s 与按钮「%s」折算次数=%s(单价=%s) 不一致，以按钮折算为准",
                     bubble, btn_text, btn_count, per)
        return btn_count
    return bubble


def _adjust_count(context, goal, cur, per=None):
    """点 +/- 把次数调到 goal；支持远距离左拉归 1 快路、按钮消耗折算与单步跳变过滤。"""
    if cur is None or cur == goal:
        return cur
    if goal < cur and (cur - goal) >= SWEEP_FAST_RESET_DIFF:
        confirmed, evidence = _force_one(context, per=per)
        if confirmed:
            log.info("扫荡：目标 %s 远小于当前 %s，已左拉归 1（%s），改点 %d 次加号到位",
                     goal, cur, evidence, max(0, goal - 1))
            if goal == 1:
                return 1
            cur = 1
        else:
            log.warning("扫荡：左拉归 1 快路未确认（%s），回退逐次减号微调", evidence)
    for point, condition, step_delta, limit, wait in (
            (SWEEP_PLUS, lambda n: n < goal, lambda n, old: n - old, 40, 0.35),
            (SWEEP_MINUS, lambda n: n > goal, lambda n, old: old - n, 60, 0.3)):
        guard = failures = 0
        while cur is not None and condition(cur) and guard < limit:
            _sweep_click(context, point, wait)
            guard += 1
            nxt = _infer_count_from_frame(context, _shot(context), per=per)
            delta = step_delta(nxt, cur) if nxt is not None else 0
            if nxt is None or delta <= 0 or delta > SWEEP_STEP_MAX_DELTA:
                if nxt is not None and delta > SWEEP_STEP_MAX_DELTA:
                    log.warning("扫荡：单次点击后读数反常跳变（%s -> %s，步差=%d > %d），按单帧误读过滤",
                                cur, nxt, delta, SWEEP_STEP_MAX_DELTA)
                failures += 1
                if failures >= SWEEP_MISS_LIMIT:
                    log.warning("扫荡：连续 %d 次点击后次数未更新/复核失败，停止调节（当前=%s）", failures, cur)
                    break
                continue
            cur, failures = nxt, 0
    return cur


def _force_one(context, per=None):
    """把次数滑块归位到 1 并复核，返回 (confirmed, evidence)。

    四段递进（P-284 对齐 1280×720 滑轨真实像素区间 299..495）：
      0) 先截一帧检查是否已经满足次数=1，是则零点击返回；
      1) 点击滑轨左端有效区 (306, 560)（避开 287..299 死区）吸附归 1；
      2) 两段左拉兜底：依次从中段 (365, 560) 和右端 (485, 560) 左拉至 (265, 560)；
      3) 减号微调兜底：最多点 5 次 SWEEP_MINUS。
    """
    def _confirmed_one(img):
        if per is not None and per > 0 and _cost_label_confirms(context, 1, per, image=img):
            try:
                cost, text = _read_cost_label(context, img)
            except Exception:
                cost, text = per, f"入场券-{per}"
            label = text or f"入场券-{cost or per}"
            return True, 1, "cost_label_1", (
                f"确认按钮「{label}」（消耗 {cost or per} 张，单价={per}，等价次数=1）")
        val, ch, detail = _read_count_evidence(context, img, per=per)
        ok = ch == "cost_label_1" or (ch == "bubble" and val == 1)
        return ok, val, ch, detail

    # Step 0：零点击检查是否已为 1
    ok, value, channel, evidence = _confirmed_one(_shot(context))
    if ok:
        log.info("扫荡：已确认次数=1，无需操作；旁证=%s", evidence)
        return True, evidence

    # Step 1：点击滑轨左端有效区 (306, 560) 吸附归 1
    _sweep_click(context, SWEEP_SLIDER_LEFT, 0.35)
    ok, value, channel, evidence = _confirmed_one(_shot(context))
    if ok:
        log.info("扫荡：点击次数滑轨左端后确认=1；旁证=%s", evidence)
        return True, evidence

    # Step 2：两段左拉兜底（中段 365 + 右端 485 -> 265，duration=500）
    for stage_label, start in (("中段", SWEEP_SLIDER_MID), ("右端", SWEEP_SLIDER_RIGHT)):
        context.tasker.controller.post_swipe(
            start[0], start[1],
            SWEEP_SLIDER_DRAG_END[0], SWEEP_SLIDER_DRAG_END[1], 500).wait()
        time.sleep(0.5)
        ok, value, channel, evidence = _confirmed_one(_shot(context))
        if ok:
            log.info("扫荡：次数滑块%s左拉后确认=1；旁证=%s", stage_label, evidence)
            return True, evidence

    # Step 3：减号微调兜底（最多 SWEEP_MINUS_FALLBACK=5 次）
    for _ in range(SWEEP_MINUS_FALLBACK):
        if channel == "bubble" and value is not None and value <= 1:
            break
        _sweep_click(context, SWEEP_MINUS, 0.3)
        ok, value, channel, evidence = _confirmed_one(_shot(context))
        if ok:
            log.info("扫荡：滑块左拉后经减号微调，已确认次数=1；旁证=%s", evidence)
            return True, evidence

    btn_note = ""
    try:
        img = _shot(context)
        if hasattr(context, "run_recognition"):
            _, btn_raw = _read_cost_label(context, img)
            if btn_raw and btn_raw not in str(evidence):
                btn_note = f"；按钮原文={btn_raw!r}"
    except Exception:
        btn_note = ""
    log.warning("扫荡：滑块已拉至左端但复核仍未确认次数=1；旁证=%s%s", evidence, btn_note)
    return False, f"滑块左拉后仍未复核到次数=1（旁证：{evidence}{btn_note}）"


def _cost_label_confirms(context, goal, per, image=None):
    """确认按钮「入场券-N」给旁证：N == 目标次数 × 单次单价 即认为已经调到目标。

    次数气泡读不出时（实测常读不出）这是面板上唯一能独立核对次数的读数。
    """
    if goal is None or per is None or goal <= 0 or per <= 0:
        return False
    if not hasattr(context, "run_recognition") and _read_button_cost is _ORIG_READ_BUTTON_COST:
        return False
    try:
        frame = _shot(context) if image is None else image
        cost, _ = _read_button_cost(context, frame)
    except Exception:
        log.warning("扫荡：读确认按钮消耗时异常", exc_info=True)
        return False
    return cost is not None and cost == goal * per


_ORIG_READ_BUTTON_COST = _read_button_cost


def _degrade_to_one(context, goal, per, stale):
    """目标次数没复核到：压到最小 1 次降级扫描；连 1 次都复核不到就设 0（按失败收尾）。

    返回最终采用的次数（1），或 None 表示这次扫荡不该点确认。
    """
    confirmed, evidence = _force_one(context, per=per)
    image = _shot(context)
    now = _label_value(context, image, "现在", "KagawaSweepNowD")
    cost, _ = _read_button_cost(context, image)
    unit = cost if cost else per
    left = max(0, now - unit) if (now is not None and unit > 0) else None
    if not confirmed:
        _SWEEP.update({
            "set": 0, "degraded": True,
            "reason": f"次数没调到目标 {goal}（最后读数={stale}），也没复核到最小 1 次（{evidence}）",
        })
        log.error("扫荡：%s；不按弹窗默认值去扫（会白花入场券），本轮不收尾",
                  _SWEEP["reason"])
        diag.notify("香川大典扫荡：次数没调到目标、也没复核到 1 次，已放弃本轮"
                    "（不按弹窗默认值扫）", level="warn")
        diag.stage("香川大典·扫荡次数未确认", _SWEEP["reason"], result="fail")
        return None
    _SWEEP.update({
        "degraded": True, "per": unit, "left": left,
        "degrade": f"次数没调到目标 {goal}（最后读数={stale}），压到最小 1 次逐轮扫",
    })
    log.warning("扫荡：%s（压到最小 confirmed=%s，旁证=%s，单次单价=%s，本轮后剩余=%s）",
                _SWEEP["degrade"], confirmed, evidence, unit, left)
    diag.notify("香川大典扫荡：本次没调到目标次数，已压到最小 1 次逐轮扫", level="warn")
    diag.stage("香川大典·扫荡次数降级",
               f"目标={goal} 最后读数={stale}；旁证={evidence}，单次单价={unit}，本轮后剩余={left}",
               result="skip")
    return 1


def _sweep_until_empty_stop(tickets, per, cost):
    """用完票模式：这时的券数还够不够再开一轮。返回停止原因（None = 继续）。

    P-235：面板默认就是「全部次数」，所以一轮就能把票扫空；续轮只在票还够放下
    一单时才继续，判据写死在纯函数里（券数 < 单价、券数 < 上一单消耗都算不够）。
    """
    if tickets is None:
        return None
    if tickets <= 0:
        return "用完票：入场券已用完，停止"
    if per and per > 0 and tickets < per:
        return f"用完票：券数 {tickets} < 单价 {per}，停止"
    if cost and cost > 0 and tickets < cost:
        return f"用完票：券数 {tickets} < 本轮一单 {cost} 张，停止"
    return None


def _sweep_until_empty_tickets(context):
    """结算后重开弹窗前读顶部券数；读不出返回 None（不猜）。"""
    try:
        return _read_top_tickets(context, _shot(context))
    except Exception:
        log.warning("扫荡：读顶部入场券失败，本轮按「预计剩余」判断", exc_info=True)
        return None


def _read_sweep_panel_all(context):
    """用完票：只读一次面板，判「面板默认次数就是全部」。返回读到的全部证据。

    一次性读出 次数气泡 / 现在 / 扫荡后 / 顶部券数 / 确认按钮「入场券-N」，
    通过判据 = 现在 == 顶部券数 且 扫荡后 == 0 且 (N == 现在 或 N == 现在 × 单价)。
    注意：这里**不点任何按钮**——用完票模式面板默认就是全部，点「−」只会少扫。
    """
    image = _shot(context)
    bubble = _read_count(context, image)
    now = _label_value(context, image, "现在", "KagawaSweepNowAll")
    after = _label_value(context, image, "扫荡后", "KagawaSweepAfterAll")
    hud = _read_top_tickets(context, image)
    cost, text, _ = _button_cost(context, image)
    per = int(_SWEEP.get("per") or 0)
    # 弹窗遮罩下的顶部 HUD 会被压暗（实测把 12 读成 2），只当兜底：
    # 弹窗里的「现在」才是本次扫荡的权威券数。
    top = now if now is not None else hud
    ok = bool(now is not None and after == 0 and top is not None and now == top
              and cost is not None and cost > 0
              and (cost == now or (per > 0 and cost == now * per)))
    times = int(bubble or 0)
    if times <= 0 and cost and per > 0 and cost % per == 0:
        times = cost // per
    if times > 0 and cost and cost % times == 0:
        per = cost // times          # 顺带把单价定下来，供续轮/记账用
    left = max(0, now - cost) if (now is not None and cost is not None) else None
    return {"ok": ok, "bubble": bubble, "now": now, "after": after, "hud": hud,
            "top": top, "cost": cost, "text": text, "per": per,
            "times": times if times > 0 else None, "left": left}


def _sweep_until_empty_panel(context):
    """用完票模式：沿用面板默认次数（一次都不点 +/−），返回能否点确认。

    P-235（2026-11-28 21:25 实机）：旧写法在次数气泡读不出时连点 12 次「−」压到 1 次，
    每轮重开弹窗、白花时间；而面板默认本来就是「全部」。这里只核对、不调整：
    - 核对通过 → 记面板次数（推不出记 None，但 panel_default=True 允许确认）；
    - 核对不出 → 也照面板默认继续，打一次 warning + 留一帧证据（不重复刷屏）；
    - 连「入场券」字样都读不到 → 说明压根不是扫荡弹窗，不点确认、留可读原因。
    """
    info = _read_sweep_panel_all(context)
    rounds = int(_SWEEP.get("rounds") or 0) + 1
    # P-272（2026-12-01 00:57 实机）：面板读得再准，券不够一单也不能点确认。
    # 真机那一轮第 2 轮面板是「现在 1 / 扫荡后 -1 / 入场券-2」，沿用面板默认放行后
    # 点了「开始战斗」，游戏直接把界面甩回兑换站点（山间供奉），后面 扫荡确认 等
    # 20s 超时 → 整条香川任务判失败。券数不足一单属于「扫荡到此为止」，不是失败：
    # 记 stop + 让 kagawa_sweep_ready 不通过，由 扫荡设次数_闸 的 next 落到 扫荡收尾。
    now_v = info["now"]
    cost_v = info["cost"]
    if now_v is not None and cost_v is not None and cost_v > 0 and now_v < cost_v:
        stop = "用完票：入场券 %d 张 < 一次扫荡 %d 张，停止（不点确认）" % (now_v, cost_v)
        _SWEEP.update({"set": 0, "panel_default": False, "now": info["top"],
                       "cost": cost_v, "per": info["per"] or 0,
                       "left": max(0, now_v - cost_v), "stop": stop})
        log.info("扫荡：%s", stop)
        diag.stage("香川大典·扫荡次数不足", stop, result="skip")
        return True
    if info["ok"]:
        _SWEEP.update({"set": info["times"], "per": info["per"], "cost": info["cost"],
                       "left": info["left"], "now": info["top"], "max": info["times"] or 0,
                       "degraded": False, "degrade": None, "panel_default": True})
        log.info("用完票：沿用面板默认次数（现在 %s → 扫荡后 %s，入场券-%s），不调次数",
                 info["now"], info["after"], info["cost"])
        log.info("扫荡：第 %d 轮：面板默认 %s 次（不调次数），本轮后剩余 %s 张",
                 rounds, info["times"] if info["times"] is not None else "?",
                 info["left"])
        diag.stage("香川大典·扫荡次数沿用面板",
                   f"现在={info['now']} 扫荡后={info['after']} 入场券-{info['cost']}"
                   f" 面板次数={info['times']} 单价={info['per']}", result="enter")
        return True
    if "券" not in str(info["text"] or ""):
        # fail-closed：按钮上连「入场券」都没有，就不是这张扫荡弹窗，不能点确认。
        _SWEEP.update({"set": 0, "panel_default": False,
                       "reason": "扫荡弹窗没读到「入场券-N」按钮，不点确认（不猜面板默认值）"})
        log.warning("扫荡：%s（现在=%s 扫荡后=%s 按钮=%r）", _SWEEP["reason"],
                    info["now"], info["after"], info["text"])
        diag.stage("香川大典·扫荡次数未确认", _SWEEP["reason"], result="fail")
        return False
    _SWEEP.update({"set": info["times"], "per": info["per"], "cost": info["cost"],
                   "left": info["left"], "now": info["top"], "max": info["times"] or 0,
                   "degraded": False, "panel_default": True})
    if not _SWEEP.get("panel_warned"):
        _SWEEP["panel_warned"] = True
        frame = _save_frame(context, "kagawa_sweep_panel_unreadable")
        log.warning("用完票：面板读数核对不出「现在是全部」（现在=%s 扫荡后=%s 按钮=%r），"
                    "按「面板默认就是全部次数」继续，不点 +/-；证据帧=%s",
                    info["now"], info["after"], info["text"], frame)
        diag.notify("香川大典扫荡：用完票模式读不出面板读数，按面板默认次数继续（不调次数）",
                    level="warn")
        diag.stage("香川大典·扫荡次数沿用面板", "读数未核对，按面板默认继续", result="skip")
    log.info("扫荡：第 %d 轮：面板默认 %s 次（不调次数，读数未核对），本轮后剩余 %s 张",
             rounds, info["times"] if info["times"] is not None else "?", info["left"])
    return True


def _set_sweep_count(context, want, until_empty):
    """算可扫上限并把次数调到目标；读数不可信时降级为「每轮 1 次」。

    用完票且没填显式次数时走另一条路（P-235）：面板默认就是全部，不调次数。
    """
    if _SWEEP.get("target") is None:
        _SWEEP.update({"set": 0,
                       "reason": "扫荡需要先填「目标关卡」：留空只用于推关自动选关，扫荡不自动挑关"})
        log.info("扫荡：%s", _SWEEP["reason"])
        return
    if until_empty and int(want or 0) <= 0:
        _sweep_until_empty_panel(context)
        return
    info = _read_sweep_checked(context)
    if info is None:
        confirmed, evidence = _force_one(context, per=int(_SWEEP.get("per") or 0) or None)
        image = _shot(context)
        now = _label_value(context, image, "现在", "KagawaSweepNowD")
        cost, _ = _read_button_cost(context, image)
        # 降级时已连点 12 次「−」，次数按 1 次处理；此时按钮消耗就是单次单价。
        # 用它算出本轮后还剩几张，避免票已扫空还去重开弹窗。
        per = cost if cost else 0
        left = max(0, now - per) if (now is not None and per > 0) else None
        _SWEEP.update({
            "degraded": True, "set": 1, "now": now, "per": per, "left": left,
            "degrade": "扫荡弹窗读数交叉核对失败（现在/扫荡后/顶部券数/按钮消耗），"
                       "不猜次数，改为每轮只扫 1 次、每轮重开弹窗确认",
        })
        log.warning("扫荡：%s（压到最小 confirmed=%s，旁证=%s，单次单价=%s，本轮后剩余=%s）",
                    _SWEEP["degrade"], confirmed, evidence, per, left)
        # 次数气泡实测恒 0 条（裁图放大/灰度/二值化都试过），降级不是偶发：
        # 面板与阶段记录各留一条，壳上能直接看到「这轮为什么每次只扫 1 次」。
        diag.notify("香川大典扫荡：次数气泡 OCR 读不到（放大也读不到），已点「−」压到最小"
                    "并用确认按钮旁证；本轮改为每次只扫 1 次、每轮重开弹窗确认", level="warn")
        diag.stage("香川大典·扫荡次数降级",
                   f"confirmed={confirmed} 旁证={evidence}；单次单价={per}，本轮后剩余={left}",
                   result="skip")
        return
    cur, now, after, top, cost = (info["cur"], info["now"], info["after"],
                                  info["top"], info["cost"])
    per = cost // cur
    limit = top // per if per > 0 else 0
    _SWEEP.update({"now": top, "max": limit, "degraded": False, "degrade": None})
    goal = limit if until_empty else min(want, limit)
    if goal <= 0:
        _SWEEP.update({"set": 0,
                       "reason": f"入场券不足（现有 {top} 张，每次 {per} 张），本轮扫荡 0 次"})
        log.info("扫荡：%s", _SWEEP["reason"])
        return
    try:
        params = inspect.signature(_adjust_count).parameters
        accepts_per = "per" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        accepts_per = False
    final = (_adjust_count(context, goal, cur, per=per)
             if accepts_per else _adjust_count(context, goal, cur))
    if final != goal:
        # P-203（2026-11-25 21:50 实机）：调完次数读不出时旧写法直接按计划值记账，
        # 而弹窗里实际还停在默认值（目标 1 次、实际扫了 8 次，白花 7 张入场券）。
        # 先用确认按钮「入场券-N」独立复核（N == 目标×单价）；复核不上就压到最小
        # 1 次（多跑几轮），连 1 次都复核不到就设 0 不收尾，绝不拿「弹窗默认的更大值」去扫。
        if _cost_label_confirms(context, goal, per):
            final = goal
        else:
            final = _degrade_to_one(context, goal=goal, per=per, stale=final)
            if final is None:
                return
    # 本轮扫完后的预计剩余票数：用完票模式据此决定要不要再开一轮
    _SWEEP.update({"set": final, "per": per, "left": max(0, top - final * per)})
    log.info("扫荡：现有 %d 张、每次 %d 张、上限 %d 次；本次设定 %d 次%s",
             top, per, limit, final, "（用完票）" if until_empty else "")


def _text_ratio(left, right):
    """两个短串的编辑距离相似度（0~1），只用于结算页标题抖动容忍。"""
    if not left or not right:
        return 0.0
    prev = list(range(len(right) + 1))
    for i, ca in enumerate(left, 1):
        cur = [i]
        for j, cb in enumerate(right, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (0 if ca == cb else 1)))
        prev = cur
    return 1.0 - prev[-1] / float(max(len(left), len(right)))


def _settle_title_hit(text):
    """ROI 里的这段文字是不是结算页标题「扫荡成功」。

    fail-closed：必须真的读到「扫荡成功」（容忍小的 OCR 抖动）。旧写法只看 ROI 里
    有没有任意 OCR 结果，而主界面/祭典页同一块区域有「勘探指南」「普通模式」之类
    文字，会被当成结算页 → 一路按 BACK 直到按出「确认退出？」并判失败
    （2026-11-25 21:44 实机：ROI 文字只剩 ['勘探指南','鹏','UID:1003884'] 仍判可见）。
    """
    body = "".join(str(text or "").split())
    if not body:
        return False
    if SETTLE_TITLE in body:
        return True
    if len(body) > len(SETTLE_TITLE) + 4:
        return False
    return _text_ratio(body, SETTLE_TITLE) >= SETTLE_TITLE_MIN_RATIO


def _settlement_texts(context, image):
    """结算页 ROI 内的全部文字（不带 expected，交给 _settle_title_hit 判标题）。"""
    items = _ocr_items(context, image, SWEEP_SETTLE_ROI, "KagawaSweepSettle") or []
    return [str(getattr(item, "text", "") or "") for item in items]


def _settlement_visible_from(context, image):
    """用给定的帧判结算页（不重复截屏）。"""
    try:
        texts = _settlement_texts(context, image)
    except Exception:
        log.warning("扫荡：判定结算页时 OCR 异常", exc_info=True)
        return False
    return any(_settle_title_hit(text) for text in texts)


def _settlement_visible(context):
    image = _shot(context)
    return _settlement_visible_from(context, image)


def _wait_settlement_gone(context):
    """轮询等结算页消失：最长 SETTLE_CLOSE_TIMEOUT，间隔 SETTLE_CLOSE_POLL。"""
    deadline = time.monotonic() + SETTLE_CLOSE_TIMEOUT
    while True:
        if not _settlement_visible(context):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(SETTLE_CLOSE_POLL)


def _settlement_snapshot(context):
    """一次截屏判定结算页是否可见，并带出这一帧与 ROI 内读到的文字（诊断用）。"""
    image = _shot(context)
    try:
        texts = _settlement_texts(context, image)
    except Exception:
        log.warning("扫荡：判定结算页时 OCR 异常", exc_info=True)
        return False, image, []
    return any(_settle_title_hit(text) for text in texts), image, texts


def _wait_settlement_stable(context, need=SETTLE_STABLE_NEED,
                            poll=SETTLE_STABLE_POLL, timeout=SETTLE_STABLE_TIMEOUT):
    """等结算页「入场动画」结束：连续 need 次都读到标题才算稳定。

    等不到也返回 False 让调用方照原节奏尝试（不在这里无限等，也不直接判失败）。
    """
    hits = 0
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _settlement_visible(context):
            hits += 1
            if hits >= need:
                return True
        else:
            hits = 0
        time.sleep(poll)
    log.warning("扫荡：%.1fs 内没读到结算页连续 %d 次（入场动画未稳），按当前状态继续尝试关闭",
                timeout, need)
    return False


def _handle_exit_confirm(context, tag):
    """按 BACK 之前先处理系统级「确认退出？」弹窗，返回三态。

    结算页关掉后再按一下 BACK 会落到主界面、正好按出这个弹窗；它一出现，三个
    返回模板全不中、自环耗尽 —— 任务卡死还不报错。所以每次按 BACK 前都要先探：
      CLEAR  → 没有弹窗，可以按；
      CLOSED → 弹窗刚按账本里的取消点关掉，这一下不要按 BACK；
      FAILED → 截图/识别读不到，或点了取消仍关不掉：留帧 + 记错误，调用方必须
               让本轮明确失败，既不盲按也不循环重试。
    """
    spec = ui_common.MASK_SPECS.get(EXIT_CONFIRM_PRESET)
    if not spec:
        _save_frame(context, f"{EXIT_MASK_LABEL}_{tag}")
        log.error("扫荡：ui_common.MASK_SPECS 里没有 %s，无法安全按返回键", EXIT_CONFIRM_PRESET)
        return EXIT_MASK_FAILED
    try:
        image = _shot(context)
        box, detail = _probe_preset(context, image, EXIT_CONFIRM_PRESET)
    except Exception as exc:
        try:
            _save_frame(context, f"{EXIT_MASK_LABEL}_{tag}")
        except Exception:
            log.warning("扫荡：探测失败时留帧也失败", exc_info=True)
        log.error("扫荡：「确认退出？」探测失败（%s），不知道屏幕上有没有弹窗：%s", tag, exc)
        return EXIT_MASK_FAILED
    if box is None:
        return EXIT_MASK_CLEAR
    log.info("扫荡：检测到「确认退出？」（%s，框=%s，识别=%s），先点取消", tag, box, detail)
    try:
        ok, why = _close_mask(context, EXIT_CONFIRM_PRESET, spec)
    except Exception as exc:
        ok, why = False, f"关闭异常：{exc}"
    if ok:
        log.info("扫荡：「确认退出？」已关闭（%s）：%s", tag, why)
        return EXIT_MASK_CLOSED
    path = _save_frame(context, f"{EXIT_MASK_LABEL}_{tag}", image)
    log.error("扫荡：「确认退出？」关不掉（%s）：%s；证据帧=%s", tag, why, path)
    return EXIT_MASK_FAILED


def _close_settlement(context):
    """按返回键关掉「扫荡成功」结算页：等页面稳定 → 按一次 → 轮询等消失 → 仍可见才再按。

    最多 SETTLE_CLOSE_MAX_PRESS(3) 次；每次按之前都重新确认结算态仍可见，
    并且先探一次「确认退出？」（P-183）：命中就先关掉再回到循环重判，不再连按。
    每次按完仍可见就留一帧（P-202：上一版只留一句话，无法判断是「BACK 被入场动画
    吞掉」还是「页面根本没变」）；读不到/关不掉 → 留帧后返回 False，不许
    「点了就算成功」，也不许无限重试。
    """
    presses = 0
    closes = 0
    while presses < SETTLE_CLOSE_MAX_PRESS:
        visible, image, texts = _settlement_snapshot(context)
        if not visible:
            return True
        if presses == 0 and closes == 0:
            _wait_settlement_stable(context)
        state = _handle_exit_confirm(context, "settle")
        if state == EXIT_MASK_FAILED:
            log.error("扫荡：关结算页时「确认退出？」处理失败，本轮不再按返回键")
            return False
        if state == EXIT_MASK_CLOSED:
            closes += 1
            if closes > SETTLE_CLOSE_MAX_CLOSE:
                _save_frame(context, f"{EXIT_MASK_LABEL}_settle_loop")
                log.error("扫荡：「确认退出？」关结算页时反复出现（已关 %d 次），停止重试", closes)
                return False
            continue
        context.tasker.controller.post_press_key(4).wait()
        presses += 1
        if _wait_settlement_gone(context):
            return True
        frame = _save_frame(context, f"kagawa_settle_press{presses}")
        log.info("扫荡：第 %d 次返回键后结算页仍在（ROI 文字=%s），证据帧=%s",
                 presses, texts, frame)
    path = _save_frame(context, "kagawa_settle_still_visible")
    log.warning("扫荡：按 %d 次返回键仍能看到结算页；证据帧=%s",
                SETTLE_CLOSE_MAX_PRESS, path)
    return False


def _activity_home_visible(context, image):
    """活动首页判据：模板命中「前往祭典」按钮，或 OCR 读到该文案。"""
    x, y, w, h = (int(v) for v in ACTIVITY_HOME_ROI)
    reco = context.run_recognition(
        "KagawaActivityHome", image,
        pipeline_override={"KagawaActivityHome": {
            "recognition": "TemplateMatch",
            "roi": [x, y, w, h],
            "template": ACTIVITY_HOME_TEMPLATE,
            "threshold": ACTIVITY_HOME_THRESHOLD,
        }})
    if getattr(reco, "best_result", None):
        return True
    return bool(_ocr_items(context, image, ACTIVITY_HOME_ROI,
                           "KagawaActivityHome", expected=["前往祭典"]))


def _page_layer(context):
    """当前页面层级：settlement / festival / activity / unknown。

    只服务于「这一刻还该不该补按返回键」，不参与扫荡流程的成功判据。
    """
    image = _shot(context)
    if _settlement_visible_from(context, image):
        return "settlement"
    if _ocr_items(context, image, FESTIVAL_PAGE_ROI, "KagawaFestivalPage",
                  expected=["普通模式", "困难模式", "排行榜"]):
        return "festival"
    if _ocr_items(context, image, ACTIVITY_PAGE_ROI, "KagawaActivityPage",
                  expected=["活动探索"]):
        return "activity"
    if _activity_home_visible(context, image):
        return "activity"
    return "unknown"


@AgentServer.custom_action("kagawa_sweep_config")
class KagawaSweepConfig(CustomAction):
    """读界面「扫荡次数/把票用完」并存起来，供后面判「要不要扫」和设次数用。

    custom_action_param: {"count": "N", "until_empty": "true|false"}
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            param = json.loads(argv.custom_action_param or "{}") or {}
            raw = str(param.get("count") or "").strip()
            want = int(raw) if raw.isdigit() else 0
            until_empty = str(param.get("until_empty") or "").strip().lower() in ("true", "1", "yes")
            _SWEEP.update({"want": want, "until_empty": until_empty, "set": 0, "max": 0,
                           "now": None, "per": 0, "left": None, "degraded": False,
                           "done": 0, "rounds": 0, "reason": None, "stop": None,
                           "degrade": None, "panel_default": False,
                           "panel_warned": False, "cost": 0})
            log.info("扫荡配置：次数=%d 用完票=%s", want, until_empty)
        except Exception:
            log.exception("扫荡配置解析异常：按失败停止任务")
            context.tasker.post_stop()
            return False
        return True


@AgentServer.custom_recognition("kagawa_sweep_wanted")
class KagawaSweepWanted(CustomRecognition):
    """要不要走扫荡链：用完票，或次数 > 0。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if _SWEEP.get("until_empty") or (_SWEEP.get("want") or 0) > 0:
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail=dict(_SWEEP))
        log.info("扫荡配置：次数=0 且未勾选用完票，跳过扫荡、回开战流程")
        return None


@AgentServer.custom_recognition("kagawa_sweep_ready")
class KagawaSweepReady(CustomRecognition):
    """次数已经设到 ≥1（或已确认沿用面板默认）才允许点确认。

    P-235：用完票模式沿用面板默认，面板次数可能推不出（set=None），
    此时 panel_default=True 就放行——否则会把「全部」的扫荡拦死、一次都不扫。
    """

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if (_SWEEP.get("set") or 0) > 0 or _SWEEP.get("panel_default"):
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail=dict(_SWEEP))
        return None


@AgentServer.custom_action("kagawa_sweep_count")
class KagawaSweepCount(CustomAction):
    """在扫荡弹窗里把次数设成用户要的值 / 可扫上限（参数在 kagawa_sweep_config 里已存好）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            _set_sweep_count(context, _SWEEP.get("want") or 0, bool(_SWEEP.get("until_empty")))
        except Exception:
            log.exception("扫荡设次数异常：按失败停止任务")
            context.tasker.post_stop()
            return False
        return True


@AgentServer.custom_action("kagawa_sweep_round_ok")
class KagawaSweepRoundOk(CustomAction):
    """一轮扫荡结算成功：关掉结算页并累计实际扫荡次数。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        closed = False
        try:
            closed = _close_settlement(context)
        except Exception:
            log.warning("关闭扫荡结算页失败", exc_info=True)
        if not closed:
            # P-183：结算页没关掉就不要继续下一轮（否则下一轮从错误页面开始、
            # 一路点空还报成功）。明确失败，由任务详情看到原因。
            log.error("扫荡：第 %d 轮结算后结算页未关掉，按失败结束，不再继续下一轮",
                      int(_SWEEP.get("rounds") or 0) + 1)
            return False
        set_n = int(_SWEEP.get("set") or 0)
        degraded = bool(_SWEEP.get("degraded"))
        panel_default = bool(_SWEEP.get("panel_default"))
        unknown = False
        if degraded:
            step = 1
        else:
            step = set_n
        if step <= 0:
            # P-235：沿用面板默认但次数推不出时，只能按 1 次记账——但必须写明，
            # 不能让「实际扫荡 N 次」看起来像准数。
            step = 1
            unknown = not degraded
        _SWEEP["done"] = int(_SWEEP.get("done") or 0) + step
        _SWEEP["rounds"] = int(_SWEEP.get("rounds") or 0) + 1
        tags = []
        if degraded:
            tags.append("（降级单次）")
        elif panel_default:
            tags.append("（面板默认 %s 次，不调次数）"
                        % (set_n if set_n > 0 else "?"))
        if unknown:
            tags.append("（次数未读出，按 1 次记账）")
        log.info("扫荡：第 %d 轮结算成功，本轮 %d 次，累计 %d 次%s",
                 _SWEEP["rounds"], step, _SWEEP["done"], "".join(tags))
        return True


@AgentServer.custom_recognition("kagawa_sweep_more")
class KagawaSweepMore(CustomRecognition):
    """一轮结算后是否再扫：用完票模式扫到票不够为止，降级模式按轮循环。"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        if _SWEEP.get("stop"):
            return None
        rounds = int(_SWEEP.get("rounds") or 0)
        if rounds >= SWEEP_MAX_ROUNDS:
            _SWEEP["stop"] = f"扫荡循环达到 {SWEEP_MAX_ROUNDS} 轮上限"
            log.warning("扫荡：%s", _SWEEP["stop"])
            return None
        if _SWEEP.get("until_empty"):
            # P-235：用完票模式每轮结算后重开弹窗，先读顶部券数（或上一轮按钮的
            # 「入场券-N」）判断还能不能开下一轮；读不出才退到上一轮的预计剩余。
            per = int(_SWEEP.get("per") or 0)
            cost = int(_SWEEP.get("cost") or 0)
            tickets = _sweep_until_empty_tickets(context)
            stop = _sweep_until_empty_stop(tickets, per, cost)
            if stop is None and tickets is None:
                left = _SWEEP.get("left")
                if left is not None and left <= 0:
                    stop = f"用完票：上一轮后预计剩余 {left} 张，停止"
            if stop:
                _SWEEP["stop"] = stop
                log.info("扫荡：%s", stop)
                return None
            times = _SWEEP.get("set")
            if _SWEEP.get("panel_default"):
                prefix = "面板默认 %s 次（不调次数）" % (times if times else "?")
            else:
                prefix = "本轮 %s 次（显式次数）" % (times if times else "?")
            log.info("扫荡：第 %d 轮：%s，顶部券数 %s，继续",
                     rounds + 1, prefix, "?" if tickets is None else tickets)
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail=dict(_SWEEP))
        if _SWEEP.get("degraded"):
            if int(_SWEEP.get("done") or 0) < int(_SWEEP.get("want") or 0):
                log.info("扫荡：降级单次循环（目标 %s 次，已完成 %s），继续第 %d 轮",
                         _SWEEP.get("want"), _SWEEP.get("done"), rounds + 1)
                return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail=dict(_SWEEP))
            return None
        return None


@AgentServer.custom_action("kagawa_sweep_blocked")
class KagawaSweepBlocked(CustomAction):
    """扫荡没开成（弹窗打不开 / 票不足 / 次数已用完）：记录停止原因，按正常结束收尾。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        reason = "扫荡没有开成"
        dismiss = False
        try:
            param = json.loads(argv.custom_action_param or "{}") or {}
            reason = str(param.get("reason") or reason)
            dismiss = str(param.get("dismiss") or "").strip().lower() in ("true", "1", "yes")
        except Exception:
            log.warning("kagawa_sweep_blocked 参数解析失败", exc_info=True)
        _SWEEP["stop"] = reason
        log.info("扫荡：%s（本轮未扫成，累计 %d 次）", reason, _SWEEP.get("done") or 0)
        if dismiss:
            # P-173：按 BACK 前先判页面层级。已经在祭典页/活动页就不再按 ——
            # 这一下按下去会退到主界面、弹「确认退出？」，之后返回活动首页
            # 一直点空。
            layer = _page_layer(context)
            if layer in ("festival", "activity"):
                log.info("扫荡：当前已在%s，不再按返回键",
                         "祭典页" if layer == "festival" else "活动页")
            else:
                # P-183：主界面/转场在这里只能判成 unknown，这一下 BACK 正好按出
                # 系统级「确认退出？」；按之前先探一次，命中就点账本里的取消点。
                state = _handle_exit_confirm(context, "blocked")
                if state == EXIT_MASK_FAILED:
                    log.error("扫荡：按返回键前「确认退出？」处理失败，本轮明确失败")
                    return False
                if state == EXIT_MASK_CLOSED:
                    log.info("扫荡：已关闭系统级「确认退出？」弹窗，本轮不再按返回键")
                else:
                    try:
                        context.tasker.controller.post_press_key(4).wait()
                        time.sleep(0.8)
                    except Exception:
                        log.warning("关闭扫荡提示弹窗失败", exc_info=True)
        return True


@AgentServer.custom_action("kagawa_sweep_finish")
class KagawaSweepFinish(CustomAction):
    """扫荡收尾：关掉可能残留的结算页；一次都没扫成按失败结束。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        closed = False
        try:
            closed = _close_settlement(context)
        except Exception:
            log.warning("关闭扫荡结算页失败", exc_info=True)
        if not closed:
            log.error("扫荡：收尾时结算页未关掉（可能残留「确认退出？」），按失败结束")
            return False
        done = int(_SWEEP.get("done") or 0)
        if done <= 0:
            stop = str(_SWEEP.get("stop") or "")
            # P-272（2026-12-01）：进扫荡时券就不够一单，属「扫荡不了」而不是故障——
            # 面板守卫已经写清原因，这里按跳过收尾，别把整条任务判失败（用户能看到
            # 的差别是「跳过：入场券 1 张 < 一次扫荡 2 张」而不是 reco_timeout）。
            if "入场券" in stop and "<" in stop:
                log.info("扫荡：一次都没扫（%s），按跳过收尾", stop)
                diag.stage("香川大典·扫荡跳过", stop, result="skip")
                return True
            _fail(context, _SWEEP.get("reason") or _SWEEP.get("stop") or "一次都没有扫荡成功")
            return False
        want = _SWEEP.get("want")
        if want is not None and not _SWEEP.get("until_empty"):
            want = int(want)
            if done == want:
                finish_reason = _SWEEP.get("stop") or "按目标次数完成"
                log.info("扫荡完成：实际扫荡 %d 次（按目标次数完成；目标=%d，用完票=%s，降级=%s），停止原因：%s",
                         done, want, _SWEEP.get("until_empty"), _SWEEP.get("degraded"), finish_reason)
            elif done < want:
                finish_reason = _SWEEP.get("stop") or f"未达目标次数（实扫 {done}/{want} 次）"
                log.warning("扫荡未达目标次数：实扫 %d/%d 次（用完票=%s，降级=%s），停止原因：%s",
                            done, want, _SWEEP.get("until_empty"), _SWEEP.get("degraded"), finish_reason)
            else:
                finish_reason = _SWEEP.get("stop") or f"超扫告警（实扫 {done} 次，目标 {want} 次）"
                log.error("扫荡超扫告警：实扫 %d 次，目标 %d 次（用完票=%s，降级=%s），停止原因：%s",
                          done, want, _SWEEP.get("until_empty"), _SWEEP.get("degraded"), finish_reason)
        else:
            log.info("扫荡完成：实际扫荡 %d 次（目标=%s，用完票=%s，降级=%s），停止原因：%s",
                     done, want, _SWEEP.get("until_empty"),
                     _SWEEP.get("degraded"), _SWEEP.get("stop") or "正常停止")
        return True


# ---------------- 推关子功能状态（全通自动关闭） ----------------

# 状态落在运行目录的 config/ 下：dev 跑在 MCC_Framework、打包后跑在 dist/B，
# 两边都有 config/，下次启动即可读到「推关已被自动关闭」。
_PUSH = {"closed": False, "closed_at": None}


def _push_state_file():
    return Path(os.environ.get("KAGAWA_STATE_DIR", "config")) / "kagawa_push_state.json"


def _load_push_state():
    try:
        path = _push_state_file()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8")) or {}
            _PUSH.update({"closed": bool(data.get("push_auto_closed")),
                          "closed_at": data.get("closed_at")})
    except Exception:
        log.warning("推关：状态文件读取失败，按未关闭处理", exc_info=True)


def _save_push_closed():
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        path = _push_state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"push_auto_closed": True, "closed_at": stamp},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
        _PUSH.update({"closed": True, "closed_at": stamp})
        log.info("推关：确认全部通关，自动关闭推关子功能（%s）并写入 %s", stamp, path)
    except Exception:
        log.warning("推关：状态写入失败，下次仍会跑推关", exc_info=True)


@AgentServer.custom_action("kagawa_push_state")
class KagawaPushState(CustomAction):
    """读取「推关是否已被全通自动关闭」，供本次推关门禁判断。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            _load_push_state()
            log.info("推关：子功能状态=%s%s", "已自动关闭" if _PUSH["closed"] else "开启",
                     f"（{_PUSH['closed_at']} 全部通关）" if _PUSH["closed"] else "")
        except Exception:
            log.exception("推关：状态读取异常，按失败停止任务")
            context.tasker.post_stop()
            return False
        return True


@AgentServer.custom_recognition("kagawa_push_wanted")
class KagawaPushWanted(CustomRecognition):
    """本次是否真的跑推关：选了全自动且没有被「全通自动关闭」。

    custom_recognition_param: {"mode": "full|none"}
    """

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        try:
            param = json.loads(argv.custom_recognition_param or "{}") or {}
        except Exception:
            param = {}
        mode = str(param.get("mode") or "none").strip().lower()
        if mode != "full":
            return None
        if _PUSH.get("closed"):
            log.info("推关：子功能已被自动关闭（%s 全部通关），本次跳过推关，只跑勾选的扫荡",
                     _PUSH.get("closed_at") or "上次")
            return None
        log.info("推关：门禁通过，本次按全自动执行")
        return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail=dict(_PUSH))


@AgentServer.custom_action("kagawa_push_done")
class KagawaPushDone(CustomAction):
    """推关确认全部通关后调用：持久化「推关自动关闭」，供下次运行跳过。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        kind = _STATE.get("kind")
        last = _STATE.get("last_num")
        if kind in ("end", "challenge") or last == LAST_NORMAL_STAGE:
            _save_push_closed()
        else:
            log.info("推关：流程以 kind=%s 收尾，未确认全部通关，不自动关闭推关", kind)
        return True


@AgentServer.custom_action("kagawa_fail")
class KagawaFail(CustomAction):
    """通用失败出口：把 custom_action_param.reason 写进日志并停止任务。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        reason = "不可打"
        try:
            param = json.loads(argv.custom_action_param or "{}") or {}
            reason = str(param.get("reason") or reason)
        except Exception:
            log.warning("kagawa_fail 参数解析失败", exc_info=True)
        _fail(context, reason)
        return False
