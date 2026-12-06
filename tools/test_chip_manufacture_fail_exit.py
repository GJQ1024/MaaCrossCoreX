# -*- coding: utf-8 -*-
"""P-177 离线回归：芯片制造必须有 task_fail 出口，失败能被归因。

背景（docs/问题登记.md P-177，2026-11-24 拍板）：用户反馈「芯片制造失败」，
但 11-23/24 的失败帧与 task_runs 全 MISSING，无帧不得改判据。核代码发现
芯片制造任务此前**没有任何 task_fail 节点**——「点击建造按钮」（42×42 模糊
模板）识别失败只会静默超时到父节点，失败无从归因，这正是 P-177 无法复现的
原因。本轮只补「可诊断性」：照 基建_错误收尾_失败 / 订单_错误收尾_失败 的
既有结构，加 芯片_错误收尾（回主页）+ 芯片_错误收尾_失败（task_fail），
并把 点击建造按钮 / 进入基建 的 on_error 接到它上面。

本文件钉住（改 pipeline 后红了 = 有人把失败出口抄坏或抄漏）：
1. 失败节点存在，custom_action=task_fail、reason 非空、cleanup_entry 指向收尾节点；
2. 收尾节点只回主页（next 含 通用-返回主页），不做别的收尾动作；
3. 点击建造按钮 保留 11-24 标定的 roi，且 on_error 指向失败节点；
3b. 芯片_费用闸（点击建造按钮 的父节点）也带 on_error —— 实测 MaaFramework 把 next
   节点识别超时的失败记在父节点上，只给子节点挂 on_error 不会触发；
4. 该 reason 在 芯片制造.json 内唯一（防复制粘贴重名导致归因串台）；
5. 两个新节点名不与其它 pipeline 文件冲突（MaaFramework 节点名全局唯一）；
6. 芯片制造.json 内 next/on_error 无悬空引用。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = REPO_ROOT / "assets" / "resource" / "pipeline" / "base"
PIPELINE = PIPELINE_DIR / "芯片制造.json"

NODE_CLEANUP = "芯片_错误收尾"
NODE_FAIL = "芯片_错误收尾_失败"
NODE_BUILD_CLICK = "点击建造按钮"
NODE_COST_GATE = "芯片_费用闸"
NODE_ENTER_BASE = "进入基建"
NODE_HOME = "通用-返回主页"

# 11-24 用成功帧标定的建造按钮 ROI；本轮只补 on_error，不许顺手改判据。
BUILD_CLICK_ROI = [689, 236, 122, 122]


def load(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


class ChipManufactureFailExitTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.nodes = load(PIPELINE)

    def _all_pipeline_names(self):
        """全仓节点名 -> 所在文件名（跳过 $__mpe_* 元数据键）。"""
        names = {}
        for path in sorted(PIPELINE_DIR.glob("*.json")):
            for name in load(path):
                if name.startswith("$__mpe"):
                    continue
                names.setdefault(name, []).append(path.name)
        return names

    # 1. 失败节点契约：与 基建_错误收尾_失败 / 订单_错误收尾_失败 同构。
    def test_fail_node_contract(self):
        self.assertIn(NODE_FAIL, self.nodes, "芯片制造的 task_fail 出口又没了")
        node = self.nodes[NODE_FAIL]
        self.assertEqual(node["recognition"], "DirectHit")
        self.assertEqual(node["action"], "Custom")
        self.assertEqual(node["custom_action"], "task_fail")
        param = node["custom_action_param"]
        self.assertTrue(str(param.get("reason") or "").strip(), "失败原因不许为空")
        self.assertIn("芯片", param["reason"], "reason 必须说明是芯片制造，否则日志无法归因")
        self.assertEqual(param["cleanup_entry"], NODE_CLEANUP)
        # task_fail 在动作内跑完收尾后返回 False；next/on_error 非空会把 error_handling 清零。
        self.assertEqual(node["next"], [])
        self.assertEqual(node["on_error"], [])

    # 2. 收尾节点只回主页，不做别的收尾动作（照 订单_错误收尾）。
    def test_cleanup_entry_goes_home(self):
        self.assertIn(NODE_CLEANUP, self.nodes)
        self.assertEqual(self.nodes[NODE_CLEANUP]["next"], [NODE_HOME])

    # 3. 点击建造按钮：ROI 保持标定值，失败改走 task_fail。
    def test_build_click_keeps_roi_and_fails_loudly(self):
        node = self.nodes[NODE_BUILD_CLICK]
        self.assertEqual(node["recognition"]["param"]["roi"], BUILD_CLICK_ROI)
        self.assertEqual(
            node.get("on_error"), [NODE_FAIL],
            "点击建造按钮 识别失败必须走 task_fail，不许静默超时",
        )
        self.assertEqual(node["next"], ["开始制作流程"], "next 顺序不属本轮改动范围")

    # 3b. 费用闸 是 点击建造按钮 的父节点：next 节点识别超时的失败记在父节点，
    # 只有父节点的 on_error 会执行（2026-11-26 14:32 / 14:35 两轮真机实测，
    # 当时只给子节点加了 on_error，完整链路照旧静默失败，失败节点报的是 芯片_费用闸）。
    def test_cost_gate_parent_carries_fail_exit(self):
        node = self.nodes[NODE_COST_GATE]
        self.assertEqual(node.get("next"), [NODE_BUILD_CLICK], "next 顺序不属本轮改动范围")
        self.assertEqual(
            node.get("on_error"), [NODE_FAIL],
            "费用闸 的 next 失败会被记在费用闸上，task_fail 出口必须挂在这里",
        )

    # 4. reason 在本文件内唯一：复制粘贴重名会让归因串台。
    def test_reason_unique_within_file(self):
        reasons = []
        for node in self.nodes.values():
            if not isinstance(node, dict):
                continue
            if node.get("custom_action") == "task_fail":
                reasons.append(node.get("custom_action_param", {}).get("reason"))
        target = self.nodes[NODE_FAIL]["custom_action_param"]["reason"]
        self.assertEqual(reasons.count(target), 1, "同一个 reason 在 芯片制造.json 里出现了多次")

    # 5. 节点名全仓唯一（MaaFramework 同名节点会互相覆盖）。
    def test_node_names_unique_across_pipelines(self):
        names = self._all_pipeline_names()
        for node_name in (NODE_CLEANUP, NODE_FAIL):
            owners = names.get(node_name, [])
            self.assertEqual(owners, [PIPELINE.name], node_name + " 定义在多个文件：" + repr(owners))

    # 6. 悬空引用检查：新加的 next/on_error 不许指向不存在的节点。
    def test_no_dangling_reference(self):
        known = set(self._all_pipeline_names())
        for name, node in self.nodes.items():
            if not isinstance(node, dict):
                continue
            for field in ("next", "on_error", "interrupt"):
                value = node.get(field)
                if not value:
                    continue
                refs = [value] if isinstance(value, str) else list(value)
                for ref in refs:
                    if not isinstance(ref, str) or ref.startswith("[") or ref == "Stop":
                        continue
                    self.assertIn(ref, known, "%s.%s 指向不存在的节点 %s" % (name, field, ref))

    # 7. 入口「进入基建」同属识别失败即静默：本轮第二处 on_error。
    def test_enter_base_fails_loudly(self):
        self.assertEqual(
            self.nodes[NODE_ENTER_BASE].get("on_error"), [NODE_FAIL],
            "进入基建 是任务入口闸，识别失败不许静默超时",
        )

    # 8. 回归主线：本文件确实从「零 task_fail」变成「有 task_fail 出口」。
    def test_pipeline_has_task_fail_exit_at_all(self):
        fail_nodes = [
            name
            for name, node in self.nodes.items()
            if isinstance(node, dict) and node.get("custom_action") == "task_fail"
        ]
        self.assertIn(NODE_FAIL, fail_nodes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
