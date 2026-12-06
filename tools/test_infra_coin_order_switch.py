# -*- coding: utf-8 -*-
"""P-176 离线回归：普通星币订单默认不许被兑换（「一般星币订单仍在被购买」）。

用户口径（2026-11-25/26）：订单任务里「一般（普通）星币订单」被自动兑换掉，
而稀有星币订单才是用户想换的。修法不是删节点，而是把它做成一个**默认关闭**的开关：

    「兑换普通星币订单」 default_case = No
        Yes -> 基建_星币_普通_可交付 enabled=true
        No  -> 基建_星币_普通_可交付 enabled=false（提交里的默认值）

因此本文件钉住四件事：
1. 提交里的节点默认 enabled=false（没开关的用户跑订单任务不会碰普通星币订单）；
2. 开关存在、默认 No、两个 case 覆盖的是同一个节点（否则界面上拨了没用）；
3. 稀有星币/经验订单仍是默认 Yes、节点没被顺手关掉（不能为了普通单把稀有关掉）；
4. 订单任务真的把这个开关挂进了自己的 option 列表（不然用户找不到）。

改 pipeline/interface 后本文件红，是「有人把默认又打开/开关断开」的信号。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
INTERFACE = REPO_ROOT / "assets" / "interface.json"
PIPELINE = REPO_ROOT / "assets" / "resource" / "pipeline" / "base" / "基建.json"

ORDER_TASK = "订单"
OPTION_NORMAL = "兑换普通星币订单"
OPTION_RARE = "兑换星币订单"
OPTION_EXP = "兑换经验订单"
NODE_NORMAL = "基建_星币_普通_可交付"
NODE_RARE = "基建_星币_可交付"
NODE_EXP = "基建_经验_可交付"


def load(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


class CoinOrderSwitchTest(unittest.TestCase):

    def setUp(self):
        self.interface = load(INTERFACE)
        self.pipeline = load(PIPELINE)
        self.options = self.interface["option"]

    def _task(self):
        for task in self.interface["task"]:
            if task.get("name") == ORDER_TASK:
                return task
        self.fail("界面上找不到订单任务：" + ORDER_TASK)

    def _overrides(self, option_name, case_name):
        option = self.options[option_name]
        for case in option["cases"]:
            if case.get("name") == case_name:
                return case.get("pipeline_override") or {}
        self.fail(option_name + " 缺 case " + case_name)

    # 1. 提交里的默认值：普通星币订单节点必须是关的。
    def test_normal_coin_node_disabled_by_default(self):
        node = self.pipeline[NODE_NORMAL]
        self.assertIs(False, node.get("enabled"), "普通星币订单节点又被默认打开了")

    # 2. 开关本身：默认 No，两个 case 覆盖同一个节点。
    def test_switch_exists_and_defaults_to_no(self):
        option = self.options[OPTION_NORMAL]
        self.assertEqual(option["type"], "switch")
        self.assertEqual(option["default_case"], "No", "默认必须是 No（不兑换普通星币订单）")
        case_names = [case.get("name") for case in option["cases"]]
        self.assertEqual(sorted(case_names), ["No", "Yes"])
        self.assertEqual(
            self._overrides(OPTION_NORMAL, "Yes"),
            {NODE_NORMAL: {"enabled": True}},
        )
        self.assertEqual(
            self._overrides(OPTION_NORMAL, "No"),
            {NODE_NORMAL: {"enabled": False}},
        )

    # 3. 不能为了普通单把稀有关掉。
    def test_rare_and_exp_orders_stay_default_on(self):
        for option_name in (OPTION_RARE, OPTION_EXP):
            self.assertEqual(
                self.options[option_name]["default_case"],
                "Yes",
                option_name + " 默认值被改了",
            )
        for node_name in (NODE_RARE, NODE_EXP):
            self.assertIsNot(
                False,
                self.pipeline[node_name].get("enabled"),
                node_name + " 被默认关掉了",
            )

    # 4. 订单任务真的挂了这三个开关。
    def test_order_task_exposes_all_three_switches(self):
        task_options = self._task().get("option") or []
        for option_name in (OPTION_EXP, OPTION_RARE, OPTION_NORMAL):
            self.assertIn(option_name, task_options, "订单任务没挂开关：" + option_name)
            self.assertIn(option_name, self.options, "开关没定义：" + option_name)

    # 5. 节点仍然是「按同帧识别框交付」，且只认普通卡（稀有卡由稀有条目先行处理）。
    def test_normal_node_keeps_its_contract(self):
        node = self.pipeline[NODE_NORMAL]
        self.assertEqual(
            node["recognition"]["param"]["custom_recognition"], "infra_coin_order"
        )
        action = node["action"]["param"]
        self.assertEqual(action["custom_action"], "infra_deliver_order")
        self.assertEqual(action["custom_action_param"]["kind"], "coin")
        self.assertEqual(action["custom_action_param"]["variant"], "normal")


if __name__ == "__main__":
    unittest.main()
