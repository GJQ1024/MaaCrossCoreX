# -*- coding: utf-8 -*-
"""P-137 / P-140 离线回归：清空队伍与编队完成只看可观测状态。

背景（均已离线复现）：
- P-137 清空判据曾要求「候选区有卡格数 >= 2x3 网格容量」，池不足 6 人时
  永远达不到，清空必然超时，整条编队失败；计数读不到时还被当成「已清空」。
- P-140 编队完成校验在上阵计数读不到时退回名单判据，只要候选区没有本队
  名字就判成功（fail-open）。

本文件只做离线验证：screencap / scan_candidate_slots / read_team_count /
save_frame 全部替换为假对象，不连任何模拟器。

红/绿对照：环境变量 JDC_BUILD_TEAM_SRC 可指向改前备份文件，
默认指向工作树里的 agent/jdc_build_team.py。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
AGENT_DIR = REPO_ROOT / "agent"
DEFAULT_SRC = AGENT_DIR / "jdc_build_team.py"
BUILD_TEAM_SRC = Path(os.environ.get("JDC_BUILD_TEAM_SRC", str(DEFAULT_SRC)))

LIST_ROI = [700, 108, 580, 500]
CLEAR_ROI = [47, 544, 87, 80]
FORMATION_ROI = [120, 300, 500, 300]
CAPACITY = 6


def _install_maa_stub():
    """jdc_build_team 顶部 import maa；离线测试用魔法属性桩顶替。"""
    if "maa" in sys.modules:
        return

    class _Meta(type):
        def __getattr__(cls, name):
            if name.startswith("__"):
                raise AttributeError(name)
            stub = type(name, (), {})
            setattr(cls, name, stub)
            return stub

    def make(name):
        return _Meta(name, (), {})

    maa = types.ModuleType("maa")
    sys.modules["maa"] = maa
    for full, attr in (
        ("maa.custom_recognition", "CustomRecognition"),
        ("maa.custom_action", "CustomAction"),
        ("maa.context", "Context"),
        ("maa.tasker", "Tasker"),
        ("maa.resource", "Resource"),
        ("maa.event", "Event"),
    ):
        module = types.ModuleType(full)
        setattr(module, attr, make(attr))
        sys.modules[full] = module
        setattr(maa, full.split(".")[1], module)


def load_build_team():
    """按源码路径加载被测模块（可指向改前备份做红对照）。"""
    _install_maa_stub()
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    spec = importlib.util.spec_from_file_location(
        "jdc_build_team_under_test", str(BUILD_TEAM_SRC)
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeClock:
    """确定性时钟：不真等待，超时分支仍可复现。"""

    def __init__(self, start=1000.0, step=0.1):
        self.now = start
        self.step = step

    def monotonic(self):
        self.now += self.step
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeController:
    def __init__(self):
        self.clicks = []
        self.swipes = []
        # P-160：落手后由棋盘桩把目标格标成占用
        self.on_swipe = None

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return self

    def post_swipe(self, sx, sy, tx, ty, duration):
        self.swipes.append((sx, sy, tx, ty, duration))
        if self.on_swipe is not None:
            self.on_swipe(sx, sy, tx, ty, duration)
        return self

    def wait(self):
        return self


class FakeContext:
    def __init__(self):
        self.tasker = types.SimpleNamespace(controller=FakeController())


def make_slots(names, capacity=CAPACITY):
    """把名字铺进候选网格，空位的 raw 为空串（假值）。"""
    slots = []
    for index in range(capacity):
        raw = names[index] if index < len(names) else ""
        slots.append(
            {
                "raw": raw,
                "name": raw or None,
                "box": None,
                "slot": {"drag_point": (0, 0)},
            }
        )
    return slots


class BuildTeamCase(unittest.TestCase):
    def setUp(self):
        self.jbt = load_build_team()
        self.jbt.time = FakeClock()
        self.context = FakeContext()
        self.frames = []
        self.jbt.save_frame = lambda ctx, tag: self.frames.append(tag)
        self.jbt.screencap = lambda ctx: object()
        # P-230：编队失败现在会回主页收尾（截图+识别+点击），单测里把这一步桩掉，
        # 否则 FakeController 没有 post_screencap，会多留一帧 cleanup_failed。
        self.jbt.jdc.escape_to_home = lambda *args, **kwargs: True

    def stub_board(self, names):
        """棋盘占用桩（P-160 后 run() 落手前必读棋盘）：初始全空，落手即占。"""
        board = {"state": ["empty"] * 9}
        pending = {"cells": []}

        def drop_point(cells, centers):
            pending["cells"] = list(cells or [])
            return (10, 10)

        def on_swipe(*args):
            for index in pending["cells"]:
                board["state"][index] = "occupied"

        self.jbt.read_board_occupancy = lambda context, roi: list(board["state"])
        self.jbt.drop_point_for_cells = drop_point
        self.context.tasker.controller.on_swipe = on_swipe
        self.board = board

    def script_slots(self, frames):
        """按帧序列返回候选格；序列用完后重复最后一帧。"""
        state = {"k": 0}

        def fake(context, image, roi):
            index = min(state["k"], len(frames) - 1)
            state["k"] += 1
            return frames[index]

        self.jbt.scan_candidate_slots = fake

    def script_counts(self, values, tail=None):
        """按序列返回上阵读数；序列用完后重复最后一个值，或指定 tail。"""
        state = {"k": 0}

        def fake(context):
            index = state["k"]
            state["k"] += 1
            if index < len(values):
                return values[index]
            if tail is not None:
                return tail
            return values[-1]

        self.jbt.read_team_count = fake


class ClearTeamTest(BuildTeamCase):
    def test_pool5_passes_when_count_zero(self):
        """池只有 5 人：候选区 5/6 格有卡也必须判清空成功。"""
        self.script_slots([make_slots(["A", "B", "C", "D", "E"])])
        self.script_counts([(0, 5)])

        result = self.jbt.clear_team(
            self.context, CLEAR_ROI, LIST_ROI, timeout=0.5
        )

        self.assertTrue(result)
        self.assertEqual([], self.frames)

    def test_count_nonzero_keeps_waiting(self):
        """上阵=3 时不许判清空成功，超时后返回 False。"""
        self.script_slots([make_slots(["A", "B", "C"])])
        self.script_counts([(3, 5)])

        result = self.jbt.clear_team(
            self.context, CLEAR_ROI, LIST_ROI, timeout=0.5
        )

        self.assertFalse(result)

    def test_count_none_is_not_cleared(self):
        """计数两次都读不到 → fail-closed：留帧 clear_unreadable 并返回 False。"""
        self.script_slots([make_slots([])])
        self.script_counts([(None, None)])

        result = self.jbt.clear_team(
            self.context, CLEAR_ROI, LIST_ROI, timeout=0.5
        )

        self.assertFalse(result)
        self.assertEqual(["clear_unreadable"], self.frames)

    def test_signature_must_be_stable(self):
        """候选区每帧都在变（A,B,A）→ 不许判清空成功。"""
        self.script_slots(
            [
                make_slots(["A", "B", "C"]),
                make_slots(["A", "B", "D"]),
                make_slots(["A", "B", "C"]),
            ]
        )
        self.script_counts([(0, 5)])

        result = self.jbt.clear_team(
            self.context, CLEAR_ROI, LIST_ROI, timeout=0.5
        )

        self.assertFalse(result)
        self.assertEqual([], self.frames)


class TeamCompleteTest(BuildTeamCase):
    def test_team_complete_requires_cap(self):
        self.assertFalse(self.jbt.team_complete(4, 5))
        self.assertTrue(self.jbt.team_complete(5, 5))

    def test_team_complete_none_count_is_failure(self):
        self.assertFalse(self.jbt.team_complete(None, 5))

    def test_team_complete_none_cap_is_failure(self):
        """cap 读不到就是失败：不许 or 5 兜底。"""
        self.assertFalse(self.jbt.team_complete(5, None))


class FinalVerifyTest(BuildTeamCase):
    TEAM = [{"name": name} for name in ("甲", "乙", "丙", "丁", "戊")]

    def _run_action(self):
        jbt = self.jbt
        jdc = jbt.jdc
        names = [character["name"] for character in self.TEAM]
        state = {"list_calls": 0, "count_calls": 0}

        jdc.load_jdc_state = lambda: None
        jdc.save_jdc_state = lambda: None
        jdc.jdc_preliminary = []
        jdc.find_character = lambda name: {"name": name}
        jbt.build_final_team = lambda *args, **kwargs: self.TEAM
        jbt.build_placement = lambda team, board=None: {
            "placed": [
                {
                    "character": character,
                    "anchor_r": index // 3,
                    "anchor_c": index % 3,
                    "cells": [index],
                }
                for index, character in enumerate(team)
            ]
        }
        jbt.build_grid_centers = lambda roi: [(10, 10)] * 9
        self.stub_board(names)
        jbt.wait_team_count_grow = lambda context, before: (True, before + 1, 5)

        def fake_visible(context, roi, timeout=None):
            state["list_calls"] += 1
            # 拖拽阶段（第 1 次 OCR + 每个待上阵角色 1 次）返回整队名单
            if state["list_calls"] <= 1 + len(names):
                return {
                    name: {"drag_point": (100, 100), "box": None}
                    for name in names
                }
            # 最终校验时：候选区只剩 1 个不在本队名单里的名字
            return {"路人": {"drag_point": (100, 100), "box": None}}

        jbt.scan_character_list_settled = fake_visible

        def fake_count(context):
            state["count_calls"] += 1
            if state["count_calls"] <= 1 + len(names):
                return (0, 5)
            return (None, None)

        jbt.read_team_count = fake_count
        self.script_slots([make_slots(names)])
        argv = types.SimpleNamespace(
            custom_action_param=json.dumps(
                {
                    "character_list_roi": LIST_ROI,
                    "formation_roi": FORMATION_ROI,
                    "clear_team_roi": CLEAR_ROI,
                }
            )
        )
        return jbt.JdcBuildTeam().run(self.context, argv)

    def test_final_verify_no_list_failopen(self):
        """计数读不到 + 候选区没有本队名字 → 不得 break 成功，且不许点清空。

        P-160 起口径：读数缺失是「不可判定」，重编前的清空会把用户摆好的
        队伍清掉，所以这条路径必须 0 次清空并直接 return False。
        """
        result = self._run_action()

        self.assertFalse(result)
        self.assertIn("team_count_unreadable", self.frames)
        # P-160：读数缺失不许触发清空（旧口径「至少点一次清空」已作废）
        self.assertEqual([], self.context.tasker.controller.clicks)
        self.assertNotEqual(
            self.jbt.jdc.jdc_phase, self.jbt.jdc.JDC_PHASE_ROUTE
        )


class DragCapUnreadableTest(BuildTeamCase):
    """P-150：拖拽循环判满必须同时读到「上阵 N」和容量 M。

    旧实现用 `count >= (cap or 5)`：容量读不到时按 5 判满，成立就打印
    「视为完成」并退出拖拽 —— 与 is_team_cleared / team_complete 的
    「读不到就是不可判定」口径冲突。本类覆盖容量读不到的三条路径。
    """

    TEAM = [{"name": name} for name in ("甲", "乙", "丙", "丁", "戊")]

    def _run_action(self, counts, tail):
        jbt = self.jbt
        jdc = jbt.jdc
        names = [character["name"] for character in self.TEAM]

        jdc.load_jdc_state = lambda: None
        jdc.save_jdc_state = lambda: None
        jdc.jdc_preliminary = []
        jdc.find_character = lambda name: {"name": name}
        jbt.build_final_team = lambda *args, **kwargs: self.TEAM
        jbt.build_placement = lambda team, board=None: {
            "placed": [
                {
                    "character": character,
                    "anchor_r": index // 3,
                    "anchor_c": index % 3,
                    "cells": [index],
                }
                for index, character in enumerate(team)
            ]
        }
        jbt.build_grid_centers = lambda roi: [(10, 10)] * 9
        self.stub_board(names)
        jbt.wait_team_count_grow = lambda context, before: (True, before + 1, 5)

        state = {"list_calls": 0}

        def fake_visible(context, roi, timeout=None):
            state["list_calls"] += 1
            # 第 1 次是编队前的整队扫描；之后候选区只剩路人，
            # 让拖拽循环进入「候选已无待上阵角色」分支。
            if state["list_calls"] == 1:
                return {
                    name: {"drag_point": (100, 100), "box": None}
                    for name in names
                }
            return {"路人": {"drag_point": (100, 100), "box": None}}

        jbt.scan_character_list_settled = fake_visible

        self.script_counts(counts, tail)
        self.script_slots([make_slots(names)])
        self.stdout = io.StringIO()
        argv = types.SimpleNamespace(
            custom_action_param=json.dumps(
                {
                    "character_list_roi": LIST_ROI,
                    "formation_roi": FORMATION_ROI,
                    "clear_team_roi": CLEAR_ROI,
                }
            )
        )
        with contextlib.redirect_stdout(self.stdout):
            result = jbt.JdcBuildTeam().run(self.context, argv)
        self.log = self.stdout.getvalue()
        return result

    def test_cap_none_after_reread_not_complete(self):
        """容量读不到两次 → 不判完成：没有「视为完成」，且明确说不可判定。"""
        result = self._run_action([(0, 5), (5, None), (5, None)], tail=(0, 5))

        self.assertFalse(result)
        self.assertNotIn("视为完成", self.log)
        self.assertIn("上阵容量读不到，拖拽完成度不可判定", self.log)

    def test_cap_none_reread_readable_completes(self):
        """容量 None → 重读拿到 5、计数 5 → 判完成并一路成功。"""
        result = self._run_action([(0, 5), (5, None), (5, 5)], tail=(5, 5))

        self.assertTrue(result)
        self.assertEqual([], self.frames)
        self.assertEqual(0, len(self.context.tasker.controller.clicks))
        self.assertIn("上阵=5/5，视为完成", self.log)

    def test_cap_none_twice_fails_iteration_and_saves_frame(self):
        """容量两次都读不到 → 留帧 + 判失败收手，且不产生任何清空动作。

        P-160：读数缺失不再走「清空重来」（那会把已摆好的队伍清掉）。
        序列：初始 (0,5) → 拖拽分支 (5,None)/(5,None) → 直接 return False。
        """
        result = self._run_action(
            [(0, 5), (5, None), (5, None)],
            tail=(5, 5),
        )

        self.assertEqual(["team_cap_unreadable"], self.frames)
        self.assertEqual([], self.context.tasker.controller.clicks)
        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
