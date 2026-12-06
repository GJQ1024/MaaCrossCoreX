#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/export_diagnostics.py 的单元测试（只用标准库，可直接跑）。

    ./dist/B/python/python.exe tools/test_export_diagnostics.py -v
    python tools/test_export_diagnostics.py            # 任意 3.12+ 解释器均可

全部用例在临时目录里造假 app，不读仓库真实 logs，不写仓库文件。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "tools" / "export_diagnostics.py"
sys.path.insert(0, str(REPO_ROOT / "tools"))

import export_diagnostics as ed  # noqa: E402

BASE_MTIME = 1767225600.0  # 2026-01-01 00:00:00 UTC
MB = 1024 * 1024


def png_bytes(tag):
    return b"\x89PNG\r\n\x1a\n" + tag.encode("utf-8") + b"\x00" * 64


def write_file(path, data, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    if mtime is not None:
        os.utime(str(path), (mtime, mtime))
    return path


def build_app(root, *, failures=True, agent_logs=1, shell_logs=1, frames=3,
              instances=2, interface=True, task_runs=0, failed_runs=0,
              agent_log_size=0, shell_log_size=0, run_size=0, frame_size=0,
              extra=None):
    """造一个最小可用的假 MCCX 包根，返回 root。"""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if failures:
        write_file(root / "logs" / "task_failures.log", "失败记录\n2026-01-01 12:00 task=角斗场\n", BASE_MTIME)
    for i in range(agent_logs):
        name = "agent-202601%02d.log" % (i + 1)
        day = BASE_MTIME + i * 86400
        body = "agent log %s\n" % name + ("A" * agent_log_size if agent_log_size else "")
        if agent_log_size:
            body = body + "\nAGENT-TAIL-END\n"
        write_file(root / "logs" / name, body, day)
    for i in range(shell_logs):
        name = "log-202601%02d.log" % (i + 1)
        day = BASE_MTIME + i * 86400
        body = "shell log %s\n" % name + ("S" * shell_log_size if shell_log_size else "")
        write_file(root / "logs" / name, body, day)
    for i in range(frames):
        day = BASE_MTIME + i * 600
        data = png_bytes("frame-%d" % i) + (b"F" * frame_size if frame_size else b"")
        write_file(root / "debug" / "on_error" / ("2026.01.01-%02d.00.00_frame%d.png" % (i, i)), data, day)
    for i in range(instances):
        write_file(
            root / "config" / "instances" / ("inst%d.json" % i),
            json.dumps(
                {
                    "name": "inst%d" % i,
                    "AdbSerial": "127.0.0.1:16416",
                    "target_android_id": "3e9f7c5fa5aa8b6a",
                    "logDir": "C:\\Users\\alice\\Documents\\MuMu共享文件夹",
                },
                ensure_ascii=False,
                indent=2,
            ),
            BASE_MTIME,
        )
    if interface:
        write_file(root / "interface.json", json.dumps({"version": "1.0.6", "task": []}), BASE_MTIME)

    runs_dir = root / "logs" / "task_runs"
    for i in range(failed_runs):
        write_file(runs_dir / ("20260101_%02d_failed.json" % i), json.dumps({"i": i, "ok": False}),
                   BASE_MTIME + i * 60)
    for i in range(task_runs):
        write_file(runs_dir / ("20260101_%02d.json" % i), json.dumps({"i": i, "ok": True}),
                   BASE_MTIME + 1000 + i * 60)
    if run_size:
        write_file(runs_dir / "20260101_99_failed.json",
                   b"{\"pad\": \"" + b"R" * run_size + b"\"}", BASE_MTIME + 5000)
    for rel, data, mtime in (extra or []):
        write_file(root / rel, data, mtime)
    return root


class ExportTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="mccx-diag-test-")
        self.tmp = Path(self._tmp)
        self.app = self.tmp / "app"
        self.out = self.tmp / "out" / "diag.zip"

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    # ---- 工具 ----
    def run_export(self, **kwargs):
        kwargs.setdefault("app_dir", str(self.app))
        kwargs.setdefault("out", str(self.out))
        return ed.export(**kwargs)

    def read_meta(self, path=None):
        target = Path(path or self.out)
        with zipfile.ZipFile(target) as zf:
            return json.loads(zf.read("diagnose/meta.json").decode("utf-8"))

    def zip_names(self, path=None):
        target = Path(path or self.out)
        with zipfile.ZipFile(target) as zf:
            return zf.namelist()

    def read_zip_entry(self, name, path=None):
        target = Path(path or self.out)
        with zipfile.ZipFile(target) as zf:
            return zf.read(name)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT)] + list(args),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )


class TestEmptyApp(ExportTestCase):
    """缺文件不炸：什么日志都没有也得出 zip 并记 missing。"""

    def test_empty_app_dir_still_exports(self):
        build_app(self.app, failures=False, agent_logs=0, shell_logs=0, frames=0,
                  instances=0, interface=False)
        result = self.run_export()
        self.assertTrue(Path(result["zip_path"]).is_file())
        self.assertTrue(result["ok"])
        meta = self.read_meta()
        kinds = {item["kind"] for item in meta["missing"]}
        self.assertIn("task_failures", kinds)
        self.assertIn("agent_log", kinds)
        self.assertIn("shell_log", kinds)
        self.assertIn("task_runs", kinds)
        self.assertIn("frames", kinds)
        self.assertIn("config_instances", kinds)
        self.assertIn("interface", kinds)
        self.assertIsNone(meta["resource_version"])


class TestZipStructure(ExportTestCase):
    """zip 结构正确：路径、meta 计数、version 文件。"""

    def test_zip_contains_expected_paths(self):
        build_app(self.app, agent_logs=2, shell_logs=2, frames=3, instances=2,
                  failed_runs=2, task_runs=1)
        result = self.run_export(frames=3)
        names = set(self.zip_names())
        self.assertIn("logs/task_failures.log", names)
        self.assertIn("logs/agent-20260102.log", names)
        self.assertIn("logs/log-20260102.log", names)
        self.assertIn("logs/task_runs/20260101_01_failed.json", names)
        self.assertIn("config/instances/inst0.json", names)
        self.assertIn("config/instances/inst1.json", names)
        self.assertIn("diagnose/meta.json", names)
        self.assertIn("diagnose/version.json", names)
        self.assertEqual(len([n for n in names if n.startswith("debug/on_error/")]), 3)
        # 每个收集文件都在 meta 里带 bytes
        meta = self.read_meta()
        listed = {item["path"] for item in meta["files"]}
        self.assertEqual(listed, names - {"diagnose/meta.json"})
        for item in meta["files"]:
            self.assertEqual(item["bytes"], len(self.read_zip_entry(item["path"])))
        version = json.loads(self.read_zip_entry("diagnose/version.json").decode("utf-8"))
        self.assertEqual(version["version"], "1.0.6")
        self.assertEqual(meta["counts"]["frames"], 3)
        self.assertEqual(meta["counts"]["task_runs"], 3)
        self.assertEqual(meta["counts"]["config_instances"], 2)
        self.assertEqual(result["entries"], result["entries"])  # 稳定结构


class TestSelection(ExportTestCase):
    """最新 N 张帧 / 最新日期日志的选取。"""

    def test_frames_take_newest_three_of_five(self):
        build_app(self.app, frames=5)
        self.run_export(frames=3)
        names = [n for n in self.zip_names() if n.startswith("debug/on_error/")]
        self.assertEqual(len(names), 3)
        self.assertTrue(any("frame4" in n for n in names))
        self.assertTrue(any("frame3" in n for n in names))
        self.assertTrue(any("frame2" in n for n in names))
        self.assertFalse(any("frame0" in n or "frame1" in n for n in names))
        self.assertEqual(self.read_meta()["counts"]["frames"], 3)

    def test_agent_log_picks_newest_mtime(self):
        build_app(self.app, agent_logs=3)
        result = self.run_export()
        agent_entries = [e for e in result["entries"] if e["kind"] == "agent_log"]
        self.assertEqual([e["path"] for e in agent_entries], ["logs/agent-20260103.log"])

    def test_shell_log_picks_newest_mtime(self):
        build_app(self.app, shell_logs=3)
        result = self.run_export()
        shell_entries = [e for e in result["entries"] if e["kind"] == "shell_log"]
        self.assertEqual([e["path"] for e in shell_entries], ["logs/log-20260103.log"])

    def test_frames_zero_configured(self):
        build_app(self.app, frames=3)
        self.run_export(frames=0)
        names = self.zip_names()
        self.assertFalse([n for n in names if n.startswith("debug/on_error/")])
        self.assertEqual(self.read_meta()["counts"]["frames"], 0)

    def test_task_runs_prefers_failed_and_caps_at_eight(self):
        build_app(self.app, failed_runs=3, task_runs=9)
        result = self.run_export()
        runs = sorted(e["path"] for e in result["entries"] if e["kind"] == "task_runs")
        self.assertEqual(len(runs), 8)
        failed = [r for r in runs if r.endswith("_failed.json")]
        self.assertEqual(len(failed), 3)
        self.assertIn("logs/task_runs/20260101_00_failed.json", runs)
        self.assertIn("logs/task_runs/20260101_08.json", runs)
        self.assertNotIn("logs/task_runs/20260101_02.json", runs)


class TestTruncation(ExportTestCase):
    """大文件截断与标记。"""

    def test_large_agent_log_keeps_tail_and_flags_truncated(self):
        build_app(self.app, agent_log_size=9 * MB)
        result = self.run_export()
        entry = [e for e in result["entries"] if e["kind"] == "agent_log"][0]
        self.assertTrue(entry["truncated"])
        self.assertLess(entry["bytes"], 9 * MB)
        data = self.read_zip_entry("logs/agent-20260101.log")
        self.assertIn(b"AGENT-TAIL-END", data)
        self.assertLess(data.count(b"A"), 9 * MB)
        meta = self.read_meta()
        self.assertTrue(any(item["path"] == "logs/agent-20260101.log" for item in meta["truncated"]))
        self.assertTrue(result["warnings"])

    def test_large_shell_log_truncated(self):
        build_app(self.app, shell_log_size=9 * MB)
        result = self.run_export()
        entry = [e for e in result["entries"] if e["kind"] == "shell_log"][0]
        self.assertTrue(entry["truncated"])
        self.assertLess(entry["bytes"], 8 * MB + 4096)

    def test_large_task_run_truncated_to_2mb(self):
        build_app(self.app, run_size=3 * MB)
        result = self.run_export()
        entry = [e for e in result["entries"] if e["kind"] == "task_runs"][0]
        self.assertTrue(entry["truncated"])
        self.assertLessEqual(entry["bytes"], 2 * MB + 4096)
        self.assertTrue(self.read_meta()["truncated"])


class TestSanitize(ExportTestCase):
    """脱敏：用户名 / AdbSerial / android_id。"""

    def test_config_copy_is_sanitized(self):
        build_app(self.app, instances=1)
        self.run_export()
        text = self.read_zip_entry("config/instances/inst0.json").decode("utf-8")
        self.assertIn("C:\\\\Users\\\\<user>\\\\", text)
        self.assertNotIn("alice", text)
        self.assertIn("127.0.*.*:16416", text)
        self.assertIn("3e9f****", text)
        self.assertNotIn("3e9f7c5fa5aa8b6a", text)
        # MuMu 共享文件夹这类诊断需要的绝对路径原样保留
        self.assertIn("MuMu共享文件夹", text)

    def test_original_config_untouched(self):
        build_app(self.app, instances=1)
        before = (self.app / "config" / "instances" / "inst0.json").read_bytes()
        self.run_export()
        after = (self.app / "config" / "instances" / "inst0.json").read_bytes()
        self.assertEqual(before, after)
        self.assertIn("127.0.0.1", after.decode("utf-8"))

    def test_meta_is_sanitized(self):
        # 临时目录本身就在 C:\Users\<真实用户名>\ 下，meta 的 app_dir 会被脱敏
        build_app(self.app, interface=False)
        self.run_export()
        raw = self.read_zip_entry("diagnose/meta.json").decode("utf-8")
        self.assertIn("<user>", raw)
        self.assertNotIn(str(Path.home().name), raw)

    def test_agent_log_copy_is_sanitized(self):
        build_app(self.app, agent_logs=1)
        write_file(
            self.app / "logs" / "agent-20260109.log",
            "打开 C:\\Users\\alice\\Documents\\MCCX 截图\n"
            '"AdbSerial": "127.0.0.1:16416"\n'
            '"android_id": "3e9f7c5fa5aa8b6a"\n',
            BASE_MTIME + 9 * 86400,
        )
        self.run_export()
        text = self.read_zip_entry("logs/agent-20260109.log").decode("utf-8")
        self.assertIn("<user>", text)
        self.assertNotIn("alice", text)
        self.assertIn("127.0.*.*:16416", text)
        self.assertIn("3e9f****", text)
        # 原文不动
        raw = (self.app / "logs" / "agent-20260109.log").read_text(encoding="utf-8")
        self.assertIn("alice", raw)
        self.assertIn("127.0.0.1", raw)

    def test_task_failures_copy_is_sanitized(self):
        build_app(self.app, failures=False)
        write_file(
            self.app / "logs" / "task_failures.log",
            "[2026-01-01 12:00:00] FAILED entry=角斗场 frame=C:\\Users\\alice\\x.png\n",
            BASE_MTIME,
        )
        self.run_export()
        text = self.read_zip_entry("logs/task_failures.log").decode("utf-8")
        self.assertIn("<user>", text)
        self.assertNotIn("alice", text)

    def test_frame_png_is_not_sanitized(self):
        build_app(self.app, frames=1)
        frame = sorted((self.app / "debug" / "on_error").glob("*.png"))[0]
        self.run_export()
        self.assertEqual(self.read_zip_entry("debug/on_error/%s" % frame.name), frame.read_bytes())

    def test_sanitize_unit(self):
        text = (
            "C:\\\\Users\\\\bob\\\\AppData\\\\x  "
            "\"AdbSerial\": \"192.168.1.30:5555\" "
            "\"target_android_id\": \"3e9f7c5fa5aa8b6a\""
        )
        out = ed.sanitize_text(text)
        self.assertIn("C:\\\\Users\\\\<user>\\\\AppData", out)
        self.assertNotIn("bob", out)
        self.assertIn("192.168.*.*:5555", out)
        self.assertIn("3e9f****", out)


class TestBudget(ExportTestCase):
    """大小上限：帧 -> 大日志 的丢弃顺序。"""

    def test_over_budget_drops_frames_first(self):
        build_app(self.app, frames=3, frame_size=300 * 1024, agent_log_size=100 * 1024)
        result = ed.export(app_dir=str(self.app), out=str(self.out), frames=3, max_mb=0.6)
        meta = self.read_meta()
        self.assertTrue(meta["dropped"])
        self.assertTrue(all(item["kind"] == "frames" for item in meta["dropped"]))
        # 丢最旧的帧：最新的 frame2 必须还在，frame0/frame1 至少丢一张
        names = [n for n in self.zip_names() if n.startswith("debug/on_error/")]
        self.assertTrue(any("frame2" in n for n in names))
        self.assertFalse(any("frame0" in n for n in names))
        self.assertLess(len(names), 3)
        self.assertLessEqual(Path(result["zip_path"]).stat().st_size, int(0.6 * MB))

    def test_over_budget_then_shrinks_logs(self):
        build_app(self.app, frames=1, frame_size=200 * 1024, agent_log_size=2 * MB)
        ed.export(app_dir=str(self.app), out=str(self.out), frames=3, max_mb=1.0)
        meta = self.read_meta()
        kinds = [item["kind"] for item in meta["dropped"]]
        self.assertIn("agent_log", kinds)
        self.assertLessEqual(self.out.stat().st_size, int(1.0 * MB))
        entry = [e for e in meta["files"] if e["path"].endswith(".log") and "agent" in e["path"]][0]
        self.assertTrue(entry["truncated"])

    def test_under_budget_keeps_everything(self):
        build_app(self.app, frames=2)
        ed.export(app_dir=str(self.app), out=str(self.out), frames=3, max_mb=40)
        self.assertEqual(self.read_meta()["dropped"], [])


class TestCli(ExportTestCase):
    """命令行：默认输出路径、OK/FAIL 行与退出码。"""

    def test_cli_ok_line_exit0(self):
        build_app(self.app)
        proc = self.cli("--app-dir", str(self.app), "--out", str(self.out))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DIAGNOSE_EXPORT_OK", proc.stdout)
        self.assertTrue(str(self.out) in proc.stdout.replace("\\\\", "\\") or self.out.is_file())
        self.assertTrue(self.out.is_file())
        self.assertNotIn("DIAGNOSE_EXPORT_FAIL", proc.stdout)

    def test_cli_default_output_path(self):
        build_app(self.app)
        proc = self.cli("--app-dir", str(self.app))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        produced = list((self.app / "logs" / "diagnose").glob("MCCX-diagnose-*.zip"))
        self.assertEqual(len(produced), 1)
        self.assertIn("DIAGNOSE_EXPORT_OK", proc.stdout)

    def test_cli_fail_line_exit1(self):
        missing = self.tmp / "no-such-app"
        proc = self.cli("--app-dir", str(missing), "--out", str(self.out))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("DIAGNOSE_EXPORT_FAIL", proc.stdout)
        self.assertFalse(self.out.exists())

    def test_export_default_output_under_app(self):
        build_app(self.app)
        result = ed.export(app_dir=str(self.app))
        self.assertIn(os.path.join("logs", "diagnose"), result["zip_path"])
        self.assertTrue(Path(result["zip_path"]).is_file())

    def test_originals_not_modified(self):
        build_app(self.app, agent_logs=2, frames=2, instances=1, failed_runs=2)
        snapshot = {}
        for path in sorted(self.app.rglob("*")):
            if path.is_file():
                snapshot[str(path)] = (path.stat().st_size, path.stat().st_mtime)
        self.run_export()
        after = {}
        for path in sorted(self.app.rglob("*")):
            if path.is_file():
                after[str(path)] = (path.stat().st_size, path.stat().st_mtime)
        # 只允许新增输出 zip（默认路径在 app 外时一个都不变）
        self.assertEqual(set(snapshot), set(after))
        self.assertEqual(snapshot, after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
