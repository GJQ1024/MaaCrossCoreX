# -*- coding: utf-8 -*-
"""§25.3 知识库索引机器检查（唯一执行者）。

三条硬规则（见 docs/项目规范.md §25.3）：
1. docs/*.md（跳过 README.md 与素材目录）首行必须是 "> 权威级别：(权威结论|过程记录|已废弃)"；
2. 每个 docs/*.md 必须以相对路径登记在 docs/README.md 的表格里（登记的路径也必须有对应文件）；
3. 台账主表行数必须等于表头声明的条数（问题登记.md 的「未关闭 N 条」、
   问题登记-已修复.md 的「已修复 N 条 + 登记为例外 M 条 = 合计」）；
4. docs 子目录（如 docs/流程图/）若含正文文档，必须有自己的 00-索引.md，索引首行带
   级别标记、目录下每个正文 *.md 都要在索引里出现，索引本身要登记进 docs/README.md
   （子目录里的 README.md 视同目录说明，不要求登记）。

退出码：0 全部通过；1 有 finding；2 参数/根目录错误。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence


SCRIPT_ROOT = Path(__file__).resolve().parents[2]
DOCS_DIR = "docs"
README = "docs/README.md"
OPEN_LEDGER = "docs/问题登记.md"
FIXED_LEDGER = "docs/问题登记-已修复.md"

LEVEL_RE = re.compile(r"^> 权威级别：(权威结论|过程记录|已废弃)$")
README_ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|")
OPEN_DECL_RE = re.compile(r"未关闭\s*(\d+)\s*条")
FIXED_DECL_RE = re.compile(r"已修复\s*(\d+)\s*条")
EXCEPTION_DECL_RE = re.compile(r"登记为例外\s*(\d+)\s*条")
TOTAL_DECL_RE = re.compile(r"合计\s*(\d+)\s*条")
SUBDIR_INDEX_NAME = "00-索引.md"
LEDGER_ROW_RE = re.compile(r"^\s*\|\s*P-\d+\s*\|")


def configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _registered_paths(readme_text: str) -> list:
    paths = []
    for line in readme_text.splitlines():
        match = README_ROW_RE.match(line)
        if match:
            paths.append(match.group(1).strip())
    return paths


def _ledger_rows(text: str) -> int:
    return sum(1 for line in text.splitlines() if LEDGER_ROW_RE.match(line))


def _finding(code: str, path: str, message: str, line: int = 0) -> dict:
    return {"code": code, "path": path, "line": line, "message": message}


def collect(root: Path) -> tuple:
    findings = []
    stats: dict = {
        "docs_files": 0,
        "registered": 0,
        "open_declared": None,
        "open_actual": None,
        "fixed_declared": None,
        "fixed_actual": None,
        "subdir_checked": 0,
        "subdir_files": 0,
    }

    readme_path = root / README
    readme_path_posix = README
    registered: list = []
    if not readme_path.is_file():
        findings.append(
            _finding("missing_file", readme_path_posix, "索引文件不存在：docs/README.md")
        )
    else:
        registered = [
        path for path in _registered_paths(_read(readme_path)) if path.startswith(DOCS_DIR + "/")
    ]
    stats["registered"] = len(registered)
    registered_set = set(registered)

    docs_dir = root / DOCS_DIR
    files = sorted(p.name for p in docs_dir.glob("*.md") if p.name != "README.md")
    stats["docs_files"] = len(files)

    for name in files:
        relative = DOCS_DIR + "/" + name
        text = _read(docs_dir / name)
        first = _first_line(text)
        if not first.startswith("> 权威级别："):
            findings.append(
                _finding("missing_level", relative, "首行缺少级别标记：应为 > 权威级别：(权威结论|过程记录|已废弃)", 1)
            )
        elif not LEVEL_RE.match(first):
            findings.append(
                _finding("invalid_level", relative, "首行级别非法：" + first, 1)
            )
        if relative not in registered_set:
            findings.append(
                _finding("unregistered", relative, "未登记在 docs/README.md 的索引表格里")
            )

    for path in registered:
        if not path.startswith(DOCS_DIR + "/"):
            continue
        if not (root / path).is_file():
            findings.append(
                _finding("missing_file", path, "README 登记了该文档，但文件不存在")
            )

    open_path = root / OPEN_LEDGER
    if not open_path.is_file():
        findings.append(_finding("missing_file", OPEN_LEDGER, "台账文件不存在"))
    else:
        text = _read(open_path)
        match = OPEN_DECL_RE.search(text)
        actual = _ledger_rows(text)
        stats["open_actual"] = actual
        if match is None:
            findings.append(
                _finding("ledger_count_mismatch", OPEN_LEDGER, "表头没有「未关闭 N 条」声明")
            )
        else:
            declared = int(match.group(1))
            stats["open_declared"] = declared
            if declared != actual:
                findings.append(
                    _finding(
                        "ledger_count_mismatch",
                        OPEN_LEDGER,
                        "表头声明未关闭 " + str(declared) + " 条，主表实际 " + str(actual) + " 行",
                    )
                )

    fixed_path = root / FIXED_LEDGER
    if not fixed_path.is_file():
        findings.append(_finding("missing_file", FIXED_LEDGER, "已修复归档不存在"))
    else:
        text = _read(fixed_path)
        actual = _ledger_rows(text)
        stats["fixed_actual"] = actual
        fixed_match = FIXED_DECL_RE.search(text)
        exception_match = EXCEPTION_DECL_RE.search(text)
        total_match = TOTAL_DECL_RE.search(text)
        if fixed_match is None:
            findings.append(
                _finding(
                    "ledger_count_mismatch",
                    FIXED_LEDGER,
                    "表头没有「已修复 N 条」声明",
                )
            )
        else:
            fixed_declared = int(fixed_match.group(1))
            exceptions = int(exception_match.group(1)) if exception_match else 0
            declared = fixed_declared + exceptions
            stats["fixed_declared"] = declared
            if total_match is not None and int(total_match.group(1)) != declared:
                findings.append(
                    _finding(
                        "ledger_count_mismatch",
                        FIXED_LEDGER,
                        "表头「合计 "
                        + total_match.group(1)
                        + " 条」与「已修复 "
                        + str(fixed_declared)
                        + " + 例外 "
                        + str(exceptions)
                        + "」不一致",
                    )
                )
            if declared != actual:
                findings.append(
                    _finding(
                        "ledger_count_mismatch",
                        FIXED_LEDGER,
                        "表头声明 "
                        + str(fixed_declared)
                        + " + 例外 "
                        + str(exceptions)
                        + " = "
                        + str(declared)
                        + " 条，主表实际 "
                        + str(actual)
                        + " 行",
                    )
                )

    # 规则 4：docs 子目录自索引（docs/流程图/ 这类按任务批量生成的目录）。
    docs_root = root / DOCS_DIR
    for sub in sorted(p for p in docs_root.iterdir() if p.is_dir()):
        files = sorted(
            f for f in sub.glob("*.md") if f.name not in (SUBDIR_INDEX_NAME, "README.md")
        )
        index_path = sub / SUBDIR_INDEX_NAME
        if not files and not index_path.is_file():
            continue
        stats["subdir_checked"] += 1
        stats["subdir_files"] += len(files)
        relative_dir = DOCS_DIR + "/" + sub.name
        if not index_path.is_file():
            findings.append(
                _finding(
                    "missing_subdir_index",
                    relative_dir + "/" + SUBDIR_INDEX_NAME,
                    "子目录里有 " + str(len(files)) + " 个 md，但没有 " + SUBDIR_INDEX_NAME,
                )
            )
            continue
        index_relative = relative_dir + "/" + SUBDIR_INDEX_NAME
        if index_relative not in registered_set:
            findings.append(
                _finding(
                    "unregistered",
                    index_relative,
                    "子目录索引未登记在 docs/README.md 的索引表格里",
                )
            )
        index_text = _read(index_path)
        index_first = _first_line(index_text)
        if not index_first.startswith("> 权威级别："):
            findings.append(
                _finding("missing_level", index_relative, "首行缺少级别标记：应为 > 权威级别：(权威结论|过程记录|已废弃)", 1)
            )
        elif not LEVEL_RE.match(index_first):
            findings.append(_finding("invalid_level", index_relative, "首行级别非法：" + index_first, 1))
        for doc in files:
            if doc.name not in index_text:
                findings.append(
                    _finding(
                        "unregistered",
                        relative_dir + "/" + doc.name,
                        "未登记在子目录索引 " + SUBDIR_INDEX_NAME + " 里",
                    )
                )

    findings.sort(key=lambda item: (item["path"], item["line"], item["code"]))
    return findings, stats


def _print_human(findings: list, stats: dict) -> None:
    print(
        "docs 文档: "
        + str(stats["docs_files"])
        + " 个 md（不含 README.md），索引登记 "
        + str(stats["registered"])
        + " 条"
    )
    if stats.get("subdir_checked"):
        print(
            "docs 子目录: "
            + str(stats["subdir_checked"])
            + " 个（自索引 " + SUBDIR_INDEX_NAME + "），子目录文档 "
            + str(stats["subdir_files"])
            + " 个 md"
        )
    if stats["open_declared"] is not None or stats["open_actual"] is not None:
        print(
            "台账 " + OPEN_LEDGER + ": 声明未关闭 "
            + str(stats["open_declared"]) + " 条 / 实际 "
            + str(stats["open_actual"]) + " 行"
        )
    if stats["fixed_declared"] is not None or stats["fixed_actual"] is not None:
        print(
            "台账 " + FIXED_LEDGER + ": 声明 "
            + str(stats["fixed_declared"]) + " 条 / 实际 "
            + str(stats["fixed_actual"]) + " 行"
        )
    if findings:
        print("问题（" + str(len(findings)) + "）:")
        for item in findings:
            location = item["path"] + (":" + str(item["line"]) if item["line"] else "")
            print("  [" + item["code"] + "] " + location + " " + item["message"])
    counts: dict = {}
    for item in findings:
        counts[item["code"]] = counts.get(item["code"], 0) + 1
    print("汇总: " + (" / ".join(k + " " + str(v) for k, v in sorted(counts.items())) or "无问题"))
    print("结论: " + ("通过" if not findings else "不通过"))


def main(argv: Sequence = None) -> int:
    configure_stdout()
    parser = argparse.ArgumentParser(description="docs 索引与台账行数一致性检查（§25.3）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--root", default=str(SCRIPT_ROOT), help="仓库根目录（默认仓库自身）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.is_dir():
        parser.error("not a directory: " + str(root))
        return 2

    findings, stats = collect(root)
    payload = {
        "ok": not findings,
        "root": str(root),
        "stats": stats,
        "findings": findings,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_human(findings, stats)
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
