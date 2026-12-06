#!/usr/bin/env python3
"""操作期录屏帧的定时清理（独立脚本，供 Windows 计划任务每日调用）。

规则：
1. 保留天数：默认 7 天，日期目录（YYYY-MM-DD）超过保留期即整目录删除。
2. 总量上限：默认 50 GB，超过后按日期从旧到新删整个日期目录，直到回到上限以下。
3. 今天和昨天的目录不参与容量清理，避免删掉正在录制的帧。

用法：
    python frame_record_cleanup.py                        # 按默认参数清理
    python frame_record_cleanup.py --dry-run              # 只打印将要删除的内容
    python frame_record_cleanup.py --keep-days 3 --max-gb 20
"""
from __future__ import annotations

import argparse
import datetime
import shutil
import sys
from pathlib import Path

DEFAULT_ROOT = r"E:\MAA-screenshots"
DEFAULT_KEEP_DAYS = 7
DEFAULT_MAX_GB = 50.0


def directory_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.2f} {unit}"
        value /= 1024
    return f"{value:.2f} TB"


def append_log(root: Path, message: str) -> None:
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {message}"
    print(line)
    try:
        root.mkdir(parents=True, exist_ok=True)
        with (root / "cleanup.log").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError as exc:
        print(f"写日志失败：{exc}", file=sys.stderr)


def collect_day_dirs(root: Path) -> list[tuple[datetime.date, Path]]:
    days: list[tuple[datetime.date, Path]] = []
    for item in root.iterdir():
        if not item.is_dir():
            continue
        try:
            day = datetime.date.fromisoformat(item.name)
        except ValueError:
            continue
        days.append((day, item))
    days.sort(key=lambda pair: pair[0])
    return days


def remove_dir(path: Path, size: int, reason: str, dry_run: bool, root: Path) -> int:
    if dry_run:
        append_log(root, f"[dry-run] 将删除 {path.name}（{human(size)}，{reason}）")
        return size
    try:
        shutil.rmtree(path)
    except OSError as exc:
        append_log(root, f"[失败] 删除 {path.name} 出错：{exc}")
        return 0
    append_log(root, f"[删除] {path.name}（{human(size)}，{reason}）")
    return size


def main() -> int:
    parser = argparse.ArgumentParser(description="清理操作期录屏帧")
    parser.add_argument("--root", default=DEFAULT_ROOT, help=f"根目录，默认 {DEFAULT_ROOT}")
    parser.add_argument("--keep-days", type=int, default=DEFAULT_KEEP_DAYS,
                        help=f"保留天数，默认 {DEFAULT_KEEP_DAYS}")
    parser.add_argument("--max-gb", type=float, default=DEFAULT_MAX_GB,
                        help=f"总量上限 GB，默认 {DEFAULT_MAX_GB}")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不实际删除")
    args = parser.parse_args()

    root = Path(args.root)
    if not root.exists():
        append_log(root, f"根目录不存在，跳过：{root}")
        return 0

    days = collect_day_dirs(root)
    if not days:
        append_log(root, f"没有日期目录，跳过：{root}")
        return 0

    today = datetime.date.today()
    cutoff = today - datetime.timedelta(days=args.keep_days)
    max_bytes = int(args.max_gb * 1024 ** 3)
    freed = 0
    removed = 0

    # 1) 按保留天数整目录删除
    remaining: list[tuple[datetime.date, Path]] = []
    for day, path in days:
        if day < cutoff:
            size = directory_size(path)
            done = remove_dir(path, size, f"早于保留期 {cutoff}", args.dry_run, root)
            if done:
                freed += done
                removed += 1
        else:
            remaining.append((day, path))

    # 2) 超容量：从最旧开始删，今天和昨天保留
    total = sum(directory_size(path) for _, path in remaining)
    if total > max_bytes:
        protected = {today, today - datetime.timedelta(days=1)}
        for day, path in remaining:
            if total <= max_bytes:
                break
            if day in protected:
                continue
            size = directory_size(path)
            done = remove_dir(path, size, f"超出容量上限 {args.max_gb:g} GB", args.dry_run, root)
            if done:
                total -= done
                freed += done
                removed += 1

    if total > max_bytes:
        append_log(root, f"[提醒] 清理后仍超出上限：{human(total)} > {args.max_gb:g} GB（剩余为最近两天，已保护）")

    action = "可释放" if args.dry_run else "已释放"
    append_log(root, f"完成：删除 {removed} 个日期目录，{action} {human(freed)}；当前总量 {human(total)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
