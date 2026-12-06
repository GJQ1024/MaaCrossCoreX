# -*- coding: utf-8 -*-
"""无阵营模式（做阵营通关任务＝关）的复查：只认「通关当期历战试炼X次」。

2026-11-29 13:31 真机：配置里「历战试炼_阵营任务」默认 No（＝关），计划项 faction 为空，
复查直接报「状态里没有当前这一场」——因为旧 _verify 硬要求 faction 非空。这个模式下
唯一能判 +1 的就是任务奖励页顶部「通关当期历战试炼X次 3/5」那一行。

这里钉死三件事：
1. parse_clear_counter 能在真帧行坐标上读出 2/5（并单独解析，不混进阵营行）；
2. 战后 +1 通过并推进队列、更新计数基线；
3. 未增加/跳变必须 abort 并留下可读原因（不许当成功继续打）。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_page as tp


def _line(text, x, y, w, h):
    return {"text": text, "box": [x, y, w, h], "score": 0.95}


#: fixtures/lastwar/reward_page_1.png 顶部实测坐标（标题 cy=213，进度 cy=251）
LINES = [
    _line("通关当期历战试炼5次", 117, 200, 215, 27),
    _line("2/5", 566, 238, 39, 27),
    _line("使用至少两名山脉阵营的队员通过普通级别", 120, 326, 414, 22),
    _line("0/1", 572, 364, 30, 21),
]


class CounterParseTest(unittest.TestCase):
    def setUp(self):
        self.page = tp._page()

    def test_reads_clear_counter(self):
        got = self.page.parse_clear_counter(LINES)
        self.assertIsNotNone(got)
        self.assertEqual((got["cur"], got["need"]), (2, 5))

    def test_missing_row_returns_none(self):
        self.assertIsNone(self.page.parse_clear_counter(LINES[2:]))

    def test_ambiguous_when_two_progress_in_band(self):
        """同一档标题下读到两个 N/M 仍是歧义（不许任取）。"""
        lines = list(LINES) + [_line("3/5", 568, 250, 39, 27)]
        got = self.page.parse_clear_counter(lines)
        self.assertIn("ambiguous", got)
        got_texts = []
        for item in got["ambiguous"]:
            if isinstance(item, dict):
                got_texts.extend(item["progress"])
            else:
                got_texts.append(item)
        self.assertEqual(sorted(got_texts), ["2/5", "3/5"])

    def test_three_tiers_on_one_screen(self):
        """真机 2026-11-29 13:43：同屏 1次/3次/5次 三档标题，各读自己的 N/M，不判歧义。"""
        lines = [
            _line("通关当期历战试炼1次", 117, 76, 215, 27),
            _line("1/1", 566, 114, 39, 27),
            _line("通关当期历战试炼3次", 117, 200, 215, 27),
            _line("3/3", 566, 238, 39, 27),
            _line("通关当期历战试炼5次", 117, 324, 215, 27),
            _line("5/5", 566, 362, 39, 27),
        ]
        got = self.page.parse_clear_counter(lines)
        self.assertNotIn("ambiguous", got)
        self.assertEqual(sorted((t["need"], t["cur"]) for t in got["tiers"]), [(1, 1), (3, 3), (5, 5)])
        self.assertEqual((got["cur"], got["need"]), (5, 5), "主值取最大档")

    def test_merge_counter_keeps_all_tiers_across_screens(self):
        first = self.page.parse_clear_counter([
            _line("通关当期历战试炼5次", 117, 200, 215, 27),
            _line("4/5", 566, 238, 39, 27),
        ])
        second = self.page.parse_clear_counter([
            _line("通关当期历战试炼3次", 117, 200, 215, 27),
            _line("2/3", 566, 238, 39, 27),
        ])
        merged = self.page.merge_counter(first, second)
        self.assertEqual(sorted((t["need"], t["cur"]) for t in merged["tiers"]), [(3, 2), (5, 4)])
        self.assertEqual((merged["cur"], merged["need"]), (4, 5))

    def test_does_not_touch_faction_rows(self):
        """通关行的 N/M 不能进 rows（阵营计划不许借用它）。"""
        rows, _ignored = self.page.parse_reward_rows(LINES)
        self.assertEqual([(r["faction"], r["difficulty"]) for r in rows], [("山脉", "普通")])
        self.assertEqual((rows[0]["cur"], rows[0]["need"]), (0, 1))


class CounterVerifyTest(unittest.TestCase):
    def setUp(self):
        self.page = tp._page()
        self.frames = []
        self.notices = []
        p = self.page
        self._saved = {
            "scan": p.scan_reward_rows,
            "image": p._image,
            "frame": p.save_frame,
            "state": p.save_state,
            "notify": p._notify,
            "judge": p.diag.judge,
            "done": p.diag.done,
            "fail": p.diag.fail,
            "page": p.reward_page_visible,
        }
        p.reward_page_visible = lambda *a, **k: True
        p._image = lambda *a, **k: object()
        p.save_frame = lambda *a, **k: self.frames.append(a) or "frame.png"
        p.save_state = lambda state: True
        p._notify = lambda message, level="warn": self.notices.append((level, message))
        p.diag.judge = lambda *a, **k: None
        p.diag.done = lambda *a, **k: None
        self.fails = []
        p.diag.fail = lambda *a, **k: self.fails.append((a, k))

    def tearDown(self):
        p = self.page
        p.scan_reward_rows = self._saved["scan"]
        p._image = self._saved["image"]
        p.save_frame = self._saved["frame"]
        p.save_state = self._saved["state"]
        p._notify = self._saved["notify"]
        p.diag.judge = self._saved["judge"]
        p.diag.done = self._saved["done"]
        p.diag.fail = self._saved["fail"]
        p.reward_page_visible = self._saved["page"]

    def _state(self, cur=2, need=5):
        return {
            "queue": [
                {"faction": "", "difficulty": "普通", "need_chars": 2, "cur": 0, "need": 1},
                {"faction": "", "difficulty": "困难", "need_chars": 2, "cur": 0, "need": 1},
            ],
            "index": 0,
            "current": {"faction": "", "difficulty": "普通", "cur": 0, "need": 1},
            "counter": {"cur": cur, "need": need},
        }

    def _scan(self, counter):
        self.page.scan_reward_rows = lambda *a, **k: ([], [], counter)

    def test_gain_advances_queue(self):
        self._scan({"cur": 3, "need": 5, "text": "通关当期历战试炼5次"})
        state = self._state()
        ok = self.page._verify_counter(None, None, state, state["current"])
        self.assertTrue(ok)
        self.assertEqual(state["index"], 1)
        self.assertEqual(state["counter"]["cur"], 3)
        self.assertEqual(state["verified"][0]["after"], 3)
        self.assertIsNone(state["current"])
        self.assertEqual(state["queue"][0]["cur"], 3)

    def test_no_gain_aborts(self):
        self._scan({"cur": 2, "need": 5, "text": "通关当期历战试炼5次"})
        state = self._state()
        self.assertFalse(self.page._verify_counter(None, None, state, state["current"]))
        self.assertEqual(state["phase"], "aborted")
        self.assertIn("未增加", state["aborted"])
        self.assertTrue(self.frames, "失败必须留帧")

    def test_jump_aborts(self):
        self._scan({"cur": 5, "need": 5, "text": "通关当期历战试炼5次"})
        state = self._state()
        self.assertFalse(self.page._verify_counter(None, None, state, state["current"]))
        self.assertIn("跳变", state["aborted"])

    def test_prefers_gainable_tier(self):
        """三档里 1/1、3/3 已满、5次 4/5 → 用 5次 判 +1（基线也取 5次）。"""
        self._scan(
            {
                "cur": 5,
                "need": 5,
                "text": "通关当期历战试炼5次",
                "tiers": [
                    {"cur": 1, "need": 1, "text": "通关当期历战试炼1次"},
                    {"cur": 3, "need": 3, "text": "通关当期历战试炼3次"},
                    {"cur": 5, "need": 5, "text": "通关当期历战试炼5次"},
                ],
            }
        )
        state = self._state(cur=4, need=5)
        state["counter"]["tiers"] = [{"cur": 4, "need": 5}]
        ok = self.page._verify_counter(None, None, state, state["current"])
        self.assertTrue(ok)
        self.assertEqual(state["verified"][0]["evidence"], "counter_gain")
        self.assertEqual(state["index"], 1)

    def test_all_tiers_exhausted_keeps_queue_moving(self):
        """各档都已完成：计数不再增长，记 evidence=counter_exhausted，不冒充 +1。"""
        self._scan(
            {
                "cur": 5,
                "need": 5,
                "text": "通关当期历战试炼5次",
                "tiers": [
                    {"cur": 1, "need": 1},
                    {"cur": 3, "need": 3},
                    {"cur": 5, "need": 5},
                ],
            }
        )
        state = self._state(cur=5, need=5)
        state["counter"]["tiers"] = [{"cur": 5, "need": 5}]
        ok = self.page._verify_counter(None, None, state, state["current"])
        self.assertTrue(ok)
        self.assertEqual(state["verified"][0]["evidence"], "counter_exhausted")
        self.assertEqual(state["index"], 1)
        self.assertTrue(any("结算页为证" in message for _level, message in self.notices))

    def test_page_missing_aborts(self):
        self.page.reward_page_visible = lambda *a, **k: False
        clicks = []
        self.page._click_point = lambda context, x, y: clicks.append((x, y)) or True
        state = self._state()
        self.assertFalse(self.page._verify_counter(None, None, state, state["current"]))
        self.assertEqual(state["skipped"][0]["kind"], "page_missing")
        self.assertEqual(len(clicks), self.page.REWARD_OPEN_TRIES)

    def test_missing_row_aborts(self):
        self._scan(None)
        state = self._state()
        self.assertFalse(self.page._verify_counter(None, None, state, state["current"]))
        self.assertEqual(state["skipped"][0]["kind"], "counter_row_missing")


if __name__ == "__main__":
    unittest.main(verbosity=2)
