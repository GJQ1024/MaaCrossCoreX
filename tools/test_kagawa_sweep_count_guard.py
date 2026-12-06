# -*- coding: utf-8 -*-
"""P-203 回归：次数没调到目标时，绝不许按弹窗默认值去扫（会白花入场券）。

背景（2026-11-25 21:50 实机，case .tmp/verify-kagawa/cases/kagawa/20261125-2149xx）：
runner 传「次数=1」，弹窗默认 8；_adjust_count 点「−」后次数气泡读不出 → 直接 break
返回旧读数 8，_set_sweep_count 又「按计划值记账」，于是日志写「本次设定 8 次」并真的
扫了 8 次，多花 7 张入场券。

本文件钉住的判据：
1) 目标没复核到 → 用确认按钮「入场券-N」（N == 目标×单价）独立核对；
2) 核对不上 → 压到最小 1 次逐轮扫（degraded），绝不按弹窗默认值扫；
3) 连 1 次都复核不到 → set=0，本轮按失败收尾（kagawa_sweep_ready 会拦下确认）。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import types
import unittest
from pathlib import Path

import numpy as np


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
AGENT_DIR = REPO_ROOT / "agent"
SRC_DIR = Path(os.environ.get("KAGAWA_COUNT_SRC", str(AGENT_DIR)))
MODULE_ALIAS = "kagawa_page_count_guard"


# ---------------------------------------------------------------- maa 桩

class _Stub:
    def __init__(self, name="stub"):
        object.__setattr__(self, "_name", name)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Stub(name)

    def __call__(self, *args, **kwargs):
        return _Stub("called")

    def __getitem__(self, key):
        return self


class _StubMeta(type):
    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Stub(name)


class AgentServerStub:
    @staticmethod
    def custom_action(*args, **kwargs):
        return lambda target: target

    @staticmethod
    def custom_recognition(*args, **kwargs):
        return lambda target: target


_MAA_KEYS = (
    "maa",
    "maa.custom_recognition",
    "maa.custom_action",
    "maa.context",
    "maa.tasker",
    "maa.resource",
    "maa.event",
    "maa.agent",
    "maa.agent.agent_server",
)


def _make_stub(name):
    return _StubMeta(name, (), {})


def install_maa_stub():
    saved = {key: sys.modules.get(key) for key in _MAA_KEYS}
    maa = types.ModuleType("maa")
    sys.modules["maa"] = maa
    for full, attr in (
        ("maa.custom_recognition", "CustomRecognition"),
        ("maa.custom_action", "CustomAction"),
        ("maa.context", "Context"),
        ("maa.tasker", "Tasker"),
        ("maa.resource", "Resource"),
        ("maa.event", "Event"),
        ("maa.agent", "agent"),
    ):
        module = types.ModuleType(full)
        setattr(module, attr, _make_stub(attr))
        sys.modules[full] = module
        parent, _, child = full.rpartition(".")
        setattr(sys.modules[parent], child, module)
    sys.modules["maa.agent.agent_server"] = types.SimpleNamespace(
        AgentServer=AgentServerStub)
    sys.modules["maa"].agent = sys.modules["maa.agent"]
    return saved


def restore_maa_stub(saved):
    for key, value in saved.items():
        if value is None:
            sys.modules.pop(key, None)
        else:
            sys.modules[key] = value


_MODULE = None


def kagawa_module():
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    sys.path.insert(0, str(SRC_DIR))
    saved = install_maa_stub()
    try:
        source = SRC_DIR / "kagawa_page.py"
        spec = importlib.util.spec_from_file_location(MODULE_ALIAS, source)
        module = importlib.util.module_from_spec(spec)
        sys.modules[MODULE_ALIAS] = module
        spec.loader.exec_module(module)
    finally:
        restore_maa_stub(saved)
        if str(SRC_DIR) in sys.path:
            sys.path.remove(str(SRC_DIR))
    _MODULE = module
    return module


# ---------------------------------------------------------------- 假设备

class Item:
    def __init__(self, text, box=(30, 30, 200, 40)):
        self.text = text
        self.box = box


class Reco:
    def __init__(self, all_results):
        self.all_results = list(all_results)
        self.best_result = all_results[0].box if all_results else None


class RecordingController:
    def __init__(self):
        self.presses = []

    def post_click(self, x, y, *args, **kwargs):
        return self

    def post_press_key(self, key):
        self.presses.append(key)
        return self

    def post_screencap(self):
        return self

    def get(self):
        return np.zeros((720, 1280, 3), dtype=np.uint8)

    def wait(self):
        return self


class FakeContext:
    """按识别节点名回放：KagawaSweepSettle 用结算页 ROI 的文字。"""

    def __init__(self, settle_texts=(), festival_texts=(), activity_texts=(),
                 controller=None):
        self.settle_texts = list(settle_texts)
        self.festival_texts = list(festival_texts)
        self.activity_texts = list(activity_texts)
        self.tasker = types.SimpleNamespace(
            controller=controller or RecordingController())
        self.queries = []

    def run_recognition(self, name, image, pipeline_override=None):
        self.queries.append(name)
        if name.startswith("KagawaSweepSettle"):
            return Reco([Item(text) for text in self.settle_texts])
        if name == "KagawaFestivalPage":
            return Reco([Item(text) for text in self.festival_texts])
        if name == "KagawaActivityPage":
            return Reco([Item(text) for text in self.activity_texts])
        return Reco([])


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)



# ---------------------------------------------------------------- 用例

BASE_INFO = {"cur": 8, "now": 8, "after": 0, "top": 8, "cost": 8}   # 弹窗默认 8 次、单价 1


class SweepCountGuardTest(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        self.module._SWEEP.clear()
        self.module._SWEEP.update({"want": 1, "until_empty": False, "target": "2",
                                   "set": 0, "max": 0, "now": None, "per": 0,
                                   "left": None, "degraded": False, "done": 0,
                                   "rounds": 0, "reason": None, "stop": None,
                                   "degrade": None})
        self.clock = types.SimpleNamespace(now=1000.0, sleeps=[])
        self.clock.monotonic = lambda: self.clock.now
        time_backup = self.module.time
        self.module.time = self.clock
        backups = {name: getattr(self.module, name, None)
                   for name in ("_read_sweep_checked", "_adjust_count", "_force_one",
                                "_shot", "_label_value", "_read_button_cost", "_sweep_click")}
        self.backups = backups
        self.module._shot = lambda context: None
        self.module._sweep_click = lambda *a, **k: None
        self.module._label_value = lambda context, image, keyword, name: 8

        def restore():
            self.module.time = time_backup
            for name, value in self.backups.items():
                if value is not None:
                    setattr(self.module, name, value)
            self.module._SWEEP.clear()

        self.addCleanup(restore)

    def run_count(self, cur=8, final=8, confirm_cost=8, force=(True, "入场券-1"), info=None):
        info = dict(BASE_INFO, cur=cur, **(info or {}))
        self.module._read_sweep_checked = lambda context: dict(info)
        self.module._adjust_count = lambda context, goal, cur_: final
        self.module._read_button_cost = lambda context, image: (confirm_cost, (0, 0, 1, 1))
        self.module._force_one = lambda *a, **kw: force
        self.module._set_sweep_count(None, self.module._SWEEP.get("want"),
                                     bool(self.module._SWEEP.get("until_empty")))
        return dict(self.module._SWEEP)

    def test_goal_reached_keeps_the_goal(self):
        state = self.run_count(final=1)
        self.assertEqual(1, state["set"])
        self.assertFalse(state["degraded"])

    def test_stale_reading_degrades_to_one_instead_of_dialog_default(self):
        """目标 1、弹窗默认 8、调完读不出 → 必须是 1 次（降级），不是 8 次。"""
        state = self.run_count(final=8, confirm_cost=8)
        self.assertEqual(1, state["set"], "不许按弹窗默认值扫")
        self.assertTrue(state["degraded"])
        self.assertIn("压到最小 1 次", str(state["degrade"]))

    def test_cost_label_confirms_goal_when_bubble_unreadable(self):
        """气泡读不出但按钮显示「入场券-10」、目标 5 次单价 2 → 认账，不降级。"""
        self.module._SWEEP["want"] = 5
        state = self.run_count(cur=4, final=None, confirm_cost=10,
                               info={"cost": 8, "top": 20})
        self.assertEqual(5, state["set"])
        self.assertFalse(state["degraded"])

    def test_unconfirmed_minimum_refuses_to_sweep(self):
        """连 1 次都复核不到 → set=0（收尾按失败），绝不扫弹窗默认值。"""
        state = self.run_count(final=8, confirm_cost=8, force=(False, "读不到"))
        self.assertEqual(0, state["set"])
        self.assertIn("没调到目标", str(state["reason"]))

    def test_until_empty_still_uses_the_limit(self):
        self.module._SWEEP["until_empty"] = True
        state = self.run_count(cur=8, final=8, confirm_cost=8)
        self.assertEqual(8, state["set"])
        self.assertFalse(state["degraded"])


class ForceOneSliderTest(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        sleep_backup = self.module.time.sleep
        self.module.time.sleep = lambda *_: None
        self.swipes = []
        self.clicks = []
        controller = types.SimpleNamespace(
            post_click=lambda x, y, *a, **kw: self.clicks.append((x, y)) or types.SimpleNamespace(wait=lambda: None),
            post_swipe=lambda *a: self.swipes.append(a) or types.SimpleNamespace(wait=lambda: None),
        )
        self.context = types.SimpleNamespace(tasker=types.SimpleNamespace(controller=controller))
        backups = {name: getattr(self.module, name, None)
                   for name in ("_read_count_evidence", "_cost_label_confirms",
                                "_shot", "_sweep_click", "_read_count", "_read_cost_label")}
        self.module._sweep_click = lambda context, point, wait=0.35: self.clicks.append(point)
        self.module._cost_label_confirms = lambda *a, **kw: False

        def restore():
            self.module.time.sleep = sleep_backup
            for name, val in backups.items():
                if val is not None:
                    setattr(self.module, name, val)

        self.addCleanup(restore)

    def run_evidence(self, sequence):
        reads = iter(sequence)
        self.module._read_count_evidence = lambda *a, **kw: next(reads, (None, "none", "无读数"))
        self.module._shot = lambda *_: object()
        return self.module._force_one(self.context, per=2)

    def test_left_endpoint_click_confirms_one_first(self):
        """P-284 Step 1：先点滑轨左端有效区 (306, 560) 避开死区，直接吸附归 1。"""
        result = self.run_evidence([(19, "bubble", "次数气泡 OCR=19"),
                                   (1, "bubble", "次数气泡 OCR=1")])
        self.assertTrue(result[0], result)
        self.assertEqual([(306, 560)], self.clicks)
        self.assertEqual([], self.swipes)

    def test_missed_click_falls_back_to_two_stage_left_swipes(self):
        """P-284 Step 2：左端点击未确认时，依次从中段 (365,560) 和右端 (485,560) 左拉至 (265,560)。"""
        result = self.run_evidence([(19, "bubble", "次数气泡 OCR=19"),
                                   (19, "bubble", "次数气泡 OCR=19"),
                                   (16, "bubble", "次数气泡 OCR=16"),
                                   (1, "bubble", "次数气泡 OCR=1")])
        self.assertTrue(result[0], result)
        self.assertEqual([(306, 560)], self.clicks)
        self.assertEqual([(365, 560, 265, 560, 500),
                          (485, 560, 265, 560, 500)], self.swipes)

    def test_slider_remaining_two_gets_minus_tap_to_one(self):
        """P-284 Step 3：两段左拉后仍剩 2 次，走减号微调（上限 5 次）精确归 1。"""
        result = self.run_evidence([(30, "bubble", "次数气泡 OCR=30"),
                                   (2, "bubble", "次数气泡 OCR=2"),
                                   (2, "bubble", "次数气泡 OCR=2"),
                                   (2, "bubble", "次数气泡 OCR=2"),
                                   (1, "bubble", "次数气泡 OCR=1")])
        self.assertTrue(result[0], result)
        self.assertEqual(2, len(self.swipes))
        self.assertEqual([(306, 560), (252, 560)], self.clicks)

    def test_known_unit_cost_confirms_one_even_when_bubble_misreads(self):
        """P-284：当 per=2 且按钮「入场券-2」已确认 1 次时，哪怕气泡误读也不漏判。"""
        self.module._cost_label_confirms = lambda context, goal, per, image=None: (goal == 1 and per == 2)
        self.module._read_cost_label = lambda *a, **kw: (2, "入场券-2")
        result = self.run_evidence([(7, "bubble", "次数气泡 OCR=7")])
        self.assertTrue(result[0], result)
        self.assertEqual([], self.clicks)
        self.assertEqual([], self.swipes)

    def test_known_unit_cost_confirms_one_without_bubble(self):
        module = self.module
        module._read_count = lambda *a, **kw: None
        module._read_cost_label = lambda *a, **kw: (2, "入场券-2")
        value, channel, _ = module._read_count_evidence(self.context, object(), per=2)
        self.assertEqual((1, "cost_label_1"), (value, channel))
        value, channel, _ = module._read_count_evidence(self.context, object(), per=None)
        self.assertEqual((None, "cost_label_gt1"), (value, channel))

    def test_no_reliable_evidence_fails_closed(self):
        result = self.run_evidence([(19, "bubble", "次数气泡 OCR=19")] +
                                   [(None, "none", "无读数")] * 10)
        self.assertFalse(result[0])
        self.assertEqual([(365, 560, 265, 560, 500),
                          (485, 560, 265, 560, 500)], self.swipes)
        self.assertEqual([self.module.SWEEP_SLIDER_LEFT] + [self.module.SWEEP_MINUS] * 5,
                         self.clicks)


class AdjustCountRetryTest(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        self.clicks = []
        backups = {name: getattr(self.module, name, None)
                   for name in ("_sweep_click", "_shot", "_read_count",
                                "_read_cost_label", "_force_one")}
        self.module._sweep_click = lambda context, point, wait=0.35: self.clicks.append(point)
        self.module._shot = lambda *a, **kw: object()
        self.module._read_cost_label = lambda *a, **kw: (None, "")

        def restore():
            for name, val in backups.items():
                if val is not None:
                    setattr(self.module, name, val)

        self.addCleanup(restore)

    def test_two_ocr_misses_retry_and_continue(self):
        reads = iter([None, None, 3, 4])
        self.module._read_count = lambda *a, **kw: next(reads, None)
        self.assertEqual(4, self.module._adjust_count(None, 4, 2))
        self.assertEqual(4, len(self.clicks))

    def test_three_consecutive_ocr_misses_stop(self):
        reads = iter([None, None, None])
        self.module._read_count = lambda *a, **kw: next(reads, None)
        self.assertEqual(2, self.module._adjust_count(None, 4, 2))
        self.assertEqual(3, len(self.clicks))

    def test_fast_reset_path_when_decreasing_by_at_least_four(self):
        """cur=30 -> goal=6 (cur - goal = 24 >= 4)：先 _force_one 归 1，再点 5 次加号到位。"""
        force_calls = []
        self.module._force_one = lambda context, per=None: (force_calls.append(per) or (True, "确认按钮「入场券-2」"))
        costs = iter([(4, "入场券-4"), (6, "入场券-6"), (8, "入场券-8"),
                      (10, "入场券-10"), (12, "入场券-12")])
        self.module._read_cost_label = lambda *a, **kw: next(costs, (12, "入场券-12"))
        self.module._read_count = lambda *a, **kw: 7  # 即使气泡全程乱飘也不影响按钮折算
        self.assertEqual(6, self.module._adjust_count(None, 6, 30, per=2))
        self.assertEqual([2], force_calls)
        self.assertEqual([self.module.SWEEP_PLUS] * 5, self.clicks)


class SweepFinishLogTest(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        self.module._close_settlement = lambda *a, **kw: True
        self.module._SWEEP.update({"until_empty": False, "degraded": False, "stop": None})
        self.capture = LogCapture()
        self.logger = self.module.log
        previous_level = self.logger.level
        self.logger.setLevel(logging.INFO)
        self.logger.addHandler(self.capture)
        self.addCleanup(self.logger.removeHandler, self.capture)
        self.addCleanup(self.logger.setLevel, previous_level)

    def finish(self, done, want):
        self.module._SWEEP.update({"done": done, "want": want})
        self.assertTrue(self.module.KagawaSweepFinish().run(None, types.SimpleNamespace()))
        return " ".join(record.getMessage() for record in self.capture.records)

    def test_exact_target_reports_complete(self):
        logs = self.finish(6, 6)
        self.assertIn("按目标次数完成", logs)
        self.assertNotIn("未达目标", logs)

    def test_short_target_reports_actual_count(self):
        logs = self.finish(5, 6)
        self.assertIn("实扫 5/6 次", logs)
        self.assertNotIn("按目标次数完成", logs)

    def test_oversweep_reports_warning(self):
        logs = self.finish(7, 6)
        self.assertIn("超扫告警", logs)


class SweepCountRegressionTest(unittest.TestCase):
    def test_want_thirty_adjusted_twenty_nine_then_unread_never_keeps_twenty_nine(self):
        module = kagawa_module()
        module._SWEEP.clear()
        module._SWEEP.update({"want":30,"until_empty":False,"target":"2","set":0,"per":1,
                              "done":0,"rounds":0,"degraded":False,"stop":None})
        module._read_sweep_checked = lambda *a, **kw: {"cur":30,"now":30,"after":0,"top":30,"cost":30}
        module._adjust_count = lambda *a, **kw: 29
        module._shot = lambda *a, **kw: None
        module._label_value = lambda *a, **kw: 30
        module._read_button_cost = lambda *a, **kw: (29, None)
        module._force_one = lambda *a, **kw: (True,"bubble OCR=1")
        module._read_count_evidence = lambda *a, **kw: (1,"bubble","OCR=1")
        module._sweep_click = lambda *a, **kw: None
        original_diag = (module.diag.notify, module.diag.stage)
        self.addCleanup(setattr, module.diag, "notify", original_diag[0])
        self.addCleanup(setattr, module.diag, "stage", original_diag[1])
        module.diag.notify = lambda *a, **kw: None
        module.diag.stage = lambda *a, **kw: None
        module._set_sweep_count(None,30,False)
        self.assertEqual(1,module._SWEEP["set"])
        self.assertTrue(module._SWEEP["degraded"])

if __name__ == "__main__":
    unittest.main()
