# -*- coding: utf-8 -*-
"""从 docs/问题登记.md 主表生成 docs/未关闭问题清单.md（唯一派生清单）。

背景：历史上存在两份手工派生的快照清单（未关闭问题清单-20261121.md /
疑似已修待确认-20261121.md），会与台账主表漂移，违反「同一结论只允许一份
权威结论」。本脚本按状态过滤台账主表，生成固定格式的过程记录，勿手改。

收录状态：已定位 / 待复现 / 已复现 / 待验证。

用法：
    python tools/gen_open_issues.py            # 重新生成（覆盖）
    python tools/gen_open_issues.py --check    # 只比对，过期则 exit 1
退出码：0 成功/未过期；1 --check 发现过期；2 参数或输入错误。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Sequence


DEFAULT_ROOT = Path(__file__).resolve().parents[1]
LEDGER = "docs/问题登记.md"
OUTPUT = "docs/未关闭问题清单.md"
OPEN_STATUSES = ("已定位", "待复现", "已复现", "待验证")
GENERATED_MARK = "本文件由 tools/gen_open_issues.py 生成，勿手改"
TIMESTAMP_PREFIX = "> 生成时间："


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _split_cells(line: str) -> list:
    """按未转义的 | 切列，去掉首尾空单元。"""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells = []
    current = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            current.append(char)
            current.append(text[index + 1])
            index += 2
            continue
        if char == "|":
            cells.append("".join(current).strip())
            current = []
            index += 1
            continue
        current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells


def _escape_cell(value: str) -> str:
    """把单元内未转义的 | 转成 \\|，保证生成的表格列数不错位。"""
    out = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            out.append(value[index : index + 2])
            index += 2
            continue
        if char == "|":
            out.append("\\|")
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _source_commit(root: Path) -> str:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return "unknown"
    commit = completed.stdout.strip()
    return commit if completed.returncode == 0 and commit else "unknown"


def collect_rows(root: Path) -> list:
    ledger_path = root / LEDGER
    if not ledger_path.is_file():
        raise SystemExit("缺少台账：" + LEDGER)
    rows = []
    for line in ledger_path.read_text(encoding="utf-8-sig").splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = _split_cells(line)
        if len(cells) < 5:
            continue
        if not cells[0].startswith("P-"):
            continue
        identifier, status, problem, _evidence = cells[:4]
        # 备注里可能有未转义的竖线：多出的单元按转义竖线并回备注，避免丢正文
        note = "\\|".join(cells[4:])
        if status not in OPEN_STATUSES:
            continue
        rows.append((identifier, status, _escape_cell(problem), _escape_cell(note)))
    return rows


def render(root: Path, rows: list, generated_at: str) -> str:
    counts = {status: 0 for status in OPEN_STATUSES}
    for _identifier, status, _problem, _note in rows:
        counts[status] = counts.get(status, 0) + 1
    detail = " / ".join(status + " " + str(counts[status]) for status in OPEN_STATUSES)

    lines = [
        "> 权威级别：过程记录",
        "",
        "# 未关闭问题清单（自动生成）",
        "",
        "> " + GENERATED_MARK,
        "> " + TIMESTAMP_PREFIX[2:] + generated_at,
        "> 源台账：" + LEDGER + "；收录状态：" + " / ".join(OPEN_STATUSES)
        + "；源 commit " + _source_commit(root),
        "> 变更问题状态请改台账，然后重跑 `python tools/gen_open_issues.py`。",
        "",
        "| 编号 | 状态 | 问题 | 备注 |",
        "|---|---|---|---|",
    ]
    for identifier, status, problem, note in rows:
        lines.append(
            "| " + identifier + " | " + status + " | " + problem + " | " + note + " |"
        )
    lines.append("")
    lines.append("> 合计 " + str(len(rows)) + " 条：" + detail + "。")
    lines.append("")
    return "\n".join(lines)


def _without_timestamp(text: str) -> list:
    return [line for line in text.splitlines() if not line.startswith(TIMESTAMP_PREFIX)]


def main(argv: Sequence = None) -> int:
    _configure_stdout()
    parser = argparse.ArgumentParser(description="生成 docs/未关闭问题清单.md（派生过程记录）")
    parser.add_argument("--root", default=str(DEFAULT_ROOT), help="仓库根目录")
    parser.add_argument("--check", action="store_true", help="只比对是否过期，不写文件")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        print("not a directory: " + str(root), file=sys.stderr)
        return 2

    rows = collect_rows(root)
    generated_at = datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    text = render(root, rows, generated_at)
    output_path = root / OUTPUT

    if args.check:
        if not output_path.is_file():
            print("过期：缺少 " + OUTPUT, file=sys.stderr)
            return 1
        existing = output_path.read_text(encoding="utf-8-sig")
        if _without_timestamp(existing) != _without_timestamp(text):
            print("过期：" + OUTPUT + " 与台账不一致，请重跑 tools/gen_open_issues.py", file=sys.stderr)
            return 1
        print("未过期：" + OUTPUT + "（" + str(len(rows)) + " 条）")
        return 0

    output_path.write_text(text, encoding="utf-8", newline="\n")
    print("已生成 " + OUTPUT + "：" + str(len(rows)) + " 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
