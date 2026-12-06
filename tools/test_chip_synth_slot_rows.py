# -*- coding: utf-8 -*-
"""P-186 回归：待选槽详情弹窗整体比栅格详情低 28px，第 4 行不能丢。

实机证据（.tmp/verify-chip161/chip161/20261124-184445/31_slot{1,2,3}_detail.png）：
三张槽位详情全部读成 None —— _rows_from_items 的窗口是 212..410，而槽位弹窗第 4 行
cy≈412，刚好被切掉，只剩 3 行，_detail_from_groups(len!=4) 直接返回 None。
本测试锁定：默认窗口仍然只认栅格行；槽位窗口能读齐四行；_read_detail 两种窗口都会试。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import chip_synth  # noqa: E402

ROWS = tuple(chip_synth.DETAIL_OCR_ROI)
GRID_YS = (240, 290, 341, 391)
SLOT_YS = (257, 307, 358, 412)
NAMES = ("穿甲", "攻击", "防御", "耐久")


def _items(ys, names=NAMES, level=2):
    items = []
    for name, y in zip(names, ys):
        items.append((name, (478, y - 9, 60, 18)))
        items.append((f"等级. {level}", (830, y - 9, 80, 18)))
    return items


class _Ctx:
    """只提供 _shot/_ocr 需要的形状；OCR 结果由 monkeypatch 给出。"""

    tasker = SimpleNamespace(stopping=False, running=True)


def _patch(items, main_level=1):
    original = (chip_synth._shot, chip_synth._ocr, chip_synth._match_main_level)

    def fake_ocr(context, image, roi):
        return list(items) if tuple(roi) == ROWS else []

    chip_synth._shot = lambda context: "IMAGE"
    chip_synth._ocr = fake_ocr
    chip_synth._match_main_level = lambda image, templates=None: (main_level, {str(main_level): 0.99})
    return original


def _unpatch(original):
    chip_synth._shot, chip_synth._ocr, chip_synth._match_main_level = original


def _synth():
    """_read_detail 是 ChipSynthAction 上的方法，且只用到 context，直接绕过 __init__ 取实例。"""
    return object.__new__(chip_synth.ChipSynthAction)


def test_default_window_drops_slot_fourth_row():
    """复现 P-186：默认窗口把 cy=412 的第 4 行切掉，只剩 3 组。"""
    groups = chip_synth._rows_from_items(_items(SLOT_YS))
    assert len(groups) == 3, [group["y"] for group in groups]


def test_slot_window_keeps_all_four_rows():
    groups = chip_synth._rows_from_items(_items(SLOT_YS), chip_synth.SLOT_DETAIL_ROW_WINDOW)
    assert len(groups) == 4, [group["y"] for group in groups]
    assert groups[-1]["y"] == 412


def test_read_detail_falls_back_to_slot_window():
    original = _patch(_items(SLOT_YS))
    try:
        detail = _synth()._read_detail(_Ctx())
    finally:
        _unpatch(original)
    assert detail is not None, "槽位弹窗应能读齐四行"
    assert detail["main_skill"]["name"] == "穿甲"
    assert [sub["name"] for sub in detail["sub_skills"]] == ["攻击", "防御", "耐久"]


def test_read_detail_still_reads_grid_popup():
    original = _patch(_items(GRID_YS))
    try:
        detail = _synth()._read_detail(_Ctx())
    finally:
        _unpatch(original)
    assert detail is not None
    assert detail["main_skill"]["name"] == "穿甲"


def test_read_detail_still_fail_closed_when_row_missing():
    """只有 3 行且都不在任何窗口的合法位置时可读不齐：仍然返回 None，不猜。"""
    items = [item for item in _items(SLOT_YS) if item[1][1] + 9 != 412]
    original = _patch(items)
    try:
        detail = _synth()._read_detail(_Ctx())
    finally:
        _unpatch(original)
    assert detail is None
