#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基于上一版正式 ZIP 的增量出包脚本。

只替换 / 新增少量条目，其余条目字节级原样拷贝；未显式映射的 interface.json
只改顶层 version，未显式映射的 README.md 可插入新版本说明章节。

用法::

    python tools/release/build_incremental_release.py \
        --base-zip <old.zip> --out-zip <new.zip> --version 1.0.9 \
        --map <local_path>=<zip_member> [--map ...] \
        [--allow-new] [--readme-prepend-file <notes.md>] \
        [--sha256-out <path>] [--manifest-out <path>]

退出码：0 = 成功，1 = 参数或数据错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

INTERFACE_MEMBER = "interface.json"
README_MEMBER = "README.md"
COMPRESS_LEVEL = 9

VERSION_PATTERN = re.compile(r'(?m)^([ \t]*)"version"[ \t]*:[ \t]*"([^"]*)"')
HEADING_PREFIX = "## v"


class ReleaseError(Exception):
    """出包前置条件不满足。"""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ReleaseError(message)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detect_newline(raw: bytes) -> str:
    return "\r\n" if b"\r\n" in raw else "\n"


def decode_text(raw: bytes) -> tuple:
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    return raw.decode("utf-8-sig"), has_bom


def encode_text(text: str, has_bom: bool) -> bytes:
    data = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if has_bom else data


def bump_interface_version(raw: bytes, version: str) -> tuple:
    """只替换顶层 version，保留缩进 / 换行符 / BOM。"""
    text, has_bom = decode_text(raw)
    matches = list(VERSION_PATTERN.finditer(text))
    require(bool(matches), INTERFACE_MEMBER + " 未找到顶层 version 字段")
    chosen = min(matches, key=lambda match: len(match.group(1)))
    old = chosen.group(2)
    head = text[: chosen.start(2)]
    tail = text[chosen.end(2):]
    return encode_text(head + version + tail, has_bom), old


def prepend_readme(raw: bytes, block_text: str) -> bytes:
    """把版本说明插到第一个 '## v' 标题之前，沿用原文件换行风格。"""
    text, has_bom = decode_text(raw)
    newline = detect_newline(raw)
    block = block_text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    require(bool(block.strip()), "README 插入内容为空")
    block = block.replace("\n", newline) + newline + newline

    position = None
    for match in re.finditer(r"(?m)^" + re.escape(HEADING_PREFIX), text):
        position = match.start()
        break
    require(
        position is not None,
        README_MEMBER + " 中未找到以 '## v' 开头的版本标题，无法确定插入位置",
    )
    return encode_text(text[:position] + block + text[position:], has_bom)


def parse_map(raw: str) -> tuple:
    local_part, separator, member = raw.partition("=")
    require(bool(separator), "--map 需要 <local_path>=<zip_member> 形式: " + repr(raw))
    require(bool(local_part.strip()), "--map 缺少本地文件路径: " + repr(raw))
    member = member.strip().replace("\\", "/")
    require(bool(member), "--map 缺少 zip 条目名: " + repr(raw))
    return Path(local_part).expanduser(), member


def copy_zipinfo(source: zipfile.ZipInfo) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=source.filename, date_time=source.date_time)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = source.external_attr
    info.internal_attr = source.internal_attr
    info.create_system = source.create_system
    info.comment = source.comment
    return info


def write_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo, data: bytes) -> None:
    archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=COMPRESS_LEVEL)


def build(
    base_zip: Path,
    out_zip: Path,
    version: str,
    mappings: dict,
    allow_new: bool,
    readme_prepend: str | None,
    sha256_out: Path | None,
    manifest_out: Path | None,
) -> dict:
    base_zip = base_zip.resolve()
    out_zip = out_zip.resolve()
    require(base_zip.is_file(), "base-zip 不存在: " + str(base_zip))
    require(out_zip != base_zip, "out-zip 不能与 base-zip 相同")
    require(bool(version.strip()), "--version 不能为空")
    for member, local_path in mappings.items():
        require(local_path.is_file(), "--map 本地文件不存在: " + str(local_path))
        require(
            not member.startswith("/") and ".." not in member.split("/"),
            "--map 目标条目名不合法: " + repr(member),
        )

    replaced = []
    added = []
    with zipfile.ZipFile(base_zip) as archive:
        base_names = archive.namelist()
        require(len(base_names) == len(set(base_names)), "base-zip 存在重名成员")
        base_sha256 = sha256_file(base_zip)
        base_name_set = set(base_names)

        unknown = [member for member in mappings if member not in base_name_set]
        if unknown and not allow_new:
            raise ReleaseError(
                "以下 --map 目标不在 base-zip 中，需先确认或加 --allow-new: " + repr(unknown)
            )

        readme_block = None
        if readme_prepend is not None and README_MEMBER not in mappings:
            readme_block = Path(readme_prepend).read_text(encoding="utf-8-sig")

        out_zip.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(
            out_zip,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=COMPRESS_LEVEL,
        ) as target:
            for info in archive.infolist():
                name = info.filename
                if name in mappings:
                    data = mappings[name].read_bytes()
                    replaced.append(name)
                else:
                    data = archive.read(name)
                    if name == INTERFACE_MEMBER:
                        data, _old = bump_interface_version(data, version)
                        replaced.append(name)
                    elif name == README_MEMBER and readme_block is not None:
                        data = prepend_readme(data, readme_block)
                        replaced.append(name)
                write_member(target, copy_zipinfo(info), data)

            for member, local_path in mappings.items():
                if member in base_name_set:
                    continue
                write_member(target, zipfile.ZipInfo(filename=member), local_path.read_bytes())
                added.append(member)

    manifest = {
        "base_zip": str(base_zip),
        "out_zip": str(out_zip),
        "base_sha256": base_sha256,
        "out_sha256": sha256_file(out_zip),
        "version": version,
        "total_entries": len(base_names) + len(added),
        "replaced_entries": replaced,
        "added_entries": added,
    }

    if sha256_out is not None:
        sha256_out.parent.mkdir(parents=True, exist_ok=True)
        sha256_out.write_text(
            "{}  {}\n".format(manifest["out_sha256"], out_zip.name),
            encoding="utf-8",
            newline="\n",
        )
    if manifest_out is not None:
        manifest_out.parent.mkdir(parents=True, exist_ok=True)
        manifest_out.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MCCX 增量出包（基于上一版正式 ZIP）")
    parser.add_argument("--base-zip", type=Path, required=True, help="上一版正式 ZIP")
    parser.add_argument("--out-zip", type=Path, required=True, help="输出 ZIP 路径")
    parser.add_argument("--version", required=True, help="新版本号，例如 1.0.9")
    parser.add_argument(
        "--map",
        action="append",
        default=[],
        metavar="LOCAL_PATH=ZIP_MEMBER",
        help="用本地文件替换 zip 中的条目，可多次指定",
    )
    parser.add_argument("--allow-new", action="store_true", help="允许 --map 新增 base-zip 中不存在的条目")
    parser.add_argument(
        "--readme-prepend-file",
        type=Path,
        default=None,
        help="UTF-8 文本块，插入 README.md 第一个 '## v' 标题之前",
    )
    parser.add_argument(
        "--sha256-out",
        type=Path,
        default=None,
        help="sha256 输出路径，默认 <out-zip>.sha256",
    )
    parser.add_argument("--manifest-out", type=Path, default=None, help="清单 JSON 输出路径")
    return parser


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    mappings = {}
    for item in args.map:
        local_path, member = parse_map(item)
        require(member not in mappings, "--map 重复指定同一条目: " + repr(member))
        mappings[member] = local_path

    sha256_out = args.sha256_out
    if sha256_out is None:
        sha256_out = Path(str(args.out_zip) + ".sha256")
    try:
        manifest = build(
            args.base_zip,
            args.out_zip,
            args.version,
            mappings,
            args.allow_new,
            str(args.readme_prepend_file) if args.readme_prepend_file is not None else None,
            sha256_out,
            args.manifest_out,
        )
    except ReleaseError as exc:
        print("BUILD_INCREMENTAL_FAIL {}".format(exc), file=sys.stderr)
        return 1
    print(
        "BUILD_INCREMENTAL_PASS version={} total_entries={} replaced={} added={} sha256={}".format(
            manifest["version"],
            manifest["total_entries"],
            len(manifest["replaced_entries"]),
            len(manifest["added_entries"]),
            manifest["out_sha256"],
        )
    )
    print("out_zip={}".format(manifest["out_zip"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
