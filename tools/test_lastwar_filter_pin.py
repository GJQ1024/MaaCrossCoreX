# -*- coding: utf-8 -*-
"""历战换人：阵营筛选「钉住」+ 拖拽仪表（P-241）。

真机背景（2026-11-29 17:06，第 18 轮）：
  定位「裂空」时按下了「气象」筛选，但拖拽之前日志出现「候选筛选已复位为「全部」」，
  列表被换了一批卡、起点按旧帧算，连拖 3 次都没把卡拖起来（上阵停在 4/5）。
  两个动作因此定下来：
    ① 定位用过的阵营筛选「钉住」——定位→拖拽之间任何复位请求一律跳过；
    ② 拖拽前后各落一帧 + 一行仪表日志（起点/终点/源/筛选状态/上阵数/战力），
       下次再出问题能直接看出是「起点错了」还是「手势没被识别」。
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_team as tt
from test_lastwar_place_retry import _Patch


class FilterPinResetTest(unittest.TestCase):
    """钉住之后，复位请求不得再点任何东西。"""

    def setUp(self):
        self.mod = tt.load_team_module()
        self.mod._SWAP["pinned_faction"] = None
        self.calls = []
        mod = self.mod
        self._saved = {
            "click": mod._click,
            "panel": mod._filter_panel_visible,
            "cap": mod._screencap,
            "sleep": mod.time.sleep,
            "words": mod._ocr_words,
            "state": mod._read_filter_state,
        }
        mod.time.sleep = lambda seconds: None
        mod._screencap = lambda context: object()
        mod._filter_panel_visible = lambda context, image: True
        mod._click = lambda context, x, y: self.calls.append(("click", x, y))
        mod._ocr_words = lambda context, image, roi: [
            {"text": "全部", "box": [600, 600, 80, 30], "score": 0.9}
        ]
        mod._read_filter_state = lambda context, image: "筛选"

    def tearDown(self):
        mod = self.mod
        mod._click = self._saved["click"]
        mod._filter_panel_visible = self._saved["panel"]
        mod._screencap = self._saved["cap"]
        mod.time.sleep = self._saved["sleep"]
        mod._ocr_words = self._saved["words"]
        mod._read_filter_state = self._saved["state"]
        mod._SWAP["pinned_faction"] = None

    def test_reset_skipped_while_pinned(self):
        self.mod._SWAP["pinned_faction"] = "气象"
        ok = self.mod._reset_faction_filter(None)
        self.assertTrue(ok)
        self.assertEqual(self.calls, [], "钉住期间不许点筛选按钮")
        self.assertEqual(self.mod._SWAP["pinned_faction"], "气象")

    def test_reset_runs_and_clears_pin(self):
        self.mod._SWAP["pinned_faction"] = None
        ok = self.mod._reset_faction_filter(None)
        self.assertTrue(ok)
        self.assertTrue(self.calls, "未钉住时必须真的复位")
        self.assertIsNone(self.mod._SWAP["pinned_faction"])

    def test_same_faction_reuses_pinned_list(self):
        self.mod._SWAP["pinned_faction"] = "气象"
        ok = self.mod._apply_faction_filter(None, "气象")
        self.assertTrue(ok)
        self.assertEqual(self.calls, [], "同一阵营再点 chip 会把筛选关掉，必须直接沿用")

    def test_other_faction_clears_pin_and_filters(self):
        self.mod._SWAP["pinned_faction"] = "气象"
        ok = self.mod._apply_faction_filter(None, "山脉")
        self.assertTrue(ok)
        self.assertEqual(self.mod._SWAP["pinned_faction"], "山脉")
        chip = self.mod.FACTION_CHIP["山脉"]
        self.assertIn(("click", chip[0], chip[1]), self.calls)
        self.assertIn(("click",) + tuple(self.mod.FILTER_BUTTON), self.calls)


class DragInstrumentationTest(unittest.TestCase):
    """拖前/拖后各一帧，且仪表日志夹在两次落帧之间。"""

    def _run(self):
        mod = tt.load_team_module()
        order = []
        counts = [5, 6]

        def _count(context, image):
            return counts.pop(0) if counts else 6

        def _save(context, tag):
            order.append("frame:%s" % tag)

        def _state(context, image):
            order.append("state")
            return "筛选中"

        def _swipe(context, sx, sy, tx, ty, *args):
            order.append("swipe:%d,%d" % (sx, sy))

        with _Patch(
            mod,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda context: object(),
            _locate_slot=lambda ctx, image, name, allow_filter=True: 2,
            _ensure_card_fully_visible=lambda ctx, name, slot: slot,
            _slot_name=lambda ctx, slot: "裂空",
            _find_name_box=lambda ctx, image, name: [783, 177, 82, 22],
            read_team_count=_count,
            read_team_power=lambda ctx, image: 51035,
            read_place_blocked=lambda ctx, image: None,
            _save_frame=_save,
            _read_filter_state=_state,
            _swipe=_swipe,
        ):
            ok = mod._place_candidate_once(None, "裂空", 3, set())

        return ok, order

    def test_frames_and_swipe_order(self):
        ok, order = self._run()
        self.assertTrue(ok)
        self.assertEqual(
            order,
            [
                "frame:lastwar_drag_before",
                "state",
                "swipe:850,159",
                "frame:lastwar_drag_after",
                "state",
            ],
            "必须拖前落帧 → 读筛选 → 拖 → 拖后落帧",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
