#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读检查主仓资源与三个发布副本是否一致。

比较范围来自当前仓的发布/安装逻辑：``tools/install.py`` 会复制
``assets/resource``、``assets/default``、``agent``、``scripts``、
``assets/interface.json`` 和 ``config/purchase_whitelist.json``。本脚本只比较这些
明确属于资源发布范围的路径，**不比较 config 下的其它文件**（instances、task_memory、
resource_stats 等属于用户运行期数据），也不比较 logs、debug、sandbox、Python 运行时、
libs、exe 等副本产物。

四副本是：源、install、dist/A、dist/B。普通文件内容使用 SHA-256；
JSON 文件（interface.json、config/purchase_whitelist.json）使用规范化 JSON 后的
SHA-256，以忽略安装脚本的格式化差异。缺失、额外和内容不一致均以稳定排序输出。
脚本不复制、不删除、不修复任何文件。

退出码：
    0  四副本在比较范围内一致
    1  存在差异、缺失路径或读取错误
    2  命令行参数错误（由 argparse 返回）
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable


SCRIPT_ROOT = Path(__file__).resolve().parents[2]
HASH_ALGORITHM = "sha256"


@dataclass(frozen=True)
class Scope:
    """一个明确属于资源发布同步范围的源路径及其副本路径。"""

    name: str
    source: str
    target: str
    directory: bool


@dataclass(frozen=True)
class Copy:
    """一个待检查副本的显示名与仓库内相对路径。"""

    name: str
    path: str


SCOPES: tuple[Scope, ...] = (
    Scope("resource", "assets/resource", "resource", True),
    Scope("agent", "agent", "agent", True),
    Scope("scripts", "scripts", "scripts", True),
    Scope("interface", "assets/interface.json", "interface.json", False),
    Scope("default", "assets/default", "default", True),
    # 白名单是运行期必需配置（store_purchase.WHITELIST_PATH / limited_trade 芯片箱类型
    # 都读它），打包版缺失会导致商店类任务整类静默失效，所以单独纳入一致性检查；
    # config 下其余文件仍豁免（用户运行期数据 + 各副本实例配置本就不同）。
    Scope("whitelist", "config/purchase_whitelist.json", "config/purchase_whitelist.json", False),
)

COPIES: tuple[Copy, ...] = (
    Copy("install", "install"),
    Copy("dist/A", "dist/A"),
    Copy("dist/B", "dist/B"),
)

# 这些目录/文件可能是 Agent 或运行时在同名资源树内生成的，不属于资源发布同步范围。
IGNORED_DIRECTORY_NAMES = frozenset(
    {
        "__pycache__",
        "backup",
        "cache",
        "config",
        "debug",
        "logs",
        "sandbox",
        "screenshots",
        "temp",
        "tmp",
    }
)
IGNORED_FILE_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.log",
    "*.tmp",
    "*.bak",
    "*.bak_*",
    "*.bak.*",
    "state.json",
    "*_state.json",
    ".ds_store",
    "thumbs.db",
    "~$*",
    "*.swp",
)

COPY_ORDER = {copy.name: index for index, copy in enumerate(COPIES)}
SCOPE_ORDER = {scope.name: index for index, scope in enumerate(SCOPES)}
KIND_ORDER = {"different": 0, "missing": 1, "extra": 2}
KIND_LABELS = {
    "different": "内容不一致",
    "missing": "缺失",
    "extra": "额外",
}


def configure_stdout() -> None:
    """在 Windows 终端中稳定输出中文。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass


def is_ignored(relative_path: PurePosixPath) -> bool:
    """判断资源树内的路径是否属于运行时或生成物。"""
    parent_parts = {part.casefold() for part in relative_path.parts[:-1]}
    if parent_parts & IGNORED_DIRECTORY_NAMES:
        return True

    name = relative_path.name.casefold()
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in IGNORED_FILE_PATTERNS)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_directory(
    root: Path, *, ignored_prefixes: Iterable[str] = ()
) -> dict[str, str]:
    """返回相对 POSIX 路径到 SHA-256 的映射。"""
    prefixes = {PurePosixPath(prefix).as_posix().rstrip("/") for prefix in ignored_prefixes}
    files: dict[str, str] = {}
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        relative = PurePosixPath(path.relative_to(root).as_posix())
        if is_ignored(relative):
            continue
        if any(
            relative.as_posix() == prefix
            or relative.as_posix().startswith(f"{prefix}/")
            for prefix in prefixes
        ):
            continue
        files[relative.as_posix()] = sha256_file(path)
    return dict(sorted(files.items()))


def json_hash(path: Path) -> str:
    """对 JSON 文件做语义哈希，忽略缩进/键序差异（interface.json、白名单配置）。"""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return sha256_file(path)
    canonical = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def finding(
    copy_name: str,
    scope: Scope,
    kind: str,
    path: str,
    *,
    source_sha256: str | None,
    copy_sha256: str | None,
) -> dict[str, str | None]:
    return {
        "copy": copy_name,
        "group": scope.name,
        "kind": kind,
        "path": path,
        "source_sha256": source_sha256,
        "copy_sha256": copy_sha256,
    }


def error(kind: str, path: str, message: str) -> dict[str, str]:
    return {"kind": kind, "path": path, "message": message}


def append_missing_files(
    findings: list[dict[str, str | None]],
    copy_name: str,
    scope: Scope,
    source_files: dict[str, str],
) -> None:
    for relative_path, source_hash in source_files.items():
        findings.append(
            finding(
                copy_name,
                scope,
                "missing",
                f"{scope.target}/{relative_path}",
                source_sha256=source_hash,
                copy_sha256=None,
            )
        )


def compare(root: Path) -> dict:
    findings: list[dict[str, str | None]] = []
    errors: list[dict[str, str]] = []

    available_copies: list[Copy] = []
    for copy in COPIES:
        copy_root = root / copy.path
        if copy_root.is_dir():
            available_copies.append(copy)
        else:
            errors.append(
                error(
                    "missing_copy",
                    copy.path,
                    f"副本目录不存在或不是目录：{copy_root}",
                )
            )

    for scope in SCOPES:
        source_path = root / scope.source
        if scope.directory:
            if not source_path.is_dir():
                errors.append(
                    error(
                        "missing_source",
                        scope.source,
                        f"源目录不存在或不是目录：{source_path}",
                    )
                )
                continue
            source_files = scan_directory(source_path)
        else:
            if not source_path.is_file():
                errors.append(
                    error(
                        "missing_source",
                        scope.source,
                        f"源文件不存在或不是文件：{source_path}",
                    )
                )
                continue
            source_files = {"": json_hash(source_path)}

        for copy in available_copies:
            copy_root = root / copy.path
            copy_target = copy_root / scope.target

            if scope.directory:
                if not copy_target.is_dir():
                    errors.append(
                        error(
                            "missing_copy_path",
                            f"{copy.path}/{scope.target}",
                            f"副本路径不存在或不是目录：{copy_target}",
                        )
                    )
                    append_missing_files(findings, copy.name, scope, source_files)
                    continue
                copy_files = scan_directory(copy_target)
                if copy.name == "dist/B" and scope.name == "resource":
                    # 模式 B 先合并壳自带的 resource/base。只保留项目源仓
                    # 明确提供的两个 base 文件，其余内容属于壳自身。
                    allowed_base = {"base/.gitkeep", "base/ensure_mumu.cmd"}
                    copy_files = {
                        path: digest
                        for path, digest in copy_files.items()
                        if not path.startswith("base/") or path in allowed_base
                    }
            else:
                if not copy_target.is_file():
                    findings.append(
                        finding(
                            copy.name,
                            scope,
                            "missing",
                            scope.target,
                            source_sha256=source_files[""],
                            copy_sha256=None,
                        )
                    )
                    continue
                copy_files = {"": json_hash(copy_target)}

            source_keys = set(source_files)
            copy_keys = set(copy_files)
            for relative_path in sorted(source_keys - copy_keys):
                display_path = (
                    f"{scope.target}/{relative_path}" if relative_path else scope.target
                )
                findings.append(
                    finding(
                        copy.name,
                        scope,
                        "missing",
                        display_path,
                        source_sha256=source_files[relative_path],
                        copy_sha256=None,
                    )
                )

            for relative_path in sorted(copy_keys - source_keys):
                display_path = (
                    f"{scope.target}/{relative_path}" if relative_path else scope.target
                )
                findings.append(
                    finding(
                        copy.name,
                        scope,
                        "extra",
                        display_path,
                        source_sha256=None,
                        copy_sha256=copy_files[relative_path],
                    )
                )

            for relative_path in sorted(source_keys & copy_keys):
                if source_files[relative_path] == copy_files[relative_path]:
                    continue
                display_path = (
                    f"{scope.target}/{relative_path}" if relative_path else scope.target
                )
                findings.append(
                    finding(
                        copy.name,
                        scope,
                        "different",
                        display_path,
                        source_sha256=source_files[relative_path],
                        copy_sha256=copy_files[relative_path],
                    )
                )

    findings.sort(
        key=lambda item: (
            COPY_ORDER[str(item["copy"])],
            SCOPE_ORDER[str(item["group"])],
            str(item["path"]),
            KIND_ORDER[str(item["kind"])],
        )
    )
    errors.sort(key=lambda item: (item["path"], item["kind"], item["message"]))

    summary = {
        "copies": len(available_copies),
        "different": sum(item["kind"] == "different" for item in findings),
        "errors": len(errors),
        "extra": sum(item["kind"] == "extra" for item in findings),
        "missing": sum(item["kind"] == "missing" for item in findings),
    }
    return {
        "algorithm": HASH_ALGORITHM,
        "copies": [{"name": copy.name, "path": copy.path} for copy in COPIES],
        "errors": errors,
        "findings": findings,
        "ok": not findings and not errors,
        "root": str(root),
        "scope": [
            {
                "directory": scope.directory,
                "source": scope.source,
                "target": scope.target,
            }
            for scope in SCOPES
        ],
        "summary": summary,
    }


def print_human(report: dict) -> None:
    print(f"== 四副本一致性校验（{report['algorithm'].upper()}，只读）==")
    print(f"仓库根: {report['root']}")
    print("比较范围:")
    for scope in report["scope"]:
        kind = "目录" if scope["directory"] else "文件"
        print(f"  - {scope['source']} -> */{scope['target']} ({kind})")

    if report["errors"]:
        print("\n[路径/读取错误]")
        for item in report["errors"]:
            print(f"  [!] {item['path']}: {item['message']}")

    by_copy: dict[str, list[dict]] = {copy.name: [] for copy in COPIES}
    for item in report["findings"]:
        by_copy[item["copy"]].append(item)

    for copy in COPIES:
        rows = by_copy[copy.name]
        print(f"\n== {copy.name} ==")
        if not rows:
            print("  一致")
            continue
        for item in rows:
            print(f"  [{KIND_LABELS[item['kind']]}] {item['path']}")

    summary = report["summary"]
    print(
        "\n汇总: "
        f"缺失 {summary['missing']}，额外 {summary['extra']}，"
        f"内容不一致 {summary['different']}，错误 {summary['errors']}"
    )
    print("结论: 一致" if report["ok"] else "结论: 不一致")


def json_error(root: Path, kind: str, message: str) -> dict:
    return {
        "algorithm": HASH_ALGORITHM,
        "copies": [{"name": copy.name, "path": copy.path} for copy in COPIES],
        "errors": [error(kind, str(root), message)],
        "findings": [],
        "ok": False,
        "root": str(root),
        "scope": [
            {
                "directory": scope.directory,
                "source": scope.source,
                "target": scope.target,
            }
            for scope in SCOPES
        ],
        "summary": {
            "copies": 0,
            "different": 0,
            "errors": 1,
            "extra": 0,
            "missing": 0,
        },
    }


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="只读检查源仓与 install、dist/A、dist/B 的资源发布文件一致性"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出稳定排序的 JSON",
    )
    parser.add_argument(
        "--root",
        default=str(SCRIPT_ROOT),
        help="仓库根目录（默认按脚本位置推断）",
    )
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    configure_stdout()
    args = parse_args(argv)
    root = Path(args.root).resolve()

    if not root.is_dir():
        message = f"仓库根不存在或不是目录：{root}"
        if args.json:
            print(json.dumps(json_error(root, "invalid_root", message), ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(f"[错误] {message}", file=sys.stderr)
        return 1

    try:
        report = compare(root)
    except OSError as exc:
        message = f"读取失败：{exc}"
        if args.json:
            print(json.dumps(json_error(root, "read_error", message), ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(f"[错误] {message}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print_human(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
