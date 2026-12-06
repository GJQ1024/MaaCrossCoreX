# -*- coding: utf-8 -*-
"""P-160 A2 离线回归：容量读不到（上阵 5/None）时不许判「编队不符合」-> 清空重摆。

2026-11-25 实机（dist/B/logs/agent-20261125.log 23:58:09-23:59:5x）：
进编队页时棋盘是空的（6 张候选都在），agent 摆好 5 人后读成
「上阵=5/None」（容量那一半被 OCR 丢掉），旧判据 team_complete(5, None)
= False -> 每轮都判「编队不符合」-> 清空 6 次重摆 -> 放弃。用户看到的就是
「上阵 5/5 了还清空队伍、反复拖列表」。

判据（不许放宽）：
1) 容量读得到 -> 与 team_complete 同义（count >= cap）；
2) 容量读不到但目标人数已知 -> 只有 count >= target 才算到目标，
   4/None 不许当成满员；
3) count 读不到 -> 一律 False（fail-closed）；
4) team_complete 一字不改（cap 未知不许冒充满员）；
5) 5/None 且摆位与计划一致 -> 不点清空、return True；
   摆位不一致 / 未到目标 -> 仍然清空重摆（不是把清空关掉）；
6) 5/None 一路摆完 -> 最终校验判成功（不再清空重摆）。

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


class TeamAtTargetPureTest(unittest.TestCase):
    """纯函数：到目标判据 + team_complete 保持 fail-closed。"""

    def setUp(self):
        self.jbt = load_build_team()

    def test_cap_known_behaves_like_team_complete(self):
        self.assertTrue(self.jbt.team_at_target(5, 5, 5))
        self.assertTrue(self.jbt.team_at_target(6, 5, 5))
        self.assertFalse(self.jbt.team_at_target(4, 5, 5))

    def test_cap_unreadable_falls_back_to_target(self):
        """实机 5/None：容量读不到时按目标 5 人判，不许判成「不符合」。"""
        self.assertTrue(self.jbt.team_at_target(5, None, 5))
        self.assertFalse(self.jbt.team_at_target(4, None, 5))

    def test_unknown_count_is_fail_closed(self):
        self.assertFalse(self.jbt.team_at_target(None, None, 5))
        self.assertFalse(self.jbt.team_at_target(None, 5, 5))

    def test_no_cap_and_no_target_is_fail_closed(self):
        self.assertFalse(self.jbt.team_at_target(5, None, None))

    def test_team_complete_is_untouched(self):
        """容量未知不许冒充满员：team_complete 判据一字不改。"""
        self.assertTrue(self.jbt.team_complete(5, 5))
        self.assertFalse(self.jbt.team_complete(5, None))
        self.assertFalse(self.jbt.team_complete(None, 5))


class CapUnreadableRunTest(unittest.TestCase):
    """行为：上阵 5/None 时不清空、能判成功。"""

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
        self.addCleanup(self._restore_retry)

        jdc = self.jbt.jdc
        jdc.load_jdc_state = lambda: None
        jdc.save_jdc_state = lambda: None
        jdc.jdc_preliminary = []
        jdc.find_character = lambda name: {"name": name, "buffPattern": FLAT}

        self.roster = {
            character["name"]: {"drag_point": (100, 100 + 10 * index), "box": None}
            for index, character in enumerate(self.TEAM)
        }
        self.jbt.scan_character_list_settled = (
            lambda context, roi, timeout=None: dict(self.roster)
        )
        self.jbt.build_final_team = lambda owned, size=5: list(self.TEAM)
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

        self.occupied = set()
        self.jbt.read_board_occupancy = lambda context, roi: [
            "occupied" if index in self.occupied else "empty"
            for index in range(9)
        ]
        # 容量那一半永远读不到（实机 5/None 的同一现象）。
        self.jbt.read_team_count = lambda context: (len(self.occupied), None)

        centers = self.jbt.build_grid_centers(FORMATION_ROI)
        self.cell_points = {}
        for index in range(9):
            point = self.jbt.drop_point_for_cells([index], centers)
            self.cell_points[tuple(point)] = index

        self.swipes = []
        controller = self.context.tasker.controller
        self._drop_by_point = self.cell_points
        self.occupied_set = self.occupied
        self.swipe_log = self.swipes

        def post_swipe(sx, sy, tx, ty, duration=600):
            self.swipe_log.append((sx, sy, tx, ty))
            cell = self._drop_by_point.get((tx, ty))
            if cell is not None:
                self.occupied_set.add(cell)
            return controller

        controller.post_swipe = post_swipe

        self.handler = LogCapture()
        self.logger = self.jbt.log
        self.logger.addHandler(self.handler)
        self.saved_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.addCleanup(self._restore_logging)

    def _restore_retry(self):
        self.jbt.JDC_BUILD_MAX_RETRY = self.saved_max_retry

    def _restore_logging(self):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.saved_level)

    def _fake_clear(self, context, roi, list_roi, timeout=None):
        self.clear_calls.append((tuple(roi), list_roi))
        return False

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

    def occupy(self, cells):
        self.occupied.clear()
        self.occupied.update(cells)

    # ---------------------------------------------------------- 用例

    def test_full_team_with_unreadable_cap_skips_clear(self):
        """5/None + 摆位与计划一致 -> 不点清空、return True。"""
        self.occupy([0, 1, 2, 3, 4])

        result = self.run_action()

        self.assertEqual([], self.clear_calls, "5/None 又被清空了")
        self.assertTrue(result)
        self.assertIn("跳过清空重摆", self.log)
        dones = self.diag.of("done")
        self.assertTrue(dones, "缺 diag.done")
        self.assertIn("本轮不动作", dones[0][1][1])

    def test_mismatched_plan_still_clears_with_unreadable_cap(self):
        """5/None 但摆位不一致 -> 仍然清空重摆（不是把清空关掉）。"""
        self.occupy([0, 1, 2, 3, 5])

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(1, len(self.clear_calls))
        self.assertIn("摆位与计划不一致", self.log)

    def test_under_target_with_unreadable_cap_does_not_skip(self):
        """4/None 不许当满员：仍按未到目标清空重摆。"""
        self.occupy([0, 1, 2, 3])

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(1, len(self.clear_calls))
        self.assertNotIn("跳过清空重摆", self.log)

    def test_fill_five_with_unreadable_cap_succeeds(self):
        """一路摆满 5 人、容量始终读不到 -> 最终校验判成功，不再清空重摆。"""
        self.occupy([])

        result = self.run_action()

        self.assertTrue(result)
        self.assertEqual([], self.clear_calls, "5/None 摆完后又被清空")
        self.assertEqual(5, len(self.swipes))
        self.assertIn("容量读不到", self.log)
        self.assertIn("按完成处理", self.log)



if __name__ == "__main__":
    unittest.main()
