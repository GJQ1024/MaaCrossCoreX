#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P-217 离线契约：每日免费礼包「价格闸恒真 → 假成功」修复。

背景（已实机取证）：2026-11-26 17:35:58 的 run 里「商店购买_每日免费礼包」报 succeeded，
但节点序列是 礼包_免费 → 礼包_价格闸(DoNothing, success) → 礼包_退出 → 礼包_任务完成，
一次都没点「购买」。maafw 日志里该 ROI 只 OCR 到 {"text":"购买","score":0.9999}，
价格闸却判命中 —— 因为 expected 是**正则**，裸 "$" 是行尾锚点，对任意文本恒真。

本文件锁定三件事（只读文件、不连模拟器、不跑引擎）：

1. 全仓 expected 里不存在「本意字面量、却写成裸 $」的条目（防回归，口径同
   assets/resource/pipeline/base/新手教程.json 的 "\\$"）；
2. 礼包段的价格判据 ROI 必须打在详情弹窗「售价」值那一行（1280×720 实测像素），
   而不是「购买」按钮区，且负向闸排在正向闸前面（fail-closed）；
3. 只有真正点过 礼包_购买 之后才可能到达 礼包_任务完成（写 FreeGift 当日记录）；
   价格闸/已领取/未确认 这几条「没买到」的出口一律改道 礼包_未完成（task_skip）。
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
BASE_DIR = PIPELINE_DIR / "base"
CLAIM_PIPELINE = BASE_DIR / "领取奖励.json"
GIFT_PIPELINE = BASE_DIR / "商店购买-每日免费礼包.json"
INTERFACE = ROOT / "assets" / "interface.json"

TASK_NAME = "商店购买_每日免费礼包"
ENTRY = "礼包_任务"
TASK_DONE = "礼包_任务完成"
INCOMPLETE = "礼包_未完成"
BUY = "礼包_购买"
PRICE_GATE = "礼包_价格闸"
FREE_GATE = "礼包_售价免费"
ALREADY = "礼包_已领取"
CONFIRMED_UNFREE = "礼包_未确认免费"
# P-229：点完「免费」先确认详情弹窗真的打开，再进两个售价闸。
DETAIL_GATE = "礼包_详情闸"
SEGMENT_SKIP = "领奖_免费礼包跳过"

# 2026-11-26 17:36 实机帧（1280×720）实测像素：售价值「免费」文字黄框
#   x 726-771、y 227-248；上方「售价」标签 192-211，分隔线 y=214，
#   下方「购买内容」标签从 y=269 起。价格判据 ROI 必须同时满足
#   「包含免费文字」与「不压到标签/购买内容」。
FRAME_PRICE_TEXT_BBOX = (726, 227, 771, 248)
LABEL_BOTTOM_Y = 212      # 售价标签 + 分隔线以下
CONTENT_TOP_Y = 268       # 购买内容标签以上
SCREEN_W, SCREEN_H = 1280, 720

# 免费礼包段里所有「不买」的出口：改道后必须落到 礼包_未完成（task_skip，不写记忆）。
NOT_BOUGHT_EXITS = (PRICE_GATE, ALREADY, CONFIRMED_UNFREE, SEGMENT_SKIP)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _pipeline_files() -> list:
    return sorted(PIPELINE_DIR.rglob("*.json"))


def _iter_expected(value, trail: str = ""):
    """递归产出 (所在路径, expected 文本) —— expected 可能嵌在 And/Or 的 param 里。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "expected":
                items = item if isinstance(item, list) else [item]
                for text in items:
                    if isinstance(text, str):
                        yield trail, text
            else:
                yield from _iter_expected(item, trail + "/" + str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _iter_expected(item, trail + "[%d]" % index)


def _all_nodes() -> dict:
    """全仓 pipeline 节点名 -> (文件, 节点体)。"""
    nodes: dict = {}
    for path in _pipeline_files():
        try:
            data = _load(path)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, body in data.items():
            if name.startswith("$") or not isinstance(body, dict):
                continue
            nodes[name] = (path, body)
    return nodes


def _gift_task() -> dict:
    for task in _load(INTERFACE).get("task") or []:
        if task.get("name") == TASK_NAME:
            return task
    raise AssertionError("interface.json 里没有 name == " + TASK_NAME + " 的 task")


def _merged_gift_graph() -> dict:
    """把本任务实际生效的图合出来：全仓节点 + 本任务 pipeline_override。"""
    merged = {name: dict(body) for name, (_, body) in _all_nodes().items()}
    for name, body in (_load(GIFT_PIPELINE) or {}).items():
        if isinstance(body, dict) and not name.startswith("$"):
            merged.setdefault(name, {}).update(body)
    for name, override in (_gift_task().get("pipeline_override") or {}).items():
        merged.setdefault(name, {}).update(override)
    return merged


def _strip_jumpback(target: object) -> str:
    text = str(target or "").strip()
    if text.startswith("[JumpBack]"):
        text = text[len("[JumpBack]"):].strip()
    return text


def _targets(node: dict) -> list:
    out = []
    for field in ("next", "on_error"):
        for target in node.get(field) or []:
            real = _strip_jumpback(target)
            if real:
                out.append(real)
    return out


def _reachable(merged: dict, start: str, blocked: frozenset = frozenset()) -> set:
    """从 start 出发能走到的节点集合；blocked 里的节点当作不存在（用于断路径）。"""
    seen: set = set()
    stack = [start]
    while stack:
        name = stack.pop()
        if name in seen or name in blocked or name not in merged:
            continue
        seen.add(name)
        stack.extend(_targets(merged[name]))
    return seen


class ExpectedRegexTests(unittest.TestCase):
    """1. 全仓 expected 不许出现「本意字面量、却写成裸 $」的条目。"""

    @staticmethod
    def _bare_dollar(patterns: list) -> list:
        bad = []
        for pat in patterns:
            scan = str(pat).replace("\\$", "")   # 先把合法转义去掉
            if "$" not in scan:
                continue
            for index, char in enumerate(scan):
                if char != "$":
                    continue
                is_tail_anchor = index == len(scan) - 1 and index > 0
                if not is_tail_anchor:
                    bad.append(str(pat))
                    break
        return bad

    def test_no_bare_dollar_anywhere(self):
        offenders = []
        for path in _pipeline_files():
            try:
                data = _load(path)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            for trail, text in _iter_expected(data):
                if self._bare_dollar([text]):
                    offenders.append(str(path.relative_to(ROOT)).replace("\\", "/") + " :: " + trail + " :: " + repr(text))
        self.assertEqual(offenders, [], "expected 里有未转义的裸 $（正则会恒真）：\n" + "\n".join(offenders))

    def test_price_gate_uses_escaped_literal(self):
        gate = _load(CLAIM_PIPELINE)[PRICE_GATE]
        expected = gate.get("expected")
        expected_list = expected if isinstance(expected, list) else [expected]
        self.assertIn("\\$", expected_list, "价格闸的 $ 必须写成转义 \\$")
        self.assertNotIn("$", expected_list, "价格闸里仍有裸 $")
        self.assertEqual(self._bare_dollar(expected_list), [])
        # 其它字面量照旧
        for literal in ("¥", "元", "充值"):
            self.assertIn(literal, expected_list)


class PriceRoiTests(unittest.TestCase):
    """2. 价格判据必须打在「售价」值那一行（帧 173608-215 实测像素）。"""

    def _roi(self, name: str) -> list:
        node = _load(CLAIM_PIPELINE)[name]
        roi = node.get("roi")
        self.assertIsInstance(roi, list, name + " 缺 roi")
        return roi

    def test_roi_covers_price_text_and_stays_in_its_band(self):
        for name in (PRICE_GATE, FREE_GATE):
            roi = self._roi(name)
            x, y, w, h = roi
            left, top, right, bottom = x, y, x + w, y + h
            tx1, ty1, tx2, ty2 = FRAME_PRICE_TEXT_BBOX
            self.assertLessEqual(left, tx1, name + " 左边界没盖住「免费」文字")
            self.assertLessEqual(top, ty1, name + " 上边界没盖住「免费」文字")
            self.assertGreaterEqual(right, tx2, name + " 右边界没盖住「免费」文字")
            self.assertGreaterEqual(bottom, ty2, name + " 下边界没盖住「免费」文字")
            self.assertGreater(top, LABEL_BOTTOM_Y - 4, name + " ROI 压到了「售价」标签")
            self.assertLess(bottom, CONTENT_TOP_Y + 4, name + " ROI 压到了「购买内容」")
            # 旧 ROI 打在「购买」按钮区（y 480-610），行内根本没有价格文本
            self.assertNotIn(y, (480,), name + " 仍在用按钮区 ROI")

    def test_negative_gate_runs_first(self):
        claim = _load(CLAIM_PIPELINE)
        free = claim["礼包_免费"]
        exports = [t for t in (_strip_jumpback(x) for x in (free.get("next") or [])) if t]
        # P-229（2026-11-26 22:09 取证）：点完「免费」2s 内详情弹窗常常没打开，此时售价
        # ROI 落在列表页上；所以「免费」之后必须先过 礼包_详情闸，由它再分给两个售价闸。
        self.assertEqual(exports, [DETAIL_GATE], "点完「免费」必须先确认详情，再进售价闸")
        self.assertEqual(_strip_jumpback((free.get("on_error") or [None])[0]), CONFIRMED_UNFREE)
        gates = [t for t in (_strip_jumpback(x) for x in (claim[DETAIL_GATE].get("next") or [])) if t]
        self.assertEqual(gates[:2], [PRICE_GATE, FREE_GATE], "负向闸必须排在正向闸前面（fail-closed）")

    def test_positive_gate_leads_to_buy(self):
        node = _load(CLAIM_PIPELINE)[FREE_GATE]
        self.assertEqual(node.get("recognition"), "OCR")
        expected = node.get("expected")
        expected_list = expected if isinstance(expected, list) else [expected]
        self.assertIn("免费", expected_list)
        self.assertEqual([_strip_jumpback(x) for x in node.get("next") or []], [BUY])
        self.assertEqual(node.get("action"), "DoNothing")


class GiftRouteTests(unittest.TestCase):
    """3. 只有真买到才记完成：改道 + 悬空引用 + ROI 边界 + 节点唯一。"""

    def test_done_needs_buy(self):
        merged = _merged_gift_graph()
        self.assertIn(BUY, merged)
        self.assertIn(TASK_DONE, merged)
        # 正例：不屏蔽任何节点时，完成节点确实可达（否则下面的断言是空的）
        self.assertIn(TASK_DONE, _reachable(merged, ENTRY))
        # 反例：屏蔽 礼包_购买 后，完成节点必须不可达 —— 等价于「所有到完成的路径都经过购买」
        without_buy = _reachable(merged, ENTRY, blocked=frozenset({BUY}))
        self.assertNotIn(TASK_DONE, without_buy, "没点购买也能走到 礼包_任务完成（假成功通道）")
        self.assertIn(INCOMPLETE, without_buy, "屏蔽购买后应落到 礼包_未完成")

    def test_buy_is_only_predecessor_of_exit(self):
        merged = _merged_gift_graph()
        pointing_to_exit = sorted(name for name, body in merged.items() if "礼包_退出" in _targets(body))
        self.assertEqual(pointing_to_exit, [BUY], "还有别的节点直接连到 礼包_退出（会绕过购买记完成）")

    def test_not_bought_exits_go_to_incomplete(self):
        merged = _merged_gift_graph()
        for name in NOT_BOUGHT_EXITS:
            self.assertIn(name, merged, "缺节点：" + name)
            self.assertEqual(
                [_strip_jumpback(x) for x in merged[name].get("next") or []],
                [INCOMPLETE],
                name + " 没改道到 礼包_未完成（会白记完成）",
            )
        # 完成节点自身只能是 task_memory_complete(FreeGift)
        done = merged[TASK_DONE]
        self.assertEqual(done.get("custom_action"), "task_memory_complete")
        self.assertEqual((done.get("custom_action_param") or {}).get("task"), "FreeGift")

    def test_no_dangling_references_in_gift_chain(self):
        merged = _merged_gift_graph()
        missing = []
        for name in sorted(_reachable(merged, ENTRY)):
            for target in _targets(merged[name]):
                if target not in merged:
                    missing.append(name + " -> " + target)
        self.assertEqual(missing, [], "链路指向了不存在的节点：\n" + "\n".join(missing))

    def test_all_chain_rois_inside_screen(self):
        merged = _merged_gift_graph()
        bad = []
        for name in sorted(_reachable(merged, ENTRY)):
            roi = merged[name].get("roi")
            if not isinstance(roi, list):
                continue
            if len(roi) != 4 or not all(isinstance(v, int) for v in roi):
                bad.append(name + " roi 形状异常: " + repr(roi))
                continue
            x, y, w, h = roi
            if w <= 0 or h <= 0:
                bad.append(name + " roi 零/负面积: " + repr(roi))
            elif x < 0 or y < 0 or x + w > SCREEN_W or y + h > SCREEN_H:
                bad.append(name + " roi 越界: " + repr(roi))
        self.assertEqual(bad, [], "\n".join(bad))

    def test_node_names_are_unique(self):
        seen: dict = {}
        dups = []
        for path in _pipeline_files():
            try:
                data = _load(path)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            for name, body in data.items():
                if name.startswith("$") or not isinstance(body, dict):
                    continue
                relative = str(path.relative_to(ROOT)).replace("\\", "/")
                if name in seen:
                    dups.append(name + " @" + seen[name] + " / " + relative)
                else:
                    seen[name] = relative
        self.assertEqual(dups, [], "节点名重复（override 会互相污染）：\n" + "\n".join(dups))

    def test_interface_override_set_is_exact(self):
        override = _gift_task().get("pipeline_override") or {}
        self.assertEqual(
            sorted(override),
            sorted([PRICE_GATE, BUY.replace(BUY, "礼包_退出"), ALREADY, CONFIRMED_UNFREE, SEGMENT_SKIP]),
            "改道集合变了：礼包_退出→任务完成，其余三条没买到的出口→未完成",
        )


if __name__ == "__main__":
    unittest.main()
