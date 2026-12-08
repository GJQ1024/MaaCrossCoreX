# -*- coding: utf-8 -*-
"""通用 · 编队预设持久化与公共识别/动作。

提供：
- 预设持久化：读写 config/team_presets.json（兼容迁移旧路径 config/ability_team_presets.json）
- CustomRecognition:
  - team_preset_ready (TeamPresetReady): 检查指定 preset_* 是否已就绪
- CustomAction:
  - team_preset_save (TeamPresetSaveAction): 从「第1战队」编队页读取当前阵容并保存到预设槽位
  - team_preset_check (TeamPresetCheckAction): 检查目标队伍来源是否已有可用预设
"""

import json
import logging
import os
import re
from datetime import datetime

from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import diag
import lastwar_team as lw

log = logging.getLogger("laa.team_presets")

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRESETS_PATH = os.path.join(_ROOT_DIR, "config", "team_presets.json")
LEGACY_PRESETS_PATH = os.path.join(_ROOT_DIR, "config", "ability_team_presets.json")

PRESET_SLOTS = ("preset_1", "preset_2", "preset_3")
TEMP_FIRST_TEAM_SLOT = "last_first_team"
VALID_SAVE_SLOTS = PRESET_SLOTS + (TEMP_FIRST_TEAM_SLOT,)

SLOT_LABELS = {
    "preset_1": "预设方案1",
    "preset_2": "预设方案2",
    "preset_3": "预设方案3",
    "last_first_team": "第1战队临时缓存",
}

FORMATION_NAME_ROI = (0, 0, 450, 160)
DEFAULT_MANUAL_SOURCE = "manual_formation"
_FORMATION_TEAM_RE = re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*战队")


def _parse_json_param(raw):
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _read_presets_json(target_path):
    """读取单个 presets JSON 文件；不存在或损坏返回 None。"""
    try:
        with open(target_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None

    if not isinstance(data, dict):
        return None

    presets = data.get("presets")
    if not isinstance(presets, dict):
        presets = {}

    return {
        "version": int(data.get("version") or 1),
        "presets": presets,
    }


def _write_presets_json(target_path, data):
    parent = os.path.dirname(os.path.abspath(target_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(target_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def load_preset_from_file(path=None, legacy_path=None):
    """读取编队预设 JSON；主路径缺失时兼容读取旧路径并自动迁移写入主路径。"""
    default = {"version": 1, "presets": {}}
    use_default_primary = path is None
    primary = PRESETS_PATH if use_default_primary else path
    if legacy_path is None and use_default_primary:
        legacy_path = LEGACY_PRESETS_PATH

    data = _read_presets_json(primary)
    if data is not None:
        return data

    if legacy_path and os.path.abspath(legacy_path) != os.path.abspath(primary):
        legacy_data = _read_presets_json(legacy_path)
        if legacy_data is not None:
            try:
                _write_presets_json(primary, legacy_data)
                log.info("[编队预设] 已从旧路径 %s 自动迁移到 %s", legacy_path, primary)
            except OSError as exc:
                log.warning("[编队预设] 迁移写入 %s 失败（%s），仅使用旧路径只读数据", primary, exc)
            return legacy_data

    return default


def save_preset_to_file(
    slot,
    cells,
    tall_cells=None,
    source="first_team",
    path=None,
    legacy_path=None,
):
    """保存指定槽位的编队预设到 JSON 文件。"""
    target_path = PRESETS_PATH if path is None else path
    if slot not in VALID_SAVE_SLOTS:
        raise ValueError("不支持的预设槽位：%r" % (slot,))

    clean_cells = {}
    for k, v in (cells or {}).items():
        if not v:
            continue
        try:
            idx = int(k)
        except (TypeError, ValueError):
            continue
        if 0 <= idx <= 8:
            clean_cells[str(idx)] = str(v).strip()

    clean_tall = []
    for item in (tall_cells or []):
        try:
            idx = int(item)
        except (TypeError, ValueError):
            continue
        if 0 <= idx <= 8 and idx not in clean_tall:
            clean_tall.append(idx)
    clean_tall.sort()

    data = load_preset_from_file(path=target_path, legacy_path=legacy_path)
    data["version"] = 1
    data["presets"][slot] = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "source": str(source or "first_team"),
        "cells": clean_cells,
        "tall_cells": clean_tall,
    }

    _write_presets_json(target_path, data)
    return data["presets"][slot]


def get_preset_entry(team_source, path=None, legacy_path=None):
    """获取指定 team_source 对应的预设记录；first_team 优先取临时缓存。"""
    data = load_preset_from_file(path=path, legacy_path=legacy_path)
    presets = data.get("presets") or {}
    if team_source == "first_team":
        entry = presets.get(TEMP_FIRST_TEAM_SLOT)
        if isinstance(entry, dict) and entry.get("cells"):
            return entry
        return presets.get("preset_1") if isinstance(presets.get("preset_1"), dict) else None
    entry = presets.get(team_source)
    return entry if isinstance(entry, dict) else None


def is_preset_ready(team_source, path=None, legacy_path=None):
    """仅当 team_source 为 preset_1/2/3 且本地已有非空 cells 时返回 True。"""
    if team_source not in PRESET_SLOTS:
        return False
    entry = get_preset_entry(team_source, path=path, legacy_path=legacy_path)
    if not isinstance(entry, dict):
        return False
    cells = entry.get("cells")
    return isinstance(cells, dict) and len(cells) > 0


def _detect_occupied_and_tall(context, image):
    """读取棋盘占用格并做竖长卡合并，返回 (occupied, tall_cells)。"""
    states = lw.board_states(image, context=context)
    raw_occupied = [idx for idx, st in enumerate(states) if st == "occupied"]
    expected = lw.read_team_count(context, image)

    if expected is None or len(raw_occupied) <= expected:
        return raw_occupied, []

    try:
        array = lw._to_rgb_array(image)
    except Exception:  # noqa: BLE001
        array = None

    merged = lw.merge_tall_cells(raw_occupied, expected, array=array)
    if merged is None:
        return raw_occupied, []

    removed = set(raw_occupied) - set(merged)
    tall_cells = sorted(
        cell - lw.CELL_COLUMNS
        for cell in removed
        if (cell - lw.CELL_COLUMNS) in merged
    )
    return merged, tall_cells


def _format_cells_summary(cells):
    ordered = []
    for k, v in (cells or {}).items():
        try:
            idx = int(k)
        except (TypeError, ValueError):
            idx = 99
        ordered.append((idx, str(v)))
    ordered.sort(key=lambda item: item[0])
    return " / ".join(name for _, name in ordered)


def _detect_formation_source(context, image, fallback=DEFAULT_MANUAL_SOURCE):
    """尝试从 3x3 编队页左上角 OCR 读取当前编队名（如第1战队/第2战队/第3战队）。"""
    if context is None or image is None:
        return fallback
    try:
        rows = lw._ocr_words(context, image, FORMATION_NAME_ROI)
    except Exception as exc:  # noqa: BLE001 - 编队名识别失败不阻塞保存
        log.debug("[编队预设] 识别当前编队名失败（%s），使用兜底 %s", exc, fallback)
        return fallback

    for row in rows or []:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        match = _FORMATION_TEAM_RE.search(text)
        if match:
            return f"第{match.group(1)}战队"
    return fallback


def _read_expected_team_count(context, image):
    """读取左上角「上阵 x/5」人数；仅当为 0..5 的 int 时返回，否则返回 None。"""
    expected = lw.read_team_count(context, image)
    if isinstance(expected, int) and not isinstance(expected, bool) and 0 <= expected <= 5:
        return expected
    return None


def _scan_formation_cells(context, candidate_cells, cells, expected_names=None, target_count=None):
    """按 candidate_cells 顺序补读尚未识别的角色格，读满 target_count 人时提前结束。"""
    for cell in candidate_cells:
        if target_count is not None and len(cells) >= target_count:
            break
        key = str(cell)
        if key in cells:
            continue
        name = lw.identify_cell_by_detail(context, cell, expected_names=expected_names)
        if name:
            cells[key] = name
        else:
            log.warning("[编队预设] 格 %d 未识别出角色名，跳过", cell)


def _merge_adjacent_tall_duplicates(cells, tall_cells):
    """同列上下相邻格识别为同一角色名时，判定为未合并的竖长卡并合并为上格。"""
    tall_set = set(tall_cells or ())
    numeric_cells = []
    for key in list(cells.keys()):
        try:
            numeric_cells.append(int(key))
        except (TypeError, ValueError):
            continue
    for cell in sorted(numeric_cells):
        upper_key = str(cell)
        lower_cell = cell + lw.CELL_COLUMNS
        lower_key = str(lower_cell)
        if upper_key in cells and lower_key in cells and cells[upper_key] == cells[lower_key]:
            log.info(
                "[编队预设] 格 %d 与格 %d 同名（%s），判定为竖长卡并合并",
                cell,
                lower_cell,
                cells[upper_key],
            )
            del cells[lower_key]
            tall_set.add(cell)
    return sorted(tall_set)


def save_preset_from_formation(context, slot="preset_1", path=None, source=None):
    """在当前 3x3 编队页读取阵容并保存到预设文件（支持第1/2/3等任意编队）。"""
    if slot not in VALID_SAVE_SLOTS:
        log.warning("[编队预设] 非法预设槽位 %r，回退为 preset_1", slot)
        slot = "preset_1"

    image = lw._screencap(context)
    occupied, tall_cells = _detect_occupied_and_tall(context, image)
    if not occupied:
        log.warning("[编队预设] 当前编队棋盘未检测到任何占用格，放弃保存")
        return False

    expected = _read_expected_team_count(context, image)
    resolved_source = str(source or "").strip() or _detect_formation_source(context, image)

    # 3x3 编队页点详情直接读角色名，不调 lw.read_roster（避免误点左上返回退出编队页）。
    expected_names = None

    cells = {}
    _scan_formation_cells(context, sorted(occupied), cells, expected_names=expected_names)
    tall_cells = _merge_adjacent_tall_duplicates(cells, tall_cells)

    if expected is not None and len(cells) < expected:
        log.warning(
            "[编队预设] 应读 %d 人，首轮仅识别 %d 人，开始补读一轮",
            expected,
            len(cells),
        )
        retry_image = lw._screencap(context)
        retry_occupied, retry_tall = _detect_occupied_and_tall(context, retry_image)
        if retry_tall:
            tall_cells = sorted(set(tall_cells) | set(retry_tall))
        excluded_lower = {
            cell + lw.CELL_COLUMNS
            for cell in tall_cells
            if str(cell) in cells
        }
        candidate_cells = sorted(
            cell
            for cell in (set(occupied) | set(retry_occupied))
            if cell not in excluded_lower
        )
        _scan_formation_cells(
            context,
            candidate_cells,
            cells,
            expected_names=expected_names,
            target_count=expected,
        )
        tall_cells = _merge_adjacent_tall_duplicates(cells, tall_cells)

    if not cells:
        log.warning("[编队预设] 未能识别出任何角色名，保存预设失败")
        return False

    saved = save_preset_to_file(
        slot=slot,
        cells=cells,
        tall_cells=tall_cells,
        source=resolved_source,
        path=path,
    )
    log.info(
        "[编队预设] 已保存预设 %s（source=%s）：%s（tall_cells=%s）",
        slot,
        saved["source"],
        saved["cells"],
        saved["tall_cells"],
    )
    slot_label = SLOT_LABELS.get(slot, slot)
    saved_count = len(saved["cells"])
    summary = _format_cells_summary(saved["cells"])
    if expected is not None and saved_count < expected:
        log.warning(
            "[编队预设] 补读后仍缺人：应读 %d 人，实读 %d 人",
            expected,
            saved_count,
        )
        diag.notify(
            f"编队预设 [{slot_label}] 已保存（应读{expected}人，实读{saved_count}人）：{summary}",
            level="warning",
        )
    else:
        diag.notify(
            f"编队预设 [{slot_label}] 已保存（{saved_count}人）：{summary}",
            level="success",
        )
    return True


def _safe_run(action_name, fn, *args, **kwargs):
    try:
        return bool(fn(*args, **kwargs))
    except Exception as exc:  # noqa: BLE001
        detail = "%s: %s" % (type(exc).__name__, exc)
        log.exception("[编队预设] %s 异常", action_name)
        try:
            diag.fail(action_name, actual="动作抛异常（%s）" % detail, expect="动作正常执行完成")
        except Exception:  # noqa: BLE001
            pass
        return False


class TeamPresetReady(CustomRecognition):
    """注册名：team_preset_ready（兼容 ability_test_preset_ready）"""

    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        param = _parse_json_param(getattr(argv, "custom_recognition_param", None))
        team_source = str(param.get("team_source") or "preset_1").strip()
        if is_preset_ready(team_source):
            log.info("[编队预设] 本地预设 %s 已就绪", team_source)
            return CustomRecognition.AnalyzeResult(
                box=(0, 0, 1, 1),
                detail={"team_source": team_source, "ready": True},
            )
        log.info("[编队预设] 需要先读取第1战队阵容（team_source=%s）", team_source)
        return None


class TeamPresetSaveAction(CustomAction):
    """注册名：team_preset_save（兼容 ability_test_save_preset）"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _parse_json_param(getattr(argv, "custom_action_param", None))
        slot = str(param.get("slot") or "preset_1").strip()
        source = str(param.get("source") or "").strip() or None
        return _safe_run(
            "team_preset_save",
            save_preset_from_formation,
            context,
            slot=slot,
            source=source,
        )


class TeamPresetCheckAction(CustomAction):
    """注册名：team_preset_check（兼容 ability_test_check_preset）"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _parse_json_param(getattr(argv, "custom_action_param", None))
        team_source = str(param.get("team_source") or "preset_1").strip()
        ready = is_preset_ready(team_source)
        if not ready:
            log.info("[编队预设] check_preset: team_source=%s 需要去第1战队读取", team_source)
        else:
            log.info("[编队预设] check_preset: team_source=%s 本地预设已就绪", team_source)
        return ready
