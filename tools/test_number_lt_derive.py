# -*- coding: utf-8 -*-
"""number_lt 自定义识别的 strict / derive 契约测试（P-159）。

背景：香川大典买入场券时「数量」用 number_lt 读 roi [850,405,50,40]，读不出就按未命中
处理 → 直接走 券_确认购买，按 1 张买而不是用户要的张数（静默少买，见 docs/问题登记.md P-159）。
修法：number_lt 增两个可选参数，缺省时行为一字不改；
- strict: true → 气泡数字与 derive 都读不出时，先 diag.notify(warn) 再 raise；
- derive: {"total_roi": [...], "unit_price": N} → 改读「合计」ROI，按 合计 ÷ 单价 反推张数，
  只有单价>0 且整除才算数（实测帧 xc-05 合计15/数量1、xc-06 合计330/数量22 ⇒ 单价 15）。

本文件锁死：
1. _derive_count 纯函数语义（整除/不整除/None/单价0）；
2. 气泡数字优先（source=ocr），derive 只在气泡读不出时兜底（source=derive）；
3. derive 的反推值同样要过 threshold（不小于阈值仍算未命中）；
4. strict 的失败顺序：先 diag.notify(level="warn") 恰好一次，再 raise RuntimeError；
   非 strict 时零副作用 return None（与历史行为一致，不 notify、不 raise）；
5. pipeline 静态形状：两节点 param 带 strict/derive、on_error 指向 券_数量未确认，
   该失败节点是 DirectHit + Custom task_fail 终态、cleanup_entry 正确；
6. interface.json 的「指定张数」两条 override 也带 strict/derive（MaaFW 的
   custom_recognition_param 是整体替换，不在 interface 里写就等于运行时被覆盖丢失）。

全部离线：context/argv 都是假对象，不做任何真实 OCR。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "agent"
MODULE_PATH = AGENT_DIR / "number_lt.py"
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "活动-香川大典.json"
INTERFACE = ROOT / "assets" / "interface.json"

# 香川券购买面板实测坐标（帧 xc-05 / xc-06）
BUBBLE_ROI = [850, 405, 50, 40]
TOTAL_ROI = [880, 470, 120, 34]
UNIT_PRICE = 15
DERIVE_PARAM = {"total_roi": TOTAL_ROI, "unit_price": UNIT_PRICE}

# pipeline 里必须带 strict/derive 的两个数量判定节点
CONFIGURED_NODES = ["香川大典_券_上限判定", "香川大典_券_加数量判定"]
FAIL_NODE = "香川大典_券_数量未确认"
EXPECTED_PARAM = {
    "threshold": 1,
    "roi": [850, 405, 50, 40],
    "strict": True,
    "derive": {"total_roi": [880, 470, 120, 34], "unit_price": 15},
}

# 必须保持原样（本轮不许动）的第三个 number_lt 节点：体力判定
UNTOUCHED_NODE = "香川大典_券_体力判定"
UNTOUCHED_PARAM = {"threshold": 15, "roi": [1000, 20, 105, 55]}

# lead 已批准：任务内 task_fail 节点 8 -> 9（新增 券_数量未确认）
EXPECTED_TASK_FAIL_COUNT = 9


def _install_maa_stub():
    """number_lt 依赖 maa 的 AgentServer / CustomRecognition，测试里必须 stub。"""
    maa = types.ModuleType("maa")
    agent = types.ModuleType("maa.agent")
    agent_server = types.ModuleType("maa.agent.agent_server")
    custom_recognition = types.ModuleType("maa.custom_recognition")

    class AgentServer:
        @staticmethod
        def custom_recognition(name):
            def decorator(cls):
                cls.recognition_name = name
                return cls

            return decorator

    class _StubAnalyzeResult:
        def __init__(self, box=None, detail=None):
            self.box = box
            self.detail = detail if detail is not None else {}

    class CustomRecognition:
        AnalyzeResult = _StubAnalyzeResult

    agent_server.AgentServer = AgentServer
    custom_recognition.CustomRecognition = CustomRecognition
    agent.agent_server = agent_server
    maa.agent = agent
    maa.custom_recognition = custom_recognition

    sys.modules["maa"] = maa
    sys.modules["maa.agent"] = agent
    sys.modules["maa.agent.agent_server"] = agent_server
    sys.modules["maa.custom_recognition"] = custom_recognition


def _load_module():
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))

    spec = importlib.util.spec_from_file_location("number_lt_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeBest:
    def __init__(self, text):
        self.text = text


class _FakeReco:
    def __init__(self, text):
        self.best_result = _FakeBest(text) if text is not None else None


class _FakeContext:
    """run_recognition 按 roi 查打桩文本；texts 里没有的 roi 视为读不到。"""

    def __init__(self, pairs=None):
        self.texts = {tuple(roi): text for roi, text in (pairs or [])}
        self.calls = []

    def run_recognition(self, node_name, image, pipeline_override=None):
        roi = tuple(pipeline_override[node_name]["roi"])
        self.calls.append((node_name, roi))
        return _FakeReco(self.texts.get(roi))


class _FakeArgv:
    def __init__(self, param, roi=None):
        if param is None:
            self.custom_recognition_param = None
        else:
            self.custom_recognition_param = json.dumps(param, ensure_ascii=False)
        self.image = object()
        # roi=None 表示节点没给 roi，交给被测模块走自己的默认值
        self.roi = list(roi) if roi is not None else None


class _NotifyRecorder:
    """记下 diag.notify 的每一次调用（顺序、文本、level）。"""

    def __init__(self):
        self.calls = []

    def __call__(self, message, level="warn"):
        self.calls.append((message, level))


def _load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _load_all_pipelines():
    index = {}
    for path in sorted((ROOT / "assets" / "resource" / "pipeline").rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            for name, node in data.items():
                if isinstance(node, dict):
                    index[name] = node
    return index


class NumberLtDeriveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.module = _load_module()
        cls.recognizer = cls.module.NumberLessThan()

    # ---- 工具：跑一次 analyze，顺带把 diag.notify 换成记录器 ----

    def _capture_notify(self):
        recorder = _NotifyRecorder()
        original = self.module.diag.notify
        self.module.diag.notify = recorder
        self.addCleanup(setattr, self.module.diag, "notify", original)
        return recorder

    def _analyze(self, param, texts=None, roi=None):
        context = _FakeContext(texts)
        result = self.recognizer.analyze(context, _FakeArgv(param, roi=roi))
        return result, context

    # ---- ① 纯函数语义 ----

    def test_derive_count_pure_function(self):
        derive = self.module._derive_count
        self.assertEqual(derive(330, 15), 22)
        self.assertEqual(derive(15, 15), 1)
        self.assertIsNone(derive(331, 15))
        self.assertIsNone(derive(None, 15))
        self.assertIsNone(derive(330, None))
        self.assertIsNone(derive(330, 0))
        self.assertIsNone(derive(330, -15))
        self.assertIsNone(derive(-30, 15))
        # 字符串输入（JSON 里 unit_price 常写成数字，这里只保证不炸）
        self.assertEqual(derive("330", "15"), 22)

    # ---- ② 气泡数字优先 ----

    def test_bubble_number_hits_with_source_ocr(self):
        result, context = self._analyze(
            {"threshold": 5, "roi": BUBBLE_ROI}, texts=[(BUBBLE_ROI, "3")]
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.detail["value"], 3)
        self.assertEqual(result.detail["source"], "ocr")
        self.assertEqual(tuple(result.box), tuple(BUBBLE_ROI))
        # 气泡读到了就不该再去读合计
        self.assertEqual([call[1] for call in context.calls], [tuple(BUBBLE_ROI)])

    # ---- ③ 气泡读不出 → 合计 ÷ 单价 反推 ----

    def test_derive_from_total_when_bubble_unreadable(self):
        result, context = self._analyze(
            {"threshold": 25, "roi": BUBBLE_ROI, "derive": DERIVE_PARAM},
            texts=[(TOTAL_ROI, "·330")],
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.detail["value"], 22)
        self.assertEqual(result.detail["source"], "derive")
        # 两次 OCR：先气泡、再合计
        self.assertEqual(
            [call[1] for call in context.calls],
            [tuple(BUBBLE_ROI), tuple(TOTAL_ROI)],
        )

    # ---- ④ 合计不整除 + strict → 先 warn 再 raise ----

    def test_derive_not_divisible_raises_when_strict(self):
        recorder = self._capture_notify()
        with self.assertRaises(RuntimeError):
            self._analyze(
                {
                    "threshold": 25,
                    "roi": BUBBLE_ROI,
                    "strict": True,
                    "derive": DERIVE_PARAM,
                },
                texts=[(TOTAL_ROI, "·331")],
            )
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(recorder.calls[0][1], "warn")

    # ---- ⑤ 同场景非 strict → return None 且零副作用 ----

    def test_derive_not_divisible_returns_none_without_strict(self):
        recorder = self._capture_notify()
        result, context = self._analyze(
            {"threshold": 25, "roi": BUBBLE_ROI, "derive": DERIVE_PARAM},
            texts=[(TOTAL_ROI, "·331")],
        )
        self.assertIsNone(result)
        self.assertEqual(recorder.calls, [])
        # 仍然两条通道都试过了（气泡 + 合计），不是没读就放弃
        self.assertEqual(
            [call[1] for call in context.calls],
            [tuple(BUBBLE_ROI), tuple(TOTAL_ROI)],
        )

    # ---- ⑥ strict 双通道都失败：notify 恰好一次（warn）且在 raise 之前 ----

    def test_strict_notifies_warn_once_before_raise(self):
        recorder = self._capture_notify()
        with self.assertRaises(RuntimeError):
            self._analyze(
                {
                    "threshold": 25,
                    "roi": BUBBLE_ROI,
                    "strict": True,
                    "derive": DERIVE_PARAM,
                },
                texts=[],
            )
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(recorder.calls[0][1], "warn")
        self.assertIn("读不出", recorder.calls[0][0])

    # ---- ⑦ 无 strict 无 derive：与现存行为完全一致 ----

    def test_defaults_unchanged_without_strict_and_derive(self):
        recorder = self._capture_notify()
        result, context = self._analyze({"roi": BUBBLE_ROI}, texts=[])
        self.assertIsNone(result)
        self.assertEqual(recorder.calls, [])
        # 只跑一次气泡 OCR，不去读合计
        self.assertEqual([call[1] for call in context.calls], [tuple(BUBBLE_ROI)])

        # 默认 roi / 默认 threshold=11 也保持历史语义
        default_roi = [130, 370, 36, 44]
        result, _context = self._analyze(None, texts=[(default_roi, "9")])
        self.assertIsNotNone(result)
        self.assertEqual(result.detail["value"], 9)
        self.assertEqual(result.detail["source"], "ocr")

    # ---- ⑧ 反推值同样要过 threshold ----

    def test_derived_value_still_respects_threshold(self):
        result, _context = self._analyze(
            {"threshold": 5, "roi": BUBBLE_ROI, "derive": DERIVE_PARAM},
            texts=[(TOTAL_ROI, "·330")],
        )
        self.assertIsNone(result)

    # ---- ⑨ pipeline 静态形状 ----

    def test_pipeline_number_lt_nodes_carry_strict_and_derive(self):
        data = _load_json(PIPELINE)
        for name in CONFIGURED_NODES:
            with self.subTest(node=name):
                node = data[name]
                self.assertEqual(node.get("recognition"), "Custom", name)
                self.assertEqual(node.get("custom_recognition"), "number_lt", name)
                param = node.get("custom_recognition_param")
                self.assertEqual(param, EXPECTED_PARAM, name)
                self.assertEqual(
                    [target for target in (node.get("on_error") or [])],
                    [FAIL_NODE],
                    name,
                )
                # threshold / roi 不许被顺手改动
                self.assertEqual(param["threshold"], 1, name)
                self.assertEqual(param["roi"], [850, 405, 50, 40], name)

    def test_untouched_middle_stamina_node_keeps_old_param(self):
        data = _load_json(PIPELINE)
        node = data[UNTOUCHED_NODE]
        self.assertEqual(node.get("custom_recognition_param"), UNTOUCHED_PARAM)
        self.assertNotIn("strict", node)
        self.assertNotIn("derive", node)

    def test_pipeline_failure_node_is_terminal_task_fail(self):
        data = _load_json(PIPELINE)
        index = _load_all_pipelines()
        self.assertIn(FAIL_NODE, data)
        node = data[FAIL_NODE]
        self.assertEqual(node.get("recognition"), "DirectHit", FAIL_NODE)
        self.assertEqual(node.get("action"), "Custom", FAIL_NODE)
        self.assertEqual(node.get("custom_action"), "task_fail", FAIL_NODE)
        param = node.get("custom_action_param") or {}
        self.assertIn("数量读不出", param.get("reason") or "", FAIL_NODE)
        self.assertIn("误买", param.get("reason") or "", FAIL_NODE)
        self.assertEqual(param.get("cleanup_entry"), "通用_回主界面并结束", FAIL_NODE)
        self.assertIn(param.get("cleanup_entry"), index, FAIL_NODE)
        self.assertEqual(node.get("timeout"), 10000, FAIL_NODE)
        self.assertTrue(node.get("focus"), FAIL_NODE)
        self.assertEqual(node.get("next") or [], [], FAIL_NODE)
        self.assertEqual(node.get("on_error") or [], [], FAIL_NODE)
        self.assertNotIn("post_delay", node, FAIL_NODE)

        fail_nodes = sorted(
            name
            for name, value in data.items()
            if isinstance(value, dict)
            and value.get("action") == "Custom"
            and value.get("custom_action") == "task_fail"
        )
        self.assertEqual(
            len(fail_nodes), EXPECTED_TASK_FAIL_COUNT, "task_fail 节点数变了：" + str(fail_nodes)
        )
        self.assertIn(FAIL_NODE, fail_nodes)

    # ---- ⑩ interface 静态断言（json 加载，不 grep 字符串） ----

    def test_interface_overrides_carry_strict_and_derive(self):
        interface = _load_json(INTERFACE)
        option = interface["option"]["香川大典_入场券购买"]
        cases = option["cases"]
        self.assertEqual([case.get("name") for case in cases], ["不购买", "全体力购买", "指定张数"])
        override = cases[2]["pipeline_override"]
        for name in CONFIGURED_NODES:
            with self.subTest(node=name):
                self.assertIn(name, override, name)
                param = override[name]["custom_recognition_param"]
                # threshold 仍是占位符、roi 不变（MaaFW 运行时才替换 {张数}）
                self.assertEqual(param.get("threshold"), "{张数}", name)
                self.assertEqual(param.get("roi"), [850, 405, 50, 40], name)
                self.assertIs(param.get("strict"), True, name)
                self.assertEqual(param.get("derive"), DERIVE_PARAM, name)
                # 整体替换语义：override 里不许漏掉 roi/threshold
                self.assertEqual(set(param), {"threshold", "roi", "strict", "derive"}, name)


if __name__ == "__main__":
    unittest.main()
