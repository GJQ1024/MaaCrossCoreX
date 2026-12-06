# -*- coding: utf-8 -*-
"""Offline tests for tools/ci/pre_publish.py."""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock


MODULE_PATH = Path(__file__).resolve().parent / "ci" / "pre_publish.py"
SPEC = importlib.util.spec_from_file_location("pre_publish_under_test", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
pre_publish = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pre_publish
SPEC.loader.exec_module(pre_publish)


class PrePublishTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "tools" / "ci").mkdir(parents=True)
        self._write_script(
            pre_publish.CHECK_COPIES,
            """
            import sys

            print("copies-ok")
            sys.stderr.write("副本检查通过\\n")
            """,
        )
        self._write_script(
            pre_publish.CHECK_ANTIPATTERNS,
            """
            print("反模式检查通过")
            """,
        )
        self._write_script(
            pre_publish.CHECK_DOCS_INDEX,
            """
            print("文档索引检查通过")
            """,
        )
        self._write_script(
            pre_publish.CHECK_TASK_FLOW,
            """
            print("流程图检查通过")
            """,
        )
        self._write_script(
            pre_publish.CHECK_AGENT_TESTS,
            """
            print("Agent 测试通过")
            """,
        )
        self._write_script(
            pre_publish.RESOURCE_MANIFEST,
            """
            import argparse
            from pathlib import Path

            parser = argparse.ArgumentParser()
            parser.add_argument("--output", required=True)
            args = parser.parse_args()
            Path(args.output).write_text('{"ok": true, "message": "清单生成通过"}\\n',
                                         encoding="utf-8")
            print("manifest-ok")
            """,
        )
        self._write_script(
            pre_publish.VALIDATE_RESOURCE,
            """
            print("资源校验通过")
            """,
        )

    def _write_script(self, relative: str, body: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8", newline="\n")
        return path

    def _run_json(self) -> tuple[int, dict, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pre_publish.main(["--json", "--root", str(self.root)])
        return code, json.loads(stdout.getvalue()), stdout.getvalue(), stderr.getvalue()

    def test_all_success_and_chinese_output_are_preserved(self) -> None:
        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(
            set(payload),
            {"overall_ok", "checks", "root", "generated_artifacts"},
        )
        self.assertTrue(payload["overall_ok"])
        self.assertEqual(Path(payload["root"]), self.root.resolve())
        self.assertEqual(payload["generated_artifacts"], [])
        self.assertEqual(
            [check["name"] for check in payload["checks"]],
            [
                "check_copies",
                "check_antipatterns",
                "check_docs_index",
                "check_task_flow",
                "run_agent_tests",
                "resource_manifest",
                "validate_resource",
            ],
        )
        for check in payload["checks"]:
            self.assertEqual(check["exit_code"], 0)
            self.assertGreaterEqual(check["duration_seconds"], 0)
            self.assertIsInstance(check["command"], list)
            self.assertIsInstance(check["stdout"], str)
            self.assertIsInstance(check["stderr"], str)
            self.assertIsNone(check["error"])
        self.assertIn("副本检查通过", payload["checks"][0]["stderr"])
        self.assertIn("反模式检查通过", payload["checks"][1]["stdout"])
        self.assertIn("文档索引检查通过", payload["checks"][2]["stdout"])
        self.assertIn("流程图检查通过", payload["checks"][3]["stdout"])
        self.assertIn("Agent 测试通过", payload["checks"][4]["stdout"])
        self.assertIn("资源校验通过", payload["checks"][6]["stdout"])

    def test_failure_is_reported_and_later_checks_still_run(self) -> None:
        self._write_script(
            pre_publish.CHECK_COPIES,
            """
            import sys

            print("copies failed", file=sys.stderr)
            raise SystemExit(7)
            """,
        )

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 1)
        self.assertEqual(stderr, "")
        self.assertFalse(payload["overall_ok"])
        self.assertEqual(
            [check["name"] for check in payload["checks"]],
            [
                "check_copies",
                "check_antipatterns",
                "check_docs_index",
                "check_task_flow",
                "run_agent_tests",
                "resource_manifest",
                "validate_resource",
            ],
        )
        self.assertEqual(payload["checks"][0]["exit_code"], 7)
        self.assertIn("copies failed", payload["checks"][0]["stderr"])
        self.assertEqual(payload["checks"][1]["exit_code"], 0)
        self.assertEqual(payload["checks"][2]["exit_code"], 0)
        self.assertEqual(payload["checks"][3]["exit_code"], 0)
        self.assertEqual(payload["checks"][4]["exit_code"], 0)
        self.assertEqual(payload["checks"][5]["exit_code"], 0)
        self.assertEqual(payload["checks"][6]["exit_code"], 0)
        self.assertIn("资源校验通过", payload["checks"][6]["stdout"])

    def test_failing_agent_tests_make_overall_failure(self) -> None:
        """Agent 测试失败必须计入最终失败，且不影响后续只读检查继续跑。"""
        self._write_script(
            pre_publish.CHECK_AGENT_TESTS,
            """
            import sys

            print("汇总: 文件 1 / 通过 0 / 失败 1 / 假绿 0")
            raise SystemExit(1)
            """,
        )

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 1)
        self.assertEqual(stderr, "")
        self.assertFalse(payload["overall_ok"])
        self.assertEqual(payload["checks"][4]["name"], "run_agent_tests")
        self.assertEqual(payload["checks"][4]["exit_code"], 1)
        self.assertIn("失败 1", payload["checks"][4]["stdout"])
        self.assertEqual(payload["checks"][5]["exit_code"], 0)
        self.assertEqual(payload["checks"][6]["exit_code"], 0)

    def test_missing_script_is_an_explicit_failure_record(self) -> None:
        (self.root / pre_publish.VALIDATE_RESOURCE).unlink()

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 1)
        self.assertEqual(stderr, "")
        self.assertFalse(payload["overall_ok"])
        self.assertEqual(len(payload["checks"]), 7)
        missing = payload["checks"][6]
        self.assertEqual(missing["name"], "validate_resource")
        self.assertEqual(missing["exit_code"], 127)
        self.assertIn("missing script", missing["error"])

    def test_bad_root_and_unknown_argument_exit_two(self) -> None:
        stderr = io.StringIO()
        missing_root = self.root / "does-not-exist"
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                pre_publish.main(["--json", "--root", str(missing_root)])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("not a directory", stderr.getvalue())

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                pre_publish.main(
                    ["--json", "--root", str(self.root), "--not-a-real-option"]
                )
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("unrecognized arguments", stderr.getvalue())

    def test_json_is_stable_apart_from_elapsed_time(self) -> None:
        code1, payload1, raw1, _stderr1 = self._run_json()
        code2, payload2, raw2, _stderr2 = self._run_json()

        self.assertEqual(code1, 0)
        self.assertEqual(code2, 0)
        self.assertEqual(
            raw1,
            json.dumps(payload1, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )
        self.assertEqual(
            raw2,
            json.dumps(payload2, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )

        normalized1 = copy.deepcopy(payload1)
        normalized2 = copy.deepcopy(payload2)
        for payload in (normalized1, normalized2):
            for check in payload["checks"]:
                check["duration_seconds"] = 0
        self.assertEqual(normalized1, normalized2)

    def test_run_is_read_only_and_removes_manifest(self) -> None:
        source = self.root / "assets" / "resource" / "source.json"
        copy = self.root / "install" / "resource" / "source.json"
        source.parent.mkdir(parents=True)
        copy.parent.mkdir(parents=True)
        source.write_text('{"source": true}\n', encoding="utf-8")
        copy.write_text('{"source": true}\n', encoding="utf-8")
        untracked = self.root / ".existing-untracked.bin"
        untracked.write_bytes(b"\x00existing\xff\n")
        manifest_dir = self.root / "temporary-manifests"
        manifest_dir.mkdir()

        def snapshot() -> dict[str, tuple[bytes, int]]:
            result = {}
            for path in self.root.rglob("*"):
                if path.is_file():
                    relative = path.relative_to(self.root).as_posix()
                    result[relative] = (path.read_bytes(), path.stat().st_mtime_ns)
            return result

        before = snapshot()
        real_mkstemp = tempfile.mkstemp

        def local_mkstemp(*args, **kwargs):
            kwargs["dir"] = str(manifest_dir)
            return real_mkstemp(*args, **kwargs)

        with mock.patch.object(
            pre_publish.tempfile, "mkstemp", side_effect=local_mkstemp
        ):
            code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertTrue(payload["overall_ok"])
        self.assertEqual(list(manifest_dir.iterdir()), [])
        self.assertEqual(snapshot(), before)

    def test_default_root_is_repository_root(self) -> None:
        with mock.patch.object(pre_publish, "collect_checks", return_value=[]):
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = pre_publish.main(["--json"])

        self.assertEqual(code, 0)
        payload = json.loads(stdout.getvalue())
        self.assertEqual(Path(payload["root"]), pre_publish.DEFAULT_ROOT.resolve())


if __name__ == "__main__":
    unittest.main()
