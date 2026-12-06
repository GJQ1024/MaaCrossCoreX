# -*- coding: utf-8 -*-
"""P-176 / P-194 回归：订单任务不许在自己的订单库上空转，且必须真的走到好友交付。

2026-11-25 11:38 实机：点「开始任务」跑「订单」，40 分钟不结束也不报错。
maafw 日志里是一条死循环：

    订单_交付入口 (DirectHit)
      → next[0] = [JumpBack]导航到_自己的订单库
      → 导航识别_自己的订单库 命中（我们本来就在订单库）
      → Succeeded，JumpBack 回到调用者 next 列表**开头**
      → 又是 订单_交付入口 的 next[0] …
      ⇒ 订单_交付就绪 永远不会被评估，任务静默假死。

次生问题：订单_交付就绪 的 next 指向 基建_交易（基地总览页点「原料交易所」
图标 Infr_Deal.png 才进订单库）。已经站在订单库里当然认不到那个图标，
等于把到手的页面再绕回基地；紧接着失败又会经 on_error 收尾。

本测试锁定：
  1) 订单_交付入口 必须先认页面（识别在前），[JumpBack] 导航只作未到页的兜底；
  2) 订单_交付就绪 直接进 基建_自己交付，不再经 基地总览页；
  3) 从 订单_任务 出发，自己的交付 → 订单下滑 → 拜访好友 → 好友列表 →
     他人交付 → 下一位好友 → 拜访好友结束 → 订单_收尾 整条链可达；
  4) 已废弃的 base_order_atomic / base_order_state 不许「未注册却被 pipeline 引用」，
     要么注册回去，要么保持无人引用，不能留一半。
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = ROOT / "assets/resource/pipeline"
ORDER_FILE = PIPELINE_DIR / "base/订单.json"
ORDER_ENTRY = "订单_任务"
JUMPBACK = "[JumpBack]"


def _edges(node: dict):
    """(next 目标, on_error 目标)，保留 [JumpBack] 标记，支持嵌套列表写法。"""
    out = []
    for field in ("next", "on_error"):
        raw = node.get(field)
        if not isinstance(raw, list):
            continue
        stack = list(raw)
        while stack:
            item = stack.pop(0)
            if isinstance(item, list):
                stack = list(item) + stack
                continue
            if isinstance(item, str) and item.strip():
                out.append((field, item.strip()))
    return out


def _recognition(node: dict):
    """归一化两种写法：{"recognition": {"type","param"}} 与 "recognition": "OCR" + 平铺参数。"""
    rec = node.get("recognition")
    if isinstance(rec, dict):
        kind = rec.get("type")
        param = rec.get("param") or {}
        return kind, param
    if isinstance(rec, str):
        param = {}
        for key in ("expected", "roi", "threshold", "template"):
            if key in node:
                param[key] = node[key]
        return rec, param
    return None, {}


def _load_nodes(pipeline_dir: Path, override_file: Path | None):
    """读整个 pipeline 目录；override_file 非空时用它替换同名文件的节点。"""
    nodes: dict = {}
    for path in sorted(pipeline_dir.rglob("*.json")):
        if override_file is not None and path.resolve() == ORDER_FILE.resolve():
            continue
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        for name, node in data.items():
            if name.startswith("$") or not isinstance(node, dict):
                continue
            nodes[name] = node
    if override_file is not None:
        data = json.loads(override_file.read_text(encoding="utf-8-sig"))
        for name, node in data.items():
            if name.startswith("$") or not isinstance(node, dict):
                continue
            nodes[name] = node
    return nodes


class OrderDeliveryWiringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = os.environ.get("ORDER_PIPELINE_SRC")
        override = Path(src) if src else None
        cls.nodes = _load_nodes(PIPELINE_DIR, override)

    # ---- 1) 死循环本身 ----------------------------------------------------
    def test_entry_recognises_before_navigating(self):
        order = self.nodes["订单_交付入口"]["next"]
        self.assertEqual(order[0], "订单_交付就绪",
                         "订单_交付入口 必须先认页面；[JumpBack] 导航放首位会自锁（P-194）")
        self.assertEqual(order[-1], JUMPBACK + "导航到_自己的订单库",
                         "导航只作「还没到订单库」的兜底，必须排在最后")
        for name, node in self.nodes.items():
            nxt = node.get("next")
            if not isinstance(nxt, list) or not nxt:
                continue
            head = nxt[0] if isinstance(nxt[0], str) else ""
            if not head.startswith(JUMPBACK):
                continue
            target = head[len(JUMPBACK):].strip()
            self.assertFalse(
                target.startswith("导航到_") or target.startswith("导航边_"),
                "节点 %s 把幂等导航放在 next 首项，JumpBack 之后会永远先命中它：%s" % (name, nxt),
            )

    # ---- 2) 交付就绪 → 自己交付链（不再经基地总览页） ---------------------
    def test_delivery_ready_enters_own_chain(self):
        self.assertEqual(
            self.nodes["订单_交付就绪"]["next"], ["基建_自己交付"],
            "交付就绪 之后必须直接进 基建_自己交付；经由 基建_交易 会去认基地页图标",
        )
        self.assertNotIn(
            "基建_交易", self.nodes["订单_交付就绪"]["next"],
            "基建_交易 是基地总览页进订单库的入口，订单库里认不到",
        )

    # ---- 2b) 只能认「自己的」订单库，好友页不算 ---------------------------
    def test_own_library_marker_distinguishes_friend_page(self):
        own = _recognition(self.nodes["订单_交付就绪"])
        nav = _recognition(self.nodes["导航识别_自己的订单库"])
        for label, (kind, param) in (("订单_交付就绪", own), ("导航识别_自己的订单库", nav)):
            self.assertEqual(kind, "OCR", label)
            self.assertEqual(
                param["expected"], ["好友交付记录"],
                "%s 只能认「好友交付记录」：好友的订单库左栏是「点赞」，"
                "把「制作素材」放进 expected 会把好友页认成自己的（P-176）" % label,
            )
            roi = param["roi"]
            self.assertGreaterEqual(
                roi[1] + roi[3], 560,
                "%s 的 roi 底边必须盖住「好友交付记录」（实拍框 y=522..542），"
                "旧值 y 只到 520 会漏读" % label,
            )

    # ---- 3) 好友交付链可达 ------------------------------------------------
    def _reachable(self, entry):
        seen, queue = set(), deque([entry])
        while queue:
            name = queue.popleft()
            if name in seen or name not in self.nodes:
                continue
            seen.add(name)
            node = self.nodes[name]
            if node.get("enabled") is False:
                continue
            for _field, raw in _edges(node):
                target = raw[len(JUMPBACK):].strip() if raw.startswith(JUMPBACK) else raw
                if target not in seen:
                    queue.append(target)
        return seen

    def test_friend_chain_reachable_from_order_task(self):
        reach = self._reachable(ORDER_ENTRY)
        for name in (
            "订单_交付就绪",
            "基建_自己交付",
            "基建_订单下滑",
            "基建_拜访好友",
            "基建_拜访好友1",
            "基建_他人交付",
            "基建_拜访下一位好友",
            "基建_拜访好友结束",
            "订单_收尾",
        ):
            self.assertIn(name, reach, "从 %s 出发应能到达 %s" % (ORDER_ENTRY, name))

    def test_friend_chain_closes_back_to_order_finish(self):
        self.assertEqual(self.nodes["基建_拜访好友结束"]["next"], ["订单_收尾"])
        tail = self.nodes["订单_收尾"]
        self.assertEqual(tail["next"], ["订单_后置_拉黑订单群好友"])
        self.assertEqual(tail.get("on_error"), ["订单_完成"])

    # ---- 4) 废弃实现不许混进活链路 ---------------------------------------
    def test_legacy_base_order_stack_stays_out_of_the_live_flow(self):
        # 2026-09-04 e5fd07f 引入的 base_order_atomic/base_order_state 与
        # assets/resource/pipeline/base/基建-订单库.json 是一整套已废弃实现，
        # agent/main.py 已不注册这两个 custom。这里只锁定「它们不参与订单任务」，
        # 文件本身的清理单独立项（P-195），避免一测一改把范围放大。
        main_py = (ROOT / "agent/main.py").read_text(encoding="utf-8")
        registered = "_base_order" in main_py
        reach = self._reachable(ORDER_ENTRY)
        offenders = [
            name for name in reach
            if any(word in json.dumps(self.nodes[name], ensure_ascii=False)
                   for word in ("base_order_atomic", "base_order_state"))
        ]
        if offenders:
            self.assertTrue(
                registered,
                "订单任务可达节点仍在引用 base_order_atomic/base_order_state（%s），"
                "但 agent/main.py 已不注册这两个 custom" % ", ".join(sorted(offenders)[:5]),
            )
        self.assertNotIn(
            "BaseOrderTask", reach,
            "废弃的 基建-订单库.json 不该被订单任务带进可达子图",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
