# -*- coding: utf-8 -*-
"""能力测验 · 编队预设持久化、自动编队与辅助动作。

提供：
- 预设持久化与通用编队预设识别/动作：复用 agent/team_presets.py（并保留向后兼容导出）
- CustomAction:
  - ability_test_apply_team: 在「能力测验小队」编队页按预设自动上阵
  - ability_test_apply_team: 在「能力测验小队」编队页按预设自动上阵
  - ability_test_pick_buff: 增益三选一页面选中间卡片并确定
  - ability_test_select_node: 常规测试地图页识别并点击可打关卡节点
"""

import json
import logging
import math
import os
import re
import time
from datetime import datetime

import numpy as np

from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import diag
import lastwar_team as lw
import team_presets as tp
from team_presets import (
    LEGACY_PRESETS_PATH,
    PRESETS_PATH,
    PRESET_SLOTS,
    TEMP_FIRST_TEAM_SLOT,
    TeamPresetCheckAction,
    TeamPresetReady,
    TeamPresetSaveAction,
    VALID_SAVE_SLOTS,
    get_preset_entry,
    is_preset_ready,
    load_preset_from_file,
    save_preset_from_formation,
    save_preset_to_file,
)

log = logging.getLogger("laa.ability_test")

# ============================================================
# 常量（1280x720 坐标）
# ============================================================

#: 能力测验编队页「清空队伍」按钮中心
CLEAR_TEAM_BUTTON = (90, 607)
#: 能力测验编队页左上角返回按钮中心
BACK_TO_MAP_BUTTON = (60, 45)
#: 能力测验编队页右上角排序按钮（1280x720 实测 x=922..1119, y=16..56）
SORT_BUTTON = (1020, 36)
SORT_BUTTON_ROI = [920, 14, 200, 48]
SORT_MENU_ROI = [880, 80, 260, 470]
SORT_TEAM_OPTION_FALLBACK = (1010, 502)
SORT_SETTLE = 0.5

#: 能力测验候选区列缝滚动触点（x=933 为第1、2列之间暗色缝隙中心 x=923..943，避免压到角色卡）
ABILITY_CANDIDATE_SCROLL_DOWN = (933, 450, 933, 240)
ABILITY_CANDIDATE_SCROLL_UP = (933, 240, 933, 450)
ABILITY_CANDIDATE_TOP_SCROLL = (933, 300, 933, 560)

#: 候选卡半露边缘阈值与列缝微滑参数
ABILITY_HALF_CARD_TOP_Y = 145
ABILITY_HALF_CARD_BOTTOM_Y = 625
ABILITY_NUDGE_DOWN_FROM_TOP = (933, 280, 933, 360)
ABILITY_NUDGE_UP_FROM_BOTTOM = (933, 450, 933, 370)
ABILITY_NUDGE_SETTLE = 0.5

#: 增益三选一页面：中间卡片 & 确定按钮
BUFF_MIDDLE_CARD = (640, 360)
BUFF_CONFIRM_BUTTON = (640, 654)

#: 常规测试地图页：关卡节点扫描 ROI (y=180..480) 与右侧「确定」抽屉 ROI
MAP_NODE_ROI = [0, 180, 1280, 300]
MAP_LEFT_SKIP_X = 150
MAP_NODE_DEDUP_DIST = 60
MAP_SWIPE_RIGHT = (960, 360, 320, 360)
MAP_SWIPE_LEFT = (320, 360, 960, 360)
MAP_DRAWER_CONFIRM_ROI = [880, 480, 400, 240]

#: 进度结算页：累计积分数字区域 & 关闭点击点
SETTLEMENT_SCORE_ROI = [150, 260, 320, 120]
SETTLEMENT_CLOSE_POINT = (240, 220)

#: 存档保存页：左侧 4 个槽位 ROI (x=48..282) 与右下角保存按钮兜底坐标
SAVE_SLOT_ROIS = (
    [48, 252, 234, 89],
    [48, 352, 234, 89],
    [48, 452, 234, 89],
    [48, 552, 234, 89],
)
SAVE_BUTTON_ROI = [1150, 540, 130, 130]
SAVE_BUTTON_FALLBACK = (1215, 585)
SAVE_SLOT_SETTLE = 0.4

#: 候选区最多翻页次数
MAX_CANDIDATE_SWIPES = 6

#: 能力测验禁放提示关键词
ABILITY_BLOCK_WORDS = ("无法放置", "不可出击")

#: 动作等待时长（秒）
CLEAR_SETTLE = 0.6
BUFF_SETTLE = 0.4
NODE_TAP_SETTLE = 0.6
MAP_SWIPE_SETTLE = 0.8

#: 战斗等待与异常恢复容错参数
ABILITY_BATTLE_WAIT_MAX_SEC = 600.0
ABILITY_STALE_FRAME_SEC = 90.0
ABILITY_STALE_DIFF_THRESHOLD = 2.0
MAX_RESTARTS_PER_TASK = 1
BATTLE_POLL_INTERVAL_SEC = 2.0
RECOVER_POLL_TIMEOUT_SEC = 45.0
PACKAGE_KEYWORD = "crosscore"

#: 战后/恢复界面 OCR ROI 与关键词常量
ROI_PROGRESS_SETTLEMENT = [20, 20, 480, 260]
ROI_VIEW_BUFF = [200, 40, 1080, 620]
ROI_PICK_BUFF = [200, 40, 1000, 620]
ROI_SAVE_PAGE = [20, 80, 240, 80]
ROI_HUB_NORMAL = [400, 340, 300, 120]
ROI_HUB_EXTREME = [950, 330, 260, 120]
ROI_NETWORK_UNSTABLE = [480, 311, 312, 39]
ROI_CHIP_WAREHOUSE = [250, 160, 780, 400]
ROI_BATTLE_BANNER = [0, 20, 760, 240]
ROI_START_GAME = [580, 462, 121, 40]
ROI_MAIN_CHUJI = [1094, 539, 176, 175]
ROI_ABILITY_TEAM_TITLE = [0, 0, 500, 160]
ROI_MAP_GIVEUP = [1100, 80, 160, 80]
ROI_FULL_SCREEN = [0, 0, 1280, 720]

#: 每轮挑战状态（跨节点共享，每轮开始时重置本轮字段）
_ROUND_STATE = {
    "total_runs": 1,
    "current_run": 0,
    "current_stage": "",
    "battles_entered": 0,
    "cleared": False,
    "score": "",
    "result_reported": False,
    "restarts": 0,
}


def parse_run_count(raw):
    """解析挑战次数（1~99；0 或留空默认 1 次）。"""
    text = str(raw or "").strip()
    if not text or not text.isdigit():
        return 1
    val = int(text)
    if val <= 0:
        return 1
    return min(val, 99)


def init_runs(count="1"):
    """初始化总轮次并重置轮次计数器。"""
    total = parse_run_count(count)
    _ROUND_STATE.update({
        "total_runs": total,
        "current_run": 0,
        "current_stage": "",
        "battles_entered": 0,
        "cleared": False,
        "score": "",
        "result_reported": False,
        "restarts": 0,
    })
    log.info("[能力测验] 初始化挑战次数：%d 轮", total)
    return total


def begin_round():
    """标记新一轮开始，重置本轮进度字段。"""
    _ROUND_STATE["current_run"] = int(_ROUND_STATE.get("current_run") or 0) + 1
    _ROUND_STATE["current_stage"] = ""
    _ROUND_STATE["battles_entered"] = 0
    _ROUND_STATE["cleared"] = False
    _ROUND_STATE["score"] = ""
    _ROUND_STATE["result_reported"] = False
    log.info(
        "[能力测验] 开始第 %d/%d 轮",
        _ROUND_STATE["current_run"],
        _ROUND_STATE["total_runs"],
    )
    return _ROUND_STATE["current_run"]


def _ensure_round_started():
    """若中途恢复未经过开始按钮，兜底补记为第 1 轮。"""
    if int(_ROUND_STATE.get("current_run") or 0) <= 0:
        begin_round()


def mark_cleared():
    """进入存档保存页时标记本轮已通关。"""
    _ensure_round_started()
    _ROUND_STATE["cleared"] = True
    if not _ROUND_STATE.get("current_stage"):
        _ROUND_STATE["current_stage"] = "10"
    log.info("[能力测验] 第 %d 轮已进入存档保存页，标记通关", _ROUND_STATE["current_run"])
    return True


def _format_stage_label():
    stage = str(_ROUND_STATE.get("current_stage") or "").strip()
    if stage:
        return "第 %s 关" % stage
    battles = int(_ROUND_STATE.get("battles_entered") or 0)
    if battles > 0:
        return "第 %d 场" % battles
    return "未知关卡"


def report_round_result():
    """汇总并向 GUI 面板汇报本轮战果（每轮仅汇报一次）。"""
    if _ROUND_STATE.get("result_reported"):
        return False
    _ensure_round_started()
    run = int(_ROUND_STATE.get("current_run") or 1)
    total = int(_ROUND_STATE.get("total_runs") or 1)
    stage_label = _format_stage_label()
    score = str(_ROUND_STATE.get("score") or "").strip()
    score_suffix = "（累计积分 %s）" % score if score else ""

    if _ROUND_STATE.get("cleared"):
        msg = "能力测验 第 %d/%d 轮结果：通关%s%s" % (run, total, stage_label, score_suffix)
        diag.notify(msg, level="success")
    else:
        msg = "能力测验 第 %d/%d 轮结果：打到%s失败%s" % (run, total, stage_label, score_suffix)
        diag.notify(msg, level="warn")

    _ROUND_STATE["result_reported"] = True
    return True


def report_round_abort():
    """任务异常中止时若本轮已开始且未汇报，输出异常中止通知。"""
    run = int(_ROUND_STATE.get("current_run") or 0)
    if run <= 0 or _ROUND_STATE.get("result_reported"):
        return False
    total = int(_ROUND_STATE.get("total_runs") or 1)
    stage_label = _format_stage_label()
    diag.notify(
        "能力测验 第 %d/%d 轮异常中止（当前%s）" % (run, total, stage_label),
        level="err",
    )
    _ROUND_STATE["result_reported"] = True
    return True


# ============================================================
# 纯函数：参数解析与预设持久化
# ============================================================

def _parse_json_param(raw):
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


# 预设持久化已迁移至 agent/team_presets.py（本文件顶部 re-export 保持兼容）


# ============================================================
# 纯函数：禁放提示与地图节点解析
# ============================================================

def has_ability_block_toast(rows):
    """检查 OCR 行中是否包含「无法放置」或「不可出击」。"""
    for row in rows or []:
        text = str((row or {}).get("text") or "").replace(" ", "")
        if any(word in text for word in ABILITY_BLOCK_WORDS):
            return True
    return False


def read_ability_place_blocked(context, image):
    """检测能力测验编队拖入后的拒收提示 toast。"""
    try:
        rows = lw._ocr_words(context, image, lw.TOAST_ROI)
    except Exception as exc:  # noqa: BLE001
        log.warning("[能力测验] 读拖入提示失败：%s", repr(exc))
        return False
    return has_ability_block_toast(rows)


def extract_map_nodes(rows, min_x=MAP_LEFT_SKIP_X):
    """从地图中央 ROI 的 OCR 结果中提取两位数关卡节点列表。

    返回按 (x, num) 升序排列的 [{"num": int, "text": str, "center": (cx, cy), "box": box}]。
    """
    nodes = []
    seen_nums = set()
    for row in rows or []:
        text = str((row or {}).get("text") or "").strip()
        box = lw._box_xywh((row or {}).get("box"))
        if not text or box is None:
            continue
        match = re.search(r"(?<!\d)(0[1-9]|1\d|20)(?!\d)", text)
        if not match:
            continue
        num_str = match.group(1)
        num = int(num_str)
        cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
        if cx < min_x:
            continue
        if num in seen_nums:
            continue
        seen_nums.add(num)
        nodes.append({
            "num": num,
            "text": num_str,
            "center": (cx, cy),
            "box": box,
        })

    nodes.sort(key=lambda item: (item["center"][0], item["num"]))
    return nodes


def find_yellow_node_candidates(img, roi=MAP_NODE_ROI):
    """检测常规测试地图页当前可打节点的亮黄底条，返回按置信度（面积）降序排列的中心点列表。

    同时兼容 RGB 与 BGR 通道顺序（R>200, G>140, B<80, R-B>130 的对称形式）；
    按 x 轴柱状投影聚类并过滤小噪点（像素数 >= 600 或宽度 >= 80px）。
    """
    if img is None:
        return []
    try:
        arr = lw._to_rgb_array(img)
    except Exception:  # noqa: BLE001
        return []

    import numpy as np

    h, w = arr.shape[:2]
    rx, ry, rw, rh = [int(v) for v in list(roi or MAP_NODE_ROI)[:4]]
    x0 = max(0, rx)
    y0 = max(0, ry)
    x1 = min(w, rx + rw)
    y1 = min(h, ry + rh)
    if x1 <= x0 or y1 <= y0:
        return []

    crop = arr[y0:y1, x0:x1, :3]
    c0 = crop[:, :, 0]
    c1 = crop[:, :, 1]
    c2 = crop[:, :, 2]

    # 亮黄像素判定：兼容 RGB (c0=R, c2=B) 与 BGR (c2=R, c0=B)
    rgb_yellow = (c0 > 200) & (c1 > 140) & (c2 < 80) & ((c0 - c2) > 130)
    bgr_yellow = (c2 > 200) & (c1 > 140) & (c0 < 80) & ((c2 - c0) > 130)
    mask = rgb_yellow | bgr_yellow

    col_counts = mask.sum(axis=0)
    active_cols = np.flatnonzero(col_counts > 0)
    if active_cols.size == 0:
        return []

    # 按 x 轴间隙（> 12px 视为不同节点）将列投影分簇
    clusters = []
    start_col = int(active_cols[0])
    prev_col = start_col
    for col_val in active_cols[1:]:
        col = int(col_val)
        if col - prev_col > 12:
            clusters.append((start_col, prev_col))
            start_col = col
        prev_col = col
    clusters.append((start_col, prev_col))

    candidates = []
    for c_start, c_end in clusters:
        sub_mask = mask[:, c_start:c_end + 1]
        pixel_count = int(sub_mask.sum())
        width = c_end - c_start + 1
        if pixel_count < 600 and width < 80:
            continue
        ys, xs = np.nonzero(sub_mask)
        if ys.size == 0:
            continue
        cx = x0 + c_start + int(round(float(xs.mean())))
        cy = y0 + int(round(float(ys.mean())))
        if cx < MAP_LEFT_SKIP_X:
            continue
        candidates.append((pixel_count, cx, cy))

    candidates.sort(key=lambda item: (-item[0], item[1]))
    return [(cx, cy) for _cnt, cx, cy in candidates]


def _drawer_confirm_visible(context, image):
    """检查右侧详情抽屉「确定」按钮是否可见。"""
    try:
        rows = lw._ocr_words(context, image, MAP_DRAWER_CONFIRM_ROI)
    except Exception:  # noqa: BLE001
        return False
    for row in rows or []:
        text = str((row or {}).get("text") or "").replace(" ", "")
        if "确定" in text:
            return True
    return False


# ============================================================
# CustomRecognition: 兼容别名 AbilityTestPresetReady -> TeamPresetReady
# ============================================================

AbilityTestPresetReady = TeamPresetReady
_detect_occupied_and_tall = tp._detect_occupied_and_tall


def _find_candidate_slot_by_name(names_map, target_name):
    """使用 _normalize_name 在候选列表 {slot: raw_name} 中精确/归一匹配。"""
    target_norm = lw._normalize_name(target_name)
    if not target_norm:
        return None
    for slot, raw in sorted((names_map or {}).items()):
        if lw._normalize_name(raw) == target_norm:
            return slot
    return None


def _scroll_ability_candidates_to_top(context):
    """把能力测验候选列表滚回顶部（沿列缝 x=933 滑动，避免压到角色卡）。"""
    for attempt in range(1, lw.CANDIDATE_TOP_TRIES + 1):
        try:
            lw._swipe(
                context,
                ABILITY_CANDIDATE_TOP_SCROLL[0],
                ABILITY_CANDIDATE_TOP_SCROLL[1],
                ABILITY_CANDIDATE_TOP_SCROLL[2],
                ABILITY_CANDIDATE_TOP_SCROLL[3],
                lw.CANDIDATE_TOP_DURATION,
            )
            time.sleep(lw.CANDIDATE_TOP_SETTLE)
        except Exception as exc:  # noqa: BLE001
            log.warning("[能力测验] 候选列表回顶失败（第 %d 次）：%r", attempt, exc)
            return False
    return True


def _ensure_sort_by_team(context):
    """确保能力测验编队页右上角排序已切到「编队」。"""
    try:
        rows = lw._ocr_words(context, lw._screencap(context), SORT_BUTTON_ROI)
    except Exception:  # noqa: BLE001
        rows = []

    for row in rows or []:
        text = str((row or {}).get("text") or "").replace(" ", "")
        if "编队" in text:
            log.info("[能力测验] 当前排序已为「编队」")
            return True

    log.info("[能力测验] 展开右上角排序菜单并切换到「编队」")
    lw._click(context, SORT_BUTTON[0], SORT_BUTTON[1])
    time.sleep(SORT_SETTLE)

    try:
        menu_rows = lw._ocr_words(context, lw._screencap(context), SORT_MENU_ROI)
    except Exception:  # noqa: BLE001
        menu_rows = []

    clicked_center = None
    for row in menu_rows or []:
        text = str((row or {}).get("text") or "").replace(" ", "")
        if "编队" not in text:
            continue
        box = lw._box_xywh((row or {}).get("box"))
        if box is not None:
            clicked_center = (box[0] + box[2] // 2, box[1] + box[3] // 2)
            break

    if clicked_center is None:
        clicked_center = SORT_TEAM_OPTION_FALLBACK
        log.info("[能力测验] 菜单 OCR 未命中「编队」，兜底点击 %s", clicked_center)

    lw._click(context, clicked_center[0], clicked_center[1])
    time.sleep(SORT_SETTLE)

    try:
        confirm_rows = lw._ocr_words(context, lw._screencap(context), SORT_BUTTON_ROI)
    except Exception:  # noqa: BLE001
        confirm_rows = []
    confirmed = any(
        "编队" in str((r or {}).get("text") or "").replace(" ", "")
        for r in (confirm_rows or [])
    )
    if confirmed:
        log.info("[能力测验] 已确认切换为「编队」排序")
    else:
        log.warning("[能力测验] 未从排序按钮读到「编队」确认文本，继续执行编队")
    return True


def _is_placement_confirmed(before_count, after_count, occupied):
    """严格校验上阵成功：计数可读时必须 strictly increased，仅计数不可读时退回格子占用判断。"""
    if before_count is not None and after_count is not None:
        return after_count > before_count
    return bool(occupied)


def _nudge_if_half_visible(context, img, char_name, slot):
    """若目标名字框处于列表顶部/底部半露区域，先在列缝微滑并重新截图定位。"""
    box = lw._find_name_box(context, img, char_name)
    if box is None:
        return img, slot, None

    _bx, by, _bw, bh = box
    if by < ABILITY_HALF_CARD_TOP_Y:
        nudge = ABILITY_NUDGE_DOWN_FROM_TOP
        edge = "顶部"
    elif by + bh > ABILITY_HALF_CARD_BOTTOM_Y:
        nudge = ABILITY_NUDGE_UP_FROM_BOTTOM
        edge = "底部"
    else:
        return img, slot, box

    log.info(
        "[能力测验] 角色「%s」处于%s半露区 (y=%d..%d)，沿列缝微滑带出完整卡面",
        char_name,
        edge,
        by,
        by + bh,
    )
    lw._swipe(context, nudge[0], nudge[1], nudge[2], nudge[3])
    time.sleep(ABILITY_NUDGE_SETTLE)

    new_img = lw._screencap(context)
    new_names, _badges = lw._read_candidates(context, new_img)
    new_slot = _find_candidate_slot_by_name(new_names, char_name)
    if new_slot is not None:
        slot = new_slot
    new_box = lw._find_name_box(context, new_img, char_name)
    return new_img, slot, new_box


def _resolve_candidate_drag_point(context, img, char_name, slot, name_box=None):
    """按名字框→卡框→静态网格顺序计算候选卡拖拽起点。"""
    box = name_box if name_box is not None else lw._find_name_box(context, img, char_name)
    if box is not None:
        return lw.drag_point_from_name_box(box)

    card_box = lw._find_card_box_for_slot(context, img, slot)
    if card_box is not None:
        return lw.drag_point_from_card_box(card_box)

    slots = lw.build_character_slots()
    if 0 <= slot < len(slots):
        return slots[slot]["drag_point"]
    return None


def _place_character_in_ability_team(context, char_name, cell_idx, placed):
    """在能力测验编队页搜索目标角色并拖入指定格子。

    返回:
      - "placed": 成功上阵
      - "blocked": 遇到「无法放置」或「不可出击」，跳过不重试
      - "missing": 翻页后仍未找到或拖入未生效
    """
    _scroll_ability_candidates_to_top(context)
    centers = lw.grid_centers()
    tx, ty = centers[cell_idx]

    for swipe_round in range(MAX_CANDIDATE_SWIPES + 1):
        img = lw._screencap(context)
        names_map, _badges = lw._read_candidates(context, img)
        slot = _find_candidate_slot_by_name(names_map, char_name)

        if slot is not None:
            img, slot, name_box = _nudge_if_half_visible(context, img, char_name, slot)
            point = _resolve_candidate_drag_point(
                context, img, char_name, slot, name_box=name_box
            )
            if point is None:
                return "missing"

            sx, sy = point
            before_count = lw.read_team_count(context, img)
            lw._swipe(context, sx, sy, tx, ty)
            time.sleep(lw.POST_CHARACTER_DELAY / 1000.0)

            after_img = lw._screencap(context)
            if read_ability_place_blocked(context, after_img):
                log.warning(
                    "[能力测验] 角色「%s」拖入格 %d 被拒（无法放置/不可出击），跳过",
                    char_name,
                    cell_idx,
                )
                return "blocked"

            after_count = lw.read_team_count(context, after_img)
            occupied = lw.verify_cell_occupied(after_img, cell_idx, context=context)
            if _is_placement_confirmed(before_count, after_count, occupied):
                placed.add(char_name)
                log.info(
                    "[能力测验] 「%s」已上阵至格 %d（上阵 %s）",
                    char_name,
                    cell_idx,
                    after_count,
                )
                return "placed"

            # 单次拖入未生效且未被拒：当前屏微调重拖一次
            retry_names, _ = lw._read_candidates(context, after_img)
            retry_slot = _find_candidate_slot_by_name(retry_names, char_name)
            if retry_slot is None:
                retry_slot = slot

            retry_point = None
            retry_box = lw._find_name_box(context, after_img, char_name)
            if retry_box is not None:
                cand_pt = lw.drag_point_from_name_box(retry_box)
                if cand_pt != (sx, sy):
                    retry_point = cand_pt
            if retry_point is None:
                card_box = lw._find_card_box_for_slot(context, after_img, retry_slot)
                if card_box is not None:
                    retry_point = lw.drag_point_from_card_box(card_box)
            if retry_point is None and retry_box is not None:
                retry_point = lw.drag_point_from_name_box(retry_box)

            if retry_point is not None:
                rsx, rsy = retry_point
                retry_before = after_count if after_count is not None else before_count
                log.info(
                    "[能力测验] 「%s」首次拖入格 %d 未生效，当前屏重取点 (%d, %d) 重拖",
                    char_name,
                    cell_idx,
                    rsx,
                    rsy,
                )
                lw._swipe(context, rsx, rsy, tx, ty)
                time.sleep(lw.POST_CHARACTER_DELAY / 1000.0)

                retry_after_img = lw._screencap(context)
                if read_ability_place_blocked(context, retry_after_img):
                    log.warning(
                        "[能力测验] 角色「%s」重拖入格 %d 被拒（无法放置/不可出击），跳过",
                        char_name,
                        cell_idx,
                    )
                    return "blocked"

                retry_after_count = lw.read_team_count(context, retry_after_img)
                retry_occupied = lw.verify_cell_occupied(
                    retry_after_img, cell_idx, context=context
                )
                if _is_placement_confirmed(retry_before, retry_after_count, retry_occupied):
                    placed.add(char_name)
                    log.info(
                        "[能力测验] 「%s」重拖上阵至格 %d（上阵 %s）",
                        char_name,
                        cell_idx,
                        retry_after_count,
                    )
                    return "placed"
                after_count = retry_after_count
                occupied = retry_occupied

            log.warning(
                "[能力测验] 「%s」拖入格 %d 未生效（before=%s after=%s occupied=%s）",
                char_name,
                cell_idx,
                before_count,
                after_count,
                occupied,
            )
            return "missing"

        if swipe_round >= MAX_CANDIDATE_SWIPES:
            break

        lw._swipe(
            context,
            ABILITY_CANDIDATE_SCROLL_DOWN[0],
            ABILITY_CANDIDATE_SCROLL_DOWN[1],
            ABILITY_CANDIDATE_SCROLL_DOWN[2],
            ABILITY_CANDIDATE_SCROLL_DOWN[3],
        )
        time.sleep(lw.CANDIDATE_SCAN_SETTLE)

    log.warning("[能力测验] 候选区翻页 %d 次仍未找到「%s」", MAX_CANDIDATE_SWIPES, char_name)
    return "missing"


def apply_team_from_preset(context, team_source="preset_1", path=None):
    """在「能力测验小队」编队页清空现有队伍并按预设上阵。"""
    entry = get_preset_entry(team_source, path=path)
    if not entry or not entry.get("cells"):
        log.warning("[能力测验] 找不到可用预设（team_source=%s）", team_source)
        return False

    cells = entry["cells"]
    img = lw._screencap(context)
    count = lw.read_team_count(context, img)
    if count is not None and count > 0:
        log.info("[能力测验] 当前已上阵 %d 人，先清空队伍", count)
        lw._click(context, CLEAR_TEAM_BUTTON[0], CLEAR_TEAM_BUTTON[1])
        time.sleep(CLEAR_SETTLE)
        lw._confirm_remove_dialog(context, lw._screencap(context))
        time.sleep(CLEAR_SETTLE)

    _ensure_sort_by_team(context)

    ordered = []
    for k, v in cells.items():
        try:
            idx = int(k)
        except (TypeError, ValueError):
            continue
        if 0 <= idx <= 8 and v:
            ordered.append((idx, str(v).strip()))
    ordered.sort(key=lambda item: item[0])

    placed = set()
    placed_count = 0
    for cell_idx, char_name in ordered:
        status = _place_character_in_ability_team(context, char_name, cell_idx, placed)
        if status == "placed":
            placed_count += 1

    if placed_count >= 1:
        log.info("[能力测验] 编队完成，成功上阵 %d 人，返回地图", placed_count)
        lw._click(context, BACK_TO_MAP_BUTTON[0], BACK_TO_MAP_BUTTON[1])
        return True

    log.warning("[能力测验] 编队失败：0 人成功上阵")
    return False


def pick_middle_buff(context):
    """增益三选一页面：点击中间卡片再点击确定。"""
    lw._click(context, BUFF_MIDDLE_CARD[0], BUFF_MIDDLE_CARD[1])
    time.sleep(BUFF_SETTLE)
    lw._click(context, BUFF_CONFIRM_BUTTON[0], BUFF_CONFIRM_BUTTON[1])
    return True


def _nearest_node_text(nodes, cx, cy, max_dist=120):
    """从 OCR 节点列表中找距离 (cx, cy) 最近的关卡编号文本。"""
    best_dist = max_dist
    best_text = ""
    for node in nodes or []:
        nx, ny = node["center"]
        dist = math.hypot(nx - cx, ny - cy)
        if dist <= best_dist:
            best_dist = dist
            best_text = node["text"]
    return best_text


def _record_stage_entered(stage_text):
    _ensure_round_started()
    _ROUND_STATE["battles_entered"] = int(_ROUND_STATE.get("battles_entered") or 0) + 1
    if stage_text:
        _ROUND_STATE["current_stage"] = str(stage_text)


def _try_select_node_on_screen(context):
    """扫描当前屏幕的亮黄条与 OCR 数字节点，尝试点击并确认是否弹出「确定」抽屉。"""
    img = lw._screencap(context)
    yellow_centers = find_yellow_node_candidates(img)
    attempted_centers = []
    ocr_nodes = None

    def _get_nodes():
        nonlocal ocr_nodes
        if ocr_nodes is None:
            try:
                rows = lw._ocr_words(context, img, MAP_NODE_ROI)
            except Exception:  # noqa: BLE001
                rows = []
            ocr_nodes = extract_map_nodes(rows)
        return ocr_nodes

    for cx, cy in yellow_centers:
        attempted_centers.append((cx, cy))
        lw._click(context, cx, cy)
        time.sleep(NODE_TAP_SETTLE)
        if _drawer_confirm_visible(context, lw._screencap(context)):
            stage_text = _nearest_node_text(_get_nodes(), cx, cy)
            _record_stage_entered(stage_text)
            log.info("[能力测验] 通过亮黄条选中可打节点 %s (%d, %d)", stage_text or "?", cx, cy)
            return True

    nodes = _get_nodes()

    for node in nodes:
        cx, cy = node["center"]
        if any(
            math.hypot(cx - ax, cy - ay) < MAP_NODE_DEDUP_DIST
            for ax, ay in attempted_centers
        ):
            continue
        lw._click(context, cx, cy)
        time.sleep(NODE_TAP_SETTLE)
        if _drawer_confirm_visible(context, lw._screencap(context)):
            _record_stage_entered(node["text"])
            log.info("[能力测验] 选中关卡节点 %s (%d, %d)", node["text"], cx, cy)
            return True

    return False


def extract_settlement_score(rows):
    """从累计积分区域 OCR 结果中提取最大数字串作为积分文本。"""
    best_num = ""
    best_val = -1
    for row in rows or []:
        text = str((row or {}).get("text") or "").replace(",", "").replace(" ", "")
        for match in re.findall(r"\d+", text):
            val = int(match)
            if val > best_val:
                best_val = val
                best_num = match
    return best_num


def record_settlement_and_close(context):
    """进度结算页：读取累计积分并点击关闭结算页。"""
    _ensure_round_started()
    try:
        img = lw._screencap(context)
        rows = lw._ocr_words(context, img, SETTLEMENT_SCORE_ROI)
        score = extract_settlement_score(rows)
        if score:
            _ROUND_STATE["score"] = score
            log.info("[能力测验] 记录进度结算累计积分：%s", score)
    except Exception as exc:  # noqa: BLE001
        log.warning("[能力测验] 读取进度结算积分失败：%r", exc)

    lw._click(context, SETTLEMENT_CLOSE_POINT[0], SETTLEMENT_CLOSE_POINT[1])
    return True


def _row_has_empty_slot_text(rows):
    for row in rows or []:
        text = str((row or {}).get("text") or "").replace(" ", "")
        if "暂无存档" in text:
            return True
    return False


def _find_save_button_center(context, img):
    try:
        rows = lw._ocr_words(context, img, SAVE_BUTTON_ROI)
    except Exception:  # noqa: BLE001
        rows = []
    for row in rows or []:
        text = str((row or {}).get("text") or "").replace(" ", "")
        if "保存" not in text:
            continue
        box = lw._box_xywh((row or {}).get("box"))
        if box is not None:
            return box[0] + box[2] // 2, box[1] + box[3] // 2
    return SAVE_BUTTON_FALLBACK


def save_to_empty_slot(context):
    """存档保存页：优先选择最靠上的「暂无存档」空槽位，然后点击右下角保存。"""
    mark_cleared()
    img = lw._screencap(context)
    chosen_idx = None
    for idx, roi in enumerate(SAVE_SLOT_ROIS):
        try:
            rows = lw._ocr_words(context, img, roi)
        except Exception:  # noqa: BLE001
            rows = []
        if _row_has_empty_slot_text(rows):
            chosen_idx = idx
            cx = roi[0] + roi[2] // 2
            cy = roi[1] + roi[3] // 2
            log.info("[能力测验] 检测到空存档槽位 %d，点击 (%d, %d)", idx + 1, cx, cy)
            lw._click(context, cx, cy)
            time.sleep(SAVE_SLOT_SETTLE)
            break

    if chosen_idx is None:
        diag.notify("能力测验：未检测到空存档，将覆盖默认槽位保存", level="warn")
        log.warning("[能力测验] 4 个存档槽位均非空，回退默认槽位保存")

    save_x, save_y = _find_save_button_center(context, img)
    lw._click(context, save_x, save_y)
    return True


def select_playable_map_node(context):
    """常规测试地图页：识别并点击可打的关卡节点（右侧弹出「确定」抽屉）。

    扫描策略：当前屏 → 向右滑一次（看后续关卡）→ 向左滑两次（拉回左边缘半露及更左侧关卡）。
    """
    if _try_select_node_on_screen(context):
        return True

    swipe_plan = (
        ("向右滑动地图一次", MAP_SWIPE_RIGHT),
        ("向左滑动地图回退（第 1 次）", MAP_SWIPE_LEFT),
        ("向左滑动地图检查左侧（第 2 次）", MAP_SWIPE_LEFT),
    )
    for label, coords in swipe_plan:
        log.info("[能力测验] 当前屏未找到可打节点，%s", label)
        lw._swipe(context, coords[0], coords[1], coords[2], coords[3])
        time.sleep(MAP_SWIPE_SETTLE)
        if _try_select_node_on_screen(context):
            return True

    log.warning("[能力测验] 未找到可点击进入的关卡节点")
    return False


# ============================================================
# CustomAction 封装（异常一律转 False，防止 ctypes 吞异常）
# ============================================================

def _safe_run(action_name, fn, *args, **kwargs):
    try:
        return bool(fn(*args, **kwargs))
    except Exception as exc:  # noqa: BLE001
        detail = "%s: %s" % (type(exc).__name__, exc)
        log.exception("[能力测验] %s 异常：%s", action_name, detail)
        try:
            diag.fail(action_name, actual="动作抛异常（%s）" % detail, expect="动作正常执行完成")
        except Exception:  # noqa: BLE001
            pass
        return False


AbilityTestSavePresetAction = TeamPresetSaveAction
AbilityTestCheckPresetAction = TeamPresetCheckAction


class AbilityTestApplyTeamAction(CustomAction):
    """注册名：ability_test_apply_team"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _parse_json_param(getattr(argv, "custom_action_param", None))
        team_source = str(param.get("team_source") or "preset_1").strip()
        return _safe_run(
            "ability_test_apply_team",
            apply_team_from_preset,
            context,
            team_source=team_source,
        )


class AbilityTestPickBuffAction(CustomAction):
    """注册名：ability_test_pick_buff"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run("ability_test_pick_buff", pick_middle_buff, context)


class AbilityTestSelectNodeAction(CustomAction):
    """注册名：ability_test_select_node"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run("ability_test_select_node", select_playable_map_node, context)


class AbilityTestInitRunsAction(CustomAction):
    """注册名：ability_test_init_runs"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _parse_json_param(getattr(argv, "custom_action_param", None))
        return _safe_run("ability_test_init_runs", lambda: init_runs(param.get("count", "1")) >= 1)


def _begin_round_and_click(context, argv):
    begin_round()
    box = lw._box_xywh(getattr(argv, "box", None))
    if box is not None and box[2] > 0 and box[3] > 0:
        lw._click(context, box[0] + box[2] // 2, box[1] + box[3] // 2)
    return True


class AbilityTestBeginRoundAction(CustomAction):
    """注册名：ability_test_begin_round"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run("ability_test_begin_round", _begin_round_and_click, context, argv)


class AbilityTestRecordSettlementAction(CustomAction):
    """注册名：ability_test_record_settlement"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run("ability_test_record_settlement", record_settlement_and_close, context)


class AbilityTestMarkClearedAction(CustomAction):
    """注册名：ability_test_mark_cleared"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run("ability_test_mark_cleared", mark_cleared)


class AbilityTestSaveEmptySlotAction(CustomAction):
    """注册名：ability_test_save_empty_slot"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run("ability_test_save_empty_slot", save_to_empty_slot, context)


class AbilityTestReportAbortAction(CustomAction):
    """注册名：ability_test_report_abort"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run("ability_test_report_abort", lambda: (report_round_abort(), True)[1])


class AbilityTestNextRound(CustomRecognition):
    """注册名：ability_test_next_round（汇报本轮战果并判断是否继续下一轮）"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        report_round_result()
        cur = int(_ROUND_STATE.get("current_run") or 0)
        total = int(_ROUND_STATE.get("total_runs") or 1)
        if cur < total:
            log.info("[能力测验] 第 %d/%d 轮结束，继续下一轮", cur, total)
            return CustomRecognition.AnalyzeResult(
                box=(433, 382, 211, 53),
                detail={"run": cur, "total": total},
            )
        log.info("[能力测验] 第 %d/%d 轮结束，全部轮次已完成", cur, total)
        return None

def _frame_mean_abs_diff(img_a, img_b):
    """计算两帧图像的平均绝对像素差；任一无效或尺寸不一致时返回 None。"""
    if img_a is None or img_b is None:
        return None
    try:
        a = np.asarray(img_a, dtype=np.int16)
        b = np.asarray(img_b, dtype=np.int16)
    except Exception:
        return None
    if a.size == 0 or b.size == 0 or a.shape != b.shape:
        return None
    return float(np.abs(a - b).mean())


def _ocr_has_any(context, img, roi, keywords):
    """在指定 ROI 内执行 OCR，去空格后判断是否命中任一关键词。"""
    if isinstance(keywords, str):
        keywords = (keywords,)
    norm_kws = [re.sub(r"\s+", "", str(kw or "")) for kw in keywords if kw]
    if not norm_kws:
        return False
    try:
        rows = lw._ocr_words(context, img, roi) or []
    except Exception:
        return False
    texts = [re.sub(r"\s+", "", str((row or {}).get("text") or "")) for row in rows]
    joined = "".join(texts)
    return any(kw in t for kw in norm_kws for t in texts) or any(
        kw in joined for kw in norm_kws
    )


def _find_ocr_box(context, img, roi, keywords):
    """在指定 ROI 内查找命中任一关键词的文本框 [x, y, w, h]。"""
    if isinstance(keywords, str):
        keywords = (keywords,)
    norm_kws = [re.sub(r"\s+", "", str(kw or "")) for kw in keywords if kw]
    if not norm_kws:
        return None
    try:
        rows = lw._ocr_words(context, img, roi) or []
    except Exception:
        return None
    for row in rows:
        text = re.sub(r"\s+", "", str((row or {}).get("text") or ""))
        if any(kw in text for kw in norm_kws):
            box = lw._box_xywh((row or {}).get("box"))
            if box is not None and box[2] > 0 and box[3] > 0:
                return box
            return (0, 0, 0, 0)
    return None


def _detect_post_battle_or_mask(context, img):
    """识别战后界面或常见弹窗遮罩，命中返回对应标签，否则返回 None。"""
    if _ocr_has_any(context, img, ROI_PROGRESS_SETTLEMENT, ("进度结算", "累计积分")):
        return "progress_settlement"
    if _ocr_has_any(context, img, ROI_VIEW_BUFF, ("查看增益",)):
        return "view_buff"
    if _ocr_has_any(context, img, ROI_PICK_BUFF, ("选择增益", "增益商店")):
        return "pick_buff"
    if _ocr_has_any(context, img, ROI_SAVE_PAGE, ("存档保存",)):
        return "save_page"
    if _ocr_has_any(context, img, ROI_HUB_NORMAL, ("常规测试",)) and _ocr_has_any(
        context, img, ROI_HUB_EXTREME, ("极限测试",)
    ):
        return "ability_hub"
    if _ocr_has_any(context, img, ROI_NETWORK_UNSTABLE, ("网络不稳定",)):
        return "network_unstable"
    if _ocr_has_any(context, img, ROI_CHIP_WAREHOUSE, ("芯片仓库已达上限",)):
        return "chip_warehouse"
    if _ocr_has_any(
        context,
        img,
        ROI_BATTLE_BANNER,
        ("战斗结束", "战斗胜利", "战斗失败", "战斗实败", "点击继续"),
    ):
        return "battle_banner"
    return None


def _detect_known_ability_or_home(context, img):
    """识别战后/弹窗、能力测验已知页面或游戏主界面。"""
    hit = _detect_post_battle_or_mask(context, img)
    if hit:
        return hit
    if _ocr_has_any(context, img, ROI_ABILITY_TEAM_TITLE, ("能力测验小队",)):
        return "ability_team"
    if _ocr_has_any(context, img, ROI_MAP_GIVEUP, ("放弃",)):
        return "ability_map"
    if _ocr_has_any(context, img, ROI_MAIN_CHUJI, ("出击",)):
        return "home"
    return None


def _game_package(context):
    """通过 adb shell 查询唯一匹配的 crosscore 游戏包名。"""
    try:
        output = (
            context.tasker.controller.post_shell("pm list packages", timeout=15000)
            .wait()
            .get()
        )
    except Exception:
        log.warning("[能力测验] pm list packages 执行失败", exc_info=True)
        return None
    packages = [
        line.strip().split(":", 1)[-1]
        for line in (output or "").splitlines()
        if PACKAGE_KEYWORD in line.lower()
    ]
    packages = [name for name in packages if name]
    if len(packages) != 1:
        log.error(
            "[能力测验] crosscore 系包命中 %d 个（%s），拒绝重启",
            len(packages),
            packages,
        )
        return None
    return packages[0]


def _restart_game(context):
    """兜底重启游戏进程：am force-stop + monkey。"""
    package = _game_package(context)
    if package is None:
        return False
    try:
        context.tasker.controller.post_shell(
            "am force-stop %s" % package, timeout=20000
        ).wait()
        time.sleep(1.0)
        context.tasker.controller.post_shell(
            "monkey -p %s -c android.intent.category.LAUNCHER 1" % package,
            timeout=20000,
        ).wait()
    except Exception:
        log.error("[能力测验] 重启游戏失败", exc_info=True)
        return False
    log.info("[能力测验] 已重启游戏进程 %s", package)
    return True


def _click_start_game_if_visible(context, img):
    """若启动页「开始游戏/点击进入」可见，点击并返回 True。"""
    box = _find_ocr_box(context, img, ROI_START_GAME, ("开始游戏", "点击进入"))
    if box is None:
        return False
    if box[2] > 0 and box[3] > 0:
        cx, cy = box[0] + box[2] // 2, box[1] + box[3] // 2
    else:
        cx, cy = 640, 482
    lw._click(context, cx, cy)
    return True


def _wait_startup_and_enter_home(context, timeout_sec=RECOVER_POLL_TIMEOUT_SEC):
    """轮询等待启动页进入游戏，直到命中已知能力测验页或主界面。"""
    deadline = time.monotonic() + float(timeout_sec)
    while time.monotonic() < deadline:
        if getattr(getattr(context, "tasker", None), "stopping", False):
            return False
        img = lw._screencap(context)
        if _detect_known_ability_or_home(context, img):
            return True
        if _click_start_game_if_visible(context, img):
            time.sleep(1.5)
            continue
        if _ocr_has_any(context, img, ROI_NETWORK_UNSTABLE, ("网络不稳定",)):
            lw._click(context, 646, 429)
            time.sleep(1.0)
            continue
        time.sleep(2.0)
    return False


def _try_restart_once(context, reason_label, notify_msg):
    """未超重启上限时执行一次重启并通知，否则 diag.fail 返回 False。"""
    restarts = int(_ROUND_STATE.get("restarts") or 0)
    if restarts >= MAX_RESTARTS_PER_TASK:
        diag.fail(
            "ability_test_wait_battle",
            actual="%s且已达重启上限" % reason_label,
            expect="战斗结束或界面恢复",
        )
        return False
    if not _restart_game(context):
        diag.fail(
            "ability_test_wait_battle",
            actual="%s且重启游戏失败" % reason_label,
            expect="战斗结束或界面恢复",
        )
        return False
    _ROUND_STATE["restarts"] = restarts + 1
    diag.notify(notify_msg, level="warn")
    time.sleep(3.0)
    return True


def wait_battle_result(
    context,
    stale_sec=ABILITY_STALE_FRAME_SEC,
    max_wait_sec=ABILITY_BATTLE_WAIT_MAX_SEC,
):
    """轮询等待能力测验战斗结果；检测画面静止卡死并支持有限次重启恢复。"""
    start_t = time.monotonic()
    last_change_t = start_t
    prev_img = None

    while True:
        if getattr(getattr(context, "tasker", None), "stopping", False):
            return False
        img = lw._screencap(context)
        if _detect_post_battle_or_mask(context, img):
            return True

        diff = _frame_mean_abs_diff(prev_img, img)
        now = time.monotonic()
        if prev_img is None or diff is None or diff > ABILITY_STALE_DIFF_THRESHOLD:
            prev_img = img
            last_change_t = now

        if (now - last_change_t) >= float(stale_sec):
            if _ocr_has_any(
                context,
                img,
                ROI_FULL_SCREEN,
                ("点击空白处关闭", "点击继续", "确定", "离开", "能力测验小队", "放弃"),
            ):
                return True
            return _try_restart_once(
                context,
                "画面长时间静止",
                "能力测验：画面静止超时，已重启游戏准备恢复",
            )

        if (now - start_t) >= float(max_wait_sec):
            return _try_restart_once(
                context,
                "等待战斗超时",
                "能力测验：等待战斗超时，已重启游戏准备恢复",
            )

        time.sleep(BATTLE_POLL_INTERVAL_SEC)


def recover_ability_screen(context):
    """异常恢复：识别已知界面、点击启动页或重启游戏回到主界面/能力测验页。"""
    img = lw._screencap(context)
    if _click_start_game_if_visible(context, img):
        time.sleep(1.5)
        return _wait_startup_and_enter_home(context)
    if _detect_known_ability_or_home(context, img):
        return True

    restarts = int(_ROUND_STATE.get("restarts") or 0)
    if restarts < MAX_RESTARTS_PER_TASK:
        if not _restart_game(context):
            diag.fail(
                "ability_test_recover_screen",
                actual="无法识别当前界面且重启游戏失败",
                expect="恢复至已知能力测验或主界面",
            )
            return False
        _ROUND_STATE["restarts"] = restarts + 1
        diag.notify("能力测验：异常恢复已重启游戏", level="warn")
        return _wait_startup_and_enter_home(context)

    diag.fail(
        "ability_test_recover_screen",
        actual="无法识别当前界面且已达重启上限",
        expect="恢复至已知能力测验或主界面",
    )
    return False


class AbilityTestWaitBattleAction(CustomAction):
    """注册名：ability_test_wait_battle"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _parse_json_param(getattr(argv, "custom_action_param", None))
        stale_sec = float(param.get("stale_sec", ABILITY_STALE_FRAME_SEC))
        max_wait_sec = float(param.get("max_wait_sec", ABILITY_BATTLE_WAIT_MAX_SEC))
        return _safe_run(
            "ability_test_wait_battle",
            wait_battle_result,
            context,
            stale_sec=stale_sec,
            max_wait_sec=max_wait_sec,
        )


class AbilityTestRecoverScreenAction(CustomAction):
    """注册名：ability_test_recover_screen"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        return _safe_run(
            "ability_test_recover_screen", recover_ability_screen, context
        )
