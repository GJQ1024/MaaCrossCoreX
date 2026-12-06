# -*- coding: utf-8 -*-
"""Offline rule B tests for tools/ci/check_antipatterns.py (P-142/P-143)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parent / "ci" / "check_antipatterns.py"
SPEC = importlib.util.spec_from_file_location("check_antipatterns_ruleb", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
check_antipatterns = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = check_antipatterns
SPEC.loader.exec_module(check_antipatterns)


INTERFACE = {
    "task": [
        {"name": "主线", "entry": "主线刷取_任务"},
        {"name": "嵌套任务", "options": [{"entry": "嵌套入口"}]},
    ]
}

PIPELINE_RELATIVE = "assets/resource/pipeline/case.json"
BASELINE_RELATIVE = "tools/ci/antipattern_baseline.json"


class RuleBTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "assets").mkdir(parents=True, exist_ok=True)
        (self.root / "assets" / "interface.json").write_text(
            json.dumps(INTERFACE, ensure_ascii=False),
            encoding="utf-8",
        )

    def _findings(self, node: dict, name: str = "被测节点") -> list[dict]:
        source = json.dumps({name: node}, ensure_ascii=False)
        path = self.root / PIPELINE_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True)
        entries = check_antipatterns._load_task_entries(self.root)
        return check_antipatterns._json_findings(path, self.root, source, entries)

    def _nodes(self, node: dict, name: str = "被测节点") -> list[tuple[str, list[str]]]:
        return [(item["node"], item["exit_fields"]) for item in self._findings(node, name)]

    def _write_pipeline(self, nodes: dict) -> None:
        path = self.root / PIPELINE_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")

    def _write_baseline(self, entries: list[tuple[str, str]]) -> None:
        path = self.root / BASELINE_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "findings": [
                {"rule": "B", "file": file, "node": node}
                for file, node in entries
            ],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _run_json(self) -> tuple[int, dict, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_antipatterns.main(["--json", "--root", str(self.root)])
        return code, json.loads(stdout.getvalue()), stdout.getvalue(), stderr.getvalue()

    def test_string_direct_hit_with_single_next_is_not_reported(self) -> None:
        node = {"recognition": "DirectHit", "next": ["only_one"]}
        self.assertEqual(self._nodes(node), [])

    def test_string_direct_hit_with_two_next_is_reported(self) -> None:
        node = {"recognition": "DirectHit", "next": ["left", "right"]}
        self.assertEqual(self._nodes(node), [("被测节点", ["next"])])

    def test_mapping_direct_hit_with_two_next_is_reported(self) -> None:
        for recognition in ({"type": "DirectHit"}, {"recognition": "DirectHit"}):
            with self.subTest(recognition=recognition):
                node = {"recognition": recognition, "next": ["left", "right"]}
                self.assertEqual(self._nodes(node), [("被测节点", ["next"])])

    def test_jumpback_prefix_does_not_count_as_real_next(self) -> None:
        for next_targets in (
            ["[JumpBack]left", "[JumpBack]right"],
            ["[JumpBack]left", "right"],
        ):
            with self.subTest(next=next_targets):
                node = {"recognition": "DirectHit", "next": next_targets}
                self.assertEqual(self._nodes(node), [])

    def test_on_error_only_is_not_a_dispatcher(self) -> None:
        node = {"recognition": "DirectHit", "on_error": ["failed", "retry"]}
        self.assertEqual(self._nodes(node), [])

    def test_no_exit_is_not_reported(self) -> None:
        for node in (
            {"recognition": "DirectHit", "action": "DoNothing"},
            {"recognition": "DirectHit", "next": []},
        ):
            with self.subTest(node=node):
                self.assertEqual(self._nodes(node), [])

    def test_task_entry_with_two_next_is_whitelisted(self) -> None:
        entries = check_antipatterns._load_task_entries(self.root)
        self.assertEqual(entries, {"主线刷取_任务", "嵌套入口"})
        node = {"recognition": "DirectHit", "next": ["left", "right"]}
        for name in ("主线刷取_任务", "嵌套入口"):
            with self.subTest(name=name):
                self.assertEqual(self._nodes(node, name=name), [])
        self.assertEqual(self._nodes(node, name="未登记节点"), [("未登记节点", ["next"])])

    def test_finding_keeps_rule_b_contract(self) -> None:
        findings = self._findings(
            {"recognition": "DirectHit", "next": ["left", "right"]}
        )
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["rule"], "B")
        self.assertEqual(finding["message"], "DirectHit 节点不应配置无条件出口: next")
        self.assertEqual(finding["exit_fields"], ["next"])
        self.assertTrue(finding["file"].endswith(PIPELINE_RELATIVE))

    def test_baseline_hit_reports_no_new_findings(self) -> None:
        self._write_pipeline(
            {"被测节点": {"recognition": "DirectHit", "next": ["left", "right"]}}
        )
        self._write_baseline([(PIPELINE_RELATIVE, "被测节点")])

        code, payload, _raw, _stderr = self._run_json()

        self.assertEqual(code, 0)
        self.assertEqual(payload["summary"]["findings"], 1)
        self.assertEqual(payload["summary"]["baseline"]["total"], 1)
        self.assertEqual(payload["summary"]["baseline"]["new"], 0)
        self.assertEqual(payload["summary"]["baseline"]["expired"], 0)
        self.assertTrue(payload["ok"])

    def test_baseline_miss_is_new_and_fails(self) -> None:
        self._write_pipeline(
            {"被测节点": {"recognition": "DirectHit", "next": ["left", "right"]}}
        )
        self._write_baseline([])

        code, payload, _raw, _stderr = self._run_json()

        self.assertEqual(code, 1)
        self.assertEqual(payload["summary"]["baseline"]["total"], 0)
        self.assertEqual(payload["summary"]["baseline"]["new"], 1)
        self.assertFalse(payload["ok"])

    def test_expired_baseline_entry_is_reported(self) -> None:
        self._write_baseline([("assets/resource/pipeline/gone.json", "gone")])

        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_antipatterns.main(["--root", str(self.root)])

        text = stdout.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("存量 1", text)
        self.assertIn("可收缩 1", text)
        self.assertIn("可收缩 1 条", text)

    def test_write_baseline_round_trip(self) -> None:
        self._write_pipeline(
            {
                "left_node": {"recognition": "DirectHit", "next": ["a", "b"]},
                "right_node": {"recognition": "DirectHit", "next": ["c", "d"]},
            }
        )

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = check_antipatterns.main(
                ["--write-baseline", "--root", str(self.root)]
            )
        self.assertEqual(code, 0)
        self.assertIn("（2 条）", stdout.getvalue())

        written = json.loads((self.root / BASELINE_RELATIVE).read_text(encoding="utf-8"))
        self.assertEqual(len(written["findings"]), 2)

        code, payload, _raw, _stderr = self._run_json()
        self.assertEqual(code, 0)
        self.assertEqual(payload["summary"]["baseline"]["total"], 2)
        self.assertEqual(payload["summary"]["baseline"]["new"], 0)

    def test_missing_baseline_treats_all_as_new(self) -> None:
        self._write_pipeline(
            {"被测节点": {"recognition": "DirectHit", "next": ["left", "right"]}}
        )

        code, payload, _raw, _stderr = self._run_json()

        self.assertEqual(code, 1)
        self.assertEqual(payload["summary"]["baseline"]["total"], 0)
        self.assertEqual(payload["summary"]["baseline"]["new"], 1)
        self.assertIn("未找到基线文件", payload["summary"]["baseline"]["warning"])


    # --- P-155：缺省 recognition（MaaFW 默认 DirectHit）与显式 DirectHit 等价 ---

    def test_implicit_missing_recognition_with_two_real_next_is_reported(self) -> None:
        findings = self._findings({"next": ["left", "right"]})
        self.assertEqual(
            [
                (item["node"], item["exit_fields"], item["recognition_form"])
                for item in findings
            ],
            [("被测节点", ["next"], "implicit")],
        )

    def test_implicit_empty_recognition_forms_are_reported(self) -> None:
        for recognition in (None, {}, "", "   "):
            with self.subTest(recognition=recognition):
                node = {"recognition": recognition, "next": ["left", "right"]}
                self.assertEqual(self._nodes(node), [("被测节点", ["next"])])

    def test_implicit_with_single_real_next_is_not_reported(self) -> None:
        for next_targets in (
            ["only_one"],
            ["[JumpBack]left", "right"],
            ["[JumpBack]left", "[JumpBack]right"],
        ):
            with self.subTest(next=next_targets):
                self.assertEqual(self._nodes({"next": next_targets}), [])

    def test_implicit_without_exit_is_not_reported(self) -> None:
        for node in (
            {"action": "DoNothing"},
            {"next": []},
            {"next": "[JumpBack]only"},
        ):
            with self.subTest(node=node):
                self.assertEqual(self._nodes(node), [])

    def test_implicit_task_entry_with_two_next_is_whitelisted(self) -> None:
        node = {"next": ["left", "right"]}
        for name in ("主线刷取_任务", "嵌套入口"):
            with self.subTest(name=name):
                self.assertEqual(self._nodes(node, name=name), [])
        self.assertEqual(self._nodes(node, name="未登记节点"), [("未登记节点", ["next"])])

    def test_disabled_implicit_node_is_skipped(self) -> None:
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                node = {"enabled": enabled, "next": ["left", "right"]}
                expected = [] if enabled is False else [("被测节点", ["next"])]
                self.assertEqual(self._nodes(node), expected)

    def test_explicit_form_is_kept_distinct_from_implicit(self) -> None:
        explicit = self._findings(
            {"recognition": "DirectHit", "next": ["left", "right"]}
        )
        implicit = self._findings({"next": ["left", "right"]})
        self.assertEqual([item["recognition_form"] for item in explicit], ["explicit"])
        self.assertEqual([item["recognition_form"] for item in implicit], ["implicit"])

    def test_summary_splits_explicit_and_implicit(self) -> None:
        self._write_pipeline(
            {
                "显式节点": {"recognition": "DirectHit", "next": ["a", "b"]},
                "隐式节点": {"next": ["c", "d"]},
                "单出口隐式": {"next": ["only_one"]},
            }
        )

        code, payload, _raw, _stderr = self._run_json()

        self.assertEqual(code, 1)  # 无基线文件时全部按新增
        self.assertEqual(payload["summary"]["by_rule"]["B"], 2)
        self.assertEqual(
            payload["summary"]["rule_b_forms"], {"explicit": 1, "implicit": 1}
        )
        self.assertEqual(
            {item["node"]: item["recognition_form"] for item in payload["findings"]},
            {"显式节点": "explicit", "隐式节点": "implicit"},
        )

    def test_human_summary_keeps_legacy_line_and_adds_form_split(self) -> None:
        self._write_pipeline(
            {
                "显式节点": {"recognition": "DirectHit", "next": ["a", "b"]},
                "隐式节点": {"next": ["c", "d"]},
            }
        )

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = check_antipatterns.main(["--root", str(self.root)])

        text = stdout.getvalue()
        self.assertEqual(code, 1)  # 无基线时两条都是新增
        self.assertIn("汇总: ", text)
        self.assertIn("规则 B 2", text)
        self.assertIn("显式 1 / 隐式 1", text)

    def test_baseline_covers_implicit_findings(self) -> None:
        self._write_pipeline({"被测节点": {"next": ["left", "right"]}})
        self._write_baseline([(PIPELINE_RELATIVE, "被测节点")])

        code, payload, _raw, _stderr = self._run_json()

        self.assertEqual(code, 0)
        self.assertEqual(payload["summary"]["baseline"]["new"], 0)
        self.assertEqual(payload["summary"]["baseline"]["expired"], 0)

INTERFACE_DISPLAY = "assets/interface.json"
PIPELINE_BASE_RELATIVE = "assets/resource/pipeline/base.json"


class InterfaceOverrideTests(unittest.TestCase):
    """P-157: pipeline_override 必须并入对应任务的有效节点配置后再判形态。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "assets").mkdir(parents=True, exist_ok=True)

    def _write_interface(self, tasks: list, options=None) -> None:
        data: dict = {"task": tasks}
        if options is not None:
            data["option"] = options
        (self.root / "assets" / "interface.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )

    def _write_base(self, nodes: dict) -> None:
        path = self.root / PIPELINE_BASE_RELATIVE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")

    def _scan(self) -> tuple:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = check_antipatterns.main(["--json", "--root", str(self.root)])
        return code, json.loads(stdout.getvalue())

    def _interface_findings(self, payload: dict) -> list:
        return [
            item for item in payload["findings"] if item["file"] == INTERFACE_DISPLAY
        ]

    def _single_override(self, override: dict, base_nodes: dict, name: str = "被测节点"):
        """一个任务 + 一个 case，把 override 应用到 name 上。"""

        self._write_base(base_nodes)
        self._write_interface(
            [{"name": "任务甲", "entry": "任务甲_入口", "option": ["选项甲"]}],
            {
                "选项甲": {
                    "cases": [
                        {"name": "情形甲", "pipeline_override": {name: override}}
                    ]
                }
            },
        )
        return self._scan()

    # 正例：override 只补 next / 只补 recognition，合并后才成为盲分流器

    def test_override_only_next_turns_plain_node_into_dispatcher(self) -> None:
        _code, payload = self._single_override(
            {"next": ["左", "右"]}, {"被测节点": {"action": "DoNothing"}}
        )
        findings = self._interface_findings(payload)
        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding["rule"], "B")
        self.assertEqual(finding["file"], INTERFACE_DISPLAY)
        self.assertEqual(finding["node"], "被测节点")
        self.assertEqual(finding["exit_fields"], ["next"])
        self.assertEqual(finding["recognition_form"], "implicit")
        self.assertEqual(finding["interface_entry"], "任务甲_入口")
        self.assertEqual(finding["interface_task"], "任务甲")
        self.assertIn("情形甲", finding["interface_source"])
        self.assertIn("interface", finding["message"])
        self.assertEqual(payload["summary"]["interface"]["findings"], 1)

    def test_override_only_recognition_turns_next_node_into_dispatcher(self) -> None:
        _code, payload = self._single_override(
            {"recognition": "DirectHit"},
            {
                "被测节点": {
                    "recognition": {"type": "OCR", "param": {"expected": "开始战斗"}},
                    "next": ["左", "右"],
                }
            },
        )
        findings = self._interface_findings(payload)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["recognition_form"], "explicit")

    # 反例：基准节点本身有真识别且 override 不碰 recognition，不算盲分流器

    def test_base_recognised_node_stays_out_when_override_keeps_recognition(self) -> None:
        _code, payload = self._single_override(
            {"next": ["甲", "乙"]},
            {
                "被测节点": {
                    "recognition": {"type": "OCR", "param": {"expected": "战斗"}},
                    "next": ["原出口"],
                }
            },
        )
        self.assertEqual(self._interface_findings(payload), [])
        self.assertEqual(payload["summary"]["interface"]["findings"], 0)

    def test_single_real_next_override_is_not_a_dispatcher(self) -> None:
        for override in (
            {"next": ["only_one"]},
            {"next": ["[JumpBack]left", "right"]},
        ):
            with self.subTest(override=override):
                _code, payload = self._single_override(
                    override, {"被测节点": {"next": []}}
                )
                self.assertEqual(self._interface_findings(payload), [])

    # enabled: override 关掉豁免；基准关掉但 override 打开要算

    def test_override_disabling_node_is_exempt(self) -> None:
        _code, payload = self._single_override(
            {"enabled": False},
            {"被测节点": {"recognition": "DirectHit", "next": ["左", "右"]}},
        )
        self.assertEqual(self._interface_findings(payload), [])

    def test_override_enabling_disabled_node_is_reported(self) -> None:
        _code, payload = self._single_override(
            {"enabled": True},
            {
                "被测节点": {
                    "enabled": False,
                    "recognition": "DirectHit",
                    "next": ["左", "右"],
                }
            },
        )
        findings = self._interface_findings(payload)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["node"], "被测节点")

    # 去重：同一 override 被两个 case 复用只计一条，来源要写全

    def test_override_shared_by_two_cases_counts_once_and_lists_sources(self) -> None:
        self._write_base({"被测节点": {"next": []}})
        shared = {"next": ["左", "右"]}
        self._write_interface(
            [{"name": "任务甲", "entry": "任务甲_入口", "option": ["选项甲"]}],
            {
                "选项甲": {
                    "cases": [
                        {"name": "情形甲", "pipeline_override": {"被测节点": shared}},
                        {"name": "情形乙", "pipeline_override": {"被测节点": shared}},
                    ]
                }
            },
        )
        _code, payload = self._scan()
        findings = self._interface_findings(payload)
        self.assertEqual(len(findings), 1)
        source = findings[0]["interface_source"]
        self.assertIn("情形甲", source)
        self.assertIn("情形乙", source)
        stats = payload["summary"]["interface"]
        self.assertEqual(stats["findings"], 1)
        self.assertGreaterEqual(stats["deduped"], 1)

    def test_same_node_with_distinct_next_keeps_two_findings(self) -> None:
        self._write_base({"被测节点": {"next": []}})
        self._write_interface(
            [{"name": "任务甲", "entry": "任务甲_入口", "option": ["选项甲"]}],
            {
                "选项甲": {
                    "cases": [
                        {
                            "name": "全自动",
                            "pipeline_override": {"被测节点": {"next": ["甲", "乙"]}},
                        },
                        {
                            "name": "半自动",
                            "pipeline_override": {"被测节点": {"next": ["丙", "丁"]}},
                        },
                    ]
                }
            },
        )
        _code, payload = self._scan()
        findings = self._interface_findings(payload)
        self.assertEqual(len(findings), 2)
        self.assertEqual(
            sorted(item["interface_next"] for item in findings),
            [["丙", "丁"], ["甲", "乙"]],
        )

    # entry 豁免：任务入口节点即使被 override 加了多出口也不报，但要计数

    def test_interface_entry_node_is_exempt_and_counted(self) -> None:
        self._write_base({"入口节点": {"next": []}})
        self._write_interface(
            [{"name": "任务甲", "entry": "入口节点", "option": ["选项甲"]}],
            {
                "选项甲": {
                    "cases": [
                        {
                            "name": "情形甲",
                            "pipeline_override": {"入口节点": {"next": ["左", "右"]}},
                        }
                    ]
                }
            },
        )
        _code, payload = self._scan()
        self.assertEqual(self._interface_findings(payload), [])
        stats = payload["summary"]["interface"]
        self.assertEqual(stats["entry_exempt"], 1)
        self.assertEqual(stats["findings"], 0)

    # 可达性：task 级 override、嵌套 option 都要展开；孤儿 option 不展开

    def test_task_level_and_nested_option_overrides_are_expanded(self) -> None:
        self._write_base({"甲": {"next": []}, "乙": {"next": []}})
        self._write_interface(
            [
                {
                    "name": "任务甲",
                    "entry": "任务甲_入口",
                    "option": ["外层"],
                    "pipeline_override": {"甲": {"next": ["左", "右"]}},
                }
            ],
            {
                "外层": {"cases": [{"name": "情形甲", "option": ["内层"]}]},
                "内层": {
                    "cases": [
                        {
                            "name": "情形乙",
                            "pipeline_override": {"乙": {"next": ["左", "右"]}},
                        }
                    ]
                },
            },
        )
        _code, payload = self._scan()
        findings = self._interface_findings(payload)
        self.assertEqual(sorted(item["node"] for item in findings), ["乙", "甲"])
        sources = " ".join(item["interface_source"] for item in findings)
        self.assertIn("任务级", sources)
        self.assertIn("情形乙", sources)

    def test_unreachable_option_override_is_not_expanded(self) -> None:
        self._write_base({"被测节点": {"next": []}})
        self._write_interface(
            [{"name": "任务甲", "entry": "任务甲_入口"}],
            {
                "孤儿选项": {
                    "cases": [
                        {
                            "name": "情形甲",
                            "pipeline_override": {"被测节点": {"next": ["左", "右"]}},
                        }
                    ]
                }
            },
        )
        _code, payload = self._scan()
        self.assertEqual(self._interface_findings(payload), [])
        stats = payload["summary"]["interface"]
        self.assertIn("孤儿选项", stats["unreachable_options"])

    # 基线：interface finding 的指纹要能区分 entry 与有效 next

    def test_write_baseline_round_trip_covers_interface_findings(self) -> None:
        self._write_base({"被测节点": {"next": []}})
        self._write_interface(
            [
                {"name": "任务甲", "entry": "任务甲_入口", "option": ["选项甲"]},
                {"name": "任务乙", "entry": "任务乙_入口", "option": ["选项甲"]},
            ],
            {
                "选项甲": {
                    "cases": [
                        {
                            "name": "情形甲",
                            "pipeline_override": {"被测节点": {"next": ["左", "右"]}},
                        }
                    ]
                }
            },
        )
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = check_antipatterns.main(
                ["--write-baseline", "--root", str(self.root)]
            )
        self.assertEqual(code, 0)
        self.assertIn("（2 条）", stdout.getvalue())

        code, payload = self._scan()
        self.assertEqual(code, 0)
        self.assertEqual(payload["summary"]["baseline"]["total"], 2)
        self.assertEqual(payload["summary"]["baseline"]["new"], 0)
        self.assertEqual(payload["summary"]["baseline"]["expired"], 0)

    def test_human_output_reports_interface_scan(self) -> None:
        self._write_base({"被测节点": {"next": []}})
        self._write_interface(
            [{"name": "任务甲", "entry": "任务甲_入口", "option": ["选项甲"]}],
            {
                "选项甲": {
                    "cases": [
                        {
                            "name": "情形甲",
                            "pipeline_override": {"被测节点": {"next": ["左", "右"]}},
                        }
                    ]
                }
            },
        )
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            check_antipatterns.main(["--root", str(self.root)])
        text = stdout.getvalue()
        self.assertIn("interface", text)
        self.assertIn("entry 豁免 0", text)
        self.assertIn("来源: 任务甲.选项甲.情形甲", text)


if __name__ == "__main__":
    unittest.main()
