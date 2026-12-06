# -*- coding: utf-8 -*-
"""角斗场推关「进战取证」与「无面板二次取证」的离线回归（P-138 / P-139）。

全程不连设备：context / tasker / controller 全是假对象，
识别与点击全部打桩，不做任何 OCR、模板匹配或真实点击。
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


def _install_maa_stub():
    """jdc_route_push / jdc_select_character 都 import maa，测试里必须 stub。"""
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


class _FakeJob:
    def wait(self):
        return self


class _FakeController:
    def __init__(self):
        self.clicks = []

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return _FakeJob()


class _FakeTasker:
    def __init__(self):
        self.controller = _FakeController()


class _FakeContext:
    def __init__(self):
        self.tasker = _FakeTasker()
        self.overrides = []
        self.recognitions = []

    def override_next(self, node_name, next_list):
        self.overrides.append((node_name, list(next_list)))

    def run_recognition(self, node_name, image, pipeline_override=None):
        self.recognitions.append((node_name, pipeline_override))
        raise AssertionError("打桩用例里不应真的跑识别")


class JdcEnterStageTestBase(unittest.TestCase):
    """把 jdc_route_push 的关键副作用全部换成可观测的桩。"""

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.module = _load_module()

    def setUp(self):
        m = self.module
        self.ctx = _FakeContext()
        self.selected = {
            "round": 3,
            "tag": "aoe",
            "tag_text": "群体",
            "click_point": (222, 170)
        }
        self.param = {}

        self.saves = []
        self.dumps = []

        self._saved = {}
        self._patch("screencap", lambda context: object())
        # 真实 _dump_jdc_frame 返回落盘路径（失败时 None），
        # diag.fail(frame=...) 依赖这个返回值，桩必须同契约。
        self._patch(
            "_dump_jdc_frame",
            lambda context, name: (self.dumps.append(name), name)[1]
        )
        self._patch("count_empty_team_slots", lambda context, image, roi: 0)
        self._set_state()
        self._stub_diag()

    def tearDown(self):
        m = self.module
        for name, value in self._saved.items():
            setattr(m, name, value)

        self.assertEqual(
            self.ctx.recognitions,
            [],
            "打桩用例不应该真的触发识别"
        )

        self._restore_state()
        self._restore_diag()

    def _stub_diag(self):
        """§24：面板只认行首 info:/warn:/err:，这里断言 agent 真的走了 diag。"""
        m = self.module

        self.notices = []
        self.stages = []
        self.fails = []
        self._saved_diag = {
            "notify": m.diag.notify,
            "stage": m.diag.stage,
            "fail": m.diag.fail
        }

        m.diag.notify = (
            lambda message, level="warn":
            self.notices.append({"message": message, "level": level})
        )

        m.diag.stage = (
            lambda name, detail="", result="enter":
            self.stages.append({"name": name, "detail": detail, "result": result})
        )

        m.diag.fail = (
            lambda cond, actual, expect=None, frame=None, step=None:
            self.fails.append({
                "cond": cond,
                "actual": actual,
                "expect": expect,
                "frame": frame,
                "step": step
            })
        )

    def _restore_diag(self):
        m = self.module

        for name, value in self._saved_diag.items():
            setattr(m.diag, name, value)

    def _patch(self, name, value):
        m = self.module
        if name not in self._saved:
            self._saved[name] = getattr(m, name)

        setattr(m, name, value)

    def _set_state(self):
        jdc = self.module.jdc
        self._saved_jdc = {
            "last_round": jdc.jdc_route_last_round,
            "last_tag": jdc.jdc_route_last_tag,
            "history": list(jdc.jdc_route_history),
            "phase": jdc.jdc_phase,
            "save": jdc.save_jdc_state
        }

        jdc.jdc_route_last_round = 2
        jdc.jdc_route_last_tag = None
        jdc.jdc_route_history = []
        jdc.jdc_phase = jdc.JDC_PHASE_ROUTE
        jdc.save_jdc_state = lambda: self.saves.append(1)

    def _restore_state(self):
        jdc = self.module.jdc
        jdc.jdc_route_last_round = self._saved_jdc["last_round"]
        jdc.jdc_route_last_tag = self._saved_jdc["last_tag"]
        jdc.jdc_route_history = self._saved_jdc["history"]
        jdc.jdc_phase = self._saved_jdc["phase"]
        jdc.save_jdc_state = self._saved_jdc["save"]


class NoPanelEvidenceTest(JdcEnterStageTestBase):
    """P-139：confirm_point 为 None 不再是「已通关」，必须先拿到 CLEAR 章。"""

    def test_no_panel_and_no_stamp_is_blocked(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: None)
        self._patch("clear_stamp_hit", lambda context, image, box: False)
        self._patch("reopen_detail", lambda context, point, fallback: None)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_BLOCKED)
        self.assertEqual(m.jdc.jdc_route_last_round, 2)
        self.assertEqual(self.saves, [])
        # P-225：取证帧带上 tag —— 逐张试同一回合的卡时不许互相覆盖
        self.assertEqual(self.dumps, ["jdc_no_panel_round3_aoe.png"])

    def test_no_panel_but_stamp_advances(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: None)
        self._patch("clear_stamp_hit", lambda context, image, box: True)
        self._patch(
            "reopen_detail",
            lambda context, point, fallback: self.fail("命中通关章后不应再重点卡片")
        )

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_CLEARED)
        self.assertEqual(m.jdc.jdc_route_last_round, 3)
        self.assertEqual(self.saves, [1])
        self.assertEqual(self.dumps, ["jdc_cleared_round3.png"])
        self.assertEqual(
            self.ctx.tasker.controller.clicks,
            [(222, 170)],
            "通关分支只应有一次卡片点击，不允许再点确定"
        )

    def test_stamp_roi_is_bound_to_clicked_card(self):
        m = self.module

        roi = m.clear_stamp_roi(
            (222, 170),
            m.JDC_STAGE_SEARCH_ROI
        )

        self.assertIsNotNone(roi)
        self.assertGreaterEqual(roi[0], m.JDC_STAGE_SEARCH_ROI[0])
        self.assertGreaterEqual(roi[1], m.JDC_STAGE_SEARCH_ROI[1])
        self.assertLessEqual(
            roi[0] + roi[2],
            m.JDC_STAGE_SEARCH_ROI[0] + m.JDC_STAGE_SEARCH_ROI[2]
        )
        self.assertLessEqual(
            roi[1] + roi[3],
            m.JDC_STAGE_SEARCH_ROI[1] + m.JDC_STAGE_SEARCH_ROI[3]
        )
        # 窗口必须真的罩住本卡右下角的章（点击点 +162..+219 / +3..+60）
        self.assertLessEqual(roi[0], 222 + 162)
        self.assertGreaterEqual(roi[0] + roi[2], 222 + 219)
        self.assertLessEqual(roi[1], 170 + 3)
        self.assertGreaterEqual(roi[1] + roi[3], 170 + 60)


class EnterBattleEvidenceTest(JdcEnterStageTestBase):
    """P-138：写盘必须在「已离开列表 + 战斗 HUD 出证据」之后。"""

    def test_no_state_write_before_battle(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: (1058, 648))
        self._patch("wait_list_left", lambda context: True)
        self._patch("wait_battle_started", lambda context: False)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_BLOCKED)
        self.assertEqual(m.jdc.jdc_route_last_round, 2)
        self.assertEqual(self.saves, [])
        self.assertEqual(m.jdc.jdc_route_history, [])
        self.assertEqual(self.dumps, ["jdc_no_battle_round3.png"])

    def test_state_written_after_battle_evidence(self):
        m = self.module

        battle_sequence = [False, True]

        self._patch("wait_confirm_point", lambda context, fallback: (1058, 648))
        self._patch("wait_list_left", lambda context: True)
        self._patch(
            "wait_battle_started",
            lambda context: battle_sequence.pop(0)
        )

        first = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(first, m.ENTER_BLOCKED)
        self.assertEqual(m.jdc.jdc_route_last_round, 2)
        self.assertEqual(self.saves, [])

        second = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(second, m.ENTER_BATTLE)
        self.assertEqual(m.jdc.jdc_route_last_round, 3)
        self.assertEqual(self.saves, [1])
        self.assertEqual(len(m.jdc.jdc_route_history), 1)
        self.assertEqual(m.jdc.jdc_route_history[0]["round"], 3)
        self.assertEqual(m.jdc.jdc_phase, m.jdc.JDC_PHASE_BATTLE)

    def test_click_miss_retries_once_then_blocks(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: (1058, 648))
        self._patch("wait_list_left", lambda context: False)
        self._patch("reopen_detail", lambda context, point, fallback: None)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_BLOCKED)
        self.assertEqual(
            self.ctx.tasker.controller.clicks,
            [(222, 170), (1058, 648)],
            "点卡片一次 + 点确定一次，重开面板失败后不再盲点"
        )
        self.assertEqual(self.dumps, ["jdc_click_miss_round3.png"])
        self.assertEqual(m.jdc.jdc_route_last_round, 2)
        self.assertEqual(self.saves, [])

    def test_empty_team_still_redirects(self):
        """P-120：空队分支只改出边、不写盘，改后仍算「正常落地」。"""

        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: (1058, 648))
        self._patch("count_empty_team_slots", lambda context, image, roi: 3)
        self._patch(
            "wait_battle_started",
            lambda context: self.fail("空队分支不该点确定进战")
        )

        outcome = m.enter_stage(
            self.ctx,
            self.selected,
            self.param,
            "模拟军演_角斗场_推关"
        )

        self.assertEqual(outcome, m.ENTER_REDIRECT)
        self.assertEqual(
            self.ctx.overrides,
            [("模拟军演_角斗场_推关", ["模拟军演_角斗场_编队入口"])]
        )
        self.assertEqual(m.jdc.jdc_route_last_round, 2)
        self.assertEqual(self.saves, [])
        self.assertEqual(
            self.ctx.tasker.controller.clicks,
            [(222, 170)],
            "空队时不允许点确定"
        )


class EnterStageContractTest(JdcEnterStageTestBase):
    """返回值常量本身也是契约：run() 靠它分流。"""

    def test_outcome_constants_are_distinct(self):
        m = self.module

        values = {
            m.ENTER_BATTLE,
            m.ENTER_CLEARED,
            m.ENTER_REDIRECT,
            m.ENTER_BLOCKED
        }

        self.assertEqual(len(values), 4)
        self.assertEqual(m.ENTER_BATTLE, "battle")
        self.assertEqual(m.ENTER_CLEARED, "cleared")
        self.assertEqual(m.ENTER_REDIRECT, "redirect")
        self.assertEqual(m.ENTER_BLOCKED, "blocked")


class ClearStampProbeTest(unittest.TestCase):
    """通关章探针的接口契约：ROI 绑定被点卡片，识别参数只存在 pipeline 节点里。"""

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.module = _load_module()

    def test_stamp_roi_is_click_bound_not_full_screen(self):
        m = self.module
        roi = m.clear_stamp_roi((222, 170), m.JDC_STAGE_SEARCH_ROI)

        self.assertEqual(
            roi,
            [372, 162, 100, 100],
            "章 ROI 必须钉在点击点 +150/-8 处的 100x100 窗口"
        )
        self.assertLess(roi[2], 200, "ROI 不能放宽到半屏")
        self.assertLess(roi[3], 200, "ROI 不能放宽到半屏")

    def test_clear_stamp_hit_overrides_only_roi(self):
        m = self.module

        class _Detail:
            hit = True

        class _Ctx:
            def __init__(self):
                self.calls = []

            def run_recognition(self, node_name, image, pipeline_override=None):
                self.calls.append((node_name, pipeline_override))
                return _Detail()

        ctx = _Ctx()
        roi = [372, 162, 100, 100]

        self.assertTrue(m.clear_stamp_hit(ctx, object(), roi))
        self.assertEqual(len(ctx.calls), 1)

        node_name, override = ctx.calls[0]

        self.assertEqual(node_name, "角斗场_通关章识别")
        self.assertEqual(override, {m.JDC_CLEAR_STAMP_NODE: {"roi": roi}})

        inner = override[m.JDC_CLEAR_STAMP_NODE]

        self.assertNotIn("recognition", inner, "识别类型只写在 pipeline 节点里")
        self.assertNotIn("count", inner, "阈值只写在 pipeline 节点里，避免两处漂移")
        self.assertNotIn("template", inner, "ColorMatch 方案不传模板")

    def test_clear_stamp_hit_without_result_is_false(self):
        m = self.module

        class _Ctx:
            def run_recognition(self, node_name, image, pipeline_override=None):
                return None

        self.assertFalse(
            m.clear_stamp_hit(_Ctx(), object(), [372, 162, 100, 100]),
            "节点缺失/无结果时必须按「没章」处理，交给 ENTER_BLOCKED（fail-closed）"
        )


class DiagVisibilityTest(JdcEnterStageTestBase):
    """§24：四个出口都必须走 diag（面板只认 info:/warn:/err:），且 frame 指向留帧。"""

    def test_blocked_no_panel_notifies_warn_without_fail(self):
        """P-225：无面板且无 CLEAR 章只是「这张卡现在打不开」，降级为 warn。

        整轮判死改由 run() 的「三张都试过 / 候选穷尽 / 护栏触发」负责，
        这里只保证面板上仍有一条带回合号与 state 未修改的 warn 行。
        """
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: None)
        self._patch("clear_stamp_hit", lambda context, image, box: False)
        self._patch("reopen_detail", lambda context, point, fallback: None)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_BLOCKED)
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(self.notices[0]["level"], "warn")
        self.assertIn("回合3", self.notices[0]["message"])
        self.assertIn("state 未修改", self.notices[0]["message"])
        self.assertIn("继续试同回合其余卡", self.notices[0]["message"])
        self.assertEqual(self.fails, [], "单卡打不开不再 diag.fail")
        self.assertEqual(
            self.dumps,
            ["jdc_no_panel_round3_aoe.png"],
            "失败/打不开都必须留证，帧名带 tag",
        )
        self.assertEqual(self.stages, [], "blocked 分支不再重复 stage")

    def test_blocked_click_miss_notifies_and_fails_with_frame(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: (1058, 648))
        self._patch("wait_list_left", lambda context: False)
        self._patch("reopen_detail", lambda context, point, fallback: None)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_BLOCKED)
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(self.notices[0]["level"], "warn")
        self.assertEqual(len(self.fails), 1)
        self.assertEqual(self.fails[0]["frame"], "jdc_click_miss_round3.png")
        self.assertEqual(self.fails[0]["frame"], self.dumps[0])

    def test_blocked_no_battle_notifies_and_fails_with_frame(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: (1058, 648))
        self._patch("wait_list_left", lambda context: True)
        self._patch("wait_battle_started", lambda context: False)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_BLOCKED)
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(self.notices[0]["level"], "warn")
        self.assertEqual(len(self.fails), 1)
        self.assertEqual(self.fails[0]["frame"], "jdc_no_battle_round3.png")
        self.assertEqual(self.fails[0]["frame"], self.dumps[0])

    def test_cleared_notifies_info_and_stages_skip(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: None)
        self._patch("clear_stamp_hit", lambda context, image, box: True)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_CLEARED)
        self.assertEqual(len(self.notices), 1)
        self.assertEqual(self.notices[0]["level"], "info")
        self.assertIn("已通关", self.notices[0]["message"])
        self.assertEqual(len(self.stages), 1)
        self.assertEqual(self.stages[0]["result"], "skip")
        self.assertIn("回合3", self.stages[0]["detail"])
        self.assertEqual(self.fails, [])

    def test_battle_stages_enter(self):
        m = self.module

        self._patch("wait_confirm_point", lambda context, fallback: (1058, 648))
        self._patch("wait_list_left", lambda context: True)
        self._patch("wait_battle_started", lambda context: True)

        outcome = m.enter_stage(self.ctx, self.selected, self.param)

        self.assertEqual(outcome, m.ENTER_BATTLE)
        self.assertEqual(len(self.stages), 1)
        self.assertEqual(self.stages[0]["result"], "enter")
        self.assertEqual(self.notices, [])
        self.assertEqual(self.fails, [])


if __name__ == "__main__":
    unittest.main()
