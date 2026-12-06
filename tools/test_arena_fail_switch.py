# -*- coding: utf-8 -*-
"""P-141 离线回归：角斗场战斗失败的两种处理方式必须由界面开关决定。

背景（docs/问题登记.md P-141，2026-11-26 用户拍板「做成开关吧，失败继续打和
失败结束角斗场任务」）：原来战斗失败页只回编队/领取，等于永远「失败继续打」，
而 agent/jdc_route_push.py:1684-1692 在入战前就把回合写进 last_round，失败不会
回退该回合 ⇒ 越打越往后推。本轮加界面开关：

- 角斗场_战斗失败处理 = No（默认）：行为与修复前完全一致，失败页 next 仍是
  [模拟军演_角斗场_编队入口, 模拟军演_角斗场_全部领取]；
- Yes：把 模拟军演_角斗场_战斗失败 的 next 整体换成 [模拟军演_角斗场_战斗失败_结束]，
  该节点 task_fail → cleanup 通用_回主界面并结束。

本文件钉住（改 pipeline/interface 后红了 = 开关被改坏或默认行为被悄悄改掉）：
1. 结束节点存在，DirectHit + task_fail，reason 非空，cleanup_entry 指向回主页链路；
2. 结束节点 next/on_error 必须为空（task_fail 自身不能继续走链路，否则任务会被判成功）；
3. 结束节点名在 base/ 下全局唯一（MaaFramework 节点名全局唯一）；
4. 角斗场.json 内 next/on_error 无悬空引用；
5. 开关 option 存在：type=switch、default_case=No、cases 顺序 [No, Yes]；
6. No 必须不带任何 pipeline_override（默认行为必须与修复前逐字一致）；
7. Yes 的 override 精确等于把失败节点 next 指向结束节点，且只覆盖 next；
8. 任务「角斗场」的 option 列表登记了该开关（否则界面上看不到）。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "assets" / "resource" / "pipeline" / "base"
PIPELINE = PIPELINE_DIR / "角斗场.json"
INTERFACE = REPO_ROOT / "assets" / "interface.json"

NODE_FAIL = "模拟军演_角斗场_战斗失败"
NODE_END = "模拟军演_角斗场_战斗失败_结束"
OPTION = "角斗场_战斗失败处理"
TASK = "角斗场"
CLEANUP = "通用_回主界面并结束"

# 修复前（默认 No）失败页的两个出口，必须原样保留。
DEFAULT_NEXT = ["模拟军演_角斗场_编队入口", "模拟军演_角斗场_全部领取"]


def load(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


class ArenaBattleFailSwitchTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.nodes = load(PIPELINE)
        cls.iface = load(INTERFACE)

    # 1
    def test_end_node_is_task_fail(self):
        self.assertIn(NODE_END, self.nodes, "缺少结束节点")
        node = self.nodes[NODE_END]
        self.assertEqual(node.get("recognition"), "DirectHit")
        self.assertEqual(node.get("action"), "Custom")
        self.assertEqual(node.get("custom_action"), "task_fail")
        param = node.get("custom_action_param") or {}
        self.assertIn("角斗场", param.get("reason", ""), "reason 必须能归因到角斗场")
        self.assertEqual(param.get("cleanup_entry"), CLEANUP)

    # 2
    def test_end_node_has_no_outgoing_edges(self):
        node = self.nodes[NODE_END]
        self.assertEqual(node.get("next"), [])
        self.assertEqual(node.get("on_error"), [])

    # 3
    def test_end_node_name_is_globally_unique(self):
        owners = []
        for path in sorted(PIPELINE_DIR.glob("*.json")):
            for name in load(path):
                if name == NODE_END:
                    owners.append(path.name)
        self.assertEqual(owners, [PIPELINE.name], "节点名在其它 pipeline 文件里重复：%s" % owners)

    # 4
    def test_no_dangling_references(self):
        # 引用可以跨文件（首页_出击 在 通用.json 等），所以按 base/ 全局节点名判
        known = set()
        for path in sorted(PIPELINE_DIR.glob("*.json")):
            known |= set(load(path))
        dangling = []
        for name, node in self.nodes.items():
            if not isinstance(node, dict):
                continue
            for key in ("next", "on_error", "interrupt"):
                targets = node.get(key)
                if targets is None:
                    continue
                if not isinstance(targets, list):
                    targets = [targets]
                for target in targets:
                    if not isinstance(target, str):
                        continue
                    target = target.replace("[JumpBack]", "")
                    if target and target not in known:
                        dangling.append((name, key, target))
        self.assertEqual(dangling, [])

    # 5
    def test_option_shape(self):
        self.assertIn(OPTION, self.iface["option"])
        option = self.iface["option"][OPTION]
        self.assertEqual(option.get("type"), "switch")
        self.assertEqual(option.get("default_case"), "No")
        self.assertEqual([case["name"] for case in option["cases"]], ["No", "Yes"])
        self.assertTrue(option.get("label"), "switch 必须有 label")
        self.assertTrue(option.get("doc"), "switch 必须有 doc 说明默认行为")

    # 6
    def test_default_case_does_not_override_anything(self):
        option = self.iface["option"][OPTION]
        no_case = next(case for case in option["cases"] if case["name"] == "No")
        self.assertNotIn("pipeline_override", no_case, "默认 No 不许改动任何节点")
        self.assertEqual(self.nodes[NODE_FAIL].get("next"), DEFAULT_NEXT,
                         "默认失败页出口被改动了")

    # 7
    def test_yes_case_redirects_fail_node_to_end(self):
        option = self.iface["option"][OPTION]
        yes_case = next(case for case in option["cases"] if case["name"] == "Yes")
        override = yes_case.get("pipeline_override")
        self.assertIsInstance(override, dict)
        self.assertEqual(list(override), [NODE_FAIL], "只许覆盖失败节点本身")
        self.assertEqual(override[NODE_FAIL], {"next": [NODE_END]})
        # 覆盖目标必须还是「切到结束节点」，不能顺手加别的键
        self.assertEqual(list(override[NODE_FAIL]), ["next"])

    # 8
    def test_task_registers_option(self):
        tasks = self.iface["task"]
        if isinstance(tasks, dict):
            task = tasks[TASK]
        else:
            task = next(item for item in tasks if item.get("name") == TASK)
        self.assertIn(OPTION, task.get("option", []))
        # 每个登记项都必须是真实存在的 option
        for name in task.get("option", []):
            self.assertIn(name, self.iface["option"], "任务登记的 option 不存在：%s" % name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
