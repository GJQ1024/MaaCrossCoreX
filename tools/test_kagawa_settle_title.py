# -*- coding: utf-8 -*-
"""P-202 后续回归：结算页判据必须 fail-closed（只认「扫荡成功」这行标题）。

背景（2026-11-25 21:44 实机，case .tmp/verify-kagawa/cases/kagawa/20261125-2142xx）：
旧实现只看 ROI(15,10,430,135) 里有没有任意 OCR 结果，于是主界面（ROI 内读到
['勘探指南','鹏','UID:1003884']）和祭典关卡页（['普通模式']）都被当成结算页 →
之后一路按 BACK，在主界面上按出「确认退出？」→ 任务判 Failed。

本文件钉住的判据：
1) ROI 内文字里必须真的读到「扫荡成功」（4 字标题允许错 1 个字）；
2) 读不到标题就算页面在同一块 ROI 有别的字，也一律判「不是结算页」；
3) _page_layer 走同一判据，不许把主界面/祭典页归成 settlement。

红证：KAGAWA_SETTLE_SRC 指向改前备份（git show HEAD:agent/kagawa_page.py）。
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
SRC_DIR = Path(os.environ.get("KAGAWA_SETTLE_SRC", str(AGENT_DIR)))
MODULE_ALIAS = "kagawa_page_settle_title"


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

# 2026-11-25 21:44 实机日志里的真实读法
SETTLEMENT_TEXTS = ["扫荡成功", "普通", " 阶段"]
FESTIVAL_TEXTS = ["普通模式"]
MAIN_TEXTS = ["勘探指南", "鹏", "UID:1003884"]


class SettleTitleTest(unittest.TestCase):
    def setUp(self):
        self.module = kagawa_module()
        self.handler = LogCapture()
        self.logger = self.module.log
        self.logger.addHandler(self.handler)
        self.addCleanup(self.logger.removeHandler, self.handler)

    def texts_of(self, texts):
        module = self.module
        if hasattr(module, "_settlement_snapshot"):
            context = FakeContext(settle_texts=texts)
            visible, _image, read = module._settlement_snapshot(context)
            return visible, read
        raise AssertionError("模块缺少 _settlement_snapshot")

    def test_real_settlement_roi_texts_are_visible(self):
        visible, texts = self.texts_of(SETTLEMENT_TEXTS)
        self.assertTrue(visible)
        self.assertIn("扫荡成功", texts)

    def test_festival_page_texts_are_not_settlement(self):
        visible, texts = self.texts_of(FESTIVAL_TEXTS)
        self.assertFalse(visible, "祭典关卡页的「普通模式」不是结算页：%s" % (texts,))

    def test_main_interface_texts_are_not_settlement(self):
        visible, texts = self.texts_of(MAIN_TEXTS)
        self.assertFalse(visible, "主界面的「勘探指南/UID」不是结算页：%s" % (texts,))

    def test_one_char_ocr_jitter_is_tolerated(self):
        if not hasattr(self.module, "_settle_title_hit"):
            self.skipTest("改前版本没有 _settle_title_hit（红证预期）")
        self.assertTrue(self.module._settle_title_hit("扫荡成玏"))
        self.assertTrue(self.module._settle_title_hit("扫荡成功！"))

    def test_short_unrelated_text_is_rejected(self):
        if not hasattr(self.module, "_settle_title_hit"):
            self.skipTest("改前版本没有 _settle_title_hit（红证预期）")
        for text in ("扫荡", "成功", "普通", ""):
            self.assertFalse(self.module._settle_title_hit(text), text)

    def test_settlement_visible_uses_title_judgement(self):
        context = FakeContext(settle_texts=MAIN_TEXTS)
        self.assertFalse(self.module._settlement_visible(context))
        context = FakeContext(settle_texts=SETTLEMENT_TEXTS)
        self.assertTrue(self.module._settlement_visible(context))

    def test_page_layer_never_calls_main_menu_settlement(self):
        if not hasattr(self.module, "_page_layer"):
            self.skipTest("模块缺少 _page_layer")
        context = FakeContext(settle_texts=MAIN_TEXTS)
        self.assertNotEqual("settlement", self.module._page_layer(context))
        context = FakeContext(settle_texts=FESTIVAL_TEXTS, festival_texts=FESTIVAL_TEXTS)
        self.assertEqual("festival", self.module._page_layer(context))
        context = FakeContext(settle_texts=SETTLEMENT_TEXTS)
        self.assertEqual("settlement", self.module._page_layer(context))


if __name__ == "__main__":
    unittest.main()
