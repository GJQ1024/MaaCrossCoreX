# -*- coding: utf-8 -*-
"""香川扫荡「次数气泡」读取与降级留痕的离线契约测试（P-158）。

背景：扫荡弹窗滑块上方的次数气泡只有约 10x14 px 白字压在浅灰胶囊上，实测 OCR
恒 0 条（裁图放大 x3/x4/x5/x6/x8、灰度、autocontrast、二值化、反色、紧裁、padding
全试过；已知可读的「01」小裁图同样 0 条 ⇒ 是这条通路本身不通，不是脚本问题）。
结果 _set_sweep_count 每轮都降级为「只扫 1 次」，而且该模块不 import diag，壳面板
看不见降级原因。本轮不动阈值、不动 ROI，只把读数改成显式带证据来源，并让降级
三处同时可见。

断言分两层：
1. 纯函数层：_cost_label_digits 只认「-N」（防止拿券数本身冒充消耗）；
2. 行为层：用假 Context / 假 diag 真的把函数跑起来，断言「读到了什么、点了什么、
   留了什么痕」。

红/绿对照：环境变量 KAGAWA_SWEEP_SRC 可指向改前备份目录（里面放改前的
kagawa_page.py），默认指向工作树 agent/。改前跑 = 红，改完跑 = 绿。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
AGENT_DIR = REPO_ROOT / "agent"
SRC_DIR = Path(os.environ.get("KAGAWA_SWEEP_SRC", str(AGENT_DIR)))
SOURCE_NAME = "kagawa_page.py"
MODULE_ALIAS = "kagawa_page_p158"

BUBBLE_NODE = "KagawaSweepCount"
BUTTON_NODE = "KagawaSweepBtn"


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


def install_maa_stub():
    """kagawa_page 顶部 import maa；离线测试用魔法桩顶替，不碰真实设备。"""
    if "maa" in sys.modules:
        return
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
        setattr(module, attr, _make_stub(attr))
        sys.modules[full] = module
        parent, _, child = full.rpartition(".")
        if parent == "maa":
            setattr(maa, child, module)
        elif parent == "maa.agent":
            setattr(sys.modules["maa.agent"], child, module)


_MODULE = None


def kagawa_module():
    """按路径加载被测模块（每个进程一次），返回带 _read_* 的模块对象。"""
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    install_maa_stub()
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    spec = importlib.util.spec_from_file_location(MODULE_ALIAS, str(SRC_DIR / SOURCE_NAME))
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_ALIAS] = module
    spec.loader.exec_module(module)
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


class FakeController:
    def __init__(self):
        self.clicks = []
        self.swipes = []

    def post_click(self, x, y, *args, **kwargs):
        self.clicks.append((x, y))
        return self

    def post_swipe(self, x1, y1, x2, y2, duration=0, *args, **kwargs):
        self.swipes.append((x1, y1, x2, y2, duration))
        return self

    def post_press_key(self, key):
        return self

    def post_screencap(self):
        return self

    def get(self):
        return np.zeros((720, 1280, 3), dtype=np.uint8)

    def wait(self):
        return self


class FakeContext:
    """按识别节点名回放 OCR 结果；没登记的节点一律 0 条（= 读不到）。"""

    def __init__(self, responses=None):
        self.tasker = types.SimpleNamespace(controller=FakeController())
        self.responses = dict(responses or {})
        self.queries = []

    def run_recognition(self, name, image, pipeline_override=None):
        self.queries.append(name)
        return Reco([Item(text) for text in (self.responses.get(name) or [])])


class FakeDiag:
    """记录 diag 调用（不写 task_steps.jsonl，不刷面板）。"""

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


# ---------------------------------------------------------------- 用例

class SweepReadBase(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        self._sweep_backup = dict(self.module._SWEEP)
        self.logger = self.module.log
        self.handler = LogCapture()
        self.logger.addHandler(self.handler)
        old_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.addCleanup(self._restore, old_level)

    def _restore(self, old_level):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(old_level)
        self.module._SWEEP.clear()
        self.module._SWEEP.update(self._sweep_backup)

    def image(self):
        return np.zeros((720, 1280, 3), dtype=np.uint8)

    def read_count_evidence(self, responses):
        return self.module._read_count_evidence(FakeContext(responses), self.image())


class TestCostLabelDigits(SweepReadBase):
    """① 纯函数：只认「入场券-<N>」里的 N。"""

    def test_cost_label_digits(self):
        cases = [
            ("入场券-12", 12),
            ("入场券-1", 1),
            ("入场券", None),
            ("入场券-", None),
            ("", None),
            (None, None),
        ]
        for text, expect in cases:
            with self.subTest(text=text):
                self.assertEqual(self.module._cost_label_digits(text), expect)


class TestCountEvidence(SweepReadBase):
    """② 气泡优先：气泡读得到就直接采信，不去碰按钮。"""

    def test_bubble_wins(self):
        context = FakeContext({BUBBLE_NODE: ["3"]})
        value, channel, detail = self.module._read_count_evidence(context, self.image())
        self.assertEqual(value, 3)
        self.assertEqual(channel, "bubble")
        self.assertIn("3", detail)
        self.assertNotIn(BUTTON_NODE, context.queries,
                         "气泡读到了就不该再读按钮，否则旁证会盖掉权威读数")

    """③ 气泡 0 条 + 按钮「入场券-1」 ⇒ 1 次（唯一允许当次数的旁证）。"""

    def test_cost_label_one(self):
        value, channel, detail = self.read_count_evidence({BUTTON_NODE: ["入场券-1"]})
        self.assertEqual(value, 1)
        self.assertEqual(channel, "cost_label_1")
        self.assertIn("入场券-1", detail)

    """④ 气泡 0 条 + 「入场券-22」 ⇒ 次数未知（单价未知，N 不能当次数）。"""

    def test_cost_label_above_one_is_not_count(self):
        value, channel, detail = self.read_count_evidence({BUTTON_NODE: ["入场券-22"]})
        self.assertIsNone(value)
        self.assertEqual(channel, "cost_label_gt1")
        self.assertIn("入场券-22", detail)
        self.assertIn("单价未知", detail)

    """⑤ 两条通道都没有 ⇒ (None, none) 且说明不为空（不许静默 return None）。"""

    def test_no_evidence(self):
        value, channel, detail = self.read_count_evidence({})
        self.assertIsNone(value)
        self.assertEqual(channel, "none")
        self.assertTrue(detail.strip(), "读不到也必须留一句说明，不许静默返回 None")


class TestDegradedPath(SweepReadBase):
    """⑥ 降级路径：恰好 1 条 notify + 1 条 stage(skip)，detail 带确认结果与旁证。"""

    def test_degraded_path_reports_panel_and_stage(self):
        module = self.module
        fake = FakeDiag()
        module.diag = fake
        module._SWEEP["target"] = 1
        context = FakeContext({BUTTON_NODE: ["入场券-2"]})
        with mock.patch("time.sleep", return_value=None):
            module._set_sweep_count(context, 3, False)

        self.assertEqual(len(fake.notifies), 1, "降级只许一条面板行：%r" % (fake.notifies,))
        notify = fake.notifies[0]
        self.assertEqual(notify["level"], "warn")
        self.assertIn("次数气泡", notify["message"])
        self.assertIn("每次只扫 1 次", notify["message"])

        self.assertEqual(len(fake.stages), 1, "降级只许一条阶段记录：%r" % (fake.stages,))
        stage = fake.stages[0]
        self.assertEqual(stage["name"], "香川大典·扫荡次数降级")
        self.assertEqual(stage["result"], "skip")
        self.assertIn("confirmed=", stage["detail"])
        self.assertIn("入场券-2", stage["detail"], "阶段 detail 必须带所用旁证的原文")

        self.assertTrue(module._SWEEP["degraded"])
        self.assertEqual(module._SWEEP["set"], 1)
        warnings = [r for r in self.handler.records if r.levelno >= logging.WARNING]
        self.assertTrue(warnings, "降级原因必须同时落文件日志（log.warning）")


class TestForceOne(SweepReadBase):
    """⑦ _force_one 的两条分支：复核到 1 才 confirmed，复核不到就不假装确认。"""

    def test_confirmed_by_cost_label(self):
        module = self.module
        context = FakeContext({BUTTON_NODE: ["入场券-1"]})
        with mock.patch("time.sleep", return_value=None):
            confirmed, evidence = module._force_one(context)
        self.assertTrue(confirmed, "「入场券-1」+ 已压到最小 ⇒ 可以确认次数=1")
        self.assertIn("入场券-1", evidence)
        self.assertEqual(context.tasker.controller.swipes, [],
                         "第一次读就是 1，不该拖动滑块")
        self.assertEqual(context.tasker.controller.clicks, [],
                         "第一次读就是 1，不该点滑轨左端或「−」")

    def test_not_confirmed_when_evidence_unreadable(self):
        module = self.module
        context = FakeContext({})
        with mock.patch("time.sleep", return_value=None):
            confirmed, evidence = module._force_one(context)
        self.assertFalse(confirmed, "读不到任何读数就不许确认")
        self.assertTrue(evidence.strip(), "未确认也必须留下旁证说明")
        self.assertEqual(module.SWEEP_SLIDER_LEFT, (306, 560))
        self.assertEqual(module.SWEEP_SLIDER_MID, (365, 560))
        self.assertEqual(module.SWEEP_SLIDER_RIGHT, (485, 560))
        self.assertEqual(module.SWEEP_SLIDER_DRAG_END, (265, 560))
        self.assertEqual(
            context.tasker.controller.swipes,
            [
                (365, 560, 265, 560, 500),
                (485, 560, 265, 560, 500),
            ],
            "点击滑轨左端未确认后，应依次从中段 (365,560) 和右端 (485,560) 左拉至 (265,560)",
        )
        self.assertEqual(
            context.tasker.controller.clicks,
            [module.SWEEP_SLIDER_LEFT] + [module.SWEEP_MINUS] * 5,
            "应先点滑轨左端 (306, 560)，两段左拉仍未复核到 1 后再做最多 5 次减号微调兜底",
        )


class TestP284SweepAdjustAndButtonPriority(SweepReadBase):
    """P-284 回归：按钮消耗优先折算、单步跳变闸与左拉归 1 快路。"""

    def test_infer_count_from_frame_prefers_button_cost_over_corrupted_bubble(self):
        """12:42 实机复现：per=2 时气泡把 '17' 误读为 '7'，但按钮稳定读到「入场券-34」-> 准确识别为 17。"""
        module = self.module
        context = FakeContext({BUBBLE_NODE: ["7"], BUTTON_NODE: ["入场券-34"]})
        inferred = module._infer_count_from_frame(context, self.image(), per=2)
        self.assertEqual(inferred, 17)

    def test_live_1242_repro_cur30_want6_per2_uses_fast_reset_and_reaches_6(self):
        """12:42 实机复现：初始 cur=30, want=6, per=2 -> 走 _force_one 归 1 快路 + 5 次加号精确到 6。"""
        module = self.module
        fake = FakeDiag()
        module.diag = fake
        module._SWEEP.update({"want": 6, "until_empty": False, "target": 2})

        class StepController(FakeController):
            def __init__(self, outer):
                super().__init__()
                self.outer = outer

            def post_click(self, x, y, *args, **kwargs):
                super().post_click(x, y, *args, **kwargs)
                if (x, y) == (306, 560):
                    self.outer.real_count = 1
                elif (x, y) == module.SWEEP_PLUS:
                    self.outer.real_count += 1
                elif (x, y) == module.SWEEP_MINUS:
                    self.outer.real_count = max(1, self.outer.real_count - 1)
                return self

        class Live1242Context:
            def __init__(self):
                self.real_count = 30
                self.tasker = types.SimpleNamespace(controller=StepController(self))

            def run_recognition(self, name, image, pipeline_override=None):
                c = self.real_count
                if name == "KagawaSweepCount":
                    # 模拟气泡偶发错读（例如 4 读成 1 或漏读），验证按钮折算完全免疫
                    if c == 4:
                        return Reco([])
                    if c == 5:
                        return Reco([Item("1")])
                    return Reco([Item(str(c))])
                if name == "KagawaSweepNow":
                    return Reco([Item("现在 67")])
                if name == "KagawaSweepAfter":
                    return Reco([])  # 12:42 实机扫荡后=None
                if name == "KagawaSweepTop":
                    return Reco([Item("67")])
                if name == "KagawaSweepBtn":
                    return Reco([Item(f"入场券-{c * 2}")])
                return Reco([])

        ctx = Live1242Context()
        with mock.patch("time.sleep", return_value=None):
            module._set_sweep_count(ctx, 6, False)

        self.assertEqual(ctx.real_count, 6)
        self.assertEqual(module._SWEEP["set"], 6)
        self.assertFalse(module._SWEEP["degraded"])
        self.assertEqual(
            ctx.tasker.controller.clicks,
            [(306, 560)] + [module.SWEEP_PLUS] * 5,
            "cur=30 -> want=6 应点击 (306,560) 一键归 1 后仅点 5 次加号，不再连点 24 次减号",
        )
        self.assertEqual(ctx.tasker.controller.swipes, [])

    def test_bubble_only_spike_is_filtered_when_per_unknown(self):
        """per=None 时：cur=18 点减号后气泡误读为 7（跳变 11 > 3），拒绝篡改 cur，后续读回 16..15 正常到位。"""
        module = self.module
        # cur=18, want=15（差值 3 < 4，走逐次点减号分支）
        # 第 1 次点击后真实 17 误读成 7（跳变 > 3，应被过滤且不改 cur=18）
        # 第 2 次点击后真实 16 正常读到 16（18 - 16 = 2 <= 3，采信 cur=16）
        # 第 3 次点击后真实 15 正常读到 15（16 - 15 = 1 <= 3，采信 cur=15）
        reads = iter(["7", "16", "15"])

        class BubbleOnlyContext(FakeContext):
            def run_recognition(self, name, image, pipeline_override=None):
                if name == BUBBLE_NODE:
                    val = next(reads, None)
                    return Reco([Item(val)] if val is not None else [])
                return Reco([])

        ctx = BubbleOnlyContext()
        with mock.patch("time.sleep", return_value=None):
            final = module._adjust_count(ctx, 15, 18, per=None)
        self.assertEqual(final, 15)
        self.assertEqual(ctx.tasker.controller.clicks, [module.SWEEP_MINUS] * 3)


class TestStaticContract(unittest.TestCase):
    """⑧ 静态断言：降级要上面板就必须 import diag；本文件不许出现裸 print。"""

    def test_imports_diag_and_has_no_print(self):
        source = (SRC_DIR / SOURCE_NAME).read_text(encoding="utf-8")
        self.assertIn("\nimport diag\n", source,
                      "kagawa_page.py 必须 import diag，否则降级原因进不了壳面板")
        self.assertEqual(source.count("print("), 0,
                         "本文件不许有裸 print（面板行统一走 diag.notify）")


if __name__ == "__main__":
    unittest.main()
