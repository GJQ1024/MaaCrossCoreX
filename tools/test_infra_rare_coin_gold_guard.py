# -*- coding: utf-8 -*-
"""P-276: rare coin delivery requires same-card icon, gold header, label and button."""
from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path
from PIL import Image
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
PIPELINE = ROOT / "assets/resource/pipeline/base/基建.json"
FIXTURES = ROOT / "tools/fixtures/infra_order"
FRAME_A = FIXTURES / "frame_a_rare_and_normal.png"
FRAME_B = FIXTURES / "frame_b_no_rare.png"
EXPECTED_BUTTON = [295, 335, 193, 35]


def _module(name, **attrs):
    result = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(result, key, value)
    return result


def _load_infra_order():
    class AgentServer:
        @staticmethod
        def custom_action(_name): return lambda obj: obj
        @staticmethod
        def custom_recognition(_name): return lambda obj: obj

    class CustomAction: pass
    class CustomRecognition:
        class AnalyzeResult:
            def __init__(self, **kwargs): self.__dict__.update(kwargs)

    stubs = {
        "maa": _module("maa"), "maa.agent": _module("maa.agent"),
        "maa.agent.agent_server": _module("maa.agent.agent_server", AgentServer=AgentServer),
        "maa.custom_action": _module("maa.custom_action", CustomAction=CustomAction),
        "maa.custom_recognition": _module("maa.custom_recognition", CustomRecognition=CustomRecognition),
        "maa.pipeline": _module("maa.pipeline", JRecognitionType=object, JTemplateMatch=object),
        "diag": _module("diag", fail=lambda *a, **k: None),
        "infra_mood": _module("infra_mood", REF_W=1280, REF_H=720),
    }
    saved = {key: sys.modules.get(key) for key in stubs}
    sys.path.insert(0, str(ROOT / "agent"))
    try:
        sys.modules.update(stubs)
        import importlib.util
        spec = importlib.util.spec_from_file_location("_p276_infra_order", ROOT / "agent/infra_order.py")
        loaded = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = loaded
        spec.loader.exec_module(loaded)
        return loaded
    finally:
        for key, old in saved.items():
            if old is None: sys.modules.pop(key, None)
            else: sys.modules[key] = old
        sys.path.remove(str(ROOT / "agent"))


class RareCoinGoldGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.np = __import__("numpy")

    def setUp(self):
        self.m = _load_infra_order()
        self.image = self._load_or_synthetic(FRAME_A, rare=True)
        self.frame_b = self._load_or_synthetic(FRAME_B, rare=False)
        self.gray = self.image.copy()
        # Frame A card 1 header crop at icon-relative [-130,-60,150,70].
        self.gray[90:160, 170:450] = (110, 110, 110)

    def _load_or_synthetic(self, path, rare):
        if path.is_file():
            return self.np.asarray(Image.open(path).convert("RGB"))[:, :, ::-1].copy()
        image = self.np.full((720, 1280, 3), 32, dtype=self.np.uint8)
        if rare:
            image[90:160, 170:450] = (20, 180, 230)
        return image

    def _run(self, recognizer, image=None, icons=None, rare_by_x=None, buttons=None):
        image = image if image is not None else self.image
        icons = icons if icons is not None else [[300, 150, 40, 40], [650, 150, 40, 40], [850, 150, 40, 40], [1000, 150, 40, 40], [1150, 150, 40, 40]]
        rare_by_x = rare_by_x if rare_by_x is not None else {170: [300, 100, 100, 40]}
        if icons[0] == [300, 150, 40, 40] and icons[1] == [650, 150, 40, 40] and rare_by_x == {170: [300, 100, 100, 40]}:
            rare_by_x[170] = [300, 100, 100, 40]
        buttons = buttons if buttons is not None else {290: EXPECTED_BUTTON}
        def match_all(_ctx, _image, template, _roi, _threshold):
            return icons if template == self.m.COIN_ICON_TEMPLATE else []
        def match_one(_ctx, _image, template, roi, _threshold):
            if template == self.m.RARE_COIN_TEMPLATE: return rare_by_x.get(roi[0])
            if template == self.m.DELIVER_BUTTON_TEMPLATE:
                return next((box for _x, box in buttons.items() if roi[0] <= _x <= roi[0] + roi[2]), None)
            return None
        with patch.object(self.m, "_match_template_all", side_effect=match_all), \
             patch.object(self.m, "_match_template", side_effect=match_one):
            return recognizer().analyze(types.SimpleNamespace(), types.SimpleNamespace(image=image, roi=None))

    def test_real_frame_a_icon_coordinates_classify_gold_and_normal_headers(self):
        rare_icon = [415, 143, 63, 62]
        normal_icon = [642, 447, 63, 62]
        self.assertEqual(self.m._card_offset_roi(rare_icon, [-125, -48, 132, -4], self.image), [290, 95, 195, 58])
        gold, ratio = self.m._is_gold_rare_card(self.image, rare_icon)
        self.assertTrue(gold)
        self.assertIsNotNone(ratio)
        self.assertGreaterEqual(ratio, 0.20)
        normal_gold, normal_ratio = self.m._is_gold_rare_card(self.image, normal_icon)
        self.assertFalse(normal_gold)
        self.assertIsNotNone(normal_ratio)
        # Recolor the adjacent region to verify card 1's gold ratio stays local.
        for color in ((110, 110, 110), (20, 180, 230)):
            with self.subTest(neighbor_color=color):
                adjacent = self.image.copy()
                adjacent[95:153, 485:520] = color
                self.assertEqual(self.m._is_gold_rare_card(adjacent, rare_icon), (gold, ratio))
        # Run both recognizers with actual coordinates from the 1280x720 fixture.
        rare_result = self._run(self.m.InfraRareCoinOrderRecognition, icons=[rare_icon],
                                rare_by_x={285: [295, 191, 100, 40]},
                                buttons={295: EXPECTED_BUTTON})
        normal_result = self._run(self.m.InfraCoinOrderRecognition, icons=[normal_icon],
                                  rare_by_x={}, buttons={508: [522, 639, 193, 35]})
        self.assertEqual(list(rare_result.box), [295, 335, 193, 35])
        self.assertEqual(list(normal_result.box), [522, 639, 193, 35])
        self.assertIsNone(self._run(self.m.InfraCoinOrderRecognition, icons=[rare_icon],
                                    rare_by_x={}, buttons={295: EXPECTED_BUTTON}))

    def test_frame_b_real_icon_coordinates_are_not_gold(self):
        for icon in ([642, 143, 63, 62], [868, 447, 63, 62]):
            with self.subTest(icon=icon):
                self.assertFalse(self.m._is_gold_rare_card(self.frame_b, icon)[0])
        self.assertIsNone(self._run(self.m.InfraRareCoinOrderRecognition, image=self.frame_b,
                                    icons=[[642,143,63,62],[868,447,63,62]],
                                    rare_by_x={}, buttons={}))

    def test_frame_a_rare_hit_only_card_one_delivery_button(self):
        image = self.np.full((720, 1280, 3), 32, dtype=self.np.uint8)
        image[90:160, 170:450] = (20, 180, 230)
        icons = [[300, 150, 40, 40], [650, 150, 40, 40], [850, 150, 40, 40], [1000, 150, 40, 40], [1150, 150, 40, 40]]
        result = self._run(self.m.InfraRareCoinOrderRecognition, image=image, icons=icons)
        self.assertEqual(list(result.box), EXPECTED_BUTTON)
        for icon in icons[1:]:
            self.assertIsNone(self._run(self.m.InfraRareCoinOrderRecognition, image=image, icons=[icon], rare_by_x={}, buttons={}))

    def test_gray_card_with_or_without_rare_label_is_rejected(self):
        for label in (True, False):
            with self.subTest(label=label):
                tags = {170: [300, 100, 100, 40]} if label else {}
                result = self._run(self.m.InfraRareCoinOrderRecognition, image=self.gray, rare_by_x=tags)
                self.assertIsNone(result)

    def test_gold_without_rare_label_fails_closed_for_both_recognizers(self):
        tags = {}
        self.assertIsNone(self._run(self.m.InfraRareCoinOrderRecognition, rare_by_x=tags))
        self.assertIsNone(self._run(self.m.InfraCoinOrderRecognition, rare_by_x=tags))

    def test_frame_b_has_no_rare_coin_delivery(self):
        self.assertIsNone(self._run(self.m.InfraRareCoinOrderRecognition, image=self.frame_b, icons=[[300,150,40,40],[650,150,40,40],[850,150,40,40],[1000,150,40,40],[1150,150,40,40]], rare_by_x={}, buttons={}))

    def test_cross_card_gold_icon_and_gray_button_never_combine(self):
        result = self._run(self.m.InfraRareCoinOrderRecognition,
                           icons=[[300, 150, 40, 40], [600, 150, 40, 40]],
                           rare_by_x={170: [300, 100, 100, 40]},
                           buttons={466: [700, 335, 193, 35]})
        self.assertIsNone(result)

    def test_matching_exception_non_bool_and_invalid_roi_fail_closed(self):
        for behavior in (RuntimeError("matcher"), "truthy", [2000, 2000, 10, 10]):
            with self.subTest(behavior=behavior):
                def broken(*_args):
                    if isinstance(behavior, Exception): raise behavior
                    return behavior
                with patch.object(self.m, "_match_template_all", return_value=[[300, 150, 40, 40]]), \
                     patch.object(self.m, "_match_template", side_effect=broken):
                    argv = types.SimpleNamespace(image=self.image, roi=None)
                    self.assertIsNone(self.m.InfraCoinOrderRecognition().analyze(types.SimpleNamespace(), argv))
                    self.assertIsNone(self.m.InfraRareCoinOrderRecognition().analyze(types.SimpleNamespace(), argv))

    def test_pipeline_rare_recognition_switch_preserves_delivery_routing(self):
        nodes = json.loads(PIPELINE.read_text(encoding="utf-8"))
        rare = nodes["基建_星币_可交付"]
        self.assertIsNot(rare.get("enabled"), False)
        self.assertEqual(rare["recognition"]["type"], "Custom")
        self.assertEqual(rare["recognition"]["param"]["custom_recognition"], "infra_rare_coin_order")
        self.assertEqual(rare["action"]["param"]["custom_action"], "infra_deliver_order")
        self.assertEqual(rare["action"]["param"]["custom_action_param"], {"kind": "coin", "variant": "rare", "reason": "基建_星币_可交付"})
        self.assertEqual(rare["next"], ["基建_自己交付是", "基建_自己交付否", "[JumpBack]子任务_获得物品"])
        self.assertIs(nodes["基建_星币_普通_可交付"].get("enabled"), False)


if __name__ == "__main__": unittest.main(verbosity=2)