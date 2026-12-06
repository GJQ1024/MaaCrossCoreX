#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build a deterministic manifest of MCCX resource references.

The tool is intentionally static: it does not import the agent, start MaaFramework,
or access device state. Registrations are parsed from agent/main.py and the local
modules it imports.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Iterator


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RESOURCE_DIR = PROJECT_ROOT / "assets" / "resource"
DEFAULT_INTERFACE_JSON = PROJECT_ROOT / "assets" / "interface.json"
DEFAULT_AGENT_MAIN = PROJECT_ROOT / "agent" / "main.py"

REFERENCE_FIELDS = ("next", "on_error")
JUMP_BACK_PREFIX = "[JumpBack]"
REGISTRATION_FIELDS = ("custom_actions", "custom_recognitions")
# P-195（2026-11-25）：`基建-订单库.json` 连同 `base_order_atomic` / `base_order_state`
# 两个未注册识别已整条删除，白名单清空；此后任何未注册引用都应直接失败。
INTENTIONALLY_UNREACHABLE: dict[str, str] = {}
REGISTRATION_METHODS = {
    "custom_action": "custom_actions",
    "custom_recognition": "custom_recognitions",
}


def _display_path(path: Path, root: Path) -> str:
    """Prefer a project-relative POSIX path while retaining external paths."""
    resolved = path.resolve()
    try:
        return resolved.relative_to(root.resolve()).as_posix()
    except ValueError:
        return resolved.as_posix()


def _relative_resource_path(path: Path, resource_dir: Path) -> str:
    try:
        return path.resolve().relative_to(resource_dir.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _string_values(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)


def _iter_nested_key_strings(value: Any, key: str) -> Iterator[str]:
    """Yield strings stored under key anywhere in a JSON value."""
    if isinstance(value, dict):
        for child_key, child_value in value.items():
            if child_key == key:
                yield from _string_values(child_value)
            yield from _iter_nested_key_strings(child_value, key)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_nested_key_strings(item, key)


def _iter_node_attribute_strings(value: Any) -> Iterator[str]:
    """Read Maa node-reference values, including the {"name": ...} form."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_node_attribute_strings(item)
    elif isinstance(value, dict):
        name = value.get("name")
        if isinstance(name, str):
            yield name


def _read_json(path: Path, errors: list[dict[str, Any]], kind: str, root: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        errors.append(
            {
                "kind": kind,
                "message": f"file not found: {path}",
                "path": _display_path(path, root),
            }
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        errors.append(
            {
                "kind": kind,
                "message": f"JSON read failed: {exc}",
                "path": _display_path(path, root),
            }
        )
    return None


def _agent_server_aliases(tree: ast.AST) -> set[str]:
    aliases = {"AgentServer"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        for imported in node.names:
            if imported.name != "AgentServer":
                continue
            if node.module and not (
                node.module == "agent_server" or node.module.endswith(".agent_server")
            ):
                continue
            aliases.add(imported.asname or imported.name)
    return aliases


def _is_agent_server(expression: ast.expr, aliases: set[str]) -> bool:
    if isinstance(expression, ast.Name):
        return expression.id in aliases
    return isinstance(expression, ast.Attribute) and expression.attr == "AgentServer"


def _registration_name(call: ast.Call) -> str | None:
    if call.args and isinstance(call.args[0], ast.Constant):
        value = call.args[0].value
        if isinstance(value, str):
            return value
    for keyword in call.keywords:
        if keyword.arg == "name" and isinstance(keyword.value, ast.Constant):
            value = keyword.value.value
            if isinstance(value, str):
                return value
    return None


def _top_level_local_imports(tree: ast.Module, module_dir: Path) -> Iterator[Path]:
    """Resolve only top-level imports that point at local Python modules."""
    for statement in tree.body:
        candidates: list[str] = []
        if isinstance(statement, ast.Import):
            candidates.extend(alias.name for alias in statement.names)
        elif isinstance(statement, ast.ImportFrom):
            if statement.module is None:
                candidates.extend(alias.name for alias in statement.names)
            else:
                candidates.append(statement.module)

        for module_name in candidates:
            if not module_name or module_name.startswith("."):
                continue
            relative = Path(*module_name.split("."))
            module_file = module_dir / relative.with_suffix(".py")
            package_file = module_dir / relative / "__init__.py"
            if module_file.is_file():
                yield module_file
            elif package_file.is_file():
                yield package_file


def _collect_agent_registrations(
    agent_main: Path, errors: list[dict[str, Any]], root: Path
) -> dict[str, set[str]]:
    registered = {field: set() for field in REGISTRATION_FIELDS}
    pending = [agent_main]
    visited: set[Path] = set()

    while pending:
        source = pending.pop(0).resolve()
        if source in visited:
            continue
        visited.add(source)
        try:
            tree = ast.parse(source.read_text(encoding="utf-8-sig"), filename=str(source))
        except FileNotFoundError:
            errors.append(
                {
                    "kind": "agent_main",
                    "message": f"file not found: {source}",
                    "path": _display_path(source, root),
                }
            )
            continue
        except (OSError, UnicodeError, SyntaxError) as exc:
            errors.append(
                {
                    "kind": "agent_main",
                    "message": f"Python parse failed: {exc}",
                    "path": _display_path(source, root),
                }
            )
            continue

        aliases = _agent_server_aliases(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            field = REGISTRATION_METHODS.get(node.func.attr)
            if field is None or not _is_agent_server(node.func.value, aliases):
                continue
            name = _registration_name(node)
            if name:
                registered[field].add(name)

        pending.extend(_top_level_local_imports(tree, source.parent))

    return registered


def _split_references(node: dict[str, Any]) -> dict[str, set[str]]:
    references = {"next": set(), "on_error": set(), "jump_back": set()}
    for field in REFERENCE_FIELDS:
        for raw_reference in _iter_node_attribute_strings(node.get(field)):
            if raw_reference.startswith(JUMP_BACK_PREFIX):
                references["jump_back"].add(raw_reference[len(JUMP_BACK_PREFIX) :])
            elif raw_reference.startswith("["):
                # Anchors and other Maa prefixes are outside this manifest's scope.
                continue
            else:
                references[field].add(raw_reference)
    return references


def _is_intentionally_unreachable(
    reference_kind: str, target: str, sources: set[str]
) -> bool:
    """Allow only the documented, currently unconnected historical order chain."""
    expected_file = INTENTIONALLY_UNREACHABLE.get(target)
    if expected_file is None:
        return False
    return bool(sources) and all(source.startswith(f"{expected_file}::") for source in sources)


def _template_exists(resource_dir: Path, template: str) -> bool:
    normalized = template.replace("\\", "/")
    if not normalized:
        return False
    relative = PurePosixPath(normalized)
    if relative.is_absolute() or ".." in relative.parts:
        return False

    image_dir = (resource_dir / "image").resolve()
    candidate = (image_dir / Path(*relative.parts)).resolve()
    try:
        candidate.relative_to(image_dir)
    except ValueError:
        return False
    return candidate.is_file()


def _dedupe_sorted_errors(errors: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for error in errors:
        key = json.dumps(error, ensure_ascii=False, sort_keys=True)
        unique[key] = error
    return [unique[key] for key in sorted(unique)]


def _derive_display_root(
    resource_dir: Path, interface_json: Path, agent_main: Path
) -> Path:
    if agent_main.parent.name == "agent":
        return agent_main.parent.parent
    if resource_dir.parent.name == "assets":
        return resource_dir.parent.parent
    return interface_json.parent.parent


def build_manifest(
    interface_json: Path,
    resource_dir: Path,
    agent_main: Path,
    display_root: Path | None = None,
) -> dict[str, Any]:
    """Return the complete manifest, including validation errors."""
    interface_json = interface_json.resolve()
    resource_dir = resource_dir.resolve()
    agent_main = agent_main.resolve()
    root = (
        display_root
        or _derive_display_root(resource_dir, interface_json, agent_main)
    ).resolve()

    errors: list[dict[str, Any]] = []
    registered = _collect_agent_registrations(agent_main, errors, root)

    pipeline_dir = resource_dir / "pipeline"
    pipeline_files = sorted(
        pipeline_dir.rglob("*.json") if pipeline_dir.is_dir() else [],
        key=lambda path: _relative_resource_path(path, resource_dir),
    )
    if not pipeline_dir.is_dir():
        errors.append(
            {
                "kind": "resource",
                "message": f"pipeline directory not found: {pipeline_dir}",
                "path": _display_path(pipeline_dir, root),
            }
        )

    nodes: list[dict[str, Any]] = []
    node_lookup: dict[str, dict[str, Any]] = {}
    reference_uses: dict[tuple[str, str], set[str]] = {}
    custom_uses: dict[str, dict[str, set[str]]] = {
        field: {} for field in REGISTRATION_FIELDS
    }
    template_uses: dict[str, set[str]] = {}

    for pipeline_file in pipeline_files:
        file_display = _relative_resource_path(pipeline_file, resource_dir)
        data = _read_json(pipeline_file, errors, "pipeline_json", root)
        if data is None:
            continue
        if not isinstance(data, dict):
            errors.append(
                {
                    "kind": "pipeline_json",
                    "message": "pipeline JSON top level must be an object",
                    "path": file_display,
                }
            )
            continue

        for node_name, node in data.items():
            if node_name.startswith("$__"):
                continue
            if not isinstance(node, dict):
                errors.append(
                    {
                        "kind": "pipeline_node",
                        "message": f"node {node_name!r} must be an object",
                        "path": file_display,
                        "source": node_name,
                    }
                )
                continue

            source = f"{file_display}::{node_name}"
            references = _split_references(node)
            custom_actions = set(_iter_nested_key_strings(node, "custom_action"))
            custom_recognitions = set(
                _iter_nested_key_strings(node, "custom_recognition")
            )
            templates = set(_iter_nested_key_strings(node, "template"))

            record = {
                "custom_actions": sorted(custom_actions),
                "custom_recognitions": sorted(custom_recognitions),
                "file": file_display,
                "jump_back": sorted(references["jump_back"]),
                "name": node_name,
                "next": sorted(references["next"]),
                "on_error": sorted(references["on_error"]),
                "templates": sorted(templates),
            }
            nodes.append(record)
            node_lookup.setdefault(node_name, record)

            for reference_kind in ("next", "on_error", "jump_back"):
                for target in references[reference_kind]:
                    reference_uses.setdefault((reference_kind, target), set()).add(source)
            for name in custom_actions:
                custom_uses["custom_actions"].setdefault(name, set()).add(source)
            for name in custom_recognitions:
                custom_uses["custom_recognitions"].setdefault(name, set()).add(source)
            for template in templates:
                template_uses.setdefault(template, set()).add(source)

    tasks: list[dict[str, Any]] = []
    interface_data = _read_json(interface_json, errors, "interface_json", root)
    raw_tasks = interface_data.get("task", []) if isinstance(interface_data, dict) else []
    if not isinstance(raw_tasks, list):
        errors.append(
            {
                "kind": "interface_json",
                "message": "interface.json task must be an array",
                "path": _display_path(interface_json, root),
            }
        )
        raw_tasks = []

    for task in raw_tasks:
        if not isinstance(task, dict):
            errors.append(
                {
                    "kind": "task",
                    "message": "task item must be an object",
                    "path": _display_path(interface_json, root),
                }
            )
            continue
        name = task.get("name")
        entry = task.get("entry")
        entry_file = (
            node_lookup[entry]["file"]
            if isinstance(entry, str) and entry in node_lookup
            else None
        )
        tasks.append({"entry": entry, "entry_file": entry_file, "name": name})
        if not isinstance(entry, str) or entry not in node_lookup:
            errors.append(
                {
                    "kind": "task_entry",
                    "message": f"task {name!r} entry references missing node: {entry!r}",
                    "path": _display_path(interface_json, root),
                    "source": name,
                    "target": entry,
                }
            )

    for (reference_kind, target), sources in sorted(reference_uses.items()):
        if target in node_lookup:
            continue
        if _is_intentionally_unreachable(reference_kind, target, sources):
            continue
        errors.append(
            {
                "kind": "node_reference",
                "message": f"{reference_kind} references missing node: {target}",
                "reference_kind": reference_kind,
                "sources": sorted(sources),
                "target": target,
            }
        )

    for field in REGISTRATION_FIELDS:
        for name, sources in sorted(custom_uses[field].items()):
            if name in registered[field]:
                continue
            if _is_intentionally_unreachable("custom_reference", name, sources):
                continue
            errors.append(
                {
                    "field": field,
                    "kind": "custom_reference",
                    "message": f"{field} not registered by agent/main.py import graph: {name}",
                    "name": name,
                    "sources": sorted(sources),
                }
            )

    templates = []
    for template, sources in sorted(template_uses.items()):
        exists = _template_exists(resource_dir, template)
        templates.append({"exists": exists, "path": template})
        if not exists:
            errors.append(
                {
                    "kind": "template",
                    "message": f"template file not found: {template}",
                    "path": template,
                    "sources": sorted(sources),
                }
            )

    tasks.sort(
        key=lambda task: (
            str(task.get("name") or ""),
            str(task.get("entry") or ""),
        )
    )
    nodes.sort(key=lambda node: (node["file"], node["name"]))
    sorted_errors = _dedupe_sorted_errors(errors)

    custom_actions = {
        "registered": sorted(registered["custom_actions"]),
        "unresolved": sorted(
            set(custom_uses["custom_actions"]) - registered["custom_actions"]
        ),
        "used": sorted(custom_uses["custom_actions"]),
    }
    custom_recognitions = {
        "registered": sorted(registered["custom_recognitions"]),
        "unresolved": sorted(
            set(custom_uses["custom_recognitions"])
            - registered["custom_recognitions"]
        ),
        "used": sorted(custom_uses["custom_recognitions"]),
    }

    return {
        "agent_main": _display_path(agent_main, root),
        "custom_actions": custom_actions,
        "custom_recognitions": custom_recognitions,
        "errors": sorted_errors,
        "interface": _display_path(interface_json, root),
        "nodes": nodes,
        "pipeline_files": [
            _relative_resource_path(path, resource_dir) for path in pipeline_files
        ],
        "resource": _display_path(resource_dir, root),
        "status": "error" if sorted_errors else "ok",
        "summary": {
            "custom_actions_registered": len(registered["custom_actions"]),
            "custom_actions_used": len(custom_uses["custom_actions"]),
            "custom_recognitions_registered": len(registered["custom_recognitions"]),
            "custom_recognitions_used": len(custom_uses["custom_recognitions"]),
            "errors": len(sorted_errors),
            "nodes": len(nodes),
            "pipeline_files": len(pipeline_files),
            "tasks": len(tasks),
            "templates": len(templates),
        },
        "tasks": tasks,
        "templates": templates,
    }


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate an MCCX resource manifest")
    parser.add_argument("--resource", type=Path, help="resource directory")
    parser.add_argument("--interface", type=Path, help="interface.json path")
    parser.add_argument("--agent-main", type=Path, help="agent/main.py path")
    parser.add_argument(
        "--output", type=Path, help="write JSON to this path instead of stdout"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    resource_dir = (args.resource or DEFAULT_RESOURCE_DIR).resolve()
    if args.interface is not None:
        interface_json = args.interface.resolve()
    elif args.resource is not None:
        interface_json = resource_dir.parent / "interface.json"
    else:
        interface_json = DEFAULT_INTERFACE_JSON

    if args.agent_main is not None:
        agent_main = args.agent_main.resolve()
    elif args.resource is not None:
        agent_main = resource_dir.parent.parent / "agent" / "main.py"
    else:
        agent_main = DEFAULT_AGENT_MAIN

    manifest = build_manifest(interface_json, resource_dir, agent_main)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

    if args.output is not None:
        try:
            args.output.write_text(payload, encoding="utf-8")
        except OSError as exc:
            print(
                f"[resource-manifest] cannot write {args.output}: {exc}",
                file=sys.stderr,
            )
            return 2
    else:
        sys.stdout.write(payload)

    error_count = len(manifest["errors"])
    if error_count:
        print(f"[resource-manifest] FAILED: {error_count} error(s)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
