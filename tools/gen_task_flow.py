#!/usr/bin/env python3
"""按任务入口生成 MaaFramework 流程图（mermaid）+ 可疑点清单 + 索引。

用法:
    python tools/gen_task_flow.py [--root .] [--only 子串] [--check] [--full] [--out 目录]

口径:
  * 有效节点表 = pipeline 基准节点 + 该任务在 interface.json 里的任务级 pipeline_override
    （字段级合并；键名以 _param 结尾的参数整体替换）。
    选项级 / case 级 override 是互斥变体，合并会互相覆盖，故不合并 —— 本图是「任务骨架」，
    不是某一次运行的快照。
  * 边 = next（实线）+ on_error（虚线）；[JumpBack] 前缀保留在边的标签里，不静默丢弃。
  * enabled:false 的节点保留在图中并标注（禁用），其声明出口运行时不生效，故不展开、不绘制；
    声明出口数仍写进节点表，并在「禁用，不生效」里标明，不静默丢数据。
  * 输出确定性：无时间戳；节点按 BFS 发现顺序编号；边按 (源, 类型, 目标) 排序。
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import re
import shutil
import sys
import tempfile
from collections import deque
from dataclasses import dataclass, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LEVEL_LINE = "> 权威级别：过程记录"
DOCS_SUBDIR = "流程图"
INDEX_FILENAME = "00-索引.md"
PIPELINE_REL = Path("assets") / "resource" / "pipeline"
INTERFACE_REL = Path("assets") / "interface.json"
KIND_ORDER = {"next": 0, "on_error": 1}
CHUNK = 8
BT = chr(96)
FENCE = BT * 3


def code(text) -> str:
    """Markdown 行内代码（反引号）。"""
    return f"{BT}{text}{BT}"


class FlowError(RuntimeError):
    """输入数据不满足生成前提（缺 interface / entry 不存在 / JSON 解析失败等）。"""


def _load_check_antipatterns():
    path = Path(__file__).resolve().parent / "ci" / "check_antipatterns.py"
    spec = importlib.util.spec_from_file_location("_mccx_check_antipatterns", path)
    if spec is None or spec.loader is None:
        raise FlowError("找不到 tools/ci/check_antipatterns.py，无法复用判定逻辑")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CI = _load_check_antipatterns()


# --------------------------------------------------------------------------- 基础工具

_UNSAFE_RE = re.compile(r"[^\w.-]+", re.UNICODE)


def safe_name(name: str) -> str:
    """任务名 → 安全文件名（保留中文、字母、数字、下划线、点、连字符）。"""
    text = _UNSAFE_RE.sub("_", str(name).strip())
    text = text.strip("._")
    return text or "任务"


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _group_text(value) -> str:
    if isinstance(value, str):
        return value.strip() or "-"
    if isinstance(value, list):
        items = [str(item).strip() for item in value if str(item).strip()]
        return "、".join(items) if items else "-"
    return "-"


def _text_join(values, limit: int = 3) -> str:
    items = [str(item) for item in values if str(item)]
    if not items:
        return ""
    shown = "|".join(items[:limit])
    if len(items) > limit:
        shown += f"|…(+{len(items) - limit})"
    return shown


def _recognition_params(data: dict) -> dict:
    """识别参数：对象形态取 param，扁平形态取节点顶层。"""
    recognition = data.get("recognition")
    if isinstance(recognition, dict):
        param = recognition.get("param")
        if isinstance(param, dict):
            return param
        return {k: v for k, v in recognition.items() if k not in ("type", "recognition", "param")}
    return data


def _action_params(data: dict) -> dict:
    action = data.get("action")
    if isinstance(action, dict):
        param = action.get("param")
        if isinstance(param, dict):
            return param
        return {k: v for k, v in action.items() if k not in ("type", "action", "param")}
    return data


def recognition_label(data: dict) -> str:
    """图/表里的识别摘要，如 OCR:主线剧情、Tpl:chuji.png、Custom:mainstory_state。"""
    kind = CI._recognition_kind(data.get("recognition")) or "DirectHit"
    form = CI._recognition_form(data)
    if kind == "DirectHit":
        return "DirectHit" if form == "explicit" else "DirectHit(缺省)"
    params = _recognition_params(data)
    if kind == "OCR":
        expected = _text_join(CI._string_sequence(params.get("expected")))
        return f"OCR:{expected}" if expected else "OCR"
    if kind in ("TemplateMatch", "Template"):
        template = _text_join(CI._string_sequence(params.get("template")))
        return f"Tpl:{template}" if template else "TemplateMatch"
    if kind == "Custom":
        name = params.get("custom_recognition")
        return f"Custom:{name}" if isinstance(name, str) and name.strip() else "Custom"
    return kind


def action_label(data: dict) -> str:
    action = data.get("action")
    kind = ""
    if isinstance(action, str):
        kind = action.strip()
    elif isinstance(action, dict):
        for field in ("type", "action"):
            value = action.get(field)
            if isinstance(value, str) and value.strip():
                kind = value.strip()
                break
    kind = kind or "DoNothing"
    if kind == "Custom":
        name = _action_params(data).get("custom_action")
        if isinstance(name, str) and name.strip():
            return f"Custom:{name}"
    return kind


def merge_value(base, patch):
    """字段级合并；键名以 _param 结尾的参数整体替换（不做字典深合并）。"""
    if isinstance(base, dict) and isinstance(patch, dict):
        merged = copy.deepcopy(base)
        for key, value in patch.items():
            if key.endswith("_param"):
                merged[key] = copy.deepcopy(value)
            else:
                merged[key] = merge_value(merged.get(key), value)
        return merged
    return copy.deepcopy(patch)


# --------------------------------------------------------------------------- 数据加载

@dataclass(frozen=True)
class NodeRecord:
    key: str          # "base/a.json::节点名"
    name: str
    file: str         # 相对 pipeline 目录，如 "base/a.json"
    line: int
    data: dict
    enabled: bool


@dataclass(frozen=True)
class Edge:
    source: str       # 源节点 key
    kind: str         # "next" / "on_error"
    raw: str          # 原始条目，含 [JumpBack]
    target: str       # 剥掉 [JumpBack] 后的目标名
    jump: bool


def load_pipeline(pipeline_dir: Path):
    if not pipeline_dir.is_dir():
        raise FlowError(f"pipeline 目录不存在：{pipeline_dir}")
    nodes: dict = {}
    name_index: dict = {}
    files = sorted(path for path in pipeline_dir.rglob("*.json") if path.is_file())
    for path in files:
        rel = path.relative_to(pipeline_dir).as_posix()
        raw = path.read_text(encoding="utf-8-sig")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FlowError(f"{rel} 不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise FlowError(f"{rel} 顶层不是对象")
        for name, node in data.items():
            if name.startswith("$") or not isinstance(node, dict):
                continue
            key = f"{rel}::{name}"
            nodes[key] = NodeRecord(
                key=key,
                name=name,
                file=rel,
                line=CI._json_object_key_line(raw, name),
                data=node,
                enabled=node.get("enabled") is not False,
            )
            name_index.setdefault(name, []).append(key)
    return nodes, name_index, [path.relative_to(pipeline_dir).as_posix() for path in files]


def load_interface(root: Path) -> dict:
    path = root / INTERFACE_REL
    if not path.is_file():
        raise FlowError(f"找不到 {INTERFACE_REL.as_posix()}（root={root}）")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def apply_override(nodes, name_index, override: dict):
    """把任务级 pipeline_override 合并进有效节点表，返回 (新节点表, 生效节点名, 缺失目标名)。"""
    patched = dict(nodes)
    applied: list = []
    missing: list = []
    if not isinstance(override, dict):
        raise FlowError("pipeline_override 不是对象")
    for name in sorted(override):
        patch = override[name]
        if not isinstance(patch, dict):
            raise FlowError(f"pipeline_override「{name}」不是对象")
        keys = name_index.get(name) or []
        if not keys:
            missing.append(name)
            continue
        for key in keys:
            record = patched[key]
            patched[key] = replace(record, data=merge_value(record.data, patch))
            applied.append(name)
    return patched, sorted(set(applied)), missing


def node_edges(record: NodeRecord) -> list:
    edges = []
    for field, kind in (("next", "next"), ("on_error", "on_error")):
        for raw in CI._string_sequence(record.data.get(field)):
            jump = raw.startswith(CI.JUMPBACK_PREFIX)
            target = raw[len(CI.JUMPBACK_PREFIX):].strip() if jump else raw.strip()
            if not target:
                continue
            edges.append(Edge(record.key, kind, raw, target, jump))
    return edges


def _bfs(entry_keys, nodes, edges_by_key, name_index) -> list:
    order: list = []
    seen: set = set()
    queue = deque(entry_keys)
    while queue:
        key = queue.popleft()
        if key in seen or key not in nodes:
            continue
        seen.add(key)
        order.append(key)
        if not nodes[key].enabled:
            continue  # 禁用节点不展开
        for edge in edges_by_key.get(key, ()):
            for target_key in name_index.get(edge.target, ()):
                if target_key not in seen:
                    queue.append(target_key)
    return order


# --------------------------------------------------------------------------- 单个任务

class TaskFlow:
    def __init__(self, task: dict, nodes, name_index, edges_by_key, applied=(), missing=(), full: bool = False):
        self.task = task
        self.nodes = nodes
        self.name_index = name_index
        self.edges_by_key = edges_by_key
        self.full = full
        self.name = str(task.get("name") or "未命名任务").strip()
        self.filename = safe_name(self.name) + ".md"
        self.entry = str(task.get("entry") or "").strip()
        self.group = _group_text(task.get("group"))
        self.override_names = sorted(task.get("pipeline_override") or {})
        self.override_applied = sorted(set(applied))
        self.override_missing = sorted(missing)
        self.entry_keys = sorted(name_index.get(self.entry, []))
        if not self.entry_keys:
            raise FlowError(f"任务「{self.name}」的 entry「{self.entry}」在 pipeline 中不存在")
        self.reachable = _bfs(self.entry_keys, nodes, edges_by_key, name_index)
        self.scope_files = sorted({nodes[key].file for key in self.reachable})
        scope = set(self.scope_files)
        self.scope_keys = sorted(
            (key for key in nodes if nodes[key].file in scope),
            key=lambda key: (nodes[key].file, nodes[key].name),
        )
        reach_set = set(self.reachable)
        self.unreachable = [key for key in self.scope_keys if key not in reach_set]
        self.drawn = list(self.reachable) + (self.unreachable if full else [])
        self.phantom_labels: dict = {}
        self.drawn_edges = self._collect_edges()
        self.findings = self._collect_findings()

    # -- 图数据 -------------------------------------------------------------

    def _collect_edges(self):
        edges = []
        drawn_set = set(self.drawn)
        for key in self.drawn:
            if not self.nodes[key].enabled:
                continue  # 禁用节点的声明出口运行时不生效
            for edge in self.edges_by_key.get(key, ()):
                targets = self.name_index.get(edge.target) or []
                if not targets:
                    phantom = "?" + edge.target
                    self.phantom_labels[phantom] = edge.target + "<br/>悬空引用（不存在）"
                    edges.append((key, edge.kind, phantom, edge.jump))
                    continue
                for target_key in targets:
                    if target_key in drawn_set:
                        edges.append((key, edge.kind, target_key, edge.jump))
                    else:
                        phantom = "~" + target_key
                        self.phantom_labels[phantom] = (
                            self.nodes[target_key].name + "<br/>范围外（未绘制）"
                        )
                        edges.append((key, edge.kind, phantom, edge.jump))
        return edges

    def _max_hit(self, key):
        value = self.nodes[key].data.get("max_hit")
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _collect_findings(self) -> dict:
        blind = []
        deadends = []
        selfloops: dict = {}
        polls = []
        dangling = []
        jump_callers: dict = {}
        for key in self.drawn:
            for edge in self.edges_by_key.get(key, ()):
                if edge.jump:
                    for target_key in self.name_index.get(edge.target, ()):
                        jump_callers.setdefault(target_key, set()).add(key)
        for key in self.drawn:
            record = self.nodes[key]
            data = record.data
            kind = CI._recognition_kind(data.get("recognition")) or "DirectHit"
            next_edges = [edge for edge in self.edges_by_key.get(key, ()) if edge.kind == "next"]
            on_error_edges = [edge for edge in self.edges_by_key.get(key, ()) if edge.kind == "on_error"]
            targets: list = []
            for edge in next_edges:
                if edge.target not in targets:
                    targets.append(edge.target)
            if kind == "DirectHit" and len(targets) >= 2:
                form = "显式" if CI._recognition_form(data) == "explicit" else "缺省"
                blind.append((key, form, targets))
            if not next_edges and not on_error_edges:
                silent = kind == "DirectHit" and action_label(data) == "DoNothing"
                callers = len(jump_callers.get(key, ()))
                deadends.append((key, silent, callers))
            for edge in list(next_edges) + list(on_error_edges):
                resolved = self.name_index.get(edge.target) or []
                if key in resolved:
                    selfloops.setdefault(key, set()).add(edge.kind)
                if not resolved:
                    dangling.append((key, edge.kind, edge.target))
            if self._max_hit(key) is not None and not on_error_edges:
                polls.append((key, self._max_hit(key)))
        return {
            "blind": blind,
            "deadends": deadends,
            "selfloops": sorted(selfloops.items()),
            "polls": polls,
            "dangling": dangling,
        }

    @property
    def node_count(self) -> int:
        return len(self.drawn)

    @property
    def edge_count(self) -> int:
        return len(self.drawn_edges)

    @property
    def unreachable_count(self) -> int:
        return len(self.unreachable)

    def counts(self, orphans) -> dict:
        return {
            "blind": len(self.findings["blind"]),
            "selfloop": len(self.findings["selfloops"]),
            "dangling": len(self.findings["dangling"]) + len(self.override_missing),
            "poll": len(self.findings["polls"]),
            "deadend": len(self.findings["deadends"]),
            "orphan": sum(1 for key in self.unreachable if self.nodes[key].name in orphans),
        }

    # -- 渲染 ---------------------------------------------------------------

    def render(self, orphans) -> str:
        node_ids = self._node_ids()
        lines = [LEVEL_LINE, "", f"# 任务流程图：{self.name}", "", "## 概览", ""]
        counts = self.counts(orphans)
        lines += ["| 项 | 值 |", "| --- | --- |"]
        lines.append(f"| 任务名 | {_cell(self.name)} |")
        lines.append(f"| entry | {code(_cell(self.entry))} |")
        lines.append(f"| group | {_cell(self.group)} |")
        lines.append(f"| 节点数 | {self.node_count} |")
        lines.append(f"| 边数 | {self.edge_count} |")
        lines.append(f"| 可达节点数 | {len(self.reachable)} |")
        lines.append(
            "| 不可达节点数 | "
            + f"{self.unreachable_count}（全仓孤儿 {counts['orphan']}"
            + f" / 其他任务可达 {self.unreachable_count - counts['orphan']}） |"
        )
        lines.append(f"| 范围文件数 | {len(self.scope_files)} |")
        lines.append(f"| 任务级 pipeline_override | {len(self.override_names)} 条 |")
        lines.append("| 选项分支 | 未合并（选项级 / case 级 override 是互斥变体） |")
        lines += [
            "",
            "> 口径：只合并 interface 任务级 " + code("pipeline_override")
            + "；选项级 / case 级 override 是互斥变体，合并会互相覆盖，故未合并 —— 本图是任务骨架，"
            "不是某一次运行的快照。",
            "> 图例：实线 = " + code("next") + "，虚线 = " + code("on_error")
            + "；边标签里的 " + code("JumpBack") + " 表示 MaaFW " + code("[JumpBack]")
            + " 回跳出口；" + code("（禁用）") + " 表示 " + code("enabled:false")
            + "，其声明出口运行时不生效（节点表仍记声明出口数）。",
            "> 文件:行号相对 " + code("assets/resource/pipeline/") + "。",
            "",
            "## 流程图",
            "",
        ]
        lines += self._render_mermaid(node_ids)
        lines += ["", "## 节点表", ""]
        lines += self._render_table()
        lines += ["", "## 可疑点", ""]
        lines += self._render_findings(orphans, counts)
        lines += ["", "## 优化建议（机器初筛）", ""]
        lines += self._render_advice()
        lines.append("")
        return "\n".join(lines)

    def _node_ids(self) -> dict:
        node_ids = {key: f"n{index}" for index, key in enumerate(self.drawn, 1)}
        for offset, phantom in enumerate(sorted(self.phantom_labels), len(self.drawn) + 1):
            node_ids[phantom] = f"n{offset}"
        return node_ids

    def _render_mermaid(self, node_ids) -> list:
        def label(text: str) -> str:
            return text.replace('"', "'").replace("<br/>", " ").replace("\n", " ").strip()

        lines = [FENCE + "mermaid", "graph TD"]
        for key in self.drawn:
            record = self.nodes[key]
            suffix = "" if record.enabled else "（禁用）"
            lines.append(
                f'    {node_ids[key]}["{label(record.name + suffix)}<br/>{label(recognition_label(record.data))}"]'
            )
        for phantom in sorted(self.phantom_labels):
            lines.append(f'    {node_ids[phantom]}["{label(self.phantom_labels[phantom])}"]')
        order = {key: index for index, key in enumerate(self.drawn)}
        phantom_rank = {phantom: index for index, phantom in enumerate(sorted(self.phantom_labels))}
        edges = sorted(
            self.drawn_edges,
            key=lambda edge: (
                order.get(edge[0], len(order)),
                KIND_ORDER.get(edge[1], 9),
                order.get(edge[2], len(order) + phantom_rank.get(edge[2], 0)),
                edge[2],
            ),
        )
        for source, kind, target, jump in edges:
            arrow = "-->" if kind == "next" else "-.->"
            if kind == "next" and not jump:
                lines.append(f"    {node_ids[source]} --> {node_ids[target]}")
                continue
            if kind == "next":
                text = "JumpBack"
            elif jump:
                text = "on_error JumpBack"
            else:
                text = "on_error"
            lines.append(f'    {node_ids[source]} {arrow}|"{text}"| {node_ids[target]}')
        lines.append(FENCE)
        return lines

    def _render_table(self) -> list:
        lines = [
            "| 节点名 | 文件:行号 | 识别 | 动作 | 出口数 | on_error | max_hit | timeout |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for key in self.drawn:
            record = self.nodes[key]
            data = record.data
            edges = self.edges_by_key.get(key, ())
            next_edges = [edge for edge in edges if edge.kind == "next"]
            on_error_edges = [edge for edge in edges if edge.kind == "on_error"]
            extra = []
            jumps = sum(1 for edge in next_edges if edge.jump)
            if jumps:
                extra.append(f"含 {jumps} JumpBack")
            if not record.enabled:
                extra.append("禁用，不生效")
            outlet = str(len(next_edges))
            if extra:
                outlet += "（" + "；".join(extra) + "）"
            on_error = "、".join(code(edge.target) for edge in on_error_edges) or "-"
            max_hit = self._max_hit(key)
            max_hit_text = str(max_hit) if max_hit is not None else "-"
            timeout = data.get("timeout")
            timeout_text = str(timeout) if timeout is not None else "-"
            lines.append(
                "| "
                + " | ".join(
                    [
                        _cell(record.name) + ("" if record.enabled else "（禁用）"),
                        code(f"{_cell(record.file)}:{record.line}"),
                        _cell(recognition_label(data)),
                        _cell(action_label(data)),
                        outlet,
                        on_error,
                        max_hit_text,
                        timeout_text,
                    ]
                )
                + " |"
            )
        return lines

    def _render_findings(self, orphans, counts) -> list:
        findings = self.findings
        lines: list = []

        lines += [f"### 1. 盲分流（{len(findings['blind'])}）", ""]
        if not findings["blind"]:
            lines.append("（无）")
        for key, form, targets in findings["blind"]:
            names = "、".join(code(target) for target in targets)
            lines.append(
                f"- {code(self.nodes[key].name)}（DirectHit {form}，{len(targets)} 个真实出口）：{names}"
            )

        lines += ["", f"### 2. 无出口（{len(findings['deadends'])}）", ""]
        if not findings["deadends"]:
            lines.append("（无）")
        for key, silent, callers in findings["deadends"]:
            record = self.nodes[key]
            if silent:
                tag = "DirectHit + DoNothing → 静默成功（不报失败）"
            else:
                tag = f"{recognition_label(record.data)} + {action_label(record.data)}"
            note = ""
            if callers:
                note = f"；另被 {callers} 个节点以 [JumpBack] 调用（可能是回跳子任务，执行完返回调用方）"
            lines.append(f"- {code(record.name)}：无 next、无 on_error；{tag}{note}")

        lines += ["", f"### 3. 自环（{len(findings['selfloops'])}）", ""]
        if not findings["selfloops"]:
            lines.append("（无）")
        for key, kinds in findings["selfloops"]:
            max_hit = self._max_hit(key)
            kinds_text = "、".join(sorted(kinds))
            if max_hit is None:
                lines.append(
                    f"- {code(self.nodes[key].name)}：{kinds_text} 指向自身；max_hit 缺失（**无上限**）"
                )
            else:
                lines.append(
                    f"- {code(self.nodes[key].name)}：{kinds_text} 指向自身；max_hit={max_hit}"
                )

        lines += ["", f"### 4. 不可达与禁用（{self.unreachable_count}）", ""]
        lines += self._render_unreachable(orphans)

        lines += ["", f"### 5. 悬空引用（{counts['dangling']}）", ""]
        if not findings["dangling"] and not self.override_missing:
            lines.append("（无）")
        for key, kind, target in findings["dangling"]:
            lines.append(
                f"- {code(self.nodes[key].name)} 的 {kind} 指向 {code(target)}（节点不存在）"
            )
        for name in self.override_missing:
            lines.append(f"- 任务级 pipeline_override 目标 {code(name)}（节点不存在）")

        lines += ["", f"### 6. 轮询无失败出口（{len(findings['polls'])}）", ""]
        if not findings["polls"]:
            lines.append("（无）")
        for key, max_hit in findings["polls"]:
            lines.append(f"- {code(self.nodes[key].name)}：max_hit={max_hit}，无 on_error")
        return lines

    def _render_unreachable(self, orphans) -> list:
        lines: list = []
        if not self.unreachable:
            return ["（无）"]
        orphan = [key for key in self.unreachable if self.nodes[key].name in orphans]
        other = [key for key in self.unreachable if self.nodes[key].name not in orphans]
        lines.append(
            f"- 合计 {self.unreachable_count} 个：全仓孤儿 {len(orphan)}、其他任务可达 {len(other)}。"
        )
        for label, group in (("全仓孤儿", orphan), ("其他任务可达", other)):
            by_file: dict = {}
            for key in group:
                by_file.setdefault(self.nodes[key].file, []).append(key)
            for file in sorted(by_file):
                names = [
                    self.nodes[key].name + ("" if self.nodes[key].enabled else "（禁用）")
                    for key in by_file[file]
                ]
                for start in range(0, len(names), CHUNK):
                    chunk = names[start:start + CHUNK]
                    rest = len(names) - start - CHUNK
                    more = f" …(+{rest})" if rest > 0 else ""
                    lines.append(
                        f"- {code(file)} {label}："
                        + "、".join(code(name) for name in chunk)
                        + more
                    )
        reachable_disabled = [key for key in self.reachable if not self.nodes[key].enabled]
        if reachable_disabled:
            names = "、".join(code(self.nodes[key].name) for key in reachable_disabled)
            lines.append(f"- 可达但禁用 {len(reachable_disabled)} 个（图中标注，出口不展开）：{names}")
        return lines

    def _render_advice(self) -> list:
        findings = self.findings
        lines: list = []
        if not (
            findings["blind"]
            or findings["deadends"]
            or findings["selfloops"]
            or findings["polls"]
            or findings["dangling"]
            or self.override_missing
        ):
            return ["（无）"]
        for key, form, targets in findings["blind"]:
            names = "、".join(code(target) for target in targets)
            lines.append(
                f"- {code(self.nodes[key].name)}：DirectHit（{form}）盲分流，{len(targets)} 个真实出口"
                f"（{names}），执行先后即优先级。"
            )
        for key, silent, callers in findings["deadends"]:
            name = self.nodes[key].name
            if silent:
                lines.append(
                    f"- {code(name)}：DirectHit + DoNothing 且无 next/on_error，"
                    "命中即静默成功（无失败信号）。"
                )
            elif callers:
                lines.append(
                    f"- {code(name)}：无 next、无 on_error，但有 {callers} 个 [JumpBack] 调用方，"
                    "成功即返回调用方（不是断流）。"
                )
            else:
                lines.append(f"- {code(name)}：无 next、无 on_error，流程在此终止且不报失败。")
        for key, kinds in findings["selfloops"]:
            name = self.nodes[key].name
            max_hit = self._max_hit(key)
            kinds_text = "、".join(sorted(kinds))
            if max_hit is None:
                lines.append(f"- {code(name)}：{kinds_text} 自环且缺 max_hit，重入次数无上限。")
            else:
                lines.append(
                    f"- {code(name)}：{kinds_text} 自环，max_hit={max_hit}，超过上限后按失败处理。"
                )
        for key, max_hit in findings["polls"]:
            lines.append(
                f"- {code(self.nodes[key].name)}：有 max_hit={max_hit} 但无 on_error，"
                "达到上限后没有失败出口。"
            )
        for key, kind, target in findings["dangling"]:
            lines.append(
                f"- {code(self.nodes[key].name)} 的 {kind} 指向不存在的 {code(target)}，该出口不会生效。"
            )
        for name in self.override_missing:
            lines.append(f"- 任务级 pipeline_override 目标 {code(name)} 不存在，该覆盖不会生效。")
        return lines


# --------------------------------------------------------------------------- 汇总与索引

def build_flows(root: Path, full: bool = False):
    nodes, name_index, _files = load_pipeline(root / PIPELINE_REL)
    interface = load_interface(root)
    tasks = interface.get("task") or []
    if not isinstance(tasks, list):
        raise FlowError("interface.json 的 task 不是数组")
    flows: list = []
    for task in tasks:
        if not isinstance(task, dict):
            raise FlowError("interface.json 的 task 条目不是对象")
        override = task.get("pipeline_override") or {}
        effective, applied, missing = apply_override(nodes, name_index, override)
        edges_by_key = {key: node_edges(record) for key, record in effective.items()}
        flow = TaskFlow(
            task, effective, name_index, edges_by_key,
            applied=applied, missing=missing, full=full,
        )
        flows.append(flow)
    all_names = set()
    reached = set()
    for flow in flows:
        all_names |= {record.name for record in flow.nodes.values()}
        reached |= {flow.nodes[key].name for key in flow.reachable}
    return flows, all_names - reached, interface


def render_index(flows, orphans, only=None) -> str:
    lines = [
        LEVEL_LINE,
        "",
        "# 任务流程图索引",
        "",
        f"共 {len(flows)} 个任务，任务定义见 " + code("assets/interface.json") + "。"
        + (f"（筛选：{code(only)}）" if only else ""),
        "",
        "## 说明",
        "",
        "- 生成：" + code("python tools/gen_task_flow.py") + "；校验："
        + code("python tools/gen_task_flow.py --check") + "。",
        "- 每个任务页由「pipeline 基准节点 + 该任务级 pipeline_override」得到有效节点表，"
        "再从 entry 做 BFS 取得可达子图。",
        "- 边 = next（实线）+ on_error（虚线）；" + code("[JumpBack]") + " 前缀在标签里保留。",
        "- 选项级 / case 级 override 是互斥变体，未合并；页面口径为任务骨架，不是单次运行快照。",
        "- 本目录是 docs 子目录，不在 " + code("check_docs_index.py")
        + "（只扫 " + code("docs/*.md") + "）的扫描范围内。",
        "",
        "## 任务一览",
        "",
        "| 任务 | 节点数 | 边数 | 不可达数 | 盲分流数 | 自环数 | 悬空数 | 文件 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    totals = {
        "node": 0, "edge": 0, "unreachable": 0, "blind": 0,
        "selfloop": 0, "dangling": 0, "deadend": 0, "poll": 0,
    }
    for flow in flows:
        counts = flow.counts(orphans)
        totals["node"] += flow.node_count
        totals["edge"] += flow.edge_count
        totals["unreachable"] += flow.unreachable_count
        totals["blind"] += counts["blind"]
        totals["selfloop"] += counts["selfloop"]
        totals["dangling"] += counts["dangling"]
        totals["deadend"] += counts["deadend"]
        totals["poll"] += counts["poll"]
        lines.append(
            "| "
            + " | ".join(
                [
                    _cell(flow.name),
                    str(flow.node_count),
                    str(flow.edge_count),
                    str(flow.unreachable_count),
                    str(counts["blind"]),
                    str(counts["selfloop"]),
                    str(counts["dangling"]),
                    f"[{flow.filename}](<{flow.filename}>)",
                ]
            )
            + " |"
        )
    lines += [
        "",
        "## 全仓合计",
        "",
        f"- 任务数：{len(flows)}",
        f"- 节点数合计：{totals['node']}（各任务求和，同一节点会在多个任务里重复计数）",
        f"- 边数合计：{totals['edge']}",
        f"- 不可达数合计：{totals['unreachable']}",
        f"- 盲分流数合计：{totals['blind']}",
        f"- 自环数合计：{totals['selfloop']}",
        f"- 悬空数合计：{totals['dangling']}",
        f"- 无出口数合计：{totals['deadend']}",
        f"- 轮询无失败出口合计：{totals['poll']}",
        "",
        "> 五类可疑点定义见各任务页「可疑点」小节；合计按任务累加，不做去重。",
        "",
    ]
    return "\n".join(lines)


def generate(root: Path, out_dir: Path, only=None, full: bool = False) -> list:
    root = Path(root)
    out_dir = Path(out_dir)
    flows, orphans, _interface = build_flows(root, full=full)
    selected = [flow for flow in flows if only is None or only in flow.name]
    if not selected:
        raise FlowError(f"--only「{only}」没有匹配到任何任务")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list = []
    for flow in selected:
        path = out_dir / flow.filename
        path.write_text(flow.render(orphans), encoding="utf-8", newline="\n")
        written.append(path)
    index_path = out_dir / INDEX_FILENAME
    index_path.write_text(render_index(selected, orphans, only=only), encoding="utf-8", newline="\n")
    written.append(index_path)
    if only is None:
        written.extend(_prune_stale_pages(out_dir, {path.name for path in written}))
    return written


MANAGED_MARKER = "> 权威级别：过程记录"


def _prune_stale_pages(out_dir: Path, kept_names: set) -> list:
    """删掉任务改名/删除后遗留的旧任务页。

    只动本工具生成的文件（首行是 MANAGED_MARKER）且不在本次生成结果里；
    --only 模式不剪枝，避免只跑一个任务时把其它任务页删掉。
    """

    removed: list = []
    for path in sorted(Path(out_dir).glob("*.md")):
        if path.name in kept_names:
            continue
        try:
            head = path.read_text(encoding="utf-8").splitlines()[:1]
        except OSError:
            continue
        if head and head[0].strip() == MANAGED_MARKER:
            path.unlink()
            removed.append(path)
    return removed


def check(root: Path, out_dir: Path, only=None, full: bool = False):
    tmp = Path(tempfile.mkdtemp(prefix="gen-task-flow-check-"))
    try:
        generate(root, tmp, only=only, full=full)
        problems: list = []
        for path in sorted(tmp.glob("*.md")):
            target = Path(out_dir) / path.name
            if not target.is_file():
                problems.append((path.name, "缺失"))
            elif target.read_bytes() != path.read_bytes():
                problems.append((path.name, "内容差异"))
        return problems
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="按任务入口生成 MaaFramework 流程图与可疑点清单（确定性输出）"
    )
    parser.add_argument("--root", default=".", help="仓库根目录（默认当前目录）")
    parser.add_argument("--only", default=None, help="只处理任务名包含该子串的任务")
    parser.add_argument("--check", action="store_true", help="重新生成到临时目录并与已提交文件逐字比对")
    parser.add_argument("--full", action="store_true", help="画全部范围节点（默认只画可达子图）")
    parser.add_argument("--out", default=None, help="输出目录（默认 <root>/docs/流程图）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    out_dir = Path(args.out).resolve() if args.out else root / "docs" / DOCS_SUBDIR
    try:
        if args.check:
            problems = check(root, out_dir, only=args.only, full=args.full)
            if problems:
                print(f"[gen_task_flow] --check 失败：{len(problems)} 个文件与生成结果不一致")
                for name, kind in problems:
                    print(f"  - {name}（{kind}）")
                return 1
            print("[gen_task_flow] --check 通过：文档与 pipeline 一致")
            return 0
        written = generate(root, out_dir, only=args.only, full=args.full)
        print(f"[gen_task_flow] 已生成 {len(written)} 个文件 → {out_dir}")
        return 0
    except FlowError as exc:
        print(f"[gen_task_flow] 失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
