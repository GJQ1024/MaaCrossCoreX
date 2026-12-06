from __future__ import annotations
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def load(rel):
    return json.loads((ROOT / rel).read_text(encoding="utf-8-sig"))

class DailyExplorationP278Test(unittest.TestCase):
    def test_interface_floor_contracts_and_no_orphan_option(self):
        interface = load("assets/interface.json")
        cases = {case["name"]: case for case in interface["option"]["关卡选择"]["cases"]}
        skill = cases["技能磨砺（技能书）"]
        self.assertEqual(skill["pipeline_override"]["每日探索_第几层"]["expected"], "第5层")
        self.assertEqual(skill["option"], ["第几层（1-5）"])
        for name in ("星币开采（星币）", "技术解析（技术点）"):
            case = cases[name]
            self.assertEqual(case["pipeline_override"]["每日探索-选择2"]["next"], ["每日探索_第几层", "每日探索_第几层_下滑", "每日探索_第几层_上滑"])
            self.assertEqual(case["pipeline_override"]["每日探索_第几层"]["expected"], "第7层")
            self.assertEqual(case["option"], ["第几层"])
        self.assertIn("第7层", [case["name"] for case in interface["option"]["第几层"]["cases"]])
        encoded = json.dumps(interface, ensure_ascii=False)
        self.assertNotIn("第几层（1-4）", encoded)
        for task in interface["task"]:
            for option in task.get("option", []):
                self.assertIn(option, interface["option"], f"orphan option {option}")
        for option in interface["option"].values():
            for case in option.get("cases", []):
                for suboption in case.get("option", []):
                    self.assertIn(suboption, interface["option"], f"orphan nested option {suboption}")

    def test_sweep_dialog_title_tolerates_leading_decoration(self):
        import re

        pipeline = load("assets/resource/pipeline/base/每日探索-体力药.json")
        expected = pipeline["每日探索_扫荡弹窗已打开"]["expected"]
        self.assertIsInstance(expected, list)
        self.assertTrue(expected)
        patterns = [re.compile(pattern) for pattern in expected]
        matches = lambda text: any(pattern.search(text) for pattern in patterns)

        for text in ("扫荡", "■扫荡", "· 扫荡"):
            with self.subTest(text=text):
                self.assertTrue(matches(text))
        for text in ("扫荡后", "开始战斗"):
            with self.subTest(text=text):
                self.assertFalse(matches(text))

    def test_swipe_nodes_are_ocr_gated_and_relative(self):
        pipeline = load("assets/resource/pipeline/base/通用-出击选择.json")
        expected = {"每日探索_第几层_下滑": ("第1层", [-80, 220, 0, 0]), "每日探索_第几层_上滑": ("第7层", [-80, -220, 0, 0])}
        for name, (floor, begin) in expected.items():
            node = pipeline[name]
            self.assertEqual(node["recognition"], "OCR")
            self.assertEqual(node["roi"], [919, 214, 333, 438])
            self.assertEqual(node["expected"], floor)
            self.assertEqual(node["max_hit"], 3)
            self.assertEqual(node["post_delay"], 800)
            self.assertEqual(node["action"], "Swipe")
            self.assertIs(node["begin"], True)
            self.assertEqual(node["begin_offset"], begin)
            self.assertIs(node["end"], True)
            self.assertEqual(node["end_offset"], [-80, 0, 0, 0])
            self.assertEqual(node["duration"], 600)
            self.assertEqual(node["next"], ["每日探索_第几层", name])
            self.assertNotIn("target", node)
        sweep = load("assets/resource/pipeline/base/通用-扫荡.json")
        self.assertEqual(sweep["扫荡结束"]["recognition"]["param"]["expected"], ["扫荡", "荒墟", "第[1-7]层"])

if __name__ == "__main__":
    unittest.main()
