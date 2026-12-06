# -*- coding: utf-8 -*-
"""tools/gen_open_issues.py 的用例：状态筛选、固定文件头、坏 pipe 转义、--check。

gen_open_issues.py 从 docs/问题登记.md 主表生成 docs/未关闭问题清单.md，
取代两份手工派生的快照清单（同一结论只允许一份权威来源：台账主表）。
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent / "gen_open_issues.py"

LEDGER_HEAD = (
    "> 权威级别：权威结论\n\n"
    "# 问题登记\n\n"
    "> 未关闭 4 条；已修复/已关闭 1 条见 `docs/问题登记-已修复.md`。\n\n"
    "| 编号 | 状态 | 问题 | 证据 | 备注 |\n"
    "|---|---|---|---|---|\n"
)
ROWS = (
    "| P-001 | 已定位 | 已定位问题 | 证据 A | 备注 A |\n"
    "| P-002 | 待复现 | 待复现问题 | 证据 B | 备注 B |\n"
    "| P-003 | 已复现 | 已复现问题 | 证据 C | 备注 C |\n"
    "| P-004 | 待验证 | 待验证问题 | 证据 D | 备注 D |\n"
    "| P-005 | 已修复 | 已修复问题 | 证据 E | 备注 E |\n"
)


class GenOpenIssuesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "docs").mkdir(parents=True)
        self._write_ledger(LEDGER_HEAD + ROWS)

    def _write_ledger(self, text: str) -> None:
        (self.root / "docs" / "问题登记.md").write_text(
            text, encoding="utf-8", newline="\n"
        )

    def _run(self, *args: str):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(self.root),
        )

    def test_generates_only_open_statuses_and_fixed_header(self) -> None:
        proc = self._run()

        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = (
            self.root / "docs" / "未关闭问题清单.md"
        ).read_text(encoding="utf-8")
        self.assertTrue(out.startswith("> 权威级别：过程记录\n"))
        self.assertIn("本文件由 tools/gen_open_issues.py 生成，勿手改", out)
        self.assertIn("生成时间", out)
        self.assertIn("源 commit", out)
        self.assertIn("docs/问题登记.md", out)
        for pid in ("P-001", "P-002", "P-003", "P-004"):
            self.assertIn(pid, out)
        self.assertNotIn("P-005", out)
        self.assertIn("合计 4 条", out)
        self.assertIn("已定位 1", out)
        self.assertIn("待复现 1", out)
        self.assertIn("已复现 1", out)
        self.assertIn("待验证 1", out)

    def test_bare_pipe_in_cell_is_escaped(self) -> None:
        self._write_ledger(
            LEDGER_HEAD
            + "| P-006 | 已定位 | 含裸竖线的问题 | 证据 F | 备注里有 | 一个裸竖线 |\n"
        )

        proc = self._run()

        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = (
            self.root / "docs" / "未关闭问题清单.md"
        ).read_text(encoding="utf-8")
        self.assertIn("\\|一个裸竖线", out)

    def test_check_mode_reports_stale_file(self) -> None:
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)

        second = self._run("--check")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)

        (self.root / "docs" / "未关闭问题清单.md").write_text(
            "> 权威级别：过程记录\n\n旧内容\n", encoding="utf-8", newline="\n"
        )
        stale = self._run("--check")
        self.assertEqual(stale.returncode, 1)
        self.assertIn("过期", stale.stdout + stale.stderr)


if __name__ == "__main__":
    unittest.main()
