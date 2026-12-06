# -*- coding: utf-8 -*-
"""P-220 离线回归：落位被游戏拒绝时判「该格不可用」并换格重试。

实机（2026-11-26 17:22:56 run，dist/B/debug/on_error/2026.11.26-17.26.17.316_模拟军演_角斗场_编队_执行.png）：
第 5 人赤夕拖到最下排空格 9（578,554）——抓起成功（候选行出现六边形空位占位符
@(820,173)）、落点与空槽中心只差 2px、释放后棋盘逐像素 diff=0 ⇒ 游戏拒绝了这次落位。
旧实现把「上阵计数没 +1」一律当拖拽失败，于是同格同点重拖 2 次 → diag.fail →
整轮清空重摆 6 次，永远到不了 5/5。

本文件覆盖四件事：
1) 「最下排孤立单格」（左右都空、上面也空）在摆位里排最后手段；
2) 落位后棋盘逐格没变化 ⇒ 该格记进本轮不可用集合，换别的空格重试（不重拖同格）；
3) 换格重试有上限，用尽即显式失败，不会围着空格死循环；
4) 容量读不到时的完成判据不变（team_at_target 5/None 仍算到目标、team_complete 仍 fail-closed），
   即 P-160 A2 的定案不动；同时「上阵: 4」与「/5」被 OCR 拆成两框时要把容量读回来。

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

# 实机失败帧里「上阵: 4/5」的文字 bbox（像素实测：.tmp/measure_teamcount4.py）
TEAM_COUNT_TEXT_BOX = (47, 167, 145, 194)

# 一纵双格 + 三单格 = 5 格，留足空格给「换格重试」
SINGLE_A = {
    "name": "赤夕",
    "dps": 100,
    "buff": 0,
    "buffPattern": [[1, 1, 1], [1, 1, 2], [0, 0, 1]],
}
SINGLE_B = {
    "name": "洛贝拉",
    "dps": 90,
    "buff": 0,
    "buffPattern": [[0, 1, 1], [2, 1, 1], [0, 1, 1]],
}
SINGLE_C = {
    "name": "进行曲",
    "dps": 40,
    "buff": 0,
    "buffPattern": [[1, 1, 0], [1, 1, 2], [1, 0, 0]],
}
DOUBLE_A = {
    "name": "袅韵",
    "dps": 30,
    "buff": 0,
    "buffPattern": [[2, 1, 0], [2, 1, 1], [1, 1, 0]],
}
DOUBLE_B = {
    "name": "卡提那·联域",
    "dps": 50,
    "buff": 0,
    "buffPattern": [[1, 2, 0], [1, 2, 1], [1, 1, 0]],
}

# 编队入口要求「当前可见角色 ≥ 5」，所以假队伍也得凑 5 人
TEAM = [
    dict(DOUBLE_A),
    dict(DOUBLE_B),
    dict(SINGLE_A),
    dict(SINGLE_B),
    dict(SINGLE_C),
]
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
        "jdc_build_team_placement_retry_under_test", str(BUILD_TEAM_SRC)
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
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def empty_board():
    return ["empty"] * 9


def board_with(indices):
    board = empty_board()
    for index in indices:
        board[index] = "occupied"
    return board


class RetryModel:
    """假棋盘：指定次数的落位被游戏拒绝（棋盘逐格不变、上阵数不涨）。"""

    def __init__(self, occupied=(), reject_swipes=(), reject_always=False):
        self.board = board_with(list(occupied))
        self.reject_swipes = set(reject_swipes)
        self.reject_always = reject_always
        self.reads = []
        self.rejected = []
        self.cells_seen = []
        self.violations = []
        self.pending_cells = []
        self.points = {}
        self.count = 0

    def reset(self):
        self.board = empty_board()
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
        snapshot = list(self.board)
        self.reads.append(snapshot)
        return snapshot

    def on_swipe(self, sx, sy, tx, ty, duration):
        # 以落手点反查这次拖的是哪几个格（规划器会预览别的 entry 的落点）
        cells = list(self.points.get((tx, ty), self.pending_cells))
        # FakeController 已把本次落手记进 swipes，这里用它编号
        attempt = self.context_swipe_count
        if self.reject_always or attempt in self.reject_swipes:
            self.rejected.append(list(cells))
            return
        if any(self.board[index] == "occupied" for index in cells):
            self.violations.append(list(cells))
        for index in cells:
            self.board[index] = "occupied"
        self.cells_seen.append(list(cells))
        self.recount()


class RetryCase(unittest.TestCase):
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
            model.context_swipe_count = len(controller.swipes)
            model.on_swipe(sx, sy, tx, ty, duration)

        controller.on_swipe = on_swipe

    def run_action(self, team, board_model=None, cap=CAP):
        jbt = self.jbt
        jdc = jbt.jdc
        names = [character["name"] for character in team]
        by_name = {character["name"]: character for character in team}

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
        jbt.build_final_team = lambda *args, **kwargs: list(team)
        jbt.build_grid_centers = lambda roi: list(CENTERS)
        jbt.calculate_tag_route = lambda final_team: (
            {"extra": 0, "dot": 0, "ret": 0, "aoe": 0},
            [],
        )
        jdc.JDC_TAG_LABELS = {}
        jdc.jdc_route_scores = {}
        jdc.jdc_route_tags = []
        jdc.jdc_route_names = []

        roster = {name: {"drag_point": (855, 156), "box": None} for name in names}

        jbt.scan_character_list_settled = (
            lambda context, roi, timeout=None: dict(roster)
        )
        jbt.scan_candidate_slots = lambda context, image, roi: []

        model = board_model or RetryModel()
        jbt.clear_team = lambda *args, **kwargs: model.reset() or True
        jbt.read_team_count = lambda context: (model.count, cap)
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
# ① 最下排孤立单格 = 最后手段
# ============================================================


class IsolatedBottomCellTest(RetryCase):
    def test_single_bottom_cell_with_nothing_around_is_isolated(self):
        board = [False] * 9
        self.assertTrue(self.jbt.isolated_bottom_cell([6], board))
        self.assertTrue(self.jbt.isolated_bottom_cell([7], board))
        self.assertTrue(self.jbt.isolated_bottom_cell([8], board))

    def test_neighbour_or_above_removes_isolation(self):
        self.assertFalse(
            self.jbt.isolated_bottom_cell([8], board_with([7])), "左侧有人占"
        )
        self.assertFalse(
            self.jbt.isolated_bottom_cell([6], board_with([7])), "右侧有人占"
        )
        self.assertFalse(
            self.jbt.isolated_bottom_cell([8], board_with([5])), "上方有人占"
        )

    def test_only_single_cell_bottom_row_counts(self):
        self.assertFalse(self.jbt.isolated_bottom_cell([4], [False] * 9), "不是最后一行")
        self.assertFalse(self.jbt.isolated_bottom_cell([0], [False] * 9), "不是最后一行")
        self.assertFalse(
            self.jbt.isolated_bottom_cell([6, 7], [False] * 9), "多格不是孤立单格"
        )
        self.assertFalse(self.jbt.isolated_bottom_cell([], [False] * 9))

    def test_preferred_placement_puts_isolated_last(self):
        """孤立单格即使加成更高也排在后面（同档再比加成）。"""
        preferred = self.jbt.preferred_placement
        self.assertTrue(preferred(False, 10.0, None), "首个候选必须可选")
        self.assertFalse(preferred(True, 999.0, (False, 10.0)), "孤立格不许压过非孤立格")
        self.assertTrue(preferred(False, 11.0, (False, 10.0)), "非同类按加成分高下")
        self.assertFalse(preferred(False, 9.0, (False, 10.0)))
        self.assertTrue(preferred(False, 10.0, (True, 999.0)), "非孤立格优先于孤立格")

    def test_plan_never_puts_a_single_into_an_isolated_bottom_cell(self):
        """空格富余时单格不会落到「左右都空、上面也空」的最下排格。"""
        plan = self.jbt.plan_greedy([dict(SINGLE_A)], [False] * 9)
        self.assertEqual(1, len(plan))
        occupied = [False] * 9
        for entry in plan:
            self.assertFalse(
                self.jbt.isolated_bottom_cell(entry["cells"], occupied),
                "单格落到了最下排孤立格：%s" % (entry,),
            )
            for index in entry["cells"]:
                occupied[index] = True


# ============================================================
# ② 落位被拒 → 标记该格不可用 → 换格重试
# ============================================================


class PlacementRejectedRetryTest(RetryCase):
    def test_rejected_landing_marks_cell_and_retries_another(self):
        # P-223：同格无变化先当「拖拽没抓住卡」原样重拖 2 次，
        # 连续 3 次同格无变化才判「格位被拒」并换格。
        model = RetryModel(reject_swipes=(1, 2, 3))
        result, model = self.run_action(TEAM, model)

        self.assertEqual(3, len(model.rejected), self.log)
        self.assertIn("格位被拒", self.log)
        self.assertIn("原格重试 1/2", self.log)
        self.assertIn("原格重试 2/2", self.log)
        self.assertIn("换格", self.log)
        self.assertEqual(
            [tuple(model.rejected[0])] * 3,
            [tuple(cells) for cells in model.rejected[:3]],
            "前三次拒绝必须落在同一格（先当作拖拽没抓住卡）",
        )
        # 判「格位被拒」之后必须换格：后面的落手占格不能还是被拒的那格
        self.assertTrue(
            any(
                tuple(cells) != tuple(model.rejected[0])
                for cells in model.cells_seen[3:]
            ),
            self.log,
        )
        self.assertLessEqual(
            len(self.context.tasker.controller.swipes),
            CAP + self.jbt.JDC_SAME_CELL_DRAG_RETRY_MAX + 1,
            self.log,
        )
        self.assertEqual([], model.violations, "把角色落到了已占的格上")
        self.assertTrue(result, self.log)
        self.assertNotIn(
            "拖拽上阵",
            [call[1][0] for call in self.diag.of("fail")],
            "被游戏拒绝不该直接判「拖拽上阵」失败",
        )

    def test_rejected_landing_does_not_count_as_drag_failure(self):
        model = RetryModel(reject_swipes=(1,))
        result, _model = self.run_action(TEAM, model)

        self.assertTrue(result, self.log)
        self.assertNotIn("拖拽未生效", self.log)
        self.assertNotIn("第1次编队失败", self.log)


# ============================================================
# ③ 换格重试有上限，不会死循环
# ============================================================


class CellRetryLimitTest(RetryCase):
    def test_retry_is_bounded_when_every_landing_is_rejected(self):
        model = RetryModel(reject_always=True)
        result, model = self.run_action(TEAM, model)

        self.assertFalse(result, "每次落位都被拒绝时必须显式失败")
        max_rounds = self.jbt.JDC_BUILD_MAX_RETRY
        max_cell_tries = self.jbt.JDC_CELL_RETRY_MAX
        # P-223：每判一次「格位被拒」前，同格要先原样重拖
        # JDC_SAME_CELL_DRAG_RETRY_MAX 次，所以单轮上限 = 换格次数 × (1 + 原格重拖)。
        same_cell_tries = self.jbt.JDC_SAME_CELL_DRAG_RETRY_MAX
        self.assertLessEqual(
            len(self.context.tasker.controller.swipes),
            max_rounds * (max_cell_tries + 1) * (same_cell_tries + 1),
            "换格重试没有上限，可能围着空格死循环",
        )
        self.assertGreaterEqual(len(model.rejected), 2, "一次都没换格重试")
        self.assertIn("换格重试", self.log)
        # 至少真的换了格：被拒的占格不能全是同一个
        self.assertGreater(len({tuple(cells) for cells in model.rejected}), 1)

    def test_cell_retry_limit_is_small_and_positive(self):
        self.assertGreaterEqual(self.jbt.JDC_CELL_RETRY_MAX, 1)
        self.assertLessEqual(self.jbt.JDC_CELL_RETRY_MAX, 3)

    def test_blocked_cells_helper_marks_only_given_cells(self):
        board = board_with([0])
        merged = self.jbt.blocked_board(board, {6, 99})
        self.assertEqual(
            [True] + [False] * 5 + [True, False, False],
            merged,
        )
        self.assertIsNone(self.jbt.blocked_board(None, {0}))


# ============================================================
# ④ 容量读数 / 完成判据（P-160 A2 定案不动）
# ============================================================


class TeamCountParseTest(RetryCase):
    def test_parse_full_line(self):
        parse = self.jbt.parse_team_count
        self.assertEqual((4, 5), parse(["上阵: 4/5"]))
        self.assertEqual((4, 5), parse(["上阵：4／5"]))
        self.assertEqual((5, 5), parse(["战力: 40228", "上阵: 5/5"]))

    def test_parse_merges_split_boxes(self):
        """实机 11-26：容量「/5」偶尔被拆成单独一框。"""
        parse = self.jbt.parse_team_count
        self.assertEqual((4, 5), parse(["上阵: 4", "/5"]))
        self.assertEqual((4, 5), parse(["/5", "上阵: 4"]))

    def test_parse_without_capacity_still_reports_count(self):
        parse = self.jbt.parse_team_count
        self.assertEqual((4, None), parse(["上阵: 4"]))
        self.assertEqual((None, None), parse(["加成显示", "此面向敌"]))
        self.assertEqual((None, None), parse([]))

    def test_team_count_roi_covers_measured_text_box(self):
        left, top, right, bottom = TEAM_COUNT_TEXT_BOX
        x, y, width, height = self.jbt.JDC_TEAM_COUNT_ROI
        self.assertLessEqual(x, left - 5, "ROI 左界没收住「上阵」标签")
        self.assertGreaterEqual(x + width, right + 20, "ROI 右界没收住「/5」")
        self.assertLessEqual(y, top - 8, "ROI 上界切到文字")
        self.assertGreaterEqual(y + height, bottom + 8, "ROI 下界切到文字")

    def test_capacity_unreadable_verdict_is_unchanged(self):
        """P-160 A2：cap 读不到时 5 人即到目标，但 team_complete 仍 fail-closed。"""
        self.assertTrue(self.jbt.team_at_target(5, None, 5))
        self.assertTrue(self.jbt.team_at_target(5, 5, 5))
        self.assertFalse(self.jbt.team_at_target(4, None, 5))
        self.assertFalse(self.jbt.team_at_target(None, None, 5))
        self.assertFalse(self.jbt.team_complete(5, None))
        self.assertTrue(self.jbt.team_complete(5, 5))


if __name__ == "__main__":
    unittest.main()
