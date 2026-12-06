# -*- coding: utf-8 -*-
"""P-260：复查「没涨」先回顶重读一遍再判失败；回顶按画面不再动收敛。

事故：2026-11-30 19:04 真机，山脉·普通 战斗后复查读成「0/1 → 0/1」判失败；同一帧手翻
任务奖励页看到 山脉·普通 是 1/1 已完成。根因是回顶只拽固定 4 次没到顶，第一帧顶部被裁，
已完成的那行被配成 0/1。修法两条：回顶按「再拽画面不动」收敛（上限 10 次），
复查读数没涨时回顶重读一遍（真没涨时第二遍还是原数，判据不变）。
"""
import sys
import unittest
from pathlib import Path

import numpy as np

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_page as tp  # 复用 maa 桩与 lastwar_page 装载器


def _row(cur, need=1, ambiguous=None):
    row = {
        "faction": "山脉",
        "difficulty": "普通",
        "cur": cur,
        "need": need,
        "need_chars": 2,
        "band": 1,
    }
    if ambiguous:
        row["ambiguous"] = ambiguous
    return row


class VerifyRetryTest(tp._StateCase):
    """读数没涨 → 回顶重读一次；重读涨了就按通过，仍没涨才判失败。"""

    def _state(self):
        queue = [
            {"faction": "山脉", "difficulty": "普通", "need_chars": 2, "cur": 0, "need": 1},
            {"faction": "乐团", "difficulty": "普通", "need_chars": 2, "cur": 0, "need": 1},
        ]
        self.write_state(queue=queue, index=0, current=dict(queue[0]))

    def _run(self, page_module):
        return self.action("lastwar_verify_progress").run(
            tp._Ctx(), tp._Argv("历战试炼-复查进度", {}, tp._blank_image())
        )

    def test_01_first_read_stale_second_read_gained(self):
        self._state()
        calls = []
        frames = [[_row(0)], [_row(1)]]

        def fake_scan(*_a, **_k):
            calls.append(1)
            return frames[len(calls) - 1], []

        old = self.page.scan_reward_rows
        self.page.scan_reward_rows = fake_scan
        try:
            ok = self._run(self.page)
        finally:
            self.page.scan_reward_rows = old
        self.assertTrue(ok, "第二次读到 +1 就必须判通过")
        self.assertEqual(len(calls), 2, "没涨时必须重读一次")
        self.assertEqual(self.read_state()["index"], 1, "通过后推进到下一场")

    def test_02_both_reads_stale_fails(self):
        self._state()
        calls = []

        def fake_scan(*_a, **_k):
            calls.append(1)
            return [_row(0)], []

        old = self.page.scan_reward_rows
        self.page.scan_reward_rows = fake_scan
        try:
            ok = self._run(self.page)
        finally:
            self.page.scan_reward_rows = old
        self.assertFalse(ok, "两遍都没涨就是没计入，必须判失败")
        self.assertEqual(len(calls), 2)
        state = self.read_state()
        self.assertIn("进度未增加", state["aborted"])
        self.assertEqual(state["index"], 0, "失败时不许推进队列下标")

    def test_03_ambiguous_is_not_retried(self):
        self._state()
        calls = []

        def fake_scan(*_a, **_k):
            calls.append(1)
            return [_row(None, None, ambiguous=["0/1", "1/1"])], []

        old = self.page.scan_reward_rows
        self.page.scan_reward_rows = fake_scan
        try:
            ok = self._run(self.page)
        finally:
            self.page.scan_reward_rows = old
        self.assertFalse(ok)
        self.assertEqual(len(calls), 1, "歧义直接留帧 abort，不重读")
        self.assertIn("同一行读到多个进度", self.read_state()["aborted"])


class _FakeSwipe:
    def __init__(self, record):
        self._record = record

    def wait(self):
        self._record.append(1)
        return self

    def get(self):
        return self


class _FakeScreencap:
    def __init__(self, frames):
        self._frames = frames

    def wait(self):
        return self

    def get(self):
        return self._frames.pop(0) if len(self._frames) > 1 else self._frames[0]


class _FakeController:
    def __init__(self, frames):
        self.swipes = []
        self._frames = list(frames)

    def post_swipe(self, *_a, **_k):
        return _FakeSwipe(self.swipes)

    def post_screencap(self):
        return _FakeScreencap(self._frames)


class _FakeContext:
    def __init__(self, frames):
        controller = _FakeController(frames)
        self.tasker = type("T", (), {"controller": controller})
        self.frames = frames


def _img(value):
    return np.full((4, 4, 3), value, dtype=np.uint8)


class ScrollToTopTest(unittest.TestCase):
    """回顶：画面不再动就停，最多 SCROLL_TOP_MAX 次。"""

    def setUp(self):
        self.page = tp._page()
        self._old_shot = self.page._shot
        self._old_settle = self.page.SCROLL_SETTLE
        self.page.SCROLL_SETTLE = 0
        self.addCleanup(setattr, self.page, "_shot", self._old_shot)
        self.addCleanup(setattr, self.page, "SCROLL_SETTLE", self._old_settle)

    def _shot_sequence(self, values):
        """_shot 桩：按顺序返回不同画面，用尽后停在最后一个。"""
        frames = [_img(v) for v in values]
        state = {"i": 0}

        def fake_shot(_context):
            value = frames[min(state["i"], len(frames) - 1)]
            state["i"] += 1
            return value

        self.page._shot = fake_shot
        return state

    def test_01_stops_when_screen_stops_moving(self):
        page = self.page
        # 第 4 次拽完画面就不动了：至少拽满 SCROLL_TOP_SWIPES 才认到顶，收口
        self._shot_sequence([1, 2, 3, 4, 5, 5, 5, 5, 5, 5, 5, 5])
        ctx = _FakeContext([_img(1)])
        moved = page._scroll_to_top(ctx)
        self.assertTrue(moved)
        self.assertEqual(len(ctx.tasker.controller.swipes), page.SCROLL_TOP_SWIPES)

    def test_02_caps_at_max_swipes(self):
        page = self.page
        self._shot_sequence(list(range(1, 2 * page.SCROLL_TOP_MAX + 6)))
        ctx = _FakeContext([_img(1)])
        page._scroll_to_top(ctx)
        self.assertEqual(len(ctx.tasker.controller.swipes), page.SCROLL_TOP_MAX)


if __name__ == "__main__":
    unittest.main()