# -*- coding: utf-8 -*-
"""P-236 契约测试：角斗场「可免费入场次数为 0」时不许静默收工。

现场（2026-11-28 20:42:46–20:43:13，队列里单跑 角斗场，26.4s 报 succeeded，一场没打）::

    模拟军演_角斗场_入场确认 → 模拟军演_角斗场_可免费入场次数为0
        → 角斗场_收尾收工（jdc_reset_state）→ 通用-返回主页 → Tasker.Task.Succeeded

maafw 原始日志 dist/B/logs/maafw_archive/maafw_20261128_203952_067206.log:18045 只有一行证据
`可免费入场次数：0`，之后没有任何 战斗/领取 动作；任务记录
dist/B/logs/task_runs/20261128_204246_022_角斗场_succeeded.json 里 stages 只有两次
`角斗场·清空状态`（初始化 + 收尾各一次），result=succeeded。用户只看到「成功」，看不到
「为什么一枪没开」。

本文件钉住五件事（任何一条被改回旧写法都红）：

1. 次数为 0 的出口先过 角斗场_免费次数用完留痕（task_skip + 可读 reason），再走既有
   角斗场_收尾收工；不许再直连收尾；
2. 收尾收工 本身不许挂 task_skip —— 它同时是「全部领取做完」后的正常成功出口；
3. 全部领取 链路（真干活：点领取 → jdc_entry_done）不许被改成留痕/跳过；
4. 次数为 0 节点的 OCR（roi/expected）与点击偏移逐字冻结，本次只加一个边；
5. 节点名全仓唯一、next/on_error 无悬空引用。

跑法（不连设备）::

    cd D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework
    ./dist/B/python/python.exe tools/test_arena_skip_reasons.py
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
PIPELINE = PIPELINE_DIR / "base" / "角斗场.json"
UI_MASK = ROOT / "agent" / "ui_mask.py"

ZERO_NODE = "模拟军演_角斗场_可免费入场次数为0"
NOTE_NODE = "角斗场_免费次数用完留痕"
DONE_NODE = "角斗场_收尾收工"
HOME_NODE = "通用-返回主页"
CLAIM_NODE = "模拟军演_角斗场_全部领取"
CLAIM_DONE_NODE = "模拟军演_角斗场_全部领取_完成"
PUSH_NODE = "模拟军演_角斗场_推关"
BUILD_ENTRY = "模拟军演_角斗场_编队入口"

# 20:43:07 实机帧的 OCR 结果（日志 L18045 / L18064）：roi 命中「可免费入场次数：0」
ZERO_ROI = [511, 425, 251, 31]
ZERO_EXPECTED = "0"
ZERO_CLICK_OFFSET = [-339, -403, 0, 0]
ZERO_POST_DELAY = 2000


def _pipeline():
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def _node(name):
    data = _pipeline()
    if name not in data:
        raise AssertionError(
            "%s 里没有节点 %r —— P-236 的新留痕节点/既有节点被改名或删掉了"
            % (PIPELINE.relative_to(ROOT), name)
        )
    node = data[name]
    if not isinstance(node, dict):
        raise AssertionError("%r 不是对象" % name)
    return node


def _recognition(name):
    """兼容嵌套 recognition.type/param 与平铺 roi/expected 两种写法。"""
    node = _node(name)
    rec = node.get("recognition")
    out = {}
    if isinstance(rec, dict):
        out.update(rec.get("param") or {})
        if rec.get("type") is not None:
            out["type"] = rec.get("type")
        return out
    if rec is not None:
        out["type"] = rec
    for key in ("roi", "expected", "threshold"):
        if key in node:
            out[key] = node[key]
    return out


def _exits(node):
    """节点的全部图边：next + on_error；[JumpBack] 前缀去掉后再解析。"""
    out = []
    for key in ("next", "on_error"):
        value = node.get(key)
        if value is None:
            continue
        out.extend(value if isinstance(value, list) else [value])
    return [str(x) for x in out if not str(x).startswith("[")]


def _as_list(value):
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _all_nodes():
    """全仓 pipeline 节点索引，并顺手查重名（同名节点在 MaaFW 里会互相覆盖）。"""
    index = {}
    duplicates = []
    for path in sorted(PIPELINE_DIR.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, node in data.items():
            if name.startswith("$__"):
                continue
            if name in index:
                duplicates.append((name, index[name][0].name, path.name))
            index.setdefault(name, (path, node))
    return index, duplicates


class ZeroCountTraceTests(unittest.TestCase):
    """次数为 0 的出口必须留一行可读原因，且仍然以成功收尾（不判失败）。"""

    def test_zero_count_goes_through_note(self):
        nxt = _as_list(_node(ZERO_NODE).get("next"))
        self.assertEqual(
            nxt, [NOTE_NODE],
            "次数为 0 必须先过留痕节点；旧写法直连 %r 会让日志里只剩一行 OCR" % DONE_NODE,
        )
        self.assertNotEqual(nxt, [DONE_NODE], "次数为 0 不许再直连 收尾收工")

    def test_note_node_is_loud(self):
        node = _node(NOTE_NODE)
        self.assertEqual(node.get("recognition"), "DirectHit", "出口节点不依赖识别（同帧必然到达）")
        self.assertEqual(node.get("action"), "Custom", "留痕要走自定义动作")
        self.assertEqual(node.get("custom_action"), "task_skip", "必须用既有留痕动作写一行 WARNING")
        param = node.get("custom_action_param") or {}
        reason = str(param.get("reason") or "")
        self.assertTrue(reason, "task_skip 必须有可读 reason（否则日志还是没信息）")
        for word in ("角斗场", "次数", "0", "3", "跳过"):
            self.assertIn(word, reason, "留痕文案缺关键词 %r：%r" % (word, reason))
        self.assertIn("可免费入场次数", reason, "文案要点名是哪个计数（可免费入场次数）")

    def test_note_node_has_no_side_effects_and_keeps_success_exit(self):
        node = _node(NOTE_NODE)
        self.assertNotIn("target", node, "留痕节点不许点击")
        action = node.get("action")
        if isinstance(action, dict):
            self.assertNotIn("target", action.get("param") or {}, "留痕节点的 action 不许带点击坐标")
        self.assertEqual(
            _as_list(node.get("next")), [DONE_NODE],
            "留痕后必须回既有 收尾收工（保持 succeeded 语义，只补一行日志）",
        )
        self.assertNotIn("on_error", node, "留痕节点自身不许再分叉")

    def test_note_does_not_fail_the_task(self):
        """为什么是 task_skip 不是 task_fail：次数用完是正常状态，不是故障。"""
        node = _node(NOTE_NODE)
        self.assertNotEqual(node.get("custom_action"), "task_fail", "次数用完不是失败，不要改判失败")
        param = node.get("custom_action_param") or {}
        self.assertNotIn("cleanup_entry", param, "task_skip 不该带失败清理入口")

    def test_task_skip_is_registered_and_warns(self):
        source = UI_MASK.read_text(encoding="utf-8")
        self.assertIn('@AgentServer.custom_action("task_skip")', source, "agent/ui_mask.py 里找不到 task_skip 注册")
        self.assertIn("log.warning", source, "task_skip 不再写 WARNING，留痕失效")


class SuccessPathUntouchedTests(unittest.TestCase):
    """成功出口与真干活的链路原样保留；本次只加一条边。"""

    def test_done_node_has_no_task_skip(self):
        node = _node(DONE_NODE)
        self.assertNotEqual(node.get("custom_action"), "task_skip", "收尾收工是正常成功出口，不许挂 task_skip")
        self.assertNotEqual(node.get("action"), "DoNothing", "收尾收工要真的重置状态")
        action = node.get("action")
        custom = action.get("param", {}).get("custom_action") if isinstance(action, dict) else node.get("custom_action")
        self.assertEqual(custom, "jdc_reset_state", "收尾收工的动作被改了")
        self.assertEqual(_as_list(node.get("next")), [HOME_NODE], "收尾收工的回主页边被改了")

    def test_claim_path_still_does_real_work(self):
        claim = _node(CLAIM_NODE)
        self.assertEqual(_recognition(CLAIM_NODE).get("expected"), "全部领取")
        action = claim.get("action")
        self.assertEqual(action.get("type") if isinstance(action, dict) else action, "Click", "全部领取必须真点")
        self.assertEqual(_as_list(claim.get("next")), ["模拟军演_角斗场_全部领取_完成点击"])
        done = _node(CLAIM_DONE_NODE)
        done_action = done.get("action") or {}
        self.assertEqual(
            (done_action.get("param") or {}).get("custom_action"), "jdc_entry_done",
            "全部领取_完成 必须继续记一次入场，不许被改成留痕",
        )

    def test_zero_count_recognition_and_click_frozen(self):
        node = _node(ZERO_NODE)
        rec = _recognition(ZERO_NODE)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(_as_list(rec.get("roi")), ZERO_ROI, "次数为 0 的 ROI 被改了")
        self.assertEqual(_as_list(rec.get("expected")), [ZERO_EXPECTED], "次数为 0 的 expected 被改了")
        action = node.get("action") or {}
        self.assertEqual(action.get("type"), "Click", "次数为 0 的点击动作被改了")
        self.assertEqual(
            _as_list((action.get("param") or {}).get("target_offset")), ZERO_CLICK_OFFSET,
            "次数为 0 的点击偏移被改了（偏移是实机校准值）",
        )
        self.assertEqual(node.get("post_delay"), ZERO_POST_DELAY, "次数为 0 的 post_delay 被改了")

    def test_combat_and_push_nodes_frozen(self):
        """战斗链/编队/推关不在本任务范围：关键边与动作名冻结，防止顺手改坏。"""
        self.assertEqual(
            _as_list(_node(PUSH_NODE).get("next")),
            ["模拟军演_角斗场_全部领取", "模拟军演_角斗场_战斗失败", "模拟军演_角斗场_战斗胜利_等待"],
        )
        self.assertEqual(
            _as_list(_node(PUSH_NODE).get("on_error")),
            [BUILD_ENTRY, "模拟军演_角斗场_全部领取"],
        )
        before_claim = _node("模拟军演_角斗场_战斗胜利_后处理等待").get("next")
        self.assertIn("模拟军演_角斗场_全部领取", _as_list(before_claim))
        self.assertEqual(_as_list(_node(BUILD_ENTRY).get("next")), ["模拟军演_角斗场_编队_检测平面"])


class GraphIntegrityTests(unittest.TestCase):
    """节点名全仓唯一、无悬空引用、留痕路径到得了收尾。"""

    def setUp(self):
        self.data = _pipeline()
        self.index, self.duplicates = _all_nodes()

    def test_node_names_are_unique_repo_wide(self):
        self.assertEqual(self.duplicates, [], "节点名重复：%r" % (self.duplicates,))
        self.assertIn(NOTE_NODE, self.data, "新留痕节点必须落在 角斗场.json 里")
        self.assertEqual(
            self.index[NOTE_NODE][0], PIPELINE,
            "留痕节点必须定义在 %s（同名节点只许有一处定义）" % PIPELINE.relative_to(ROOT),
        )

    def test_no_dangling_references(self):
        dangling = []
        for name, node in self.data.items():
            if not isinstance(node, dict):
                continue
            for target in _exits(node):
                if target not in self.index:
                    dangling.append((name, target))
        self.assertEqual(dangling, [], "next/on_error 指向了不存在的节点：%r" % (dangling,))

    def test_note_leads_back_to_success_exit(self):
        seen = set()
        queue = [ZERO_NODE]
        while queue:
            current = queue.pop()
            if current in seen or current not in self.index:
                continue
            seen.add(current)
            node = self.index[current][1]
            if isinstance(node, dict):
                queue.extend(_exits(node))
        self.assertIn(DONE_NODE, seen, "次数为 0 的路径必须还能走到 收尾收工（否则任务会吊死）")
        self.assertIn(NOTE_NODE, seen, "次数为 0 的路径必须经过留痕节点")


if __name__ == "__main__":
    unittest.main(verbosity=2)
