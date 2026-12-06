#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/release 增量出包与离线验包的单元测试。

运行::

    dist/B/python/python.exe tools/test_release_tools.py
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

TOOLS_DIR = Path(__file__).resolve().parent
RELEASE_DIR = TOOLS_DIR / "release"
VERIFY_SCRIPT = RELEASE_DIR / "verify_package.py"
BUILD_SCRIPT = RELEASE_DIR / "build_incremental_release.py"

PACKAGE_OFFICIAL = "com.megagame.crosscore"
PACKAGE_BILIBILI = "com.megagame.crosscore.bilibili"

INTERFACE_JSON = """{
    "interface_version": 2,
    "name": "MaaCrossCoreX",
    "version": "1.0.8",
    "controller": [
        {
            "name": "Windows",
            "display_short_side": 720
        }
    ]
}
"""

WHITELIST_JSON = """{
  "note": "已脱敏",
  "stores": {}
}
"""

MAA_OPTION_JSON = """{
  "draw_quality": 85,
  "logging": true
}
"""

README_MD = (
    "# MaaCrossCoreX\n"
    "\n"
    "> 项目介绍\n"
    "\n"
    "## v1.0.8 更新\n"
    "\n"
    "- 旧版本内容\n"
    "\n"
    "## v1.0.7 更新\n"
    "\n"
    "- 更旧的内容\n"
)

DIAGNOSTIC_PY = '''"""诊断包导出。"""


def export(path=None):
    return path


def main():
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def shutdown_pipeline(package: str) -> str:
    return json.dumps(
        {
            "关闭游戏": {
                "action": "StopApp",
                "package": package,
                "next": ["关闭游戏_并关闭模拟器"],
            },
            "关闭游戏_并关闭模拟器": {"action": "StopTask"},
        },
        ensure_ascii=False,
        indent=2,
    )


OCR_DUMMY = {
    "resource/model/ocr/det.onnx": b"det-placeholder",
    "resource/model/ocr/rec.onnx": b"rec-placeholder",
    "resource/model/ocr/keys.txt": b"keys-placeholder\n",
}


def base_members() -> dict:
    members = {
        "interface.json": INTERFACE_JSON.encode("utf-8"),
        "README.md": README_MD.encode("utf-8"),
        "config/purchase_whitelist.json": WHITELIST_JSON.encode("utf-8"),
        "config/maa_option.json": MAA_OPTION_JSON.encode("utf-8"),
        "tools/export_diagnostics.py": DIAGNOSTIC_PY.encode("utf-8"),
        "resource/pipeline/base/关闭游戏.json": shutdown_pipeline(PACKAGE_OFFICIAL).encode("utf-8"),
        "resource/official/pipeline/shutdown.json": json.dumps(
            {"关闭游戏_官方": {"action": "DoNothing"}}, ensure_ascii=False
        ).encode("utf-8"),
        "resource/bilibili/pipeline/shutdown.json": json.dumps(
            {"关闭游戏_B服": {"action": "DoNothing"}}, ensure_ascii=False
        ).encode("utf-8"),
        "resource/data/unchanged.txt": b"unchanged-body\n",
    }
    members.update(OCR_DUMMY)
    return members


def write_zip(path: Path, members: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)


def run_script(script: Path, args: list) -> subprocess.CompletedProcess:
    """以 UTF-8 子进程方式运行脚本，避免 Windows 控制台代码页干扰断言。"""
    command = [sys.executable, str(script)] + [str(item) for item in args]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )


def ocr_sha256_args() -> list:
    return ["--skip-ocr-hash"]


def load_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReleaseToolsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="mccx-release-test-")
        self.temp = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def make_base_zip(self, **overrides) -> Path:
        members = base_members()
        members.update(overrides)
        base_zip = self.temp / "base-v1.0.8.zip"
        write_zip(base_zip, members)
        return base_zip

    def verify(self, zip_path: Path, version: str, extra=None, skip_maa=True) -> subprocess.CompletedProcess:
        args = ["--zip", zip_path, "--version", version]
        args += ocr_sha256_args()
        if skip_maa:
            args.append("--skip-maa")
        args += list(extra or [])
        return run_script(VERIFY_SCRIPT, args)


class IncrementalBuildTests(ReleaseToolsTestCase):
    def test_incremental_build_updates_interface_map_and_readme(self) -> None:
        base_zip = self.make_base_zip()
        mapped_local = self.temp / "unchanged.txt"
        mapped_local.write_bytes(b"brand-new-body\n")
        notes = self.temp / "notes.md"
        notes.write_text("## v1.0.9 更新\n\n- 新版本内容\n", encoding="utf-8")
        out_zip = self.temp / "out-v1.0.9.zip"
        sha256_out = self.temp / "out-v1.0.9.zip.sha256"
        manifest_out = self.temp / "manifest.json"

        result = run_script(
            BUILD_SCRIPT,
            [
                "--base-zip", base_zip,
                "--out-zip", out_zip,
                "--version", "1.0.9",
                "--map", "{}={}".format(mapped_local, "resource/data/unchanged.txt"),
                "--readme-prepend-file", notes,
                "--sha256-out", sha256_out,
                "--manifest-out", manifest_out,
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        with zipfile.ZipFile(out_zip) as archive:
            interface = json.loads(archive.read("interface.json").decode("utf-8-sig"))
            self.assertEqual(interface["version"], "1.0.9")
            self.assertIn('    "version": "1.0.9"', archive.read("interface.json").decode("utf-8-sig"))
            whitelist = archive.read("config/purchase_whitelist.json").decode("utf-8-sig")
            self.assertEqual(whitelist, WHITELIST_JSON)
            self.assertIn("已脱敏", whitelist)
            self.assertEqual(archive.read("resource/data/unchanged.txt"), b"brand-new-body\n")
            readme = archive.read("README.md").decode("utf-8-sig")
            self.assertIn("## v1.0.9 更新", readme)
            self.assertLess(readme.index("## v1.0.9 更新"), readme.index("## v1.0.8 更新"))
            self.assertIn("- 旧版本内容", readme)
            self.assertEqual(
                archive.read("resource/pipeline/base/关闭游戏.json"),
                base_members()["resource/pipeline/base/关闭游戏.json"],
            )

        digest = hashlib.sha256(out_zip.read_bytes()).hexdigest()
        recorded = sha256_out.read_text(encoding="utf-8")
        self.assertEqual(recorded, "{}  {}\n".format(digest, out_zip.name))

        manifest = json.loads(manifest_out.read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "1.0.9")
        self.assertEqual(manifest["out_sha256"], digest)
        self.assertIn("resource/data/unchanged.txt", manifest["replaced_entries"])
        self.assertIn("interface.json", manifest["replaced_entries"])
        self.assertIn("README.md", manifest["replaced_entries"])
        self.assertEqual(manifest["added_entries"], [])

        verified = self.verify(out_zip, "1.0.9", extra=["--sha256-file", sha256_out])
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        self.assertIn("PACKAGE_VERIFY_PASS", verified.stdout)

    def test_unknown_mapping_requires_allow_new(self) -> None:
        base_zip = self.make_base_zip()
        extra_local = self.temp / "extra.txt"
        extra_local.write_bytes(b"extra\n")
        out_zip = self.temp / "out-unknown.zip"

        denied = run_script(
            BUILD_SCRIPT,
            [
                "--base-zip", base_zip,
                "--out-zip", out_zip,
                "--version", "1.0.9",
                "--map", "{}={}".format(extra_local, "resource/data/unknown.txt"),
            ],
        )
        self.assertEqual(denied.returncode, 1)
        self.assertIn("BUILD_INCREMENTAL_FAIL", denied.stderr)
        self.assertFalse(out_zip.exists())

        allowed = run_script(
            BUILD_SCRIPT,
            [
                "--base-zip", base_zip,
                "--out-zip", out_zip,
                "--version", "1.0.9",
                "--map", "{}={}".format(extra_local, "resource/data/unknown.txt"),
                "--allow-new",
            ],
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        with zipfile.ZipFile(out_zip) as archive:
            self.assertIn("resource/data/unknown.txt", archive.namelist())
            self.assertEqual(archive.read("resource/data/unknown.txt"), b"extra\n")


class VerifyPackageTests(ReleaseToolsTestCase):
    def test_clean_package_passes(self) -> None:
        base_zip = self.make_base_zip()
        result = self.verify(base_zip, "1.0.8")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PACKAGE_VERIFY_PASS", result.stdout)

    def test_blocks_runtime_logs_path(self) -> None:
        base_zip = self.make_base_zip(**{"logs/a.log": b"trace\n"})
        result = self.verify(base_zip, "1.0.8")
        self.assertEqual(result.returncode, 1)
        self.assertIn("运行态", result.stderr)

    def test_blocks_keep_ui_assets(self) -> None:
        option = json.dumps({"draw_quality": 85, "keep_ui_assets": True}, indent=2) + "\n"
        base_zip = self.make_base_zip(**{"config/maa_option.json": option.encode("utf-8")})
        result = self.verify(base_zip, "1.0.8")
        self.assertEqual(result.returncode, 1)
        self.assertIn("keep_ui_assets", result.stderr)

    def test_blocks_unsanitized_whitelist(self) -> None:
        base_zip = self.make_base_zip(
            **{"config/purchase_whitelist.json": '{"stores": {}}\n'.encode("utf-8")}
        )
        result = self.verify(base_zip, "1.0.8")
        self.assertEqual(result.returncode, 1)
        self.assertIn("已脱敏", result.stderr)

    def test_blocks_version_mismatch(self) -> None:
        base_zip = self.make_base_zip()
        result = self.verify(base_zip, "1.0.9")
        self.assertEqual(result.returncode, 1)
        self.assertIn("version", result.stderr)

    def test_blocks_sha256_mismatch(self) -> None:
        base_zip = self.make_base_zip()
        sha256_file = self.temp / "base.sha256"
        sha256_file.write_text(
            "{}  {}\n".format("0" * 64, base_zip.name), encoding="utf-8"
        )
        result = self.verify(base_zip, "1.0.8", extra=["--sha256-file", sha256_file])
        self.assertEqual(result.returncode, 1)
        self.assertIn("SHA-256", result.stderr)

    def test_sha256_file_name_mismatch_blocks(self) -> None:
        base_zip = self.make_base_zip()
        digest = hashlib.sha256(base_zip.read_bytes()).hexdigest()
        sha256_file = self.temp / "base.sha256"
        sha256_file.write_text("{}  other.zip\n".format(digest), encoding="utf-8")
        result = self.verify(base_zip, "1.0.8", extra=["--sha256-file", sha256_file])
        self.assertEqual(result.returncode, 1)
        self.assertIn("文件名", result.stderr)


class NodeDataCompatTests(unittest.TestCase):
    """resource.get_node_data 返回 dict 风格的 action 时必须仍能取到 package。"""

    def test_node_action_dict_and_flat_forms(self) -> None:
        module = load_module(VERIFY_SCRIPT, "mccx_verify_package_under_test")
        nested = {"action": {"type": "StopApp", "param": {"package": PACKAGE_OFFICIAL}}}
        flat = {"action": "StopApp", "package": PACKAGE_BILIBILI}
        self.assertEqual(module._node_action_package(nested), ("StopApp", PACKAGE_OFFICIAL))
        self.assertEqual(module._node_action_package(flat), ("StopApp", PACKAGE_BILIBILI))


if __name__ == "__main__":
    unittest.main(verbosity=2)
