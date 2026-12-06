# -*- coding: utf-8 -*-
"""构建票数量 OCR 离线回归：恢复普通 OCR，同时保持数量与交付安全闸。"""
from __future__ import annotations

import json
import re
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "基建.json"
TICKETS = {6, 8, 10, 16, 18}


def _module_with(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def _load_infra_order():
    class AgentServer:
        @staticmethod
        def custom_action(_name):
            return lambda obj: obj

        @staticmethod
        def custom_recognition(_name):
            return lambda obj: obj

    class CustomAction:
        pass

    class CustomRecognition:
        class AnalyzeResult:
            def __init__(self, **kwargs):
                self.__dict__.update(kwargs)

    pipeline = _module_with("maa.pipeline", JRecognitionType=object, JTemplateMatch=object)
    stubs = {
        "maa": _module_with("maa"),
        "maa.agent": _module_with("maa.agent"),
        "maa.agent.agent_server": _module_with("maa.agent.agent_server", AgentServer=AgentServer),
        "maa.custom_action": _module_with("maa.custom_action", CustomAction=CustomAction),
        "maa.custom_recognition": _module_with("maa.custom_recognition", CustomRecognition=CustomRecognition),
        "maa.pipeline": pipeline,
        "diag": _module_with("diag", fail=lambda *a, **k: None),
        "infra_mood": _module_with("infra_mood", REF_W=1280, REF_H=720),
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.path.insert(0, str(ROOT / "agent"))
    try:
        sys.modules.update(stubs)
        spec = __import__("importlib.util", fromlist=["spec_from_file_location"])
        loader = spec.spec_from_file_location("_infra_order_under_test", ROOT / "agent" / "infra_order.py")
        module = spec.module_from_spec(loader)
        sys.modules[loader.name] = module
        loader.loader.exec_module(module)
        return module
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
        sys.path.remove(str(ROOT / "agent"))


class BuildTicketOcrTest(unittest.TestCase):
    def setUp(self):
        self.pipeline = json.loads(PIPELINE.read_text(encoding="utf-8"))

    def test_all_ticket_nodes_use_per_card_recognition_and_preserve_action(self):
        for amount in sorted(TICKETS):
            with self.subTest(amount=amount):
                node = self.pipeline[f"基建_构建票{amount}_可交付"]
                recognition = node["recognition"]
                self.assertEqual(recognition["type"], "Custom")
                self.assertEqual(recognition["param"]["custom_recognition"], "infra_build_ticket")
                self.assertEqual(recognition["param"]["custom_recognition_param"]["amount"], amount)
                self.assertEqual(node["action"]["param"]["custom_action"], "infra_deliver_order")


class BuildTicketFailClosedTest(unittest.TestCase):
    def test_missing_box_does_not_click_or_create_pending_delivery(self):
        infra_order = _load_infra_order()
        infra_order._PENDING.clear()

        class Context:
            def __init__(self):
                self.clicks = []

        context = Context()
        argv = types.SimpleNamespace(node_name="ticket-test", box=None, custom_action_param={"kind": "build"})
        self.assertFalse(infra_order.InfraDeliverOrderAction().run(context, argv))
        self.assertEqual(context.clicks, [])
        self.assertEqual(infra_order._PENDING, {})



class BuildTicketPerCardRecognitionTest(unittest.TestCase):
    def setUp(self):
        self.module = _load_infra_order()
        self.pipeline = json.loads(PIPELINE.read_text(encoding="utf-8"))
        self.recognition = self.module.InfraBuildTicketRecognition()
        self.image = __import__("numpy").zeros((720, 1280, 3), dtype="uint8")
        self.argv = types.SimpleNamespace(image=self.image, roi=None, custom_recognition_param={"amount": 10})

    def _run_case(self, icons, ocr_by_x, buttons):
        module = self.module
        original_match_all = module._match_template_all
        original_ocr_results = module._ocr_results
        original_match = module._match_template
        by_template = icons if isinstance(icons, dict) else None
        module._match_template_all = (
            lambda _ctx, _image, template, _roi, _threshold: by_template.get(template, [])
            if by_template is not None else icons
        )
        module._ocr_results = lambda _ctx, _image, roi: [ocr_by_x[roi[0]]] if roi[0] in ocr_by_x else []
        module._match_template = lambda _ctx, _image, _template, roi, _threshold: buttons.get(roi[0])
        try:
            return self.recognition.analyze(types.SimpleNamespace(), self.argv)
        finally:
            module._match_template_all = original_match_all
            module._ocr_results = original_ocr_results
            module._match_template = original_match

    def test_skips_wrong_first_card_and_returns_second_full_match_button(self):
        result = self._run_case([[300, 150, 40, 40], [600, 250, 40, 40]], {183: ("X8", [200, 290, 30, 18]), 483: ("X10", [500, 390, 30, 18])}, {466: [612, 430, 193, 35]})
        self.assertEqual(tuple(result.box), (612, 430, 193, 35))

    def test_no_matching_amount_returns_no_hit(self):
        self.assertIsNone(self._run_case([[300, 150, 40, 40]], {183: ("X8", [200, 290, 30, 18])}, {166: [320, 370, 20, 20]}))

    def test_button_search_roi_is_card_relative_and_template_fits(self):
        result = self._run_case([[300, 150, 40, 40]], {183: ("X10", [200, 290, 30, 18])}, {166: [205, 330, 193, 35]})
        self.assertEqual(tuple(result.box), (205, 330, 193, 35))

    def test_missing_button_returns_no_hit(self):
        self.assertIsNone(self._run_case([[300, 150, 40, 40]], {183: ("X10", [200, 290, 30, 18])}, {}))

    def test_missing_or_ambiguous_ocr_returns_no_hit(self):
        for text in ("", "X10 X10", "X10�"):
            with self.subTest(text=text):
                self.assertIsNone(self._run_case([[300, 150, 40, 40]], {183: (text, [200, 290, 30, 18])}, {166: [320, 370, 20, 20]}))

    def test_two_full_matches_return_no_hit(self):
        self.assertIsNone(self._run_case([[300, 150, 40, 40], [600, 250, 40, 40]], {183: ("X10", [200, 290, 30, 18]), 483: ("X10", [500, 390, 30, 18])}, {166: [320, 370, 20, 20], 466: [620, 510, 20, 20]}))

    def test_duplicate_template_boxes_are_counted_once(self):
        icon = [300, 150, 40, 40]
        boxes = {
            self.module.BUILD_TICKET_ICON_TEMPLATES[0]: [icon],
            self.module.BUILD_TICKET_ICON_TEMPLATES[1]: [icon],
        }
        result = self._run_case(boxes, {183: ("X10", [200, 290, 30, 18])}, {166: [320, 370, 20, 20]})
        self.assertEqual(tuple(result.box), (320, 370, 20, 20))

    def test_cross_template_standard_and_gold_same_card_deduplicates(self):
        boxes = {
            self.module.BUILD_TICKET_ICON_TEMPLATES[0]: [[1091, 134, 72, 79]],
            self.module.BUILD_TICKET_ICON_TEMPLATES[1]: [[1093, 142, 69, 66]],
        }
        result = self._run_case(boxes, {974: ("X10", [1031, 292, 36, 17]), 976: ("X10", [1033, 293, 33, 16])}, {957: [975, 335, 193, 35], 959: [975, 335, 193, 35]})
        self.assertEqual(tuple(result.box), (975, 335, 193, 35))

    def test_cross_template_distinct_cards_sharing_button_are_ambiguous(self):
        boxes = {
            self.module.BUILD_TICKET_ICON_TEMPLATES[0]: [[1091, 134, 72, 79]],
            self.module.BUILD_TICKET_ICON_TEMPLATES[1]: [[1109, 134, 69, 66]],
        }
        result = self._run_case(boxes, {974: ("X10", [1031, 292, 36, 17]), 992: ("X10", [1049, 292, 33, 16])}, {957: [975, 335, 193, 35], 975: [975, 335, 193, 35]})
        self.assertIsNone(result)

    def test_exact_cross_template_icon_amount_and_button_deduplicates(self):
        icon = [1091, 134, 72, 79]
        boxes = {
            self.module.BUILD_TICKET_ICON_TEMPLATES[0]: [icon],
            self.module.BUILD_TICKET_ICON_TEMPLATES[1]: [icon],
        }
        result = self._run_case(boxes, {974: ("X10", [1031, 292, 36, 17])}, {957: [975, 335, 193, 35]})
        self.assertEqual(tuple(result.box), (975, 335, 193, 35))

    def test_same_template_high_overlap_candidates_sharing_button_are_ambiguous(self):
        boxes = {
            self.module.BUILD_TICKET_ICON_TEMPLATES[0]: [[1091, 134, 72, 79], [1109, 134, 69, 66]],
        }
        result = self._run_case(boxes, {974: ("X10", [1031, 292, 36, 17]), 992: ("X10", [1049, 292, 33, 16])}, {957: [975, 335, 193, 35], 975: [975, 335, 193, 35]})
        self.assertIsNone(result)

    def test_adjacent_cards_same_button_box_are_not_collapsed(self):
        boxes = [[1091, 134, 72, 79], [1125, 138, 69, 66]]
        result = self._run_case(boxes, {974: ("X10", [1031, 292, 36, 17]), 1008: ("X10", [1065, 296, 33, 16])}, {957: [975, 335, 193, 35], 991: [975, 335, 193, 35]})
        self.assertIsNone(result)

    def test_high_overlap_distinct_cards_sharing_button_box_are_not_collapsed(self):
        boxes = [[1091, 134, 72, 79], [1109, 134, 69, 66]]
        self.assertGreaterEqual(self.module._box_iou(*boxes), 0.5)
        result = self._run_case(boxes, {974: ("X10", [1031, 292, 36, 17]), 992: ("X10", [1049, 292, 33, 16])}, {957: [975, 335, 193, 35], 975: [975, 335, 193, 35]})
        self.assertIsNone(result)

    def test_16_9_scaled_roi_is_clamped_and_empty_roi_fails_closed(self):
        self.image = __import__("numpy").zeros((1080, 1920, 3), dtype="uint8")
        self.assertIsNone(self.module._card_offset_roi([1900, 1050, 40, 40], [100, 100, 20, 20], self.image))
        self.assertEqual(self.module._card_offset_roi([1900, 1050, 40, 40], [-13, -35, 31, 20], self.image), [1880, 998, 40, 70])

    def test_roi_offset_scales_independent_axes(self):
        image = __import__("numpy").zeros((900, 1600, 3), dtype="uint8")
        self.assertEqual(self.module._card_offset_roi([400, 300, 40, 20], [-13, 35, 31, 59], image), [384, 344, 79, 94])

    def test_deliver_action_clicks_center_of_returned_button_box(self):
        module = self.module
        clicks = []
        original_title, original_click = module._read_title, module._click
        original_sleep = module.time.sleep
        module._read_title = lambda _ctx: {"raw": "朋友订单库 1/3", "compact": "朋友订单库1/3", "counter": (1, 3)}
        module._click = lambda _ctx, point: clicks.append(point)
        argv = types.SimpleNamespace(node_name="ticket-test", box=(612, 430, 80, 28), custom_action_param={"kind": "build"})
        try:
            self.assertTrue(module.InfraDeliverOrderAction().run(types.SimpleNamespace(), argv))
            self.assertEqual(clicks, [(652, 444)])
            self.assertEqual(module._PENDING["box"], [612, 430, 80, 28])
        finally:
            module._read_title, module._click = original_title, original_click
            module.time.sleep = original_sleep
            module._PENDING.clear()

    def test_all_ticket_nodes_use_registered_per_card_custom_recognition(self):
        for amount in sorted(TICKETS):
            with self.subTest(amount=amount):
                node = self.pipeline[f"基建_构建票{amount}_可交付"]
                self.assertEqual(node["recognition"]["type"], "Custom")
                self.assertEqual(node["recognition"]["param"]["custom_recognition"], "infra_build_ticket")
                self.assertEqual(node["recognition"]["param"]["custom_recognition_param"]["amount"], amount)
                self.assertEqual(node["action"]["param"]["custom_action"], "infra_deliver_order")


if __name__ == "__main__":
    unittest.main()
