#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCCX Windows 发布包离线验包脚本（方案 A 必查项）。

只读：不会修改被验包文件，不访问设备，不上传任何内容。

用法::

    python tools/release/verify_package.py --zip <path> --version <ver> \
        [--sha256-file <path>] [--skip-maa] [--skip-ocr-hash] [--json-out <path>]

退出码：0 = PASS，1 = 校验失败，2 = 参数/环境问题。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

OCR_SHA256 = {
    "det.onnx": "767e663dded50813dca0abc9a49859e345e0f74a48b387661188f096a9211d74",
    "rec.onnx": "da4815ea386ee8083be319da8d20e70f4fdb0b6404ba0d2da7f675831e1b37fa",
    "keys.txt": "28b2362ad4ab2dc38769aa72feb535e3a9ddb3fd2a7585a05920e6393b1dc7f7",
}
OCR_MEMBERS = tuple("resource/model/ocr/" + name for name in OCR_SHA256)

CHANNELS = {
    "official": "com.megagame.crosscore",
    "bilibili": "com.megagame.crosscore.bilibili",
}
SHUTDOWN_NODE = "关闭游戏"

# 运行态 / 身份 / 日志 / 证据等不得进入公开包的路径片段（小写匹配）。
FORBIDDEN_SUBSTRINGS = (
    "config/instances/",
    "device_identity.json",
    "jdc_state.json",
    "task_memory.json",
    "logs/",
    "debug/",
    "screenshots/",
    "sandbox/",
    ".tmp/",
    "evidence/",
    "__pycache__/",
    ".pyc",
)

INTERFACE_MEMBER = "interface.json"
README_MEMBER = "README.md"
MAA_OPTION_MEMBER = "config/maa_option.json"
WHITELIST_MEMBER = "config/purchase_whitelist.json"
DIAGNOSTIC_MEMBER = "tools/export_diagnostics.py"
WHITELIST_MARKER = "已脱敏"


class VerifyError(Exception):
    """单项校验失败。"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise VerifyError(message)


class Reporter:
    """按顺序记录每项检查，失败即抛出。"""

    def __init__(self) -> None:
        self.checks: list[dict] = []

    def run(self, check_id: str, func):
        try:
            detail = func()
        except VerifyError as exc:
            self.checks.append({"id": check_id, "ok": False, "detail": str(exc)})
            raise
        except Exception as exc:  # noqa: BLE001 - 统一收敛为校验失败
            message = "{}: {}".format(type(exc).__name__, exc)
            self.checks.append({"id": check_id, "ok": False, "detail": message})
            raise VerifyError(message) from exc
        self.checks.append({"id": check_id, "ok": True, "detail": detail or ""})
        return detail


def read_archive_text(archive: zipfile.ZipFile, member: str) -> str:
    raw = archive.read(member)
    return raw.decode("utf-8-sig")


def check_names(archive: zipfile.ZipFile) -> str:
    names = archive.namelist()
    require(len(names) > 0, "ZIP 为空")
    duplicate = sorted(
        name for name, count in Counter(names).items() if count > 1
    )
    require(not duplicate, "ZIP 存在重名成员: {!r}".format(duplicate[:10]))
    unsafe = []
    for name in names:
        pure = PurePosixPath(name)
        if (
            not name
            or name.startswith("/")
            or "\\" in name
            or ".." in pure.parts
            or pure.is_absolute()
        ):
            unsafe.append(name)
    require(not unsafe, "ZIP 存在不安全/绝对路径: {!r}".format(unsafe[:10]))
    require(INTERFACE_MEMBER in names, "ZIP 根目录缺 interface.json（疑似多包了一层目录）")
    offenders = [
        name
        for name in names
        if any(token in name.lower() for token in FORBIDDEN_SUBSTRINGS)
    ]
    require(
        not offenders,
        "ZIP 包含运行态/身份/日志路径: {!r}".format(offenders[:20]),
    )
    return "{} entries, runtime_state=excluded".format(len(names))


def check_maa_option(archive: zipfile.ZipFile) -> str:
    if MAA_OPTION_MEMBER not in archive.namelist():
        return "absent"
    raw = archive.read(MAA_OPTION_MEMBER)
    require(
        b"keep_ui_assets" not in raw,
        "{} 含开发调试字段 keep_ui_assets".format(MAA_OPTION_MEMBER),
    )
    text = raw.decode("utf-8-sig")
    try:
        json.loads(text)
    except ValueError as exc:
        raise VerifyError("{} 不是合法 JSON: {}".format(MAA_OPTION_MEMBER, exc)) from exc
    return "present, no keep_ui_assets"


def check_whitelist(archive: zipfile.ZipFile) -> str:
    names = archive.namelist()
    require(
        WHITELIST_MEMBER in names,
        "ZIP 缺 {}".format(WHITELIST_MEMBER),
    )
    text = read_archive_text(archive, WHITELIST_MEMBER)
    require(
        WHITELIST_MARKER in text,
        "{} 未脱敏（缺 {}）".format(WHITELIST_MEMBER, WHITELIST_MARKER),
    )
    try:
        json.loads(text)
    except ValueError as exc:
        raise VerifyError("{} 不是合法 JSON: {}".format(WHITELIST_MEMBER, exc)) from exc
    return "sanitized"


def check_interface(archive: zipfile.ZipFile, expected_version: str) -> str:
    text = read_archive_text(archive, INTERFACE_MEMBER)
    try:
        interface = json.loads(text)
    except ValueError as exc:
        raise VerifyError("interface.json 不是合法 JSON: {}".format(exc)) from exc
    version = interface.get("version")
    require(
        isinstance(version, str) and version.strip() == expected_version,
        "interface.json version={!r}，期望 {!r}".format(version, expected_version),
    )
    controller = interface.get("controller")
    require(
        isinstance(controller, list) and controller and isinstance(controller[0], dict),
        "interface.json 缺 controller[0]",
    )
    short_side = controller[0].get("display_short_side")
    require(
        short_side == 720,
        "interface.json controller[0].display_short_side={!r}，期望 720".format(short_side),
    )
    return "version={} display_short_side=720".format(expected_version)


def check_diagnostic_import(archive: zipfile.ZipFile, temp: Path) -> str:
    names = archive.namelist()
    require(DIAGNOSTIC_MEMBER in names, "ZIP 缺 {}".format(DIAGNOSTIC_MEMBER))
    isolated = temp / "diagnostic-import"
    isolated.mkdir(parents=True, exist_ok=True)
    target = isolated / "export_diagnostics.py"
    target.write_bytes(archive.read(DIAGNOSTIC_MEMBER))
    spec = importlib.util.spec_from_file_location("mccx_export_diagnostics_verify", target)
    require(
        spec is not None and spec.loader is not None,
        "无法为 tools/export_diagnostics.py 构建 import spec",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(
        callable(getattr(module, "export", None)),
        "tools/export_diagnostics.py 缺 export()",
    )
    require(
        callable(getattr(module, "main", None)),
        "tools/export_diagnostics.py 缺 main()",
    )
    return "importable, export/main present"


def check_ocr(archive: zipfile.ZipFile, skip_hash: bool) -> str:
    names = set(archive.namelist())
    missing = [member for member in OCR_MEMBERS if member not in names]
    require(not missing, "ZIP 缺 OCR 文件: {!r}".format(missing))
    if skip_hash:
        return "present, hash=skipped"
    mismatched = []
    for member in OCR_MEMBERS:
        expected = OCR_SHA256[PurePosixPath(member).name]
        digest = hashlib.sha256(archive.read(member)).hexdigest()
        if digest != expected:
            mismatched.append("{}={}".format(member, digest))
    require(not mismatched, "OCR SHA-256 不符: {!r}".format(mismatched))
    return "3/3 sha256 matched"


def check_sha256_file(zip_path: Path, sha256_file: Path) -> str:
    require(sha256_file.is_file(), "sha256 文件不存在: {}".format(sha256_file))
    text = sha256_file.read_text(encoding="utf-8-sig")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    require(bool(lines), "sha256 文件为空: {}".format(sha256_file))
    fields = lines[0].split()
    require(len(fields) >= 1, "sha256 文件首行格式非法: {!r}".format(lines[0]))
    recorded = fields[0].lower()
    require(
        len(recorded) == 64 and all(ch in "0123456789abcdef" for ch in recorded),
        "sha256 文件首列不是 64 位十六进制: {!r}".format(fields[0]),
    )
    if len(fields) >= 2:
        name = fields[1].lstrip("*")
        require(
            name == zip_path.name,
            "sha256 记录的文件名 {!r} 与 ZIP {!r} 不一致".format(name, zip_path.name),
        )
    actual = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    require(
        actual == recorded,
        "ZIP SHA-256 不符：记录 {} 实际 {}".format(recorded, actual),
    )
    return "sha256 matched"


def _node_action_package(node: dict) -> tuple:
    action = node.get("action")
    if isinstance(action, dict):
        param = action.get("param")
        package = param.get("package") if isinstance(param, dict) else None
        return action.get("type"), package
    return action, node.get("package")


def _extract_channel_pair(archive: zipfile.ZipFile, temp: Path, channel: str) -> tuple:
    base_root = temp / channel / "base"
    overlay_root = temp / channel / "overlay"
    base_prefix = "resource/pipeline/base/"
    overlay_prefix = "resource/{}/".format(channel)
    wanted = [
        name
        for name in archive.namelist()
        if name.startswith(base_prefix) or name.startswith(overlay_prefix + "pipeline/")
    ]
    require(
        any(name.startswith(base_prefix) for name in wanted),
        "ZIP 缺 base pipeline（{}）".format(channel),
    )
    require(
        any(name.startswith(overlay_prefix + "pipeline/") for name in wanted),
        "ZIP 缺渠道 overlay pipeline（{}）".format(channel),
    )
    for name in wanted:
        pure = PurePosixPath(name)
        require(not pure.is_absolute() and ".." not in pure.parts, "不安全 ZIP 路径: {!r}".format(name))
        if name.startswith(base_prefix):
            target = base_root / "pipeline" / "base" / name[len(base_prefix):]
        else:
            target = overlay_root / name[len(overlay_prefix):]
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(name) as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    return base_root, overlay_root


def check_channels(archive: zipfile.ZipFile, temp: Path) -> str:
    try:
        from maa.resource import Resource
    except Exception as exc:  # noqa: BLE001
        raise VerifyError(
            "需要 maa 库才能做双渠道资源校验（可用 --skip-maa 跳过）: {}".format(exc)
        ) from exc

    details = []
    for channel, package_name in CHANNELS.items():
        base_root, overlay_root = _extract_channel_pair(archive, temp, channel)
        resource = Resource()
        for root in (base_root, overlay_root):
            job = resource.post_bundle(str(root))
            job.wait()
            require(
                job.succeeded,
                "post_bundle 失败: {}/{} status={}".format(channel, root, getattr(job, "status", "?")),
            )
        node = resource.get_node_data(SHUTDOWN_NODE)
        require(isinstance(node, dict), "{} 未返回关闭节点 {} 数据".format(channel, SHUTDOWN_NODE))
        action_type, package = _node_action_package(node)
        require(
            action_type == "StopApp",
            "{}/{} action={!r}，期望 StopApp".format(channel, SHUTDOWN_NODE, action_type),
        )
        require(
            package == package_name,
            "{}/{} package={!r}，期望 {!r}".format(
                channel, SHUTDOWN_NODE, package, package_name
            ),
        )
        details.append("{}={}".format(channel, package_name))
    return "; ".join(details)


def verify_zip(
    zip_path: Path,
    version: str,
    sha256_file: Path | None = None,
    skip_maa: bool = False,
    skip_ocr_hash: bool = False,
) -> dict:
    zip_path = zip_path.resolve()
    require(zip_path.is_file(), "ZIP 不存在: {}".format(zip_path))
    reporter = Reporter()
    summary: dict = {
        "zip": str(zip_path),
        "version": version,
        "maa": "skipped" if skip_maa else "checked",
        "ocr_hash": "skipped" if skip_ocr_hash else "checked",
    }
    try:
        with tempfile.TemporaryDirectory(prefix="mccx-verify-") as temp_dir:
            temp = Path(temp_dir)
            with zipfile.ZipFile(zip_path) as archive:
                summary["entries"] = len(archive.namelist())
                bad = reporter.run("zip_crc", lambda: _check_crc(archive))
                summary["crc"] = bad
                summary["names"] = reporter.run("names", lambda: check_names(archive))
                summary["maa_option"] = reporter.run(
                    "maa_option", lambda: check_maa_option(archive)
                )
                summary["whitelist"] = reporter.run(
                    "whitelist", lambda: check_whitelist(archive)
                )
                summary["interface"] = reporter.run(
                    "interface", lambda: check_interface(archive, version)
                )
                summary["diagnostic"] = reporter.run(
                    "diagnostic_import", lambda: check_diagnostic_import(archive, temp)
                )
                summary["ocr"] = reporter.run(
                    "ocr", lambda: check_ocr(archive, skip_ocr_hash)
                )
                if skip_maa:
                    summary["channels"] = "skipped"
                    reporter.checks.append(
                        {"id": "channels", "ok": True, "detail": "skipped (--skip-maa)"}
                    )
                else:
                    summary["channels"] = reporter.run(
                        "channels", lambda: check_channels(archive, temp)
                    )
        if sha256_file is not None:
            summary["sha256_file"] = reporter.run(
                "sha256_file", lambda: check_sha256_file(zip_path, sha256_file)
            )
        else:
            summary["sha256_file"] = "not checked"
    except VerifyError as exc:
        summary["ok"] = False
        summary["error"] = str(exc)
        summary["checks"] = reporter.checks
        return summary
    summary["ok"] = True
    summary["checks"] = reporter.checks
    return summary


def _check_crc(archive: zipfile.ZipFile) -> str:
    bad = archive.testzip()
    require(bad is None, "ZIP CRC 失败: {}".format(bad))
    return "crc ok"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MCCX Windows 发布包离线验包（方案 A 必查项）"
    )
    parser.add_argument("--zip", type=Path, required=True, help="待验 ZIP 路径")
    parser.add_argument("--version", required=True, help="期望的发布版本号，例如 1.0.8")
    parser.add_argument(
        "--sha256-file",
        type=Path,
        default=None,
        help="核对 <64hex>  <zip 文件名> 的校验文件",
    )
    parser.add_argument("--skip-maa", action="store_true", help="跳过 MaaFramework 双渠道资源校验")
    parser.add_argument("--skip-ocr-hash", action="store_true", help="跳过 OCR 三件套 SHA-256 比对")
    parser.add_argument("--json-out", type=Path, default=None, help="把结果写成 JSON")
    return parser


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    summary = verify_zip(
        args.zip,
        args.version,
        sha256_file=args.sha256_file,
        skip_maa=args.skip_maa,
        skip_ocr_hash=args.skip_ocr_hash,
    )
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    if not summary["ok"]:
        print("PACKAGE_VERIFY_FAIL " + summary.get("error", "unknown"), file=sys.stderr)
        for check in summary.get("checks", []):
            if not check["ok"]:
                print("  failed: {} -> {}".format(check["id"], check["detail"]), file=sys.stderr)
        return 1
    channels_state = "skipped" if summary["channels"] == "skipped" else "2"
    sha256_state = "not checked" if summary["sha256_file"] == "not checked" else "ok"
    print(
        "PACKAGE_VERIFY_PASS version={} entries={} channels={} ocr={} diagnostic_import=ok "
        "runtime_state=excluded sha256_file={}".format(
            summary["version"],
            summary["entries"],
            channels_state,
            summary["ocr"],
            sha256_state,
        )
    )
    print("此结果仅证明本脚本所列静态/离线检查通过，不代表实机验收。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
