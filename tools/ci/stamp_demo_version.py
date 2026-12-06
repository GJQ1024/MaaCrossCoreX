#!/usr/bin/env python3
"""把开发副本的 interface.json 版本号打成 demo 时间戳（出包时仍由出包流程改写为正式版本号）。

用法：
    python tools/ci/stamp_demo_version.py            # 打当前时间：demo-YYYYMMDD-HHMM
    python tools/ci/stamp_demo_version.py --stamp demo-20260101-1200
    python tools/ci/stamp_demo_version.py --dry-run  # 只打印将要改成的值

四份 interface.json（仓库 assets/ 与三份部署副本）必须保持一致，否则
tools/ci/check_consistency.py 会报版本号漂移、tools/ci/check_copies.py 会报内容不一致。
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COPIES = (
    "assets/interface.json",
    "install/interface.json",
    "dist/A/interface.json",
    "dist/B/interface.json",
)
VERSION_RE = re.compile(r'("version"\s*:\s*")[^"]*(")')


def current_stamp() -> str:
    return "demo-" + datetime.now().strftime("%Y%m%d-%H%M")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="给四份 interface.json 打 demo 版本号")
    parser.add_argument("--stamp", default=None, help="自定义版本号字符串，默认 demo-YYYYMMDD-HHMM")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    parser.add_argument("--root", default=str(ROOT), help="仓库根目录")
    args = parser.parse_args(argv)

    stamp = args.stamp or current_stamp()
    if not stamp:
        print("STAMP_FAIL 版本号为空")
        return 1
    root = Path(args.root)
    changed = 0
    for rel in COPIES:
        path = root / rel
        if not path.exists():
            print(f"STAMP_SKIP 缺少 {rel}")
            continue
        text = path.read_text(encoding="utf-8-sig" if path.read_bytes()[:3] == b"\xef\xbb\xbf" else "utf-8")
        if not VERSION_RE.search(text):
            print(f"STAMP_SKIP 找不到 version 字段：{rel}")
            continue
        updated, n = VERSION_RE.subn(lambda m: m.group(1) + stamp + m.group(2), text, count=1)
        if n != 1:
            print(f"STAMP_SKIP 替换失败：{rel}")
            continue
        if updated == text:
            print(f"STAMP_SAME {rel} 已是 {stamp}")
            continue
        if not args.dry_run:
            path.write_text(updated, encoding="utf-8", newline="")
            json.loads(updated)  # 写后自检：拒绝写出坏 JSON
        changed += 1
        print(f"STAMP_SET {rel} -> {stamp}")
    if args.dry_run:
        print(f"STAMP_DRY_RUN {stamp}（将改 {changed} 份）")
    else:
        print(f"STAMP_OK {stamp}（改了 {changed} 份）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
