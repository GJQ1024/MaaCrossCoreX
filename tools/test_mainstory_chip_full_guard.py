# -*- coding: utf-8 -*-
"""P-037 离线回归：主线刷取扫荡路径不许「任一命中就盲点确定」。

背景（docs/问题登记.md P-037，2026-11-26 离线修复）：主线刷取.json 旧节点
主线刷取_意外_芯片仓满 用 OCR expected ["芯片仓库已达上限","芯片仓库","超过容量"]
+ threshold 0.2 + 盲点 (638,447) 处理「芯片仓库已达上限…」的通知弹窗（确定＝非破坏）。
但扫荡路径没有任何人工闸：一旦屏幕上出现「芯片仓已满，是否进行清理？」
（取消 / 确定，确定＝删除芯片），低阈值 OCR 可能命中，盲点 (638,447) 又正好落在
「确定」一侧，就会销毁玩家芯片。

本轮把它拆成两半，红黑分明：
1. 通知节点只认「芯片仓库已达上限」整句（^ 锚定、threshold >= 0.6），并且必须
   同时认到「确定」按钮（And + box_index 指向按钮），点的是识别框中心，不再有
   绝对坐标 target；
2. 危险节点只认「芯片仓已满 / 是否进行清理」，命中后**只点取消**（OCR ^取消$ +
   点识别框中心），随后留帧 + task_fail，绝不出现「确定」这两个字的点击路径。

本文件钉住（改 pipeline 后红了 = 有人把这两种弹窗又合回一个盲点节点）：
1. 通知节点：And 结构、文案 children threshold >= 0.6、expected 不含危险文案、
   box_index 指向「确定」child、无绝对 target；
2. 危险节点：只识别不点击（action != Click，无 target），threshold >= 0.6，
   expected 同时含「芯片仓已满」「是否进行清理」；
3. 危险链：危险节点 -> 点取消 -> 留帧 -> 失败；点取消节点只认 ^取消$，next 与
   on_error 都指向留帧（取消没认到也必须停，不许带着弹窗继续扫荡）；
4. 失败节点：task_fail、reason 与 问题登记 口径一致且全文件唯一、
   cleanup_entry 指回归入口（存在）、next/on_error 为空（否则 error_handling 清零判成功）；
5. 全文件不存在「threshold <= 0.3 且点击落点仍压在 (638,447) 附近」的节点；
6. 新节点名全仓唯一；主线刷取.json 内 next/on_error 无悬空引用；旧节点名不得残留。
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "assets" / "resource" / "pipeline" / "base"
PIPELINE = PIPELINE_DIR / "主线刷取.json"

# 旧节点名：低阈值盲点确定的那个，必须彻底消失（防有人改回去）。
OLD_NODE = "主线刷取_意外_芯片仓满"

NODE_NOTICE = "主线刷取_意外_芯片仓满通知"
NODE_DANGER = "主线刷取_意外_芯片仓已满清理"
NODE_CANCEL = "主线刷取_意外_芯片仓已满清理_点取消"
NODE_SHOT = "主线刷取_意外_芯片仓已满清理_留帧"
NODE_FAIL = "主线刷取_意外_芯片仓已满清理_失败"

PARENT_SWEEP = "主线刷取_扫荡中"
PARENT_SETTLE = "主线刷取_扫荡结算检查"

FAIL_REASON = (
    "主线刷取：扫荡遇到芯片仓已满清理弹窗，已取消并终止（不自动删芯片）"
)

CONFIRM_ROI = [320, 280, 640, 220]
NOTICE_COPY_ROI = [280, 290, 720, 60]

# 旧盲点：确定按钮一侧。修复后这个坐标不该再出现在任何低阈值点击节点里。
CHIP_OK_POINT = (638, 447)
CHIP_OK_RADIUS = 40

DANGER_WORDS = ("是否进行清理", "芯片仓已满")
OK_WORDS = ("确定", "确认")


def load(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def iter_ocr_leaves(node, nodes, depth=0):
    """展开 And/Or 的 children（inline dict 与字符串引用）里的 OCR 识别块。"""
    if depth > 3:
        return
    recognition = node.get("recognition")
    if recognition in ("And", "Or"):
        children = node.get("all_of") if recognition == "And" else node.get("any_of")
        for child in children or []:
            if isinstance(child, dict):
                if child.get("recognition") == "OCR":
                    yield child
                else:
                    yield from iter_ocr_leaves(child, nodes, depth + 1)
            elif isinstance(child, str) and child in nodes:
                yield from iter_ocr_leaves(nodes[child], nodes, depth + 1)
        return
    if recognition == "OCR":
        yield node


def click_point(node):
    """点击落点中心：有 target 用 target，没有就用 roi 中心。"""
    if "target" in node:
        target = node["target"]
        if isinstance(target, (list, tuple)) and len(target) >= 4:
            return (target[0] + target[2] // 2, target[1] + target[3] // 2)
    roi = node.get("roi")
    if isinstance(roi, (list, tuple)) and len(roi) >= 4:
        return (roi[0] + roi[2] // 2, roi[1] + roi[3] // 2)
    return None


class MainstoryChipFullGuardTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.nodes = load(PIPELINE)

    def _all_pipeline_names(self):
        names = {}
        for path in sorted(PIPELINE_DIR.glob("*.json")):
            for name in load(path):
                if name.startswith("$__mpe"):
                    continue
                names.setdefault(name, []).append(path.name)
        return names

    # 1. 通知节点：整句锚定 + 高阈值 + 必须同时认到「确定」，点识别框中心。
    def test_notice_node_is_anchored_and_clicks_recognized_ok(self):
        self.assertIn(NODE_NOTICE, self.nodes, "通知弹窗节点被删了或改名了")
        node = self.nodes[NODE_NOTICE]
        self.assertEqual(node.get("recognition"), "And", "通知节点必须是 And（文案 + 确定同时在场）")
        self.assertEqual(node.get("action"), "Click")
        self.assertNotIn("target", node, "通知节点不许再写绝对坐标，改点识别到的「确定」")
        self.assertEqual(node.get("post_delay"), 1200)

        children = node.get("all_of") or []
        copy_leaves = []
        ok_leaves = []
        for index, leaf in enumerate(children):
            self.assertIsInstance(leaf, dict, "通知节点的 children 必须 inline 展开，便于本测试核对阈值")
            self.assertEqual(leaf.get("recognition"), "OCR")
            self.assertGreaterEqual(
                float(leaf.get("threshold", 0)), 0.6,
                "通知节点 OCR 阈值必须 >= 0.6（P-037 的核心：不许低阈值蒙中）",
            )
            expected = " ".join(leaf.get("expected") or [])
            for word in DANGER_WORDS:
                self.assertNotIn(word, expected, "通知节点不许认危险文案 %r" % word)
            if re.search(r"\^?芯片仓库已达上限", expected):
                copy_leaves.append((index, leaf))
            if any(word in expected for word in OK_WORDS):
                ok_leaves.append((index, leaf))

        self.assertEqual(len(copy_leaves), 1, "通知节点必须有一条锚定「芯片仓库已达上限」的 OCR")
        self.assertEqual(len(ok_leaves), 1, "通知节点必须有一条认「确定」按钮的 OCR")
        copy_index, copy_leaf = copy_leaves[0]
        ok_index, ok_leaf = ok_leaves[0]

        self.assertTrue(
            str(copy_leaf["expected"][0]).startswith("^"),
            "通知文案必须 ^ 锚定整句（旧实现用「芯片仓库」「超过容量」子串，会被别的长文案蒙中）",
        )
        self.assertTrue(
            any(str(item).startswith("^") for item in ok_leaf.get("expected") or []),
            "「确定」按钮也必须 ^...$ 锚定，避免认到正文里的「确定」二字",
        )
        self.assertEqual(
            node.get("box_index"), ok_index,
            "box_index 必须指向「确定」child，否则 Click 点的是文案框中心",
        )

    # 2. 危险节点：只识别、不点击；阈值 >= 0.6；两条文案都在。
    def test_danger_node_recognizes_only(self):
        self.assertIn(NODE_DANGER, self.nodes, "危险弹窗节点缺失")
        node = self.nodes[NODE_DANGER]
        self.assertEqual(node.get("recognition"), "OCR")
        self.assertNotEqual(node.get("action"), "Click", "危险节点绝不许点任何东西（确定=删芯片）")
        self.assertNotIn("target", node)
        self.assertGreaterEqual(float(node.get("threshold", 0)), 0.6)
        expected = " ".join(node.get("expected") or [])
        for word in DANGER_WORDS:
            self.assertIn(word, expected, "危险节点必须能认出 %r" % word)
        self.assertEqual([int(value) for value in node.get("roi") or []], CONFIRM_ROI)

    # 3. 危险链：只点取消 -> 留帧 -> 失败；取消没认到也必须停。
    def test_danger_chain_cancels_then_fails(self):
        self.assertIn(NODE_CANCEL, self.nodes, "危险链缺「点取消」节点")
        self.assertIn(NODE_SHOT, self.nodes, "危险链缺「留帧」节点")
        self.assertIn(NODE_FAIL, self.nodes, "危险链缺 task_fail 出口")

        danger = self.nodes[NODE_DANGER]
        self.assertEqual(danger.get("next"), [NODE_CANCEL], "危险节点唯一出口是点取消")
        # P-177：next 子节点的识别超时记在本节点上，只有本节点的 on_error 生效；
        # 这里必须指向留帧（→ 失败），否则取消没认到会退回父节点 on_error 继续扫荡。
        self.assertEqual(danger.get("on_error"), [NODE_SHOT], "危险节点超时必须走留帧+失败")

        cancel = self.nodes[NODE_CANCEL]
        self.assertEqual(cancel.get("recognition"), "OCR")
        self.assertEqual(cancel.get("action"), "Click")
        self.assertNotIn("target", cancel, "点取消必须点识别到的按钮框中心，不许写死坐标")
        self.assertGreaterEqual(float(cancel.get("threshold", 0)), 0.6)
        self.assertEqual(cancel.get("expected"), ["^取消$"], "只认整句「取消」，不认正文里的字")
        self.assertEqual(cancel.get("next"), [NODE_SHOT])
        self.assertEqual(cancel.get("on_error"), [NODE_SHOT], "取消没认到也必须走留帧+失败，不许带着弹窗继续扫荡")

        shot = self.nodes[NODE_SHOT]
        self.assertEqual(shot.get("recognition"), "DirectHit")
        self.assertEqual(shot.get("action"), "Custom")
        self.assertEqual(shot.get("custom_action"), "ui_mask_snapshot")
        self.assertEqual(shot.get("next"), [NODE_FAIL])
        self.assertEqual(shot.get("on_error"), [NODE_FAIL])

        self.assertNotIn("主线刷取_意外_芯片仓满", self.nodes, "旧的低阈值盲点节点必须删掉，不许两边并存")

    # 4. 失败节点：task_fail、reason 唯一、next/on_error 为空、cleanup_entry 存在。
    def test_fail_exit_contract(self):
        node = self.nodes[NODE_FAIL]
        self.assertEqual(node.get("recognition"), "DirectHit")
        self.assertEqual(node.get("action"), "Custom")
        self.assertEqual(node.get("custom_action"), "task_fail")
        param = node.get("custom_action_param") or {}
        self.assertEqual(param.get("reason"), FAIL_REASON)
        self.assertTrue(str(param.get("cleanup_entry") or "").strip(), "cleanup_entry 不许为空")
        self.assertEqual(node.get("next"), [], "task_fail 后不许再走 next，否则 error_handling 被清零判成功")
        self.assertEqual(node.get("on_error"), [])

        all_names = self._all_pipeline_names()
        self.assertIn(param["cleanup_entry"], all_names, "cleanup_entry 指向了不存在的节点")

        same_reason = [
            name for name, body in self.nodes.items()
            if isinstance(body, dict)
            and (body.get("custom_action_param") or {}).get("reason") == FAIL_REASON
        ]
        self.assertEqual(same_reason, [NODE_FAIL], "reason 必须唯一，防止归因串台")

    # 5. 全文件：不存在低阈值 + 盲点 确定 按钮的点击节点。
    def test_no_low_threshold_blind_click_at_ok_button(self):
        offenders = []
        for name, node in self.nodes.items():
            if not isinstance(node, dict):
                continue
            if node.get("action") != "Click":
                continue
            leaves = list(iter_ocr_leaves(node, self.nodes))
            thresholds = [float(node.get("threshold", 1.0))]
            thresholds.extend(float(leaf.get("threshold", 1.0)) for leaf in leaves)
            if min(thresholds) > 0.3:
                continue
            point = click_point(node)
            if point is None:
                continue
            distance = abs(point[0] - CHIP_OK_POINT[0]) + abs(point[1] - CHIP_OK_POINT[1])
            if distance <= CHIP_OK_RADIUS:
                offenders.append(name)
        self.assertEqual(
            offenders, [],
            "这些节点仍在用 <=0.3 阈值盲点「确定」位置 (638,447)，P-037 会复发：%r" % offenders,
        )

    # 6. 节点名全仓唯一 + 主线刷取内引用无悬空。
    def test_node_names_unique_and_references_resolve(self):
        names = self._all_pipeline_names()
        for node_name in (NODE_NOTICE, NODE_DANGER, NODE_CANCEL, NODE_SHOT, NODE_FAIL):
            self.assertEqual(
                names.get(node_name), ["主线刷取.json"],
                "%s 的节点名在全仓不唯一：%r" % (node_name, names.get(node_name)),
            )

        dangling = []
        for name, node in self.nodes.items():
            if not isinstance(node, dict) or name.startswith("$__mpe"):
                continue
            for key in ("next", "on_error", "interrupt"):
                for ref in node.get(key) or []:
                    if not isinstance(ref, str):
                        continue
                    target = re.sub(r"^\[[^\]]*\]", "", ref)  # 去掉 [JumpBack]/[Anchor] 等前缀
                    if target not in self.nodes and target not in names:
                        dangling.append((name, key, ref))
        self.assertEqual(dangling, [], "主线刷取.json 里有悬空引用：%r" % dangling)

    # 7. 两个弹窗都要挂到拥有 next 的父节点上，且排在其他动作之前。
    def test_parents_reference_both_guards(self):
        danger_ref = "[JumpBack]" + NODE_DANGER
        notice_ref = "[JumpBack]" + NODE_NOTICE
        for parent_name in (PARENT_SWEEP, PARENT_SETTLE):
            self.assertIn(parent_name, self.nodes)
            parent = self.nodes[parent_name]
            next_list = parent.get("next") or []
            self.assertIn(danger_ref, next_list, "%s 没挂危险弹窗判据" % parent_name)
            self.assertIn(notice_ref, next_list, "%s 没挂通知弹窗判据" % parent_name)
            self.assertLess(
                next_list.index(danger_ref), next_list.index(notice_ref),
                "危险判据必须排在通知判据前面",
            )
            self.assertTrue(next_list, "%s 必须有 next（P-177：子节点超时记在父节点）" % parent_name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
