# -*- coding: utf-8 -*-
"""角斗场「点不动的卡不再把整个推关判死」+「死循环护栏」的离线回归（P-225）。

不连设备：screencap / scan_stages / enter_stage / swipe_forward 全部打桩。
真实逻辑只保留 run() 的决策链（候选顺序、按回合推进、连续未进战计数）。
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"
MODULE_PATH = AGENT_DIR / "jdc_route_push.py"
NODE_NAME = "模拟军演_角斗场_推关"


def _install_maa_stub():
    maa = types.ModuleType("maa")

    custom_action = types.ModuleType("maa.custom_action")

    class CustomAction:
        class RunArg:
            pass

    custom_action.CustomAction = CustomAction

    context_module = types.ModuleType("maa.context")

    class Context:
        pass

    context_module.Context = Context

    maa.custom_action = custom_action
    maa.context = context_module

    sys.modules["maa"] = maa
    sys.modules["maa.custom_action"] = custom_action
    sys.modules["maa.context"] = context_module


def _load_module():
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))

    spec = importlib.util.spec_from_file_location(
        "jdc_route_push_under_test",
        MODULE_PATH
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeContext:
    def __init__(self):
        self.overrides = []

    def override_next(self, node_name, next_list):
        self.overrides.append((node_name, list(next_list)))


def stage(round_number, tag, tag_text, point):
    return {
        "round": round_number,
        "tag": tag,
        "tag_text": tag_text,
        "click_point": point,
    }


class UnclickableTestBase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.module = _load_module()

    def setUp(self):
        m = self.module

        self.ctx = _FakeContext()
        self.saves = []
        self.dumps = []
        self.entered = []
        self.swipes = []
        self.fails = []
        self.notices = []
        self.stages_diag = []

        self._saved_jdc = {
            "last_round": m.jdc.jdc_route_last_round,
            "last_tag": m.jdc.jdc_route_last_tag,
            "history": list(m.jdc.jdc_route_history),
            "phase": m.jdc.jdc_phase,
            "preliminary": list(m.jdc.jdc_preliminary),
            "save": m.jdc.save_jdc_state,
            "load": m.jdc.load_jdc_state,
            "streak": getattr(m.jdc, "jdc_push_fail_streak", 0),
        }

        m.jdc.jdc_route_last_round = 0
        m.jdc.jdc_route_last_tag = None
        m.jdc.jdc_route_history = []
        m.jdc.jdc_phase = m.jdc.JDC_PHASE_ROUTE
        m.jdc.jdc_preliminary = [{"name": "测试角色"}]
        m.jdc.jdc_push_fail_streak = 0
        m.jdc.save_jdc_state = lambda: self.saves.append(1)
        m.jdc.load_jdc_state = lambda: None

        self.scans = []
        self.outcomes = {}

        self._saved = {}
        self._patch("screencap", lambda context: object())
        self._patch("_dump_jdc_frame", lambda context, name: (self.dumps.append(name), "debug/" + name)[1])
        self._patch("scan_stages", lambda context, image, roi: self._next_scan())
        self._patch("seed_last_round_from_stamps_stable", lambda *args, **kwargs: False)
        self._patch("swipe_forward", lambda context: self.swipes.append(1))
        self._patch("enter_stage", lambda context, selected, param, node_name=None: self._enter(selected))

        self._saved_diag = {
            "notify": m.diag.notify,
            "stage": m.diag.stage,
            "fail": m.diag.fail,
        }

        m.diag.notify = (
            lambda message, level="warn":
            self.notices.append({"message": message, "level": level})
        )
        m.diag.stage = (
            lambda name, detail="", result="enter":
            self.stages_diag.append({"name": name, "detail": detail, "result": result})
        )
        m.diag.fail = (
            lambda cond, actual, expect=None, frame=None, step=None:
            self.fails.append({"cond": cond, "actual": actual, "frame": frame})
        )

    def tearDown(self):
        m = self.module

        for name, value in self._saved.items():
            setattr(m, name, value)

        for name, value in self._saved_diag.items():
            setattr(m.diag, name, value)

        m.jdc.jdc_route_last_round = self._saved_jdc["last_round"]
        m.jdc.jdc_route_last_tag = self._saved_jdc["last_tag"]
        m.jdc.jdc_route_history = self._saved_jdc["history"]
        m.jdc.jdc_phase = self._saved_jdc["phase"]
        m.jdc.jdc_preliminary = self._saved_jdc["preliminary"]
        m.jdc.save_jdc_state = self._saved_jdc["save"]
        m.jdc.load_jdc_state = self._saved_jdc["load"]
        m.jdc.jdc_push_fail_streak = self._saved_jdc["streak"]

    # ---- 打桩工具 ----

    def _patch(self, name, value):
        if name not in self._saved:
            self._saved[name] = getattr(self.module, name)

        setattr(self.module, name, value)

    def script_scans(self, scans):
        """按顺序返回每次 scan_stages 的结果；用完后一直返回最后一个。"""
        self.scans = list(scans)

    def _next_scan(self):
        if not self.scans:
            return []

        if len(self.scans) > 1:
            return self.scans.pop(0)

        return self.scans[0]

    def script_outcome(self, round_number, tag, outcome):
        self.outcomes[(round_number, tag)] = outcome

    def _enter(self, selected):
        key = (selected["round"], selected["tag"])
        self.entered.append(key)
        return self.outcomes.get(key, self.module.ENTER_BLOCKED)

    def run_action(self):
        argv = types.SimpleNamespace(
            node_name=NODE_NAME,
            custom_action_param="{}"
        )
        return self.module.JdcRoutePush().run(self.ctx, argv)

    def four_cards(self, round_number=4):
        return [
            stage(round_number, "extra", "额外", (238, 474)),
            stage(round_number, "aoe", "群体", (232, 322)),
            stage(round_number, "ret", "反击", (234, 169)),
        ]


class BlockedCardDoesNotEndRunTest(UnclickableTestBase):
    """P-225：一张卡点不开只说明这张卡现在打不了，不是推关失败。"""

    def test_tries_next_tag_of_same_round(self):
        m = self.module
        self.script_scans([self.four_cards(4)])
        self.script_outcome(4, "extra", m.ENTER_BLOCKED)
        self.script_outcome(4, "aoe", m.ENTER_BATTLE)

        result = self.run_action()

        self.assertTrue(result, "同回合还有能打的卡，就不许判推关失败")
        # 候选顺序 = 路线优先级（JDC_DEFAULT_ROUTE extra > dot > ret > aoe），
        # 不是脚本里的书写顺序：先额外、再反击、再群体，命中即停。
        self.assertEqual(
            self.entered,
            [(4, "extra"), (4, "ret"), (4, "aoe")],
            "按候选顺序逐张试，命中即停"
        )
        self.assertEqual(m.jdc.jdc_push_fail_streak, 0, "入战必须清零未进战计数")
        self.assertEqual(self.fails, [], "单张卡打不开不是本轮失败")

    def test_three_cards_blocked_advances_round_and_keeps_going(self):
        m = self.module
        self.script_scans([
            self.four_cards(4) + [stage(5, "extra", "额外", (600, 474))]
        ])
        for tag in ("extra", "aoe", "ret"):
            self.script_outcome(4, tag, m.ENTER_BLOCKED)
        self.script_outcome(5, "extra", m.ENTER_BATTLE)

        result = self.run_action()

        self.assertTrue(result)
        self.assertEqual(
            self.entered,
            [(4, "extra"), (4, "ret"), (4, "aoe"), (5, "extra")],
            "三张都试过才允许按已通关推进到回合5"
        )
        self.assertEqual(m.jdc.jdc_route_last_round, 4, "推进的是「已通关回合4」")
        self.assertTrue(self.saves, "推进必须落盘")
        self.assertTrue(
            any("三张卡" in item["message"] for item in self.notices),
            "面板上必须留一句「回合4 三张卡均无面板」"
        )

    def test_partial_column_does_not_advance_round(self):
        m = self.module
        self.script_scans([[stage(4, "extra", "额外", (238, 474))], []])
        self.script_outcome(4, "extra", m.ENTER_BLOCKED)

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(
            m.jdc.jdc_route_last_round, 0,
            "只看到 1 张卡就推进回合 = 凭一次失败猜，禁止"
        )
        self.assertEqual(m.jdc.jdc_push_fail_streak, 1, "失败要记一次未进战")
        self.assertEqual(len(self.swipes), 9, "列不完整先去滑地图，滑满上限才收口")


class DeadLoopGuardrailTest(UnclickableTestBase):
    """P-225：推关失败→回编队 的这条边不得无限。"""

    def test_three_consecutive_no_battle_aborts_with_reason_and_frame(self):
        m = self.module
        m.jdc.jdc_push_fail_streak = 2
        self.script_scans([self.four_cards(6)])
        for tag in ("extra", "aoe", "ret"):
            self.script_outcome(6, tag, m.ENTER_BLOCKED)

        result = self.run_action()

        self.assertTrue(result, "护栏走「改道到中止节点」，不是裸 return False")
        self.assertEqual(
            self.ctx.overrides[-1],
            (NODE_NAME, [m.JDC_ABORT_NODE]),
            "必须把出边改到失败节点，由它 task_fail + 回主页"
        )
        self.assertEqual(m.jdc.jdc_push_fail_streak, 3)
        self.assertEqual(len(self.fails), 1, "护栏触发只留一条 diag.fail")
        self.assertIn("连续3次推关未进入战斗", self.fails[0]["actual"])
        self.assertIsNotNone(self.fails[0]["frame"], "失败必须带取证帧")
        self.assertTrue(
            any("连续3次" in item["message"] for item in self.notices),
            "面板也要看得见"
        )

    def test_battle_resets_streak(self):
        m = self.module
        m.jdc.jdc_push_fail_streak = 2
        self.script_scans([self.four_cards(4)])
        self.script_outcome(4, "extra", m.ENTER_BATTLE)

        result = self.run_action()

        self.assertTrue(result)
        self.assertEqual(m.jdc.jdc_push_fail_streak, 0, "进战即清零，防止误伤正常流程")


if __name__ == "__main__":
    unittest.main()
