#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P-229 离线契约：每日免费礼包「没领到却判成已领取」。

背景（2026-11-26 22:09:23 运行 .tmp/verify-p218/cases/daily-gift/20261126-220923/）：
节点链 礼包_每日免费 → 礼包_已领取 → 礼包_未完成。礼包_已领取 当时是
TemplateMatch StartUp/NoForFree.png（55×40 的「灰底一根白横条」），ROI
[200,620,200,100] 在列表页底部命中一条通用装饰白条 ⇒ 没读到任何「已领取」内容
就跳过了免费档。本文件只读 pipeline JSON + 两帧离线录制的 OCR 词框，不连设备、
不跑引擎。

锁定的六件事：

1. 礼包_已领取 不许再靠模板匹配：必须是 OCR 内容判据（首卡售价行的付费货币
   ￥/¥），动作 DoNothing；
2. 列表页上「免费」还在（免费档未领）时判未领取、走领取链，绝不许同时命中
   礼包_已领取；
3. 2026-11-26 22:09:57 那帧（列表页、首卡 ￥6、没有免费按钮）判「今日已领」，
   只跳过、绝不产生购买动作；
4. 礼包_免费 点完必须先过详情确认闸（售价/购买内容），详情没打开只重试一次，
   仍不开→礼包_未确认免费，全程不点购买；
5. 所有「没买」出口仍汇合到 礼包_未确认免费（独立任务 override 到
   礼包_未完成），不存在「没领也写完成」的路径；
6. 节点名/引用无悬空，next/on_error 指向的节点都存在。

OCR 词框来自 tools/ocr_screenshot.py 对这两帧的离线识别（P-229 探针
.tmp/p229/dump_tokens.py，MaaFramework OCR，1280×720 基准），只是把「识别结果」
搬进测试，测试本身不启动引擎：

* LIST_NO_FREE   = .tmp/verify-p218/cases/daily-gift/20261126-220923/film/0006_220957.png
* LIST_WITH_FREE = .tmp/gift/full.png（免费档未领、详情弹窗已打开）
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
SEGMENT = "领奖_免费礼包段"
FREE_CLICK = "礼包_免费"
DETAIL_GATE = "礼包_详情闸"
RETRY_CLICK = "礼包_免费重试"
RETRY_DETAIL = "礼包_详情闸重试"
PRICE_GATE = "礼包_价格闸"
FREE_GATE = "礼包_售价免费"
BUY = "礼包_购买"
EXIT = "礼包_退出"
ALREADY = "礼包_已领取"
UNCONFIRMED = "礼包_未确认免费"
SEGMENT_SKIP = "领奖_免费礼包跳过"
INCOMPLETE = "礼包_未完成"
DONE = "礼包_任务完成"
CLEANUP = "通用_回主界面并结束"

SCREEN_W, SCREEN_H = 1280, 720
DETAIL_ROI = [700, 175, 300, 140]

# 两帧的离线 OCR 词框（text + 1280×720 基准 box=[x,y,w,h]），只保留判决要用的词。
LIST_NO_FREE = [
    {"text": "全部礼包", "box": [305, 116, 88, 28]},
    {"text": "新手礼包", "box": [309, 514, 77, 24]},
    {"text": "剩余1", "box": [308, 487, 73, 22]},
    {"text": "￥6", "box": [329, 596, 40, 27]},
    {"text": "60", "box": [529, 598, 49, 25]},
    {"text": "￥10", "box": [737, 596, 47, 27]},
    {"text": "￥30", "box": [937, 595, 56, 29]},
    {"text": "￥98", "box": [1144, 598, 53, 25]},
]
LIST_WITH_FREE = [
    {"text": "全部礼包", "box": [305, 116, 88, 28]},
    {"text": "售价", "box": [717, 189, 45, 26]},
    {"text": "免费", "box": [721, 223, 55, 29]},
    {"text": "购买内容", "box": [716, 264, 90, 31]},
    {"text": "购买", "box": [852, 522, 56, 29]},
    {"text": "免费", "box": [321, 594, 55, 30]},
    {"text": "￥6", "box": [534, 596, 40, 28]},
    {"text": "60", "box": [733, 595, 52, 31]},
    {"text": "￥10", "box": [937, 592, 53, 34]},
    {"text": "￥30", "box": [1142, 596, 56, 30]},
]


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _claim() -> dict:
    return _load(CLAIM_PIPELINE)


def _gift_task() -> dict:
    for task in _load(INTERFACE).get("task") or []:
        if task.get("name") == TASK_NAME:
            return task
    raise AssertionError("interface.json 里没有 name == " + TASK_NAME + " 的 task")


def _all_nodes() -> dict:
    nodes: dict = {}
    for path in sorted(PIPELINE_DIR.rglob("*.json")):
        try:
            data = _load(path)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, body in data.items():
            if name.startswith("$") or not isinstance(body, dict):
                continue
            nodes[name] = body
    return nodes


def _merged_graph() -> dict:
    """独立任务实际生效的图：全仓节点 + 礼包文件 + 任务级 pipeline_override。"""
    merged = {name: dict(body) for name, body in _all_nodes().items()}
    for name, body in (_load(GIFT_PIPELINE) or {}).items():
        if isinstance(body, dict) and not name.startswith("$"):
            merged.setdefault(name, {}).update(body)
    for name, override in (_gift_task().get("pipeline_override") or {}).items():
        merged.setdefault(name, {}).update(override)
    return merged


def _strip_jumpback(target: object) -> str:
    text = str(target or "").strip()
    prefix = "[JumpBack]"
    if text.startswith(prefix):
        text = text[len(prefix):].strip()
    return text


def _real_next(node: dict) -> list:
    return [t for t in (_strip_jumpback(x) for x in (node.get("next") or [])) if t]


def _real_error(node: dict) -> list:
    return [t for t in (_strip_jumpback(x) for x in (node.get("on_error") or [])) if t]


def _targets(node: dict) -> list:
    return _real_next(node) + _real_error(node)


def _reachable(merged: dict, start: str, blocked: frozenset = frozenset()) -> set:
    seen: set = set()
    stack = [start]
    while stack:
        name = stack.pop()
        if name in seen or name in blocked or name not in merged:
            continue
        seen.add(name)
        stack.extend(_targets(merged[name]))
    return seen


def _expected_list(node: dict) -> list:
    expected = node.get("expected")
    if expected is None:
        return []
    return list(expected) if isinstance(expected, list) else [expected]


def _box_hits(roi: list, box: list) -> bool:
    """OCR 词框与 ROI 有重叠即算该词落在 ROI 内（MaaFramework 的过滤口径）。"""
    x, y, w, h = roi
    bx, by, bw, bh = box
    return not (bx >= x + w or bx + bw <= x or by >= y + h or by + bh <= y)


def _matches(text: str, patterns: list) -> bool:
    for pattern in patterns:
        try:
            if re.search(pattern, text):
                return True
        except re.error:
            if pattern in text:
                return True
    return False


def _ocr_hit(node: dict, tokens: list):
    """离线复现一个 OCR 节点的判定：返回命中的词框，未命中返回 None。"""
    if node.get("recognition") != "OCR":
        return None
    roi = node.get("roi")
    if not isinstance(roi, list) or len(roi) != 4:
        raise AssertionError("OCR 节点缺 roi：" + repr(node))
    patterns = _expected_list(node)
    if not patterns:
        raise AssertionError("OCR 节点缺 expected（裸 OCR 会乱命中）：" + repr(node))
    for token in tokens:
        if not _box_hits(roi, token["box"]):
            continue
        if _matches(token["text"], patterns):
            return token
    return None


class AlreadyClaimedIsContentBasedTests(unittest.TestCase):
    """1. 礼包_已领取 必须是内容判据，不许只靠模板命中。"""

    def test_already_claimed_uses_ocr_content_not_template(self):
        node = _claim()[ALREADY]
        self.assertEqual(node.get("recognition"), "OCR", "礼包_已领取 又退回模板匹配了")
        self.assertNotIn("template", node)
        # next_doc/focus 是给人看的说明（会提到被取代的旧实现），判据字段里不许再有模板匹配。
        judged = {k: v for k, v in node.items() if k not in ("next_doc", "focus", "doc")}
        self.assertNotIn("TemplateMatch", json.dumps(judged, ensure_ascii=False), "礼包_已领取 的判据里还留着模板匹配")
        expected = _expected_list(node)
        self.assertTrue(expected, "礼包_已领取 缺 expected（裸 OCR 会乱命中）")
        self.assertTrue(
            any(symbol in expected for symbol in ("￥", "¥")),
            "礼包_已领取 必须以首卡售价行的付费货币为判据，实际：" + repr(expected),
        )
        self.assertEqual(node.get("action"), "DoNothing", "已领取判定里不许出现点击动作")
        roi = node.get("roi")
        self.assertIsInstance(roi, list, "礼包_已领取 缺 roi")
        for box in ([321, 594, 55, 30], [329, 596, 40, 27]):
            self.assertTrue(_box_hits(roi, box), "ROI 没盖住首卡售价文字：" + repr(roi))
        x, y, w, h = roi
        self.assertLessEqual(x + w, SCREEN_W)
        self.assertLessEqual(y + h, SCREEN_H)


class MisjudgedFrameTests(unittest.TestCase):
    """2/3. 两帧复现：列表还在（未领）判未领取；首卡 ￥6 判已领取且不买。"""

    def test_free_card_visible_is_unclaimed_and_not_already_claimed(self):
        tokens = LIST_WITH_FREE
        claim = _claim()
        self.assertIsNotNone(
            _ocr_hit(claim[FREE_CLICK], tokens),
            "免费档在列表上却没认出「免费」按钮，会漏领",
        )
        self.assertIsNone(
            _ocr_hit(claim[ALREADY], tokens),
            "首卡售价是「免费」却被判成已领取（P-229 误判复现）",
        )
        merged = _merged_graph()
        self.assertNotIn(BUY, _reachable(merged, ALREADY))

    def test_frame_220957_is_claimed_and_skips_without_any_purchase(self):
        tokens = LIST_NO_FREE
        claim = _claim()
        self.assertIsNone(
            _ocr_hit(claim[FREE_CLICK], tokens),
            "这帧没有「免费」按钮，礼包_免费 却命中了（会在列表页上乱点）",
        )
        self.assertIsNotNone(
            _ocr_hit(claim[ALREADY], tokens),
            "首卡售价行明明是 ￥6，礼包_已领取 却没认出来（会去点购买）",
        )
        self.assertEqual(claim[ALREADY].get("action"), "DoNothing")
        merged = _merged_graph()
        override = _gift_task().get("pipeline_override") or {}
        self.assertEqual(override.get(ALREADY), {"next": [INCOMPLETE]})
        self.assertNotIn(BUY, _reachable(merged, ALREADY), "已领取分支还能走到购买")
        self.assertIn(INCOMPLETE, _reachable(merged, ALREADY))
        self.assertIsNone(_ocr_hit(claim[ALREADY], LIST_WITH_FREE))


class DetailConfirmationTests(unittest.TestCase):
    """4. 点「免费」后必须先确认详情打开；未开只重试一次，不点购买。"""

    def test_detail_gate_sits_between_click_and_price_gates(self):
        claim = _claim()
        self.assertEqual(_real_next(claim[FREE_CLICK]), [DETAIL_GATE], "点完「免费」没有详情确认闸")
        gate = claim[DETAIL_GATE]
        self.assertEqual(gate.get("recognition"), "OCR")
        gate_expected = _expected_list(gate)
        self.assertIn("售价", gate_expected)
        self.assertIn("购买内容", gate_expected)
        self.assertEqual(gate.get("action"), "DoNothing", "详情确认闸不许点击")
        self.assertEqual(_real_error(gate), [RETRY_CLICK], "详情没开时没有重试一次")
        self.assertEqual(_real_next(gate), [PRICE_GATE, FREE_GATE], "详情确认后才允许进价格闸")
        self.assertEqual(_real_next(claim[RETRY_CLICK]), [RETRY_DETAIL])
        retry = claim[RETRY_DETAIL]
        self.assertEqual(retry.get("recognition"), "OCR")
        self.assertIn("售价", _expected_list(retry))
        self.assertEqual(retry.get("action"), "DoNothing")
        self.assertEqual(_real_next(retry), [PRICE_GATE, FREE_GATE])
        self.assertEqual(_real_error(retry), [UNCONFIRMED], "重试后还不开必须 fail-closed")
        for name in (DETAIL_GATE, RETRY_DETAIL):
            roi = claim[name]["roi"]
            self.assertEqual(roi, DETAIL_ROI, name + " 的详情 ROI 变了")
            x, y, w, h = roi
            self.assertLessEqual(x + w, SCREEN_W)
            self.assertLessEqual(y + h, SCREEN_H)

    def test_no_popup_means_no_purchase_but_popup_unlocks_price_gate(self):
        claim = _claim()
        self.assertIsNone(_ocr_hit(claim[DETAIL_GATE], LIST_NO_FREE), "列表页被判成详情已打开")
        self.assertIsNotNone(_ocr_hit(claim[DETAIL_GATE], LIST_WITH_FREE))
        self.assertIsNotNone(_ocr_hit(claim[RETRY_DETAIL], LIST_WITH_FREE))
        merged = _merged_graph()
        self.assertNotIn(
            BUY,
            _reachable(merged, RETRY_DETAIL, blocked=frozenset({PRICE_GATE, FREE_GATE})),
            "详情没开也能绕过价格闸走到购买",
        )
        self.assertIn("￥", _expected_list(claim[PRICE_GATE]))


class NotBoughtFunnelsTests(unittest.TestCase):
    """5. 所有「没买」出口汇合到 礼包_未确认免费 → 独立任务 礼包_未完成。"""

    def test_all_not_bought_exits_reroute_to_incomplete(self):
        override = _gift_task().get("pipeline_override") or {}
        self.assertEqual(
            sorted(override),
            sorted([EXIT, PRICE_GATE, ALREADY, UNCONFIRMED, SEGMENT_SKIP]),
            "没买到的出口集合变了（多/少了改道）",
        )
        self.assertEqual(override[EXIT], {"next": [DONE]})
        for name in (PRICE_GATE, ALREADY, UNCONFIRMED, SEGMENT_SKIP):
            self.assertEqual(override[name], {"next": [INCOMPLETE]}, name + " 没落到 礼包_未完成")

    def test_done_still_requires_a_real_purchase(self):
        merged = _merged_graph()
        self.assertIn(DONE, _reachable(merged, ENTRY))
        without_buy = _reachable(merged, ENTRY, blocked=frozenset({BUY}))
        self.assertNotIn(DONE, without_buy, "没点购买也能写完成（假成功）")
        self.assertIn(INCOMPLETE, without_buy, "没买时应落到 礼包_未完成")
        done = merged[DONE]
        self.assertEqual(done.get("custom_action"), "task_memory_complete")
        self.assertEqual((done.get("custom_action_param") or {}).get("task"), "FreeGift")
        pointing_to_exit = sorted(name for name, body in merged.items() if EXIT in _targets(body))
        self.assertEqual(pointing_to_exit, [BUY], "还有别的节点直连 礼包_退出（会绕过购买记完成）")

    def test_not_bought_nodes_never_click(self):
        claim = _claim()
        for name in (ALREADY, PRICE_GATE, FREE_GATE, UNCONFIRMED, DETAIL_GATE, RETRY_DETAIL):
            self.assertIn(claim[name].get("action") or "", {"DoNothing", "Custom"}, name + " 出现点击动作")
        self.assertEqual(claim[UNCONFIRMED].get("custom_action"), "task_skip")


class TopologyTests(unittest.TestCase):
    """6. 引用无悬空、新节点可达、节点名唯一。"""

    def test_no_dangling_references_from_both_entries(self):
        merged = _merged_graph()
        self.assertIn(SEGMENT, merged)
        for start in (SEGMENT, ENTRY):
            missing = []
            for name in sorted(_reachable(merged, start)):
                for target in _targets(merged[name]):
                    if target not in merged:
                        missing.append(name + " -> " + target)
            self.assertEqual(missing, [], "链路指向了不存在的节点：\n" + "\n".join(missing))

    def test_new_nodes_are_reachable_and_names_unique(self):
        merged = _merged_graph()
        reached = _reachable(merged, SEGMENT) | _reachable(merged, ENTRY)
        for name in (DETAIL_GATE, RETRY_CLICK, RETRY_DETAIL, ALREADY, UNCONFIRMED, PRICE_GATE, FREE_GATE):
            self.assertIn(name, reached, "新链路走不到：" + name)
        self.assertIn(CLEANUP, reached)
        seen: dict = {}
        dups: list = []
        for path in sorted(PIPELINE_DIR.rglob("*.json")):
            try:
                data = _load(path)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            for name, body in data.items():
                if name.startswith("$") or not isinstance(body, dict):
                    continue
                if name in seen:
                    dups.append(name + " @ " + seen[name] + " / " + str(path))
                else:
                    seen[name] = str(path)
        self.assertEqual(dups, [], "节点名重复（override 会互相污染）：\n" + "\n".join(dups))
        # 领取奖励.json 不许碰本任务的 FreeGift 记忆键（next_doc 里的说明文字不算）。
        leaked = []
        for name, body in _claim().items():
            if not isinstance(body, dict):
                continue
            for key, value in body.items():
                if key in ("next_doc", "focus", "doc"):
                    continue
                if "FreeGift" in json.dumps(value, ensure_ascii=False):
                    leaked.append(name + "." + key)
        self.assertEqual(leaked, [], "领取奖励.json 里出现了 FreeGift 记忆键")


if __name__ == "__main__":
    unittest.main()
