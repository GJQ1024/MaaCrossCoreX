# -*- coding: utf-8 -*-
"""P-160 离线回归：读数缺失不许变成「清空队伍」。

背景（已取证）：1.0.5 工作树里 cap/上阵计数任一读不到时，编队循环置 failed 后
break，下一轮 retry>1 分支无条件点「清空队伍」；6 轮后 return False 时队伍已被
清空。用户报的「多格角色编不起来 / 5/5 后又变 0/5」与该形态吻合。

本文件的判据（lead 已定，不许放宽）：
1) cap 或上阵计数读不到 → 留帧 + warn + return False，且一次清空动作都没有；
2) retry>1 要清空时先读上阵数：已经 = 0 就不点；读不到也不点（fail-closed）；
3) team_complete(count, cap) 判据一字不改（cap 未知不许按 5 处理、
   不许改成「上阵人数 + 候选剩余」软判据）。

红/绿对照：环境变量 JDC_BUILD_TEAM_SRC 可指向改前备份
（b/.tmp/rt-hardening/agent/jdc_build_team.py），默认指向工作树 agent/。
"""

from __future__ import annotations

import importlib.util
import inspect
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
CAPACITY = 6
STRANGER = "路人"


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
        "jdc_build_team_p160_under_test", str(BUILD_TEAM_SRC)
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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


class Recorder:
    """记录 diag 调用（不写盘、不刷面板），断言「通知了什么、什么级别」。"""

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


def make_slots(names, capacity=CAPACITY):
    slots = []
    for index in range(capacity):
        raw = names[index] if index < len(names) else ""
        slots.append({"raw": raw, "name": raw or None, "box": None,
                      "slot": {"drag_point": (0, 0)}})
    return slots


class NoDestructiveClearCase(unittest.TestCase):
    """整条 JdcBuildTeam.run 跑起来；clear_team 换成计数器，不点任何按钮。"""

    TEAM = [{"name": name} for name in ("甲", "乙", "丙", "丁", "戊")]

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
        self.diag = Recorder()
        self.jbt.diag = self.diag
        self.clear_calls = []
        self.jbt.clear_team = self._fake_clear
        self.saved_max_retry = self.jbt.JDC_BUILD_MAX_RETRY
        self.names = [character["name"] for character in self.TEAM]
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

    # ------------------------------------------------------------ 假设备

    def _fake_clear(self, context, roi, list_roi, timeout=None):
        self.clear_calls.append((tuple(roi), list_roi))
        return True

    def script_visible(self, frames):
        """按帧序列返回候选名单；序列用完后重复最后一帧。"""
        state = {"k": 0}

        def fake(context, roi, timeout=None):
            index = min(state["k"], len(frames) - 1)
            state["k"] += 1
            return frames[index]

        self.jbt.scan_character_list_settled = fake

    def script_counts(self, values, tail=None):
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

    def roster(self):
        return {name: {"drag_point": (100, 100), "box": None} for name in self.names}

    def strangers(self):
        return {STRANGER: {"drag_point": (100, 100), "box": None}}

    def run_action(self):
        jbt = self.jbt
        jdc = jbt.jdc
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
        self.stub_board(self.names)
        jbt.wait_team_count_grow = lambda context, before: (True, before + 1, 5)
        self.jbt.scan_candidate_slots = lambda context, image, roi: make_slots(self.names)
        argv = types.SimpleNamespace(
            custom_action_param=json.dumps(
                {
                    "character_list_roi": LIST_ROI,
                    "formation_roi": FORMATION_ROI,
                    "clear_team_roi": CLEAR_ROI,
                }
            )
        )
        result = jbt.JdcBuildTeam().run(self.context, argv)
        self.log = "\n".join(
            record.getMessage() for record in self.handler.records
        )
        return result

    # ------------------------------------------------------------ 断言工具

    def assertNeverCleared(self):
        self.assertEqual([], self.clear_calls, "clear_team 被调用了")
        self.assertEqual([], self.context.tasker.controller.clicks,
                         "点了屏幕（清空按钮所在位置）")

    def warn_notifies(self):
        return [call for call in self.diag.of("notify") if call[2].get("level") == "warn"]


class UnreadableTest(NoDestructiveClearCase):
    def test_cap_unreadable_never_clears(self):
        """容量两次读不到 → 留帧 + warn + return False，0 次清空。"""
        self.script_visible([self.roster(), self.strangers()])
        self.script_counts([(0, 5), (5, None), (5, None)], tail=(0, 5))

        result = self.run_action()

        self.assertFalse(result)
        self.assertNeverCleared()
        self.assertEqual(["team_cap_unreadable"], self.frames)
        self.assertIn("上阵容量读不到", self.log)
        self.assertNotIn("第2次编队", self.log)
        warns = self.warn_notifies()
        self.assertTrue(warns, "缺 diag.notify(warn)")
        self.assertIn("本轮按失败处理", warns[0][1][0])
        self.assertTrue(self.diag.of("fail"))

    def test_count_unreadable_never_clears(self):
        """上阵计数两次读不到 → 同样 0 次清空。"""
        self.script_visible([self.roster(), self.strangers()])
        self.script_counts([(0, 5), (None, None)], tail=(None, None))

        result = self.run_action()

        self.assertFalse(result)
        self.assertNeverCleared()
        self.assertEqual(["team_cap_unreadable"], self.frames)
        self.assertTrue(self.warn_notifies())

    def test_final_verify_unreadable_never_clears(self):
        """拖拽都成功、最终校验读数读不到 → 0 次清空（最终 fail-closed 判据不动）。

        最终校验仍按原样留帧 + 判失败；随后 retry>1 的「清空前先读上阵数」
        读到 None → 不点清空，直接放弃本轮。
        """
        self.script_visible([self.roster()])
        self.script_counts(
            [(0, 5), (0, 5), (1, 5), (2, 5), (3, 5), (4, 5), (None, None)],
            tail=(None, None),
        )

        result = self.run_action()

        self.assertFalse(result)
        self.assertNeverCleared()
        self.assertEqual(["team_count_unreadable", "retry_clear_unreadable"],
                         self.frames)
        self.assertIn("编队判失败", self.log)
        self.assertIn("不点清空", self.log)
        self.assertTrue(self.warn_notifies())


class RetryClearTest(NoDestructiveClearCase):
    def test_retry_skips_clear_when_already_empty(self):
        """retry>1 且读到的上阵=0 → 不点清空，直接重摆。"""
        self.jbt.JDC_BUILD_MAX_RETRY = 2
        self.script_visible([self.roster()] * 6 + [self.strangers()])
        self.script_counts(
            [(0, 5)] * 6 + [(3, 5), (0, 5), (0, 5)], tail=(0, 5)
        )

        result = self.run_action()

        self.assertFalse(result)
        self.assertNeverCleared()
        self.assertIn("第2次编队", self.log)
        self.assertIn("上阵已是 0", self.log)
        self.assertNotIn("第2次编队前清空失败", self.log)

    def test_retry_with_nonzero_count_still_clears(self):
        """上阵>0 时仍然要清空（不是把清空整个关掉）。"""
        self.jbt.JDC_BUILD_MAX_RETRY = 2
        self.script_visible([self.roster()] * 6 + [self.strangers()])
        self.script_counts(
            [(0, 5)] * 6 + [(3, 5), (2, 5), (0, 5)], tail=(0, 5)
        )

        result = self.run_action()

        self.assertFalse(result)
        self.assertEqual(1, len(self.clear_calls))
        self.assertEqual((tuple(CLEAR_ROI), LIST_ROI), self.clear_calls[0])

    def test_retry_unreadable_count_never_clears(self):
        """retry>1 且上阵读数读不到 → 不猜着点清空，本轮放弃。"""
        self.jbt.JDC_BUILD_MAX_RETRY = 2
        self.script_visible([self.roster()] * 6 + [self.strangers()])
        self.script_counts(
            [(0, 5)] * 6 + [(3, 5), (None, None), (None, None)], tail=(None, None)
        )

        result = self.run_action()

        self.assertFalse(result)
        self.assertNeverCleared()
        self.assertIn("retry_clear_unreadable", self.frames)


class SuccessPathTest(NoDestructiveClearCase):
    def test_success_never_clears(self):
        """正常成功路径：一次 clear_team 都不该被调用（回归）。"""
        self.script_visible([self.roster()])
        self.script_counts(
            [(0, 5), (0, 5), (1, 5), (2, 5), (3, 5), (4, 5), (5, 5)], tail=(5, 5)
        )

        result = self.run_action()

        self.assertTrue(result)
        self.assertNeverCleared()
        self.assertEqual([], self.frames)
        self.assertIn("编队成功", self.log)


class CriteriaUnchangedTest(NoDestructiveClearCase):
    def test_team_complete_expression_is_fail_closed(self):
        """判据一字不改：cap 未知不许按 5，禁止软判据。"""
        source = inspect.getsource(self.jbt.team_complete)
        compact = "".join(source.split())
        self.assertIn("countisnotNone", compact)
        self.assertIn("capisnotNone", compact)
        self.assertIn("count>=cap", compact)
        self.assertNotIn("or5", compact)
        self.assertNotIn("JDC_TEAM_SIZE", source)
        self.assertFalse(self.jbt.team_complete(None, None))
        self.assertFalse(self.jbt.team_complete(5, None))
        self.assertFalse(self.jbt.team_complete(None, 5))
        self.assertFalse(self.jbt.team_complete(4, 5))
        self.assertFalse(self.jbt.team_complete(4, 6))
        self.assertTrue(self.jbt.team_complete(5, 5))
        self.assertTrue(self.jbt.team_complete(6, 5))


if __name__ == "__main__":
    unittest.main()
