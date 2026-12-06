# -*- coding: utf-8 -*-
"""P-160 离线回归：多格角色落位按「占格矩形中心」落手，并被实机棋盘占用门控。

实机结论（2026-11-24 角斗场编队页，帧存 E:/MAA-screenshots/2026-11-24/角斗场编队/）：
1) 目标格被占 = 顶掉，不是拒绝：后落角色整只覆盖，被顶掉的角色整只回候选列表，
   上阵计数不变（1:1 替换）。旧实现只认「上阵数 +1」，于是顶掉 → 计数不动 →
   清空重来，用户看到的就是「顶掉别的角色、上不到 5/5」。
2) 落手点 = 占格矩形几何中心：纵向 2 格落两行交界线（y=323 = 第 1-2 行、
   y=477 = 第 2-3 行）；按左上格落手会随机偏上/偏下（e05 偏上、复原偏下）。
3) 9 格占用可只靠截图判定：空格 mean 37.3~61.6 / std 0.9~5.5，
   有角色的格 mean 114.0~169.3 / std 44.1~90.9；中间带判「未知」→ 整盘不可判定。

坐标约定：buffPattern 的 (1,1) 是卡片徽标中心，placement_cells(character, r, c)
表示「徽标中心落在第 (r,c) 格」时角色实际占的 9 格下标，落手点再取这些格的中心。

本文件用构造的占用矩阵覆盖：
- 单格落空位；多格跨两空位；多格目标含已占格 → 不许落手（改为重排）；
- 落位后棋盘显示被顶掉 → 按「没放上」处理（不盲信计数），进重排/显式失败；
- 读不到占用 → 立即 fail-closed，一次拖拽都不发。

红/绿对照：环境变量 JDC_BUILD_TEAM_SRC 可指向改前备份
（b/.tmp/jdc_build_team.pre-p160-2.py），旧实现下本文件应当红。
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
# 实机棋盘 ROI（1280x720 角斗场编队页）
FORMATION_ROI = [191, 169, 465, 462]
CENTERS = [
    (269, 246), (424, 246), (580, 246),
    (269, 400), (424, 400), (580, 400),
    (269, 554), (424, 554), (580, 554),
]
CAP = 5

# 实机账号池里的三类形状（buffPattern 与 agent/characters.json 一致）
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
# 横向 2 格：真实数据里没有，仅用于覆盖广谱换算
DOUBLE_ROW = {
    "name": "横格测试",
    "dps": 10,
    "buff": 0,
    "buffPattern": [[2, 2, 0], [1, 1, 1], [0, 0, 0]],
}

TEAM = [dict(DOUBLE_A), dict(DOUBLE_B), dict(SINGLE_A), dict(SINGLE_B), dict(SINGLE_C)]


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
        "jdc_build_team_eviction_under_test", str(BUILD_TEAM_SRC)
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


class BoardModel:
    """假棋盘：落手即占用；可选在第 N 次落手后顶掉先前已放的格。"""

    def __init__(self, occupied=(), fail_reads=False, evict_on_swipe=None,
                 shift_on_swipe=None):
        self.board = board_with(list(occupied))
        self.fail_reads = fail_reads
        self.evict_on_swipe = evict_on_swipe
        # 模拟「落手点与游戏实际落位差一格」：第 N 次落手的实际占格整体右移一格
        self.shift_on_swipe = shift_on_swipe
        self.reads = []
        self.swipe_cells = []
        self.cells_seen = []
        self.violations = []
        self.count = 0
        self.pending_cells = []

    def reset(self):
        self.board = empty_board()
        self.swipe_cells = []
        self.cells_seen = []
        self.count = 0

    def recount(self):
        """上阵数 = 棋盘上仍被完整占住的角色格数（重拖同一角色不虚增）。"""

        self.count = sum(
            1
            for cells in self.cells_seen
            if all(self.board[index] == "occupied" for index in cells)
        )

    def read(self, context, roi):
        if self.fail_reads:
            self.reads.append(None)
            return None
        snapshot = list(self.board)
        self.reads.append(snapshot)
        return snapshot

    def on_swipe(self, sx, sy, tx, ty, duration):
        cells = list(self.pending_cells)
        if self.shift_on_swipe == len(self.swipe_cells) + 1:
            cells = [index + 1 for index in cells]
        if any(self.board[index] == "occupied" for index in cells):
            self.violations.append(cells)
        for index in cells:
            self.board[index] = "occupied"
        self.swipe_cells.append(cells)
        if cells not in self.cells_seen:
            self.cells_seen.append(cells)
        self.recount()
        if self.evict_on_swipe == len(self.swipe_cells) and self.cells_seen:
            # 顶掉第一个放上去的角色：整只离场（实机 e09 观察）
            for index in self.cells_seen[0]:
                self.board[index] = "empty"
            self.recount()


class PlacementCase(unittest.TestCase):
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

    # ---------------------------------------------------------- 假设备装配

    def attach_board(self, model):
        self.model = model
        self.jbt.read_board_occupancy = model.read
        real = self.jbt.drop_point_for_cells

        def record_cells(cells, centers):
            model.pending_cells = list(cells or [])
            return real(cells, centers)

        self.jbt.drop_point_for_cells = record_cells
        self.context.tasker.controller.on_swipe = model.on_swipe

    def run_action(self, team, board_model=None, cap=CAP):
        jbt = self.jbt
        jdc = jbt.jdc
        names = [character["name"] for character in team]
        by_name = {character["name"]: character for character in team}

        # jdc_state 是模块级单例，同进程里的后续测试文件共用它。
        # 这里被改过的属性必须在用例结束时还原，否则会漏给别人
        # （2026-11-25 实测：JDC_TAG_LABELS 留成 {} 让 test_jdc_skip_complete_team 报 KeyError）。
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
        jbt.wait_team_count_grow = lambda context, before: (True, before + 1, cap)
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

        model = board_model or BoardModel()
        # 真机清空队伍会把棋盘清干净；假棋盘也要清，否则重编读到的仍是上一轮占用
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
# 纯函数：占格 / 落手点 / 占用判定
# ============================================================

class PlacementMathTest(PlacementCase):
    def test_single_cell_drop_point_is_cell_center(self):
        # 赤夕徽标里自己的格在 (1,2)，徽标中心落 (1,0) → 占 (1,1)
        cells = self.jbt.placement_cells(SINGLE_A, 1, 0)
        self.assertEqual([4], cells)
        self.assertEqual((424, 400), self.jbt.drop_point_for_cells(cells, CENTERS))

    def test_vertical_pair_drop_point_is_row_boundary(self):
        """纵向 2 格落两行交界线——实机把袅韵落在 (269,323) 占 (0,0)+(1,0)。"""
        cells = self.jbt.placement_cells(DOUBLE_A, 1, 1)
        self.assertEqual([0, 3], cells)
        self.assertEqual((269, 323), self.jbt.drop_point_for_cells(cells, CENTERS))

        lower = self.jbt.placement_cells(DOUBLE_A, 2, 1)
        self.assertEqual([3, 6], lower)
        self.assertEqual((269, 477), self.jbt.drop_point_for_cells(lower, CENTERS))

    def test_horizontal_pair_drop_point_is_column_boundary(self):
        cells = self.jbt.placement_cells(DOUBLE_ROW, 2, 2)
        self.assertEqual([4, 5], cells)
        self.assertEqual((502, 400), self.jbt.drop_point_for_cells(cells, CENTERS))

    def test_drop_point_never_left_top_cell_for_multi_cell(self):
        cells = self.jbt.placement_cells(DOUBLE_A, 1, 1)
        point = self.jbt.drop_point_for_cells(cells, CENTERS)
        self.assertNotIn(point, [CENTERS[index] for index in cells])

    def test_cell_state_thresholds_follow_device_samples(self):
        state = self.jbt.cell_state_from_stats
        # 实机空格的实测样本
        self.assertEqual("empty", state(41.9, 1.5))
        self.assertEqual("empty", state(59.4, 5.0))
        self.assertEqual("empty", state(37.3, 4.3))
        # 实机有角色的实测样本
        self.assertEqual("occupied", state(114.0, 56.8))
        self.assertEqual("occupied", state(169.3, 45.3))
        self.assertEqual("occupied", state(161.3, 87.6))
        # 分离带里的一律不可判定
        self.assertIsNone(state(75.0, 10.0))
        self.assertIsNone(state(90.0, 5.0))
        self.assertIsNone(state(None, 10.0))

    def test_cells_are_free_and_evicted(self):
        board = board_with([0, 4])
        self.assertFalse(self.jbt.cells_are_free(board, [0]))
        self.assertTrue(self.jbt.cells_are_free(board, [1, 2]))
        self.assertFalse(self.jbt.cells_are_free(board, [2, 4]))
        # 非法棋盘 / 空占格一律按「不空」处理
        self.assertFalse(self.jbt.cells_are_free(None, [1]))
        self.assertFalse(self.jbt.cells_are_free(board_with([0]), []))
        self.assertEqual(
            [0],
            self.jbt.evicted_cells(board_with([0, 4]), board_with([4]), [4]),
        )
        self.assertEqual(
            [],
            self.jbt.evicted_cells(board_with([0, 4]), board_with([0, 4]), [4]),
        )
        self.assertIsNone(self.jbt.evicted_cells(None, board_with([0]), []))

    def test_normalize_board_rejects_wrong_shape(self):
        self.assertIsNone(self.jbt.normalize_board(None))
        self.assertIsNone(self.jbt.normalize_board([True, False]))
        self.assertEqual(
            [True, False] + [False] * 7,
            self.jbt.normalize_board(["occupied", "empty"] + ["empty"] * 7),
        )


class BoardImageTest(PlacementCase):
    def _image(self, occupied, bad_cell=None):
        try:
            import numpy as np
        except Exception:
            self.skipTest("numpy 不可用")
        image = np.zeros((720, 1280, 3), dtype="uint8")
        for row in range(3):
            for column in range(3):
                index = row * 3 + column
                x = FORMATION_ROI[0] + column * 155
                y = FORMATION_ROI[1] + row * 154
                patch = image[y:y + 154, x:x + 155]
                if index in occupied:
                    # 亮 + 高方差：模拟立绘
                    patch[:] = 60
                    patch[::2, ::2] = 240
                elif index == bad_cell:
                    patch[:] = 75
                else:
                    patch[:] = 45
        return image

    def test_all_empty_board(self):
        try:
            import numpy as np  # noqa: F401
        except Exception:
            self.skipTest("numpy 不可用")
        states = self.jbt.board_state_from_image(self._image(set()), FORMATION_ROI)
        self.assertEqual(["empty"] * 9, states)

    def test_occupied_cells_are_detected(self):
        try:
            import numpy as np  # noqa: F401
        except Exception:
            self.skipTest("numpy 不可用")
        states = self.jbt.board_state_from_image(
            self._image({0, 1, 4}), FORMATION_ROI
        )
        self.assertEqual("occupied", states[0])
        self.assertEqual("occupied", states[1])
        self.assertEqual("occupied", states[4])
        self.assertEqual("empty", states[2])

    def test_ambiguous_cell_makes_whole_board_unknown(self):
        try:
            import numpy as np  # noqa: F401
        except Exception:
            self.skipTest("numpy 不可用")
        states = self.jbt.board_state_from_image(
            self._image({0}, bad_cell=5), FORMATION_ROI
        )
        self.assertIsNone(states)

    def test_bad_image_shape_is_unknown(self):
        self.assertIsNone(self.jbt.board_state_from_image(object(), FORMATION_ROI))


# ============================================================
# 摆位计划：面积优先 + 尊重真实占用
# ============================================================

class BuildPlacementTest(PlacementCase):
    def test_multi_cell_character_is_placed_first(self):
        team = [dict(SINGLE_A, dps=100), dict(DOUBLE_A, dps=10)]
        placement = self.jbt.build_placement(team)
        self.assertIsNotNone(placement)
        first = placement["placed"][0]["character"]["name"]
        self.assertEqual("袅韵", first, "多格角色必须排在单格前面")

    def test_placement_avoids_board_occupied_cells(self):
        board = board_with([0, 3])
        placement = self.jbt.build_placement([dict(DOUBLE_A)], board)
        self.assertIsNotNone(placement)
        cells = placement["placed"][0]["cells"]
        self.assertFalse(set(cells) & {0, 3})

    def test_plan_greedy_skips_unplaceable_character(self):
        # 只剩第 3 行 3 格：纵向 2 格放不下 → 只排得下单格
        board = board_with([0, 1, 2, 3, 4, 5])
        plan = self.jbt.plan_greedy([dict(DOUBLE_A), dict(SINGLE_A)], board)
        self.assertEqual(["赤夕"], [entry["character"]["name"] for entry in plan])
        for entry in plan:
            self.assertTrue(self.jbt.cells_are_free(board, entry["cells"]))

    def test_plan_greedy_returns_empty_when_board_full(self):
        self.assertEqual([], self.jbt.plan_greedy([dict(SINGLE_A)], board_with(range(9))))


# ============================================================
# 整条 run：门控 / 顶掉 / fail-closed
# ============================================================


class ShiftedLandingTest(PlacementCase):
    """P-160 实机回归：落手点与游戏实际落位差一格时，采纳实际占格继续。"""

    def test_shifted_landing_is_accepted_without_restart(self):
        model = BoardModel(shift_on_swipe=1)
        result, model = self.run_action(TEAM, model)
        self.assertTrue(result, self.log)
        self.assertIn("落位偏移", self.log)
        self.assertIn("按实际占用继续", self.log)
        self.assertNotIn("第1次编队失败", self.log)
        self.assertEqual(CAP, model.count)
        self.assertEqual([], model.violations)

    def test_shifted_landing_keeps_real_occupancy_for_replan(self):
        model = BoardModel(shift_on_swipe=1)
        result, _model = self.run_action(TEAM, model)
        self.assertTrue(result, self.log)
        # 第 2 个及以后的角色必须避开第一只的「实际」占格
        self.assertNotIn("落位与计划不符", self.log)


class RunGateTest(PlacementCase):
    def test_board_unreadable_fails_closed_without_any_swipe(self):
        result, model = self.run_action(
            TEAM,
            board_model=BoardModel(fail_reads=True),
        )

        self.assertFalse(result)
        self.assertEqual([], self.context.tasker.controller.swipes, "读不到占用还敢拖")
        self.assertIn("board_unreadable", self.frames)
        self.assertTrue(self.diag.of("fail"), "fail-closed 必须 diag.fail 留证")

    def test_never_drops_onto_occupied_cells(self):
        """计划落点被现实占用时必须改排，不许照计划落手。"""
        result, model = self.run_action(
            TEAM,
            board_model=BoardModel(occupied={0, 3}),
        )

        self.assertTrue(result, self.log)
        self.assertEqual(5, len(self.context.tasker.controller.swipes), self.log)
        self.assertEqual([], model.violations, "把角色落到了已占的格上")
        self.assertNotIn("落位与计划不符", self.log)

    def test_two_double_characters_take_distinct_column_pairs(self):
        result, _model = self.run_action(TEAM)

        self.assertTrue(result, self.log)
        self.assertEqual(5, len(self.context.tasker.controller.swipes), self.log)
        targets = [
            (swipe[2], swipe[3]) for swipe in self.context.tasker.controller.swipes
        ]
        pair_targets = [point for point in targets if point[1] in (323, 477)]
        self.assertEqual(2, len(pair_targets), targets)
        self.assertNotEqual(pair_targets[0][0], pair_targets[1][0], targets)

    def test_eviction_after_drop_is_not_counted_as_placed(self):
        """落位后棋盘显示别的格被清空 → 按「没放上」处理、被顶的人回待上阵，最终仍要满员。"""
        result, model = self.run_action(
            TEAM,
            board_model=BoardModel(evict_on_swipe=2),
        )

        self.assertIn("被顶掉", self.log)
        self.assertIn("按未放上处理", self.log)
        self.assertIn("被顶掉的角色回到待上阵", self.log)
        self.assertEqual([], model.violations, "把角色落到了已占的格上")
        # 顶掉后必须靠重摆放回来，而不是把「计数没涨」当成没事
        self.assertTrue(result, self.log)
        self.assertEqual(CAP, model.count, self.log)

    def test_final_verify_requires_full_count(self):
        result, _model = self.run_action(TEAM, cap=CAP + 1)
        self.assertFalse(result, "只上阵 5/6 不能判成功")


if __name__ == "__main__":
    unittest.main()
