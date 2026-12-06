#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MaaCrossCoreX 发布资产与差分包构建器（仅 Python 3.12 标准库）。

从完整正式包与若干历史基线完整包一步生成：
- 每个基线的增量差分包 MaaCrossCoreX-patch-v<from>-to-v<to>.zip + .sha256
- 统一升级清单 update-manifest.json（schema_version: 1）
- 历代官方 config/purchase_whitelist.json 的 raw + normalized SHA-256 指纹集合
"""
from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import json
import sys
import zipfile
from pathlib import Path

SCHEMA_VERSION = 1
COMPRESS_LEVEL = 9
WHITELIST_MEMBER = "config/purchase_whitelist.json"
PATCH_META_MEMBER = "patch-meta.json"
DEFAULT_REPO = "GJQ1024/MaaCrossCoreX"

_RESTART_PREFIXES = (
    "libs/",
    "runtimes/",
    "maaagentbinary/",
    "python/",
    "plugins/",
)

_RESTART_EXTENSIONS = (
    ".exe",
    ".dll",
    ".pyd",
    ".so",
    ".dylib",
)

_RESTART_ROOT_FILES = frozenset(
    {
        "maacrosscorex.deps.json",
        "maacrosscorex.runtimeconfig.json",
    }
)

_RUNTIME_EXCLUDE_PREFIXES = (
    "config/instances/",
    "config/resource_stats/",
    "config/task_memory/",
    "config/job_next/",
    "logs/",
    "debug/",
    "backup/",
    "temp/",
    "screenshots/",
    "sandbox/",
)

_RUNTIME_EXCLUDE_EXACT = frozenset(
    {
        "config/config.json",
        "config/device_identity.json",
        "config/maa_option.json",
        "task_memory.json",
        "jdc_state.json",
    }
)

_RUNTIME_EXCLUDE_GLOBS = (
    "config/alien_shop_week_*.json",
    "config/chip_synth_filter_*.json",
    "config/limited_trade_*.json",
)


class BuildAssetsError(Exception):
    """资产构建参数或输入数据错误。"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise BuildAssetsError(message)


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def strip_v_prefix(version: str) -> str:
    v = version.strip()
    if v.startswith(("v", "V")):
        v = v[1:]
    require(bool(v), f"版本号不能为空: {version!r}")
    return v


def normalize_member(name: str) -> str:
    norm = name.replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def is_runtime_excluded(rel_posix: str) -> bool:
    rel_lower = normalize_member(rel_posix).lower()
    if rel_lower in _RUNTIME_EXCLUDE_EXACT:
        return True
    for prefix in _RUNTIME_EXCLUDE_PREFIXES:
        if rel_lower.startswith(prefix):
            return True
    for pattern in _RUNTIME_EXCLUDE_GLOBS:
        if fnmatch.fnmatch(rel_lower, pattern):
            return True
    return False


def compute_dual_sha256(data: bytes) -> tuple[str, str]:
    raw_hash = hashlib.sha256(data).hexdigest().lower()
    normalized = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    normalized = normalized.replace(b"\r\n", b"\n")
    norm_hash = hashlib.sha256(normalized).hexdigest().lower()
    return raw_hash, norm_hash


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def write_sha256_sidecar(file_path: Path, sha256_hex: str) -> Path:
    sidecar = Path(str(file_path) + ".sha256")
    sidecar.write_text(f"{sha256_hex}  {file_path.name}\n", encoding="utf-8", newline="\n")
    return sidecar


def classify_apply_mode(changed_or_deleted_paths: list[str]) -> tuple[str, bool]:
    """根据变更/删除路径列表判定 (apply_mode, touches_python)。

    返回 ("restart" | "hot", bool)。
    """
    apply_mode = "hot"
    touches_python = False

    for raw in changed_or_deleted_paths:
        rel = normalize_member(raw)
        rel_lower = rel.lower()
        if rel_lower.startswith("python/"):
            touches_python = True
            apply_mode = "restart"
            continue
        if any(rel_lower.startswith(prefix) for prefix in _RESTART_PREFIXES):
            apply_mode = "restart"
            continue
        if any(rel_lower.endswith(ext) for ext in _RESTART_EXTENSIONS):
            apply_mode = "restart"
            continue
        if "/" not in rel_lower and rel_lower in _RESTART_ROOT_FILES:
            apply_mode = "restart"
            continue

    return apply_mode, touches_python


def _read_zip_entries(zip_path: Path) -> dict[str, bytes]:
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = normalize_member(info.filename)
            if not name or name.endswith("/"):
                continue
            entries[name] = zf.read(info.filename)
    return entries


def parse_base_zip_arg(raw: str) -> tuple[str, Path]:
    ver_part, sep, path_part = raw.partition("=")
    require(bool(sep), f"--base-zip 必须为 <ver>=<path> 形式: {raw!r}")
    ver = strip_v_prefix(ver_part)
    path = Path(path_part.strip()).expanduser().resolve()
    require(path.is_file(), f"--base-zip 文件不存在: {path}")
    return ver, path


def _collect_whitelist_hashes(
    zip_paths: list[Path],
    extra_whitelist_files: list[Path] | None = None,
) -> list[str]:
    hashes: set[str] = set()
    for zp in zip_paths:
        with zipfile.ZipFile(zp, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                if normalize_member(info.filename).lower() == WHITELIST_MEMBER:
                    raw_h, norm_h = compute_dual_sha256(zf.read(info.filename))
                    hashes.add(raw_h)
                    hashes.add(norm_h)
    for fpath in extra_whitelist_files or []:
        if fpath.is_file():
            raw_h, norm_h = compute_dual_sha256(fpath.read_bytes())
            hashes.add(raw_h)
            hashes.add(norm_h)
    return sorted(hashes)


def build_release_assets(
    *,
    target_zip: Path,
    version: str,
    base_zips: list[tuple[str, Path]],
    extra_whitelist_zips: list[Path],
    repo: str,
    release_tag: str,
    base_url: str,
    notes_summary: str,
    out_dir: Path,
) -> dict:
    target_zip = target_zip.resolve()
    require(target_zip.is_file(), f"--target-zip 不存在: {target_zip}")
    ver = strip_v_prefix(version)
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    url_prefix = base_url.rstrip("/")

    target_entries = _read_zip_entries(target_zip)
    target_sha256 = sha256_file(target_zip)
    target_size = target_zip.stat().st_size
    full_touches_python = any(name.lower().startswith("python/") for name in target_entries)

    # 收集所有官方白名单哈希
    all_wl_zips = [target_zip, *[p for _v, p in base_zips], *extra_whitelist_zips]
    official_whitelist_hashes = _collect_whitelist_hashes(all_wl_zips)

    patches_manifest: list[dict] = []
    seen_from_versions: set[str] = set()

    for from_ver, base_path in base_zips:
        require(from_ver not in seen_from_versions, f"重复的 --base-zip 版本: {from_ver}")
        seen_from_versions.add(from_ver)

        base_entries = _read_zip_entries(base_path)
        changed_entries: dict[str, bytes] = {}
        for name, data in sorted(target_entries.items()):
            if is_runtime_excluded(name):
                continue
            if name not in base_entries or base_entries[name] != data:
                changed_entries[name] = data

        deleted_paths: list[str] = []
        for name in sorted(base_entries.keys()):
            if name in target_entries:
                continue
            if is_runtime_excluded(name):
                continue
            if name.lower().startswith("config/"):
                continue
            deleted_paths.append(name)

        all_affected = list(changed_entries.keys()) + deleted_paths
        apply_mode, touches_python = classify_apply_mode(all_affected)

        patch_name = f"MaaCrossCoreX-patch-v{from_ver}-to-v{ver}.zip"
        patch_path = out_dir / patch_name

        patch_meta = {
            "schema_version": SCHEMA_VERSION,
            "from_version": from_ver,
            "to_version": ver,
            "apply_mode": apply_mode,
            "touches_python": touches_python,
            "deleted_paths": deleted_paths,
            "entry_count": len(changed_entries),
        }

        with zipfile.ZipFile(
            patch_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=COMPRESS_LEVEL,
        ) as zf:
            zf.writestr(
                PATCH_META_MEMBER,
                (json.dumps(patch_meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                compress_type=zipfile.ZIP_DEFLATED,
                compresslevel=COMPRESS_LEVEL,
            )
            for name, data in changed_entries.items():
                zf.writestr(
                    name,
                    data,
                    compress_type=zipfile.ZIP_DEFLATED,
                    compresslevel=COMPRESS_LEVEL,
                )

        patch_sha256 = sha256_file(patch_path)
        write_sha256_sidecar(patch_path, patch_sha256)

        patches_manifest.append(
            {
                "from_version": from_ver,
                "name": patch_name,
                "url": f"{url_prefix}/{patch_name}",
                "size": patch_path.stat().st_size,
                "sha256": patch_sha256,
                "apply_mode": apply_mode,
                "touches_python": touches_python,
                "deleted_paths": deleted_paths,
            }
        )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "version": ver,
        "published_at": utc_now_iso(),
        "notes_summary": notes_summary,
        "repo": repo,
        "release_tag": release_tag,
        "full_package": {
            "name": target_zip.name,
            "url": f"{url_prefix}/{target_zip.name}",
            "size": target_size,
            "sha256": target_sha256,
            "apply_mode": "restart",
            "touches_python": full_touches_python,
        },
        "patches": patches_manifest,
        "config_policy": {
            "official_whitelist_hashes": official_whitelist_hashes,
        },
    }

    manifest_path = out_dir / "update-manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MCCX 原地升级差分包与 update-manifest.json 构建器")
    parser.add_argument("--target-zip", type=Path, required=True, help="目标版本完整包 ZIP 路径")
    parser.add_argument("--version", required=True, help="目标版本号，例如 1.0.10")
    parser.add_argument(
        "--base-zip",
        action="append",
        default=[],
        metavar="VER=PATH",
        help="历史基线完整包，可多次指定，例如 --base-zip 1.0.9=path/to/v1.0.9.zip",
    )
    parser.add_argument(
        "--extra-whitelist-zip",
        action="append",
        type=Path,
        default=[],
        help="额外用于提取官方 purchase_whitelist.json 哈希的历史包 ZIP",
    )
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub 仓库，默认 GJQ1024/MaaCrossCoreX")
    parser.add_argument("--release-tag", default=None, help="GitHub Release Tag，默认 v<version>")
    parser.add_argument("--base-url", default=None, help="下载 URL 前缀覆盖（本地 E2E 测试用）")
    parser.add_argument("--notes", default="", help="更新说明摘要")
    parser.add_argument("--notes-file", type=Path, default=None, help="从 UTF-8 文件读取更新说明摘要")
    parser.add_argument("--out-dir", type=Path, required=True, help="输出目录")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        ver = strip_v_prefix(args.version)
        release_tag = args.release_tag or f"v{ver}"
        base_url = args.base_url or f"https://github.com/{args.repo}/releases/download/{release_tag}"
        base_zips = [parse_base_zip_arg(item) for item in args.base_zip]
        extra_wl_zips: list[Path] = []
        for zp in args.extra_whitelist_zip:
            resolved = zp.expanduser().resolve()
            require(resolved.is_file(), f"--extra-whitelist-zip 不存在: {resolved}")
            extra_wl_zips.append(resolved)

        notes_summary = args.notes
        if args.notes_file is not None:
            notes_path = args.notes_file.expanduser().resolve()
            require(notes_path.is_file(), f"--notes-file 不存在: {notes_path}")
            notes_summary = notes_path.read_text(encoding="utf-8-sig").strip()

        manifest = build_release_assets(
            target_zip=args.target_zip,
            version=ver,
            base_zips=base_zips,
            extra_whitelist_zips=extra_wl_zips,
            repo=args.repo,
            release_tag=release_tag,
            base_url=base_url,
            notes_summary=notes_summary,
            out_dir=args.out_dir,
        )
    except BuildAssetsError as exc:
        print(f"BUILD_RELEASE_ASSETS_FAIL {exc}", file=sys.stderr)
        return 1

    print(
        "BUILD_RELEASE_ASSETS_PASS version={} patches={} whitelist_hashes={}".format(
            manifest["version"],
            len(manifest["patches"]),
            len(manifest["config_policy"]["official_whitelist_hashes"]),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
