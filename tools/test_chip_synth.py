# -*- coding: utf-8 -*-
"""Offline tests for chip synthesis thresholds, icon long-press and currency ledger."""

from pathlib import Path
from types import SimpleNamespace
import contextlib
import io
import json
import logging
import os
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
# 红测用：MCC_CHIP_SYNTH_AGENT_DIR 指向改前备份目录，同一份测试跑老实现必须变红。
AGENT_DIR = Path(os.environ.get("MCC_CHIP_SYNTH_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

import chip_synth  # noqa: E402


def _detail(main, subs):
    return {
        "main_skill": {"name": "连击", "level": main},
        "sub_skills": [
            {"name": name, "level": level}
            for name, level in zip(("攻击", "命中", "暴伤"), subs)
        ],
    }


def test_default_threshold_comes_from_interface():
    assert chip_synth._default_threshold() == "2/1/1/1"
    assert chip_synth._parse_threshold(chip_synth._default_threshold()) == [2, 1, 1, 1]
    assert chip_synth._resolve_options({})["qualities"] == ["R5"]
    assert chip_synth._parse_threshold("2/1/1") is None
    assert chip_synth._parse_threshold("2/1/1/x") is None
    assert chip_synth._parse_threshold("9/1/1/1") == [3, 1, 1, 1]


def test_level_equal_to_threshold_counts_as_hit():
    threshold = [2, 1, 1, 1]
    # 档 2 边界：主=阈值、三副全部等于阈值 → 命中
    assert chip_synth._verdict(_detail(2, (1, 1, 1)), threshold) == (
        True, "主2副全≤1/1/1", ""
    )
    # 副技能超出 1 级 → 保留
    hit, tier, reason = chip_synth._verdict(_detail(2, (1, 2, 1)), threshold)
    assert hit is False and tier == "" and "副2" in reason
    # 档 1：主 1 级完全不看副技能 → 命中
    assert chip_synth._verdict(_detail(1, (3, 3, 3)), threshold) == (True, "主1", "")
    # 主技能超出阈值 → 保留
    assert chip_synth._verdict(_detail(3, (1, 1, 1)), threshold)[0] is False


def test_missing_threshold_config_keeps_every_chip():
    hit, tier, reason = chip_synth._verdict(_detail(1, (1, 1, 1)), [])
    assert hit is False and tier == "" and reason == "阈值未配置"


def test_signature_ignores_dynamic_detail_fields():
    base = _detail(2, (1, 1, 1))
    same = dict(base, _lock_toggle_point=(1207, 155))
    assert chip_synth._signature(base) == chip_synth._signature(same)
    changed = _detail(2, (1, 2, 1))
    assert chip_synth._signature(base) != chip_synth._signature(changed)


class _FakeSession:
    def __init__(self, threshold=None):
        self.shots = []
        self.report = {"truncated": False}
        self.options = {
            "threshold": threshold or [2, 1, 1, 1],
            "threshold_raw": "/".join(str(v) for v in (threshold or [2, 1, 1, 1])),
        }

    def shot(self, _context, name):
        self.shots.append(name)
        return name


def _entry():
    return {"skill": "连击", "scanned": 0, "locked_skipped": 0, "notes": []}


def test_icon_point_lands_on_chip_icon():
    """长按落点必须落在芯片图标上：图标实测 x 226-274 / y 194-252（栅格单元中心 254,228）。"""
    point = chip_synth._icon_point({"point": (254, 228)})
    assert point == (250, 223)
    assert 226 <= point[0] <= 274 and 194 <= point[1] <= 252
    for _duration, dx, dy in chip_synth.DETAIL_ATTEMPTS:
        assert abs(dx) <= chip_synth.ICON_HALF[0]
        assert abs(dy) <= chip_synth.ICON_HALF[1]
    # 第二次重试必须换落点，且落点仍在图标内
    _duration, dx, dy = chip_synth.DETAIL_ATTEMPTS[1]
    second = (point[0] + dx, point[1] + dy)
    assert second != point
    assert 226 <= second[0] <= 274 and 194 <= second[1] <= 252


class _FakeSynth:
    def __init__(self, options, dry_run=False):
        self.options = options
        self.dry_run = dry_run
        self.dir = Path("sandbox/test")
        self.report = {"status": "running", "mode": "REAL"}

    def flush(self):
        pass


def test_init_without_skills_overrides_to_skip():
    action = chip_synth.ChipSynthAction()
    calls = []
    context = SimpleNamespace(override_next=lambda node, nxt: calls.append((node, list(nxt))))
    original_config = chip_synth._config_options
    original_synth = chip_synth._Synth
    chip_synth._config_options = lambda: {"skills": [], "threshold": "2/1/1/1"}
    chip_synth._Synth = _FakeSynth
    try:
        ok_skip = action._init(context, None, {"dry_run": True})
        skip_status = chip_synth._SESSION["status"]
        chip_synth._config_options = lambda: {"skills": ["连击"], "threshold": "2/1/1/1"}
        ok_ready = action._init(context, None, {"dry_run": True})
        ready_status = chip_synth._SESSION["status"]
    finally:
        chip_synth._config_options = original_config
        chip_synth._Synth = original_synth

    assert ok_skip is True and skip_status == "skip"
    assert calls == [("芯片合成_初始化", ["芯片合成_跳过"])]
    assert ok_ready is True and ready_status == "ready"


def _patch_synth_once_primitives(slots_empty, cost_text="消耗道具  210"):
    """把 _synth_once 依赖的界面原语替换成可控结果，返回恢复函数。

    cost_text=None 模拟「消耗道具」那行没读出来（只剩确定/取消）。
    """
    originals = {
        name: getattr(chip_synth, name)
        for name in ("_click_text", "_shot", "_ocr", "_filled_count", "_dismiss_output")
    }
    original_sleep = chip_synth.time.sleep
    chip_synth._click_text = lambda *args, **kwargs: True
    chip_synth._shot = lambda _context: "frame"
    texts = [("确定", (0, 0, 1, 1)), ("取消", (0, 0, 1, 1))]
    if cost_text is not None:
        texts.append((cost_text, (0, 0, 1, 1)))
    chip_synth._ocr = lambda _context, _image, _roi: list(texts)
    chip_synth._filled_count = lambda _image: 0 if slots_empty else 3
    chip_synth._dismiss_output = lambda _context: True
    chip_synth.time.sleep = lambda _seconds: None

    def restore():
        for name, value in originals.items():
            setattr(chip_synth, name, value)
        chip_synth.time.sleep = original_sleep

    return restore


def _picked_card():
    return {"row": 0, "col": 0, "detail": _detail(2, (1, 1, 1)),
            "detail_text": "连击2 [攻击1/命中1/暴伤1]"}


def _synth_once(currency_after, slots_empty, cost_text="消耗道具  210"):
    action = chip_synth.ChipSynthAction()
    session = SimpleNamespace(dir=Path("sandbox/test"), report={},
                              shot=lambda _context, _name: None)
    action._currency = lambda _context: currency_after
    restore = _patch_synth_once_primitives(slots_empty, cost_text)
    try:
        return action._synth_once(SimpleNamespace(), session, {"skill": "连击"}, 19061,
                                  [_picked_card()])
    finally:
        restore()


def test_synth_once_committed_when_currency_drops_by_cost():
    output = _synth_once(18851, True)  # 正好少 210
    assert output["state"] == "synth_committed"
    assert output["cost"] == 210 and output["delta"] == 210
    assert output["materials"] == [{"row": 1, "col": 1, "levels": [2, 1, 1, 1],
                                    "detail": "连击2 [攻击1/命中1/暴伤1]"}]
    # 产出那张不读属性：返回里不带 detail / levels
    assert "detail" not in output and "levels" not in output


def test_synth_once_cost_source_is_ocr_when_read():
    output = _synth_once(18851, True)
    assert output["cost_source"] == "ocr" and output["cost"] == 210


def test_synth_once_cost_unconfirmed_when_cost_not_read():
    # 钱扣了、槽也空了，但「消耗道具」没读出来 → 本轮判成本未确认，不静默按 210 记账
    output = _synth_once(18851, True, cost_text=None)
    assert output["state"] == "cost_unconfirmed"
    assert output["cost_source"] == "fallback" and output["cost"] == 210
    assert output["delta"] == 210


def test_synth_once_failed_when_currency_unchanged():
    output = _synth_once(19061, True)  # 没扣钱
    assert output["state"] == "failed"
    assert output["delta"] == 0 and output["cost"] == 210


def test_synth_once_failed_when_delta_is_not_exact_cost():
    output = _synth_once(18961, True)  # 只少 100，不是「正好等于消耗道具」
    assert output["state"] == "failed"
    assert output["delta"] == 100


def test_synth_once_failed_when_slots_not_empty():
    output = _synth_once(18851, False)  # 钱扣了但材料槽没清空
    assert output["state"] == "failed"
    assert output["delta"] == 210 and output["slots_empty"] is False


class _ProcessSession:
    def __init__(self):
        self.shots = []
        self.dry_run = False
        self.max_rounds = 1
        self.options = {"threshold": [2, 1, 1, 1], "threshold_raw": "2/1/1/1"}
        self.report = {"currency_before": 19061, "currency_after": None,
                       "produced": [], "skills": [], "truncated": False}

    def shot(self, _context, name):
        self.shots.append(name)
        return name

    def flush(self):
        pass


def _process_entry():
    return {"skill": "连击", "scanned": 0, "eligible": 0, "locked_skipped": 0,
            "rounds": 0, "consumed_chips": 0, "consumed_currency": 0,
            "outputs": [], "status": "pending", "notes": [], "cards": []}


def _cards(count):
    return [
        {"point": (254 + (i % 3) * 122, 228 + (i // 3) * 122), "row": i // 3, "col": i % 3,
         "detail": _detail(2, (1, 1, 1)), "detail_text": "连击2 [攻击1/命中1/暴伤1]"}
        for i in range(count)
    ]


def test_process_skill_stops_when_currency_mismatch():
    action = chip_synth.ChipSynthAction()
    session = _ProcessSession()
    entry = _process_entry()
    action._clear_slots = lambda *args, **kwargs: True
    action._apply_filter = lambda *args, **kwargs: True
    action._list_empty = lambda *args, **kwargs: False
    action._scan = lambda *args, **kwargs: _cards(3)
    action._select_three = lambda *args, **kwargs: _cards(3)
    action._currency = lambda *args, **kwargs: 19061
    action._synth_once = lambda *args, **kwargs: {
        "state": "failed", "cost": 210, "delta": 0, "slots_empty": True, "materials": []}
    context = SimpleNamespace(tasker=SimpleNamespace(running=True))
    try:
        ok = action._process_skill(context, session, "连击", entry)
    finally:
        for name in ("_clear_slots", "_apply_filter", "_list_empty", "_scan",
                     "_select_three", "_currency", "_synth_once"):
            delattr(action, name)

    assert ok is True
    assert entry["status"] == "synth_failed"
    assert entry["rounds"] == 0 and entry["consumed_currency"] == 0
    assert any("交易未确认" in note for note in entry["notes"])


def test_process_skill_stops_when_cost_unconfirmed():
    action = chip_synth.ChipSynthAction()
    session = _ProcessSession()
    session.max_rounds = 3
    entry = _process_entry()
    action._clear_slots = lambda *args, **kwargs: True
    action._apply_filter = lambda *args, **kwargs: True
    action._list_empty = lambda *args, **kwargs: False
    action._scan = lambda *args, **kwargs: _cards(3)
    action._select_three = lambda *args, **kwargs: _cards(3)
    action._currency = lambda *args, **kwargs: 19061
    action._synth_once = lambda *args, **kwargs: {
        "state": "cost_unconfirmed", "cost": 210, "cost_source": "fallback",
        "delta": 210, "slots_empty": True, "materials": []}
    context = SimpleNamespace(tasker=SimpleNamespace(running=True))
    try:
        ok = action._process_skill(context, session, "连击", entry)
    finally:
        for name in ("_clear_slots", "_apply_filter", "_list_empty", "_scan",
                     "_select_three", "_currency", "_synth_once"):
            delattr(action, name)

    assert ok is True
    assert entry["status"] == "cost_unconfirmed"
    assert entry["stop_reason"] == "cost_unconfirmed"
    assert entry["rounds"] == 0 and entry["consumed_currency"] == 0
    assert entry["cost_sources"] == ["fallback"]
    assert any("成本未确认" in note for note in entry["notes"])


def test_process_skill_keeps_going_while_currency_drops():
    action = chip_synth.ChipSynthAction()
    session = _ProcessSession()
    session.max_rounds = None
    entry = _process_entry()
    scans = [_cards(6), _cards(3), _cards(2)]
    action._clear_slots = lambda *args, **kwargs: True
    action._apply_filter = lambda *args, **kwargs: True
    action._list_empty = lambda *args, **kwargs: False
    def fake_scan(_context, _session, _skill, _entry):
        found = scans.pop(0)
        _entry["cards"] = list(found)
        return list(found)

    action._scan = fake_scan
    action._select_three = lambda *args, **kwargs: _cards(3)
    action._currency = lambda *args, **kwargs: 19061 - 210 * entry["rounds"]
    action._synth_once = lambda *args, **kwargs: {
        "state": "synth_committed", "cost": 210, "delta": 210, "slots_empty": True,
        "materials": []}
    context = SimpleNamespace(tasker=SimpleNamespace(running=True))
    try:
        ok = action._process_skill(context, session, "连击", entry)
    finally:
        for name in ("_clear_slots", "_apply_filter", "_list_empty", "_scan",
                     "_select_three", "_currency", "_synth_once"):
            delattr(action, name)

    assert ok is True
    assert entry["rounds"] == 2 and entry["consumed_currency"] == 420
    assert entry["states"] == ["synth_committed", "synth_committed"]
    assert entry["status"] == "done"
    assert entry["remaining_cards"] == _cards(2)
    assert entry["stop_reason"] == "stock_short"


def test_process_skill_stops_at_max_rounds():
    """第一行每次都满 3 张命中 → 一直合到 max_rounds 才停。"""
    action = chip_synth.ChipSynthAction()
    session = _ProcessSession()
    session.max_rounds = 3
    entry = _process_entry()
    action._clear_slots = lambda *args, **kwargs: True
    action._apply_filter = lambda *args, **kwargs: True
    action._list_empty = lambda *args, **kwargs: False
    action._scan = lambda _context, _session, _skill, _entry: _cards(3)
    action._select_three = lambda *args, **kwargs: _cards(3)
    action._currency = lambda *args, **kwargs: 19061 - 210 * entry["rounds"]
    action._synth_once = lambda *args, **kwargs: {
        "state": "synth_committed", "cost": 210, "delta": 210, "slots_empty": True,
        "materials": []}
    context = SimpleNamespace(tasker=SimpleNamespace(running=True))
    try:
        ok = action._process_skill(context, session, "连击", entry)
    finally:
        for name in ("_clear_slots", "_apply_filter", "_list_empty", "_scan",
                     "_select_three", "_currency", "_synth_once"):
            delattr(action, name)

    assert ok is True
    assert entry["rounds"] == 3 and entry["consumed_currency"] == 630
    assert entry["stop_reason"] == "max_rounds"
    assert any("max_rounds" in note for note in entry["notes"])


def test_unknown_detail_blocks_synthesis():
    """有明细未知的卡时判定不完整，不许往合成推进。"""
    action = chip_synth.ChipSynthAction()
    session = _ProcessSession()
    entry = {"skill": "连击", "scanned": 12, "eligible": 3, "locked_skipped": 0,
             "rounds": 0, "consumed_chips": 0, "consumed_currency": 0,
             "outputs": [], "status": "pending", "notes": [], "cards": [],
             "unknown": 2, "unknown_cards": [{"row": 1, "col": 1, "reason": "详情打不开"}],
             "scan_truncated": False}
    cards = [
        {"point": (254, 228), "row": 0, "col": 0, "detail": _detail(2, (1, 1, 1)),
         "detail_text": "连击2 [攻击1/命中1/暴伤1]"},
        {"point": (376, 228), "row": 0, "col": 1, "detail": _detail(2, (1, 1, 1)),
         "detail_text": "连击2 [攻击1/命中1/暴伤1]"},
        {"point": (498, 228), "row": 0, "col": 2, "detail": _detail(2, (1, 1, 1)),
         "detail_text": "连击2 [攻击1/命中1/暴伤1]"},
    ]
    synth_calls = []
    action._clear_slots = lambda *args, **kwargs: True
    action._apply_filter = lambda *args, **kwargs: True
    action._list_empty = lambda *args, **kwargs: False
    action._scan = lambda *args, **kwargs: list(cards)
    action._select_three = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("不许选卡"))
    action._synth_once = lambda *args, **kwargs: synth_calls.append(1)
    context = SimpleNamespace(tasker=SimpleNamespace(running=True))
    try:
        with _temp_steps():
            ok = action._process_skill(context, session, "连击", entry)
    finally:
        for name in ("_clear_slots", "_apply_filter", "_list_empty", "_scan",
                     "_select_three", "_synth_once"):
            delattr(action, name)

    assert ok is True
    assert entry["status"] == "incomplete"
    assert synth_calls == [] and entry["rounds"] == 0
    assert any("明细未知" in note for note in entry["notes"])
    # P-161：出口码要落到 entry，让报告能分清「为什么一张没合」
    assert entry["exit_reason"] == chip_synth.SKIP_INCOMPLETE
    assert entry["skipped"] is True


def _patch_scan_primitives(open_ok, cells_move, present=None):
    originals = {
        name: getattr(chip_synth, name)
        for name in ("_shot", "_card_present", "_filled_count", "_open_detail",
                     "_close_detail", "_swipe", "_cell_diff", "_crop_grid")
    }
    present = {(254, 228)} if present is None else present
    chip_synth._shot = lambda _context: "frame"
    chip_synth._card_present = lambda _image, point: point in present
    chip_synth._filled_count = lambda _image: 0
    chip_synth._open_detail = lambda _context, _point, _evidence=None: open_ok
    chip_synth._close_detail = lambda _context: True
    chip_synth._swipe = lambda *args, **kwargs: None
    chip_synth._cell_diff = lambda before, after: cells_move
    chip_synth._crop_grid = lambda image: image

    def restore():
        for name, value in originals.items():
            setattr(chip_synth, name, value)

    return restore


def test_scan_never_opens_detail():
    """P-161（用户 m09198）：扫描只数卡，一张详情都不长按；unknown 由选卡阶段判定。"""
    action = chip_synth.ChipSynthAction()
    session = SimpleNamespace(report={}, options={"threshold": [2, 1, 1, 1],
                                                 "threshold_raw": "2/1/1/1"})
    entry = {"skill": "连击", "scanned": 0, "locked_skipped": 0, "notes": [], "cards": []}
    opened = []
    restore = _patch_scan_primitives(open_ok=True, cells_move=0.0)
    original_open = chip_synth._open_detail
    chip_synth._open_detail = lambda *a, **k: opened.append(1) or original_open(*a, **k)
    try:
        candidates = action._scan(SimpleNamespace(), session, "连击", entry)
    finally:
        chip_synth._open_detail = original_open
        restore()

    assert len(candidates) == 1 and opened == []
    assert entry["scanned"] == 1 and entry.get("unknown", 0) == 0
    assert entry["read_scope"] == chip_synth.READ_SCOPE
    assert session.report["read_scope"] == chip_synth.READ_SCOPE


def test_scan_counts_cards_without_reading_details():
    action = chip_synth.ChipSynthAction()
    session = SimpleNamespace(report={}, options={"threshold": [2, 1, 1, 1],
                                                 "threshold_raw": "2/1/1/1"})
    entry = {"skill": "连击", "scanned": 0, "locked_skipped": 0, "notes": [], "cards": []}
    present = {(x, chip_synth.GRID_ROWS[0]) for x in chip_synth.GRID_COLS}
    restore = _patch_scan_primitives(open_ok=True, cells_move=9.9, present=present)
    action._read_detail = lambda _context, _evidence=None: (_ for _ in ()).throw(
        AssertionError("扫描阶段不许读详情"))
    try:
        candidates = action._scan(SimpleNamespace(), session, "连击", entry)
    finally:
        restore()
        del action._read_detail

    assert len(candidates) == 3
    assert entry["scanned"] == 3 and entry["scanned_scope"] == "rows_until_three"
    assert session.report["scanned_scope"] == "rows_until_three"
    assert session.report.get("scan_truncated") is not True
    # 第一行就够 3 张 → 不多看第二行
    assert entry["scanned_rows"] == 1
    assert {card["detail"] for card in entry["cards"]} == {""}


def test_scan_collects_two_rows_when_first_row_partial():
    """第一行只有 2 格有卡、第二行有卡 → 两行都数进来（只数卡，不判命中）。"""
    action = chip_synth.ChipSynthAction()
    session = SimpleNamespace(report={}, options={"threshold": [2, 1, 1, 1],
                                                 "threshold_raw": "2/1/1/1"})
    entry = {"skill": "连击", "scanned": 0, "locked_skipped": 0, "notes": [], "cards": []}
    present = {(chip_synth.GRID_COLS[0], chip_synth.GRID_ROWS[0]),
               (chip_synth.GRID_COLS[1], chip_synth.GRID_ROWS[0]),
               (chip_synth.GRID_COLS[0], chip_synth.GRID_ROWS[1])}
    restore = _patch_scan_primitives(open_ok=True, cells_move=0.0, present=present)
    try:
        candidates = action._scan(SimpleNamespace(), session, "连击", entry)
    finally:
        restore()

    assert len(candidates) == 3
    assert entry["scanned"] == 3
    assert entry["scanned_rows"] == 2


def _four_row_groups():
    """四行分组：主技能行 OCR 只回「等级。」（真机稳定态就是这样），副技能三行正常。"""
    return [
        {"y": 236.0, "items": [("暴怒", [536, 224, 40, 26]), ("等级。", [704, 225, 48, 24])]},
        {"y": 289.0, "items": [("命中", [536, 278, 38, 21]), ("等级.1", [705, 278, 90, 20])]},
        {"y": 337.0, "items": [("坚韧", [536, 327, 38, 22]), ("等级.1", [705, 328, 89, 19])]},
        {"y": 386.0, "items": [("攻击", [536, 376, 37, 23]), ("等级.2", [705, 377, 66, 21])]},
    ]


def test_main_level_comes_from_template_not_ocr():
    groups = _four_row_groups()
    # 旧路径：主技能行 OCR 没有数字 → 整张卡判未知
    assert chip_synth._detail_from_groups(groups) is None
    # 新路径：主技能等级由模板给出，OCR 只负责技能名与副技能三行
    detail = chip_synth._detail_from_groups(groups, 3)
    assert detail["main_skill"] == {"name": "暴怒", "level": 3}
    assert [sub["name"] for sub in detail["sub_skills"]] == ["命中", "坚韧", "攻击"]
    assert [sub["level"] for sub in detail["sub_skills"]] == [1, 1, 2]
    # 模板读不出等级时不能退化成 1 级
    assert chip_synth._detail_from_groups(groups, None) is None


def test_main_level_below_threshold_is_unknown():
    blank = np.full((720, 1280, 3), 128, dtype=np.uint8)
    level, scores = chip_synth._match_main_level(blank)
    assert level is None
    assert max(scores.values()) < chip_synth.MAIN_LEVEL_THRESHOLD


def _pasted_level(level):
    """把某一级模板贴回主技能行的实际坐标，造一张「只含该等级」的最小画布。"""
    tpl = chip_synth._level_templates()[level]
    canvas = np.full((720, 1280, 3), 88, dtype=np.uint8)  # 主技能行深棕底
    canvas[229:229 + tpl.shape[0], 758:758 + tpl.shape[1], :] = tpl[..., None].astype(np.uint8)
    return canvas


def test_main_level_templates_recognize_themselves():
    templates = chip_synth._level_templates()
    assert sorted(templates) == [1, 2, 3]
    for level, tpl in templates.items():
        canvas = np.full((720, 1280, 3), 88, dtype=np.uint8)  # 主技能行深棕底
        x, y, = 758, 229
        canvas[y:y + tpl.shape[0], x:x + tpl.shape[1], :] = tpl[..., None].astype(np.uint8)
        got, scores = chip_synth._match_main_level(canvas)
        assert got == level, (level, scores)
        assert scores[level] >= chip_synth.MAIN_LEVEL_THRESHOLD


def test_main_level_width_matches_each_grade():
    """三种等级各自的宽度判据：1 级窄（<=6），2/3 级宽（>=7）。"""
    widths = {}
    x, y, w, h = chip_synth.MAIN_LEVEL_ROI
    for level in (1, 2, 3):
        frame = _pasted_level(level)
        gray = chip_synth._gray(frame)
        _, at = chip_synth._ncc_best(gray[y:y + h, x:x + w], chip_synth._level_templates()[level])
        top, left = y + at[1], x + at[0]
        widths[level] = chip_synth._digit_width(gray, top, left)
    assert widths[1] <= chip_synth.MAIN_LEVEL_WIDTH_SPLIT
    assert widths[2] > chip_synth.MAIN_LEVEL_WIDTH_SPLIT
    assert widths[3] > chip_synth.MAIN_LEVEL_WIDTH_SPLIT


def test_main_level_threshold_boundary():
    """阈值 0.85 的边界：0.86 通过，0.849/0.84 判 unknown（宽度须与模板一致）。"""
    assert chip_synth.MAIN_LEVEL_THRESHOLD == 0.85
    original = chip_synth._ncc_best
    lv2 = chip_synth._level_templates()[2]
    try:
        for value, expect in ((0.86, 2), (0.849, None), (0.84, None)):
            def fake(patch, template, v=value):
                score = v if template is lv2 else max(0.0, v - 0.3)
                return score, (4, 15)  # 命中位置对齐画布里 lv2 模板的粘贴点 (x=758, y=229)
            chip_synth._ncc_best = fake
            level, scores = chip_synth._match_main_level(_pasted_level(2))
            assert level == expect, (value, level, scores)
    finally:
        chip_synth._ncc_best = original


def test_main_level_width_conflict_is_unknown():
    """宽度与模板结论不一致 → unknown，绝不按模板硬报等级。"""
    original = chip_synth._digit_width
    try:
        # 模板说 1 级，宽度却说「宽」（>=7）→ 冲突
        chip_synth._digit_width = lambda *args: 8
        level, scores = chip_synth._match_main_level(_pasted_level(1))
        assert level is None and scores[1] >= chip_synth.MAIN_LEVEL_THRESHOLD
        # 模板说 2/3 级，宽度却说「窄」（<=6）→ 冲突
        chip_synth._digit_width = lambda *args: 4
        for grade in (2, 3):
            level, scores = chip_synth._match_main_level(_pasted_level(grade))
            assert level is None, (grade, scores)
    finally:
        chip_synth._digit_width = original


def test_main_level_width_unreadable_is_unknown():
    """宽度读不出或超出生理范围（<3 或 >10）→ unknown。"""
    original = chip_synth._digit_width
    try:
        for width in (None, 2, 11):
            chip_synth._digit_width = lambda *args, w=width: w
            level, _ = chip_synth._match_main_level(_pasted_level(2))
            assert level is None, width
    finally:
        chip_synth._digit_width = original


def test_init_always_uses_real_synthesis_mode():
    action = chip_synth.ChipSynthAction()
    context = SimpleNamespace(override_next=lambda *args: None,
                              tasker=SimpleNamespace(running=True))
    original_config = chip_synth._config_options
    original_synth = chip_synth._Synth
    created = []

    class _CaptureSession:
        def __init__(self, options):
            self.options = options
            self.dir = Path("sandbox/test")
            self.report = {"status": "running", "mode": "REAL"}
            self.max_rounds = None
            created.append(self)

        def flush(self):
            pass

    chip_synth._config_options = lambda: {"skills": ["连击"], "threshold": "2/1/1/1"}
    chip_synth._Synth = _CaptureSession
    env_names = ("LAA_CHIP_SYNTH_REAL", "LAA_CHIP_SYNTH_MAX_ROUNDS")
    saved = {name: os.environ.get(name) for name in env_names}
    try:
        for name in env_names:
            os.environ.pop(name, None)
        action._init(context, None, {"max_rounds": 5})
        assert created[-1].report["mode"] == "REAL"
        assert created[-1].max_rounds == 5
        action._init(context, None, {"dry_run": True, "max_rounds": 5})
        assert created[-1].report["mode"] == "REAL"
        os.environ["LAA_CHIP_SYNTH_REAL"] = "0"
        action._init(context, None, {})
        assert created[-1].report["mode"] == "REAL"
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        chip_synth._config_options = original_config
        chip_synth._Synth = original_synth


def _run_init_with_config(config):
    """用给定 _config_options 返回值跑一次 _init，返回 (report, override 调用)。"""
    action = chip_synth.ChipSynthAction()
    calls = []
    context = SimpleNamespace(override_next=lambda node, nxt: calls.append((node, list(nxt))))
    original_config = chip_synth._config_options
    original_synth = chip_synth._Synth
    chip_synth._config_options = lambda: dict(config)
    chip_synth._Synth = _FakeSynth
    try:
        action._init(context, None, {"dry_run": True})
        report = chip_synth._SESSION["synth"].report
    finally:
        chip_synth._config_options = original_config
        chip_synth._Synth = original_synth
    return report, calls


def _capture_stdout(fn):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        fn()
    return buffer.getvalue()


def test_skip_reason_no_main_skill():
    report, calls = _run_init_with_config({
        "skills": [], "threshold": "2/1/1/1", "config_state": "ok",
        "config_path": "config/instances/default.json", "skills_declared": [],
    })
    assert report["status"] == "skip"
    assert report["skip_reason"] == chip_synth.SKIP_NO_MAIN_SKILL == "no_main_skill"
    assert report["skip_detail"] == "面板「芯片合成_主技能」未勾选任何技能（config/instances/default.json）"
    assert report["notes"][0].startswith("跳过（no_main_skill）：")
    assert report["config_state"] == "ok"
    assert report["config_path"] == "config/instances/default.json"
    assert calls == [("芯片合成_初始化", ["芯片合成_跳过"])]


def test_skip_reason_config_missing():
    report, calls = _run_init_with_config({
        "skills": [], "threshold": "2/1/1/1", "config_state": "config_missing",
        "config_path": "config/instances/default.json", "skills_declared": [],
    })
    assert report["status"] == "skip"
    assert report["skip_reason"] == "config_missing"
    assert report["skip_detail"] == "实例配置不可用：config/instances/default.json（config_missing）"
    assert report["notes"][0].startswith("跳过（config_missing）：")
    assert calls == [("芯片合成_初始化", ["芯片合成_跳过"])]


def test_skip_reasons_are_distinguishable():
    """没勾技能 vs 配置没读到：reason 和 notes 文案都必须不同，事后才能分清。"""
    no_skill, _ = _run_init_with_config({
        "skills": [], "threshold": "2/1/1/1", "config_state": "ok",
        "config_path": "p.json", "skills_declared": [],
    })
    missing, _ = _run_init_with_config({
        "skills": [], "threshold": "2/1/1/1", "config_state": "config_missing",
        "config_path": "p.json", "skills_declared": [],
    })
    assert no_skill["skip_reason"] != missing["skip_reason"]
    assert no_skill["notes"][0] != missing["notes"][0]
    assert no_skill["skip_detail"] != missing["skip_detail"]


def test_skip_reason_skill_filtered():
    report, calls = _run_init_with_config({
        "skills": [], "threshold": "2/1/1/1", "config_state": "ok",
        "config_path": "p.json", "skills_declared": ["不存在技能Z"],
    })
    assert report["status"] == "skip"
    assert report["skip_reason"] == "skill_filtered"
    assert report["skills_declared"] == ["不存在技能Z"]
    assert "不存在技能Z" in report["skip_detail"]
    assert "都不在支持列表" in report["skip_detail"]
    assert calls == [("芯片合成_初始化", ["芯片合成_跳过"])]


def test_notify_prints_one_warn_line_on_skip_only():
    """面板唯一可见出口：跳过时 stdout 恰有 1 行 warn:，ready 时 0 行。"""
    skip_out = _capture_stdout(lambda: _run_init_with_config({
        "skills": [], "threshold": "2/1/1/1", "config_state": "ok",
        "config_path": "p.json", "skills_declared": [],
    }))
    skip_lines = [line for line in skip_out.splitlines() if line.startswith("warn: ")]
    assert len(skip_lines) == 1, skip_out
    assert "no_main_skill" in skip_lines[0]

    ready_out = _capture_stdout(lambda: _run_init_with_config({
        "skills": ["连击"], "threshold": "2/1/1/1", "config_state": "ok",
        "config_path": "p.json", "skills_declared": ["连击"],
    }))
    ready_lines = [line for line in ready_out.splitlines() if line.startswith("warn: ")]
    assert ready_lines == [], ready_out


def test_config_snapshot_four_states():
    original = chip_synth.instance_config_path
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        path = root / "default.json"
        chip_synth.instance_config_path = lambda: path
        try:
            # 1. 缺文件
            assert chip_synth._config_snapshot() == (None, "config_missing", path)
            # 2. 坏 JSON
            path.write_text("{不是 json", encoding="utf-8")
            assert chip_synth._config_snapshot() == (None, "config_bad_json", path)
            # 3. 有 TaskItems 但没有「芯片合成」
            path.write_text(json.dumps({"TaskItems": [{"name": "芯片制造"}]}), encoding="utf-8")
            assert chip_synth._config_snapshot() == (None, "no_task_item", path)
            # 4. 正常：拿到任务项，状态 ok，旧符号 _task_item 仍可用
            item = {"name": "芯片合成", "option": []}
            path.write_text(json.dumps({"TaskItems": [{"name": "芯片制造"}, item]}), encoding="utf-8")
            got, state, got_path = chip_synth._config_snapshot()
            assert state == "ok" and got == item and got_path == path
            assert chip_synth._task_item() == item
        finally:
            chip_synth.instance_config_path = original


def _skip_config(**overrides):
    config = {
        "skills": [], "threshold": "2/1/1/1", "config_state": "ok",
        "config_path": "p.json", "skills_declared": [],
    }
    config.update(overrides)
    return config


def test_skip_notify_carries_quality_declaration():
    """P-146：面板那一行要写清「面板品质=… → 实际 R5」，没声明就写「未声明」。"""
    undeclared = _capture_stdout(
        lambda: _run_init_with_config(_skip_config()))
    skip_lines = [line for line in undeclared.splitlines() if line.startswith("warn: ")]
    assert len(skip_lines) == 1, undeclared
    assert "面板品质=未声明 → 实际 R5" in skip_lines[0], skip_lines[0]

    declared = _capture_stdout(
        lambda: _run_init_with_config(_skip_config(qualities_declared=["R4"])))
    skip_lines = [line for line in declared.splitlines() if line.startswith("warn: ")]
    assert len(skip_lines) == 1, declared
    assert "面板品质=R4 → 实际 R5" in skip_lines[0], skip_lines[0]


def test_skip_stage_written_to_task_steps():
    """P-147：跳过分支必须往 task_steps.jsonl 补一条 result="skip" 的 stage，
    原来的 enter 行保留，且 enter 的 detail 同时带「跳过=」「声明=」。"""
    original_steps = chip_synth.diag._STEP_FILE
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        steps_path = root / "logs" / "task_steps.jsonl"
        steps_path.parent.mkdir(parents=True)
        chip_synth.diag._STEP_FILE = steps_path
        try:
            _run_init_with_config(_skip_config(qualities_declared=["R4"]))
            lines = steps_path.read_text(encoding="utf-8").splitlines()
        finally:
            chip_synth.diag._STEP_FILE = original_steps

    items = [json.loads(line) for line in lines if line.strip()]
    stages = [item for item in items if item.get("kind") == "stage"]
    skip_stages = [item for item in stages if item.get("result") == "skip"]
    assert len(skip_stages) == 1, stages
    assert skip_stages[0]["stage"] == "芯片合成·SKIP_no_main_skill"
    assert skip_stages[0]["detail"]
    enter_stages = [item for item in stages if item.get("result") == "enter"]
    assert len(enter_stages) == 1, stages
    detail = enter_stages[0]["detail"]
    assert "跳过=no_main_skill" in detail, detail
    assert "声明=R4" in detail, detail


def test_skip_code_whitelist_matches_early_exits():
    assert chip_synth.SKIP_CODES == frozenset({
        "no_main_skill", "skill_filtered", "config_missing",
        "config_unreadable", "config_bad_json", "no_task_item",
        "stock_short", "select_three_short", "incomplete",
        "no_currency", "currency_unreadable",
    })
    assert chip_synth.SKIP_NO_MAIN_SKILL in chip_synth.SKIP_CODES
    assert chip_synth.SKIP_SKILL_FILTERED in chip_synth.SKIP_CODES
    for code in (chip_synth.SKIP_STOCK_SHORT, chip_synth.SKIP_SELECT_THREE_SHORT,
                 chip_synth.SKIP_INCOMPLETE, chip_synth.SKIP_NO_CURRENCY,
                 chip_synth.SKIP_CURRENCY_UNREADABLE):
        assert code in chip_synth.SKIP_CODES, code


def test_skip_code_outside_whitelist_raises():
    """与 order_fetch 同口径：白名单外的码没有消费方，必须 ValueError。"""
    try:
        chip_synth._skip_stage("not_registered", "x")
    except ValueError as exc:
        assert "not_registered" in str(exc), str(exc)
    else:
        raise AssertionError("白名单外的跳过码必须抛 ValueError")


# ---------------------------------------------------------------- P-161 扫描范围/出口

class _CaptureLog(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@contextlib.contextmanager
def _temp_steps():
    """把 diag 的 task_steps.jsonl 指到临时目录，测试不许往仓库 logs/ 里写脏数据。"""
    original_steps = chip_synth.diag._STEP_FILE
    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "logs" / "task_steps.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        chip_synth.diag._STEP_FILE = path
        try:
            yield path
        finally:
            chip_synth.diag._STEP_FILE = original_steps


def _skip_stage_rows(path):
    if not Path(path).exists():
        return []
    items = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
             if line.strip()]
    return [item for item in items
            if item.get("kind") == "stage" and item.get("result") == "skip"]


class _RunSession:
    """跑 _run 的最小会话：report 里有 skill_runs / 币值 / 模式。"""

    def __init__(self):
        self.shots = []
        self.dry_run = False
        self.max_rounds = None
        self.options = {"skills": ["连击"], "threshold": [2, 1, 1, 1],
                        "threshold_raw": "2/1/1/1"}
        self.report = {"mode": "REAL", "currency_before": 19061, "currency_after": 19061,
                       "produced": [], "skill_runs": [], "status": "running",
                       "truncated": False}

    def shot(self, _context, name):
        self.shots.append(name)
        return name

    def flush(self):
        pass


def _patch_process_fast(action):
    action._clear_slots = lambda *args, **kwargs: True
    action._apply_filter = lambda *args, **kwargs: True
    action._list_empty = lambda *args, **kwargs: False
    action._currency = lambda *args, **kwargs: 19061


def _unpatch_process_fast(action):
    for name in ("_clear_slots", "_apply_filter", "_list_empty", "_currency"):
        delattr(action, name)


def test_scan_collects_both_rows():
    """两行都有卡 → 都数进来（只数卡，不读详情、不判命中）。"""
    action = chip_synth.ChipSynthAction()
    session = SimpleNamespace(report={}, options={"threshold": [2, 1, 1, 1],
                                                 "threshold_raw": "2/1/1/1"})
    entry = {"skill": "连击", "scanned": 0, "locked_skipped": 0, "notes": [], "cards": []}
    present = {(x, chip_synth.GRID_ROWS[row]) for row in (0, 1) for x in chip_synth.GRID_COLS}
    reads = []

    def fake_read(_context, _evidence=None):
        reads.append(1)
        return _detail(1, (1, 1, 1))

    restore = _patch_scan_primitives(open_ok=True, cells_move=9.9, present=present)
    action._read_detail = fake_read
    try:
        candidates = action._scan(SimpleNamespace(), session, "连击", entry)
    finally:
        restore()
        del action._read_detail

    assert len(candidates) == 6 and reads == []
    assert entry["scanned"] == 6 and entry["scanned_rows"] == 2
    assert not any("仍只有" in note for note in entry["notes"])


def test_scan_fewer_than_three_writes_note():
    """可见不足 3 张：收尾写明张数，供 stock_short 诊断引用。"""
    action = chip_synth.ChipSynthAction()
    session = SimpleNamespace(report={}, options={"threshold": [2, 1, 1, 1],
                                                 "threshold_raw": "2/1/1/1"})
    entry = {"skill": "连击", "scanned": 0, "locked_skipped": 0, "notes": [], "cards": []}
    present = {(chip_synth.GRID_COLS[0], chip_synth.GRID_ROWS[0]),
               (chip_synth.GRID_COLS[1], chip_synth.GRID_ROWS[0])}
    restore = _patch_scan_primitives(open_ok=True, cells_move=0.0, present=present)
    try:
        candidates = action._scan(SimpleNamespace(), session, "连击", entry)
    finally:
        restore()

    assert len(candidates) == 2 and entry["scanned"] == 2
    assert any("不足 3 张" in note for note in entry["notes"])
    assert entry["scanned_scope"] == "rows_until_three"


def test_scan_row_cap_is_two_and_honoured():
    """MAX_SCAN_ROWS 上限生效：改成 1 时第二行一张都不数（变异检验的靶点）。"""
    original = chip_synth.MAX_SCAN_ROWS
    assert original == 2
    action = chip_synth.ChipSynthAction()
    session = SimpleNamespace(report={}, options={"threshold": [2, 1, 1, 1],
                                                 "threshold_raw": "2/1/1/1"})
    entry = {"skill": "连击", "scanned": 0, "locked_skipped": 0, "notes": [], "cards": []}
    present = {(x, chip_synth.GRID_ROWS[row]) for row in (0, 1) for x in chip_synth.GRID_COLS}
    restore = _patch_scan_primitives(open_ok=True, cells_move=9.9, present=present)
    chip_synth.MAX_SCAN_ROWS = 1
    try:
        candidates = action._scan(SimpleNamespace(), session, "连击", entry)
    finally:
        chip_synth.MAX_SCAN_ROWS = original
        restore()

    assert len(candidates) == 3 and entry["scanned"] == 3
    assert entry["scanned_rows"] == 1


def test_run_stock_short_reports_skip_and_notifies():
    """两行都不足 → _run 的 report 写 skipped/skip_reasons/select_reason，面板一条聚合 warn，
    归档里补 result=skip 的 stage（P-147 通道）。"""
    action = chip_synth.ChipSynthAction()
    session = _RunSession()
    _patch_process_fast(action)
    found = _cards(2)

    def fake_scan(_context, _session, _skill, entry):
        entry["cards"] = list(found)
        return list(found)

    action._scan = fake_scan
    context = SimpleNamespace(tasker=SimpleNamespace(running=True))
    try:
        with _temp_steps() as steps:
            out = _capture_stdout(lambda: action._run(context, session))
            rows = [row["stage"] for row in _skip_stage_rows(steps)]
    finally:
        _unpatch_process_fast(action)
        del action._scan

    entry = session.report["skill_runs"][0]
    assert session.report["skipped"] is True
    assert session.report["skip_reasons"] == ["stock_short"]
    assert entry["select_reason"] == "insufficient_eligible"
    assert entry["exit_reason"] == chip_synth.SKIP_STOCK_SHORT
    assert entry["skipped"] is True
    warn = [line for line in out.splitlines() if line.startswith("warn: ")]
    assert len(warn) == 1 and "stock_short" in warn[0], out
    assert rows == ["芯片合成·SKIP_stock_short"]


def test_run_incomplete_reports_skip_when_detail_unknown():
    action = chip_synth.ChipSynthAction()
    session = _RunSession()
    _patch_process_fast(action)

    found = _cards(2)

    def fake_scan(_context, _session, _skill, entry):
        entry["unknown"] = 1
        entry["scanned"] = 4
        entry["cards"] = list(found)
        return list(found)

    action._scan = fake_scan
    context = SimpleNamespace(tasker=SimpleNamespace(running=True))
    try:
        with _temp_steps():
            out = _capture_stdout(lambda: action._run(context, session))
    finally:
        _unpatch_process_fast(action)
        del action._scan

    entry = session.report["skill_runs"][0]
    assert entry["status"] == "incomplete"
    assert entry["exit_reason"] == chip_synth.SKIP_INCOMPLETE
    assert session.report["skipped"] is True
    assert session.report["skip_reasons"] == ["incomplete"]
    warn = [line for line in out.splitlines() if line.startswith("warn: ")]
    assert len(warn) == 1 and "incomplete" in warn[0], out


def test_no_main_skill_visible_in_report_log_and_notify():
    """§24 三处可见：report.json 字段、agent 日志 warn、面板一行 notify（外加 skip stage）。"""
    handler = _CaptureLog()
    chip_synth.log.addHandler(handler)
    try:
        with _temp_steps() as steps:
            out = _capture_stdout(lambda: _run_init_with_config(_skip_config()))
            rows = [row["stage"] for row in _skip_stage_rows(steps)]
    finally:
        chip_synth.log.removeHandler(handler)
    report = chip_synth._SESSION["synth"].report

    assert report["status"] == "skip"
    assert report["skip_reason"] == chip_synth.SKIP_NO_MAIN_SKILL
    assert any("跳过（no_main_skill）" in line for line in handler.lines), handler.lines
    warn = [line for line in out.splitlines() if line.startswith("warn: ")]
    assert len(warn) == 1 and "no_main_skill" in warn[0], out
    assert rows == ["芯片合成·SKIP_no_main_skill"]


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("CHIP_SYNTH_OK (%d tests)" % len(tests))
