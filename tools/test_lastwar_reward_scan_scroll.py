# -*- coding: utf-8 -*-
"""任务奖励列表必须滚到「拽不动」才停，不能因为一屏没有阵营行就收工。

事故：2026-11-30 19:48 真机读任务奖励页，第 1 屏只有「击败挑战级别难度…」四行，
第 2 屏仍是「通关当期历战试炼…」等非阵营行 → 旧实现在「这一屏没有行」时直接 break，
两屏就退出，一条阵营行都没读到，任务以「任务奖励页没读到阵营行」失败。
日志：D:/Trae-CN/MAA/.tmp/p253/run_p261_main2.txt

这里钉死两条：
1. 非阵营行铺满前两屏、第三屏才有阵营行时，必须继续滚并把阵营行读出来；
2. 画面已经拽不动（前后帧一模一样）时才停，且只多花一次 OCR。
"""

import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_page as tp


def _line(text, x, y, w, h):
    return {"text": text, "box": [x, y, w, h], "score": 0.95}


#: 列表顶部真帧内容（复刻 19:48 那一屏）：四行挑战任务 + 通关计数，没有阵营行。
TOP_LINES = [
    _line("击败挑战级别难度任意危险等级的敌人", 117, 200, 430, 26),
    _line("0/1", 572, 238, 30, 21),
    _line("通关当期历战试炼5次", 117, 330, 215, 27),
    _line("5/5", 566, 360, 39, 27),
]

#: 再往下几屏仍是通关类行，同样没有阵营行。
MID_LINES = [
    _line("通关当期历战试炼3次", 117, 250, 215, 27),
    _line("3/3", 566, 280, 39, 27),
]

#: 再往下才出现阵营行。
FACTION_LINES = [
    _line("使用至少两名山脉阵营的队员通过普通级别", 120, 326, 414, 22),
    _line("的挑战", 117, 356, 71, 28),
    _line("0/1", 572, 364, 30, 21),
    _line("使用至少两名乐团阵营的队员通过困难级别", 121, 450, 413, 23),
    _line("的挑战", 117, 480, 71, 28),
    _line("1/1", 572, 488, 29, 21),
]


class ScanUntilStuckTest(unittest.TestCase):
    def setUp(self):
        self.page = tp._page()
        self._saved = (
            self.page._ocr_rows,
            self.page._shot,
            self.page._scroll_down,
            self.page._scroll_to_top,
        )
        self.scrolls = 0
        self.reads = 0

    def tearDown(self):
        (
            self.page._ocr_rows,
            self.page._shot,
            self.page._scroll_down,
            self.page._scroll_to_top,
        ) = self._saved

    def _install(self, screens, shapes=None):
        """screens：每次滚动后依次读到的内容；shapes：每次滚动后的画面指纹。"""
        self.page._scroll_to_top = lambda context: True
        self.page._shot = lambda context: object()
        queue = list(screens)
        shapes = list(shapes or [])
        self._screens = queue
        self._shapes = shapes

        def fake_ocr(context, image, roi=None):
            self.reads += 1
            if not self._screens:
                return []
            return list(self._screens.pop(0))

        def fake_scroll(context):
            self.scrolls += 1
            return True

        self.page._ocr_rows = fake_ocr
        self.page._scroll_down = fake_scroll
        # 画面指纹：不同对象即「动了」；这里用 numpy 让 _same_frame 能判相等
        import numpy as np

        self.page._shot = lambda context: np.full(
            (4, 4, 3), self._shapes.pop(0) if self._shapes else self.scrolls, dtype="uint8"
        )

    def test_keeps_scrolling_past_non_faction_screens(self):
        self._install([TOP_LINES, MID_LINES, FACTION_LINES])
        rows, _ignored = self.page.scan_reward_rows(None)
        keys = {(row["faction"], row["difficulty"]) for row in rows}
        self.assertIn(("山脉", "普通"), keys)
        self.assertIn(("乐团", "困难"), keys)
        self.assertGreaterEqual(self.scrolls, 2, "前两屏没有阵营行时仍要继续滚")

    def test_stops_when_frame_no_longer_moves(self):
        # 每屏都是同一份内容、画面也不变（列表到底）：只该多花一次 OCR 就停
        self.page._scroll_to_top = lambda context: True
        self.page._scroll_down = lambda context: True
        self.page._ocr_rows = lambda context, image, roi=None: list(TOP_LINES)
        import numpy as np

        same = np.full((4, 4, 3), 7, dtype="uint8")
        self.page._shot = lambda context: same
        calls = {"n": 0}
        orig = self.page._scroll_down

        def counting(context):
            calls["n"] += 1
            return orig(context)

        self.page._scroll_down = counting
        rows, _ignored = self.page.scan_reward_rows(None)
        self.assertEqual(calls["n"], 1, "画面不动后不该再滚第二下")
        self.assertEqual(rows, [], "顶部那几屏没有阵营行")


TITLE_ONLY = [
    _line("使用至少两名山脉阵营的队员通过普通级别", 120, 326, 414, 22),
    _line("的挑战", 117, 356, 71, 28),
]


class PartialRowRetryTest(unittest.TestCase):
    """进度小字没读到（卡片卡在屏幕沿上）→ 整页再扫一遍补读，别按 0/1 硬推。

    真机 2026-11-30 20:00：山脉·普通 明明 1/1 已完成，单屏只读到标题、进度被裁，
    被当成 0/1 → 白打一场；战后复查又把这一行读丢，直接把任务判失败。
    """

    def setUp(self):
        self.page = tp._page()
        self._saved = (
            self.page._ocr_rows,
            self.page._shot,
            self.page._scroll_down,
            self.page._scroll_to_top,
            self.page._same_frame,
        )
        self.top_calls = 0

    def tearDown(self):
        (
            self.page._ocr_rows,
            self.page._shot,
            self.page._scroll_down,
            self.page._scroll_to_top,
            self.page._same_frame,
        ) = self._saved

    def test_partial_row_triggers_second_sweep(self):
        import numpy as np

        done = [dict(line) for line in FACTION_LINES]
        for line in done:
            if line["text"] == "0/1":
                line["text"] = "1/1"
        screens = {1: TOP_LINES, 2: TITLE_ONLY, 3: done}
        frames = iter([1, 2, 2, 3, 3])
        current = {"frame": 3}

        def fake_shot(context):
            try:
                current["frame"] = next(frames)
            except StopIteration:
                pass
            return np.full((4, 4, 3), current["frame"], dtype="uint8")

        def fake_ocr(context, image, roi=None):
            return list(screens.get(int(image[0, 0, 0]), []))

        def fake_top(context):
            self.top_calls += 1
            return True

        self.page._shot = fake_shot
        self.page._ocr_rows = fake_ocr
        self.page._scroll_down = lambda context: True
        self.page._scroll_to_top = fake_top
        rows, _ignored = self.page.scan_reward_rows(None)
        keys = {(row["faction"], row["difficulty"]): (row["cur"], row["need"]) for row in rows}
        self.assertEqual(
            keys.get(("山脉", "普通")), (1, 1), "补扫读到的 1/1 必须盖掉单屏的 0/1 缺进度"
        )
        self.assertGreaterEqual(self.top_calls, 2, "缺进度时要回顶补扫一遍")


#: 到底那一屏：山脉·普通 只剩标题，进度小字被屏幕下沿裁掉（真帧 now_2000.png 的裁切形态，
#: 但那一帧右侧还有「已完成」，会被 P-266 的完成标记兜底直接判 1/1；这里去掉标记，
#: 复现「被裁 + 未完成」的行，反拽补读才有意义）。
BOTTOM_CUT_LINES = [
    _line("通关当期历战试炼5次", 117, 496, 215, 26),
    _line("5/5", 565, 534, 39, 25),
    _line("使用至少两名山脉阵营的队员通过普通级别", 121, 622, 413, 22),
    _line("的挑战", 117, 648, 69, 27),
]

#: 带「已完成」标记的同形态帧：P-266 兜底直接判完成，不需要反拽。
BOTTOM_CUT_DONE_LINES = BOTTOM_CUT_LINES + [_line("已完成", 1068, 643, 70, 29)]

#: 反拽 190px 之后同一张卡的进度进屏。
BOTTOM_REVEALED_LINES = [
    _line("使用至少两名山脉阵营的队员通过普通级别", 121, 432, 413, 22),
    _line("的挑战", 117, 458, 69, 27),
    _line("1/1", 580, 466, 20, 17),
    _line("已完成", 1068, 453, 70, 29),
]


class BottomRevealTest(unittest.TestCase):
    """到底后最后一张卡的进度被屏幕下沿裁掉 → 反拽一次补读，别按 0/1 硬推。

    离线复现：对 .tmp/p253/now_2000.png 跑 tools/ocr_screenshot.py，山脉·普通 那一行
    只有标题（y=622）与「已完成」，整屏没有 1/1（进度在 y>720）。
    """

    def setUp(self):
        self.page = tp._page()
        self._saved = (
            self.page._ocr_rows,
            self.page._shot,
            self.page._scroll_down,
            self.page._scroll_to_top,
            self.page._reveal_bottom,
        )

    def tearDown(self):
        (
            self.page._ocr_rows,
            self.page._shot,
            self.page._scroll_down,
            self.page._scroll_to_top,
            self.page._reveal_bottom,
        ) = self._saved

    def test_bottom_cut_row_is_revealed(self):
        import numpy as np

        screens = [BOTTOM_CUT_LINES, BOTTOM_CUT_LINES]
        self.page._scroll_to_top = lambda context: True
        self.page._shot = lambda context: np.full((4, 4, 3), 5, dtype="uint8")
        self.page._ocr_rows = lambda context, image, roi=None: list(
            screens.pop(0) if screens else BOTTOM_CUT_LINES
        )
        self.page._scroll_down = lambda context: True
        self.revealed = 0

        def fake_reveal(context):
            self.revealed += 1
            return page_parse(BOTTOM_REVEALED_LINES)

        page_parse = self.page.parse_reward_rows
        self.page._reveal_bottom = fake_reveal
        rows, _ignored = self.page.scan_reward_rows(None)
        got = {(row["faction"], row["difficulty"]): (row["cur"], row["need"]) for row in rows}
        self.assertEqual(self.revealed, 1, "到底且有缺进度行时必须反拽补读一次")
        self.assertEqual(
            got.get(("山脉", "普通")), (1, 1), "反拽补读到的 1/1 必须盖掉缺进度的 None"
        )
        self.assertFalse(any(row.get("partial") for row in rows), "补读后不该再挂 partial")

    def test_done_mark_frame_needs_no_reveal(self):
        """带「已完成」标记的被裁行按完成算，不去反拽（省 4 秒，也避免把行滚乱）。"""
        import numpy as np

        self.page._scroll_to_top = lambda context: True
        self.page._shot = lambda context: np.full((4, 4, 3), 6, dtype="uint8")
        self.page._ocr_rows = lambda context, image, roi=None: list(BOTTOM_CUT_DONE_LINES)
        self.page._scroll_down = lambda context: True
        self.revealed = 0

        def fake_reveal(context):
            self.revealed += 1
            return self.page.parse_reward_rows(BOTTOM_CUT_DONE_LINES)

        self.page._reveal_bottom = fake_reveal
        rows, _ignored = self.page.scan_reward_rows(None)
        got = {(row["faction"], row["difficulty"]): (row["cur"], row["need"]) for row in rows}
        self.assertEqual(self.revealed, 0, "有已完成标记时不该反拽")
        self.assertEqual(got.get(("山脉", "普通")), (1, 1))


class MergePartialAdoptionTest(unittest.TestCase):
    """merge_rows：先读到 None（缺进度），后读到完整值时必须采纳。"""

    def test_none_yields_to_real_value(self):
        page = tp._page()
        partial = [{"faction": "山脉", "difficulty": "普通", "cur": None, "need": None, "partial": True}]
        full = [{"faction": "山脉", "difficulty": "普通", "cur": 1, "need": 1, "text": "整行"}]
        merged = page.merge_rows(partial, full)
        self.assertEqual((merged[0]["cur"], merged[0]["need"]), (1, 1))
        self.assertNotIn("partial", merged[0])

    def test_partial_does_not_override_real_value(self):
        page = tp._page()
        full = [{"faction": "山脉", "difficulty": "普通", "cur": 1, "need": 1, "text": "整行"}]
        partial = [{"faction": "山脉", "difficulty": "普通", "cur": None, "need": None, "partial": True}]
        merged = page.merge_rows(full, partial)
        self.assertEqual((merged[0]["cur"], merged[0]["need"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
