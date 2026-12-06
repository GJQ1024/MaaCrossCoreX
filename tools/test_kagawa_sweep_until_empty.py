# -*- coding: utf-8 -*-
"""P-235 回归：用完票模式（until_empty 且 次数=0）沿用面板默认次数，绝不许点 +/−。

背景（2026-11-28 21:25 实机，dist/B/logs/agent-20261128.log）：
用户在实例里勾了「香川大典_扫荡用完票」，扫荡链跑起来了，却每轮只扫 1 次、每轮重开弹窗：
  「扫荡：第 N 次读数未通过核对（次数=None …）：次数读不出」
  「扫荡：…不猜次数，改为每轮只扫 1 次、每轮重开弹窗确认（…连点 12 次「−」后仍未复核到次数=1…）」
真帧 dist/B/screenshots/2026-11-28/香川大典/212531-074.png 显示：扫荡面板默认就是全部
（次数气泡=5、现在 10 / 扫荡后 0、入场券-10、单价 2 = 5×2）。也就是说用完票模式本来就
不需要调次数，点「−」反而把「全部」压成 1 次，白跑轮次、每轮重开弹窗。

本文件钉住的判据（规格 = P-235）：
1) until_empty 且 次数=0：一次都不点 +/−，不调 _adjust_count，不调 _degrade_to_one/_force_one；
2) 面板读数核对通过（现在==顶部券数 且 扫荡后==0 且 N==现在 或 N==现在×单价）→ 记面板次数；
3) 读数核对不出来 → 仍不点 −，打一次 warning + 留一帧证据，按「面板默认就是全部」继续；
4) 显式 次数=N>0 → 仍走老的调次数路径（回归保护）；
5) 续轮：券数 < 单价 或 N > 券数 → 停，否则继续；30 轮硬上限保留；
6) 收尾「实际扫荡 %d 次」按每轮面板次数累加。

红/绿对照：KAGAWA_UNTIL_EMPTY_SRC 可指向改前备份目录（里面放改前的 kagawa_page.py），
默认指向工作树 agent/。改前跑 = 红，改完跑 = 绿。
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
SRC_DIR = Path(os.environ.get("KAGAWA_UNTIL_EMPTY_SRC", str(AGENT_DIR)))
SOURCE_NAME = "kagawa_page.py"
MODULE_ALIAS = "kagawa_page_p235"


# ---------------------------------------------------------------- maa 桩

class _Stub:
    """万能桩：取属性、调用、下标都返回自身，用来顶替 MaaFW 的注册装饰器。"""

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

    def __repr__(self):
        return "<Stub %s>" % self._name


class _StubMeta(type):
    def __getattr__(cls, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Stub(name)


def _make_stub(name):
    return _StubMeta(name, (), {})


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


class AgentServerStub:
    @staticmethod
    def custom_action(*args, **kwargs):
        return lambda target: target

    @staticmethod
    def custom_recognition(*args, **kwargs):
        return lambda target: target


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
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    saved = install_maa_stub()
    try:
        spec = importlib.util.spec_from_file_location(MODULE_ALIAS,
                                                      str(SRC_DIR / SOURCE_NAME))
        module = importlib.util.module_from_spec(spec)
        sys.modules[MODULE_ALIAS] = module
        spec.loader.exec_module(module)
    finally:
        restore_maa_stub(saved)
        if str(AGENT_DIR) in sys.path:
            sys.path.remove(str(AGENT_DIR))
    _MODULE = module
    return module


# ---------------------------------------------------------------- 假设备

class Reco:
    def __init__(self, all_results=()):
        self.all_results = list(all_results)
        self.best_result = None


class FakeController:
    def __init__(self):
        self.clicks = []
        self.presses = []

    def post_click(self, x, y, *args, **kwargs):
        self.clicks.append((x, y))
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
    def __init__(self):
        self.tasker = types.SimpleNamespace(controller=FakeController())
        self.stopped = False

    def override_pipeline(self, mapping):
        return True

    def post_stop(self):
        self.stopped = True


class FakeDiag:
    def __init__(self):
        self.notifies = []
        self.stages = []

    def notify(self, message, level="warn"):
        self.notifies.append({"message": message, "level": level})

    def stage(self, name, detail="", result="enter"):
        self.stages.append({"name": name, "detail": detail, "result": result})


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def texts(self, level=None):
        return [r.getMessage() for r in self.records
                if level is None or r.levelno >= level]


class RunArg:
    """CustomAction.RunArg 最小替身。"""

    def __init__(self, param=""):
        self.custom_action_param = param


class AnalyzeArg:
    def __init__(self):
        self.image = None
        self.box = (0, 0, 1, 1)


PANEL_ALL = {"bubble": 5, "now": 10, "after": 0, "hud": 10, "top": 10,
             "cost": 10, "text": "入场券 -10 开始战斗", "per": 0, "set": 5,
             "left": 0}


# ---------------------------------------------------------------- 用例基类

class SweepBase(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        self.module._SWEEP.clear()
        self.module._SWEEP.update({"want": 0, "until_empty": True, "target": "2",
                                   "set": 0, "max": 0, "now": None, "per": 0,
                                   "left": None, "degraded": False, "done": 0,
                                   "rounds": 0, "reason": None, "stop": None,
                                   "degrade": None, "panel_default": False,
                                   "panel_warned": False, "cost": 0})
        self.context = FakeContext()
        self.diag = FakeDiag()
        self.handler = LogCapture()
        self.module.log.addHandler(self.handler)
        old_level = self.module.log.level
        self.module.log.setLevel(logging.DEBUG)
        self.clicks = []
        self.frames = []
        self.degrade_calls = []
        self.adjust_calls = []
        self.backups = {name: getattr(self.module, name, None) for name in (
            "_shot", "_sweep_click", "_save_frame", "_read_count", "_label_value",
            "_read_top_tickets", "_button_cost", "_adjust_count", "_force_one",
            "_degrade_to_one", "_read_sweep_checked", "_close_settlement", "diag")}
        self.module.diag = self.diag
        self.module._shot = lambda context: np.zeros((720, 1280, 3), dtype=np.uint8)
        self.module._sweep_click = lambda context, point, wait=0.35: self.clicks.append(point)
        self.module._save_frame = lambda context, label, image=None: self.frames.append(label)
        self.module._adjust_count = lambda *a, **k: self.adjust_calls.append(a) or a[-1]
        self.module._force_one = lambda *a, **k: self.degrade_calls.append("force_one") or (True, "x")
        self.module._degrade_to_one = lambda *a, **k: self.degrade_calls.append("degrade") or 1
        self.module._close_settlement = lambda context: True
        self.set_panel(PANEL_ALL)
        self.addCleanup(self._restore, old_level)

    def _restore(self, old_level):
        for name, value in self.backups.items():
            if value is not None:
                setattr(self.module, name, value)
        self.module.log.removeHandler(self.handler)
        self.module.log.setLevel(old_level)
        self.module._SWEEP.clear()

    def set_panel(self, info, bubble="keep"):
        """注入面板读数桩：info 里 None 表示读不出。"""
        def read_count(context, image):
            return info["bubble"]

        def label_value(context, image, keyword, name):
            return info["now"] if keyword == "现在" else info["after"]

        def top_tickets(context, image):
            return info["hud"]

        def button_cost(context, image):
            return info["cost"], info["text"], (0, 0, 1, 1)

        self.module._read_count = read_count
        self.module._label_value = label_value
        self.module._read_top_tickets = top_tickets
        self.module._button_cost = button_cost

    def set_count(self, want=0, until_empty=True):
        self.module._set_sweep_count(self.context, want, until_empty)
        return dict(self.module._SWEEP)

    def more(self):
        return self.module.KagawaSweepMore().analyze(self.context, AnalyzeArg())


# ---------------------------------------------------------------- a) 不降级

class NoDegradeTest(SweepBase):
    """a) until_empty 模式下 _degrade_to_one / _force_one 一次都没被调用。"""

    def test_readable_panel_never_degrades(self):
        state = self.set_count()
        self.assertEqual([], self.degrade_calls, "用完票模式不许走降级（点 − 压到 1 次）")
        self.assertFalse(state["degraded"])

    def test_unreadable_panel_never_degrades(self):
        self.set_panel({"bubble": None, "now": None, "after": None, "hud": None,
                        "top": None, "cost": None, "text": "入场券", "per": 0,
                        "set": None, "left": None})
        state = self.set_count()
        self.assertEqual([], self.degrade_calls, "读不出也不许点 − 降级")
        self.assertFalse(state["degraded"])


# ---------------------------------------------------------------- b) 不点 +/−

class NoClickTest(SweepBase):
    """b) until_empty 模式下没有任何 +/− 点击，也不调 _adjust_count。"""

    def test_no_clicks_and_no_adjust(self):
        self.set_count()
        self.assertEqual([], self.clicks, "用完票模式不许点 +/−：%r" % (self.clicks,))
        self.assertEqual([], self.adjust_calls, "用完票模式不许调 _adjust_count")
        self.assertEqual([], self.context.tasker.controller.clicks)

    def test_no_clicks_when_panel_unreadable(self):
        self.set_panel({"bubble": None, "now": None, "after": None, "hud": None,
                        "top": None, "cost": None, "text": "入场券 -10", "per": 0,
                        "set": None, "left": None})
        self.set_count()
        self.assertEqual([], self.clicks, "读不出更不许点 −")


# ---------------------------------------------------------------- c) 校验通过

class PanelAllVerifiedTest(SweepBase):
    """c) 现在=10 / 扫荡后=0 / 入场券-10 / 顶部=10 → 校验通过，记面板次数。"""

    def test_sets_panel_count(self):
        state = self.set_count()
        self.assertTrue(state["panel_default"])
        self.assertIn(state["set"], (5, None), "面板次数应为 5（或推不出记 None）")
        if state["set"] is None:
            self.assertTrue(state.get("confirmed"), "推不出次数也必须 confirmed=True")
        self.assertEqual(2, state["per"], "单价 = 10 张 / 5 次 = 2")
        self.assertEqual(0, state["left"], "本轮后应剩 0 张")
        self.assertIn("不调次数", "".join(self.handler.texts()))
        self.assertTrue(any("沿用面板默认次数" in t for t in self.handler.texts()),
                        "必须有一行「沿用面板默认次数」的日志")
        self.assertTrue(any(s["result"] == "enter" for s in self.diag.stages),
                        "校验通过要留一条 result=enter 的阶段记录")

    def test_count_from_cost_when_bubble_unreadable(self):
        """气泡读不出、单价已知 → 面板次数 = N / 单价。"""
        self.module._SWEEP["per"] = 2
        self.set_panel(dict(PANEL_ALL, bubble=None))
        state = self.set_count()
        self.assertTrue(state["panel_default"])
        self.assertEqual(5, state["set"])
        self.assertEqual(0, state["left"])

    def test_not_all_panel_is_not_recorded_as_all(self):
        """扫荡后 != 0 → 不能记成「全部」通过（但仍不点 −）。"""
        self.set_panel(dict(PANEL_ALL, now=10, after=8, cost=2))
        state = self.set_count()
        self.assertEqual([], self.clicks)
        self.assertEqual([], self.degrade_calls)
        self.assertTrue(state["panel_default"], "按面板默认继续")
        self.assertEqual(8, state["left"], "本轮后只剩 8 张")


# ---------------------------------------------------------------- d) 读不出

class UnreadablePanelTest(SweepBase):
    """d) 面板全读不出 → 仍不调次数、仍允许继续、warning 只打一次。"""

    UNREADABLE = {"bubble": None, "now": None, "after": None, "hud": None,
                  "top": None, "cost": None, "text": "入场券", "per": 0,
                  "set": None, "left": None}

    def test_continues_with_single_warning(self):
        self.set_panel(dict(self.UNREADABLE))
        state = self.set_count()
        self.assertTrue(state["panel_default"], "读不出也要按面板默认继续")
        self.assertEqual([], self.clicks)
        self.assertEqual([], self.degrade_calls)
        self.assertEqual(1, len(self.frames), "必须留一帧证据")
        warnings = [t for t in self.handler.texts(logging.WARNING) if "用完票" in t]
        self.assertEqual(1, len(warnings), "warning 只许打一次：%r" % (warnings,))

        # 第二轮（同一任务内再开弹窗）不许重复刷同一条 warning
        self.set_count()
        warnings = [t for t in self.handler.texts(logging.WARNING) if "用完票" in t]
        self.assertEqual(1, len(warnings), "同一任务里 warning 只打一次")

    def test_no_ticket_anchor_refuses(self):
        """连「入场券」字样都读不到 → 不许点确认（不猜），留可读原因。"""
        self.set_panel(dict(self.UNREADABLE, text=""))
        state = self.set_count()
        self.assertEqual(0, state["set"])
        self.assertFalse(state["panel_default"])
        self.assertIn("入场券", str(state["reason"]))
        self.assertTrue(state["reason"], "停下必须留可读原因")


# ---------------------------------------------------------------- e) 显式 N>0

class ExplicitCountRegressionTest(SweepBase):
    """e) 显式 次数=3 → 仍走调次数路径（回归保护）。"""

    def test_explicit_count_still_adjusts(self):
        self.module._read_sweep_checked = lambda context: {
            "cur": 1, "now": 10, "after": 8, "top": 10, "cost": 2}
        self.module._adjust_count = lambda context, goal, cur: (
            self.adjust_calls.append((goal, cur)) or goal)
        state = self.set_count(want=3, until_empty=False)
        self.assertEqual([(3, 1)], self.adjust_calls, "显式次数必须走 _adjust_count")
        self.assertEqual(3, state["set"])
        self.assertFalse(state["degraded"])
        self.assertFalse(state["panel_default"])


# ---------------------------------------------------------------- f) 续轮

class ContinueTest(SweepBase):
    """f) 续轮停止：券数 1 < 单价 2 → 停；券数 8 → 继续。"""

    def _state(self, tickets, per=2, cost=6, left=None):
        self.module._SWEEP.update({"panel_default": True, "set": 3, "per": per,
                                   "cost": cost, "left": left, "rounds": 1})
        self.module._read_top_tickets = lambda context, image: tickets

    def test_stops_when_tickets_below_unit_price(self):
        self._state(1)
        self.assertIsNone(self.more())
        self.assertIn("1", self.module._SWEEP["stop"])
        self.assertIn(str(2), self.module._SWEEP["stop"])
        self.assertIn("用完票", self.module._SWEEP["stop"])
        self.assertTrue(any("用完票" in t for t in self.handler.texts()),
                        "停下必须有一条可读原因")

    def test_stops_when_cost_above_tickets(self):
        self._state(8, cost=10)
        self.assertIsNone(self.more(), "N=10 > 券数 8 → 停")

    def test_continues_when_tickets_enough(self):
        self._state(8, cost=6)
        self.assertIsNotNone(self.more(), "券数 8 ≥ 单价 2 且 ≥ 一单 6 → 继续")
        self.assertIn("面板默认", "".join(self.handler.texts()))

    def test_stops_when_tickets_unreadable_but_left_predicted_zero(self):
        self._state(None, per=2, cost=10, left=0)
        self.assertIsNone(self.more(), "读不到券数时用上一轮预计剩余 0 判停")


# ---------------------------------------------------------------- g) 记账

class FinishAccountingTest(SweepBase):
    """g) 2 轮各 5 次 → 「实际扫荡 10 次」。"""

    def test_two_rounds_of_panel_default(self):
        self.set_count()
        self.assertEqual(5, self.module._SWEEP["set"])
        round_ok = self.module.KagawaSweepRoundOk()
        self.assertTrue(round_ok.run(self.context, RunArg()))
        self.assertTrue(round_ok.run(self.context, RunArg()))
        self.assertEqual(10, self.module._SWEEP["done"])
        self.assertEqual(2, self.module._SWEEP["rounds"])
        self.assertTrue(any("面板默认" in t and "不调次数" in t
                            for t in self.handler.texts()),
                        "每轮日志要写清「面板默认 m 次（不调次数）」")
        self.assertTrue(self.module.KagawaSweepFinish().run(self.context, RunArg()))
        self.assertTrue(any("实际扫荡 10 次" in t for t in self.handler.texts()),
                        "收尾必须报实际累计次数：%r" % (self.handler.texts(),))

    def test_zero_rounds_due_to_short_tickets_is_skip_not_fail(self):
        """P-272：进扫荡时券就不够一单 → 0 次按跳过收尾，不许把整条任务判失败。"""
        self.module._SWEEP.update({"panel_default": False, "set": 0, "done": 0,
                                   "stop": "用完票：入场券 1 张 < 一次扫荡 2 张，停止（不点确认）"})
        self.assertTrue(self.module.KagawaSweepFinish().run(self.context, RunArg()))
        self.assertFalse(self.context.stopped, "券不足一单不许 post_stop")
        self.assertTrue(any("按跳过收尾" in t for t in self.handler.texts()),
                        "必须留一条「按跳过收尾」的日志")
        self.assertTrue(any(s["name"] == "香川大典·扫荡跳过" for s in self.diag.stages),
                        "必须留一条跳过阶段记录")

    def test_zero_rounds_without_ticket_short_still_fails(self):
        """回归保护：0 次且原因不是券不足，仍按失败收尾（不许静默成功）。"""
        self.module._SWEEP.update({"panel_default": False, "set": 0, "done": 0,
                                   "stop": None, "reason": "一次都没扫成"})
        self.module._close_settlement = lambda context: True
        failed = []
        self.module._fail = lambda context, reason: failed.append(reason)
        self.assertFalse(self.module.KagawaSweepFinish().run(self.context, RunArg()))
        self.assertEqual(["一次都没扫成"], failed, "非券不足的 0 次必须走失败收尾")

    def test_unknown_count_still_counted_once(self):
        """次数推不出（set=None）时按 1 次记账，并明写「次数未读出」。"""
        self.module._SWEEP.update({"panel_default": True, "set": None, "per": 0,
                                   "cost": 0, "degraded": False})
        self.assertTrue(self.module.KagawaSweepRoundOk().run(self.context, RunArg()))
        self.assertEqual(1, self.module._SWEEP["done"])
        self.assertTrue(any("次数未读出" in t for t in self.handler.texts()))


# ---------------------------------------------------------------- h) 轮数上限

class MaxRoundsTest(SweepBase):
    """h) 30 轮硬上限保留。"""

    def test_cap(self):
        self.module._SWEEP.update({"panel_default": True, "set": 5, "per": 2,
                                   "cost": 10, "rounds": 30})
        self.module._read_top_tickets = lambda context, image: 100
        self.assertIsNone(self.more())
        self.assertIn("30", self.module._SWEEP["stop"])


# ---------------------------------------------------------------- i) ready 闸

class ReadyTest(SweepBase):
    """i) 面板默认路径推不出次数（set=None）时，ready 也不许拦下确认。"""

    def test_ready_allows_panel_default_without_count(self):
        self.module._SWEEP.update({"panel_default": True, "set": None})
        self.assertIsNotNone(self.module.KagawaSweepReady().analyze(
            self.context, AnalyzeArg()))
        self.module._SWEEP.update({"panel_default": False, "set": 0})
        self.assertIsNone(self.module.KagawaSweepReady().analyze(
            self.context, AnalyzeArg()), "没设次数又不许沿用面板时必须拦住")


# ------------------------------------------------ i2) P-272 券不足一单要停

class TicketShortOfOneSweepTest(SweepBase):
    """P-272：面板读得出「券 1 张 < 一次扫荡 2 张」时，绝不许点确认。

    真机 2026-12-01 00:57（dist/B/logs/task_runs/20261201_005612_001）第 2 轮面板是
    「现在 入场券 1 / 扫荡后 -1 / 入场券-2 开始战斗」，旧逻辑按面板默认放行 → 点了不可
    负担的开始战斗 → 游戏甩回兑换站点 → 扫荡确认 20s 超时 → 整个香川任务 task_fail。
    """

    SHORT = {"bubble": None, "now": 1, "after": -1, "hud": 1, "top": 1,
             "cost": 2, "text": "入场券 -2 开始战斗", "per": 2, "set": None,
             "left": -1}

    def test_short_of_one_sweep_stops_without_confirm(self):
        self.set_panel(dict(self.SHORT))
        state = self.set_count()
        self.assertEqual(0, state["set"], "券不足一单时必须把次数摁回 0")
        self.assertFalse(state["panel_default"], "不许再走「面板默认就是全部」")
        self.assertIn("入场券", str(state["stop"]))
        self.assertIn("1", str(state["stop"]))
        self.assertIn("2", str(state["stop"]))
        self.assertEqual([], self.clicks, "券不足一单绝不许点任何按钮：%r" % (self.clicks,))
        self.assertEqual([], self.adjust_calls, "也不许去调次数")
        self.assertTrue(any("入场券" in t for t in self.handler.texts()),
                        "停下必须留一条可读日志")
        self.assertTrue(any(s["result"] == "skip" for s in self.diag.stages),
                        "必须留一条 result=skip 的阶段记录：%r" % (self.diag.stages,))

    def test_ready_gate_blocks_confirm(self):
        self.set_panel(dict(self.SHORT))
        self.set_count()
        self.assertIsNone(self.module.KagawaSweepReady().analyze(
            self.context, AnalyzeArg()),
            "券不足一单时 ready 闸必须拦住确认，交给 扫荡收尾")

    def test_exact_one_sweep_still_proceeds(self):
        """券正好够一单（现在 2 / 扫荡后 0 / 入场券-2）→ 守卫不许误伤。"""
        self.set_panel(dict(PANEL_ALL, now=2, after=0, hud=2, top=2, cost=2))
        state = self.set_count()
        self.assertTrue(state["panel_default"])
        self.assertEqual(0, state["left"])
        self.assertIsNotNone(self.module.KagawaSweepReady().analyze(
            self.context, AnalyzeArg()))

    def test_cost_unreadable_does_not_trigger(self):
        """读不到一次消耗时无从判断（沿用原有路径），不许凭「现在」瞎停。"""
        self.set_panel(dict(PANEL_ALL, cost=None))
        state = self.set_count()
        self.assertNotIn("不足", str(state["stop"] or ""))


# ---------------------------------------------------------------- j) 纯函数

class StopReasonTest(unittest.TestCase):
    """j) 续轮停止判据的纯函数层。"""

    def test_stop_reasons(self):
        module = kagawa_module()
        self.assertIsNotNone(module._sweep_until_empty_stop(0, 2, 10))
        self.assertIn("用完", str(module._sweep_until_empty_stop(0, 2, 10)))
        self.assertIsNotNone(module._sweep_until_empty_stop(1, 2, 2))
        self.assertIsNone(module._sweep_until_empty_stop(8, 2, 6))
        self.assertIsNone(module._sweep_until_empty_stop(None, 2, 6),
                          "券数读不出时不由纯函数判停（由调用方用预计剩余兜底）")


if __name__ == "__main__":
    unittest.main()
