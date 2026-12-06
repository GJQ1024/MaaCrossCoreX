# -*- coding: utf-8 -*-
"""任务奖励页：进度小字被读成片段时，用卡右列的「已完成」标记兜底判定（离线）。

真帧证据 2026-11-30 21:44（D:/Trae-CN/MAA/.tmp/p253/rps_1.png，1280×720）：
列表第一张卡的进度小字被 OCR 读成 `/1`（box 16×12，同列正常是 20×16），于是整行按
「缺进度」推进成 0/1 —— 那一行其实是 1/1 已完成（右侧「已完成」清清楚楚）。
代价是每轮白打一场。所以：卡片带内有「已完成/已领取」就按完成算；
标记不在带内、或压根没有标记时，仍然是「缺进度」fail-closed。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_page as tp


def _line(text, x, center_y, w=20, h=2):
    return {"text": text, "box": [x, center_y - 1, w, h], "score": 0.95}


def _title(faction, difficulty, center_y):
    text = "使用至少两名%s阵营的队员通过%s级别" % (faction, difficulty)
    return _line(text, 120, center_y, 414, 2)


def _token(value, center_y):
    return _line(value, 580, center_y, 20, 2)


def _done(center_y):
    return _line("已完成", 1068, center_y, 72, 2)


class DoneMarkTest(unittest.TestCase):

    def setUp(self):
        self.page = tp._page()

    def _parse(self, lines):
        return self.page.parse_reward_rows(lines)

    def test_fragment_with_done_mark_is_complete(self):
        rows, ignored = self._parse([
            _title("山脉", "普通", 215),
            _done(241),
            _token("/1", 253),
            _title("乐团", "普通", 340),
            _token("1/1", 378),
        ])
        by_key = {(row["faction"], row["difficulty"]): row for row in rows}
        self.assertEqual(by_key[("山脉", "普通")]["cur"], 1)
        self.assertEqual(by_key[("山脉", "普通")]["need"], 1)
        self.assertNotIn("partial", by_key[("山脉", "普通")])
        self.assertEqual(by_key[("山脉", "普通")].get("done_mark"), "已完成")
        self.assertEqual(by_key[("乐团", "普通")]["cur"], 1)

    def test_explicit_zero_with_done_mark_is_complete(self):
        rows, ignored = self._parse([
            _title("山脉", "普通", 215),
            _done(241),
            _token("0/1", 253),
        ])
        self.assertEqual(rows[0]["cur"], 1)
        self.assertTrue(any("按完成算" in item["reason"] for item in ignored))

    def test_fragment_without_done_mark_stays_partial(self):
        rows, ignored = self._parse([
            _title("山脉", "普通", 215),
            _token("/1", 253),
        ])
        self.assertEqual(rows[0]["cur"], 0)
        self.assertTrue(rows[0].get("partial"))
        self.assertTrue(any("片段" in item["reason"] for item in ignored))

    def test_done_mark_outside_band_does_not_leak(self):
        rows, _ = self._parse([
            _done(150),
            _title("山脉", "普通", 215),
            _token("/1", 253),
        ])
        self.assertEqual(rows[0]["cur"], 0)
        self.assertTrue(rows[0].get("partial"))

    def test_done_mark_only_helps_its_own_row(self):
        rows, _ = self._parse([
            _title("山脉", "普通", 215),
            _token("/1", 253),
            _title("乐团", "普通", 340),
            _done(366),
            _token("1/1", 378),
        ])
        by_key = {(row["faction"], row["difficulty"]): row for row in rows}
        self.assertEqual(by_key[("山脉", "普通")]["cur"], 0)
        self.assertTrue(by_key[("山脉", "普通")].get("partial"))
        self.assertEqual(by_key[("乐团", "普通")]["cur"], 1)


if __name__ == "__main__":
    unittest.main()
