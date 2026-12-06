# -*- coding: utf-8 -*-
"""tools/ci/check_docs_index.py 的用例（§25.3 三条机器检查）。

用临时仓库造 docs/README.md、docs/*.md 与两份台账，断言检查器的退出码与具体 finding。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "ci" / "check_docs_index.py"

TABLE_HEADER = "| 编号 | 状态 | 问题 | 证据 | 备注 |\n|---|---|---|---|---|\n"
OPEN_ROW = "| P-001 | 已定位 | 示例问题 | 示例证据 | 示例备注 |\n"
FIXED_ROW = "| P-002 | 已修复 | 示例问题 | 示例证据 | 示例备注 |\n"


class CheckDocsIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "docs").mkdir(parents=True)

    # ---------- fixture helpers ----------

    def _write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def _readme(self, entries: list, extra_rows: str = "") -> None:
        rows = "".join("| `" + p + "` | 职责 " + p + " | 权威结论 |\n" for p in entries)
        self._write(
            "docs/README.md",
            "> 权威级别：权威结论\n\n# 文档索引\n\n"
            "| 路径 | 职责 | 权威级别 |\n|---|---|---|\n"
            "| `docs/README.md` | 索引 | 权威结论 |\n"
            + rows
            + extra_rows,
        )

    def _doc(self, name: str, first_line: str = "> 权威级别：过程记录") -> None:
        self._write("docs/" + name, first_line + "\n\n# " + name + "\n")

    def _open_ledger(self, declared: int, rows: int) -> None:
        body = TABLE_HEADER + OPEN_ROW * rows
        self._write(
            "docs/问题登记.md",
            "> 权威级别：权威结论\n\n"
            "> 未关闭 " + str(declared) + " 条；已修复/已关闭 1 条见 `docs/问题登记-已修复.md`。\n\n"
            + body,
        )

    def _fixed_ledger(self, fixed: int, exceptions: int, rows: int) -> None:
        body = TABLE_HEADER + FIXED_ROW * rows
        self._write(
            "docs/问题登记-已修复.md",
            "> 权威级别：权威结论\n\n"
            "> 迁移整理：已修复 " + str(fixed) + " 条（含 1 条状态变体），登记为例外 "
            + str(exceptions) + " 条，合计 " + str(fixed + exceptions) + " 条（按表行计数）。\n\n"
            + body,
        )

    def _baseline(self) -> None:
        self._doc("a.md")
        self._doc("b.md")
        self._readme(["docs/a.md", "docs/b.md", "docs/问题登记.md", "docs/问题登记-已修复.md"])
        self._open_ledger(1, 1)
        self._fixed_ledger(1, 0, 1)

    def _run(self, *args: str):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(self.root),
        )
        payload = {}
        if "--json" in args and proc.stdout.strip():
            payload = json.loads(proc.stdout)
        return proc.returncode, payload, proc.stdout, proc.stderr

    def _codes(self, payload: dict) -> list:
        return [finding["code"] for finding in payload["findings"]]

    # ---------- cases ----------

    def test_registered_documents_pass(self) -> None:
        self._baseline()

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["findings"], [])
        # 2 个示例文档 + 2 份台账（台账也在 docs/*.md 里，同样要求登记）
        self.assertEqual(payload["stats"]["docs_files"], 4)
        self.assertEqual(payload["stats"]["registered"], 5)

    def test_unregistered_document_fails(self) -> None:
        self._baseline()
        self._doc("orphan.md")

        code, payload, out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        self.assertIn("unregistered", self._codes(payload))
        finding = [f for f in payload["findings"] if f["code"] == "unregistered"][0]
        self.assertIn("docs/orphan.md", finding["path"])
        self.assertIn("orphan.md", out)

    def test_missing_level_line_fails(self) -> None:
        self._baseline()
        self._write("docs/c.md", "# 没有首行级别标记\n")

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertIn("missing_level", self._codes(payload))

    def test_invalid_level_fails(self) -> None:
        self._baseline()
        self._doc("d.md", "> 权威级别：执行计划（随进度更新）")

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertIn("invalid_level", self._codes(payload))
        finding = [f for f in payload["findings"] if f["code"] == "invalid_level"][0]
        self.assertEqual(finding["line"], 1)

    def test_ledger_row_count_mismatch_fails(self) -> None:
        self._baseline()
        self._open_ledger(3, 2)

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertIn("ledger_count_mismatch", self._codes(payload))
        finding = [f for f in payload["findings"] if f["code"] == "ledger_count_mismatch"][0]
        self.assertIn("问题登记.md", finding["path"])
        self.assertIn("3", finding["message"])
        self.assertIn("2", finding["message"])

    def test_readme_entry_without_file_fails(self) -> None:
        self._baseline()
        self._readme(["docs/a.md", "docs/b.md", "docs/问题登记.md", "docs/问题登记-已修复.md", "docs/gone.md"])

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertIn("missing_file", self._codes(payload))

    def test_fixed_archive_count_mismatch_fails(self) -> None:
        self._baseline()
        self._fixed_ledger(2, 1, 2)

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertIn("ledger_count_mismatch", self._codes(payload))
        finding = [f for f in payload["findings"] if f["code"] == "ledger_count_mismatch"][0]
        self.assertIn("问题登记-已修复.md", finding["path"])


    # ---------- 子目录自索引（规则 4） ----------

    def _subdir(self, name: str, files: list, index: str | None) -> None:
        for item in files:
            self._write("docs/" + name + "/" + item, "> 权威级别：过程记录\n\n# " + item + "\n")
        if index is not None:
            self._write("docs/" + name + "/00-索引.md", index)

    def test_subdir_without_index_fails(self) -> None:
        self._baseline()
        self._subdir("flow", ["a.md", "b.md"], None)

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertIn("missing_subdir_index", self._codes(payload))
        finding = [f for f in payload["findings"] if f["code"] == "missing_subdir_index"][0]
        self.assertIn("docs/flow/00-索引.md", finding["path"])

    def test_subdir_index_requires_registration(self) -> None:
        self._baseline()
        self._subdir(
            "flow",
            ["a.md"],
            "> 权威级别：过程记录\n\n- [a.md](<a.md>)\n",
        )

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        unregistered = [f["path"] for f in payload["findings"] if f["code"] == "unregistered"]
        self.assertIn("docs/flow/00-索引.md", unregistered)

    def test_subdir_index_lists_every_document(self) -> None:
        self._baseline()
        self._readme(
            [
                "docs/a.md",
                "docs/b.md",
                "docs/问题登记.md",
                "docs/问题登记-已修复.md",
                "docs/flow/00-索引.md",
            ]
        )
        self._subdir(
            "flow",
            ["a.md", "b.md"],
            "> 权威级别：过程记录\n\n| 文档 |\n|---|\n| [a.md](<a.md>) |\n",
        )

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        unregistered = [f["path"] for f in payload["findings"] if f["code"] == "unregistered"]
        self.assertEqual(unregistered, ["docs/flow/b.md"])

    def test_subdir_index_registered_and_complete_passes(self) -> None:
        self._baseline()
        self._readme(
            [
                "docs/a.md",
                "docs/b.md",
                "docs/问题登记.md",
                "docs/问题登记-已修复.md",
                "docs/flow/00-索引.md",
            ]
        )
        self._subdir(
            "flow",
            ["a.md", "b.md", "README.md"],
            "> 权威级别：过程记录\n\n| a.md | b.md |\n",
        )

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 0)
        self.assertEqual(payload["findings"], [])
        self.assertEqual(payload["stats"]["subdir_checked"], 1)
        self.assertEqual(payload["stats"]["subdir_files"], 2)

    def test_subdir_index_missing_level_fails(self) -> None:
        self._baseline()
        self._readme(
            [
                "docs/a.md",
                "docs/b.md",
                "docs/问题登记.md",
                "docs/问题登记-已修复.md",
                "docs/flow/00-索引.md",
            ]
        )
        self._subdir("flow", ["a.md"], "# 索引\n\n| a.md |\n")

        code, payload, _out, _err = self._run("--json", "--root", str(self.root))

        self.assertEqual(code, 1)
        self.assertIn("missing_level", self._codes(payload))

    def test_bad_root_exits_two(self) -> None:
        code, _payload, _out, err = self._run(
            "--json", "--root", str(self.root / "does-not-exist")
        )

        self.assertEqual(code, 2)
        self.assertIn("not a directory", err)


if __name__ == "__main__":
    unittest.main()
