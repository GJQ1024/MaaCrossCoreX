# -*- coding: utf-8 -*-
"""芯片整理详情读取：宽 ROI 漏行时按等级行窄带补读。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = Path(os.environ.get("MCC_CHIP_FILTER_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

import chip_filter_flow as cff  # noqa: E402


def _item(text, y, height=44):
    return SimpleNamespace(text=text, box=SimpleNamespace(y=y, height=height))


def _result(items):
    return SimpleNamespace(all_results=list(items))


def _image():
    return np.zeros((720, 1280, 3), dtype=np.uint8)


class _Ctx:
    """按 ROI 返回脚本化 OCR 结果的假 context。"""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.tasker = SimpleNamespace(stopping=False, running=True)

    def run_recognition(self, node, image, pipeline_override=None):
        roi = list(pipeline_override[node]["roi"])
        self.calls.append((node, tuple(roi), tuple(pipeline_override[node].get("expected") or ())))
        return self.handler(node, roi)


def _flow(handler):
    flow = cff.ChipFilterFlow()
    ctx = _Ctx(handler)
    flow._shot = lambda _context: _image()
    return flow, ctx


def _is_name_wide(roi):
    return roi[1] <= 200 and roi[3] >= 200


def _is_level_wide(roi):
    return roi[0] >= 660 and roi[3] >= 200


def _is_band(roi):
    return roi[0] >= 500 and roi[3] < 60


def _levels(rois):
    ys = (240, 290, 341, 391)
    return _result([_item("等级. 1", y) for y in ys])


def test_band_fallback_fills_missing_row():
    """宽 ROI 漏掉「瞄准」时，按等级行窄带补读一次即可读齐四行。"""
    seen_bands = []

    def handler(node, roi):
        if node == "ChipSkillLevel":
            return _levels(roi)
        if _is_name_wide(roi):
            return _result([_item("穿甲", 240), _item("攻击", 290), _item("命中", 391)])
        if _is_band(roi):
            seen_bands.append(tuple(roi))
            return _result([_item("瞄准", roi[1] + roi[3] // 2)])
        return _result([])

    flow, ctx = _flow(handler)
    detail = flow._read_detail(ctx)
    assert detail is not None, "补读后应读到完整详情"
    assert detail["main_skill"]["name"] == "穿甲"
    assert [item["name"] for item in detail["sub_skills"]] == ["攻击", "瞄准", "命中"]
    assert seen_bands, "应至少发起一次窄带补读"


def test_band_fallback_missing_row_stays_failed():
    """窄带也读不到时不得猜名字：整张按失败处理。"""

    def handler(node, roi):
        if node == "ChipSkillLevel":
            return _levels(roi)
        if _is_name_wide(roi):
            return _result([_item("穿甲", 240), _item("攻击", 290), _item("命中", 391)])
        return _result([])

    flow, ctx = _flow(handler)
    assert flow._read_detail(ctx) is None


def test_short_level_rows_are_rejected():
    """等级行不足 4 行时不读技能名、直接失败。"""

    def handler(node, roi):
        if node == "ChipSkillLevel":
            return _result([_item("等级. 1", 240), _item("等级. 1", 290), _item("等级. 1", 341)])
        return _result([_item("穿甲", 240)])

    flow, ctx = _flow(handler)
    assert flow._read_detail(ctx) is None


def test_duplicate_names_are_rejected():
    """补读读到重复名字时校验不过（四行名字必须互不相同）。"""

    def handler(node, roi):
        if node == "ChipSkillLevel":
            return _levels(roi)
        if _is_name_wide(roi):
            return _result([_item("穿甲", 240), _item("攻击", 290), _item("命中", 391)])
        if _is_band(roi):
            return _result([_item("攻击", roi[1] + roi[3] // 2)])
        return _result([])

    flow, ctx = _flow(handler)
    assert flow._read_detail(ctx) is None


def test_canonical_skill_name():
    assert cff.canonical_skill_name("穿甲") == "穿甲"
    assert cff.canonical_skill_name("穿甲装") == "穿甲"
    assert cff.canonical_skill_name("1") is None
    assert cff.canonical_skill_name("") is None
    assert cff.canonical_skill_name("瞄准。") == "瞄准"
    # 两个字的词只差一个字时相似度 0.5，低于阈值，不许乱猜
    assert cff.canonical_skill_name("瞄淮") is None


def test_stable_read_returns_detail():
    """三次一致读数才返回详情（可解锁决策的地基）。"""

    def handler(node, roi):
        if node == "ChipSkillLevel":
            return _levels(roi)
        if _is_name_wide(roi):
            return _result([
                _item("穿甲", 240), _item("攻击", 290), _item("瞄准", 341), _item("命中", 391)
            ])
        return _result([])

    flow, ctx = _flow(handler)
    detail = flow._read_detail(ctx)
    assert detail is not None
    shots = [call for call in ctx.calls if call[0] == "ChipSkillName"]
    assert len(shots) >= 3, "应重复读到稳定为止"
