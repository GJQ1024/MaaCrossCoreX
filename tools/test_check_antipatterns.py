# -*- coding: utf-8 -*-
"""Offline tests for tools/ci/check_antipatterns.py."""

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


MODULE_PATH = Path(__file__).resolve().parent / "ci" / "check_antipatterns.py"
SPEC = importlib.util.spec_from_file_location("check_antipatterns_under_test", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
check_antipatterns = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = check_antipatterns
SPEC.loader.exec_module(check_antipatterns)


class CheckAntipatternsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        for relative in ("agent", "scripts", "tools", "assets/resource"):
            (self.root / relative).mkdir(parents=True, exist_ok=True)

    def _write(self, relative: str, content: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        content = textwrap.dedent(content).lstrip()
        path.write_text(content, encoding="utf-8", newline="\n")
        return path

    def _run_json(self) -> tuple[int, dict, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = check_antipatterns.main(["--json", "--root", str(self.root)])
        return code, json.loads(stdout.getvalue()), stdout.getvalue(), stderr.getvalue()

    def test_no_findings(self) -> None:
        self._write(
            "agent/clean.py",
            """
            def resolve(serial):
                return serial
            """,
        )
        self._write(
            "assets/resource/pipeline/clean.json",
            json.dumps(
                {
                    "DirectHit_node": {
                        "recognition": {"type": "DirectHit"},
                        "action": "DoNothing",
                    },
                    "Other_node": {
                        "recognition": {"type": "OCR"},
                        "next": ["DirectHit_node"],
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(set(payload), {"ok", "root", "findings", "summary"})
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["findings"], [])
        self.assertEqual(payload["summary"]["findings"], 0)
        self.assertEqual(payload["summary"]["errors"], [])

    def test_hardcoded_device_identity_is_reported(self) -> None:
        self._write(
            "agent/hardcoded.py",
            '\n'.join(
                [
                    'DEVICE = "emulator-5554"',
                    'LOOPBACK = "127.0.0.1:5555"',
                    'TARGET_ANDROID_ID = "0123456789abcdef"',
                    "",
                ]
            ),
        )

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 1)
        self.assertEqual(stderr, "")
        self.assertFalse(payload["ok"])
        self.assertEqual(
            [(item["rule"], item["line"]) for item in payload["findings"]],
            [("A", 1), ("A", 2), ("A", 3)],
        )
        self.assertTrue(all(item["file"] == "agent/hardcoded.py" for item in payload["findings"]))
        self.assertIn("emulator-5554", payload["findings"][0]["snippet"])
        self.assertIn("127.0.0.1:5555", payload["findings"][1]["snippet"])
        self.assertIn("0123456789abcdef", payload["findings"][2]["snippet"])
        self.assertEqual(payload["summary"]["by_rule"]["A"], 3)

    def test_direct_hit_with_multiple_next_is_reported(self) -> None:
        self._write(
            "assets/resource/pipeline/direct_hit.json",
            json.dumps(
                {
                    "bad_next": {
                        "recognition": {"type": "DirectHit"},
                        "next": ["continue", "stop"],
                    },
                    "single_next": {
                        "recognition": {"type": "DirectHit"},
                        "next": ["only_one"],
                    },
                    "jumpback_only": {
                        "recognition": {"type": "DirectHit"},
                        "next": ["[JumpBack]continue", "[JumpBack]retry"],
                    },
                    "on_error_only": {
                        "recognition": {"type": "DirectHit"},
                        "on_error": ["[JumpBack]failed"],
                    },
                    "empty_next": {
                        "recognition": {"type": "DirectHit"},
                        "next": [],
                    },
                    "no_exit": {
                        "recognition": {"type": "DirectHit"},
                        "action": "DoNothing",
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
        )

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 1)
        self.assertEqual(stderr, "")
        direct_hits = [item for item in payload["findings"] if item["rule"] == "B"]
        self.assertEqual(len(direct_hits), 1)
        self.assertEqual(
            [(item["node"], item["exit_fields"]) for item in direct_hits],
            [("bad_next", ["next"])],
        )
        self.assertTrue(all(item["file"] == "assets/resource/pipeline/direct_hit.json" for item in direct_hits))
        self.assertEqual(payload["summary"]["by_rule"]["B"], 1)
        self.assertEqual(payload["summary"]["baseline"]["new"], 1)

    def test_comments_docstrings_test_fixtures_and_paths_are_ignored(self) -> None:
        self._write(
            "agent/examples.py",
            """
            # DEVICE = "emulator-5554"
            """ + '"""Example only: 127.0.0.1:5555 / ANDROID_ID = "0123456789abcdef"."""' + """
            CACHE_PATH = "/tmp/emulator-5554.json"
            """,
        )
        self._write(
            "tools/test_device_fixture.py",
            'DEVICE = "emulator-5554"\nANDROID_ID = "0123456789abcdef"\n',
        )
        self._write(
            "tools/fixtures/device.py",
            'LOOPBACK = "127.0.0.1:5555"\n',
        )

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(payload["findings"], [])
        self.assertTrue(payload["ok"])

    def test_bad_arguments_exit_two(self) -> None:
        stderr = io.StringIO()
        missing_root = self.root / "does-not-exist"
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                check_antipatterns.main(["--json", "--root", str(missing_root)])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("not a directory", stderr.getvalue())

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                check_antipatterns.main(
                    ["--json", "--root", str(self.root), "--not-a-real-option"]
                )
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("unrecognized arguments", stderr.getvalue())

    def test_json_is_stable_and_findings_are_sorted(self) -> None:
        self._write("agent/b.py", 'DEVICE = "emulator-5554"\n')
        self._write("agent/a.py", 'LOOPBACK = "127.0.0.1:5555"\n')

        code1, payload1, raw1, stderr1 = self._run_json()
        code2, payload2, raw2, stderr2 = self._run_json()

        self.assertEqual(code1, 1)
        self.assertEqual(code2, 1)
        self.assertEqual(stderr1, "")
        self.assertEqual(stderr2, "")
        self.assertEqual(raw1, raw2)
        self.assertEqual(raw1, json.dumps(payload1, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        self.assertEqual([item["file"] for item in payload1["findings"]], ["agent/a.py", "agent/b.py"])
        self.assertEqual(payload1, copy.deepcopy(payload2))

    def test_run_is_read_only(self) -> None:
        self._write("agent/hardcoded.py", 'DEVICE = "emulator-5554"\n')
        self._write(
            "assets/resource/pipeline/direct_hit.json",
            '{"bad": {"recognition": {"type": "DirectHit"}, "next": ["done", "retry"]}}\n',
        )

        def snapshot() -> dict[str, tuple[bytes, int]]:
            return {
                path.relative_to(self.root).as_posix(): (
                    path.read_bytes(),
                    path.stat().st_mtime_ns,
                )
                for path in sorted(self.root.rglob("*"))
                if path.is_file()
            }

        before = snapshot()
        code, payload, _raw, stderr = self._run_json()
        after = snapshot()

        self.assertEqual(code, 1)
        self.assertEqual(stderr, "")
        self.assertFalse(payload["ok"])
        self.assertEqual(before, after)

    # ---- P-187：孤儿 option 登记（用户 m06386「先隐藏，下一版本做」）----

    def _write_interface(self, options: dict, tasks: list | None = None) -> None:
        self._write(
            "assets/interface.json",
            json.dumps(
                {"task": tasks or [], "option": options},
                ensure_ascii=False,
                indent=2,
            ),
        )

    def test_registered_orphan_options_are_hidden_not_failed(self) -> None:
        original = check_antipatterns.KNOWN_ORPHAN_OPTIONS
        check_antipatterns.KNOWN_ORPHAN_OPTIONS = frozenset({"测试已登记孤儿A", "测试已登记孤儿B"})
        try:
            self._write_interface(
                {
                    "测试已登记孤儿A": {
                        "cases": [
                            {
                                "name": "默认",
                                "pipeline_override": {
                                    "某节点": {"enabled": False},
                                },
                            }
                        ]
                    },
                    "测试已登记孤儿B": {},
                }
            )

            code, payload, _raw, stderr = self._run_json()

            self.assertEqual(stderr, "")
            self.assertEqual(code, 0)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["findings"], [])
            interface = payload["summary"]["interface"]
            self.assertEqual(interface["unreachable_registered"], ["测试已登记孤儿A", "测试已登记孤儿B"])
            self.assertEqual(interface["unreachable_unregistered"], [])
            self.assertEqual(interface["unreachable_overrides"], 1)
        finally:
            check_antipatterns.KNOWN_ORPHAN_OPTIONS = original

    def test_unregistered_orphan_option_still_fails(self) -> None:
        self._write_interface({"新出现的悬空项": {}})

        code, payload, _raw, stderr = self._run_json()

        self.assertEqual(stderr, "")
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["findings"], [])
        interface = payload["summary"]["interface"]
        self.assertEqual(interface["unreachable_registered"], [])
        self.assertEqual(interface["unreachable_unregistered"], ["新出现的悬空项"])

    def test_human_output_marks_registered_orphans_as_hidden(self) -> None:
        original = check_antipatterns.KNOWN_ORPHAN_OPTIONS
        check_antipatterns.KNOWN_ORPHAN_OPTIONS = frozenset({"测试已登记孤儿A"})
        try:
            self._write_interface({"测试已登记孤儿A": {}})
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = check_antipatterns.main(["--root", str(self.root)])

            self.assertEqual(code, 0)
            self.assertIn("已登记隐藏", stdout.getvalue())
            self.assertNotIn("未登记孤儿", stdout.getvalue())
        finally:
            check_antipatterns.KNOWN_ORPHAN_OPTIONS = original

    def test_split_orphan_options_separates_registered_and_new(self) -> None:
        original = check_antipatterns.KNOWN_ORPHAN_OPTIONS
        check_antipatterns.KNOWN_ORPHAN_OPTIONS = frozenset({"测试已登记孤儿A", "测试已登记孤儿B"})
        try:
            registered, unregistered = check_antipatterns.split_orphan_options(
                ["测试已登记孤儿B", "新悬空项", "测试已登记孤儿A"]
            )

            self.assertEqual(registered, ["测试已登记孤儿A", "测试已登记孤儿B"])
            self.assertEqual(unregistered, ["新悬空项"])
        finally:
            check_antipatterns.KNOWN_ORPHAN_OPTIONS = original

    def test_known_orphan_registry_is_empty_after_p187_cleanup(self) -> None:
        self.assertEqual(set(check_antipatterns.KNOWN_ORPHAN_OPTIONS), set())


if __name__ == "__main__":
    unittest.main()
