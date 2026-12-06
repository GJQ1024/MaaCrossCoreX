# -*- coding: utf-8 -*-
"""P-223 离线回归：拖拽偶发没抓住卡 ≠ 游戏拒绝该格。

实机证据（.tmp/verify-1126/tasks/角斗场_20261126-191439/agent.log）：
- 19:15:25.828 「拖拽：拉 (794,325) -> (578,323) 占格=[3, 6]」→ 19:15:29.481
  「已确认上阵：拉 用时 3.66s」（同起点、同落点、同占格，成功）；
- 19:16:29.684 同一条拖拽 → 19:16:36.188（6.9s）「落位被游戏拒绝……棋盘无变化」；
- 19:16:36 「重排：拉 在真实棋盘上没有合法落点，跳过」→ 19:16:49「计划落点不可用，
  按真实棋盘重排（第1次）：[]」→ 19:16:50「第1次编队失败，清空重来」；
- 19:17:06.055 同一拖拽 → 19:17:09.653「已确认上阵：拉 用时 3.61s」
  ⇒ 格子本身合法，是拖拽偶发没抓住卡。

本文件覆盖三条：
1) 同格连续 2 次无变化仍原格重试（「拖拽疑似未生效，原格重试 N/2」），
   第 3 次同格无变化才判「格位被拒」并拉黑该格；
2) 真实棋盘上排不下的角色先用「剩余候选」换人替补（「换人替补：X → Y」），
   替补也排不下才清空重来；清空重来计数并在达上限时 diag.fail；
3) blocked_cells 按轮清零（上一轮拉黑的格在下一轮重新可用）。

红/绿对照：环境变量 JDC_BUILD_TEAM_SRC 可指向改前备份，旧实现下本文件应当红。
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

LIST_ROI = [775, 88, 483, 591]
CLEAR_ROI = [51, 554, 80, 68]
FORMATION_ROI = [191, 169, 465, 462]
CENTERS = [
    (269, 246), (424, 246), (580, 246),
    (269, 400), (424, 400), (580, 400),
    (269, 554), (424, 554), (580, 554),
]

# 一纵双格（buffPattern 里 2 在 (0,1)/(1,1) ⇒ 相对中心 (-1,0)/(0,0)，竖向两格）
VERTICAL = {
    "name": "竖二",
    "dps": 120,
    "buff": 0,
    "buffPattern": [[0, 2, 0], [0, 2, 0], [0, 0, 0]],
}

SINGLE_1 = {
    "name": "单甲",
    "dps": 50,
    "buff": 0,
    "buffPattern": [[0, 0, 0], [0, 2, 0], [0, 0, 0]],
}
SINGLE_2 = {
    "name": "单乙",
    "dps": 45,
    "buff": 0,
    "buffPattern": [[0, 0, 0], [0, 2, 0], [0, 0, 0]],
}
SINGLE_3 = {
    "name": "单丙",
    "dps": 40,
    "buff": 0,
    "buffPattern": [[0, 0, 0], [0, 2, 0], [0, 0, 0]],
}
SINGLE_4 = {
    "name": "单丁",
    "dps": 35,
    "buff": 0,
    "buffPattern": [[0, 0, 0], [0, 2, 0], [0, 0, 0]],
}
# 「剩余」里的替补（也是单格，能顶替竖向 2 格角色腾出的位置）
SUBSTITUTE = {
    "name": "单替",
    "dps": 30,
    "buff": 0,
    "buffPattern": [[0, 0, 0], [0, 2, 0], [0, 0, 0]],
}

# 编队入口要求「当前可见角色 ≥ 5」
TEAM = [dict(VERTICAL), dict(SINGLE_1), dict(SINGLE_2), dict(SINGLE_3), dict(SINGLE_4)]
CAP = 5


def _install_maa_stub():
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
    _install_maa_stub()
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    spec = importlib.util.spec_from_file_location(
        "jdc_build_team_drag_grab_under_test", str(BUILD_TEAM_SRC)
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
    """收全量日志；on_record 用于在指定日志出现时翻转假棋盘（测试用）。"""

    def __init__(self, on_record=None):
        super().__init__(level=logging.DEBUG)
        self.records = []
        self.on_record = on_record

    def emit(self, record):
        self.records.append(record)
        if self.on_record is not None:
            try:
                self.on_record(record.getMessage())
            except Exception:
                pass


def empty_board():
    return ["empty"] * 9


def board_with(indices):
    board = empty_board()
    for index in indices:
        board[index] = "occupied"
    return board


class BoardModel:
    """假棋盘：可指定初始占用，并按次数 / 回调拒绝落位（棋盘逐格不变、上阵数不涨）。"""

    def __init__(self, occupied=(), reject_swipes=(), reject_always=False):
        self.board = board_with(list(occupied))
        self.reject_swipes = set(reject_swipes)
        self.reject_always = reject_always
        self.reject_gate = None
        self.swipe_no = 0
        self.rejected = []
        self.cells_seen = []
        self.violations = []
        self.pending_cells = []
        self.points = {}
        self.count = 0

    def recount(self):
        self.count = sum(
            1
            for cells in self.cells_seen
            if all(self.board[index] == "occupied" for index in cells)
        )

    def read(self, context, roi):
        return list(self.board)

    def on_swipe(self, sx, sy, tx, ty, duration):
        self.swipe_no += 1
        cells = list(self.points.get((tx, ty), self.pending_cells))
        reject = self.reject_always or self.swipe_no in self.reject_swipes
        if self.reject_gate is not None and self.reject_gate(self.swipe_no):
            reject = True
        if reject:
            self.rejected.append(list(cells))
            return
        if any(self.board[index] == "occupied" for index in cells):
            self.violations.append(list(cells))
        for index in cells:
            self.board[index] = "occupied"
        self.cells_seen.append(list(cells))
        self.recount()


class DragRetryCase(unittest.TestCase):
    def setUp(self):
        self.jbt = load_build_team()
        self.jbt.time = FakeClock()
        self.context = FakeContext()
        self.frames = []
        self.jbt.save_frame = lambda ctx, tag: self.frames.append(tag)
        self.jbt.screencap = lambda ctx: object()
        self.diag = Recorder()
        self.jbt.diag = self.diag
        self.handler = LogCapture()
        self.logger = self.jbt.log
        self.logger.addHandler(self.handler)
        self.saved_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.addCleanup(self._restore_logging)
        self.clear_calls = []

    def _restore_logging(self):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.saved_level)

    @property
    def log(self):
        return "\n".join(record.getMessage() for record in self.handler.records)

    def attach_board(self, model):
        self.model = model
        self.jbt.read_board_occupancy = model.read
        real = self.jbt.drop_point_for_cells

        def record_cells(cells, centers):
            point = real(cells, centers)
            model.pending_cells = list(cells or [])
            model.points[tuple(point)] = list(cells or [])
            return point

        self.jbt.drop_point_for_cells = record_cells
        controller = self.context.tasker.controller

        def on_swipe(sx, sy, tx, ty, duration):
            model.on_swipe(sx, sy, tx, ty, duration)

        controller.on_swipe = on_swipe

    def run_action(self, team, pool=(), model=None, cap=CAP, count_reader=None):
        jbt = self.jbt
        jdc = jbt.jdc
        roster_chars = [dict(c) for c in team] + [dict(c) for c in pool]
        by_name = {character["name"]: character for character in roster_chars}

        _missing = object()
        _names = (
            "load_jdc_state",
            "save_jdc_state",
            "jdc_preliminary",
            "find_character",
            "JDC_TAG_LABELS",
            "jdc_route_scores",
            "jdc_route_tags",
            "jdc_route_names",
        )
        _saved = {name: getattr(jdc, name, _missing) for name in _names}

        def _restore_jdc():
            for name, value in _saved.items():
                if value is _missing:
                    try:
                        delattr(jdc, name)
                    except AttributeError:
                        pass
                else:
                    setattr(jdc, name, value)

        self.addCleanup(_restore_jdc)

        jdc.load_jdc_state = lambda: None
        jdc.save_jdc_state = lambda: None
        jdc.jdc_preliminary = []
        jdc.find_character = lambda name: by_name.get(name)
        jbt.build_final_team = lambda *args, **kwargs: [dict(c) for c in team]
        jbt.build_grid_centers = lambda roi: list(CENTERS)
        jbt.calculate_tag_route = lambda final_team: (
            {"extra": 0, "dot": 0, "ret": 0, "aoe": 0},
            [],
        )
        jdc.JDC_TAG_LABELS = {}
        jdc.jdc_route_scores = {}
        jdc.jdc_route_tags = []
        jdc.jdc_route_names = []

        roster = {
            character["name"]: {"drag_point": (855, 156), "box": None}
            for character in roster_chars
        }
        jbt.scan_character_list_settled = (
            lambda context, roi, timeout=None: dict(roster)
        )
        jbt.scan_candidate_slots = lambda context, image, roi: []

        model = model or BoardModel()
        jbt.clear_team = lambda *args, **kwargs: self.clear_calls.append(1) or True
        if count_reader is None:
            count_reader = lambda context: (model.count, cap)
        jbt.read_team_count = count_reader
        self.attach_board(model)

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
        return result, model


# ============================================================
# ① 同格无变化：先原格重试，第 3 次才判「格位被拒」
# ============================================================


class SameCellRetryVerdictTest(DragRetryCase):
    def test_retry_allowed_for_first_two_no_change_attempts(self):
        allowed = self.jbt.same_cell_retry_allowed
        self.assertTrue(allowed(1), "第 1 次同格无变化应原格重试")
        self.assertTrue(allowed(2), "第 2 次同格无变化应原格重试")
        self.assertFalse(allowed(3), "连续第 3 次同格无变化必须判「格位被拒」")
        self.assertFalse(allowed(0))

    def test_same_cell_retry_limit_is_two(self):
        self.assertEqual(2, self.jbt.JDC_SAME_CELL_DRAG_RETRY_MAX)


class DragNotGrabbedRetryTest(DragRetryCase):
    def test_two_no_change_attempts_retry_same_cell_then_succeed(self):
        """同格连续 2 次无变化 → 仍原格重拖，第 3 次成功（不拉黑、不换格）。"""
        model = BoardModel(reject_swipes=(1, 2))
        result, model = self.run_action(TEAM, model=model)

        self.assertTrue(result, self.log)
        self.assertEqual(2, len(model.rejected), self.log)
        self.assertEqual(
            model.rejected[0], model.rejected[1], "前两次重试必须落在同一占格"
        )
        self.assertEqual(
            model.rejected[0], model.cells_seen[0], "第 3 次应在同一格成功"
        )
        self.assertIn("拖拽疑似未生效", self.log)
        self.assertIn("原格重试 1/2", self.log)
        self.assertIn("原格重试 2/2", self.log)
        self.assertNotIn("格位被拒", self.log)
        self.assertNotIn("第1次编队失败", self.log)

    def test_third_no_change_marks_cell_blocked_and_switches(self):
        """连续 3 次同格无变化 → 判「格位被拒」并换格。"""
        model = BoardModel(reject_swipes=(1, 2, 3))
        result, model = self.run_action(TEAM, model=model)

        self.assertTrue(result, self.log)
        self.assertEqual(3, len(model.rejected), self.log)
        self.assertEqual(
            1,
            len({tuple(cells) for cells in model.rejected}),
            "前 3 次必须是同一占格（同格重试），%s" % (model.rejected,),
        )
        self.assertIn("格位被拒", self.log)
        self.assertIn("本轮拉黑该格", self.log)
        self.assertNotEqual(
            model.rejected[0], model.cells_seen[0], "判不可用后必须换格"
        )
        self.assertNotIn("第1次编队失败", self.log)


# ============================================================
# ② 排不下先换人替补，替补也排不下才清空重来
# ============================================================


class SubstitutePlanTest(DragRetryCase):
    def test_substitute_replaces_unplaceable_character(self):
        board = board_with([1, 3, 5, 7])
        plan, team_after, substitutions = self.jbt.substitute_plan(
            [dict(VERTICAL)], board, None, [dict(SUBSTITUTE)]
        )
        self.assertEqual([("竖二", "单替")], substitutions)
        self.assertEqual(["单替"], [c["name"] for c in team_after])
        self.assertEqual(1, len(plan), "替补必须真的能排下")

    def test_substitute_needs_a_pool(self):
        board = board_with([1, 3, 5, 7])
        plan, team_after, substitutions = self.jbt.substitute_plan(
            [dict(VERTICAL)], board, None, []
        )
        self.assertEqual([], substitutions)
        self.assertEqual(["竖二"], [c["name"] for c in team_after])
        self.assertEqual([], plan)

    def test_substitute_that_cannot_fit_keeps_original_team(self):
        board = board_with(range(9))
        plan, team_after, substitutions = self.jbt.substitute_plan(
            [dict(VERTICAL)], board, None, [dict(SUBSTITUTE)]
        )
        self.assertEqual([], substitutions)
        self.assertEqual(["竖二"], [c["name"] for c in team_after])
        self.assertEqual([], plan)

    def test_blocked_cells_count_as_unavailable(self):
        # 空棋盘上竖二排得下，但这一格被本轮拉黑后它就排不下了
        board = empty_board()
        unplaceable = self.jbt.unplaceable_characters(
            [dict(VERTICAL)], board, {1, 4, 7, 0, 3, 6, 2, 5, 8}
        )
        self.assertEqual(["竖二"], [c["name"] for c in unplaceable])
        self.assertEqual([], self.jbt.unplaceable_characters([dict(VERTICAL)], board))

    def test_apply_substitutions_keeps_team_order(self):
        team = [dict(VERTICAL), dict(SINGLE_1)]
        after = self.jbt.apply_substitutions(
            team, [("竖二", "单替")], [dict(SUBSTITUTE), dict(SINGLE_1)]
        )
        self.assertEqual(["单替", "单甲"], [c["name"] for c in after])


class SubstituteBeforeClearTest(DragRetryCase):
    def test_substitute_avoids_clearing_the_team(self):
        """竖向 2 格角色在真实棋盘上排不下 → 用「剩余」替补顶上，不清空。"""
        model = BoardModel(occupied=(1, 3, 5, 7))
        result, model = self.run_action(TEAM, pool=(SUBSTITUTE,), model=model)

        self.assertTrue(result, self.log)
        self.assertEqual([], self.clear_calls, "有替补时不该清空整队")
        self.assertIn("换人替补：竖二 → 单替", self.log)
        self.assertNotIn("第2次编队", self.log)
        self.assertNotIn("第1次编队失败", self.log)
        self.assertEqual(CAP, model.count, self.log)


# ============================================================
# ③ blocked_cells 按轮清零 + 清空重来计数
# ============================================================


class BlockedCellsPerRoundTest(DragRetryCase):
    def test_blocked_cells_are_cleared_when_a_new_round_starts(self):
        gate = {"reject": True}

        def flip(message):
            if "第2次编队" in message:
                gate["reject"] = False

        self.handler.on_record = flip
        model = BoardModel()
        model.reject_gate = lambda swipe_no: gate["reject"]
        result, model = self.run_action(TEAM, model=model)

        self.assertIn("第1次编队失败", self.log, "第 1 轮应先失败，才谈得上按轮清零")
        self.assertIn("本轮拉黑格已清零", self.log)
        self.assertTrue(result, self.log)
        self.assertEqual(
            model.rejected[0],
            model.cells_seen[0],
            "上一轮拉黑的格在下一轮必须重新可用",
        )
        self.assertGreater(
            len({tuple(cells) for cells in model.rejected}),
            1,
            "第 1 轮应该在换格（拉黑多格）",
        )

    def test_clear_restart_is_counted_and_capped(self):
        model = BoardModel(reject_always=True)
        result, model = self.run_action(
            TEAM, model=model, count_reader=lambda context: (3, CAP)
        )

        self.assertFalse(result, "清空重来到上限必须显式失败")
        cap = self.jbt.JDC_CLEAR_RESTART_MAX
        self.assertGreaterEqual(cap, 2)
        # 有 1 次是编队前「上阵=3，先清空队伍」的首轮清场（不是重来），
        # 其余 cap 次才是「清空重来」；用尽后必须停手，不能无限清空。
        self.assertEqual(cap + 1, len(self.clear_calls), "清空次数必须计到上限为止")
        self.assertIn("清空重来计数：第1/%s次" % (cap,), self.log)
        self.assertIn("清空重来已达上限", self.log)
        self.assertIn(
            "编队清空重来", [call[1][0] for call in self.diag.of("fail")]
        )


if __name__ == "__main__":
    unittest.main()
