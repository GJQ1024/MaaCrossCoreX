# -*- coding: utf-8 -*-
"""P-160 A1 离线回归：队伍已满员且摆位与计划一致时不动作。

用户口径（2026-11-24 答复 A1）：进编队页先读上阵数，已满员且与方案一致
就不动，否则主动清空一次再摆。改前 run() 只要「上阵 > 0」就先点清空，
每轮都把一整队清掉重摆，后面任一步读不到就会把好队白清掉。

判据（不许放宽）：
1) count/cap 都读到且 count >= cap → 才走「是否已在位」判定；
2) 棋盘读得到、名单够 5 人、摆位算得出、占格与计划完全一致 → 不动、
   return True，并照样写 jdc_route_*（否则后续推关拿不到路线）；
3) 判定不了（棋盘/名单/摆位任一缺失）→ 回到原来的「清空重摆」路径，
   不许猜成「已在位」；
4) 明确不一致 → 清空重摆（清空仍然是清空，不是把清空整个关掉）；
5) team_complete 判据一字不改。

红/绿对照：环境变量 JDC_BUILD_TEAM_SRC 可指向改前备份。
"""

from __future__ import annotations

import importlib.util
import json
import logging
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
CAPACITY = 5

FLAT = [[0, 0, 0], [0, 0, 0], [0, 0, 0]]
TWO_CELL = [[2, 0, 0], [2, 0, 0], [0, 0, 0]]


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
        "jdc_build_team_a1_under_test", str(BUILD_TEAM_SRC)
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_JDC_ATTRS = (
    "JDC_TAG_LABELS",
    "load_jdc_state",
    "save_jdc_state",
    "find_character",
    "jdc_preliminary",
    "jdc_route_scores",
    "jdc_route_tags",
    "jdc_route_names",
    "jdc_phase",
)

_DEFAULT_TAG_LABELS = {"extra": "额外", "dot": "持续", "ret": "反击", "aoe": "群体"}


def patch_jdc(case, module, saves):
    """隔离 jdc_state 单例：不读不写真实状态文件，标签表补齐四个键。

    总运行器里多个 test_jdc_*.py 共用同一个 jdc_state 模块，前面文件把
    JDC_TAG_LABELS 改成 {} 之类的改动会漏到后面（实测
    test_jdc_placement_eviction.py 就是这么泄漏的）。这里显式快照/恢复，
    并给 save_jdc_state 换成计数桩——测试绝不写用户的真实状态文件。
    """
    jdc = module.jdc
    missing = object()
    saved = {name: getattr(jdc, name, missing) for name in _JDC_ATTRS}

    def restore():
        for name, value in saved.items():
            if value is missing:
                try:
                    delattr(jdc, name)
                except AttributeError:
                    pass
            else:
                setattr(jdc, name, value)

    case.addCleanup(restore)
    labels = dict(getattr(jdc, "JDC_TAG_LABELS", None) or {})
    for key, text in _DEFAULT_TAG_LABELS.items():
        labels.setdefault(key, text)
    jdc.JDC_TAG_LABELS = labels
    jdc.load_jdc_state = lambda: None
    jdc.save_jdc_state = lambda: saves.append(True)
    jdc.find_character = lambda name: {"name": name}
    jdc.jdc_preliminary = []
    jdc.jdc_route_scores = {}
    jdc.jdc_route_tags = []
    jdc.jdc_route_names = []
    return jdc


class FakeClock:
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

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return self

    def wait(self):
        return self


class FakeContext:
    def __init__(self):
        self.tasker = types.SimpleNamespace(controller=FakeController())


class Recorder:
    """记录 diag 调用（不写盘、不刷面板）。"""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def record(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return None

        return record

    def of(self, name):
        return [call for call in self.calls if call[0] == name]


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


class SkipWhenAlreadyPlacedCase(unittest.TestCase):
    TEAM = [
        {"name": name, "buffPattern": FLAT}
        for name in ("甲", "乙", "丙", "丁", "戊")
    ]

    def setUp(self):
        self.jbt = load_build_team()
        self.saves = []
        self.jdc = patch_jdc(self, self.jbt, self.saves)
        self.jbt.time = FakeClock()
        self.context = FakeContext()
        self.frames = []
        self.jbt.save_frame = lambda ctx, tag: self.frames.append(tag)
        self.jbt.screencap = lambda ctx: object()
        self.diag = Recorder()
        self.jbt.diag = self.diag

        self.clear_calls = []
        self.jbt.clear_team = self._fake_clear

        self.saved_max_retry = self.jbt.JDC_BUILD_MAX_RETRY
        self.jbt.JDC_BUILD_MAX_RETRY = 0

        jdc = self.jbt.jdc
        jdc.load_jdc_state = lambda: None
        jdc.save_jdc_state = lambda: None
        jdc.jdc_preliminary = []
        jdc.find_character = lambda name: {
            "name": name,
            "buffPattern": FLAT,
        }

        self.roster = {
            character["name"]: {"drag_point": (100, 100), "box": None}
            for character in self.TEAM
        }
        self.jbt.scan_character_list_settled = lambda context, roi, timeout=None: dict(
            self.roster
        )
        self.jbt.build_final_team = lambda owned, size=5: list(self.TEAM)
        # 5 个单格角色按格 1..5（行优先）落位
        self.jbt.build_placement = lambda team, board=None: {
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

        self.board = ["empty"] * 9
        self.jbt.read_board_occupancy = lambda context, roi: list(self.board)
        self.count = (CAPACITY, CAPACITY)
        self.jbt.read_team_count = lambda context: self.count

        self.planned_calls = []

        # 改前版本没有这套判定：留着不 stub，让 run() 照旧走「先清空」，
        # 这样红对照能落到行为上（「clear_team 被调用了」），而不是 AttributeError。
        if hasattr(self.jbt, "team_already_as_planned"):

            original_planned = self.jbt.team_already_as_planned

            def recording_planned(*args, **kwargs):
                self.planned_calls.append(args)
                return original_planned(*args, **kwargs)

            self.jbt.team_already_as_planned = recording_planned

        self.handler = LogCapture()
        self.logger = self.jbt.log
        self.logger.addHandler(self.handler)
        self.saved_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.addCleanup(self._restore_logging)

    def _restore_logging(self):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.saved_level)

    def tearDown(self):
        self.jbt.JDC_BUILD_MAX_RETRY = self.saved_max_retry

    # ------------------------------------------------------------ 桩

    def _fake_clear(self, context, roi, list_roi, timeout=None):
        self.clear_calls.append((tuple(roi), list_roi))
        return False

    def occupy(self, cells):
        self.board = ["empty"] * 9
        for index in cells:
            self.board[index] = "occupied"

    def run_action(self):
        argv = types.SimpleNamespace(
            custom_action_param=json.dumps(
                {
                    "character_list_roi": LIST_ROI,
                    "formation_roi": FORMATION_ROI,
                    "clear_team_roi": CLEAR_ROI,
                }
            )
        )
        result = self.jbt.JdcBuildTeam().run(self.context, argv)
        self.log = "\n".join(
            record.getMessage() for record in self.handler.records
        )
        return result

    def assertNeverTouched(self):
        self.assertEqual([], self.clear_calls, "clear_team 被调用了")
        self.assertEqual([], self.context.tasker.controller.clicks,
                         "点了屏幕（清空按钮所在位置）")

    # ------------------------------------------------------------ 用例

    def test_full_board_matching_plan_skips_clear(self):
        """满员 + 占格与计划一致 → 不点清空、return True、路线照样写。"""
        self.occupy([0, 1, 2, 3, 4])

        result = self.run_action()

        # 先断言「没动队伍」：改前这里会先点清空，红对照就卡在这条。
        self.assertNeverTouched()
        self.assertTrue(result)
        self.assertIn("跳过清空重摆", self.log)
        dones = self.diag.of("done")
        self.assertTrue(dones, "缺 diag.done")
        self.assertIn("本轮不动作", dones[0][1][1])
        jdc = self.jbt.jdc
        self.assertEqual(jdc.JDC_PHASE_ROUTE, jdc.jdc_phase)
        self.assertEqual(
            [jdc.JDC_TAG_LABELS[key] for key in jdc.jdc_route_tags],
            list(jdc.jdc_route_names),
        )
        self.assertEqual(1, len(self.planned_calls), "判定没被调用")

    def test_full_board_different_plan_still_clears(self):
        """满员但占格与计划不一致 → 仍然清空重摆（不是把清空关掉）。"""
        self.occupy([0, 1, 2, 3, 5])

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(1, len(self.clear_calls))
        self.assertIn("摆位与计划不一致", self.log)
        self.assertIn("编队前清空失败", self.log)

    def test_unreadable_board_falls_back_to_clear(self):
        """棋盘读不到 → 不猜「已在位」，按原路清空重摆。"""
        self.board = None
        self.jbt.read_board_occupancy = lambda context, roi: None

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(1, len(self.clear_calls))
        self.assertIn("摆位与计划读不到可比", self.log)

    def test_not_full_skips_the_check_entirely(self):
        """未满员（3/5）→ 连判定都不做，直接清空重摆。"""
        self.count = (3, CAPACITY)
        self.occupy([0, 1, 2])

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(1, len(self.clear_calls))
        self.assertEqual([], self.planned_calls)

    def test_unreadable_count_keeps_old_behaviour(self):
        """上阵读数读不到 → 不进「已在位」判定（保持原来的清空兜底）。"""
        self.count = (None, None)
        self.occupy([0, 1, 2, 3, 4])

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(1, len(self.clear_calls))
        self.assertEqual([], self.planned_calls)


class PureFunctionTest(unittest.TestCase):
    def setUp(self):
        self.jbt = load_build_team()

    def test_plan_board_cells_expands_multi_cell_characters(self):
        """多格角色按实际占格展开：2 格竖排（锚点=图案中心组）→ 格 1 与格 4。"""
        character = {"name": "多格", "buffPattern": TWO_CELL}
        placement = {
            "placed": [
                {"character": character, "anchor_r": 1, "anchor_c": 1, "cells": []},
            ]
        }
        self.assertEqual([0, 3], self.jbt.plan_board_cells(placement))
        self.assertEqual([], self.jbt.plan_board_cells(None))
        self.assertEqual([], self.jbt.plan_board_cells({"placed": []}))

    def test_board_occupied_cells(self):
        self.assertIsNone(self.jbt.board_occupied_cells(None))
        self.assertEqual(
            [0, 2],
            self.jbt.board_occupied_cells(
                ["occupied", "empty", "occupied"] + ["empty"] * 6
            ),
        )
        self.assertEqual(
            [], self.jbt.board_occupied_cells(["empty"] * 9)
        )


class SaveRoutePlanTest(unittest.TestCase):
    def setUp(self):
        self.jbt = load_build_team()
        self.saved = []
        self.jdc = patch_jdc(self, self.jbt, self.saved)

    def test_save_route_plan_writes_state_and_returns_true(self):
        team = [{"name": "甲", "tag": {"aoe": 3.0}}]
        self.assertTrue(self.jbt.save_route_plan(team))
        self.assertEqual(1, len(self.saved))
        self.assertEqual(self.jdc.JDC_PHASE_ROUTE, self.jdc.jdc_phase)
        self.assertEqual(["aoe", "extra", "dot", "ret"], list(self.jdc.jdc_route_tags))


if __name__ == "__main__":
    unittest.main()
