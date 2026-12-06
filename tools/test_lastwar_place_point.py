# -*- coding: utf-8 -*-
"""历战换人：拖拽落点必须跟着「当帧名字框」走（P-247）+ 阵营筛选先复位。

真机背景（2026-11-29 13:18 / 13:26，两处独立故障）：
  ① 慢扫 swipe 之后候选列表的行不再对齐 LIST_TOP(90/228/366/504) 静态网格，按网格取
     drag_point 会落在两张卡之间的缝里 —— input swipe 变成「滚动列表」，上阵数不变、
     没有 toast，「旋律」连拖 3 次全废（队伍停在 4/5）。名字框是当帧 OCR 读出来的，
     位置永远跟着卡走，所以落点改为由名字框反推。
  ② 阵营 chip 是开关：上一轮筛过「山脉」，这一轮再点「气象」得到的是交集（空），
     「裂空」不在候选里 ⇒ 换人中途失败。必须先把筛选复位成「全部」。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_team as tt


def _word(text, x, y, w, h):
    return {"text": text, "box": [x, y, w, h], "score": 0.95}


class DragPointFromNameBoxTest(unittest.TestCase):
    def test_first_row_card(self):
        mod = tt.load_team_module()
        # 真帧：第 1 行第 1 列「波塞冬」名字框 left=783 top=177 → 卡心 (850,159)
        self.assertEqual(mod.drag_point_from_name_box([783, 177, 82, 22]), (850, 159))

    def test_third_row_card_after_scroll(self):
        mod = tt.load_team_module()
        # 列表滚过一屏后名字框整体下移 276px：落点也随之下移同样的量（不再信任网格）
        self.assertEqual(mod.drag_point_from_name_box([783, 453, 82, 22]), (850, 435))

    def test_none_box(self):
        mod = tt.load_team_module()
        self.assertIsNone(mod.drag_point_from_name_box(None))


class FindNameBoxTest(unittest.TestCase):
    def setUp(self):
        self.mod = tt.load_team_module()
        self.mod._ocr_words = lambda context, image, roi: self.words
        self.words = []

    def test_skips_level_labels_and_badges(self):
        self.words = [
            _word("等级.90", 790, 190, 60, 18),
            _word("02", 906, 94, 19, 16),
            _word("裂空", 783, 177, 60, 22),
        ]
        box = self.mod._find_name_box(None, None, "裂空")
        self.assertEqual(tuple(box), (783, 177, 60, 22))

    def test_requires_name_agreement(self):
        self.words = [_word("灼碧", 783, 177, 60, 22)]
        self.assertIsNone(self.mod._find_name_box(None, None, "裂空"))

    def test_rejects_oversized_boxes(self):
        self.words = [_word("裂空", 700, 100, 400, 300)]
        self.assertIsNone(self.mod._find_name_box(None, None, "裂空"))


class ApplyFactionFilterResetTest(unittest.TestCase):
    def setUp(self):
        self.mod = tt.load_team_module()
        self.calls = []
        mod = self.mod
        self._saved = {
            "reset": mod._reset_faction_filter,
            "click": mod._click,
            "panel": mod._filter_panel_visible,
            "cap": mod._screencap,
            "sleep": mod.time.sleep,
        }
        mod.time.sleep = lambda s: None
        mod._screencap = lambda context: object()
        mod._filter_panel_visible = lambda context, image: True
        mod._click = lambda context, x, y: self.calls.append(("click", x, y))
        mod._reset_faction_filter = lambda context: self.calls.append(("reset",))

    def tearDown(self):
        mod = self.mod
        mod._reset_faction_filter = self._saved["reset"]
        mod._click = self._saved["click"]
        mod._filter_panel_visible = self._saved["panel"]
        mod._screencap = self._saved["cap"]
        mod.time.sleep = self._saved["sleep"]

    def test_resets_before_choosing_chip(self):
        ok = self.mod._apply_faction_filter(None, "气象")
        self.assertTrue(ok)
        self.assertEqual(self.calls[0], ("reset",))
        chip = self.mod.FACTION_CHIP["气象"]
        # 复位之后是「打开筛选面板 → 点阵营 chip → 确定」
        self.assertEqual(self.calls[1], ("click",) + self.mod.FILTER_BUTTON)
        self.assertEqual(self.calls[2], ("click", chip[0], chip[1]))
        self.assertEqual(self.calls[-1], ("click",) + self.mod.FILTER_CONFIRM)


class CardBoxDragPointTest(unittest.TestCase):
    """P-239：名字框读不出时，从当帧卡框（邻近角标/等级标签或图像亮度边界）反推落点。"""

    def test_drag_point_from_card_box(self):
        mod = tt.load_team_module()
        self.assertEqual(mod.drag_point_from_card_box([778, 90, 144, 138]), (850, 159))
        self.assertIsNone(mod.drag_point_from_card_box(None))

    def test_find_card_box_from_badge_and_level_after_scroll(self):
        mod = tt.load_team_module()
        # slot0（列 0，left=778）整体下移 50px（卡顶从 90 移到 140）
        # 角标 02 位于 (778+128, 140+4) = (906, 144)
        mod._ocr_words = lambda context, image, roi: [_word("02", 906, 144, 19, 16)]
        box = mod._find_card_box_for_slot(None, object(), 0)
        self.assertEqual(box, [778, 140, 144, 138])
        self.assertEqual(mod.drag_point_from_card_box(box), (850, 209))

        # 只有等级标签（卡面底部 top+69 = 209）也能反推卡框
        mod._ocr_words = lambda context, image, roi: [_word("等级.90", 785, 209, 60, 18)]
        box2 = mod._find_card_box_for_slot(None, object(), 0)
        self.assertEqual(box2, [778, 140, 144, 138])

    def test_find_card_box_from_image_seam_boundary(self):
        import numpy as np

        mod = tt.load_team_module()
        mod._ocr_words = lambda context, image, roi: []
        # 构造暗背景图（卡缝亮度 15），在列 0（x=778..922）y=132..262 处放一张亮卡（亮度 160）
        frame = np.full((720, 1280, 3), 15, dtype=np.uint8)
        frame[132:262, 778:922, :] = 160
        box = mod._find_card_box_for_slot(None, frame, 0)
        self.assertEqual(box, [778, 132, 144, 130])
        self.assertEqual(mod.drag_point_from_card_box(box), (850, 197))


if __name__ == "__main__":
    unittest.main(verbosity=2)
