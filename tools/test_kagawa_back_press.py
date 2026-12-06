# -*- coding: utf-8 -*-
"""P-173 离线回归：收尾阶段不许「连按返回」把主界面按出「确认退出？」弹窗。

背景（已取证）：_close_settlement 旧实现是 for _ in range(3): BACK + sleep(1.0)
的固定节奏连按，停止条件只是「扫荡成功」这行字消失；一轮最多 4 次 BACK（结算
3 次 + kagawa_sweep_blocked 的 dismiss 1 次），第 4 次落在主界面 = 弹出「确认
退出？」白色弹窗，之后「返回活动首页3」一直点空 → 任务失败。

本文件的判据（lead 已定）：
1) _close_settlement：先等结算页稳定（连续 2 次读到标题，间隔 0.4s）→
   按一次 BACK → 轮询等结算态消失（≤3.0s / 间隔 0.2s）→ 仍可见才再按，最多 3 次；
   每次按之前都要重新确认结算态仍可见；每次按完仍可见就留一帧（P-202）；
2) kagawa_sweep_blocked 的 dismiss：按 BACK 前先判页面层级，已经在祭典页或
   活动页就不按。

红/绿对照：环境变量 KAGAWA_BACK_SRC 可指向改前备份目录
（b/.tmp/rt-hardening/agent），默认指向工作树 agent/。
"""

from __future__ import annotations

import importlib.util
import json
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
SRC_DIR = Path(os.environ.get("KAGAWA_BACK_SRC", str(AGENT_DIR)))
SOURCE_NAME = "kagawa_page.py"
MODULE_ALIAS = "kagawa_page_p173"

BACK_KEY = 4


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
    """kagawa_page 顶部 import maa；离线测试用魔法桩顶替，不碰真实设备。

    返回被顶替的原模块快照（用完 restore_maa_stub 还原）：整轮测试里可能有
    别的文件先导入过真 maa，这时真 AgentServer 的注册装饰器会把类换成
    c_handle 代理，本文件必须无条件换成桩，否则会随文件执行顺序时好时坏。
    """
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
    """按路径加载被测模块（每个进程一次；别名与其它 kagawa 测试分开）。"""
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    saved = install_maa_stub()
    try:
        spec = importlib.util.spec_from_file_location(
            MODULE_ALIAS, str(SRC_DIR / SOURCE_NAME)
        )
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


class RecordingController:
    """只记录按键，不做任何真实点击。"""

    def __init__(self):
        self.presses = []
        self.clicks = []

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
    """按识别节点名回放结果；没登记的节点一律 0 条（= 读不到）。"""

    def __init__(self, controller=None):
        self.tasker = types.SimpleNamespace(
            controller=controller or RecordingController()
        )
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


# ---------------------------------------------------------------- 用例

class BackPressBase(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        self.sweep_backup = dict(self.module._SWEEP)
        self.module._SWEEP.update({"stop": None, "done": 0})
        self.ocr_backup = self.module._ocr_items
        self.controller = RecordingController()
        self.context = FakeContext(self.controller)
        self.handler = LogCapture()
        self.logger = self.module.log
        self.logger.addHandler(self.handler)
        old_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.clock_backup = self.module.time
        self.clock = FakeClock()
        self.module.time = self.clock
        self.frames = []
        # 旧版本没有稳定等待（P-202 新增）：留 None 让行为用例自己红，而不是 setUp 崩
        self.stable_backup = getattr(self.module, "_wait_settlement_stable", None)
        self.frame_backup = self.module._save_frame
        self.module._save_frame = self.record_frame

        def restore():
            self.module._ocr_items = self.ocr_backup
            self.module._save_frame = self.frame_backup
            if self.stable_backup is not None:
                self.module._wait_settlement_stable = self.stable_backup
            self.module.time = self.clock_backup
            self.module._SWEEP.clear()
            self.module._SWEEP.update(self.sweep_backup)
            self.logger.removeHandler(self.handler)
            self.logger.setLevel(old_level)

        self.addCleanup(restore)

    def record_frame(self, context, label, image=None):
        """替身留帧：只记标签，不往仓库里写 png。"""
        self.frames.append(label)
        return Path("evidence") / (str(label) + ".png")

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

    def warnings(self):
        return [record.getMessage() for record in self.handler.records
                if record.levelno >= logging.WARNING]

    def run_blocked(self, dismiss=True, reason="入场券不足或扫荡次数已用完"):
        argv = types.SimpleNamespace(
            custom_action_param=json.dumps(
                {"reason": reason,
                 "dismiss": "true" if dismiss else "false"}
            )
        )
        return self.module.KagawaSweepBlocked().run(self.context, argv)


class CloseSettlementTest(BackPressBase):
    def test_single_press_when_settlement_gone(self):
        """页面稳定后按 1 次即消失 → 只按 1 次，且没有固定长等待。"""
        self.script_ocr(settle=[True, True, True, False])

        self.module._close_settlement(self.context)

        self.assertEqual([BACK_KEY], self.controller.presses)
        self.assertTrue(
            all(seconds <= 0.4 + 1e-9 for seconds in self.clock.sleeps),
            "只许轮询/稳定间隔，不许固定长等待：%s" % (self.clock.sleeps,),
        )
        self.assertEqual([], self.frames)
        self.assertEqual([], self.warnings())

    def test_waits_for_stable_title_before_pressing(self):
        """标题在入场动画里一闪一闪时先等稳定（P-202），不是读到一次就按。"""
        calls = []
        self.module._wait_settlement_stable = lambda context, **kwargs: (
            calls.append(kwargs) or True)
        self.script_ocr(settle=[True, True, False])

        self.module._close_settlement(self.context)

        self.assertEqual(1, len(calls), "稳定等待必须发生在第一次按 BACK 之前")
        self.assertEqual([BACK_KEY], self.controller.presses)

    def test_settlement_stays_more_than_three_presses(self):
        """结算态一直可见 → 最多按 3 次（P-173 的 2 次上限在动画期不够用）。"""
        self.script_ocr(settle=[True])

        self.module._close_settlement(self.context)

        self.assertEqual([BACK_KEY] * 3, self.controller.presses)
        self.assertTrue(self.clock.sleeps, "应该是轮询等待，不是一口气连按")
        self.assertTrue(
            all(seconds <= 0.4 + 1e-9 for seconds in self.clock.sleeps),
            "轮询间隔应 <= 0.4s：%s" % (self.clock.sleeps,),
        )
        self.assertIn("仍能看到结算页", "\n".join(self.warnings()))

    def test_frame_is_saved_after_each_failed_press(self):
        """每次按完仍可见都留一帧 + 最后留总帧：上一版只留一句话，无法复核。"""
        self.script_ocr(settle=[True])

        self.assertFalse(self.module._close_settlement(self.context))

        self.assertEqual(
            ["kagawa_settle_press1", "kagawa_settle_press2",
             "kagawa_settle_press3", "kagawa_settle_still_visible"],
            self.frames,
        )

    def test_press_budget_constants(self):
        """上限 3 次 / 单次等待 3.0s / 间隔 0.2s / 稳定 2 次×0.4s，写在常量里便于复核。"""
        self.assertEqual(3, self.module.SETTLE_CLOSE_MAX_PRESS)
        self.assertEqual(3.0, self.module.SETTLE_CLOSE_TIMEOUT)
        self.assertEqual(0.2, self.module.SETTLE_CLOSE_POLL)
        self.assertEqual(2, self.module.SETTLE_STABLE_NEED)
        self.assertEqual(0.4, self.module.SETTLE_STABLE_POLL)


class SweepBlockedDismissTest(BackPressBase):
    def test_festival_page_skips_back(self):
        """已经在祭典页 → 不按 BACK（再按就会退到主界面弹确认退出）。"""
        self.script_ocr(settle=[False], festival=["普通模式", "困难模式"])

        result = self.run_blocked()

        self.assertTrue(result)
        self.assertEqual([], self.controller.presses)
        self.assertEqual("入场券不足或扫荡次数已用完", self.module._SWEEP["stop"])
        self.assertIn("不再按返回键", "\n".join(self.messages()))

    def test_activity_page_skips_back(self):
        """已经在活动探索页 → 不按 BACK。"""
        self.script_ocr(settle=[False], activity=["活动探索"])

        self.run_blocked()

        self.assertEqual([], self.controller.presses)

    def test_activity_home_skips_back(self):
        """活动首页（前往祭典按钮命中）→ 不按 BACK。"""
        self.script_ocr(settle=[False])
        self.context.responses["KagawaActivityHome"] = ["前往祭典"]

        self.run_blocked()

        self.assertEqual([], self.controller.presses)

    def test_settlement_page_still_dismisses(self):
        """结算页上 dismiss 仍然要按一次（不是把 dismiss 整个关掉）。"""
        self.script_ocr(settle=[True])

        self.run_blocked()

        self.assertEqual([BACK_KEY], self.controller.presses)

    def test_unknown_page_keeps_old_behaviour(self):
        """判不出层级时保持原行为按一次（只收紧祭典页/活动页）。"""
        self.script_ocr(settle=[False])

        self.run_blocked()

        self.assertEqual([BACK_KEY], self.controller.presses)


if __name__ == "__main__":
    unittest.main()
