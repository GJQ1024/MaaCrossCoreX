#!/usr/bin/env python3
"""tools/gen_task_flow.py 的单元测试（unittest 风格，由 tools/run_agent_tests.py 收集）。

覆盖：盲分流 / 自环 / 悬空 / 缺省 DirectHit / JumpBack / enabled:false / 确定性 /
--check 退出码 / 索引合计 / 同名去重 / override 合并（custom_*_param 整体替换）。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
GEN_PATH = TOOLS_DIR / "gen_task_flow.py"

_spec = importlib.util.spec_from_file_location("gen_task_flow", GEN_PATH)
gen = importlib.util.module_from_spec(_spec)
sys.modules["gen_task_flow"] = gen
_spec.loader.exec_module(gen)


BASE_INTERFACE = {"interface_version": 2, "name": "测试接口", "task": []}


def make_root(tmp: Path, tasks, files):
    (tmp / "assets").mkdir(parents=True, exist_ok=True)
    for rel, payload in files.items():
        path = tmp / "assets" / "resource" / "pipeline" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    data = dict(BASE_INTERFACE)
    data["task"] = tasks
    (tmp / "assets" / "interface.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return tmp


def section(doc: str, text: str) -> str:
    pattern = re.compile(
        r"^#{2,4} [^\n]*" + re.escape(text) + r"[^\n]*\n(.*?)(?=^#{2,4} |\Z)", re.M | re.S
    )
    match = pattern.search(doc)
    return match.group(1) if match else ""


def readme(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class FlowCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gen-flow-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = self.tmp / "docs" / "流程图"

    def build(self, files, tasks=None, only=None, full=False):
        tasks = tasks if tasks is not None else [
            {"name": "示例任务", "entry": "A_start", "group": ["测试"], "doc": "测试"}
        ]
        make_root(self.tmp, tasks, files)
        written = gen.generate(self.tmp, self.out, only=only, full=full)
        return written

    def doc(self, name="示例任务"):
        return readme(self.out / (gen.safe_name(name) + ".md"))


SAMPLE = {
    "base/a.json": {
        "A_start": {"recognition": "DirectHit", "next": ["B_implicit", "C_self", "Z_missing"]},
        "B_implicit": {"next": ["A_start"], "on_error": ["D_dead"]},
        "C_self": {"recognition": "OCR", "expected": "自环", "action": "DoNothing", "next": ["C_self"], "max_hit": 3},
        "D_dead": {"recognition": "DirectHit", "action": "DoNothing"},
        "F_orphan": {"recognition": "OCR", "expected": "孤儿"},
        "G_disabled": {"enabled": False, "recognition": "DirectHit", "next": ["A_start"]},
    }
}


class TestSuspicious(FlowCase):
    def test_blind_dispatch_self_loop_and_dangling(self):
        self.build(SAMPLE)
        doc = self.doc()
        blind = section(doc, "盲分流")
        self.assertIn("A_start", blind)
        self.assertIn("3 个真实出口", blind)
        for name in ("B_implicit", "C_self", "Z_missing"):
            self.assertIn(name, blind)
        loop = section(doc, "自环")
        self.assertIn("C_self", loop)
        self.assertIn("max_hit=3", loop)
        dangling = section(doc, "悬空")
        self.assertIn("Z_missing", dangling)
        self.assertIn("A_start", dangling)
        dead = section(doc, "无出口")
        self.assertIn("D_dead", dead)
        self.assertIn("静默成功", dead)
        unreach = section(doc, "不可达")
        self.assertIn("F_orphan", unreach)
        self.assertIn("G_disabled", unreach)
        self.assertIn("禁用", unreach)

    def test_jumpback_stripped_and_labelled(self):
        self.build({
            "base/j.json": {
                "A_start": {"recognition": "DirectHit", "next": ["[JumpBack]X_back", "Y_two"]},
                "X_back": {"recognition": "OCR", "expected": "回跳"},
                "Y_two": {"recognition": "DirectHit"},
            }
        })
        doc = self.doc()
        blind = section(doc, "盲分流")
        self.assertIn("2 个真实出口", blind)
        self.assertNotIn("[JumpBack]X_back", blind)
        self.assertIn("X_back", blind)
        self.assertIn('-->|"JumpBack"|', doc)
        self.assertIn("2（含 1 JumpBack）", doc)

    def test_implicit_direct_hit_is_blind(self):
        self.build({
            "base/i.json": {
                "A_start": {"next": ["B_one", "C_two"]},
                "B_one": {"recognition": "OCR", "expected": "一"},
                "C_two": {"recognition": "OCR", "expected": "二"},
            }
        })
        doc = self.doc()
        self.assertIn("缺省", section(doc, "盲分流"))
        self.assertIn("DirectHit(缺省)", doc)

    def test_poll_without_on_error(self):
        self.build({
            "base/p.json": {
                "A_start": {"recognition": "OCR", "expected": "轮询", "max_hit": 5, "next": ["A_start"]},
            }
        })
        doc = self.doc()
        self.assertIn("A_start", section(doc, "轮询无失败出口"))
        self.assertIn("max_hit=5", section(doc, "轮询无失败出口"))

    def test_disabled_node_not_expanded(self):
        self.build({
            "base/d.json": {
                "A_start": {"recognition": "DirectHit", "next": ["G_gate", "K_other"]},
                "G_gate": {"enabled": False, "next": ["H_behind_gate"]},
                "H_behind_gate": {"recognition": "OCR", "expected": "门后"},
                "K_other": {"recognition": "DirectHit"},
            }
        })
        doc = self.doc()
        unreach = section(doc, "不可达")
        self.assertIn("H_behind_gate", unreach)
        self.assertIn("禁用", unreach)
        self.assertIn("G_gate", unreach)
        self.assertIn("禁用，不生效", doc)


class TestOutput(FlowCase):
    def test_deterministic_twice(self):
        self.build(SAMPLE)
        first = {p.name: p.read_bytes() for p in sorted(self.out.glob("*.md"))}
        self.out2 = self.tmp / "docs2" / "流程图"
        gen.generate(self.tmp, self.out2, only=None, full=False)
        second = {p.name: p.read_bytes() for p in sorted(self.out2.glob("*.md"))}
        self.assertEqual(sorted(first), sorted(second))
        for name in first:
            self.assertEqual(first[name], second[name], name)

    def test_header_and_overview(self):
        self.build(SAMPLE)
        doc = self.doc()
        self.assertTrue(doc.startswith("> 权威级别：过程记录"))
        for key in ("任务名", "entry", "group", "节点数", "边数", "可达节点数", "不可达节点数"):
            self.assertIn(key, doc)
        self.assertIn("A_start", doc)
        self.assertIn("base/a.json:", doc)

    def test_same_name_in_two_files_is_two_nodes(self):
        self.build({
            "base/a.json": {
                "A_start": {"recognition": "DirectHit", "next": ["Dup"]},
                "Dup": {"recognition": "OCR", "expected": "甲"},
            },
            "base/b.json": {
                "Dup": {"recognition": "OCR", "expected": "乙"},
            },
        })
        doc = self.doc()
        table = section(doc, "节点表")
        self.assertEqual(table.count("Dup"), 2, table)
        self.assertIn("base/a.json:", table)
        self.assertIn("base/b.json:", table)

    def test_override_merges_and_replaces_param(self):
        self.build({
            "base/o.json": {
                "A_start": {"recognition": "DirectHit", "next": ["B_node"]},
                "B_node": {
                    "recognition": {"type": "Custom", "param": {"custom_recognition": "x", "custom_recognition_param": {"a": 1, "b": 2}}},
                    "next": ["A_start"],
                    "max_hit": 2,
                },
            }
        }, tasks=[{
            "name": "示例任务", "entry": "A_start", "group": "测试",
            "pipeline_override": {
                "B_node": {
                    "next": ["C_new"],
                    "custom_recognition_param": {"b": 3},
                }
            },
        }])
        doc = self.doc()
        self.assertIn("C_new", doc)
        merged = gen.merge_value({"a": 1, "b": 2}, {"b": 3})
        self.assertEqual(merged, {"a": 1, "b": 3})
        nested = gen.merge_value(
            {"custom_recognition": "x", "custom_recognition_param": {"a": 1, "b": 2}},
            {"custom_recognition_param": {"b": 3}},
        )
        self.assertEqual(nested, {"custom_recognition": "x", "custom_recognition_param": {"b": 3}})

    def test_index_rows_and_totals(self):
        files = {
            "base/a.json": {"A_start": {"recognition": "DirectHit", "next": ["B_one"]},
                            "B_one": {"recognition": "DirectHit"}},
        }
        tasks = [
            {"name": "任务甲", "entry": "A_start", "group": ["测试"]},
            {"name": "任务乙", "entry": "A_start", "group": ["测试"]},
        ]
        self.build(files, tasks=tasks)
        index = readme(self.out / "00-索引.md")
        self.assertTrue(index.startswith("> 权威级别：过程记录"))
        self.assertIn("任务甲", index)
        self.assertIn("任务乙", index)
        self.assertIn("全仓合计", index)
        self.assertIn("[任务甲.md](", index)
        self.assertEqual(index.count("| 任务甲 |"), 1)


class TestCheck(FlowCase):
    def run_main(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = gen.main(argv)
        return code, buf.getvalue()

    def test_check_fresh_passes(self):
        self.build(SAMPLE)
        code, out = self.run_main(["--root", str(self.tmp), "--check"])
        self.assertEqual(code, 0, out)

    def test_check_stale_fails_with_file_name(self):
        self.build(SAMPLE)
        path = self.tmp / "assets" / "resource" / "pipeline" / "base" / "a.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["NEW_node"] = {"recognition": "DirectHit"}
        data["B_implicit"]["next"] = ["NEW_node"]
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        code, out = self.run_main(["--root", str(self.tmp), "--check"])
        self.assertEqual(code, 1, out)
        self.assertIn(gen.safe_name("示例任务") + ".md", out)

    def test_check_missing_doc_fails(self):
        make_root(self.tmp, [{"name": "示例任务", "entry": "A_start"}], SAMPLE)
        code, out = self.run_main(["--root", str(self.tmp), "--check"])
        self.assertEqual(code, 1, out)
        self.assertIn("缺失", out)


class TestPrune(FlowCase):
    """任务改名/删除后不能留旧任务页（否则 docs 子目录索引会登记不存在的任务）。"""

    def test_renamed_task_page_is_removed(self):
        files = {
            "base/a.json": {"A_start": {"recognition": "DirectHit", "next": ["B_one"]},
                            "B_one": {"recognition": "DirectHit"}},
        }
        self.build(files, tasks=[{"name": "旧任务", "entry": "A_start"}])
        self.assertTrue((self.out / (gen.safe_name("旧任务") + ".md")).is_file())

        self.build(files, tasks=[{"name": "新任务", "entry": "A_start"}])
        self.assertFalse((self.out / (gen.safe_name("旧任务") + ".md")).exists())
        self.assertTrue((self.out / (gen.safe_name("新任务") + ".md")).is_file())

    def test_foreign_markdown_is_kept(self):
        files = {"base/a.json": {"A_start": {"recognition": "DirectHit"}}}
        self.out.mkdir(parents=True, exist_ok=True)
        foreign = self.out / "手写笔记.md"
        foreign.write_text("# 手写\n\n不是本工具生成的，不许删。\n", encoding="utf-8")

        self.build(files)
        self.assertTrue(foreign.is_file())

    def test_only_mode_does_not_prune(self):
        files = {
            "base/a.json": {"A_start": {"recognition": "DirectHit"}},
            "base/b.json": {"B_start": {"recognition": "DirectHit"}},
        }
        tasks = [
            {"name": "任务甲", "entry": "A_start"},
            {"name": "任务乙", "entry": "B_start"},
        ]
        self.build(files, tasks=tasks)
        other = self.out / (gen.safe_name("任务乙") + ".md")
        self.assertTrue(other.is_file())

        self.build(files, tasks=tasks, only="任务甲")
        self.assertTrue(other.is_file(), "只跑一个任务时不许剪掉其它任务页")


if __name__ == "__main__":
    unittest.main()
