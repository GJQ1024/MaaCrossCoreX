# -*- coding: utf-8 -*-
"""角斗场「按 UI 进度自愈 last_round」的离线回归（P-225）。

不连设备：OCR / CLEAR 章识别全部打桩，落盘换成记录器。
覆盖四条契约：
1. 入口页「X进行中，当前第N回合」能解析出 N（允许空格、全角数字）；
2. 向上：last_round 0 -> N-1；向下：只有「当前第N回合」的矛盾读数且两次一致时才回退
   （P-226：state 被误判污染成 7 时，入口页要能把它拉回 6）；读不到不动；
3. 没改动就不 save_jdc_state；
4. 地图页按列扫 CLEAR 章只看 > last_round 的列，已完成最大回合才推进。
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"
MODULE_PATH = AGENT_DIR / "jdc_route_push.py"


def _install_maa_stub():
    maa = types.ModuleType("maa")

    custom_action = types.ModuleType("maa.custom_action")

    class CustomAction:
        class RunArg:
            pass

    custom_action.CustomAction = CustomAction

    context_module = types.ModuleType("maa.context")

    class Context:
        pass

    context_module.Context = Context

    maa.custom_action = custom_action
    maa.context = context_module

    sys.modules["maa"] = maa
    sys.modules["maa.custom_action"] = custom_action
    sys.modules["maa.context"] = context_module


def _load_module():
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))

    spec = importlib.util.spec_from_file_location(
        "jdc_route_push_under_test",
        MODULE_PATH
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SeedTestBase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.module = _load_module()

    def setUp(self):
        m = self.module
        self.saves = []
        self.stages_diag = []
        self.notices = []
        self.fails = []

        self._saved_jdc = {
            "last_round": m.jdc.jdc_route_last_round,
            "save": m.jdc.save_jdc_state,
        }

        m.jdc.save_jdc_state = lambda: self.saves.append(1)

        self._saved = {}
        self._patch("screencap", lambda context: object())
        self._patch("_ocr_texts", lambda *args, **kwargs: [])

        self._saved_diag = {
            "notify": m.diag.notify,
            "stage": m.diag.stage,
            "fail": m.diag.fail,
        }

        m.diag.notify = (
            lambda message, level="warn":
            self.notices.append({"message": message, "level": level})
        )
        m.diag.stage = (
            lambda name, detail="", result="enter":
            self.stages_diag.append({"name": name, "detail": detail, "result": result})
        )
        m.diag.fail = (
            lambda cond, actual, expect=None, frame=None, step=None:
            self.fails.append({"cond": cond, "actual": actual, "frame": frame})
        )

    def tearDown(self):
        m = self.module

        for name, value in self._saved.items():
            setattr(m, name, value)

        for name, value in self._saved_diag.items():
            setattr(m.diag, name, value)

        m.jdc.jdc_route_last_round = self._saved_jdc["last_round"]
        m.jdc.save_jdc_state = self._saved_jdc["save"]

    def _patch(self, name, value):
        if name not in self._saved:
            self._saved[name] = getattr(self.module, name)

        setattr(self.module, name, value)

    def _ocr(self, texts):
        self._patch("_ocr_texts", lambda *args, **kwargs: list(texts))


class ParseProgressRoundTest(SeedTestBase):
    """入口页文案 → 回合号。"""

    def test_reads_round_from_real_frame_text(self):
        m = self.module
        self.assertEqual(
            m.parse_progress_round(["X进行中，当前第6回合"]),
            6,
            "20:03:50 帧 f0016 原文：X进行中，当前第6回合"
        )

    def test_allows_spaces_and_fullwidth_digits(self):
        m = self.module
        self.assertEqual(m.parse_progress_round(["进行中，当前第 7 回合"]), 7)
        self.assertEqual(m.parse_progress_round(["当前第３回合"]), 3, "全角数字也要认")

    def test_map_page_labels_are_not_progress(self):
        m = self.module
        self.assertIsNone(
            m.parse_progress_round(["回合2", "回合3", "持续", "当前编队"]),
            "地图页同 ROI 读到的是回合标签，不能被当成当前回合"
        )

    def test_zero_or_garbage_is_none(self):
        m = self.module
        self.assertIsNone(m.parse_progress_round([]))
        self.assertIsNone(m.parse_progress_round(["当前第0回合"]))
        self.assertIsNone(m.parse_progress_round(["当前第 回合"]))


class SeedFromProgressTest(SeedTestBase):
    """入口页自愈：只向上、读不到不动、不动就不落盘。"""

    def test_seeds_last_round_to_n_minus_one(self):
        m = self.module
        m.jdc.jdc_route_last_round = 0
        self._ocr(["X进行中，当前第6回合"])

        changed = m.seed_last_round_from_progress(self._ctx())

        self.assertTrue(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 5, "第6回合在打 ⇒ 前 5 回合已完成")
        self.assertEqual(self.saves, [1], "改动必须立刻落盘")

    def test_contradicting_progress_rolls_back_after_two_equal_reads(self):
        """P-226 语义更新：入口页进度与 state 矛盾时允许回退（两次读数一致）。

        旧断言「永不回退」正是 P-226 的病灶：盘上 last_round=7、真实只打到 6，
        只向上自愈救不回来，推关会一直以为 7 已完成。
        """
        m = self.module
        m.jdc.jdc_route_last_round = 7
        self._ocr(["X进行中，当前第6回合"])

        changed = m.seed_last_round_from_progress(self._ctx())

        self.assertTrue(changed, "当前第6回合 ⇒ 前5回合已完成，state=7 是超前进度")
        self.assertEqual(m.jdc.jdc_route_last_round, 5, "按 UI 进度回退到 N-1")
        self.assertEqual(self.saves, [1], "回退必须落盘")

    def test_unreadable_progress_keeps_state(self):
        m = self.module
        m.jdc.jdc_route_last_round = 2
        self._ocr([])

        changed = m.seed_last_round_from_progress(self._ctx())

        self.assertFalse(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 2, "读不到就不猜")
        self.assertEqual(self.saves, [])

    def _ctx(self):
        return types.SimpleNamespace()


class StampSeedTest(SeedTestBase):
    """地图页按列扫章：只看比 last_round 大的列，取已完成的最大回合。"""

    def _stages(self):
        return [
            {"round": 1, "tag": "extra", "tag_text": "额外", "click_point": (238, 474)},
            {"round": 1, "tag": "aoe", "tag_text": "群体", "click_point": (232, 322)},
            {"round": 2, "tag": "aoe", "tag_text": "群体", "click_point": (603, 322)},
            {"round": 3, "tag": "extra", "tag_text": "额外", "click_point": (983, 322)},
        ]

    def test_collects_cleared_rounds_above_last(self):
        m = self.module
        seen = []
        stamped = {(232, 322), (603, 322)}

        def stamp_roi(point, roi):
            seen.append(point)
            return [point[0], point[1], 100, 100]

        self._patch("clear_stamp_roi", stamp_roi)
        self._patch(
            "clear_stamp_hit",
            lambda context, image, box: (box[0], box[1]) in stamped
        )

        cleared = m.stamp_cleared_rounds(
            object(), object(), self._stages(), [0, 0, 1280, 720], last_round=0
        )

        self.assertEqual(cleared, {1, 2}, "回合1 群体 / 回合2 群体 有章 ⇒ 1、2 已完成")
        self.assertEqual(
            seen,
            [(238, 474), (232, 322), (603, 322), (983, 322)],
            "逐列测：同回合命中后不再重复测该列，未命中的列继续试下一张"
        )

    def test_skips_columns_at_or_below_last_round(self):
        m = self.module
        seen = []
        self._patch(
            "clear_stamp_roi",
            lambda point, roi: seen.append(point) or [0, 0, 40, 40]
        )
        self._patch("clear_stamp_hit", lambda context, image, box: False)

        m.stamp_cleared_rounds(
            object(), object(), self._stages(), [0, 0, 1280, 720], last_round=2
        )

        self.assertEqual(seen, [(983, 322)], "只测 > last_round 的列，省识别次数")

    def test_seed_advances_to_max_cleared_round(self):
        m = self.module
        m.jdc.jdc_route_last_round = 0
        self._patch("clear_stamp_roi", lambda point, roi: [0, 0, 40, 40])
        self._patch(
            "clear_stamp_hit",
            lambda context, image, box: True
        )

        changed = m.seed_last_round_from_stamps(
            object(), object(), self._stages(), [0, 0, 1280, 720]
        )

        self.assertTrue(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 3, "已完成的最大回合 = 3")
        self.assertEqual(self.saves, [1])

    def test_no_stamp_keeps_state(self):
        m = self.module
        m.jdc.jdc_route_last_round = 0
        self._patch("clear_stamp_roi", lambda point, roi: [0, 0, 40, 40])
        self._patch("clear_stamp_hit", lambda context, image, box: False)

        changed = m.seed_last_round_from_stamps(
            object(), object(), self._stages(), [0, 0, 1280, 720]
        )

        self.assertFalse(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 0)
        self.assertEqual(self.saves, [])


class ProgressSeedActionTest(SeedTestBase):
    """custom_action jdc_progress_seed：读到就自愈，读不到也必须正常返回 True。"""

    def test_action_returns_true_and_seeds(self):
        m = self.module
        m.jdc.jdc_route_last_round = 0
        self._ocr(["X进行中，当前第4回合"])

        argv = types.SimpleNamespace(node_name="角斗场_读进度", custom_action_param="")

        self.assertTrue(m.JdcProgressSeed().run(types.SimpleNamespace(), argv))
        self.assertEqual(m.jdc.jdc_route_last_round, 3)


if __name__ == "__main__":
    unittest.main()
