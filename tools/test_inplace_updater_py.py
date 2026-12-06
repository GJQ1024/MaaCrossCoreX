#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TDD 单元测试：tools/updater_apply.py 与 tools/release/build_release_assets.py。

运行::

    dist/B/python/python.exe -m unittest discover -s tools -p "test_inplace_updater_py.py" -v
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
UPDATER_SCRIPT = TOOLS_DIR / "updater_apply.py"
BUILD_ASSETS_SCRIPT = TOOLS_DIR / "release" / "build_release_assets.py"


def _load_module(path: Path, name: str):
    if not path.is_file():
        raise FileNotFoundError(f"Module not found: {path}")
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _write_zip(zip_path: Path, entries: dict[str, bytes]) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, data in entries.items():
            zf.writestr(rel, data)


class TestConfigClassificationAndHashes(unittest.TestCase):
    def setUp(self) -> None:
        self.updater = _load_module(UPDATER_SCRIPT, "updater_apply_under_test")

    def test_tier1_never_touch_paths(self) -> None:
        tier1_cases = [
            "config/config.json",
            "config/device_identity.json",
            "config/maa_option.json",
            "config/instances/default.json",
            "config/instances/sub/a.json",
            "config/resource_stats/daily.json",
            "config/task_memory/state.json",
            "task_memory.json",
            "jdc_state.json",
            "config/job_next/queue.json",
            "config/alien_shop_week_2026W49.json",
            "config/chip_synth_filter_main.json",
            "config/limited_trade_event1.json",
            "logs/gui.log",
            "debug/shot.png",
            "backup/old.zip",
            "temp/cache.bin",
            "screenshots/1.png",
            "sandbox/test.txt",
        ]
        for rel in tier1_cases:
            with self.subTest(rel=rel):
                self.assertEqual(
                    self.updater.classify_config_path(rel),
                    self.updater.TIER1_NEVER_TOUCH,
                )

    def test_tier2_and_tier3_and_regular_paths(self) -> None:
        self.assertEqual(
            self.updater.classify_config_path("config/purchase_whitelist.json"),
            self.updater.TIER3_OFFICIAL_MERGE,
        )
        for rel in [
            "config/arena_settings.json",
            "config/chip_target.json",
            "config/orders_source.example.json",
            "config/custom_unknown.json",
        ]:
            with self.subTest(rel=rel):
                self.assertEqual(
                    self.updater.classify_config_path(rel),
                    self.updater.TIER2_ADD_IF_MISSING,
                )
        for rel in [
            "MaaCrossCoreX.exe",
            "libs/MFAAvalonia.Core.dll",
            "resource/pipeline/main.json",
            "agent/main.py",
            "interface.json",
            "README.md",
        ]:
            with self.subTest(rel=rel):
                self.assertEqual(
                    self.updater.classify_config_path(rel),
                    self.updater.REGULAR_REPLACE,
                )

    def test_compute_dual_sha256_handles_bom_and_crlf(self) -> None:
        lf_bytes = b'{\n  "a": 1\n}\n'
        bom_crlf_bytes = b"\xef\xbb\xbf" + lf_bytes.replace(b"\n", b"\r\n")

        raw_lf, norm_lf = self.updater.compute_dual_sha256(lf_bytes)
        raw_crlf, norm_crlf = self.updater.compute_dual_sha256(bom_crlf_bytes)

        self.assertEqual(raw_lf, hashlib.sha256(lf_bytes).hexdigest().lower())
        self.assertEqual(raw_crlf, hashlib.sha256(bom_crlf_bytes).hexdigest().lower())
        self.assertNotEqual(raw_lf, raw_crlf)
        self.assertEqual(norm_lf, norm_crlf)


class TestUpdaterApplyTransactions(unittest.TestCase):
    def setUp(self) -> None:
        self.updater = _load_module(UPDATER_SCRIPT, "updater_apply_tx_test")
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.install_root = self.root / "install"
        self.stage_dir = self.install_root / "temp" / "inplace_stage"
        self.backup_dir = self.install_root / "temp" / "inplace_backup"
        self.plan_path = self.install_root / "temp" / "pending-update.json"
        self.install_root.mkdir(parents=True)
        self.stage_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _put(self, base: Path, rel: str, content: bytes) -> Path:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)
        return p

    def _write_plan(self, overrides: dict | None = None) -> Path:
        plan = {
            "schema_version": 1,
            "install_root": str(self.install_root),
            "stage_dir": str(self.stage_dir),
            "backup_dir": str(self.backup_dir),
            "target_version": "1.0.10",
            "wait_pid": 0,
            "wait_timeout_sec": 5,
            "restart_exe": str(self.install_root / "MaaCrossCoreX.exe"),
            "restart_args": [],
            "deleted_paths": [],
            "official_whitelist_hashes": [],
            "temp_python_root": None,
        }
        if overrides:
            plan.update(overrides)
        self.plan_path.parent.mkdir(parents=True, exist_ok=True)
        self.plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        return self.plan_path

    def test_apply_protects_tier1_tier2_and_updates_unmodified_whitelist(self) -> None:
        official_v9 = b"\xef\xbb\xbf{\r\n  \"items\": [\"old\"]\r\n}\r\n"
        official_v10 = b'{\n  "items": ["old", "new"]\n}\n'
        raw_h, norm_h = self.updater.compute_dual_sha256(official_v9)

        # Existing install files
        self._put(self.install_root, "MaaCrossCoreX.exe", b"OLD_EXE")
        self._put(self.install_root, "interface.json", b'{"version":"1.0.9"}')
        self._put(self.install_root, "old/obsolete.json", b"OBSOLETE")
        self._put(self.install_root, "config/config.json", b'{"user":"keep"}')
        self._put(self.install_root, "config/instances/default.json", b'{"inst":"keep"}')
        self._put(self.install_root, "config/device_identity.json", b'{"dev":"keep"}')
        self._put(self.install_root, "config/resource_stats/s.json", b'{"stat":1}')
        self._put(self.install_root, "logs/run.log", b"user log")
        self._put(self.install_root, "appsettings.json", b'{"local":true}')
        self._put(self.install_root, "config/arena_settings.json", b'{"arena":"user"}')
        self._put(self.install_root, "config/purchase_whitelist.json", official_v9)

        # Staged update files
        self._put(self.stage_dir, "MaaCrossCoreX.exe", b"NEW_EXE")
        self._put(self.stage_dir, "interface.json", b'{"version":"1.0.10"}')
        self._put(self.stage_dir, "resource/new_task.json", b'{"task":1}')
        self._put(self.stage_dir, "patch-meta.json", b'{"schema_version":1}')
        self._put(self.stage_dir, "config/config.json", b'{"user":"DEFAULT_OVERWRITE"}')
        self._put(self.stage_dir, "config/instances/default.json", b'{"inst":"DEFAULT"}')
        self._put(self.stage_dir, "appsettings.json", b'{"local":false}')
        self._put(self.stage_dir, "config/arena_settings.json", b'{"arena":"default"}')
        self._put(self.stage_dir, "config/chip_target.json", b'{"chip":"new_default"}')
        self._put(self.stage_dir, "config/purchase_whitelist.json", official_v10)

        self._write_plan(
            {
                "deleted_paths": [
                    "old/obsolete.json",
                    "config/config.json",
                    "config/arena_settings.json",
                ],
                "official_whitelist_hashes": [norm_h.upper()],
            }
        )

        rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])
        self.assertEqual(rc, 0)

        # Regular replacements & additions
        self.assertEqual((self.install_root / "MaaCrossCoreX.exe").read_bytes(), b"NEW_EXE")
        self.assertEqual((self.install_root / "interface.json").read_bytes(), b'{"version":"1.0.10"}')
        self.assertEqual((self.install_root / "resource/new_task.json").read_bytes(), b'{"task":1}')
        self.assertFalse((self.install_root / "patch-meta.json").exists())
        self.assertFalse((self.install_root / "old/obsolete.json").exists())

        # Tier 1 untouched (neither overwritten nor deleted)
        self.assertEqual((self.install_root / "config/config.json").read_bytes(), b'{"user":"keep"}')
        self.assertEqual((self.install_root / "config/instances/default.json").read_bytes(), b'{"inst":"keep"}')
        self.assertEqual((self.install_root / "appsettings.json").read_bytes(), b'{"local":true}')

        # Tier 2: existing kept, missing added
        self.assertEqual((self.install_root / "config/arena_settings.json").read_bytes(), b'{"arena":"user"}')
        self.assertEqual((self.install_root / "config/chip_target.json").read_bytes(), b'{"chip":"new_default"}')

        # Tier 3: matched official hash -> updated in place
        self.assertEqual((self.install_root / "config/purchase_whitelist.json").read_bytes(), official_v10)
        self.assertFalse((self.install_root / "config/purchase_whitelist.json.new").exists())

        # Cleanup & receipt
        self.assertFalse(self.stage_dir.exists())
        self.assertFalse(self.backup_dir.exists())
        self.assertFalse(self.plan_path.exists())
        receipt = json.loads((self.install_root / "temp/update-completed.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["schema_version"], 1)
        self.assertEqual(receipt["target_version"], "1.0.10")
        self.assertFalse(receipt["whitelist_saved_as_new"])
        self.assertEqual(receipt["deleted_count"], 1)

    def test_tier3_customized_whitelist_preserved_and_new_written(self) -> None:
        user_custom = b'{"items":["my_custom_item"]}\n'
        official_v10 = b'{"items":["official_v10"]}\n'

        self._put(self.install_root, "config/purchase_whitelist.json", user_custom)
        self._put(self.stage_dir, "config/purchase_whitelist.json", official_v10)
        self._write_plan({"official_whitelist_hashes": ["0" * 64]})

        rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])
        self.assertEqual(rc, 0)

        self.assertEqual((self.install_root / "config/purchase_whitelist.json").read_bytes(), user_custom)
        self.assertEqual((self.install_root / "config/purchase_whitelist.json.new").read_bytes(), official_v10)
        receipt = json.loads((self.install_root / "temp/update-completed.json").read_text(encoding="utf-8"))
        self.assertTrue(receipt["whitelist_saved_as_new"])

    def test_appsettings_written_when_missing_and_deleted_rollback(self) -> None:
        self._put(self.stage_dir, "appsettings.json", b'{"fresh":true}')
        self._write_plan()
        rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])
        self.assertEqual(rc, 0)
        self.assertEqual((self.install_root / "appsettings.json").read_bytes(), b'{"fresh":true}')

    def test_delete_stage_failure_rolls_back_both_writes_and_deletes(self) -> None:
        self._put(self.install_root, "keep.txt", b"OLD_KEEP")
        self._put(self.install_root, "del1.txt", b"DEL1")
        self._put(self.install_root, "del2.txt", b"DEL2")
        self._put(self.stage_dir, "keep.txt", b"NEW_KEEP")
        self._put(self.stage_dir, "new_file.txt", b"NEW_FILE")
        self._write_plan({"deleted_paths": ["del1.txt", "del2.txt"]})

        real_move = self.updater.shutil.move

        def failing_move(src, dst):
            if str(src).endswith("del2.txt"):
                raise PermissionError("Simulated locked del2.txt")
            return real_move(src, dst)

        with mock.patch.object(self.updater.shutil, "move", side_effect=failing_move):
            rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])

        self.assertNotEqual(rc, 0)
        self.assertEqual((self.install_root / "keep.txt").read_bytes(), b"OLD_KEEP")
        self.assertEqual((self.install_root / "del1.txt").read_bytes(), b"DEL1")
        self.assertEqual((self.install_root / "del2.txt").read_bytes(), b"DEL2")
        self.assertFalse((self.install_root / "new_file.txt").exists())

    def test_mid_flight_failure_triggers_full_rollback(self) -> None:
        self._put(self.install_root, "a_first.txt", b"OLD_A")
        self._put(self.install_root, "b_second.txt", b"OLD_B")
        self._put(self.install_root, "obsolete.txt", b"OLD_OBSOLETE")

        self._put(self.stage_dir, "a_first.txt", b"NEW_A")
        self._put(self.stage_dir, "b_second.txt", b"NEW_B")
        self._put(self.stage_dir, "c_created.txt", b"BRAND_NEW")
        self._write_plan({"deleted_paths": ["obsolete.txt"]})

        real_replace = self.updater._atomic_replace_file

        def failing_replace(src: Path, dst: Path, **kwargs):
            if dst.name == "b_second.txt":
                raise OSError("Simulated disk I/O failure on b_second.txt")
            return real_replace(src, dst, **kwargs)

        with mock.patch.object(self.updater, "_atomic_replace_file", side_effect=failing_replace):
            rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])

        self.assertNotEqual(rc, 0)
        self.assertEqual((self.install_root / "a_first.txt").read_bytes(), b"OLD_A")
        self.assertEqual((self.install_root / "b_second.txt").read_bytes(), b"OLD_B")
        self.assertEqual((self.install_root / "obsolete.txt").read_bytes(), b"OLD_OBSOLETE")
        self.assertFalse((self.install_root / "c_created.txt").exists())

        failed_path = self.install_root / "temp/update-failed.json"
        self.assertTrue(failed_path.is_file())
        failed = json.loads(failed_path.read_text(encoding="utf-8"))
        self.assertEqual(failed["schema_version"], 1)
        self.assertIn("b_second.txt", failed["error"])

    def test_wait_pid_exits_and_timeout_blocks_without_touching_files(self) -> None:
        # 1) Short-lived child exits cleanly -> succeeds
        self._put(self.install_root, "hello.txt", b"OLD")
        self._put(self.stage_dir, "hello.txt", b"NEW")
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.2)"])
        try:
            self._write_plan({"wait_pid": proc.pid, "wait_timeout_sec": 10})
            rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])
            self.assertEqual(rc, 0)
            self.assertEqual((self.install_root / "hello.txt").read_bytes(), b"NEW")
        finally:
            proc.wait(timeout=5)

        # 2) Long-lived child exceeds wait_timeout_sec -> fails without modifying install_root
        self.stage_dir.mkdir(parents=True, exist_ok=True)
        self._put(self.stage_dir, "hello.txt", b"SHOULD_NOT_APPLY")
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self._write_plan({"wait_pid": sleeper.pid, "wait_timeout_sec": 0.4})
            rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])
            self.assertNotEqual(rc, 0)
            self.assertEqual((self.install_root / "hello.txt").read_bytes(), b"NEW")
            failed = json.loads((self.install_root / "temp/update-failed.json").read_text(encoding="utf-8"))
            self.assertEqual(failed["stage"], "wait_pid")
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=5)

    def test_rejects_path_traversal_in_deleted_paths(self) -> None:
        self._put(self.stage_dir, "ok.txt", b"OK")
        self._write_plan({"deleted_paths": ["../escape.txt"]})
        rc = self.updater.main(["--plan", str(self.plan_path), "--no-restart"])
        self.assertNotEqual(rc, 0)
        self.assertTrue((self.install_root / "temp/update-failed.json").is_file())


class TestBuildReleaseAssets(unittest.TestCase):
    def setUp(self) -> None:
        self.builder = _load_module(BUILD_ASSETS_SCRIPT, "build_release_assets_under_test")
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_classify_apply_mode_rules(self) -> None:
        mode, py = self.builder.classify_apply_mode(
            ["interface.json", "resource/pipeline/a.json", "agent/main.py", "README.md", "tools/updater_apply.py"]
        )
        self.assertEqual(mode, "hot")
        self.assertFalse(py)

        mode, py = self.builder.classify_apply_mode(["libs/MFAAvalonia.Core.dll", "interface.json"])
        self.assertEqual(mode, "restart")
        self.assertFalse(py)

        mode, py = self.builder.classify_apply_mode(["MaaCrossCoreX.exe"])
        self.assertEqual(mode, "restart")
        self.assertFalse(py)

        mode, py = self.builder.classify_apply_mode(["python/Lib/site.py"])
        self.assertEqual(mode, "restart")
        self.assertTrue(py)

        mode, py = self.builder.classify_apply_mode(["MaaCrossCoreX.deps.json"])
        self.assertEqual(mode, "restart")
        self.assertFalse(py)

    def test_build_assets_generates_hot_and_restart_patches_and_manifest(self) -> None:
        wl_v8 = b'{\n  "v": 8\n}\n'
        wl_v9 = b"\xef\xbb\xbf{\r\n  \"v\": 9\r\n}\r\n"
        wl_v10 = b'{\n  "v": 10\n}\n'

        base_v8 = self.root / "MaaCrossCoreX-win-x64-v1.0.8.zip"
        base_v9 = self.root / "MaaCrossCoreX-win-x64-v1.0.9.zip"
        target_v10 = self.root / "MaaCrossCoreX-win-x64-v1.0.10.zip"
        out_dir = self.root / "out"

        _write_zip(
            base_v8,
            {
                "MaaCrossCoreX.exe": b"EXE_V8",
                "libs/core.dll": b"DLL_V8",
                "python/python.exe": b"PY_V8",
                "interface.json": b'{"version":"1.0.8"}',
                "resource/old_only.json": b"DROP_ME",
                "config/config.json": b'{"user":"default"}',
                "config/deprecated_cfg.json": b'{"keep_user_cfg":true}',
                "config/purchase_whitelist.json": wl_v8,
            },
        )
        _write_zip(
            base_v9,
            {
                "MaaCrossCoreX.exe": b"EXE_V10",
                "libs/core.dll": b"DLL_V10",
                "python/python.exe": b"PY_V10",
                "interface.json": b'{"version":"1.0.9"}',
                "resource/task.json": b'{"step":1}',
                "config/purchase_whitelist.json": wl_v9,
            },
        )
        _write_zip(
            target_v10,
            {
                "MaaCrossCoreX.exe": b"EXE_V10",
                "libs/core.dll": b"DLL_V10",
                "python/python.exe": b"PY_V10",
                "interface.json": b'{"version":"1.0.10"}',
                "resource/task.json": b'{"step":2}',
                "agent/helper.py": b"print('hi')\n",
                "config/purchase_whitelist.json": wl_v10,
                "logs/should_not_ship.log": b"junk",
            },
        )

        rc = self.builder.main(
            [
                "--target-zip",
                str(target_v10),
                "--version",
                "1.0.10",
                "--base-zip",
                f"v1.0.8={base_v8}",
                "--base-zip",
                f"1.0.9={base_v9}",
                "--base-url",
                "http://127.0.0.1:18080/releases",
                "--notes",
                "Test release 1.0.10",
                "--out-dir",
                str(out_dir),
            ]
        )
        self.assertEqual(rc, 0)

        manifest_path = out_dir / "update-manifest.json"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["version"], "1.0.10")
        self.assertEqual(manifest["release_tag"], "v1.0.10")
        self.assertEqual(manifest["notes_summary"], "Test release 1.0.10")
        self.assertEqual(
            manifest["full_package"]["url"],
            "http://127.0.0.1:18080/releases/MaaCrossCoreX-win-x64-v1.0.10.zip",
        )
        self.assertEqual(manifest["full_package"]["apply_mode"], "restart")
        self.assertTrue(manifest["full_package"]["touches_python"])

        patches_by_from = {p["from_version"]: p for p in manifest["patches"]}
        self.assertEqual(set(patches_by_from.keys()), {"1.0.8", "1.0.9"})

        # v1.0.8 -> v1.0.10 touches exe/dll/python -> restart & touches_python=True
        p8 = patches_by_from["1.0.8"]
        self.assertEqual(p8["name"], "MaaCrossCoreX-patch-v1.0.8-to-v1.0.10.zip")
        self.assertEqual(p8["apply_mode"], "restart")
        self.assertTrue(p8["touches_python"])
        self.assertEqual(p8["deleted_paths"], ["resource/old_only.json"])
        self.assertNotIn("config/deprecated_cfg.json", p8["deleted_paths"])
        self.assertTrue((out_dir / f"{p8['name']}.sha256").is_file())

        # v1.0.9 -> v1.0.10 only touches interface.json, resource/task.json, agent/helper.py, whitelist -> hot
        p9 = patches_by_from["1.0.9"]
        self.assertEqual(p9["name"], "MaaCrossCoreX-patch-v1.0.9-to-v1.0.10.zip")
        self.assertEqual(p9["apply_mode"], "hot")
        self.assertFalse(p9["touches_python"])
        self.assertEqual(p9["deleted_paths"], [])

        with zipfile.ZipFile(out_dir / p9["name"]) as zf:
            names = set(zf.namelist())
            self.assertIn("patch-meta.json", names)
            self.assertIn("interface.json", names)
            self.assertIn("resource/task.json", names)
            self.assertIn("agent/helper.py", names)
            self.assertIn("config/purchase_whitelist.json", names)
            self.assertNotIn("MaaCrossCoreX.exe", names)
            self.assertNotIn("logs/should_not_ship.log", names)
            meta = json.loads(zf.read("patch-meta.json").decode("utf-8"))
            self.assertEqual(meta["from_version"], "1.0.9")
            self.assertEqual(meta["to_version"], "1.0.10")
            self.assertEqual(meta["apply_mode"], "hot")
            self.assertFalse(meta["touches_python"])

        # Official whitelist hashes collected from v8, v9 (raw + normalized), and v10
        hashes = set(manifest["config_policy"]["official_whitelist_hashes"])
        for blob in (wl_v8, wl_v9, wl_v10):
            raw_h = hashlib.sha256(blob).hexdigest().lower()
            norm = (blob[3:] if blob.startswith(b"\xef\xbb\xbf") else blob).replace(b"\r\n", b"\n")
            norm_h = hashlib.sha256(norm).hexdigest().lower()
            self.assertIn(raw_h, hashes)
            self.assertIn(norm_h, hashes)


if __name__ == "__main__":
    unittest.main()
