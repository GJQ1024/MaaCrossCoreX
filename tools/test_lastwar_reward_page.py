# -*- coding: utf-8 -*-
"""复查前必须锚定任务奖励页（真机 2026-11-29 13:43 的误报根因）。

那一轮：点掉胜利结算页 → 关卡详情页 → 节点 历战试炼-打开任务奖励_复查 的 OCR 命中了
「任务目标」并点了，但点击被转场动画吞掉，页面没换；复查直接在**关卡详情页**上滚屏读数，
报「任务奖励页找不到通关计数行」。这里钉死三件事：

1. reward_page_visible 只认标题「任务奖励」，认不到就 False（fail-closed）；
2. 不在奖励页时先点「任务目标」重开（最多 REWARD_OPEN_TRIES 次），成功后继续；
3. 重开失败必须 ok=False + 留帧，让上层 abort 写 page_missing，绝不在别的页面上读数。
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_page as tp


def _line(text, x, y, w, h):
    return {"text": text, "box": [x, y, w, h], "score": 0.95}


#: 任务奖励页真帧：标题「任务奖励」在 REWARD_PAGE_TITLE_ROI 内
REWARD_TITLE = [_line("任务奖励", 88, 56, 168, 44)]
DETAIL_PAGE = [_line("难度选择", 453, 530, 200, 60), _line("任务目标", 60, 604, 110, 30)]


class VisibleTest(unittest.TestCase):
    def setUp(self):
        self.page = tp._page()
        self._saved = (self.page._ocr_rows, self.page._shot)
        self.frames = []

    def tearDown(self):
        self.page._ocr_rows, self.page._shot = self._saved

    def test_title_means_reward_page(self):
        self.page._ocr_rows = lambda context, image, roi=None: list(REWARD_TITLE)
        self.assertTrue(self.page.reward_page_visible(None, object()))

    def test_detail_page_is_not_reward_page(self):
        self.page._ocr_rows = lambda context, image, roi=None: list(DETAIL_PAGE)
        self.assertFalse(self.page.reward_page_visible(None, object()))

    def test_ocr_exception_is_false(self):
        def boom(*a, **k):
            raise RuntimeError("ocr down")

        self.page._ocr_rows = boom
        self.assertFalse(self.page.reward_page_visible(None, object()))


class EnsureTest(unittest.TestCase):
    def setUp(self):
        self.page = tp._page()
        self.frames = []
        self.clicks = []
        self._saved = {
            "time": self.page.time,
            "visible": self.page.reward_page_visible,
            "click": self.page._click_point,
            "frame": self.page.save_frame,
            "shot": self.page._shot,
        }
        self.page.save_frame = lambda image, tag: self.frames.append(tag) or "frame.png"
        # 等待转场的 sleep 在离线测试里没有意义，全部短路（否则每次放弃都要真等 8.4 s）
        self.page.time = types.SimpleNamespace(sleep=lambda seconds: None)
        self.page._click_point = lambda context, x, y: self.clicks.append((x, y)) or True

    def tearDown(self):
        self.page.time = self._saved["time"]
        self.page.reward_page_visible = self._saved["visible"]
        self.page._click_point = self._saved["click"]
        self.page.save_frame = self._saved["frame"]
        self.page._shot = self._saved["shot"]

    def test_already_on_page_no_click(self):
        self.page.reward_page_visible = lambda *a, **k: True
        image, ok, note = self.page.ensure_reward_page(None, object())
        self.assertTrue(ok)
        self.assertEqual(self.clicks, [])
        self.assertIn("已在", note)

    def test_clicks_then_succeeds(self):
        seen = {"n": 0}

        def visible(*a, **k):
            seen["n"] += 1
            return seen["n"] >= 1

        self.page.reward_page_visible = visible
        self.page._shot = lambda context: object()
        image, ok, note = self.page.ensure_reward_page(None, None)
        self.assertTrue(ok)
        self.assertEqual(len(self.clicks), 1)
        self.assertEqual(self.clicks[0], self.page.REWARD_OPEN_POINT)
        self.assertIn("1 次", note)

    def test_waits_through_transition(self):
        """点掉结算页后有一段黑屏转场（真机约 4 s）：前几次读不到也要继续等，别第三次就放弃。"""
        seen = {"n": 0}

        def visible(*a, **k):
            seen["n"] += 1
            return seen["n"] >= 4

        self.page.reward_page_visible = visible
        self.page._shot = lambda context: object()
        image, ok, note = self.page.ensure_reward_page(None, None)
        self.assertTrue(ok)
        self.assertEqual(len(self.clicks), 4)
        self.assertIn("4 次", note)

    def test_gives_up_with_frame(self):
        self.page.reward_page_visible = lambda *a, **k: False
        self.page._shot = lambda context: object()
        image, ok, note = self.page.ensure_reward_page(None, object())
        self.assertFalse(ok)
        self.assertEqual(len(self.clicks), self.page.REWARD_OPEN_TRIES)
        self.assertEqual(self.frames, ["reward_page_retry"])
        self.assertIn("仍不在任务奖励页", note)


class InitialReadGateTest(unittest.TestCase):
    """初始读任务奖励页也要先确认页面：不在就 abort，绝不在主页/活动探索页上滚屏读数。

    真机 2026-11-30 20:06 一次探针直跑读节点时设备停在主页，读回来 0 条阵营行、
    满屏「PROJECT 深塔计划」被当成任务奖励页内容。
    """

    def setUp(self):
        self.page = tp._page()
        self._saved = (
            self.page.ensure_reward_page,
            self.page.scan_reward_rows,
            self.page._image,
            self.page.load_state,
            self.page.save_state,
            self.page.plan,
        )
        self.load_state = lambda: {}
        self.saved_state = []
        self.page.load_state = self.load_state
        self.page.save_state = self.saved_state.append
        self.scanned = {"n": 0}

        def boom_scan(*a, **k):
            self.scanned["n"] += 1
            return ([], [], None)

        self.page.scan_reward_rows = boom_scan
        self.page._image = lambda context, argv: object()

    def tearDown(self):
        (
            self.page.ensure_reward_page,
            self.page.scan_reward_rows,
            self.page._image,
            self.page.load_state,
            self.page.save_state,
            self.page.plan,
        ) = self._saved

    def test_aborts_when_not_on_reward_page(self):
        import types

        self.page.ensure_reward_page = lambda context, image=None: (image, False, "当前不在任务奖励页")
        action = self.page.ReadRewardAction()
        argv = types.SimpleNamespace(custom_action_param={"mode": "initial"})
        self.assertFalse(action.run(object(), argv))
        self.assertEqual(self.scanned["n"], 0, "不在任务奖励页时一条都不许读")


if __name__ == "__main__":
    unittest.main(verbosity=2)
