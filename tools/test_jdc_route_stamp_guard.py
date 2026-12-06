# -*- coding: utf-8 -*-
"""角斗场通关章「稳定帧 + 双帧佐证」与入口页进度精确同步（P-226）。

不连设备：screencap / OCR / 通关章识别全部打桩。
覆盖：
1. frame_diff_ratio：同帧=0；整体变亮、明显位移都大于阈值；形状不一致按不稳定；
2. wait_stable_frame：连拍两帧一致才返回，否则 None，且不抛异常；
3. 安全版扫章：不稳定帧不调用 run_recognition、不改 state；
   两次稳定帧的交集才允许 raise_last_round；
4. 入口页进度：比 current 大照旧只向上；比 current 小必须两次读数一致才回退；
   读不到 / 两次读数不一致都保持原值。

红证背景（2026-11-26 20:58 真机）：取样帧不是稳定帧，回合7 的章窗口压到邻列
回合6 的青蓝章上，单帧判决把 last_round 从 6 误推到 7，之后滑 10 次无候选。
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"
MODULE_PATH = AGENT_DIR / "jdc_route_push.py"

FRAME_SHAPE = (720, 1280, 3)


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
        "jdc_route_push_stamp_guard_under_test",
        MODULE_PATH
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _static_frame(value=0):
    return np.full(FRAME_SHAPE, value, dtype=np.uint8)


def _pattern_frame():
    frame = np.zeros(FRAME_SHAPE, dtype=np.uint8)
    frame[100:320, 200:420] = 255
    return frame


class _FrameSource:
    """按顺序吐帧；用完之后一直重复最后一帧。"""

    def __init__(self, frames):
        self.frames = list(frames)
        self.calls = 0

    def __call__(self, context):
        index = min(self.calls, len(self.frames) - 1)
        self.calls += 1
        return self.frames[index]


class _CountingContext:
    def __init__(self):
        self.recognitions = []

    def run_recognition(self, node_name, image, pipeline_override=None):
        self.recognitions.append((node_name, pipeline_override))
        raise AssertionError("不稳定帧不应触发任何识别")


class StampGuardTestBase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.module = _load_module()

    def setUp(self):
        m = self.module

        self.saves = []
        self.stages_diag = []
        self.notices = []
        self.sleeps = []

        self._saved_jdc = {
            "last_round": m.jdc.jdc_route_last_round,
            "save": m.jdc.save_jdc_state,
        }

        m.jdc.jdc_route_last_round = 0
        m.jdc.save_jdc_state = lambda: self.saves.append(1)

        self._saved = {}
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
            self.notices.append({"message": actual, "level": "err"})
        )

        # 真机上的等待在单测里没有意义，换成记录器（顺带能断言复检延时约 0.3s）。
        self._patch("time", types.SimpleNamespace(
            sleep=lambda seconds: self.sleeps.append(seconds),
            time=__import__("time").time,
        ))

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

    def _stages(self, rounds=(7,)):
        return [
            {
                "round": round_number,
                "tag": "aoe",
                "tag_text": "群体",
                "click_point": (222, 170),
            }
            for round_number in rounds
        ]

    def _seed_with_cleared(self, cleared_per_call):
        """按调用顺序返回「命中回合集合」，并记录每次收到的帧。"""
        m = self.module
        seen = []
        cleared_per_call = list(cleared_per_call)

        def fake_stamp_cleared(context, image, stages, search_roi, last_round=None):
            seen.append(image)
            index = min(len(seen) - 1, len(cleared_per_call) - 1)
            return set(cleared_per_call[index])

        self._patch("stamp_cleared_rounds", fake_stamp_cleared)
        return seen


class FrameDiffRatioTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.module = _load_module()

    def test_identical_frames_are_zero(self):
        m = self.module
        frame = _pattern_frame()
        self.assertEqual(m.frame_diff_ratio(frame, frame.copy()), 0.0)

    def test_overall_brightening_exceeds_threshold(self):
        m = self.module
        base = _static_frame(10)
        brighter = _static_frame(80)
        ratio = m.frame_diff_ratio(base, brighter)
        self.assertGreater(
            ratio,
            m.JDC_STABLE_MAX_DIFF_RATIO,
            "整体变亮说明画面在动（入场亮度动画），不是稳定帧"
        )

    def test_obvious_shift_exceeds_threshold(self):
        m = self.module
        base = _pattern_frame()
        shifted = np.roll(base, 60, axis=1)
        ratio = m.frame_diff_ratio(base, shifted)
        self.assertGreater(
            ratio,
            m.JDC_STABLE_MAX_DIFF_RATIO,
            "滚动/位移动画必须判成不稳定"
        )

    def test_shape_mismatch_is_unstable(self):
        m = self.module
        self.assertEqual(
            m.frame_diff_ratio(_static_frame(0), np.zeros((360, 640, 3), dtype=np.uint8)),
            1.0,
            "分辨率不一致无法比较，按最不稳定处理"
        )


class WaitStableFrameTest(StampGuardTestBase):

    def test_returns_second_frame_when_pair_matches(self):
        m = self.module
        frame = _static_frame(0)
        self._patch("screencap", _FrameSource([frame, frame.copy()]))

        image, ratio = m.wait_stable_frame(object())

        self.assertEqual(ratio, 0.0)
        self.assertTrue(np.array_equal(image, frame))

    def test_returns_none_when_frames_keep_changing(self):
        m = self.module
        self._patch(
            "screencap",
            _FrameSource([_static_frame(0), _static_frame(90), _static_frame(0)])
        )

        self.assertIsNone(
            m.wait_stable_frame(object()),
            "三次采样没有任何一对稳定帧 ⇒ None，不许抛异常"
        )

    def test_shape_change_is_not_stable(self):
        m = self.module
        self._patch(
            "screencap",
            _FrameSource([_static_frame(0), np.zeros((360, 640, 3), dtype=np.uint8)])
        )

        self.assertIsNone(m.wait_stable_frame(object(), attempts=2))

    def test_screencap_failure_does_not_raise(self):
        m = self.module
        self._patch("screencap", lambda context: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertIsNone(m.wait_stable_frame(object(), attempts=2))


class StableStampSeedTest(StampGuardTestBase):

    def test_unstable_frame_skips_recognition_and_state(self):
        m = self.module
        m.jdc.jdc_route_last_round = 6
        context = _CountingContext()
        self._patch(
            "screencap",
            _FrameSource([_static_frame(0), _static_frame(90), _static_frame(0)])
        )

        with self.assertLogs(m.log, level="WARNING") as captured:
            changed = m.seed_last_round_from_stamps_stable(
                context,
                self._stages((7,)),
                [0, 0, 1280, 720],
            )

        self.assertFalse(changed)
        self.assertEqual(context.recognitions, [], "不稳定帧不许参与通关章判定")
        self.assertEqual(m.jdc.jdc_route_last_round, 6, "state 必须原样不动")
        self.assertEqual(self.saves, [])
        self.assertTrue(
            any("地图画面仍在变化" in line for line in captured.output),
            "不稳定必须留 warn，方便真机复盘"
        )

    def test_two_stable_frames_both_hit_round7(self):
        m = self.module
        m.jdc.jdc_route_last_round = 6
        seen = self._seed_with_cleared([{7}, {7}])
        self._patch("screencap", _FrameSource([_static_frame(0)]))
        context = _CountingContext()

        changed = m.seed_last_round_from_stamps_stable(
            context,
            self._stages((7,)),
            [0, 0, 1280, 720],
        )

        self.assertTrue(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 7)
        self.assertEqual(self.saves, [1])
        self.assertEqual(len(seen), 2, "必须扫两帧")
        self.assertIn(0.3, self.sleeps, "两帧之间要等约 0.3s")

    def test_second_frame_misses_does_not_raise(self):
        m = self.module
        m.jdc.jdc_route_last_round = 6
        self._seed_with_cleared([{7}, set()])
        self._patch("screencap", _FrameSource([_static_frame(0)]))

        changed = m.seed_last_round_from_stamps_stable(
            _CountingContext(),
            self._stages((7,)),
            [0, 0, 1280, 720],
        )

        self.assertFalse(changed, "第一帧命中、第二帧没命中 ⇒ 佐证失败，不许推进")
        self.assertEqual(m.jdc.jdc_route_last_round, 6)
        self.assertEqual(self.saves, [])

    def test_two_stable_frames_hit_round6_from_5(self):
        m = self.module
        m.jdc.jdc_route_last_round = 5
        self._seed_with_cleared([{6}, {6}])
        self._patch("screencap", _FrameSource([_static_frame(0)]))

        changed = m.seed_last_round_from_stamps_stable(
            _CountingContext(),
            self._stages((6,)),
            [0, 0, 1280, 720],
        )

        self.assertTrue(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 6)

    def test_no_candidate_round_skips_capture(self):
        m = self.module
        m.jdc.jdc_route_last_round = 6
        source = _FrameSource([_static_frame(0)])
        self._patch("screencap", source)

        changed = m.seed_last_round_from_stamps_stable(
            _CountingContext(),
            self._stages((6,)),
            [0, 0, 1280, 720],
        )

        self.assertFalse(changed)
        self.assertEqual(source.calls, 0, "没有 > last_round 的列就没必要拍稳定帧")


class ReferenceFrameConsistencyTest(StampGuardTestBase):
    """P-226 复核补强：章窗口按识别帧算，判定帧必须与识别帧同画面。"""

    def test_changed_reference_frame_skips_before_recognition(self):
        m = self.module
        m.jdc.jdc_route_last_round = 6
        context = _CountingContext()
        self._patch("screencap", _FrameSource([_static_frame(0)]))

        with self.assertLogs(m.log, level="WARNING") as captured:
            changed = m.seed_last_round_from_stamps_stable(
                context,
                self._stages((7,)),
                [0, 0, 1280, 720],
                reference_image=_static_frame(90),
            )

        self.assertFalse(changed)
        self.assertEqual(context.recognitions, [], "识别帧与判定帧不同画面 ⇒ 不许扫章")
        self.assertEqual(m.jdc.jdc_route_last_round, 6)
        self.assertEqual(self.saves, [])
        self.assertTrue(
            any("画面自上次关卡识别后已变化" in line for line in captured.output)
        )

    def test_confirmation_frame_moved_from_first_frame_does_not_raise(self):
        m = self.module
        m.jdc.jdc_route_last_round = 6
        seen = self._seed_with_cleared([{7}, {7}])
        # 第一对稳定帧=0，第二对稳定帧=60：各自成对稳定，但两对不是同一画面。
        self._patch(
            "screencap",
            _FrameSource([_static_frame(0), _static_frame(0), _static_frame(60), _static_frame(60)]),
        )

        with self.assertLogs(m.log, level="WARNING") as captured:
            changed = m.seed_last_round_from_stamps_stable(
                _CountingContext(),
                self._stages((7,)),
                [0, 0, 1280, 720],
                reference_image=_static_frame(0),
            )

        self.assertFalse(changed, "复检帧换了画面 ⇒ 双帧佐证不成立")
        self.assertEqual(m.jdc.jdc_route_last_round, 6)
        self.assertEqual(self.saves, [])
        self.assertEqual(len(seen), 1, "复检帧画面不符就不要白扫第二次章")
        self.assertTrue(
            any("复检帧与第一帧画面不同" in line for line in captured.output)
        )


class ProgressPreciseSyncTest(StampGuardTestBase):

    def _patch_reads(self, values):
        m = self.module
        reads = []
        values = list(values)

        def fake_read(context, image=None):
            reads.append(image)
            index = min(len(reads) - 1, len(values) - 1)
            return values[index]

        self._patch("read_progress_round", fake_read)
        return reads

    def test_contradiction_rolls_back_to_n_minus_one(self):
        m = self.module
        m.jdc.jdc_route_last_round = 7
        reads = self._patch_reads([7, 7])

        with self.assertLogs(m.log, level="WARNING") as captured:
            changed = m.seed_last_round_from_progress(types.SimpleNamespace())

        self.assertTrue(changed, "已污染的 state=7 必须按 UI 进度回退")
        self.assertEqual(m.jdc.jdc_route_last_round, 6)
        self.assertEqual(self.saves, [1], "回退必须落盘")
        self.assertEqual(len(reads), 2, "向下回退前必须再读一次")
        self.assertTrue(
            any(
                "入口页进度 当前第7回合 与 last_round=7 矛盾，按 UI 进度回退为 6"
                in line
                for line in captured.output
            ),
            "必须留可复盘的 warn 原文"
        )
        self.assertTrue(
            any("回退" in item["detail"] for item in self.stages_diag),
            "回退要进 diag.stage"
        )

    def test_progress_above_state_still_raises(self):
        m = self.module
        m.jdc.jdc_route_last_round = 3
        self._patch_reads([7])

        changed = m.seed_last_round_from_progress(types.SimpleNamespace())

        self.assertTrue(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 6, "第7回合在打 ⇒ 前 6 回合已完成")
        self.assertEqual(self.saves, [1])

    def test_unreadable_progress_keeps_state(self):
        m = self.module
        m.jdc.jdc_route_last_round = 2
        self._patch_reads([None])

        changed = m.seed_last_round_from_progress(types.SimpleNamespace())

        self.assertFalse(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 2)
        self.assertEqual(self.saves, [])

    def test_two_reads_disagree_keeps_state(self):
        m = self.module
        m.jdc.jdc_route_last_round = 7
        self._patch_reads([7, 8])

        with self.assertLogs(m.log, level="WARNING") as captured:
            changed = m.seed_last_round_from_progress(types.SimpleNamespace())

        self.assertFalse(changed, "两次 OCR 读数不一致 ⇒ 不许回退")
        self.assertEqual(m.jdc.jdc_route_last_round, 7)
        self.assertEqual(self.saves, [])
        self.assertTrue(
            any("不一致" in line for line in captured.output)
        )

    def test_second_read_failed_keeps_state(self):
        m = self.module
        m.jdc.jdc_route_last_round = 7
        self._patch_reads([7, None])

        changed = m.seed_last_round_from_progress(types.SimpleNamespace())

        self.assertFalse(changed)
        self.assertEqual(m.jdc.jdc_route_last_round, 7)
        self.assertEqual(self.saves, [])

    def test_clamp_only_lowers_and_raise_only_raises(self):
        m = self.module
        m.jdc.jdc_route_last_round = 7

        self.assertFalse(
            m.clamp_last_round(9, "UI 进度「当前第10回合」"),
            "clamp 只负责回退，绝不向上"
        )
        self.assertEqual(m.jdc.jdc_route_last_round, 7)

        self.assertFalse(
            m.raise_last_round(5, "测试源"),
            "raise_last_round 仍然只向上"
        )
        self.assertEqual(m.jdc.jdc_route_last_round, 7)
        self.assertEqual(self.saves, [])


if __name__ == "__main__":
    unittest.main()
