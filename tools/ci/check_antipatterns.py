#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读扫描 MCCX 仓库中的高置信反模式。

扫描范围固定为 ``agent``、``scripts``、``tools`` 和 ``assets/resource`` 下的
Python/JSON 文件，并跳过 ``docs``、``dist``、``install``、``sandbox`` 等目录。

规则：

* ``A``：Python 源码中写死设备身份。命中 ``127.0.0.1:<数字端口>``、
  ``emulator-<数字>``，或与 ``android_id`` 关联的固定 16 位十六进制设备号。
  注释、文档字符串、测试夹具和路径字符串不参与判断。
* ``B``：pipeline JSON 的 ``DirectHit`` 盲分流器。MaaFramework 中
  **缺省 recognition 等价于 DirectHit**，所以两种写法同权重：显式
  （``"recognition": "DirectHit"``，或映射形态
  ``{"type": "DirectHit"}`` / ``{"recognition": "DirectHit"}``）
  与隐式（没有 ``recognition`` 键、值为 ``null``，或空映射/空串）。
  判定还要求真实 ``next`` 目标（去掉 ``[JumpBack]`` 回跳项后）
  **至少 2 个** —— 即没有任何识别就按顺序试多个分支。``on_error``
  是失败分支，不参与分流判定；真实 ``next`` 只有 1 个的链式动作、
  无出口的终止节点、``enabled: false`` 的节点，以及
  ``assets/interface.json`` 中任务 ``entry`` 指向的节点不报告。
  每条 finding 带 ``recognition_form``（``explicit`` / ``implicit``）
  标明形态，人类可读输出额外打印两者拆分。

  ``assets/interface.json`` 的 ``pipeline_override`` 是规则 B 的第二个
  声明点（P-157）：override 按 MaaFW 语义**逐字段覆盖**基准节点，所以
  判形态必须用「基准节点 + override」合并后的有效配置，不能只看
  override 字典本身（只覆盖 ``next`` 的 override 会继承基准的识别，
  基准是 OCR/模板时并不构成盲分流器）。展开规则：一个任务的
  ``option`` 列表经 ``case.option`` 递归闭包得到该任务可见的选项，
  选项级 ``pipeline_override``（输入型选项）与每个 case 的
  ``pipeline_override``、以及任务级 ``pipeline_override`` 都算可见；
  没有任何任务可达的孤儿选项不展开（运行时不会生效）；已登记在
  ``KNOWN_ORPHAN_OPTIONS`` 的孤儿只做「已登记隐藏」提示（P-187，下一版本删），
  未登记的孤儿仍然算未通过 —— 新的悬空配置必须显式登记或修掉。同一
  (任务入口, 节点, 有效 next) 只算一条 finding，来源 case 名写进
  ``interface_source``；entry 节点按与 pipeline 扫描相同的口径豁免，
  豁免条数在输出里显式打印。

规则 B 使用 ``tools/ci/antipattern_baseline.json`` 作为存量基线
（ratchet）：命中基线的 finding 不算新增；只有基线外的新 finding 才让
检查失败。基线只许收缩，清理后由人工运行 ``--write-baseline`` 更新。
基线文件缺失或损坏时全部按新增处理并给出提示。

默认只读；``--write-baseline`` 是显式写入基线的唯一开关。退出码：
通过 0；新增 finding 或读取/解析错误 1；参数错误 2。
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterable

DEFAULT_ROOT = Path(__file__).resolve().parents[2]
SCAN_ROOTS = ("agent", "scripts", "tools", "assets/resource")
EXCLUDED_DIRECTORY_NAMES = {
    ".git",
    ".tmp",
    "__pycache__",
    "dist",
    "docs",
    "install",
    "sandbox",
}

RULE_HARDCODED_DEVICE = "A"
RULE_DIRECT_HIT_EXIT = "B"

# Rule B counts an explicit DirectHit and a defaulted (implicit) recognition
# as the same blind dispatcher; the form is carried next to the finding.
RECOGNITION_FORM_EXPLICIT = "explicit"
RECOGNITION_FORM_IMPLICIT = "implicit"

BASELINE_RELATIVE_PATH = Path("tools") / "ci" / "antipattern_baseline.json"
BASELINE_VERSION = 2


# P-187：删掉「活动」任务后遗留的孤儿 option（无任何 task/resource/controller/
# global_option 引用）。用户（2026-11-24 m06386）决定本轮只「先隐藏、下一版本做
# 清理」：登记在这里的孤儿不再逐条当待处理项列出，但它们仍然是孤儿；下一版本
# 连同 6 个通用节点的 next 一起删掉后，这份名单要同步清空。
# 未登记的孤儿 option 依旧让检查不通过 —— 新的悬空配置必须显式登记或修掉，
# 不能靠沉默滑过去。
KNOWN_ORPHAN_OPTIONS: frozenset[str] = frozenset()

INTERFACE_RELATIVE_PATH = Path("assets") / "interface.json"
INTERFACE_DISPLAY_PATH = "assets/interface.json"
INTERFACE_MESSAGE = (
    "DirectHit 节点不应配置无条件出口: next（interface override 合并后的有效配置）"
)

LOOPBACK_RE = re.compile(r"(?<![0-9A-Za-z_.])127\.0\.0\.1:[0-9]+(?![0-9A-Za-z_])")
EMULATOR_RE = re.compile(r"(?<![0-9A-Za-z_-])emulator-[0-9]+(?![0-9A-Za-z_-])")
ANDROID_ID_RE = re.compile(r"android_id", re.IGNORECASE)
ANDROID_ID_VALUE_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{16}(?![0-9A-Fa-f])")

PATH_CALL_NAMES = {
    "open",
    "path",
    "posixpath",
    "purepath",
    "windowspath",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
}


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass


def _existing_directory(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"not a directory: {value}")
    return path.resolve()


def _display_path(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_excluded(relative_path: Path) -> bool:
    return any(
        part.casefold() in EXCLUDED_DIRECTORY_NAMES for part in relative_path.parts
    )


def _is_test_fixture_path(relative_path: Path) -> bool:
    """Return True for conventional Python test and fixture paths."""

    parts = [part.casefold() for part in relative_path.parts]
    if any(
        part in {"fixture", "fixtures", "test", "test_data", "testdata", "tests"}
        for part in parts[:-1]
    ):
        return True
    name = parts[-1]
    return name.startswith("test_") or name.endswith("_test.py")


def _iter_scan_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for relative_root in SCAN_ROOTS:
        base = root / relative_root
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            if _is_excluded(relative):
                continue
            if path.suffix.casefold() not in {".py", ".json"}:
                continue
            files.append(path)
    return sorted(files, key=lambda item: _display_path(item, root))


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _docstring_nodes(tree: ast.AST) -> set[ast.Constant]:
    docstrings: set[ast.Constant] = set()
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if not isinstance(node, owners):
            continue
        body = getattr(node, "body", ())
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            docstrings.add(first.value)
    return docstrings


def _parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _target_names(node: ast.AST | None) -> list[str]:
    if node is None:
        return []
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, (ast.Tuple, ast.List)):
        names: list[str] = []
        for item in node.elts:
            names.extend(_target_names(item))
        return names
    return []


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _android_id_context(
    node: ast.Constant,
    parents: dict[ast.AST, ast.AST],
    source: str,
) -> bool:
    value = str(node.value)
    if not ANDROID_ID_VALUE_RE.search(value):
        return False
    if ANDROID_ID_RE.search(value):
        return True

    current: ast.AST | None = node
    while current is not None:
        parent = parents.get(current)
        if parent is None:
            break

        if isinstance(parent, ast.Assign):
            if any(
                ANDROID_ID_RE.search(name)
                for target in parent.targets
                for name in _target_names(target)
            ):
                return True
        elif isinstance(parent, ast.AnnAssign):
            if any(ANDROID_ID_RE.search(name) for name in _target_names(parent.target)):
                return True
        elif isinstance(parent, ast.NamedExpr):
            if any(ANDROID_ID_RE.search(name) for name in _target_names(parent.target)):
                return True
        elif isinstance(parent, ast.Dict):
            for key, item in zip(parent.keys, parent.values):
                if item is current and key is not None:
                    key_text = _constant_string(key)
                    if key_text and ANDROID_ID_RE.search(key_text):
                        return True
        elif isinstance(parent, ast.keyword):
            if parent.arg and ANDROID_ID_RE.search(parent.arg):
                return True
        elif isinstance(parent, ast.Call):
            if ANDROID_ID_RE.search(_call_name(parent.func)):
                return True
        elif isinstance(parent, ast.Compare):
            expression = ast.get_source_segment(source, parent) or ""
            if ANDROID_ID_RE.search(expression):
                return True

        current = parent
    return False


def _constant_string(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def _is_path_like(node: ast.Constant, parents: dict[ast.AST, ast.AST]) -> bool:
    value = str(node.value)
    if "/" in value or "\\" in value:
        return True

    parent = parents.get(node)
    if isinstance(parent, ast.Call):
        name = _call_name(parent.func).casefold()
        if name in PATH_CALL_NAMES or name.endswith("path"):
            return True
    return False


def _line_snippet(lines: list[str], line_number: int) -> str:
    if 1 <= line_number <= len(lines):
        return lines[line_number - 1].strip()
    return ""


def _hardcoded_identity_message(value: str) -> str | None:
    loopback = LOOPBACK_RE.search(value)
    if loopback:
        return f"硬编码设备连接地址 {loopback.group(0)}"
    emulator = EMULATOR_RE.search(value)
    if emulator:
        return f"硬编码模拟器序列号 {emulator.group(0)}"
    return None


def _python_findings(path: Path, root: Path, source: str) -> list[dict[str, Any]]:
    relative = _display_path(path, root)
    if _is_test_fixture_path(path.relative_to(root)):
        return []

    try:
        tree = ast.parse(source, filename=relative)
    except SyntaxError as exc:
        line = exc.lineno or 1
        return [
            {
                "rule": "SCAN",
                "file": relative,
                "line": line,
                "message": f"Python 语法解析失败: {exc.msg}",
                "snippet": _line_snippet(source.splitlines(), line),
                "node": None,
                "exit_fields": [],
                "recognition_form": None,
            }
        ]

    docstrings = _docstring_nodes(tree)
    parents = _parent_map(tree)
    lines = source.splitlines()
    findings: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()

    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if node in docstrings or _is_path_like(node, parents):
            continue

        message = _hardcoded_identity_message(node.value)
        if message is None and _android_id_context(node, parents, source):
            match = ANDROID_ID_VALUE_RE.search(node.value)
            if match:
                message = f"硬编码 android_id {match.group(0)}"
        if message is None:
            continue

        key = (node.lineno, message)
        if key in seen:
            continue
        seen.add(key)
        findings.append(
            {
                "rule": RULE_HARDCODED_DEVICE,
                "file": relative,
                "line": node.lineno,
                "message": message,
                "snippet": _line_snippet(lines, node.lineno),
                "node": None,
                "exit_fields": [],
                "recognition_form": None,
            }
        )
    return findings


JUMPBACK_PREFIX = "[JumpBack]"


def _string_sequence(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _real_next_targets(value: Any) -> list[str]:
    """Return next targets that count as real exits.

    A ``[JumpBack]`` prefix only marks a failure re-entry, so those entries
    are stripped before counting. Rule B defines a blind dispatcher as a
    DirectHit node that tries *two or more* indistinguishable branches; a
    single real target is an ordinary chain step and is not reported.
    """

    targets: list[str] = []
    for target in _string_sequence(value):
        target = target.strip()
        if target and not target.startswith(JUMPBACK_PREFIX):
            targets.append(target)
    return targets


def _direct_hit_exit_fields(node: dict[str, Any]) -> list[str]:
    # on_error is a failure branch, not a dispatch decision, so it is ignored
    # here. Only a DirectHit-equivalent node (explicit DirectHit or defaulted
    # recognition) with two or more real next targets is a blind dispatcher;
    # a single real target is a normal chain step.
    if len(_real_next_targets(node.get("next"))) >= 2:
        return ["next"]
    return []


def _recognition_kind(recognition: Any) -> str | None:
    """Return the recognition type for both string and mapping spellings."""

    if isinstance(recognition, str):
        return recognition.strip() or None
    if isinstance(recognition, dict):
        for field in ("type", "recognition"):
            kind = recognition.get(field)
            if isinstance(kind, str) and kind.strip():
                return kind.strip()
    return None


def _recognition_form(node: dict[str, Any]) -> str | None:
    """Classify how a node spells its DirectHit recognition.

    MaaFramework treats a missing ``recognition`` as DirectHit, so an
    explicit ``DirectHit`` and a defaulted recognition (key absent, ``null``,
    empty mapping or blank string) are the same blind dispatcher. Returns
    ``"explicit"``, ``"implicit"``, or None for a real recognition.
    """

    kind = _recognition_kind(node.get("recognition"))
    if kind == "DirectHit":
        return RECOGNITION_FORM_EXPLICIT
    if kind is None:
        return RECOGNITION_FORM_IMPLICIT
    return None


def _direct_hit_finding(
    node_name: str | None,
    node: dict[str, Any],
    allowed_entries: set[str],
) -> dict[str, Any] | None:
    """Classify one pipeline dictionary against rule B.

    An explicit DirectHit and a defaulted recognition are both blind
    dispatchers. Returns a mapping with the node name, exit fields and the
    recognition form for such a node (two or more real next targets), or
    None when the node is a task entry, is disabled, has a single/no exit,
    or carries a real recognition.
    """

    form = _recognition_form(node)
    if form is None:
        return None
    if node.get("enabled") is False:
        return None
    name = (
        node_name
        or (node.get("name") if isinstance(node.get("name"), str) else None)
        or "<anonymous>"
    )
    if name in allowed_entries:
        return None
    exit_fields = _direct_hit_exit_fields(node)
    if not exit_fields:
        return None
    return {"node": name, "exit_fields": exit_fields, "recognition_form": form}


def _interface_payload(root: Path) -> tuple[dict[str, Any] | None, str | None, str]:
    """Read assets/interface.json once; returns (data, error, source)."""

    path = root / INTERFACE_RELATIVE_PATH
    if not path.is_file():
        return None, None, ""
    try:
        source = _read_text(path)
        data = json.loads(source)
    except (OSError, TypeError, ValueError) as exc:
        return None, f"{INTERFACE_DISPLAY_PATH}: 读取或解析失败: {exc}", ""
    if not isinstance(data, dict):
        return (
            None,
            f"{INTERFACE_DISPLAY_PATH}: 顶层不是对象，pipeline_override 未扫描",
            source,
        )
    return data, None, source


def _task_entries_from(data: Any) -> set[str]:
    entries: set[str] = set()
    pending: list[Any] = [data]
    while pending:
        current = pending.pop()
        if isinstance(current, dict):
            for key, child in current.items():
                if key == "entry" and isinstance(child, str):
                    literal = child
                    stripped = child.strip()
                    if literal:
                        entries.add(literal)
                    if stripped:
                        entries.add(stripped)
                pending.append(child)
        elif isinstance(current, list):
            pending.extend(current)
    return entries


def _load_task_entries(root: Path) -> set[str]:
    """Collect every entry value declared by assets/interface.json."""

    data, _error, _source = _interface_payload(root)
    if data is None:
        return set()
    return _task_entries_from(data)


def _load_pipeline_nodes(root: Path) -> dict[str, dict[str, Any]]:
    """Map every pipeline node name to its base definition (override targets)."""

    nodes: dict[str, dict[str, Any]] = {}
    base = root / "assets" / "resource" / "pipeline"
    if not base.is_dir():
        return nodes
    for path in sorted(base.rglob("*.json")):
        relative = path.relative_to(root)
        if _is_excluded(relative):
            continue
        try:
            data = json.loads(_read_text(path))
        except (OSError, TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, node in data.items():
            if isinstance(node, dict):
                nodes[str(name)] = node
    return nodes


def _option_closure(names: Any, options: dict[str, Any]) -> list[str]:
    """Options reachable from one task through nested case.option references."""

    ordered: list[str] = []
    seen: set[str] = set()
    pending: list[str] = [name for name in _string_sequence(names) if name]
    while pending:
        name = pending.pop(0)
        if name in seen or name not in options:
            continue
        seen.add(name)
        ordered.append(name)
        option = options[name]
        if not isinstance(option, dict):
            continue
        for case in option.get("cases") or []:
            if isinstance(case, dict):
                pending.extend(
                    target for target in _string_sequence(case.get("option")) if target
                )
    return ordered


def _visible_overrides(
    data: dict[str, Any],
) -> tuple[list[tuple[str, str, str, str, dict[str, Any]]], list[str]]:
    """Expand every override a task can see: (task, entry, source, node, override)."""

    tasks = [item for item in data.get("task") or [] if isinstance(item, dict)]
    raw_options = data.get("option")
    options: dict[str, Any] = raw_options if isinstance(raw_options, dict) else {}

    applications: list[tuple[str, str, str, str, dict[str, Any]]] = []
    reachable: set[str] = set()

    for task in tasks:
        task_name = str(task.get("name") or "").strip()
        entry = str(task.get("entry") or "").strip()
        task_override = task.get("pipeline_override")
        if isinstance(task_override, dict):
            for node, override in task_override.items():
                if isinstance(override, dict):
                    applications.append(
                        (task_name, entry, f"{task_name}.任务级", str(node), override)
                    )
        for option_name in _option_closure(task.get("option"), options):
            reachable.add(option_name)
            option = options[option_name]
            if not isinstance(option, dict):
                continue
            option_override = option.get("pipeline_override")
            if isinstance(option_override, dict):
                for node, override in option_override.items():
                    if isinstance(override, dict):
                        applications.append(
                            (
                                task_name,
                                entry,
                                f"{task_name}.{option_name}.选项级",
                                str(node),
                                override,
                            )
                        )
            for case in option.get("cases") or []:
                if not isinstance(case, dict):
                    continue
                overrides = case.get("pipeline_override")
                if not isinstance(overrides, dict):
                    continue
                case_name = str(case.get("name") or "").strip()
                source = (
                    f"{task_name}.{option_name}.{case_name}"
                    if case_name
                    else f"{task_name}.{option_name}"
                )
                for node, override in overrides.items():
                    if isinstance(override, dict):
                        applications.append(
                            (task_name, entry, source, str(node), override)
                        )

    unreachable = sorted(name for name in options if name not in reachable)
    return applications, unreachable


def _json_object_key_line(source: str, key: str) -> int:
    """Line of the first quoted key declaration (next-target strings do not match)."""

    pattern = re.escape(json.dumps(key, ensure_ascii=False)) + r"\s*:"
    match = re.search(pattern, source)
    if match is None:
        return 1
    return source.count("\n", 0, match.start()) + 1


def split_orphan_options(names: Iterable[str]) -> tuple[list[str], list[str]]:
    """把孤儿 option 名字拆成（已登记隐藏, 未登记）。

    已登记的见 ``KNOWN_ORPHAN_OPTIONS``（P-187，下一版本清理）；未登记的
    说明是新出现的悬空配置，检查必须报出来。
    """

    registered: list[str] = []
    unregistered: list[str] = []
    for name in names:
        if name in KNOWN_ORPHAN_OPTIONS:
            registered.append(name)
        else:
            unregistered.append(name)
    return sorted(registered), sorted(unregistered)


def _unreachable_override_count(options: dict[str, Any], names: list[str]) -> int:
    total = 0
    for name in names:
        option = options.get(name)
        if not isinstance(option, dict):
            continue
        blocks = [option.get("pipeline_override")]
        blocks.extend(
            case.get("pipeline_override")
            for case in option.get("cases") or []
            if isinstance(case, dict)
        )
        for block in blocks:
            if isinstance(block, dict):
                total += sum(1 for value in block.values() if isinstance(value, dict))
    return total


def _interface_findings(
    root: Path,
    data: dict[str, Any],
    source: str,
    allowed_entries: set[str],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rule B over the effective node config of assets/interface.json (P-157).

    Every override is merged onto its base pipeline node field by field
    (the way MaaFW applies pipeline_override) before the shape is judged,
    and findings are deduplicated by (task entry, node, effective next).
    """

    nodes = _load_pipeline_nodes(root)
    applications, unreachable = _visible_overrides(data)
    raw_options = data.get("option")
    options: dict[str, Any] = raw_options if isinstance(raw_options, dict) else {}
    registered_orphans, unregistered_orphans = split_orphan_options(unreachable)
    stats: dict[str, Any] = {
        "available": True,
        "tasks": len(
            [item for item in data.get("task") or [] if isinstance(item, dict)]
        ),
        "overrides": len(applications),
        "findings": 0,
        "deduped": 0,
        "entry_exempt": 0,
        "disabled": 0,
        "recognised": 0,
        "single_exit": 0,
        "unreachable_options": unreachable,
        "unreachable_overrides": _unreachable_override_count(options, unreachable),
        "unreachable_registered": registered_orphans,
        "unreachable_unregistered": unregistered_orphans,
    }

    findings: list[dict[str, Any]] = []
    seen: dict[tuple[str, str, tuple[str, ...]], dict[str, Any]] = {}
    exempt: set[tuple[str, str, tuple[str, ...]]] = set()

    for task_name, entry, source_label, node_name, override in applications:
        base = nodes.get(node_name) or {}
        effective = dict(base)
        effective.update(override)
        if effective.get("enabled") is False:
            stats["disabled"] += 1
            continue
        nexts = _real_next_targets(effective.get("next"))
        form = _recognition_form(effective)
        if form is None:
            stats["recognised"] += 1
            continue
        if len(nexts) < 2:
            stats["single_exit"] += 1
            continue
        key = (entry, node_name, tuple(nexts))
        if node_name in allowed_entries:
            exempt.add(key)
            continue
        existing = seen.get(key)
        if existing is not None:
            stats["deduped"] += 1
            if source_label not in existing["interface_sources"]:
                existing["interface_sources"].append(source_label)
                existing["interface_source"] = " / ".join(
                    existing["interface_sources"]
                )
            continue
        finding = {
            "rule": RULE_DIRECT_HIT_EXIT,
            "file": INTERFACE_DISPLAY_PATH,
            "line": _json_object_key_line(source, node_name),
            "message": INTERFACE_MESSAGE,
            "snippet": "",
            "node": node_name,
            "exit_fields": ["next"],
            "recognition_form": form,
            "interface_task": task_name,
            "interface_entry": entry,
            "interface_source": source_label,
            "interface_sources": [source_label],
            "interface_override_fields": sorted(override),
            "interface_next": nexts,
        }
        seen[key] = finding
        findings.append(finding)

    stats["findings"] = len(findings)
    stats["entry_exempt"] = len(exempt)
    return findings, stats


def _baseline_path(root: Path) -> Path:
    return root / BASELINE_RELATIVE_PATH


def _fingerprint(finding: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Stable baseline key; interface findings also pin entry and effective next."""

    return (
        str(finding["rule"]),
        str(finding["file"]),
        str(finding["node"] or ""),
        str(finding.get("interface_entry") or ""),
        "|".join(str(item) for item in finding.get("interface_next") or ()),
    )


def _load_baseline(
    root: Path,
) -> tuple[set[tuple[str, str, str, str, str]], str | None]:
    """Load the ratchet baseline; a missing or broken file means "all new"."""

    path = _baseline_path(root)
    if not path.is_file():
        return set(), (
            f"未找到基线文件 {path.as_posix()}；当前全部按新增处理"
            "（人工确认后可用 --write-baseline 生成）"
        )
    try:
        data = json.loads(_read_text(path))
    except (OSError, TypeError, ValueError) as exc:
        return set(), f"基线文件读取失败 {path.as_posix()}: {exc}；当前全部按新增处理"
    entries = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return set(), (
            f"基线文件格式错误 {path.as_posix()}: 缺少 findings 数组；"
            "当前全部按新增处理"
        )
    baseline: set[tuple[str, str, str, str, str]] = set()
    for item in entries:
        if not isinstance(item, dict):
            continue
        rule = item.get("rule")
        file = item.get("file")
        node = item.get("node")
        interface_entry = item.get("interface_entry")
        interface_next = item.get("interface_next")
        if isinstance(rule, str) and isinstance(file, str):
            baseline.add(
                (
                    rule,
                    file,
                    node if isinstance(node, str) else "",
                    interface_entry if isinstance(interface_entry, str) else "",
                    (
                        "|".join(str(target) for target in interface_next)
                        if isinstance(interface_next, list)
                        else ""
                    ),
                )
            )
    return baseline, None


def _write_baseline(root: Path, findings: list[dict[str, Any]]) -> Path:
    path = _baseline_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    representatives: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for item in findings:
        if item["rule"] != RULE_DIRECT_HIT_EXIT:
            continue
        representatives.setdefault(_fingerprint(item), item)
    entries: list[dict[str, Any]] = []
    for key in sorted(representatives):
        rule, file, node, interface_entry, interface_next = key
        entry: dict[str, Any] = {"rule": rule, "file": file, "node": node}
        if interface_entry:
            entry["interface_entry"] = interface_entry
        if interface_next:
            entry["interface_next"] = interface_next.split("|")
        entries.append(entry)
    payload = {
        "version": BASELINE_VERSION,
        "note": (
            "P-143/P-155/P-157 存量 DirectHit 分流器基线（显式 + 缺省 recognition 两种形态，"
            "含 assets/interface.json 的 pipeline_override 合并后的有效配置）："
            "只许收缩，新增即失败；清理后用 --write-baseline 更新。"
        ),
        "findings": entries,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _json_key_line(source: str, key: str) -> int:
    quoted = json.dumps(key, ensure_ascii=False)
    index = source.find(quoted)
    if index < 0:
        return 1
    return source.count("\n", 0, index) + 1


def _json_findings(
    path: Path,
    root: Path,
    source: str,
    allowed_entries: set[str] | None = None,
) -> list[dict[str, Any]]:
    relative = _display_path(path, root)
    try:
        data = json.loads(source)
    except (TypeError, ValueError) as exc:
        return [
            {
                "rule": "SCAN",
                "file": relative,
                "line": getattr(exc, "lineno", 1) or 1,
                "message": f"JSON 解析失败: {exc}",
                "snippet": "",
                "node": None,
                "exit_fields": [],
                "recognition_form": None,
            }
        ]

    findings: list[dict[str, Any]] = []
    entries = allowed_entries or set()

    def walk(value: Any, node_name: str | None = None) -> None:
        if isinstance(value, dict):
            finding = _direct_hit_finding(node_name, value, entries)
            if finding is not None:
                findings.append(
                    {
                        "rule": RULE_DIRECT_HIT_EXIT,
                        "file": relative,
                        "line": _json_key_line(source, str(finding["node"])),
                        "message": (
                            "DirectHit 节点不应配置无条件出口: "
                            + ", ".join(finding["exit_fields"])
                        ),
                        "snippet": "",
                        "node": finding["node"],
                        "exit_fields": finding["exit_fields"],
                        "recognition_form": finding["recognition_form"],
                    }
                )
            for key, child in value.items():
                walk(child, str(key) if isinstance(child, dict) else None)
        elif isinstance(value, list):
            for child in value:
                walk(child, None)

    walk(data)
    return findings


def scan(root: Path) -> dict[str, Any]:
    root = root.resolve()
    findings: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    interface_data, interface_error, interface_source = _interface_payload(root)
    if interface_error:
        errors.append({"file": INTERFACE_DISPLAY_PATH, "message": interface_error})
    entries = (
        _task_entries_from(interface_data)
        if interface_data is not None
        else _load_task_entries(root)
    )
    files = _iter_scan_files(root)

    for path in files:
        relative = _display_path(path, root)
        try:
            source = _read_text(path)
            if path.suffix.casefold() == ".py":
                file_findings = _python_findings(path, root, source)
            else:
                file_findings = _json_findings(path, root, source, entries)
        except OSError as exc:
            errors.append({"file": relative, "message": f"读取失败: {exc}"})
            continue

        for finding in file_findings:
            if finding["rule"] == "SCAN":
                errors.append(
                    {"file": relative, "message": str(finding["message"])}
                )
            else:
                findings.append(finding)

    interface_stats: dict[str, Any] = {
        "available": interface_data is not None,
        "tasks": 0,
        "overrides": 0,
        "findings": 0,
        "deduped": 0,
        "entry_exempt": 0,
        "disabled": 0,
        "recognised": 0,
        "single_exit": 0,
        "unreachable_options": [],
        "unreachable_overrides": 0,
        "unreachable_registered": [],
        "unreachable_unregistered": [],
    }
    if interface_data is not None:
        interface_findings, interface_stats = _interface_findings(
            root, interface_data, interface_source, entries
        )
        findings.extend(interface_findings)

    findings.sort(
        key=lambda item: (
            str(item["file"]),
            int(item["line"]),
            str(item["rule"]),
            str(item["node"] or ""),
            str(item["message"]),
        )
    )
    errors.sort(key=lambda item: (item["file"], item["message"]))
    by_rule = {
        RULE_HARDCODED_DEVICE: sum(
            item["rule"] == RULE_HARDCODED_DEVICE for item in findings
        ),
        RULE_DIRECT_HIT_EXIT: sum(
            item["rule"] == RULE_DIRECT_HIT_EXIT for item in findings
        ),
    }
    rule_b_forms = {
        RECOGNITION_FORM_EXPLICIT: sum(
            item.get("recognition_form") == RECOGNITION_FORM_EXPLICIT
            for item in findings
        ),
        RECOGNITION_FORM_IMPLICIT: sum(
            item.get("recognition_form") == RECOGNITION_FORM_IMPLICIT
            for item in findings
        ),
    }
    baseline, baseline_warning = _load_baseline(root)
    fingerprints = {_fingerprint(item) for item in findings}
    new_findings = [
        item for item in findings if _fingerprint(item) not in baseline
    ]
    expired = sorted(baseline - fingerprints)
    summary = {
        "by_rule": by_rule,
        "rule_b_forms": rule_b_forms,
        "errors": errors,
        "files_scanned": len(files),
        "findings": len(findings),
        "baseline": {
            "total": len(baseline),
            "new": len(new_findings),
            "expired": len(expired),
            "warning": baseline_warning,
        },
        "interface": interface_stats,
    }
    return {
        "ok": (
            not new_findings
            and not errors
            and not interface_stats["unreachable_unregistered"]
        ),
        "root": str(root),
        "findings": findings,
        "summary": summary,
    }


def _print_human(report: dict[str, Any]) -> None:
    print("== 高置信反模式检查（只读）==")
    print(f"仓库根: {report['root']}")
    for item in report["findings"]:
        location = f"{item['file']}:{item['line']}"
        print(f"[{item['rule']}] {location}: {item['message']}")
        if item["node"]:
            print(f"  节点: {item['node']}")
        if item["exit_fields"]:
            print(f"  出口字段: {', '.join(item['exit_fields'])}")
        if item.get("interface_source"):
            print(
                f"  来源: {item['interface_source']}"
                f"（任务入口 {item['interface_entry'] or '未声明'}，"
                "override 字段 "
                f"{', '.join(item['interface_override_fields']) or '无'}）"
            )
        if item["snippet"]:
            print(f"  原文: {item['snippet']}")

    errors = report["summary"]["errors"]
    for item in errors:
        print(f"[SCAN] {item['file']}: {item['message']}")

    summary = report["summary"]
    baseline = summary["baseline"]
    if baseline["warning"]:
        print(f"[基线] {baseline['warning']}")
    if baseline["expired"]:
        print(
            f"[基线] 可收缩 {baseline['expired']} 条"
            "（基线里已不再命中，请更新 baseline：--write-baseline）"
        )

    print(
        "汇总: "
        f"文件 {summary['files_scanned']}，finding {summary['findings']}，"
        f"规则 A {summary['by_rule'][RULE_HARDCODED_DEVICE]}，"
        f"规则 B {summary['by_rule'][RULE_DIRECT_HIT_EXIT]}"
        f"（存量 {baseline['total']}，新增 {baseline['new']}，"
        f"可收缩 {baseline['expired']}），"
        f"错误 {len(errors)}"
    )
    rule_b_forms = summary["rule_b_forms"]
    print(
        "规则 B 形态: "
        f"显式 {rule_b_forms[RECOGNITION_FORM_EXPLICIT]} / "
        f"隐式 {rule_b_forms[RECOGNITION_FORM_IMPLICIT]}"
        "（缺省 recognition 与显式 DirectHit 等价）"
    )
    interface = summary["interface"]
    if interface["available"]:
        print(
            "interface override 扫描: "
            f"任务 {interface['tasks']}，override 应用 {interface['overrides']}，"
            f"命中 {interface['findings']}"
            f"（entry 豁免 {interface['entry_exempt']}，"
            f"跳过 未启用 {interface['disabled']} / 有识别 {interface['recognised']} / "
            f"单出口 {interface['single_exit']}，去重 {interface['deduped']}）"
        )
        registered = interface["unreachable_registered"]
        unregistered = interface["unreachable_unregistered"]
        if registered:
            print(
                "interface 孤儿 option "
                f"{len(registered)} 个已登记隐藏（P-187，下一版本删除）"
                f"（合计 {interface['unreachable_overrides']} 处 override）："
                + "、".join(registered)
            )
        if unregistered:
            print(
                "interface 未登记孤儿 option "
                f"{len(unregistered)} 个（必须登记或清理）："
                + "、".join(unregistered)
            )
    else:
        print("interface override 扫描: 未找到 assets/interface.json，跳过（不静默）")
    if report["ok"]:
        dispatchers = summary["by_rule"][RULE_DIRECT_HIT_EXIT]
        if dispatchers:
            print(f"结论: 通过（P-143 存量分流器 {dispatchers} 条待清理）")
        else:
            print("结论: 通过")
    else:
        print("结论: 未通过")


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="只读检查 MCCX 高置信反模式")
    parser.add_argument("--json", action="store_true", help="输出稳定排序的 JSON")
    parser.add_argument(
        "--root",
        type=_existing_directory,
        default=DEFAULT_ROOT,
        help="仓库根目录（默认按脚本位置推断）",
    )
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="人工确认后把当前规则 B 存量写入基线文件（CI 不要使用）",
    )
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    _configure_stdout()
    args = parse_args(argv)
    if args.write_baseline:
        report = scan(args.root)
        path = _write_baseline(args.root, report["findings"])
        count = len(
            {
                _fingerprint(item)
                for item in report["findings"]
                if item["rule"] == RULE_DIRECT_HIT_EXIT
            }
        )
        print(f"已写入基线: {path.as_posix()}（{count} 条）")
        return 0
    report = scan(args.root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_human(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
