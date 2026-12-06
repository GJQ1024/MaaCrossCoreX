# -*- coding: utf-8 -*-
"""P-183 离线回归：香川大典扫荡收尾必须先处理系统级「确认退出？」弹窗。

背景（已定位，读码结论）：香川链不走通用遮罩，_page_layer 把主界面/转场归成
unknown，于是 kagawa_sweep_blocked 会按返回键（post_press_key 4），正好按出系统级
「确认退出？」；此后三个返回模板全不中、自环耗尽 —— 任务卡死且不报错。

本文件的判据（lead 已定）：
1) kagawa_sweep_blocked 的 dismiss 分支：按 BACK 前先探一次 exit_confirm；命中就调
   ui_mask 的通用关遮罩（点账本里的取消点，本模块不写坐标），关掉即结束、不再按
   BACK；读不到/关不掉 → 留帧 + 记错误 + 本轮返回 False。
2) _close_settlement 的「按一次 → 轮询」循环里，每次按 BACK 前同样先探 exit_confirm；
   命中先把弹窗关掉再继续轮询（不连按）；关不掉 → 留帧 + 返回 False，不循环。
3) 未命中时行为不变：正常按一次 BACK。

断言全部落在「调用序列」这种可观测事实上（probe / close / press / frame 的先后与
次数），不看返回值代替过程；另有一条源码级断言守住「本模块不写取消按钮坐标」。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
import types
import unittest
from pathlib import Path

import numpy as np


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
AGENT_DIR = REPO_ROOT / "agent"
SOURCE_PATH = AGENT_DIR / "kagawa_page.py"
MODULE_ALIAS = "kagawa_page_p183"

BACK_KEY = 4
EXIT_PRESET = "exit_confirm"
HIT_BOX = (500, 390, 110, 30)
PROBE_HIT = (HIT_BOX, {"preset": EXIT_PRESET, "kind": "ocr", "text": "确认退出？"})
PROBE_MISS = (None, {"preset": EXIT_PRESET, "kind": "ocr"})
CLOSE_OK = (True, "标题已消失")
CLOSE_FAIL = (False, "仍含 确认退出（OCR=确认退出？ 取消 确定）")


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


class AgentServerStub:
    """注册装饰器必须原样返回被装饰的函数/类，否则自定义动作会被换成桩。"""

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


def install_maa_stub():
    """kagawa_page 顶部 import maa；离线测试用魔法桩顶替，不碰真实设备。"""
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
        ("maa.agent.agent_server", "AgentServer"),
    ):
        module = types.ModuleType(full)
        if full == "maa.agent.agent_server":
            setattr(module, "AgentServer", AgentServerStub)
        else:
            setattr(module, attr, _make_stub(attr))
        sys.modules[full] = module
        parent, _, child = full.rpartition(".")
        if parent == "maa":
            setattr(maa, child, module)
        elif parent == "maa.agent":
            setattr(sys.modules["maa.agent"], child, module)
    return saved


def restore_maa_stub(saved):
    for key, value in saved.items():
        if value is None:
            sys.modules.pop(key, None)
        else:
            sys.modules[key] = value


_MODULE = None


def kagawa_module():
    """按路径加载被测模块（别名与其它 kagawa 测试分开）。"""
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    saved = install_maa_stub()
    try:
        spec = importlib.util.spec_from_file_location(MODULE_ALIAS, str(SOURCE_PATH))
        module = importlib.util.module_from_spec(spec)
        sys.modules[MODULE_ALIAS] = module
        spec.loader.exec_module(module)
    finally:
        restore_maa_stub(saved)
    _MODULE = module
    return module


# ---------------------------------------------------------------- 假设备

class Item:
    """一条 OCR 结果：只带 kagawa_page 会读的 text / box。"""

    def __init__(self, text, box=(880, 550, 64, 20)):
        self.text = text
        self.box = box


class Reco:
    def __init__(self, all_results):
        self.all_results = list(all_results)
        self.best_result = all_results[0].box if all_results else None


class _Handle:
    def __init__(self, value=None):
        self._value = value

    def wait(self):
        return self

    def get(self):
        return self._value


class RecordingController:
    """记录按键/点击；截图给一块全黑 720x1280 帧，不碰真实设备。"""

    def __init__(self, trace):
        self.trace = trace
        self.presses = []
        self.clicks = []

    def post_click(self, x, y, *args, **kwargs):
        self.clicks.append((int(x), int(y)))
        self.trace.append("click:%d,%d" % (int(x), int(y)))
        return _Handle(True)

    def post_press_key(self, key):
        self.presses.append(key)
        self.trace.append("press:%d" % key)
        return _Handle(True)

    def post_screencap(self):
        return _Handle(np.zeros((720, 1280, 3), dtype=np.uint8))

    def wait(self):
        return self


class FakeContext:
    """按识别节点名回放结果；没登记的节点一律 0 条（= 读不到）。"""

    def __init__(self, controller):
        self.tasker = types.SimpleNamespace(controller=controller)
        self.responses = {}
        self.queries = []

    def run_recognition(self, name, image, pipeline_override=None):
        self.queries.append(name)
        return Reco([Item(text) for text in (self.responses.get(name) or [])])


class FakeClock:
    """确定性时钟：记录 sleep 时长，不真等。"""

    def __init__(self, start=1000.0):
        self.now = start
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


# ---------------------------------------------------------------- 用例基类

class ExitMaskBase(unittest.TestCase):
    """把一个「探什么、关成没关成」的假遮罩挂进被测模块，记录调用序列。"""

    def setUp(self):
        self.module = kagawa_module()
        self.sweep_backup = dict(self.module._SWEEP)
        self.module._SWEEP.update({"stop": None, "done": 0, "reason": None})
        self.ocr_backup = self.module._ocr_items
        self.trace = []
        self.controller = RecordingController(self.trace)
        self.context = FakeContext(self.controller)
        self.handler = LogCapture()
        self.logger = self.module.log
        self.logger.addHandler(self.handler)
        old_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.clock_backup = self.module.time
        self.clock = FakeClock()
        self.module.time = self.clock

        # 遮罩探测/关闭/留帧全部换成假实现：断言只看调用序列。
        self.probe_calls = []
        self.close_calls = []
        self.frames = []
        self.probe_results = [PROBE_MISS]
        self.close_results = [CLOSE_OK]
        self.probe_error = None
        self.probe_backup = self.module._probe_preset
        self.close_backup = self.module._close_mask
        self.frame_backup = self.module._save_frame

        def fake_probe(context, image, preset):
            self.probe_calls.append(preset)
            self.trace.append("probe:%s" % preset)
            if self.probe_error is not None:
                raise self.probe_error
            index = min(len(self.probe_calls) - 1, len(self.probe_results) - 1)
            return self.probe_results[index]

        def fake_close(context, preset, spec):
            self.close_calls.append((preset, spec))
            self.trace.append("close:%s" % preset)
            index = min(len(self.close_calls) - 1, len(self.close_results) - 1)
            return self.close_results[index]

        def fake_frame(context, label, image=None):
            self.frames.append(label)
            self.trace.append("frame:%s" % label)
            return Path("logs/mask_fail/%s.png" % label)

        self.module._probe_preset = fake_probe
        self.module._close_mask = fake_close
        self.module._save_frame = fake_frame

        def restore():
            self.module._ocr_items = self.ocr_backup
            self.module.time = self.clock_backup
            self.module._probe_preset = self.probe_backup
            self.module._close_mask = self.close_backup
            self.module._save_frame = self.frame_backup
            self.module._SWEEP.clear()
            self.module._SWEEP.update(self.sweep_backup)
            self.logger.removeHandler(self.handler)
            self.logger.setLevel(old_level)

        self.addCleanup(restore)

    # ------------------------------------------------------------ 假 OCR

    def script_ocr(self, settle=(), festival=(), activity=()):
        """按节点名回放 OCR：settle 是 bool 序列（读完重复最后一帧）。"""
        frames = list(settle)
        state = {"k": 0}

        def fake(context, image, roi, name, expected=None):
            if name.startswith("KagawaSweepSettle"):
                if not frames:
                    return []
                index = min(state["k"], len(frames) - 1)
                state["k"] += 1
                return [Item("扫荡成功")] if frames[index] else []
            if name == "KagawaFestivalPage":
                return [Item(text) for text in festival]
            if name == "KagawaActivityPage":
                return [Item(text) for text in activity]
            return []

        self.module._ocr_items = fake

    def messages(self):
        return [record.getMessage() for record in self.handler.records]

    def errors(self):
        return [record.getMessage() for record in self.handler.records
                if record.levelno >= logging.ERROR]

    def run_blocked(self, dismiss=True, reason="入场券不足或扫荡次数已用完"):
        argv = types.SimpleNamespace(
            custom_action_param=json.dumps(
                {"reason": reason, "dismiss": "true" if dismiss else "false"}
            )
        )
        return self.module.KagawaSweepBlocked().run(self.context, argv)


# ---------------------------------------------------------------- ① 扫荡受阻

class SweepBlockedExitConfirmTest(ExitMaskBase):
    def test_hit_closes_mask_and_skips_back_press(self):
        """命中「确认退出？」：走通用关遮罩、返回 True，返回键一次都不按。"""
        self.script_ocr(settle=[False])
        self.probe_results = [PROBE_HIT]
        self.close_results = [CLOSE_OK]

        result = self.run_blocked()

        self.assertTrue(result)
        self.assertEqual([], self.controller.presses)
        self.assertEqual(["probe:exit_confirm", "close:exit_confirm"], self.trace)
        self.assertEqual([EXIT_PRESET], self.probe_calls)
        self.assertEqual(1, len(self.close_calls))
        preset, spec = self.close_calls[0]
        self.assertEqual(EXIT_PRESET, preset)
        # 点击点来自通用账本（取消 555,404），本模块不写坐标
        ledger = self.module.ui_common.MASK_SPECS[EXIT_PRESET]
        self.assertEqual(list(ledger["target"]), list(spec["target"]))
        self.assertEqual([555, 404], list(spec["target"]))
        self.assertEqual([], self.frames)

    def test_close_failure_returns_false_and_leaves_frame(self):
        """命中但关不掉：留帧 + 记错误 + 本轮返回 False，不重试、不按返回键。"""
        self.script_ocr(settle=[False])
        self.probe_results = [PROBE_HIT]
        self.close_results = [CLOSE_FAIL]

        result = self.run_blocked()

        self.assertFalse(result)
        self.assertEqual([], self.controller.presses)
        self.assertEqual(1, len(self.close_calls), "关不掉不许循环重试")
        self.assertEqual(1, len(self.frames), "失败必须留帧")
        self.assertIn("确认退出", "\n".join(self.errors()))
        self.assertEqual(["probe:exit_confirm", "close:exit_confirm", "frame:" + self.frames[0]],
                         self.trace)

    def test_probe_error_returns_false_and_leaves_frame(self):
        """探测本身读不到（截图/识别抛异常）：留帧 + False，绝不盲按返回键。"""
        self.script_ocr(settle=[False])
        self.probe_error = RuntimeError("screencap failed")

        result = self.run_blocked()

        self.assertFalse(result)
        self.assertEqual([], self.controller.presses)
        self.assertEqual([], self.close_calls)
        self.assertEqual(1, len(self.frames))
        self.assertEqual(["probe:exit_confirm", "frame:" + self.frames[0]], self.trace)

    def test_no_hit_presses_back_once(self):
        """未命中：行为不变 —— 照旧按一次返回键，不调关遮罩、不留帧。"""
        self.script_ocr(settle=[False])
        self.probe_results = [PROBE_MISS]

        result = self.run_blocked()

        self.assertTrue(result)
        self.assertEqual([BACK_KEY], self.controller.presses)
        self.assertEqual([], self.close_calls)
        self.assertEqual([], self.frames)
        self.assertEqual(["probe:exit_confirm", "press:4"], self.trace)

    def test_festival_layer_does_not_probe_or_press(self):
        """已在祭典页（P-173）：连探测都不做，更不按返回键。"""
        self.script_ocr(settle=[False], festival=["普通模式", "困难模式"])

        result = self.run_blocked()

        self.assertTrue(result)
        self.assertEqual([], self.controller.presses)
        self.assertEqual([], self.probe_calls)
        self.assertEqual([], self.trace)

    def test_dismiss_false_does_not_probe(self):
        """dismiss=false（扫荡弹窗都没开）：不探测、不按键，保持原样。"""
        self.script_ocr(settle=[False])

        result = self.run_blocked(dismiss=False)

        self.assertTrue(result)
        self.assertEqual([], self.controller.presses)
        self.assertEqual([], self.probe_calls)
        self.assertEqual([], self.trace)


# ---------------------------------------------------------------- ② 关结算页

class CloseSettlementExitConfirmTest(ExitMaskBase):
    def test_mask_hit_is_closed_then_repoll_without_back_press(self):
        """命中：先关弹窗，再回到循环重判结算态；本轮不按返回键。"""
        self.script_ocr(settle=[True, False])
        self.probe_results = [PROBE_HIT]
        self.close_results = [CLOSE_OK]

        closed = self.module._close_settlement(self.context)

        self.assertTrue(closed)
        self.assertEqual([], self.controller.presses)
        self.assertEqual(["probe:exit_confirm", "close:exit_confirm"], self.trace)
        self.assertEqual([], self.frames)

    def test_close_failure_returns_false_without_looping(self):
        """关不掉：留帧 + 返回 False，探测/关闭只各做一次。"""
        self.script_ocr(settle=[True])
        self.probe_results = [PROBE_HIT]
        self.close_results = [CLOSE_FAIL]

        closed = self.module._close_settlement(self.context)

        self.assertFalse(closed)
        self.assertEqual([], self.controller.presses)
        self.assertEqual(1, len(self.close_calls))
        self.assertEqual(1, len(self.frames))
        self.assertEqual(["probe:exit_confirm", "close:exit_confirm", "frame:" + self.frames[0]],
                         self.trace)

    def test_no_mask_keeps_single_press_behaviour(self):
        """未命中：按一次返回键就收工（既有 P-173 行为不变）。"""
        self.script_ocr(settle=[True, False])
        self.probe_results = [PROBE_MISS]

        closed = self.module._close_settlement(self.context)

        self.assertTrue(closed)
        self.assertEqual([BACK_KEY], self.controller.presses)
        self.assertEqual(["probe:exit_confirm", "press:4"], self.trace)
        self.assertEqual([], self.frames)

    def test_mask_then_press_when_settlement_still_visible(self):
        """关掉弹窗后结算态仍可见：下一次迭代才按返回键（先关后按，不连按）。"""
        # P-202：按前要先连读 2 次确认稳定，所以序列要比「3 帧」多给几帧
        self.script_ocr(settle=[True, True, True, True, True, False])
        self.probe_results = [PROBE_HIT, PROBE_MISS]
        self.close_results = [CLOSE_OK]

        closed = self.module._close_settlement(self.context)

        self.assertTrue(closed)
        self.assertEqual([BACK_KEY], self.controller.presses)
        self.assertEqual(
            ["probe:exit_confirm", "close:exit_confirm", "probe:exit_confirm", "press:4"],
            self.trace,
        )

    def test_repeated_mask_hits_stop_instead_of_looping(self):
        """弹窗反复出现也必须停下来：最多关 2 次，之后留帧 + 返回 False。"""
        self.script_ocr(settle=[True])
        self.probe_results = [PROBE_HIT]
        self.close_results = [CLOSE_OK]

        closed = self.module._close_settlement(self.context)

        self.assertFalse(closed)
        self.assertEqual([], self.controller.presses)
        self.assertEqual(3, len(self.close_calls), "第 3 次命中即判反复出现，不再关")
        self.assertEqual(1, len(self.frames))
        self.assertTrue(any("反复" in text for text in self.errors()))

    def test_exhausted_presses_return_false(self):
        """按满 3 次（P-202 的 SETTLE_CLOSE_MAX_PRESS）结算页还在：返回 False（不许「点了就算成功」）。"""
        self.script_ocr(settle=[True])
        self.probe_results = [PROBE_MISS]

        closed = self.module._close_settlement(self.context)

        self.assertFalse(closed)
        self.assertEqual([BACK_KEY, BACK_KEY, BACK_KEY], self.controller.presses)


# ---------------------------------------------------------------- ③ 源码守卫

class SourceGuardTest(unittest.TestCase):
    def setUp(self):
        self.source = SOURCE_PATH.read_text(encoding="utf-8")

    def test_no_hardcoded_cancel_point(self):
        """取消按钮坐标只许来自 ui_common.MASK_SPECS，本模块不许写 555/404。"""
        self.assertFalse("555" in self.source, "取消按钮坐标不许写进 kagawa_page")
        self.assertTrue("exit_confirm" in self.source, "源码里应复用通用 exit_confirm 遮罩")

    def test_uses_generic_mask_helpers(self):
        """探测/关闭必须复用 ui_mask 的通用实现，不另写一套点击。"""
        self.assertTrue("from ui_mask import" in self.source)
        self.assertTrue("_probe_preset" in self.source)
        self.assertTrue("_close_mask" in self.source)


if __name__ == "__main__":
    unittest.main()
