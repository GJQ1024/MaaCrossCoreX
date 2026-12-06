# -*- coding: utf-8 -*-
"""历战试炼：任务奖励读取 → 缺口计划 → 难度推进（CustomAction 集合）。

这里只做三件别处不该重复的事：

1. **任务奖励页解析**（parse_reward_rows）。真帧取证（tools/fixtures/lastwar/）：
   一屏 4 行、行距≈126；阵营任务文案是
   「使用至少两名山脉阵营的队员通过普通级别的挑战」，进度 N/M 在 x≈568–605。
   行不按屏幕槽位切，而是按**标题锚点**切：一张卡从它标题中心上方 CARD_TITLE_OFFSET
   起、到下一条标题上方同一偏移止，进度只在这一段里配对（列表滚到哪都不改变配对结果）。
   「通关当期历战试炼5次」这类非阵营行必须在归并进度之前剔除，绝不能把它的 2/5、3/5
   粘到阵营行上——2026-11-29 11:53 真机就是这么把 3/5 读成「山脉·普通 0/1 → 3/1」的。

2. **缺口计划**（plan）。普通/困难各需 2 名该阵营角色、地狱需 1 名（NEED_CHARS），
   页面上的 M 是任务本身的完成次数（真帧是 1，不是人数）。同一阵营三档连排 =
   用户口径「一次换人连打 3 个难度」；三档打完才换下一个阵营。

3. **难度推进**（lastwar_pick_difficulty）。旧实现靠锁定模板 index 1 找「锁左边那一档」，
   三档全解锁时只剩 1 把锁 ⇒ index 越界 ⇒ 20s 超时。这里改成「难度 tab 文字中心 + 右侧
   锁框白像素占比」：先判该档是否锁定，锁着就按能打到的最高档收口并写可读原因，不许盲点；
   挑战档永不入选（锁图标不遮「挑战」两字，OCR 判据会假阳性）。

注册方式：导入即 AgentServer.custom_action 注册（ui_mask / alien_shop 先例）。
"""

from __future__ import annotations

import importlib
import json
import logging
import re
import time
from pathlib import Path

import diag
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

log = logging.getLogger("laa.lastwar")

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "logs" / "lastwar_state.json"
DEBUG_DIR = ROOT / "debug" / "lastwar"

# ---------------------------------------------------------------- 领域常量

FACTIONS = ("山脉", "乐团", "不朽", "气象", "虫洞", "灭刃")
DIFFICULTIES = ("普通", "困难", "地狱")
CHALLENGE = "挑战"
#: 该阵营需要的队员人数（普通/困难「至少两名」，地狱「至少一名」）。
NEED_CHARS = {"普通": 2, "困难": 2, "地狱": 1}
#: 换队调用契约里传给 lastwar_team.request_team 的 need。
TEAM_NEED = 2

#: 任务奖励页按「标题锚点」切卡片带的两个参数：卡片上沿＝标题中心 - CARD_TITLE_OFFSET，
#: 下一条标题中心上方同一偏移就是本卡下沿；末张卡往后再兜 CARD_TAIL_EXTRA。
#: 不用固定屏幕行带：进度小字比标题低约 38px、卡片节距约 124px，列表只要滚过一屏的一半，
#: 固定行带就会把「通关当期历战试炼 3/5」配给「山脉·普通」
#: （2026-11-29 11:53 真帧 dist/B/debug/lastwar/verify_no_gain_20261129_115330.png）。
CARD_TITLE_OFFSET = 30
CARD_TAIL_EXTRA = 160
#: 进度 N/M 的 x 范围（真帧 568–605）。
PROGRESS_X = (560, 615)
PROGRESS_RE = re.compile(r"^(\d+)\s*/\s*(\d+)$")
MAIN_RE = re.compile(r"使用至少(两名|一名)(\S+?)阵营的队员通过(普通|困难|地狱)级别")
CHALLENGE_RE = re.compile(r"使用至少(?:两名|一名)(\S+?)阵营的队员通过挑战级别")
NON_FACTION_HINT = "通关当期历战试炼"
#: 卡片右列的「完成标记」。真机 2026-11-30 21:44 复算证明：列表第一张卡的进度小字会被 OCR
#: 读成片段（帧 rps_1.png 里「山脉·普通」读成 `/1`，box 16×12，正常是 20×16），于是整行
#: 被当成「缺进度」按 0/1 推进 —— 明明 1/1 已完成，却白打一场。游戏对完成的卡一定打
#: 「已完成」/「已领取」标记（x≈1068），它比小字更可靠，所以带内有标记就按完成算。
DONE_WORDS = ("已完成", "已领取", "已达成")
DONE_X_MIN = 900
#: 进度读成片段（`/1`、`1/`、`1`）的证据：不算读全，但要写进忽略原因，别静默丢。
FRAGMENT_RE = re.compile(r"^\d{0,3}\s*/\s*\d{0,3}$")

#: 难度 tab 文字中心（1280×720 基准，真帧实测）。
TAB_CENTERS = {
    "普通": (357, 625),
    "困难": (478, 625),
    "地狱": (597, 625),
    "挑战": (718, 625),
}
#: 锁定判据：tab 中心右侧 +25 起 30×25 的框（真帧锁 x=中心+28..+51，y 607–631）。
LOCK_DX = 25
LOCK_TOP = 607
LOCK_W = 30
LOCK_H = 25
WHITE_LEVEL = 200
LOCK_WHITE_RATIO = 0.15

#: 难度详情页右上角「关卡名 + 难度」标题带，用来复核点中的是哪一档。
TITLE_ROI = [860, 60, 300, 40]

#: 关卡详情页页面断言（唯一能读难度锁的页面；2026-11-28 23:23 真帧 .tmp/p237d/06_detail.png 实测）：
#: 主信号＝底部大字「难度选择」（离线 OCR 0.992，box [453,533,174,51]）；
#: 兜底＝四档 tab 文字（普通/困难/地狱/挑战，至少 2 个可读才认）。
#: 两条都认不到就按「不在关卡详情页」处理：不读锁、不盲判、不盲点。
DETAIL_ANCHOR_ROI = [430, 510, 220, 80]
DETAIL_ANCHOR_WORD = "难度选择"
DETAIL_TAB_ROI = [300, 600, 500, 60]
DETAIL_TAB_WORDS = ("普通", "困难", "地狱", "挑战")
DETAIL_TAB_MIN = 2

#: 换队失败后的恢复：把页面从队伍页/编队页退回关卡详情页（失败则落 task_fail）。
#: 返回点＝游戏内左上返回箭头（真帧 07_team.png / 08_after_card.png 实测中心 80,46）；
#: 只允许在「确认是队伍页或编队页」时点，绝不盲点返回键（P-237c 前车之鉴）。
DETAIL_BACK_POINT = (80, 46)
DETAIL_RECOVER_MAX = 3
DETAIL_RECOVER_SETTLE = 1.2
#: 编队页锚点（与 lastwar_team 的 TEAM_PANEL_ROI 同源）。
FORMATION_BACK_ANCHOR_ROI = [47, 544, 87, 80]
FORMATION_BACK_ANCHOR_WORD = "清空队伍"
#: 队伍页锚点（与 pipeline 历战试炼-队伍页 同源；真帧 07_team.png「开始行动」0.999）。
TEAM_PAGE_ROI = [915, 614, 316, 85]
TEAM_PAGE_WORD = "开始行动"

OCR_NODE = "LastwarRewardOCR"
OCR_THRESHOLD = 0.2
FULL_SCREEN_ROI = [0, 0, 1280, 720]
#: 滚屏读任务的次数上限（一屏 4 行，19 条任务约 5 屏；留余量）。
MAX_SCROLLS = 8
SCROLL_FROM = (640, 560)
SCROLL_TO = (640, 250)
SCROLL_MS = 500
SCROLL_SETTLE = 0.4
#: 采集任务奖励前先把列表拽回顶部（向「下」拽 250→560）。卡片带按标题锚点切，本身不怕滚动；
#: 但列表不在顶部时第一张卡只剩半截，它的进度会读空（读成 0/1），计划就会多打一场。
SCROLL_TOP_FROM = (640, 250)
SCROLL_TOP_TO = (640, 560)
#: 回顶最多拽几次。2026-11-30 19:06 真机：列表滚到底时 4 次拽不回顶部，回顶后
#: 第一帧顶部被裁，已完成（1/1）的「山脉·普通」被配成 0/1，复查把打赢的一场判成失败。
#: 现在按「再拽一帧画面不动」判定到顶，上限 10 次兜底。
SCROLL_TOP_SWIPES = 4
SCROLL_TOP_MAX = 10
#: 列表拽到底后，最后一张卡的进度小字会被屏幕下沿裁掉（真机 2026-11-30 20:00：
#: 「山脉·普通」标题在 y=622、进度在 y>720 之外，整屏 OCR 只有标题与「已完成」）。
#: 到底后反拽这么多像素（内容往下走），把那张卡的进度条露出来补读一次。
REVEAL_FROM = (640, 330)
REVEAL_TO = (640, 330 + 190)
REVEAL_MS = 400
#: 复查同一次读数「没涨」时先回顶重读一遍再判失败：回顶失误/半截帧只该多花一次读，
#: 不该把已经 +1 的战绩判成没计入（真没计入时第二遍仍是原数，判据不变）。
VERIFY_READ_TRIES = 2

#: 换队模块契约（另一名子代理实现，这里只调用）。
TEAM_MODULE_NAMES = ("agent.lastwar_team", "lastwar_team")
TEAM_ENTRY_FALLBACK = "历战试炼_编队换人"
#: 未显式勾「可换人格子」时的兜底格子（左上两格），会在面板上留一行 warn。
MAX_BATTLES = 18  # 6 阵营 × 3 档：超过这个数还打不完，说明有漏洞在空转，停下交人工


# ================================================================ 解析层


def _box_of(line):
    box = line.get("box") or line.get("position") or line.get("rect")
    if not box or len(box) < 4:
        return None
    try:
        return tuple(int(v) for v in box[:4])
    except (TypeError, ValueError):
        return None


def _card_bounds(anchors):
    """按标题锚点算出每张卡的 y 区间 [上沿, 下沿)，与列表滚到哪无关。"""
    bounds = []
    for idx, anchor in enumerate(anchors):
        top = anchor["y"] - CARD_TITLE_OFFSET
        if idx + 1 < len(anchors):
            bottom = anchors[idx + 1]["y"] - CARD_TITLE_OFFSET
        else:
            bottom = anchor["y"] + CARD_TAIL_EXTRA
        bounds.append((top, bottom))
    return bounds


#: 「通关当期历战试炼X次」是**非阵营行**，不进 rows（阵营计划不能用它）；
#: 但「做阵营通关任务＝关」时它是唯一判据，所以单独解析：进度小字比标题低约 38px，
#: 真帧（fixtures/lastwar/reward_page_1.png）标题 cy=213、进度 cy=251，卡片节距 124。
CLEAR_PROGRESS_DELTA = (15, 85)

#: 任务奖励页自己的锚点：标题「任务奖励」（真帧 on_error/2026.11.29-13.43.46 对照，标题中心 y≈78）。
#: 复查前必须先确认真在这个页面上——战斗结算页刚点掉时，点「任务目标」会被转场动画吞掉，
#: 于是复查在关卡详情页上滚屏读空（真机 2026-11-29 13:43 就这样误报「找不到计数行」）。
#: 真机 2026-11-29 14:10 又一课：从「任务目标」按钮进的任务奖励页，标题在 (86,97)-(275,135)，
#: 中心 y≈116，比旧的 [70,52,260,56]（y 上限 108）低 8 px 就整条读不到——6 次重试全判「不在奖励页」，
#: 而留的帧上「任务奖励」四个字清清楚楚。所以这条 ROI 要宽到能同时覆盖两种入口的标题位置。
REWARD_PAGE_TITLE_ROI = [60, 40, 340, 130]
REWARD_PAGE_TITLE_WORD = "任务奖励"
REWARD_OPEN_POINT = (113, 619)
#: 真机 2026-11-29 14:00 教训：点掉结算页后有一段**黑屏转场**（约 4 s），2 次 × 1.4 s 只等
#: 2.8 s，两次都打在转场上，第三次就放弃了——放弃那一瞬间详情页才出来（on_error 帧正是详情页）。
#: 转场里 OCR 读不到任何字，所以只能靠「多等几轮」而不是「多点几次」。
REWARD_OPEN_TRIES = 6
REWARD_OPEN_SETTLE = 1.4


def parse_clear_counter(lines):
    """读「通关当期历战试炼X次」那一行的进度。

    返回 {"cur","need","text","tiers":[...]} / {"cur":None,...,"partial":True} / None。

    真机 2026-11-29 13:43 的任务奖励页同屏有 **三档** 标题（1次 / 3次 / 5次），旧的「只认第一条
    标题 + 在它下方找 N/M」会同时读到三组 1/1、3/3、5/5 而判歧义。现在按档收集：
    - 每一档标题只认它自己卡片带内的那个 N/M（带界同 parse_reward_rows：标题中心 -30 … +160）；
    - 主值取 **need 最大的那一档**（大档包含小档，进度最靠前）；
    - 每一档都留在 tiers 里，供 _verify_counter 挑「还能 +1 的那一档」做判据；
    - 任一档同带读到两个 N/M → 整体 ambiguous，不任取。

    与 parse_reward_rows 解耦：这里只认非阵营行，并且**绝不让它的 N/M 参与阵营行判定**
    （2026-11-29 11:53 的「0/1 → 3/1」就是那条路的错）。
    """
    tiers = []
    ambiguous = []
    for line in lines or []:
        text = str(line.get("text") or "").strip()
        if NON_FACTION_HINT not in text:
            continue
        box = _box_of(line)
        if box is None:
            continue
        tiers.append({"y": box[1] + box[3] // 2, "text": text})
    if not tiers:
        return None

    parsed = []
    for tier in tiers:
        low = tier["y"] + CLEAR_PROGRESS_DELTA[0]
        high = tier["y"] + CLEAR_PROGRESS_DELTA[1]
        found = []
        for line in lines or []:
            text = str(line.get("text") or "").strip()
            pm = PROGRESS_RE.match(text)
            if not pm:
                continue
            box = _box_of(line)
            if box is None or not (PROGRESS_X[0] <= box[0] <= PROGRESS_X[1]):
                continue
            center_y = box[1] + box[3] // 2
            if low <= center_y <= high:
                found.append(
                    {"text": text, "cur": int(pm.group(1)), "need": max(1, int(pm.group(2)))}
                )
        if not found:
            continue
        if len(found) > 1:
            ambiguous.append({"text": tier["text"], "progress": [item["text"] for item in found]})
            continue
        parsed.append(
            {
                "text": tier["text"],
                "cur": found[0]["cur"],
                "need": found[0]["need"],
                "progress_text": found[0]["text"],
            }
        )

    if ambiguous:
        # 同一档标题下读到两个 N/M：不任取，交上层 abort 留帧
        return {"ambiguous": ambiguous, "text": tiers[0]["text"]}
    if not parsed:
        # 一档的进度小字都没读出来：按「未读到」交上层处理，不能当成已完成
        return {"cur": None, "need": None, "text": tiers[0]["text"], "partial": True}

    parsed.sort(key=lambda item: item["need"])
    main = parsed[-1]
    return {
        "cur": main["cur"],
        "need": main["need"],
        "text": main["text"],
        "progress_text": main["progress_text"],
        "tiers": parsed,
    }


def merge_counter(older, newer):
    """合并多屏读到的「通关当期历战试炼X次」各档（同一档取较大的 cur）。

    任务奖励页一屏放不下时，1次/3次/5次 会分散在不同屏；只留最后一屏的档会让复查
    基线缺档（真机 2026-11-29 13:43 三档同屏，但滚动后不保证）。这里按 need 归并。
    """
    tiers = {}
    for source in (older, newer):
        if not source:
            continue
        items = list(source.get("tiers") or [])
        if not items and source.get("need") is not None and source.get("cur") is not None:
            items = [
                {
                    "cur": source.get("cur"),
                    "need": source.get("need"),
                    "text": source.get("text"),
                }
            ]
        for item in items:
            if item.get("need") is None or item.get("cur") is None:
                continue
            need = int(item["need"])
            cur = int(item["cur"])
            current = tiers.get(need)
            if current is None or cur > int(current["cur"]):
                tiers[need] = {
                    "cur": cur,
                    "need": need,
                    "text": item.get("text") or source.get("text"),
                }
    if not tiers:
        return dict(newer or older or {})
    ordered = sorted(tiers.values(), key=lambda tier: tier["need"])
    main = ordered[-1]
    return {
        "cur": main["cur"],
        "need": main["need"],
        "text": main["text"],
        "tiers": ordered,
    }


def parse_reward_rows(lines):
    """把任务奖励页的 OCR 行切成 (rows, ignored)。

    rows: [{faction, difficulty, cur, need, need_chars, text, band, band_y}]，按卡片从上到下。
    ignored: [{text, band, reason}]——非阵营行、挑战档、材料数字、缺进度的行都在这里，
    它们不参与计划，也不许静默丢（原因必须可读）。

    为什么是「先认标题、再按标题切带」：
    - 进度小字比任务标题低约 38px，卡片节距约 124px；固定屏幕行带只要列表滚过半屏，
      标题和它自己的进度就会落进两条不同的带——真机 2026-11-29 11:53 因此读成
      「山脉·普通 0/1 → 3/1」。带由标题决定，滚多少都不影响配对。
    - 标题必须先于进度判定：否则「通关当期历战试炼 3/5」的 3/5 会先占住一条带，
      再被配给该带里的阵营行（缺陷 2 的直接成因）。
    - 同一带里读到两个 N/M 就是歧义：宁可交上层 abort 留帧，也不任取第一个。
    """
    anchors = []
    progress = []
    done_marks = []
    ignored = []

    for line in lines or []:
        text = str(line.get("text") or "").strip()
        if not text:
            continue
        box = _box_of(line)
        if box is None:
            ignored.append({"text": text, "band": None, "reason": "无坐标，无法归行"})
            continue
        center_y = box[1] + box[3] // 2

        if box[0] >= DONE_X_MIN and any(word in text for word in DONE_WORDS):
            done_marks.append({"y": center_y, "text": text})
            ignored.append({"text": text, "band": None, "reason": "完成标记"})
            continue

        cm = CHALLENGE_RE.search(text)
        if cm:
            anchors.append(
                {
                    "kind": "challenge",
                    "y": center_y,
                    "text": text,
                    "detail": "挑战难度不做（%s 阵营）" % cm.group(1),
                }
            )
            continue

        mm = MAIN_RE.search(text)
        if mm:
            faction, difficulty = mm.group(2), mm.group(3)
            if faction not in FACTIONS:
                ignored.append(
                    {"text": text, "band": None, "reason": "非阵营行（未知阵营 %r）" % faction}
                )
                continue
            anchors.append(
                {
                    "kind": "faction",
                    "y": center_y,
                    "text": text,
                    "faction": faction,
                    "difficulty": difficulty,
                }
            )
            continue

        if NON_FACTION_HINT in text:
            anchors.append(
                {
                    "kind": "non_faction",
                    "y": center_y,
                    "text": text,
                    "detail": "非阵营行（%s）" % NON_FACTION_HINT,
                }
            )
            continue

        pm = PROGRESS_RE.match(text)
        if pm and PROGRESS_X[0] <= box[0] <= PROGRESS_X[1]:
            progress.append(
                {
                    "y": center_y,
                    "x": box[0],
                    "text": text,
                    "cur": int(pm.group(1)),
                    "need": max(1, int(pm.group(2))),
                }
            )
            continue

        if FRAGMENT_RE.match(text) and PROGRESS_X[0] <= box[0] <= PROGRESS_X[1]:
            ignored.append(
                {"text": text, "band": None, "reason": "进度被读成片段（按未读全处理）"}
            )
            continue

        if text.isdigit():
            ignored.append({"text": text, "band": None, "reason": "材料数字"})
            continue

        ignored.append({"text": text, "band": None, "reason": "非阵营或页面装饰"})

    anchors.sort(key=lambda item: item["y"])
    bounds = _card_bounds(anchors)
    buckets = [[] for _ in anchors]
    for entry in progress:
        hit = None
        for idx, (top, bottom) in enumerate(bounds):
            if top <= entry["y"] < bottom:
                hit = idx
                break
        if hit is None:
            ignored.append(
                {
                    "text": entry["text"],
                    "band": None,
                    "reason": "进度 %s（y=%d）不在任何卡片带内（列表顶部可能裁掉一行）"
                    % (entry["text"], entry["y"]),
                }
            )
            continue
        buckets[hit].append(entry)

    rows = []
    for idx, anchor in enumerate(anchors):
        entries = buckets[idx]
        if anchor["kind"] != "faction":
            ignored.append({"text": anchor["text"], "band": idx, "reason": anchor["detail"]})
            for entry in entries:
                ignored.append(
                    {
                        "text": entry["text"],
                        "band": idx,
                        "reason": "「%s」不是阵营行，它的进度不参与判定" % anchor["text"][:12],
                    }
                )
            continue

        difficulty = anchor["difficulty"]
        band_top, band_bottom = bounds[idx]
        done_word = None
        for mark in done_marks:
            if band_top <= mark["y"] < band_bottom:
                done_word = mark["text"]
                break

        row = {
            "faction": anchor["faction"],
            "difficulty": difficulty,
            "need_chars": NEED_CHARS[difficulty],
            "text": anchor["text"],
            "band": idx,
            "band_y": list(bounds[idx]),
        }
        if done_word:
            # 带内有「已完成/已领取」：进度小字读丢或读成片段也按完成算（真帧 rps_1.png：
            # 小字读成 `/1`，标记却是「已完成」，行其实是 1/1）
            row["cur"], row["need"] = 1, 1
            row["done_mark"] = done_word
            if entries and any(entry["cur"] < 1 for entry in entries):
                ignored.append(
                    {
                        "text": anchor["text"],
                        "band": idx,
                        "reason": "进度小字读成 %s，带内有「%s」，按完成算"
                        % ([entry["text"] for entry in entries], done_word),
                    }
                )
            rows.append(row)
            continue

        if not entries:
            # 进度小字没读出来：按「未完成」推进（宁可多打一场，也别把没做的任务当已完成）
            row["cur"], row["need"] = 0, 1
            row["partial"] = True
            ignored.append(
                {"text": anchor["text"], "band": idx, "reason": "缺进度（按未完成推进）"}
            )
        elif len(entries) > 1:
            texts = [entry["text"] for entry in entries]
            row["cur"], row["need"] = None, None
            row["ambiguous"] = texts
            ignored.append(
                {
                    "text": anchor["text"],
                    "band": idx,
                    "reason": "同一行读到 %d 个进度 %s（带 y=%d..%d，不任取第一个）"
                    % (len(texts), texts, bounds[idx][0], bounds[idx][1]),
                }
            )
        else:
            row["cur"], row["need"] = entries[0]["cur"], entries[0]["need"]
        rows.append(row)

    return rows, ignored


def merge_rows(*row_lists):
    """按 (阵营, 难度) 合并多屏结果；进度取较大值（只会递增）。

    歧义读数（同一带里读到两个 N/M，cur/need 为 None）在合并里是「粘住」的：
    只要有一条读数歧义，合并结果就保持歧义并带上候选文本，让下层 abort 时能写出读到什么；
    None 也绝不参与比大小——否则 max(0, 3) 会把「3/5 被配给阵营行」抹平成正常读数，
    正是缺陷 2 的表象。
    """
    merged = {}
    order = []
    for rows in row_lists:
        for row in rows or []:
            key = (row.get("faction"), row.get("difficulty"))
            if key not in merged:
                merged[key] = dict(row)
                order.append(key)
                continue
            old = merged[key]
            ambiguous = list(old.get("ambiguous") or [])
            for item in row.get("ambiguous") or []:
                if item not in ambiguous:
                    ambiguous.append(item)
            if ambiguous:
                old["ambiguous"] = ambiguous
                old["cur"], old["need"] = None, None
                continue
            new_cur, old_cur = row.get("cur"), old.get("cur")
            if new_cur is None:
                continue
            if old_cur is None:
                # 先读到的是「缺进度」（cur=None）：后面这一屏读全了就得采纳，否则
                # 补扫/补读读到的 1/1 会被这条旧 None 挡掉，计划照样按 0/1 再打一场
                # （真机 2026-11-30 20:20：回顶补扫明明读到了 1/1，计划仍是 0/1）。
                if row.get("partial"):
                    continue
                old["cur"] = int(new_cur)
                old["need"] = max(1, int(row.get("need") or 1))
                old.pop("partial", None)
                if row.get("text"):
                    old["text"] = row["text"]
                continue
            old["cur"] = max(int(old_cur), int(new_cur))
            old["need"] = max(1, int(old.get("need") or row.get("need") or 1))
            if not row.get("partial"):
                old.pop("partial", None)
            if row.get("text"):
                old["text"] = row["text"]
    return [merged[key] for key in order]


def plan(rows, cap="地狱", faction_limit=6, faction_task=True):
    """把缺口行排成待做队列：同阵营三档连排，三档打完才换阵营。

    cap: 难度上限（普通/困难/地狱），超出的档不排。
    faction_limit: 单轮最多做几个阵营（只数真正有事的阵营）。
    faction_task=False: 组成任务关闭，退化为「三档各打一场」，faction 留空。
    """
    cap = cap if cap in DIFFICULTIES else DIFFICULTIES[-1]
    allowed = DIFFICULTIES[: DIFFICULTIES.index(cap) + 1]

    if not faction_task:
        return [
            {
                "faction": "",
                "difficulty": difficulty,
                "need_chars": NEED_CHARS[difficulty],
                "cur": 0,
                "need": 1,
            }
            for difficulty in allowed
        ]

    try:
        limit = max(1, int(faction_limit))
    except (TypeError, ValueError):
        limit = len(FACTIONS)

    by_faction = {}
    for row in rows or []:
        faction, difficulty = row.get("faction"), row.get("difficulty")
        if faction in FACTIONS and difficulty in DIFFICULTIES:
            by_faction.setdefault(faction, {})[difficulty] = row

    items = []
    used = 0
    for faction in FACTIONS:
        pending = []
        for difficulty in allowed:
            row = by_faction.get(faction, {}).get(difficulty)
            if row is None:
                continue
            cur = int(row.get("cur") or 0)
            need = max(1, int(row.get("need") or 1))
            if cur >= need:
                continue
            pending.append(
                {
                    "faction": faction,
                    "difficulty": difficulty,
                    "need_chars": NEED_CHARS[difficulty],
                    "cur": cur,
                    "need": need,
                }
            )
        if not pending:
            continue
        if used >= limit:
            break
        used += 1
        items.extend(pending)

    return items


# ================================================================ 难度锁判据


def tab_center(difficulty):
    if difficulty not in TAB_CENTERS:
        raise KeyError("未知难度 tab：%r" % (difficulty,))
    return TAB_CENTERS[difficulty]


def lock_roi(difficulty):
    """难度 tab 右侧锁框 ROI（1280×720 基准）。"""
    cx, _cy = tab_center(difficulty)
    return [cx + LOCK_DX, LOCK_TOP, LOCK_W, LOCK_H]


def _white_ratio(image, roi):
    import numpy as np

    arr = np.asarray(image)
    x, y, w, h = (int(v) for v in roi[:4])
    crop = arr[y : y + h, x : x + w]
    if crop.size == 0:
        return 0.0
    if crop.ndim == 3:
        crop = crop[:, :, :3]
    bright = crop.astype("float32").mean(axis=2)
    return float((bright >= WHITE_LEVEL).mean())


def lock_ratios(image):
    """四个难度 tab 的锁框白像素占比（真帧：普通 0.00，其余 ≈0.42）。"""
    return {
        difficulty: round(_white_ratio(image, lock_roi(difficulty)), 4)
        for difficulty in TAB_CENTERS
    }


def lock_states(image, ratio=LOCK_WHITE_RATIO):
    """哪个 tab 挂着锁：True=锁定。"""
    return {
        difficulty: value >= ratio for difficulty, value in lock_ratios(image).items()
    }


def highest_unlocked(image, cap="地狱", ratio=LOCK_WHITE_RATIO):
    """从 cap 往下找第一个未锁的档；全锁返回 None。"""
    cap = cap if cap in DIFFICULTIES else DIFFICULTIES[-1]
    states = lock_states(image, ratio)
    for difficulty in reversed(DIFFICULTIES[: DIFFICULTIES.index(cap) + 1]):
        if not states.get(difficulty, True):
            return difficulty
    return None


# ================================================================ 进度复查


def verify_gain(before, after, faction, difficulty, need=1):
    """战后进度必须恰好 +1；不变/回落/跳变都是失败，原因要能直接贴给用户看（含 N/M）。"""
    try:
        before = int(before or 0)
    except (TypeError, ValueError):
        before = 0
    try:
        after = int(after or 0)
    except (TypeError, ValueError):
        after = 0
    label = "%s·%s" % (faction or "（未分组）", difficulty or "（未定档）")
    try:
        need = max(1, int(need or 1))
    except (TypeError, ValueError):
        need = 1

    if after == before + 1:
        return {
            "ok": True,
            "kind": "gain",
            "reason": "%s 进度 %d/%d → %d/%d（+1）" % (label, before, need, after, need),
            "before": before,
            "after": after,
        }
    if after == before:
        kind = "no_gain"
        reason = "%s 进度未增加（%d/%d → %d/%d）：战斗没有计入任务（队长/阵营人数不符或战斗未结算）" % (
            label,
            before,
            need,
            after,
            need,
        )
    elif after < before:
        kind = "regressed"
        reason = "%s 进度回落（%d/%d → %d/%d）：读错页或任务刷新" % (
            label,
            before,
            need,
            after,
            need,
        )
    else:
        kind = "jumped"
        reason = "%s 进度跳变（%d/%d → %d/%d）：一次战斗不该 +%d，疑似读错行" % (
            label,
            before,
            need,
            after,
            need,
            after - before,
        )
    return {"ok": False, "kind": kind, "reason": reason, "before": before, "after": after}


# ================================================================ 换队契约


def load_team_module():
    """加载另一名子代理的 lastwar_team（只调用，不实现拖拽）。返回 (module, error)。"""
    errors = []
    for name in TEAM_MODULE_NAMES:
        try:
            module = importlib.import_module(name)
        except Exception as exc:  # noqa: BLE001 - 缺模块/依赖都按「拿不到」处理
            errors.append("%s: %s: %s" % (name, exc.__class__.__name__, exc))
            continue
        if not callable(getattr(module, "request_team", None)):
            errors.append("%s: 缺 request_team" % name)
            continue
        if not getattr(module, "TEAM_TASK_ENTRY", ""):
            errors.append("%s: 缺 TEAM_TASK_ENTRY" % name)
            continue
        return module, ""
    return None, "；".join(errors) or "未找到 lastwar_team 模块"


def cells_label(cells):
    """内部 0 基格子编号 → 面板/日志用的 1 基列表（勾 1/3 格就打印 [1, 3]）。"""
    return [int(c) + 1 for c in cells]


def cells_from_param(param):
    """从 custom_action_param 里取九宫格格子，返回 (内部 0 基 cells, 不可用标志)。

    输入口径：interface 的 pick_1..pick_9 与 param["cells"] 都是**面板 1 基**（1–9，左上起横行）；
    输出口径：lastwar_team 内部一律 **0 基**（0–8）。转换就发生在这里，别处不要再加减。
    没勾就是没勾：这里绝不替用户选默认格子（左上两格可能正好是别角色的位置）。
    空参数、越界、非整数、重复一律不可用（返回 bad=True，不替用户猜，也不静默丢格）。
    """
    cells = []
    for idx in range(1, 10):
        if param.get("pick_%d" % idx):
            cells.append(idx - 1)
    if cells:
        return cells, False
    raw = param.get("cells")
    if isinstance(raw, list) and raw:
        cells = []
        for value in raw:
            try:
                picked = int(value)
            except (TypeError, ValueError):
                return [], True
            if not 1 <= picked <= 9:
                return [], True
            cells.append(picked - 1)
        if len(set(cells)) != len(cells):
            return [], True
        return cells, False
    return [], True


# ================================================================ 状态与 I/O


def _default_state():
    return {
        "phase": "idle",
        "rows": [],
        "queue": [],
        "index": 0,
        "current": None,
        "team_ready_faction": "",
        "verified": [],
        "skipped": [],
        "battles": 0,
        "aborted": "",
        "options": {},
        "at": 0.0,
    }


def load_state():
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _default_state()
    state = _default_state()
    if isinstance(data, dict):
        state.update(data)
    return state


def save_state(state):
    state["at"] = time.time()
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        return True
    except OSError as exc:
        log.warning("[历战] 状态写盘失败：%s", exc)
        return False


def reset_state():
    state = _default_state()
    save_state(state)
    return state


def _param(argv):
    raw = getattr(argv, "custom_action_param", None) or "{}"
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        log.warning("[历战] custom_action_param 不是合法 JSON：%r", raw)
        return {}
    if isinstance(parsed, dict):
        return parsed
    return {}


def _image(context, argv):
    image = getattr(argv, "image", None)
    if image is not None:
        return image
    return context.tasker.controller.post_screencap().wait().get()


def _shot(context):
    return context.tasker.controller.post_screencap().wait().get()


def save_frame(image, label):
    """失败留帧：debug/lastwar/ 下，cv2 优先、PIL 兜底（同 ui_mask）。"""
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w\u4e00-\u9fff-]", "_", str(label or "frame"))
        path = DEBUG_DIR / ("%s_%s.png" % (safe, time.strftime("%Y%m%d_%H%M%S")))
        try:
            import cv2

            cv2.imwrite(str(path), image)
        except Exception:  # noqa: BLE001
            import numpy as np
            from PIL import Image

            Image.fromarray(np.asarray(image)[:, :, ::-1]).save(path)
        return str(path)
    except Exception as exc:  # noqa: BLE001 - 留帧失败不影响判据
        log.warning("[历战] 留帧失败：%s", exc)
        return ""


def _ocr_rows(context, image, roi=None):
    """一次 OCR，返回 [{text, box, score}]；异常按空结果（调用方必须自行 fail-closed）。"""
    roi = list(roi or FULL_SCREEN_ROI)
    try:
        reco = context.run_recognition(
            OCR_NODE,
            image,
            pipeline_override={
                OCR_NODE: {
                    "recognition": "OCR",
                    "roi": roi,
                    "expected": [],
                    "threshold": OCR_THRESHOLD,
                }
            },
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] OCR 异常：%s", exc)
        return []
    if not reco or not getattr(reco, "hit", False):
        return []
    rows = []
    for item in getattr(reco, "all_results", None) or []:
        box = getattr(item, "box", None)
        text = getattr(item, "text", "")
        if box is None or not text:
            continue
        rows.append(
            {
                "text": str(text),
                "box": [int(v) for v in box[:4]],
                "score": float(getattr(item, "score", 0.0) or 0.0),
            }
        )
    return rows


def reward_page_visible(context, image=None):
    """当前帧是不是任务奖励页（标题「任务奖励」在 REWARD_PAGE_TITLE_ROI 内）。

    只做一件事：给复查一条「先确认页面对不对」的闸。读帧/OCR 异常一律按「不在」返回
    （fail-closed）——在关卡详情页上滚屏读数是 2026-11-29 13:43 那次误报的直接成因。
    """
    if image is None:
        try:
            image = _shot(context)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 任务奖励页断言取帧失败：%s", exc)
            return False
    try:
        rows = _ocr_rows(context, image, REWARD_PAGE_TITLE_ROI)
    except Exception as exc:  # noqa: BLE001 - OCR 异常一律按「不在」处理
        log.warning("[历战] 任务奖励页断言 OCR 异常：%s", exc)
        return False
    for row in rows:
        if REWARD_PAGE_TITLE_WORD in str(row.get("text") or "").replace(" ", ""):
            return True
    return False


def ensure_reward_page(context, image=None, tag="reward_page_retry"):
    """复查前把页面锚定到任务奖励页，返回 (image, ok, note)。

    ok=False 表示点了 REWARD_OPEN_TRIES 次「任务目标」仍不在任务奖励页——调用方必须 abort
    并留帧，绝不在这上面滚屏读数。
    """
    if image is not None and reward_page_visible(context, image):
        return image, True, "已在任务奖励页"
    for attempt in range(1, REWARD_OPEN_TRIES + 1):
        log.info(
            "[历战] 复查前不在任务奖励页，点「任务目标」(%d,%d) 第 %d/%d 次",
            REWARD_OPEN_POINT[0],
            REWARD_OPEN_POINT[1],
            attempt,
            REWARD_OPEN_TRIES,
        )
        if not _click_point(context, *REWARD_OPEN_POINT):
            continue
        time.sleep(REWARD_OPEN_SETTLE)
        try:
            image = _shot(context)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 重开任务奖励页取帧失败：%s", exc)
            continue
        if reward_page_visible(context, image):
            log.info("[历战] 第 %d 次点击后已进入任务奖励页", attempt)
            return image, True, "点「任务目标」%d 次后进入任务奖励页" % attempt
        log.info("[历战] 第 %d 次点击后仍不在任务奖励页（多半是结算转场黑屏），继续等", attempt)
    if image is not None:
        save_frame(image, tag)
    log.warning("[历战] 点了 %d 次「任务目标」仍不在任务奖励页", REWARD_OPEN_TRIES)
    return image, False, "点了 %d 次「任务目标」仍不在任务奖励页" % REWARD_OPEN_TRIES


def detail_page_visible(context, image=None):
    """当前帧是不是关卡详情页（唯一能读难度锁的页面）。

    判据（真帧实测，2026-11-28 23:23）：
    - 主信号：「难度选择」大字 OCR（roi [430,510,220,80]，06_detail.png 0.992）；
    - 兜底：四档 tab 文字里至少认到 DETAIL_TAB_MIN 个（roi [300,600,500,60]）。
    读帧/OCR 任何异常都按「不在详情页」返回 False（fail-closed）——
    绝不在关卡列表/主页上读锁：那会把普通档判成 0.519 白占比、把可打的档全误杀。
    """
    if image is None:
        try:
            image = _shot(context)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 页面断言取帧失败：%s", exc)
            return False

    for row in _ocr_rows(context, image, DETAIL_ANCHOR_ROI):
        if DETAIL_ANCHOR_WORD in str(row.get("text") or ""):
            return True

    hits = []
    for row in _ocr_rows(context, image, DETAIL_TAB_ROI):
        text = str(row.get("text") or "")
        for word in DETAIL_TAB_WORDS:
            if word in text and word not in hits:
                hits.append(word)
    if len(hits) >= DETAIL_TAB_MIN:
        log.info("[历战] 页面断言：难度 tab 兜底命中 %s（标题未读到）", hits)
        return True
    return False


def _click_point(context, x, y):
    """点一下（失败只警告不抛，交给调用方的页面复核决定后续）。"""
    try:
        context.tasker.controller.post_click(int(x), int(y)).wait()
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 点击 (%s,%s) 失败：%s", x, y, repr(exc))
        return False


def _team_page_visible(context, image):
    """队伍页锚点：「开始行动」在不在（同 roi 在关卡详情页读到的是「开始战斗」，不会串页）。"""
    for row in _ocr_rows(context, image, TEAM_PAGE_ROI):
        if TEAM_PAGE_WORD in str(row.get("text") or "").replace(" ", ""):
            return True
    return False


def _formation_anchor_visible(context, image):
    """编队页锚点：「清空队伍」在不在（与 lastwar_team.TEAM_PANEL_ROI 同值）。"""
    for row in _ocr_rows(context, image, FORMATION_BACK_ANCHOR_ROI):
        if FORMATION_BACK_ANCHOR_WORD in str(row.get("text") or "").replace(" ", ""):
            return True
    return False


def _return_to_detail(context, image=None, label="历战换队失败后回退"):
    """把页面退回关卡详情页（队伍页/编队页 → 返回 → 关卡详情）。

    两条路径共用：换队失败后要回详情页继续决策；换队成功后也要回详情页才能选难度
    （队伍页的「开始行动」会用页面上残留的难度开战，2026-11-29 11:48 真机就是这样
    计划普通、打了困难的）。label 只进 diag 的动作用语，判据完全一致。

    P-237e：撤人失败时编队页会留着「是否把角色移除出队伍？」模态框，点击会被它吞掉
    （真机 00:14:16 前三次点返回全部无效）。所以每轮先扫弹窗：
      - 是本弹窗 → 点「取消」（放弃撤人，语义正确：我们要离开编队页），再重新判页；
      - 是其它未知弹窗 → 不盲点，留可读 reason 返回 False（上层 task_fail + 回主界面）。

    只有「确认在关卡详情页」才算成功；最多 DETAIL_RECOVER_MAX 轮，日志写清
    「第 N 轮：当前页 → 动作 → 结果」。
    """
    team_mod = None

    try:
        team_mod, team_error = load_team_module()
        if team_mod is None:
            log.warning("[历战] 回退时加载编队模块失败（弹窗识别降级）：%s", team_error)
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 回退时加载编队模块异常（弹窗识别降级）：%s", repr(exc))

    for attempt in range(1, DETAIL_RECOVER_MAX + 1):
        if image is None:
            try:
                image = _shot(context)
            except Exception as exc:  # noqa: BLE001
                log.warning("[历战] 恢复取帧失败：%s", repr(exc))
                return False
        if detail_page_visible(context, image):
            log.info("[历战] 回退第 %d 轮：当前页=关卡详情页 → 成功", attempt)
            return True
        on_team = _team_page_visible(context, image)
        on_formation = _formation_anchor_visible(context, image)
        page_name = "编队页" if on_formation else ("队伍页" if on_team else "未知页")

        dialog_roi = getattr(team_mod, "DIALOG_ROI", None) if team_mod is not None else None

        if dialog_roi is not None:

            try:
                rows = _ocr_rows(context, image, dialog_roi)
            except Exception as exc:  # noqa: BLE001
                log.warning("[历战] 回退时读弹窗 OCR 失败（按无弹窗继续）：%s", repr(exc))
                rows = []
            parse = getattr(team_mod, "parse_remove_dialog", None)
            info = parse(rows) if parse is not None else None

            if info:

                point = info.get("cancel") or getattr(
                    team_mod, "REFERENCE_CANCEL_POINT", (478, 449)
                )
                log.info(
                    "[历战] 回退第 %d 轮：当前页=%s → 有「%s」弹窗 → 点「取消」(%d,%d) → 重新判页",
                    attempt,
                    page_name,
                    info.get("body"),
                    point[0],
                    point[1],
                )
                if not _click_point(context, point[0], point[1]):
                    return False
                time.sleep(DETAIL_RECOVER_SETTLE)
                image = None
                continue

            modal_fn = getattr(team_mod, "modal_present", None)

            if modal_fn is not None and modal_fn(rows):

                texts = [str(row.get("text") or "") for row in rows][:4]
                reason = (
                    "换队失败后回退：当前页=%s，画面上有未知弹窗（OCR=%s），"
                    "不是「移除出队伍」确认框——不盲点，交给上层回到主界面" % (page_name, texts)
                )
                log.warning("[历战] 回退第 %d 轮：%s", attempt, reason)
                diag.fail(
                    label,
                    actual=reason,
                    expect="画面无弹窗（或只有已知的「移除出队伍」确认框）",
                )
                return False

        if not (on_team or on_formation):
            log.warning(
                "[历战] 换队失败后页面既不是队伍页也不是编队页（第 %d 次探测），不盲点返回", attempt
            )
            return False
        log.info(
            "[历战] 回退第 %d 轮：当前页=%s → 点返回 (%d,%d) → 待复核",
            attempt,
            page_name,
            DETAIL_BACK_POINT[0],
            DETAIL_BACK_POINT[1],
        )
        if not _click_point(context, *DETAIL_BACK_POINT):
            return False
        time.sleep(DETAIL_RECOVER_SETTLE)
        image = None
    try:
        arrived = detail_page_visible(context, None)
    except Exception:  # noqa: BLE001
        arrived = False
    log.info("[历战] 回退结束：%s", "已到关卡详情页" if arrived else "仍未到关卡详情页")
    return arrived


def _page_assert_fail(context, argv, image, tag, action_name):
    """页面断言失败：留帧 + diag.fail + 面板可见原因，返回可读 reason。"""
    frame = save_frame(image, tag)
    reason = (
        "%s：当前帧不在关卡详情页（「难度选择」大字 roi=%s 与难度 tab roi=%s 都没认到），"
        "难度锁只在这一页成立——不读锁、不盲判，先回关卡详情页再继续"
        % (action_name, DETAIL_ANCHOR_ROI, DETAIL_TAB_ROI)
    )
    diag.fail(action_name, actual=reason, expect="在关卡详情页（难度选择 + 四档 tab 可读）", frame=frame)
    _notify("%s 页面断言失败，已停止" % action_name, level="err")
    return reason


def _scroll_down(context):
    try:
        context.tasker.controller.post_swipe(
            SCROLL_FROM[0], SCROLL_FROM[1], SCROLL_TO[0], SCROLL_TO[1], SCROLL_MS
        ).wait()
        time.sleep(SCROLL_SETTLE)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 滚屏失败：%s", exc)
        return False


def _scroll_up(context):
    try:
        context.tasker.controller.post_swipe(
            SCROLL_TOP_FROM[0],
            SCROLL_TOP_FROM[1],
            SCROLL_TOP_TO[0],
            SCROLL_TOP_TO[1],
            SCROLL_MS,
        ).wait()
        time.sleep(SCROLL_SETTLE)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 滚回顶部失败：%s", exc)
        return False


def _same_frame(a, b):
    """两帧是否一模一样（回顶到顶后再拽画面不动，用它判「已经到顶」）。"""
    if a is None or b is None:
        return False
    try:
        if getattr(a, "shape", None) != getattr(b, "shape", None):
            return False
        return bool((a == b).all())
    except Exception:  # noqa: BLE001 - 判不出来就当作「动了」，继续拽
        return False


def _scroll_to_top(context):
    """采集前把任务奖励列表拽回顶部。

    带按标题锚点切，滚动不会改变配对；但列表不在顶部时第一张卡只剩半截，
    它的进度会读空、被当成 0/1（多打一场）。拽不动就继续——判据仍成立，只是弱一点。

    2026-11-30 19:06 真机：列表滚到底时固定 4 次拽不回顶部，第一帧顶部被裁，
    已完成（1/1）的「山脉·普通」被配成 0/1，复查把打赢的一场判成失败。现在改成
    「拽一帧、画面不动就停」的收敛循环，最多 SCROLL_TOP_MAX 次，并记实际次数。
    """
    moved = 0
    for _ in range(SCROLL_TOP_MAX):
        try:
            before = _shot(context)
        except Exception:  # noqa: BLE001 - 取不到帧不拦回顶
            before = None
        if not _scroll_up(context):
            break
        moved += 1
        try:
            after = _shot(context)
        except Exception:  # noqa: BLE001
            after = None
        if moved >= SCROLL_TOP_SWIPES and _same_frame(before, after):
            break
    log.info("[历战] 任务奖励列表回顶：拽 %d 次", moved)
    return moved > 0


def _reveal_bottom(context):
    """到底后反拽一段，把最后一张卡（含它的进度小字）从屏幕下沿露出来再读一屏。

    「列表拽不动」判到底时，最后一张卡的标题在屏内、进度在屏外，整屏 OCR 只到标题
    与「已完成」（真机 2026-11-30 20:00 帧 .tmp/p253/now_2000.png：山脉·普通 标题
    y=622、进度 y>720）。反拽 190px 让内容往下走，进度就进屏了。

    返回 (rows, ignored)；取不到帧/解析失败返回 ([], [])，由调用方退化到整页补扫。
    """
    try:
        context.tasker.controller.post_swipe(
            REVEAL_FROM[0], REVEAL_FROM[1], REVEAL_TO[0], REVEAL_TO[1], REVEAL_MS
        ).wait()
        time.sleep(SCROLL_SETTLE)
        image = _shot(context)
        return parse_reward_rows(_ocr_rows(context, image))
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 底部反拽补读失败（继续整页补扫）：%s", repr(exc))
        return ([], [])


def _rescan_screen(context, image):
    """同一屏重抓一次再解析（OCR 抖动/遮挡会造成歧义或漏读）。"""
    try:
        fresh = _shot(context)
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 重采任务奖励帧失败：%s", repr(exc))
        return parse_reward_rows(_ocr_rows(context, image))
    return parse_reward_rows(_ocr_rows(context, fresh))


def scan_reward_rows(
    context,
    argv=None,
    target=None,
    max_scrolls=MAX_SCROLLS,
    with_counter=False,
    retry_partial=True,
):
    """滚屏读任务奖励页，返回 (rows, ignored)。

    target=(阵营, 难度) 时读到这一行就停（复查用）；否则滚到滚不出新行为止。

    每一屏先解析再判歧义：同一张卡读到两个 N/M 时先重采一次，仍歧义就把歧义行原样
    返回（cur/need=None）——由 _verify 留帧 abort，绝不在这里任取第一个。

    扫完若有阵营行的进度小字没读到（partial），整页再扫一遍并合并：卡片正好卡在屏幕
    上下沿时两张相邻帧都只有半张卡，单屏读数会缺进度被当成 0/1（真机 2026-11-30 20:00
    「山脉·普通」明明 1/1 已完成，却被读成 0/1，白打一场后复查又读不到行）。多扫一遍
    的代价是 20 秒，比白打一场便宜。
    """
    image = _image(context, argv) if argv is not None else _shot(context)
    if getattr(argv, "image", None) is None:
        # 回顶后再取一帧：否则读的还是「打开任务奖励时停在哪」的那一屏，顶部会缺行
        _scroll_to_top(context)
        try:
            image = _shot(context)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 回顶后取帧失败（沿用原帧）：%s", repr(exc))
    rows = []
    ignored = []
    counter = None
    for attempt in range(max_scrolls + 1):
        screen_lines = _ocr_rows(context, image)
        screen_rows, screen_ignored = parse_reward_rows(screen_lines)
        screen_counter = parse_clear_counter(screen_lines)
        if screen_counter and not screen_counter.get("ambiguous"):
            counter = merge_counter(counter, screen_counter)
        if any(row.get("ambiguous") for row in screen_rows):
            log.warning(
                "[历战] 任务奖励第 %d 屏同一行读到多个进度 %s：重采一次再判",
                attempt + 1,
                [row.get("ambiguous") for row in screen_rows if row.get("ambiguous")],
            )
            retry_rows, retry_ignored = _rescan_screen(context, image)
            if not any(row.get("ambiguous") for row in retry_rows):
                screen_rows, screen_ignored = retry_rows, retry_ignored
        ignored.extend(screen_ignored)
        before = len(rows)
        rows = merge_rows(rows, screen_rows)
        log.info(
            "[历战] 任务奖励第 %d 屏：%d 行（新增 %d）",
            attempt + 1,
            len(rows),
            len(rows) - before,
        )
        if target and any(
            (row["faction"], row["difficulty"]) == tuple(target) for row in rows
        ):
            return (rows, ignored, counter) if with_counter else (rows, ignored)
        if attempt >= max_scrolls:
            break
        if not _scroll_down(context):
            break
        fresh = _shot(context)
        if _same_frame(image, fresh):
            # 拽不动了才算到底。不能因为「这一屏没有阵营行」就停：列表顶部几屏全是
            # 「击败挑战级别难度…」「通关当期历战试炼…」，真机 2026-11-30 19:48 就是
            # 第 2 屏没有阵营行直接退出，一条都没读到。
            log.info("[历战] 任务奖励列表拽不动了（第 %d 屏之后）", attempt + 1)
            image = fresh
            break
        image = fresh
    if retry_partial and any(row.get("partial") for row in rows):
        # 先做最便宜的补读：反拽一段，让被屏幕下沿裁掉的那张卡（含它的进度）露出来。
        # 整页重扫要 20 秒，反拽 + 读一屏只要 4~5 秒。
        # 不要求「已经到底」：20:40 真机第 7~9 屏新增 0 行、内容已重复，但画面还在动
        # （动画）→ 没判到底，反拽被跳过，山脉·普通/不朽·困难/气象·困难 仍是 0/1。
        log.info(
            "[历战] 仍有 %d 条阵营行没读到进度：反拽 %d px 补读一次",
            sum(1 for row in rows if row.get("partial")),
            REVEAL_TO[1] - REVEAL_FROM[1],
        )
        reveal_rows, reveal_ignored = _reveal_bottom(context)
        if reveal_rows:
            rows = merge_rows(rows, reveal_rows)
            ignored.extend(reveal_ignored)
    if retry_partial and any(row.get("partial") for row in rows):
        partial = [
            "%s·%s" % (row["faction"], row["difficulty"])
            for row in rows
            if row.get("partial")
        ]
        log.warning(
            "[历战] 有 %d 条阵营行没读到进度（%s）：回顶再扫一遍补读",
            len(partial),
            "、".join(partial),
        )
        again_rows, again_ignored = scan_reward_rows(
            context,
            argv,
            target=target,
            max_scrolls=max_scrolls,
            with_counter=False,
            retry_partial=False,
        )
        rows = merge_rows(rows, again_rows)
        ignored.extend(again_ignored)
    log.info(
        "[历战] 任务奖励页共读到 %d 条阵营行：%s",
        len(rows),
        sorted("%s·%s=%s/%s" % (r["faction"], r["difficulty"], r.get("cur"), r.get("need")) for r in rows),
    )
    return (rows, ignored, counter) if with_counter else (rows, ignored)


def _notify(message, level="warn"):
    try:
        diag.notify(message, level=level)
    except Exception:  # noqa: BLE001 - 面板播报失败不影响判据
        log.info("[历战] %s", message)


# ================================================================ 动作


@AgentServer.custom_action("lastwar_read_reward")
class ReadRewardAction(CustomAction):
    """读任务奖励页并生成缺口计划；mode=verify 时只复查当前项。

    param: {"mode": "initial"|"verify", "cap": "普通|困难|地狱",
            "faction_limit": 1-6, "faction_task": true|false}
    """

    def run(self, context, argv):
        param = _param(argv)
        if str(param.get("mode") or "initial") == "verify":
            return _verify(context, argv, param)

        cap = str(param.get("cap") or DIFFICULTIES[-1])
        faction_limit = param.get("faction_limit", len(FACTIONS))
        faction_task = param.get("faction_task", True)
        if isinstance(faction_task, str):
            faction_task = faction_task.strip().lower() not in ("false", "0", "no", "")

        diag.stage(
            "历战·读取任务奖励",
            "cap=%s 阵营上限=%s 组成任务=%s" % (cap, faction_limit, faction_task),
        )
        # 先确认真在任务奖励页：不在就点「任务目标」重开（最多 REWARD_OPEN_TRIES 次）。
        # 真机 2026-11-30 20:06 一次探针直跑读节点时设备停在主页，读回来 0 条阵营行、
        # 满屏「PROJECT 深塔计划」——在别的页面上滚屏读数只会得到一堆没法解释的忽略项。
        _image_now, on_page, page_note = ensure_reward_page(context, _image(context, argv))
        if not on_page:
            frame = save_frame(_image_now, "read_reward_not_reward_page")
            diag.fail(
                "历战·读取任务奖励",
                actual="读取前%s" % page_note,
                expect="任务奖励页（标题「任务奖励」可读）",
                frame=frame,
            )
            _notify("历战 读取前没打开任务奖励页，已停止（不盲读）", level="err")
            return False
        rows, ignored, counter = scan_reward_rows(context, argv, with_counter=True)
        queue = plan(rows, cap=cap, faction_limit=faction_limit, faction_task=faction_task)

        state = _default_state()
        state.update(
            {
                "phase": "planned",
                "rows": rows,
                "queue": queue,
                "index": 0,
                "current": None,
                "team_ready_faction": "",
                "counter": counter,
                "options": {
                    "cap": cap,
                    "faction_limit": faction_limit,
                    "faction_task": bool(faction_task),
                },
            }
        )
        save_state(state)

        for item in ignored:
            log.info("[历战] 忽略：%s（%s）", item.get("text"), item.get("reason"))
        log.info(
            "[历战] 读到 %d 条阵营行，忽略 %d 条；计划 %d 项",
            len(rows),
            len(ignored),
            len(queue),
        )
        for item in queue:
            log.info(
                "[历战] 计划：%s·%s（需 %d 名该阵营，页面 %d/%d）",
                item["faction"] or "未分组",
                item["difficulty"],
                item["need_chars"],
                item["cur"],
                item["need"],
            )

        if faction_task and not rows:
            frame = save_frame(_image(context, argv), "reward_rows_empty")
            diag.fail(
                "任务奖励页读取",
                actual="一条阵营行都没读到",
                expect=">=1 条",
                frame=frame,
            )
            state["aborted"] = "任务奖励页没读到任何阵营行（OCR 失败或不在任务奖励页）"
            state["phase"] = "aborted"
            save_state(state)
            _notify("历战 任务奖励页没读到阵营行，已停止（避免盲打）", level="err")
            return False

        if not queue:
            diag.done("历战·读取任务奖励", "没有待做项（全部已完成或被上限过滤）")
            _notify("历战 没有待做缺口，直接领取奖励", level="success")
        else:
            diag.done(
                "历战·读取任务奖励",
                "计划 %d 项，首个 %s·%s"
                % (len(queue), queue[0]["faction"] or "未分组", queue[0]["difficulty"]),
            )
            _notify(
                "历战 缺口 %d 场，先打 %s·%s"
                % (len(queue), queue[0]["faction"] or "未分组", queue[0]["difficulty"]),
                level="success",
            )
        return True


@AgentServer.custom_action("lastwar_verify_progress")
class VerifyProgressAction(CustomAction):
    """战后重读任务奖励页，进度必须 +1；没变就 abort 并留下可读原因。"""

    def run(self, context, argv):
        diag.stage("历战·复查进度")
        return _verify(context, argv, _param(argv))


def _verify(context, argv, param):
    _param_used = param
    state = load_state()
    current = state.get("current") or {}
    faction = current.get("faction") or ""
    difficulty = current.get("difficulty") or ""
    if not difficulty:
        diag.fail("复查进度", actual="状态里没有「当前这一场」", expect="先跑 lastwar_decide")
        _notify("历战 复查时没有当前场次，已停止", level="err")
        return False
    if not faction:
        # 「做阵营通关任务＝关」时计划里没有阵营（faction=""），唯一判据是任务奖励页
        # 顶部「通关当期历战试炼X次」这一行的 N/M。
        return _verify_counter(context, argv, state, current)

    before = int(current.get("cur") or 0)
    need = int(current.get("need") or 1)
    queue_len = len(state.get("queue") or [])
    position = int(state.get("index") or 0) + 1
    _image_now, on_page, page_note = ensure_reward_page(context, _image(context, argv))
    if not on_page:
        frame = save_frame(_image_now if _image_now is not None else _image(context, argv), "verify_not_reward_page")
        diag.fail(
            "复查进度",
            actual="复查前%s" % (page_note,),
            expect="任务奖励页（标题「任务奖励」可读）",
            frame=frame,
        )
        reason = "第 %d/%d 场（%s·%s）复查前没能打开任务奖励页（%s）" % (
            position,
            queue_len,
            faction,
            difficulty,
            page_note,
        )
        state["aborted"] = reason
        state["phase"] = "aborted"
        state.setdefault("skipped", []).append(
            {"faction": faction, "difficulty": difficulty, "reason": reason, "kind": "page_missing"}
        )
        save_state(state)
        _notify("历战 " + reason + "，已停止", level="err")
        return False
    rows = []
    found = None
    for attempt in range(VERIFY_READ_TRIES):
        rows, _ignored = scan_reward_rows(context, argv, target=(faction, difficulty))
        found = None
        for row in rows:
            if row.get("faction") == faction and row.get("difficulty") == difficulty:
                found = row
                break
        if found is not None and found.get("ambiguous"):
            break  # 歧义交给下面留帧 abort，重读只会再撞一次
        if found is not None and int(found.get("cur") or 0) > before:
            break
        if attempt + 1 >= VERIFY_READ_TRIES:
            break
        log.warning(
            "[历战] 复查第 %d/%d 次读到 %s·%s 进度 %s/%s（共 %d 行，没涨），回顶重读一遍再判",
            attempt + 1,
            VERIFY_READ_TRIES,
            faction,
            difficulty,
            None if found is None else found.get("cur"),
            None if found is None else found.get("need"),
            len(rows),
        )
    log.info(
        "[历战] 复查读到 %d 行；%s·%s 现在 %s/%s（战斗前 %d）",
        len(rows),
        faction,
        difficulty,
        None if found is None else found.get("cur"),
        None if found is None else found.get("need"),
        before,
    )
    if found is None:
        frame = save_frame(_image(context, argv), "verify_row_missing")
        diag.fail(
            "复查进度",
            actual="任务奖励页找不到 %s·%s 这一行" % (faction, difficulty),
            expect="该行 cur = %d" % (before + 1),
            frame=frame,
        )
        reason = "第 %d/%d 场（%s·%s）复查读不到进度行（按未增加处理）" % (
            position,
            queue_len,
            faction,
            difficulty,
        )
        state["aborted"] = reason
        state["phase"] = "aborted"
        state.setdefault("skipped", []).append(
            {
                "faction": faction,
                "difficulty": difficulty,
                "reason": reason,
                "kind": "row_missing",
            }
        )
        save_state(state)
        _notify("历战 " + reason + "，已停止", level="err")
        return False

    if found.get("ambiguous"):
        # 同一行读到两个 N/M：不任取第一个，明确失败并留帧（帧里能看出读到哪两个数）
        texts = list(found.get("ambiguous") or [])
        frame = save_frame(_image(context, argv), "verify_ambiguous")
        reason = "第 %d/%d 场（%s·%s）复查时同一行读到多个进度 %s，不任取第一个" % (
            position,
            queue_len,
            faction,
            difficulty,
            texts,
        )
        diag.fail(
            "复查进度",
            actual="%s·%s 这一行同带读数歧义：%s（band=%s）"
            % (faction, difficulty, texts, found.get("band")),
            expect="同一行只读到一个 N/M",
            frame=frame,
        )
        state["aborted"] = reason
        state["phase"] = "aborted"
        state.setdefault("skipped", []).append(
            {
                "faction": faction,
                "difficulty": difficulty,
                "reason": reason,
                "kind": "ambiguous",
            }
        )
        save_state(state)
        _notify("历战 停止：" + reason, level="err")
        return False

    # 页面上的 M 才是这一行真正的分母。计划里的 need 只是入队时按「1/1」占的位，
    # 拿它去比页面的 3/5 就会算出「一次战斗 +3」（2026-11-29 11:53 真机）。
    page_need = int(found.get("need") or need)
    if page_need != need:
        log.warning(
            "[历战] %s·%s 页面进度分母 %d 与计划 need %d 不一致：按页面 M 判 +1",
            faction,
            difficulty,
            page_need,
            need,
        )
    result = verify_gain(before, found.get("cur"), faction, difficulty, page_need)
    diag.judge(
        "战后进度 +1",
        "cur=%d/%d" % (before + 1, page_need),
        "cur=%s/%s" % (found.get("cur"), found.get("need")),
        ok=result["ok"],
    )
    if not result["ok"]:
        frame = save_frame(_image(context, argv), "verify_no_gain")
        diag.fail("复查进度", actual=result["reason"], expect="进度 +1", frame=frame)
        reason = "第 %d/%d 场 %s" % (position, queue_len, result["reason"])
        state["aborted"] = reason
        state["phase"] = "aborted"
        state["current"] = dict(current, cur=found.get("cur"), need=page_need)
        state.setdefault("skipped", []).append(
            {
                "faction": faction,
                "difficulty": difficulty,
                "reason": reason,
                "kind": result.get("kind") or "no_gain",
            }
        )
        save_state(state)
        _notify("历战 停止：" + reason, level="err")
        return False

    # 成功：记账、推进队列
    state.setdefault("verified", []).append(
        {
            "faction": faction,
            "difficulty": difficulty,
            "before": before,
            "after": found.get("cur"),
        }
    )
    queue = list(state.get("queue") or [])
    index = int(state.get("index") or 0)
    if index < len(queue):
        queue[index] = dict(queue[index], cur=found.get("cur"), need=found.get("need") or 1)
    state["queue"] = queue
    state["index"] = index + 1
    state["current"] = None
    state["phase"] = "verified"
    save_state(state)
    diag.done("历战·复查进度", result["reason"])
    _notify("历战 %s 复查通过" % (result["reason"],), level="success")
    return True


def _verify_counter(context, argv, state, current):
    """无阵营模式（做阵营通关任务＝关）的复查：认「通关当期历战试炼X次」的 N/M。

    这个模式下计划项 faction 为空，逐档打三场；每场都必须让某一档通关计数恰好 +1，
    否则就是不认账（战斗没计入/读错页），必须 abort 而不是继续打。

    2026-11-29 13:43 真机教训：同一个任务奖励页同屏有 1次/3次/5次 三档标题，旧解析只认第一条
    却在它下方读到三组 N/M，直接判歧义；三档都已 完成（5/5）时更是无论打多少场都不会 +1。
    现在的判据分三条：
    1. 先证明自己在任务奖励页（ensure_reward_page），不在就点「任务目标」重开，仍不在就 abort；
    2. 取 **还能 +1 的最小档**（cur < need 里 need 最小的）作为本次判据，基线取读奖励时那一档的 cur；
    3. 各档都已完成（cur == need）→ 计数判据失效：明确记成 evidence=counter_exhausted
       （只以「战斗胜利/失败结算页」为证），并在日志与面板写清楚，不冒充计数 +1。
    """
    position = int(state.get("index") or 0) + 1
    queue_len = len(state.get("queue") or [])
    difficulty = current.get("difficulty") or ""
    base = dict(state.get("counter") or {})

    _image_now, on_page, page_note = ensure_reward_page(context, _image(context, argv))
    if not on_page:
        frame = save_frame(
            _image_now if _image_now is not None else _image(context, argv),
            "verify_counter_not_reward_page",
        )
        diag.fail(
            "复查进度",
            actual="复查前%s" % (page_note,),
            expect="任务奖励页（标题「任务奖励」可读）",
            frame=frame,
        )
        return _counter_abort(
            state,
            "第 %d/%d 场（%s）复查前没能打开任务奖励页（%s）"
            % (position, queue_len, difficulty, page_note),
            {"difficulty": difficulty, "kind": "page_missing"},
        )

    _rows, _ignored, counter = scan_reward_rows(
        context, argv, target=None, with_counter=True
    )

    if counter is None:
        frame = save_frame(_image(context, argv), "verify_counter_missing")
        diag.fail(
            "复查进度",
            actual="任务奖励页找不到「%sX次」这一行" % NON_FACTION_HINT,
            expect="该行 cur = 基线 + 1",
            frame=frame,
        )
        return _counter_abort(
            state,
            "第 %d/%d 场（%s）复查读不到「%sX次」进度行（按未增加处理）"
            % (position, queue_len, difficulty, NON_FACTION_HINT),
            {"difficulty": difficulty, "kind": "counter_row_missing"},
        )

    if counter.get("ambiguous"):
        texts = list(counter.get("ambiguous") or [])
        frame = save_frame(_image(context, argv), "verify_counter_ambiguous")
        diag.fail(
            "复查进度",
            actual="「%sX次」同带读到多个进度 %s" % (NON_FACTION_HINT, texts),
            expect="每一档只读到一个 N/M",
            frame=frame,
        )
        return _counter_abort(
            state,
            "第 %d/%d 场（%s）复查时通关计数行读数歧义 %s，不任取第一个"
            % (position, queue_len, difficulty, texts),
            {"difficulty": difficulty, "kind": "ambiguous"},
        )

    tiers_after = list(counter.get("tiers") or [])
    if not tiers_after and counter.get("need"):
        tiers_after = [
            {"cur": counter.get("cur"), "need": counter.get("need"), "text": counter.get("text")}
        ]
    tiers_before = {
        int(tier["need"]): int(tier["cur"])
        for tier in (base.get("tiers") or [])
        if tier.get("need") is not None and tier.get("cur") is not None
    }
    if not tiers_before and base.get("need") is not None and base.get("cur") is not None:
        tiers_before = {int(base["need"]): int(base["cur"])}

    after_map = {int(tier["need"]): tier for tier in tiers_after if tier.get("need") is not None}
    gainable = sorted(
        [tier for tier in tiers_after if int(tier["cur"]) < int(tier["need"])],
        key=lambda tier: int(tier["need"]),
    )

    if gainable:
        chosen = gainable[0]
        page_need = int(chosen["need"])
        if page_need not in tiers_before:
            frame = save_frame(_image(context, argv), "verify_counter_no_baseline")
            diag.fail(
                "复查进度",
                actual="基线里没有「%sX次」这一档（页面有 need=%d）" % (NON_FACTION_HINT, page_need),
                expect="读奖励时记下同一档的 cur",
                frame=frame,
            )
            return _counter_abort(
                state,
                "第 %d/%d 场（%s）复查时缺少通关计数基线（档 need=%d）"
                % (position, queue_len, difficulty, page_need),
                {"difficulty": difficulty, "kind": "counter_baseline_missing"},
            )
        before = int(tiers_before[page_need])
        result = verify_gain(before, chosen.get("cur"), NON_FACTION_HINT, "次数", page_need)
        diag.judge(
            "战后通关次数 +1",
            "cur=%d/%d" % (before + 1, page_need),
            "cur=%s/%s" % (chosen.get("cur"), page_need),
            ok=result["ok"],
        )
        if not result["ok"]:
            frame = save_frame(_image(context, argv), "verify_counter_no_gain")
            diag.fail("复查进度", actual=result["reason"], expect="进度 +1", frame=frame)
            return _counter_abort(
                state,
                "第 %d/%d 场 %s" % (position, queue_len, result["reason"]),
                {"difficulty": difficulty, "kind": result.get("kind") or "no_gain"},
            )
        return _counter_advance(
            state,
            position,
            queue_len,
            difficulty,
            cur=chosen.get("cur"),
            need=page_need,
            tiers=tiers_after,
            evidence="counter_gain",
            reason=result["reason"],
        )

    # 没有「还能 +1」的档：要么各档早就满了（计数不再增长），要么这一场直接跳过了一档。
    # 基线里还差 1 的那一档若这次出现在页面上，就用 verify_gain 区分「+1 刚好完成」和「跳变」。
    main_need = max(tiers_before) if tiers_before else None
    if main_need is not None and main_need in after_map:
        before = int(tiers_before[main_need])
        if before < main_need:
            result = verify_gain(before, after_map[main_need].get("cur"), NON_FACTION_HINT, "次数", main_need)
            diag.judge(
                "战后通关次数 +1",
                "cur=%d/%d" % (before + 1, main_need),
                "cur=%s/%s" % (after_map[main_need].get("cur"), main_need),
                ok=result["ok"],
            )
            if not result["ok"]:
                frame = save_frame(_image(context, argv), "verify_counter_no_gain")
                diag.fail("复查进度", actual=result["reason"], expect="进度 +1", frame=frame)
                return _counter_abort(
                    state,
                    "第 %d/%d 场 %s" % (position, queue_len, result["reason"]),
                    {"difficulty": difficulty, "kind": result.get("kind") or "no_gain"},
                )
            return _counter_advance(
                state,
                position,
                queue_len,
                difficulty,
                cur=after_map[main_need].get("cur"),
                need=main_need,
                tiers=tiers_after,
                evidence="counter_gain",
                reason=result["reason"],
            )

    log.warning(
        "[历战] 通关计数各档已完成 %s：本轮只以「战斗胜利/失败结算页」为证（不冒充计数 +1）",
        [(tier.get("text"), tier.get("cur"), tier.get("need")) for tier in tiers_after],
    )
    _notify("历战 通关计数各档已完成，本轮仅以结算页为证（不再校验计数 +1）", level="warn")
    last = tiers_after[-1] if tiers_after else {}
    return _counter_advance(
        state,
        position,
        queue_len,
        difficulty,
        cur=last.get("cur"),
        need=last.get("need"),
        tiers=tiers_after,
        evidence="counter_exhausted",
        reason="第 %d/%d 场（%s）通关计数各档已完成，仅以结算页为证"
        % (position, queue_len, difficulty),
    )


def _counter_advance(state, position, queue_len, difficulty, cur, need, tiers, evidence, reason):
    """计数复查通过（或计数判据已完成）：记账、推进队列、落盘。"""
    queue = list(state.get("queue") or [])
    index = int(state.get("index") or 0)
    state.setdefault("verified", []).append(
        {
            "faction": "",
            "difficulty": difficulty,
            "after": cur,
            "need": need,
            "evidence": evidence,
        }
    )
    state["counter"] = {"cur": cur, "need": need, "tiers": list(tiers or [])}
    if index < len(queue):
        queue[index] = dict(queue[index], cur=cur, need=need)
    state["queue"] = queue
    state["index"] = index + 1
    state["current"] = None
    state["phase"] = "verified"
    save_state(state)
    diag.done("历战·复查进度", reason)
    _notify(
        "历战 第 %d/%d 场（%s）复查通过：%s" % (position, queue_len, difficulty, evidence),
        level="success",
    )
    log.info(
        "[历战] 计数复查通过（evidence=%s）：第 %d/%d 场 %s，计数 %s/%s",
        evidence,
        position,
        queue_len,
        difficulty,
        cur,
        need,
    )
    return True


def _counter_abort(state, reason, extra):
    """无阵营模式复查失败的统一收口：写可读原因、落 skipped、停止本轮。"""
    state["aborted"] = reason
    state["phase"] = "aborted"
    entry = dict(extra or {})
    entry["reason"] = reason
    state.setdefault("skipped", []).append(entry)
    save_state(state)
    _notify("历战 停止：" + reason, level="err")
    return False


@AgentServer.custom_action("lastwar_decide")
class DecideAction(CustomAction):
    """难度详情页上决定下一步：换队 / 选难度 / 收尾。

    决策顺序（锁与挑战都在这里挡住）：
    1. 读难度锁 → 锁着的档整档从队列里剔除，写可读原因（不盲点）；
    2. 队列空 → override_next 到「一键领取」；
    3. 当前项阵营与已就绪队伍不同 → 换队；相同 → 直接选难度。
    """

    def run(self, context, argv):
        param = _param(argv)
        state = load_state()
        if state.get("aborted"):
            diag.fail(
                "历战决策", actual="上一轮已 abort：%s" % state["aborted"], expect="先修好再跑"
            )
            return False

        queue = list(state.get("queue") or [])
        index = int(state.get("index") or 0)
        image = _image(context, argv)

        # 页面断言：难度锁只在关卡详情页上成立。不在就停手不判、不点，
        # 由 pipeline 的 on_error 落 历战试炼-决策_未确认（task_fail + 回主界面）。
        if not detail_page_visible(context, image):
            state["phase"] = "page_mismatch"
            save_state(state)
            _page_assert_fail(context, argv, image, "decide_not_on_detail_page", "历战决策")
            return False

        ratios = lock_ratios(image)
        states = {difficulty: value >= LOCK_WHITE_RATIO for difficulty, value in ratios.items()}
        log.info("[历战] 难度锁白占比：%s", ratios)

        kept = []
        for item in queue[index:]:
            difficulty = item.get("difficulty")
            if states.get(difficulty, True):
                reason = "%s 档未解锁（锁白占比 %.3f≥%.2f），跳过该场" % (
                    difficulty,
                    ratios.get(difficulty, 0.0),
                    LOCK_WHITE_RATIO,
                )
                state.setdefault("skipped", []).append(
                    {
                        "faction": item.get("faction") or "",
                        "difficulty": difficulty,
                        "reason": reason,
                    }
                )
                log.warning("[历战] %s", reason)
                continue
            kept.append(item)
        if len(kept) != len(queue) - index:
            state["queue"] = queue[:index] + kept
            queue = state["queue"]
            save_state(state)

        node = getattr(argv, "node_name", "") or "历战试炼-决策"

        if index >= len(queue):
            # P-251：队列打完后先把队伍还原到开跑前的格位基线，再领奖励。
            # 开关默认开；关掉才回到旧行为（直接领奖励，队伍停在最后一个阵营）。
            restore_after_run = param.get("restore_after_run", True)
            if isinstance(restore_after_run, str):
                restore_after_run = restore_after_run.strip().lower() not in (
                    "false",
                    "0",
                    "no",
                    "",
                )

            if restore_after_run:
                state["phase"] = "restore"
                save_state(state)
                diag.done("历战决策", "队列已空，先还原队伍再领奖励")
                context.override_next(node, ["历战试炼-结束还原"])
                return True

            state["phase"] = "done"
            save_state(state)
            diag.done("历战决策", "队列已空，收尾领奖励（结束还原已关闭）")
            context.override_next(node, ["历战演练-任务奖励领取"])
            return True

        battles = int(state.get("battles") or 0)
        if battles >= MAX_BATTLES:
            reason = "已打满 %d 场仍有缺口，停止并交人工确认" % MAX_BATTLES
            state["aborted"] = reason
            state["phase"] = "aborted"
            save_state(state)
            diag.fail("历战决策", actual=reason, expect="场次上限内补齐缺口")
            _notify("历战 " + reason, level="err")
            return False

        item = queue[index]
        state["current"] = dict(item)
        faction = item.get("faction") or ""
        ready = state.get("team_ready_faction") or ""

        if faction and faction != ready:
            state["phase"] = "team"
            save_state(state)
            diag.done("历战决策", "换阵营 → 换队（%s）" % faction)
            # 换哪个阵营由 lastwar_team 决定，这里只负责先导航到队伍页/编队页。
            context.override_next(node, ["历战试炼-开始战斗_换队"])
            return True

        state["phase"] = "difficulty"
        save_state(state)
        diag.done("历战决策", "同队直接打 %s·%s" % (faction or "未分组", item["difficulty"]))
        context.override_next(node, ["历战试炼-选难度"])
        return True


def _team_last_result(module):
    """读 lastwar_team.last_result()；没提供或抛错都按「未就绪」处理（不猜）。"""
    getter = getattr(module, "last_result", None)
    if not callable(getter):
        return {"ok": False, "reason": "换队模块没有 last_result()，无法确认队伍是否就绪"}
    try:
        last = getter() or {}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "last_result() 异常：%s" % exc}
    if not isinstance(last, dict):
        return {"ok": False, "reason": "last_result() 返回 %r，不是 dict" % (last,)}
    return last


@AgentServer.custom_action("lastwar_team_request")
class TeamRequestAction(CustomAction):
    """调另一名子代理的换队原语，然后跑编队任务；这里只调用，不实现拖拽。"""

    def run(self, context, argv):
        param = _param(argv)
        state = load_state()
        item = state.get("current") or {}
        faction = item.get("faction") or param.get("faction") or ""
        node = getattr(argv, "node_name", "") or "历战试炼-换队"

        if not faction:
            # 组成任务关闭：不换人，直接去选难度
            diag.done("历战·换队", "当前项无阵营要求，跳过换队")
            context.override_next(node, ["历战试炼-选难度"])
            return True

        cells, bad_cells = cells_from_param(param)
        if not cells:
            reason = (
                "历战试炼：未勾选『允许换人的九宫格格子』，为免动到其它角色已中止"
                "（重启任务前列勾 1–2 个格子）"
            )
            state["aborted"] = reason
            state["phase"] = "aborted"
            save_state(state)
            diag.fail(
                "历战·换队",
                actual="cells=%r（pick_1..pick_9 全空）" % (cells,),
                expect="面板里勾至少 1 个允许换人的格子",
            )
            _notify(reason, level="err")
            return False
        if bad_cells:
            log.warning("[历战] cells 参数不合法，按格子编号 pick_* 处理")
        log.info(
            "[历战] 换队请求：阵营=%s 勾选格=%s（面板 1 基；内部 0 基=%s）",
            faction,
            cells_label(cells),
            list(cells),
        )

        module, error = load_team_module()
        if module is None:
            state["aborted"] = "换队模块不可用：%s" % error
            state["phase"] = "aborted"
            save_state(state)
            diag.fail(
                "历战·换队",
                actual=error,
                expect="agent/lastwar_team.py 提供 request_team/TEAM_TASK_ENTRY",
            )
            _notify("历战 换队模块不可用，已停止：%s" % error, level="err")
            return False

        try:
            module.request_team(faction, cells, TEAM_NEED)
        except Exception as exc:  # noqa: BLE001 - 契约校验失败按 abort
            state["aborted"] = "request_team 拒绝：%s" % exc
            state["phase"] = "aborted"
            save_state(state)
            diag.fail(
                "历战·换队",
                actual=str(exc),
                expect="request_team(%r, %s, %d)"
                % (faction, cells_label(cells), TEAM_NEED),
            )
            _notify("历战 换队登记被拒绝：%s" % exc, level="err")
            return False

        entry = str(getattr(module, "TEAM_TASK_ENTRY", "") or TEAM_ENTRY_FALLBACK)
        diag.stage(
            "历战·换队",
            "%s → 格子 %s，跑 %s" % (faction, cells_label(cells), entry),
        )
        try:
            detail = context.run_task(entry)
        except Exception as exc:  # noqa: BLE001
            state["aborted"] = "编队任务异常：%s" % exc
            state["phase"] = "aborted"
            save_state(state)
            diag.fail("历战·换队", actual=str(exc), expect="编队任务 %s 正常结束" % entry)
            _notify("历战 编队任务异常：%s" % exc, level="err")
            return False

        if detail is None:
            state["aborted"] = "编队任务 %s 没启动（入口节点不存在？）" % entry
            state["phase"] = "aborted"
            save_state(state)
            diag.fail("历战·换队", actual="run_task(%r) 返回 None" % entry, expect="编队任务跑完")
            _notify("历战 编队任务没跑起来（缺节点 %s）" % entry, level="err")
            return False

        last = _team_last_result(module)
        if last.get("ok") is not True:
            reason = str(last.get("reason") or "换队结果未就绪")
            queue = list(state.get("queue") or [])
            index = int(state.get("index") or 0)
            head = queue[:index]
            tail = [it for it in queue[index:] if (it.get("faction") or "") != faction]
            removed = len(queue) - len(head) - len(tail)
            state["queue"] = head + tail
            state["current"] = None
            state["team_ready_faction"] = ""
            state["phase"] = "team_failed"
            state.setdefault("skipped", []).append(
                {
                    "faction": faction,
                    "reason": reason,
                    "stats": last,
                    "removed": removed,
                }
            )
            save_state(state)
            save_frame(_image(context, argv), "team_not_ready")
            diag.fail(
                "历战·换队",
                actual="%s 没换成就绪：%s（剔除该阵营 %d 场）" % (faction, reason, removed),
                expect="last_result().ok is True",
            )
            _notify(
                "历战 %s 换队失败（%s），跳过该阵营 %d 场" % (faction, reason, removed),
                level="warn",
            )
            # 失败出口：先试着退回关卡详情页，让决策继续挑下一个阵营；
            # 真的退不回去才落可读 task_fail（回主界面 + 留帧），绝不盲点返回键。
            if _return_to_detail(context, _image(context, argv)):
                diag.done(
                    "历战·换队",
                    "%s 换队失败（%s），已退回关卡详情页，继续决策下一个阵营" % (faction, reason),
                )
                context.override_next(node, ["历战试炼-决策"])
                return True
            _notify("历战 换队失败且退不回关卡详情页，已停止", level="err")
            context.override_next(node, ["历战试炼-换队_未确认"])
            return True

        state["team_ready_faction"] = faction
        state["phase"] = "team_ready"
        save_state(state)
        diag.done("历战·换队", "%s 已就绪" % faction)
        _notify("历战 %s 换队完成，开始连打三档" % faction, level="success")
        # 换队退出停在队伍页（历战试炼_编队_退出回队伍页）。队伍页的「开始行动」会直接用
        # 页面上残留的难度开战——2026-11-29 11:48 计划 山脉·普通、实际打了 困难。
        # 所以成功出口必须先回关卡详情页，再走「选难度 → 开始战斗 → 开始行动」。
        context.override_next(node, ["历战试炼-队伍页回详情"])
        return True


@AgentServer.custom_action("lastwar_back_to_detail")
class BackToDetailAction(CustomAction):
    """换队完成后回关卡详情页——不回这一页就选不了难度（缺陷 1 的修法）。

    为什么必须回详情页：换队退出（历战试炼_编队_退出回队伍页）停在队伍页，
    而队伍页的「开始行动」会直接用页面上残留的难度开战；2026-11-29 11:48 真机
    计划 山脉·普通、战斗胜利页却是「量产型防卫用机兵-困难」，任务奖励里普通仍是 0/1。

    页面对不上就不动：只有「确认在队伍页/编队页」才允许点左上返回（走 _return_to_detail
    的弹窗识别与重试），断言不过就留帧 + diag.fail，由 pipeline 落 task_fail。
    """

    def run(self, context, argv):
        diag.stage("历战·回关卡详情页")
        image = _image(context, argv)
        if detail_page_visible(context, image):
            log.info("[历战] 换队后已在关卡详情页，直接交给选难度")
            diag.done("历战·回关卡详情页", "当前页已是关卡详情页")
            return True
        if _return_to_detail(context, image, label="历战·回关卡详情页"):
            log.info("[历战] 换队后已从队伍页退回关卡详情页")
            diag.done("历战·回关卡详情页", "已从队伍页退回关卡详情页")
            _notify("历战 换队完成，已回关卡详情页，接着选难度", level="success")
            return True
        reason = (
            "换队后回详情页失败：「难度选择」大字 roi=%s 与难度 tab roi=%s 都没认到，"
            "且当前页也确认不了是队伍页（「开始行动」roi=%s）或编队页（「清空队伍」roi=%s）"
            "——不盲点左上返回键"
            % (DETAIL_ANCHOR_ROI, DETAIL_TAB_ROI, TEAM_PAGE_ROI, FORMATION_BACK_ANCHOR_ROI)
        )
        frame = save_frame(image, "back_to_detail_failed")
        diag.fail(
            "历战·回关卡详情页",
            actual=reason,
            expect="关卡详情页（难度选择 + 四档 tab 可读）",
            frame=frame,
        )
        _notify("历战 换队后回不到关卡详情页，已停止", level="err")
        return False


@AgentServer.custom_action("lastwar_pick_difficulty")
class PickDifficultyAction(CustomAction):
    """按 tab 文字点目标档：先判锁，锁着落到能打到的最高档并写原因；挑战永不选。"""

    def run(self, context, argv):
        state = load_state()
        item = state.get("current") or {}
        target = item.get("difficulty") or ""
        if target not in DIFFICULTIES:
            diag.fail(
                "历战·选难度",
                actual="当前项难度=%r" % (target,),
                expect="/".join(DIFFICULTIES),
            )
            return False

        image = _image(context, argv)

        # 选难度也要先确认在关卡详情页：否则会盲点 (357..718,625) 的 tab。
        if not detail_page_visible(context, image):
            state["phase"] = "page_mismatch"
            save_state(state)
            _page_assert_fail(context, argv, image, "pick_not_on_detail_page", "历战选难度")
            return False

        ratios = lock_ratios(image)
        states = {difficulty: value >= LOCK_WHITE_RATIO for difficulty, value in ratios.items()}
        log.info("[历战] 选难度前锁白占比：%s", ratios)

        chosen = None
        for difficulty in reversed(DIFFICULTIES[: DIFFICULTIES.index(target) + 1]):
            if not states.get(difficulty, True):
                chosen = difficulty
                break

        if chosen is None:
            frame = save_frame(image, "all_difficulties_locked")
            diag.fail(
                "历战·选难度",
                actual="普通/困难/地狱全挂锁（锁白占比 %s）" % ratios,
                expect="至少普通档可打",
                frame=frame,
            )
            state["aborted"] = "三档全锁，任务没法开打（连普通都锁定）"
            state["phase"] = "aborted"
            save_state(state)
            _notify("历战 三档全锁，已停止", level="err")
            return False

        if chosen != target:
            reason = "目标档 %s 未解锁（锁白占比 %.3f≥%.2f），按可打到的最高档 %s 收口" % (
                target,
                ratios.get(target, 0.0),
                LOCK_WHITE_RATIO,
                chosen,
            )
            log.warning("[历战] %s", reason)
            state.setdefault("skipped", []).append(
                {"faction": item.get("faction") or "", "difficulty": target, "reason": reason}
            )
            item = dict(item, difficulty=chosen, need_chars=NEED_CHARS[chosen])
            state["current"] = item
            index = int(state.get("index") or 0)
            if index < len(state.get("queue") or []):
                state["queue"][index] = dict(item)
            save_state(state)
            _notify("历战 %s 锁着，改打 %s" % (target, chosen), level="warn")

        cx, cy = tab_center(chosen)
        diag.stage("历战·选难度", "点 %s tab 中心 (%d,%d)" % (chosen, cx, cy))
        for attempt in range(2):
            try:
                context.tasker.controller.post_click(cx, cy).wait()
            except Exception as exc:  # noqa: BLE001
                diag.fail(
                    "历战·选难度", actual="点击异常：%s" % exc, expect="点中 %s tab" % chosen
                )
                return False
            time.sleep(0.5)
            if _title_matches(context, chosen):
                break
            if attempt == 1:
                frame = save_frame(_shot(context), "difficulty_title_mismatch")
                diag.fail(
                    "历战·选难度",
                    actual="点两次后标题仍不是 %s" % chosen,
                    expect="标题含 %s" % chosen,
                    frame=frame,
                )
                state["aborted"] = "点了 %s tab 但标题没变成 %s" % (chosen, chosen)
                state["phase"] = "aborted"
                save_state(state)
                return False

        state["battles"] = int(state.get("battles") or 0) + 1
        state["phase"] = "fighting"
        save_state(state)
        node = getattr(argv, "node_name", "") or "历战试炼-选难度"
        context.override_next(node, ["历战试炼-开始战斗"])
        return True


def _title_matches(context, difficulty):
    """难度详情页右上角标题是否含该档文字（点击后复核用，读不到按不匹配）。"""
    try:
        image = _shot(context)
        rows = _ocr_rows(context, image, TITLE_ROI)
    except Exception:  # noqa: BLE001
        return False
    text = " ".join(row.get("text", "") for row in rows)
    ok = difficulty in text
    diag.judge("难度标题复核", "含 %s" % difficulty, "读到 %r" % text, ok=ok)
    return ok
