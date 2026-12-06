# -*- coding: utf-8 -*-
"""角斗场 pipeline 里 CLEAR 通关章识别节点与推关出边的静态契约。

只读 assets/resource 下的 JSON 与模板图，不加载 MaaFramework、不连设备。
"""

from __future__ import annotations

import json
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "角斗场.json"
IMAGE_ROOT = ROOT / "assets" / "resource" / "image"

CLEAR_STAMP_NODE = "角斗场_通关章识别"
CLEAR_STAMP_TEMPLATE = "jdc/jdc_clear_stamp.png"
ROUTE_PUSH_NODE = "模拟军演_角斗场_推关"

ROUTE_PUSH_EXPECTED_NEXT = [
    "模拟军演_角斗场_全部领取",
    "模拟军演_角斗场_战斗失败",
    "模拟军演_角斗场_战斗胜利_等待"
]

ROUTE_PUSH_EXPECTED_ON_ERROR = [
    "模拟军演_角斗场_编队入口",
    "模拟军演_角斗场_全部领取"
]


def _load_pipeline():
    with open(PIPELINE, encoding="utf-8") as handle:
        return json.load(handle)


def _recognition_type(node):
    """兼容新式 {"recognition": {"type": ...}} 与旧式平铺 "recognition": "OCR"。"""
    recognition = node.get("recognition")

    if isinstance(recognition, dict):
        return recognition.get("type")

    if isinstance(recognition, str):
        return recognition

    return None


def _recognition_param(node):
    recognition = node.get("recognition")

    if isinstance(recognition, dict):
        param = recognition.get("param")

        if isinstance(param, dict):
            return param

    return node


def _png_size(path):
    """最小 PNG 解析：IHDR 宽高在文件第 16..24 字节。"""
    with open(path, "rb") as handle:
        head = handle.read(24)

    if head[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError(f"不是 PNG：{path}")

    width, height = struct.unpack(">II", head[16:24])
    return width, height


class ClearStampNodeTest(unittest.TestCase):
    """P-139 的通关章节点：ColorMatch（青蓝像素计数），且阈值由实测数据定住。

    为什么不是 TemplateMatch：live-1512 的 9 个真章上，54x54 模板分数只有
    0.395~0.981（裁片带了卡面立绘），而空格位条纹背景误检最高 0.874，
    分不开 —— 详见 .tmp/p139-color/probe.py 与台账 P-139。

    为什么 count 必须是整数：MaaFramework 的 ColorMatch.count 是「像素点最低
    数量」，写成 [min,max] 数组会让整包资源加载失败（台账 P-020）。
    """

    @classmethod
    def setUpClass(cls):
        cls.pipeline = _load_pipeline()

    def test_clear_stamp_node_is_colormatch(self):
        self.assertIn(
            CLEAR_STAMP_NODE,
            self.pipeline,
            "角斗场.json 里缺少 CLEAR 通关章识别节点"
        )

        node = self.pipeline[CLEAR_STAMP_NODE]
        recognition = _recognition_type(node)

        self.assertEqual(
            recognition,
            "ColorMatch",
            "通关章识别必须用 ColorMatch；改回 TemplateMatch 会回到"
            "「真章 0.395~0.981、背景误检 0.874」分不开的状态"
        )
        self.assertNotEqual(recognition, "DirectHit")

        param = _recognition_param(node)

        self.assertEqual(param.get("method"), 4, "method=4 即 RGB，颜色区间按 R,G,B 给")

        for key in ("lower", "upper"):
            bounds = param.get(key)
            self.assertIsInstance(bounds, list, f"{key} 必须是数组")
            self.assertEqual(len(bounds), 3, f"{key} 是 RGB 三通道，长度必须为 3")
            for value in bounds:
                self.assertIsInstance(value, int, f"{key} 的元素必须是整数")

        lower = param["lower"]
        upper = param["upper"]

        # 青蓝判据：R∈[0,170]、G/B 下限 151、上限 255（闭区间）
        self.assertEqual(lower, [0, 151, 151], "颜色下限被改了，需重新跑 .tmp/p139-color/probe.py")
        self.assertEqual(upper, [170, 255, 255], "颜色上限被改了，需重新跑 .tmp/p139-color/probe.py")

    def test_clear_stamp_count_is_integer_with_measured_margin(self):
        """count=710 来自 58 个关卡列表页帧：带章 1019~1589、不带章最大 468。"""
        node = self.pipeline[CLEAR_STAMP_NODE]
        count = _recognition_param(node).get("count")

        self.assertIsInstance(count, int, "count 必须是整数（不是数组，也不是布尔）")
        self.assertNotIsInstance(count, bool)

        self.assertGreaterEqual(
            count,
            600,
            "count 低于 600 会命中卡面青蓝高光（实测不带章窗口最大 468）"
        )
        self.assertLessEqual(
            count,
            1000,
            "count 高于 1000 会让弱章（实测最低 1019）漏检，fail-closed 变成永远失败"
        )
        self.assertEqual(count, 710)

        self.assertFalse(
            _recognition_param(node).get("connected", False),
            "connected=true 只数最大连通块，而真章被 CLEAR 字样/立绘切碎，会漏检"
        )

    def test_clear_stamp_node_is_not_a_dispatcher(self):
        node = self.pipeline[CLEAR_STAMP_NODE]

        self.assertNotIn(
            "next",
            node,
            "通关章节点只做识别，不加 next，避免变成盲点分流器"
        )
        self.assertNotIn("on_error", node)

    def test_clear_stamp_template_asset_still_present(self):
        """模板图不再被节点引用，但作为取证产物与回退资产保留，四副本必须同步。"""
        image_path = IMAGE_ROOT / CLEAR_STAMP_TEMPLATE

        self.assertTrue(image_path.is_file(), f"模板图不存在：{image_path}")

        width, height = _png_size(image_path)

        self.assertGreaterEqual(width, 20)
        self.assertGreaterEqual(height, 20)


class RoutePushExitTest(unittest.TestCase):
    """P-138 / P-139 改的是 agent 内部取证顺序，推关节点的三个出口不许被顺手放宽。"""

    @classmethod
    def setUpClass(cls):
        cls.pipeline = _load_pipeline()

    def test_route_push_has_no_duplicate_enter_evidence(self):
        node = self.pipeline[ROUTE_PUSH_NODE]

        self.assertEqual(
            node.get("next"),
            ROUTE_PUSH_EXPECTED_NEXT,
            "推关节点的 next 三出口被改了：进战取证失败不许靠兜底 next 掩盖"
        )
        self.assertEqual(node.get("on_error"), ROUTE_PUSH_EXPECTED_ON_ERROR)

        for target in ROUTE_PUSH_EXPECTED_NEXT + ROUTE_PUSH_EXPECTED_ON_ERROR:
            self.assertTrue(
                target.startswith("模拟军演_角斗场_"),
                f"出边目标不该指向别的界面：{target}"
            )

    def test_route_push_enters_through_agent_action(self):
        node = self.pipeline[ROUTE_PUSH_NODE]
        action = node.get("action")

        if isinstance(action, dict):
            self.assertEqual(action.get("type"), "Custom")
            self.assertEqual(
                action.get("param", {}).get("custom_action"),
                "jdc_route_push"
            )
        else:
            self.assertEqual(action, "Custom")
            self.assertEqual(node.get("custom_action"), "jdc_route_push")


if __name__ == "__main__":
    unittest.main()
