# -*- coding: utf-8 -*-
"""P-158 真机帧契约：香川扫荡次数气泡读不到时，只许用「入场券-1」当旁证。

台账 P-158 的结论是：次数气泡（滑块上方约 10x14px 斜体白字）在这条 OCR 通路上
恒 0 条，裁图放大 x3~x8、灰度、二值化、反色、紧裁、padding 全试过都没用���是真的
读不出来，不是我脚本的问题）。所以生产代码不能靠「再放大一点」，只能：
  1. 气泡读到就采信；
  2. 气泡读不到时用确认按钮「入场券-N」当旁证，且只有 N==1 才能等价成 1 次
     （单价未知，N>1 绝不能当次数）；
  3. 两条都没有就如实记录「读不出」，交给降级路径（每轮只扫 1 次 + diag 留痕）。

本测试用 2026-11-22 零消耗取证的真机帧把上述策略钉死。帧缺失或离线 OCR 不可用时
跳过并打印原因（不静默通过）。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
FRAME_DIR = Path("E:/MAA-screenshots/2026-11-22/香川取证")
FRAME_COUNT1 = FRAME_DIR / "xc-13-sweep-dialog.png"     # 气泡=1
FRAME_COUNT2 = FRAME_DIR / "xc-14-sweep-count2.png"     # 点一次「+」后气泡=2

BUBBLE_ROI = (240, 492, 350, 48)   # SWEEP_COUNT_ROI：气泡这条通路读不到
BUTTON_ROI = (800, 515, 300, 70)   # SWEEP_BTN_ROI：「入场券-N」稳定可读

_OCR = None
_KAGAWA = None


class _FakeAgentServer:
    """kagawa_page / ui_mask 顶部用 @AgentServer.custom_action 注册；离线只想要函数体。"""

    def custom_action(self, name):
        def wrap(func):
            return func
        return wrap

    def custom_recognition(self, name):
        def wrap(func):
            return func
        return wrap


def _load_ocr():
    global _OCR
    if _OCR is not None:
        return _OCR
    sandbox_bin = Path("D:/Trae-CN/MAA/sandbox/venv/Lib/site-packages/maa/bin")
    fallback_bin = ROOT / "install" / "runtimes" / "win-x64" / "native"
    os.environ.setdefault(
        "MAAFW_BINARY_PATH", str(sandbox_bin if sandbox_bin.is_dir() else fallback_bin))
    if str(ROOT / "tools") not in sys.path:
        sys.path.insert(0, str(ROOT / "tools"))
    import ocr_screenshot
    from maa.library import Library

    # Library.open 内部对已初始化是幂等的（_api_properties_initialized 为真就直接返回），
    # 不能只看 is_agent_server()——默认 False 且从未 open 过时正是最容易踩的样子
    # （句柄为空 ⇒ ctypes.ArgumentError/OverflowError，与 P-185 同症状）。
    Library.open(Path(os.environ["MAAFW_BINARY_PATH"]), agent_server=False)
    _OCR = ocr_screenshot
    return _OCR


def _load_kagawa():
    global _KAGAWA
    if _KAGAWA is not None:
        return _KAGAWA
    if str(ROOT / "agent") not in sys.path:
        sys.path.insert(0, str(ROOT / "agent"))
    import maa.agent.agent_server as agent_server_mod

    original = agent_server_mod.AgentServer
    agent_server_mod.AgentServer = _FakeAgentServer()
    try:
        path = ROOT / "agent" / "kagawa_page.py"
        spec = importlib.util.spec_from_file_location("kagawa_page_p158_frames", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    finally:
        agent_server_mod.AgentServer = original
    # 坑：import maa.agent.agent_server 会把 Library._is_agent_server 置成 True，
    # 之后 Resource()/Tasker 会去加载 MaaAgentServer 的桩实现（报
    # 「MaaAgentServer Not implement this API」或句柄溢出，与 P-185 同症状）。
    # 离线 OCR 要的是 framework 库，这里显式复位；复位必须在建 Resource/Tasker 之前。
    from maa.library import Library

    Library._is_agent_server = False
    _KAGAWA = module
    return module


class _OcrContext:
    """把 kagawa_page 的 run_recognition 直接接到离线 OCR（真实 MaaFW OCR 引擎）。"""

    def __init__(self, ocr, tasker, image):
        self.ocr = ocr
        self.tasker = tasker
        self.image = image

    def run_recognition(self, name, image, pipeline_override=None):
        roi = list((pipeline_override or {})[name]["roi"])
        rows = self.ocr.probe(self.tasker, image, roi)
        return SimpleNamespace(
            all_results=[SimpleNamespace(text=row["text"], box=row["pipeline_1280"])
                         for row in rows],
            best_result=None,
        )


class KagawaSweepFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = [str(path) for path in (FRAME_COUNT1, FRAME_COUNT2) if not path.exists()]
        if missing:
            raise unittest.SkipTest("缺真机帧：%s" % ", ".join(missing))
        cls.ocr = _load_ocr()
        try:
            cls.image1 = cls.ocr.read_png(FRAME_COUNT1)
            cls.tasker1, _ = cls.ocr.build_tasker(cls.image1)
        except (SystemExit, Exception) as exc:  # noqa: BLE001
            raise unittest.SkipTest("离线 OCR 不可用（%s: %s）" % (exc.__class__.__name__, exc))
        cls.image2 = cls.ocr.read_png(FRAME_COUNT2)
        # 每帧必须配自己的 Tasker：ImageController 里存的是绑定时的那张图，
        # 复用 tasker1 去读 image2 会静默拿回 image1 的 OCR 结果。
        cls.tasker2, _ = cls.ocr.build_tasker(cls.image2)
        cls.kagawa = _load_kagawa()

    def test_bubble_roi_is_blank_but_button_is_readable(self):
        rows = self.ocr.probe(self.tasker1, self.image1, list(BUBBLE_ROI))
        self.assertEqual([row["text"] for row in rows], [],
                         "P-158 的事实是气泡 ROI 一条都读不到；若这里读到文字，说明 OCR 侧变了，"
                         "要重新评估降级路径是否还需要（读到 %r）" % [row["text"] for row in rows])
        button = self.ocr.probe(self.tasker1, self.image1, list(BUTTON_ROI))
        texts = [row["text"] for row in button]
        self.assertTrue(any("入场券-1" in text for text in texts),
                        "确认按钮「入场券-1」应稳定可读，读到 %r" % texts)

    def test_count_one_frame_uses_cost_label_as_evidence(self):
        context = _OcrContext(self.ocr, self.tasker1, self.image1)
        value, channel, detail = self.kagawa._read_count_evidence(context, self.image1)
        self.assertEqual(value, 1)
        self.assertEqual(channel, "cost_label_1", detail)
        self.assertIn("入场券", detail)

    def test_count_two_frame_never_claims_two_from_a_coupon_label(self):
        context = _OcrContext(self.ocr, self.tasker2, self.image2)
        value, channel, detail = self.kagawa._read_count_evidence(context, self.image2)
        self.assertIsNone(value, "「入场券-2」的 2 是消耗券数，单价未知，不能当次数：%s" % detail)
        self.assertEqual(channel, "cost_label_gt1", detail)
        self.assertIn("入场券-2", detail)
        # P-284：当已知单价 per=1 时，_infer_count_from_frame 可由真机帧「入场券-2」准确折算出 2 次；
        # 单价 per=2 时折算出 1 次；单价未知时绝不乱猜。
        self.assertEqual(self.kagawa._infer_count_from_frame(context, self.image2, per=1), 2)
        self.assertEqual(self.kagawa._infer_count_from_frame(context, self.image2, per=2), 1)
        self.assertIsNone(self.kagawa._infer_count_from_frame(context, self.image2, per=None))

    def test_cross_check_accepts_the_frame_numbers(self):
        ok, why = self.kagawa._sweep_numbers_ok(1, 9, 8, 9, 1)
        self.assertTrue(ok, why)
        ok, why = self.kagawa._sweep_numbers_ok(None, 9, 8, 9, 1)
        self.assertFalse(ok)
        self.assertIn("次数读不出", why)

    def test_degrade_path_leaves_two_traces(self):
        """降级不静默：_set_sweep_count 必须同时 notify + stage(skip)。"""
        import diag

        calls = []
        original = (diag.notify, diag.stage)
        diag.notify = lambda *a, **k: calls.append(("notify", a, k))
        diag.stage = lambda *a, **k: calls.append(("stage", a, k))
        try:
            self.kagawa._SWEEP.update({"target": (1, 1)})
            self.kagawa._read_sweep_checked = lambda context: None
            self.kagawa._force_one = lambda context, per=None: (False, "旁证：入场券读不到")
            self.kagawa._shot = lambda context: self.image1
            self.kagawa._label_value = lambda context, image, keyword, name: None
            self.kagawa._read_button_cost = lambda context, image: (None, None)
            self.kagawa._set_sweep_count(object(), 3, False)
        finally:
            diag.notify, diag.stage = original
        kinds = [kind for kind, _a, _k in calls]
        self.assertIn("notify", kinds, "降级必须写一条 notify，壳面板才看得见")
        self.assertIn("stage", kinds, "降级必须写一条 stage(result=skip)")
        stage_kwargs = [kwargs for kind, _a, kwargs in calls if kind == "stage"]
        self.assertEqual(stage_kwargs[0].get("result"), "skip")


if __name__ == "__main__":
    unittest.main()
