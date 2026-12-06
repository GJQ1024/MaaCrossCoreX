# -*- coding: utf-8 -*-
"""Offline tests for tools/ci/check_copies.py."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parent / "ci" / "check_copies.py"
COPY_PATHS = ("install", "dist/A", "dist/B")
# 运行期必需配置：2026-11-26 起单独纳入一致性检查（config 下其它文件仍豁免）。
WHITELIST_PATH = "config/purchase_whitelist.json"
WHITELIST_JSON = '{"version": 1, "stores": {"limited_trade": {"enabled": true}}}'


class CheckCopiesTest(unittest.TestCase):
    def _write(self, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")

    def _make_repo(self, root: Path) -> None:
        self._write(root / "assets/resource/pipeline/demo.json", '{"Demo": {}}\n')
        self._write(root / "assets/resource/image/.gitkeep", "")
        self._write(root / "assets/default/chip_filter_plan.json", '{"version": 1}\n')
        self._write(root / "assets/interface.json", '{"version": "test"}\n')
        self._write(root / "agent/main.py", "print('agent')\n")
        self._write(root / "agent/characters.json", '{"hero": {}}\n')
        self._write(root / "scripts/pretask.py", "print('pretask')\n")
        self._write(root / WHITELIST_PATH, WHITELIST_JSON)

        for copy_path in COPY_PATHS:
            copy_root = root / copy_path
            copy_root.mkdir(parents=True)
            shutil.copytree(root / "assets/resource", copy_root / "resource")
            shutil.copytree(root / "assets/default", copy_root / "default")
            shutil.copytree(root / "agent", copy_root / "agent")
            shutil.copytree(root / "scripts", copy_root / "scripts")
            shutil.copy2(root / "assets/interface.json", copy_root / "interface.json")
            self._write(copy_root / WHITELIST_PATH, WHITELIST_JSON)

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            text=True,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

    def _run_json(self, root: Path) -> subprocess.CompletedProcess[str]:
        return self._run("--root", str(root), "--json")

    def _payload(self, result: subprocess.CompletedProcess[str]) -> dict:
        return json.loads(result.stdout)

    def _snapshot(self, root: Path) -> dict[str, bytes]:
        return {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    def test_consistent_copies_exit_zero_and_are_read_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            before = self._snapshot(root)

            first = self._run_json(root)
            second = self._run_json(root)

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(first.stdout, second.stdout)
            payload = self._payload(first)
            self.assertTrue(payload["ok"])
            self.assertEqual([], payload["errors"])
            self.assertEqual([], payload["findings"])
            self.assertEqual(0, payload["summary"]["different"])
            self.assertEqual(0, payload["summary"]["extra"])
            self.assertEqual(0, payload["summary"]["missing"])
            self.assertEqual(before, self._snapshot(root))

    def test_content_mismatch_exits_one(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            changed = root / "dist/A/agent/main.py"
            self._write(changed, "print('changed copy')\n")
            before = self._snapshot(root)

            result = self._run_json(root)

            self.assertEqual(result.returncode, 1, result.stderr)
            payload = self._payload(result)
            self.assertFalse(payload["ok"])
            matches = [
                item
                for item in payload["findings"]
                if item["copy"] == "dist/A"
                and item["kind"] == "different"
                and item["path"] == "agent/main.py"
            ]
            self.assertEqual(1, len(matches), payload["findings"])
            self.assertNotEqual(matches[0]["source_sha256"], matches[0]["copy_sha256"])
            self.assertEqual(before, self._snapshot(root))

    def test_missing_copy_file_exits_one(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            missing = root / "install/scripts/pretask.py"
            missing.unlink()
            before = self._snapshot(root)

            result = self._run_json(root)

            self.assertEqual(result.returncode, 1, result.stderr)
            payload = self._payload(result)
            matches = [
                item
                for item in payload["findings"]
                if item["copy"] == "install"
                and item["kind"] == "missing"
                and item["path"] == "scripts/pretask.py"
            ]
            self.assertEqual(1, len(matches), payload["findings"])
            self.assertIsNone(matches[0]["copy_sha256"])
            self.assertFalse(missing.exists())
            self.assertEqual(before, self._snapshot(root))

    def test_extra_copy_file_exits_one(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            extra = root / "dist/B/resource/pipeline/extra.json"
            self._write(extra, '{"Extra": {}}\n')
            before = self._snapshot(root)

            result = self._run_json(root)

            self.assertEqual(result.returncode, 1, result.stderr)
            payload = self._payload(result)
            matches = [
                item
                for item in payload["findings"]
                if item["copy"] == "dist/B"
                and item["kind"] == "extra"
                and item["path"] == "resource/pipeline/extra.json"
            ]
            self.assertEqual(1, len(matches), payload["findings"])
            self.assertIsNone(matches[0]["source_sha256"])
            self.assertTrue(extra.exists())
            self.assertEqual(before, self._snapshot(root))

    def test_runtime_artifacts_inside_scoped_trees_are_ignored(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            self._write(root / "install/agent/__pycache__/main.cpython-313.pyc", "cache")
            self._write(root / "dist/A/agent/backup/main.py.bak_20261122", "backup")
            self._write(root / "dist/B/agent/state.json", "runtime")
            self._write(root / "agent/jdc_state.json", "runtime")
            self._write(root / "dist/B/scripts/runtime.log", "log")

            result = self._run_json(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            payload = self._payload(result)
            self.assertTrue(payload["ok"], payload["findings"])
            self.assertEqual([], payload["findings"])

    def test_dist_b_shell_resource_base_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            self._write(root / "dist/B/resource/base/shell-only.json", "{}\n")

            result = self._run_json(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(self._payload(result)["ok"])

    def test_interface_formatting_difference_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            self._write(root / "dist/A/interface.json", '{\n  "version": "test"\n}\n')

            result = self._run_json(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(self._payload(result)["ok"])

    def test_whitelist_config_is_in_scope_and_consistent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)

            result = self._run_json(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            payload = self._payload(result)
            self.assertTrue(payload["ok"], payload["findings"])
            # 只有白名单这一个 config 文件进范围；config 下其它文件不出现。
            self.assertEqual(
                [
                    {
                        "directory": False,
                        "source": WHITELIST_PATH,
                        "target": WHITELIST_PATH,
                    }
                ],
                [item for item in payload["scope"] if item["source"].startswith("config/")],
            )

    def test_missing_whitelist_in_one_copy_reports_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            (root / "dist/A" / WHITELIST_PATH).unlink()
            # 同一副本里的其它 config 文件仍豁免：instances 各副本本就不同。
            self._write(
                root / "dist/B/config/instances/default.json",
                '{"AdbDevice": {"AdbSerial": "127.0.0.1:7555"}}\n',
            )
            before = self._snapshot(root)

            result = self._run_json(root)

            self.assertEqual(result.returncode, 1, result.stderr)
            payload = self._payload(result)
            matches = [
                item for item in payload["findings"] if item["path"] == WHITELIST_PATH
            ]
            self.assertEqual(1, len(matches), payload["findings"])
            self.assertEqual("dist/A", matches[0]["copy"])
            self.assertEqual("whitelist", matches[0]["group"])
            self.assertEqual("missing", matches[0]["kind"])
            self.assertIsNone(matches[0]["copy_sha256"])
            self.assertIsNotNone(matches[0]["source_sha256"])
            self.assertEqual(
                [],
                [
                    item
                    for item in payload["findings"]
                    if item["path"].startswith("config/") and item["path"] != WHITELIST_PATH
                ],
                "config 下其它文件必须继续豁免",
            )
            self.assertEqual(before, self._snapshot(root))

    def test_different_whitelist_content_reports_different(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            self._write(
                root / "dist/B" / WHITELIST_PATH,
                '{"version": 1, "stores": {"limited_trade": {"enabled": false}}}\n',
            )
            before = self._snapshot(root)

            result = self._run_json(root)

            self.assertEqual(result.returncode, 1, result.stderr)
            payload = self._payload(result)
            matches = [
                item for item in payload["findings"] if item["path"] == WHITELIST_PATH
            ]
            self.assertEqual(1, len(matches), payload["findings"])
            self.assertEqual("dist/B", matches[0]["copy"])
            self.assertEqual("different", matches[0]["kind"])
            self.assertNotEqual(
                matches[0]["source_sha256"], matches[0]["copy_sha256"]
            )
            self.assertEqual(before, self._snapshot(root))

    def test_whitelist_formatting_difference_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            # 重排键 + 换缩进：语义相同，不算漂移（install 产物会被 jsonc.dump 重排）。
            self._write(
                root / "install" / WHITELIST_PATH,
                '{\n    "stores": {"limited_trade": {"enabled": true}},\n    "version": 1\n}\n',
            )

            result = self._run_json(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(self._payload(result)["ok"])

    def test_other_config_files_stay_exempt(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._make_repo(root)
            self._write(root / "install/config/instances/default.json", '{"a": 1}\n')
            self._write(root / "dist/A/config/task_memory/last.json", '{"b": 2}\n')
            self._write(root / "dist/B/config/config.json", '{"c": 3}\n')
            self._write(root / "dist/B/config/resource_stats/20261126.json", '{"d": 4}\n')

            result = self._run_json(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            payload = self._payload(result)
            self.assertTrue(payload["ok"], payload["findings"])
            self.assertEqual([], payload["findings"])

    def test_missing_root_exits_one(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            missing_root = Path(temp_dir) / "missing"

            result = self._run("--root", str(missing_root), "--json")

            self.assertEqual(result.returncode, 1, result.stderr)
            payload = self._payload(result)
            self.assertFalse(payload["ok"])
            self.assertEqual("invalid_root", payload["errors"][0]["kind"])

    def test_bad_argument_exits_two(self):
        result = self._run("--not-a-real-option")

        self.assertEqual(result.returncode, 2, result.stderr)


if __name__ == "__main__":
    unittest.main()
