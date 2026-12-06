# -*- coding: utf-8 -*-
"""P-254：候选卡名字框被裁首字时，换加宽框重读。

真机事故（2026-11-30 17:41–17:42，.tmp/p251/run9_main.txt 第 214–226 行）：
  计划拖「坍陨」（slot3），名字框默认偏移 (-67,18,82,22) 连读 6 次都只读到「陨」，
  resolve_character_name 落不了地、闭集也落不了地（「陨」同时出现在 坍陨/沙陨 里），
  于是身份核对判「不符」，气象阵营整段失败、队伍被撤掉一人。

口径（本文件钉住）：
- 默认框读得出正式名 → 直接用（不多读）；
- 默认框读不出 → 按 SLOT_NAME_OFFSETS 依次换框；读到正式名或闭集唯一对齐就先返回；
- 都落不了地 → 返回最长的原始文本（首字被裁的那条更短），不猜人；
- 加宽框读到别的名字（如「沙陨」）照样原样返回，比对由调用方拒。
"""

import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402  复用 maa stub / _patch


def load_team():
    return base.load_team_module()


class SlotNameWidenTest(unittest.TestCase):
    """名字框默认偏移裁掉首字时，换加宽框把全名读回来。"""

    def setUp(self):

        self.mod = load_team()
        self.mod._screencap = lambda context: object()
        self.mod._SWAP["faction"] = None
        self.reads = []

    def tearDown(self):

        self.mod._SWAP["faction"] = None

    def _ocr(self, mapping):
        """按 roi 宽度返回不同文本：mapping = {宽度: 文本}。"""

        def fake_ocr(context, image, roi):

            self.reads.append(tuple(roi))
            width = roi[2]
            text = mapping.get(width)

            if not text:
                return []

            return [{"text": text, "box": [roi[0], roi[1], roi[2], roi[3]]}]

        base._patch(self.mod, _ocr_words=fake_ocr)

    def test_a_default_offset_wins_when_it_resolves(self):

        self._ocr({82: "坍陨", 98: "坍陨"})

        self.assertEqual(self.mod._slot_name(None, 0), "坍陨")
        self.assertEqual(len(self.reads), 1, "默认框读得出正式名就不该再换框")

    def test_b_clipped_first_char_is_recovered_by_wider_box(self):

        self._ocr({82: "陨", 98: "坍陨"})

        self.assertEqual(self.mod._slot_name(None, 0), "坍陨")
        self.assertGreaterEqual(len(self.reads), 2)

    def test_c_unresolvable_returns_longest_raw_text(self):

        self._ocr({82: "荧", 98: None})

        self.assertEqual(self.mod._slot_name(None, 0), "荧")

    def test_d_wider_box_reading_other_name_is_not_forced_to_planned(self):

        self._ocr({82: "陨", 98: "沙陨"})

        # 沙陨 是正式名：换框读到什么就是什么，绝不往上贴「坍陨」。
        self.assertEqual(self.mod._slot_name(None, 0), "沙陨")

    def test_e_closed_set_alignment_used_when_not_official(self):

        self.mod._SWAP["faction"] = "气象"
        # 「匠陨」两字、official 表里没有，但形近字归一后能在气象闭集里唯一对齐坍陨。
        self._ocr({82: "匠陨", 98: "坍陨"})

        self.assertEqual(self.mod._slot_name(None, 0), "坍陨")


if __name__ == "__main__":
    unittest.main()
