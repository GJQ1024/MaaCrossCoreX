# -*- coding: utf-8 -*-
"""P-230 离线回归：角斗场编队落位候选格模型 / 抓取点过期 / 失败收尾 / 进入配置前置页守卫。

实机 1.0.6（2026-11-27 22:59:46，debug/on_error/2026.11.27-22.59.46.652_模拟军演_角斗场_编队_执行.png
与 debug/jdc/board_unreadable_20261127_225944.png）：编队失败后界面被留在地图页 +
关卡详情面板（红色「确定」），随后 23:00:26 / 23:01:22 两次「角斗场_进入配置」在
「首页_出击」上干等 20s 后 reco_timeout，用户观感 = 角斗场整条链路不能用了。

本文件覆盖四件事：
1) 候选格模型：buffPattern 的 value-2 偏移不是「角色能站的物理位置」，锚点（3x3 帧
   中心）允许伸到棋盘外。旧实现把锚点硬限 0..2，把 1 格角色 乌琳 off=(-1,+1) 的
   候选格从 9 个砍到 4 个；实机第2轮棋盘占 {1,3,4,6,7} 时只剩 {2,5} 两格可试，
   两格被拉黑后判「没有合法落点」，整轮编队失败。
2) 抓取点过期：候选列表重排会让卡位平移，按旧抓取点拖的那一下「棋盘一格不变」，
   不该记成「格位被拒」并拉黑该格（实机同轮 昆仑 同点同落点第三次就成功了）。
3) 失败收尾：编队每一条失败出口都必须回主页，不能把界面留在编队页/地图页/详情面板。
4) 进入配置前置页守卫：认不到主页且三个已知前置页都收不回来时明确 abort，不再在
   「首页_出击」上盲等 20s。

红/绿对照：环境变量 JDC_BUILD_TEAM_SRC / JDC_SELECT_CHARACTER_SRC / JDC_ENTRIES_SRC
可指向改前备份（.tmp/p230/pre/），旧实现下本文件应当红。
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

BUILD_TEAM_SRC = Path(os.environ.get("JDC_BUILD_TEAM_SRC", str(AGENT_DIR / "jdc_build_team.py")))
SELECT_SRC = Path(os.environ.get("JDC_SELECT_CHARACTER_SRC", str(AGENT_DIR / "jdc_select_character.py")))
ENTRIES_SRC = Path(os.environ.get("JDC_ENTRIES_SRC", str(AGENT_DIR / "jdc_entries.py")))

LIST_ROI = [775, 88, 483, 591]
CLEAR_ROI = [51, 554, 80, 68]
FORMATION_ROI = [191, 169, 465, 462]
CENTERS = [
    (269, 246), (424, 246), (580, 246),
    (269, 400), (424, 400), (580, 400),
    (269, 554), (424, 554), (580, 554),
]

# characters.json 实测形状（value==2 的格才是角色本体）
WULIN = {"name": "乌琳", "dps": 80, "buff": 0,
         "buffPattern": [[0, 1, 2], [1, 1, 1], [0, 1, 1]]}          # off2 = [(-1,+1)] 1 格
KATINA = {"name": "卡提那·联域", "dps": 100, "buff": 0,
          "buffPattern": [[1, 2, 0], [1, 2, 1], [1, 1, 0]]}         # off2 = [(-1,0),(0,0)] 2 格
NIAOYUN = {"name": "袅韵", "dps": 30, "buff": 0,
           "buffPattern": [[2, 1, 0], [2, 1, 1], [1, 1, 0]]}        # off2 = [(-1,-1),(0,-1)] 2 格
KUNLUN = {"name": "昆仑·不朽", "dps": 95, "buff": 0,
          "buffPattern": [[0, 1, 1], [1, 2, 1], [0, 1, 1]]}         # off2 = [(0,0)]
SUIXIANG = {"name": "随想曲", "dps": 70, "buff": 0,
            "buffPattern": [[0, 0, 1], [1, 1, 1], [0, 1, 2]]}       # off2 = [(+1,+1)]
JINXING = {"name": "进行曲", "dps": 40, "buff": 0,
           "buffPattern": [[1, 1, 0], [1, 1, 2], [1, 0, 0]]}        # off2 = [(0,+1)]

TEAM = [dict(KATINA), dict(NIAOYUN), dict(KUNLUN), dict(WULIN), dict(SUIXIANG)]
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


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_modules():
    """按 env 指定的三份源加载；jdc_entries 依赖已加载的 jdc_select_character。"""
    _install_maa_stub()
    for entry in (str(SELECT_SRC.parent), str(AGENT_DIR)):
        while entry in sys.path:
            sys.path.remove(entry)
    sys.path.insert(0, str(AGENT_DIR))
    sys.path.insert(0, str(SELECT_SRC.parent))

    jdc = _load("jdc_select_character", SELECT_SRC)
    jbt = _load("jdc_build_team", BUILD_TEAM_SRC)
    entries = _load("jdc_entries", ENTRIES_SRC)
    return jbt, jdc, entries


class FakeClock:
    def __init__(self, start=1000.0, step=0.1):
        self.now = start
        self.step = step

    def monotonic(self):
        self.now += self.step
        return self.now

    def sleep(self, seconds):
        self.now += seconds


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


def board_with(indices):
    board = ["empty"] * 9
    for index in indices:
        board[index] = "occupied"
    return board


# ============================================================
# ① 候选格模型（步骤 2 的离线算例）
# ============================================================


class CandidateCellModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jbt, cls.jdc, cls.entries = load_modules()

    def anchors(self):
        """锚点范围由被测代码决定：改前没有 anchor_range()，直接用 0..2。"""
        if hasattr(self.jbt, "anchor_range"):
            return list(self.jbt.anchor_range()), True
        return [0, 1, 2], False

    def reachable_cells(self, character):
        anchors, _ = self.anchors()
        cells = set()
        for r in anchors:
            for c in anchors:
                for index in self.jbt.placement_cells(character, r, c):
                    cells.add(index)
        return cells

    def test_wulin_one_cell_character_can_reach_all_nine_cells(self):
        """乌琳 是 1 格角色：9 个格都该能落（旧实现只有 {1,2,4,5}）。"""
        anchors, relaxed = self.anchors()
        self.assertTrue(relaxed, "缺少 anchor_range()：锚点仍被硬限在 0..2")
        self.assertEqual([-1, 0, 1, 2, 3], anchors)
        self.assertEqual(
            set(range(9)),
            self.reachable_cells(WULIN),
            "乌琳 的候选格没放开：value-2 偏移仍被当成物理落位约束",
        )

    def test_every_character_can_reach_all_nine_cells(self):
        for character in (WULIN, KATINA, NIAOYUN, KUNLUN, SUIXIANG, JINXING):
            self.assertEqual(
                set(range(9)),
                self.reachable_cells(character),
                "%s 的候选格不足 9 个" % character["name"],
            )

    def test_character_cells_must_stay_inside_board(self):
        """放开锚点不等于允许角色身体出界：越界锚点仍然返回 []。"""
        self.assertEqual([], self.jbt.placement_cells(KATINA, -1, 0))
        self.assertEqual([], self.jbt.placement_cells(KATINA, 3, 0))
        self.assertEqual([], self.jbt.placement_cells(KATINA, 0, 3))
        # 卡提那 身体占 anchor 与其正上方一格：anchor=(1,0) → {0,3}
        self.assertEqual([0, 3], sorted(self.jbt.placement_cells(KATINA, 1, 0)))

    def test_plan_can_place_wulin_on_the_real_crowded_board(self):
        """实机第2轮：棋盘占 {1,3,4,6,7}，乌琳两格候选 {2,5} 被拉黑后旧实现无解。

        这里给出更严的等价盘：占 {1,2,3,4,5,6,7}，只剩 {0,8}——乌琳 本来就是
        1 格角色，必须还能落进去。
        """
        board = board_with([1, 2, 3, 4, 5, 6, 7])
        plan = self.jbt.plan_greedy([dict(WULIN)], board)
        self.assertEqual(1, len(plan), "乌琳 在只剩 {0,8} 的棋盘上被判无解")
        self.assertTrue(set(plan[0]["cells"]) <= {0, 8}, plan[0]["cells"])

    def test_two_cell_characters_are_planned_first(self):
        """排序本来就是「面积大的先放」，2 格角色不会被 1 格角色挤掉（选项 b 不成立）。"""
        order = [dict(WULIN), dict(KATINA), dict(NIAOYUN)]
        plan = self.jbt.plan_greedy(order, [False] * 9)
        self.assertEqual(3, len(plan))
        self.assertEqual(
            {"卡提那·联域", "袅韵"},
            {plan[0]["character"]["name"], plan[1]["character"]["name"]},
            "2 格角色没有排在最前面：%s" % ([p["character"]["name"] for p in plan],),
        )
        self.assertEqual(2, len(plan[0]["cells"]))
        self.assertEqual(2, len(plan[1]["cells"]))


# ============================================================
# ② 抓取点过期 / ③ 失败收尾（跑真正的 JdcBuildTeam.run）
# ============================================================


class TeamRunCase(unittest.TestCase):
    def setUp(self):
        self.jbt, self.jdc, self.entries = load_modules()
        self.jbt.time = FakeClock()
        self.frames = []
        self.jbt.save_frame = lambda ctx, tag: self.frames.append(tag) or tag
        self.jbt.screencap = lambda ctx: object()
        self.diag = Recorder()
        self.jbt.diag = self.diag
        self.escape_calls = []
        self.escape_result = True

        def fake_escape(context, reason="", max_rounds=None):
            self.escape_calls.append(reason)
            return self.escape_result

        self.jdbc_escape_saved = self.jdc.escape_to_home
        self.jdc.escape_to_home = fake_escape
        # jdc_build_team 用的是同一个模块对象，直接改一份即可
        self.handler = LogCapture()
        self.logger = self.jbt.log
        self.logger.addHandler(self.handler)
        self.saved_level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.addCleanup(self._restore)

    def _restore(self):
        self.jdc.escape_to_home = self.jdbc_escape_saved
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.saved_level)

    @property
    def log(self):
        return "\n".join(record.getMessage() for record in self.handler.records)

    def run_action(self, team, model, cap=CAP, roster=None, controller_on_swipe=None):
        jbt = self.jbt
        jdc = self.jdc
        by_name = {character["name"]: character for character in team}
        roster = roster if roster is not None else {
            name: {"drag_point": (855, 156), "box": None} for name in by_name
        }

        _missing = object()
        _names = ("load_jdc_state", "save_jdc_state", "jdc_preliminary", "find_character",
                  "JDC_TAG_LABELS", "jdc_route_scores", "jdc_route_tags", "jdc_route_names")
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
            {"extra": 0, "dot": 0, "ret": 0, "aoe": 0}, [])
        jdc.JDC_TAG_LABELS = {}
        jdc.jdc_route_scores = {}
        jdc.jdc_route_tags = []
        jdc.jdc_route_names = []

        jbt.scan_character_list_settled = lambda context, roi, timeout=None: dict(roster)
        jbt.scan_character_list = lambda context, image, roi: dict(roster)
        jbt.scan_candidate_slots = lambda context, image, roi: []

        jbt.clear_team = lambda *args, **kwargs: model.reset() or True
        jbt.read_team_count = lambda context: (model.count, cap)

        jbt.read_board_occupancy = model.read
        real_drop = jbt.drop_point_for_cells

        def record_cells(cells, centers):
            point = real_drop(cells, centers)
            model.pending_cells = list(cells or [])
            model.points[tuple(point)] = list(cells or [])
            return point

        jbt.drop_point_for_cells = record_cells

        controller = types.SimpleNamespace(
            clicks=[], swipes=[],
            post_click=lambda x, y: (controller.clicks.append((x, y)) or controller),
            post_swipe=lambda sx, sy, tx, ty, duration: (
                controller.swipes.append((sx, sy, tx, ty, duration))
                or (controller_on_swipe and controller_on_swipe(controller, roster))
                or model.on_swipe(sx, sy, tx, ty, duration)
                or controller),
            wait=lambda: controller,
        )
        model.context_swipe_count = 0
        self.context = types.SimpleNamespace(tasker=types.SimpleNamespace(controller=controller))
        self.controller = controller

        argv = types.SimpleNamespace(
            custom_action_param=json.dumps({
                "character_list_roi": LIST_ROI,
                "formation_roi": FORMATION_ROI,
                "clear_team_roi": CLEAR_ROI,
            })
        )
        return jbt.JdcBuildTeam().run(self.context, argv)


class FakeBoard:
    """假棋盘：reject_swipes 里的第 N 次落手「棋盘一格不变」。"""

    def __init__(self, occupied=(), reject_swipes=(), unreadable=False):
        self.board = board_with(occupied)
        self.reject_swipes = set(reject_swipes)
        self.unreadable = unreadable
        self.count = 0
        self.cells_seen = []
        self.pending_cells = []
        self.points = {}

    def reset(self):
        self.board = ["empty"] * 9
        self.count = 0
        self.cells_seen = []
        return True

    def recount(self):
        self.count = sum(
            1 for cells in self.cells_seen
            if all(self.board[index] == "occupied" for index in cells))

    def read(self, context, roi):
        if self.unreadable:
            return None
        return list(self.board)

    def on_swipe(self, sx, sy, tx, ty, duration):
        attempt = self.context_swipe_count = self.context_swipe_count + 1
        cells = list(self.points.get((tx, ty), self.pending_cells))
        if attempt in self.reject_swipes:
            return
        for index in cells:
            self.board[index] = "occupied"
        self.cells_seen.append(list(cells))
        self.recount()


class GrabPointRefreshTest(TeamRunCase):
    def test_reflowed_drag_point_is_not_counted_as_rejected(self):
        """列表在动（抓取点平移）时那一下不算「格位被拒」，按新点重拖同一格。"""
        model = FakeBoard(reject_swipes=(1,))
        shifted = {}

        def shift(controller, roster):
            if not shifted:
                shifted["done"] = True
                roster["卡提那·联域"] = {"drag_point": (819, 216), "box": None}

        result = self.run_action(TEAM, model, controller_on_swipe=shift)

        self.assertIn("候选列表在动", self.log)
        self.assertIn("不计格位被拒", self.log)
        # 判定依据看「是否拉黑该格」：刷新日志里本来就带「不计格位被拒」字样。
        self.assertNotIn("拉黑该格", self.log, "抓取点过期被记成了格位被拒")
        self.assertNotIn("原格重试", self.log)
        self.assertGreaterEqual(len(self.controller.swipes), 2)
        self.assertEqual((819, 216), tuple(self.controller.swipes[1][:2]),
                         "第二次拖拽没有用新的抓取点：%s" % (self.controller.swipes,))
        self.assertTrue(result, self.log)

    def test_unchanged_drag_point_keeps_p223_same_cell_retry(self):
        """抓取点没变时仍按 P-223 原格重试，不把这条路径改坏。"""
        model = FakeBoard(reject_swipes=(1,))
        result = self.run_action(TEAM, model)
        self.assertIn("原格重试 1/2", self.log)
        self.assertNotIn("候选列表在动", self.log)
        self.assertTrue(result, self.log)

    def test_refresh_is_bounded(self):
        """列表一直动也必须收敛：刷新上限 JDC_GRAB_REFRESH_MAX 次后回到原判据。"""
        model = FakeBoard(reject_swipes=(1, 2, 3, 4, 5, 6))
        counter = {"n": 0}

        def shift(controller, roster):
            counter["n"] += 1
            roster["卡提那·联域"] = {"drag_point": (800 + counter["n"], 200), "box": None}

        self.run_action(TEAM, model, controller_on_swipe=shift)
        self.assertLessEqual(
            self.log.count("候选列表在动"), self.jbt.JDC_GRAB_REFRESH_MAX * 5 + 5)
        self.assertIn("格位被拒", self.log)


class FailureCleanupTest(TeamRunCase):
    def test_board_unreadable_cleans_up_to_home(self):
        model = FakeBoard(unreadable=True)
        result = self.run_action(TEAM, model)
        self.assertFalse(result)
        self.assertTrue(self.escape_calls, "棋盘读不到就返回了，没有回主页收尾")
        self.assertIn("棋盘占用读不到", self.escape_calls[0])

    def test_cleanup_failure_is_reported_but_does_not_raise(self):
        self.escape_result = False
        model = FakeBoard(unreadable=True)
        result = self.run_action(TEAM, model)
        self.assertFalse(result)
        self.assertTrue(self.escape_calls)
        self.assertTrue(self.diag.of("notify"), "收尾失败必须上面板一行")

    def test_successful_build_does_not_cleanup(self):
        model = FakeBoard()
        result = self.run_action(TEAM, model)
        self.assertTrue(result, self.log)
        self.assertEqual([], self.escape_calls, "编队成功不该回主页")


# ============================================================
# ④ escape_to_home 与进入配置前置页守卫
# ============================================================

SCENE_TEXTS = {
    "home": ["出击", "基建"],
    "map": ["随机模式", "当前编队", "累计获得"],
    "card_detail": ["关卡目标", "通关条件", "掉落物品", "确定"],
    "battle_result": ["战斗胜利"],
    "unknown": ["无意义的文字"],
}


class HomeController:
    def __init__(self, frames):
        self.frames = list(frames)
        self.clicks = []

    def post_screencap(self):
        return self

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return self

    def wait(self):
        return self

    def get(self):
        if not self.frames:
            return types.SimpleNamespace(frame="unknown")
        if len(self.frames) == 1:
            return types.SimpleNamespace(frame=self.frames[0])
        return types.SimpleNamespace(frame=self.frames.pop(0))


class EscapeToHomeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jbt, cls.jdc, cls.entries = load_modules()

    def make_context(self, frames):
        controller = HomeController(frames)
        context = types.SimpleNamespace(
            tasker=types.SimpleNamespace(controller=controller))

        def run_recognition(node, image, pipeline_override=None):
            if node == "首页_出击":
                return types.SimpleNamespace(hit=(image.frame == "home"))
            if node == "角斗场_角色OCR":
                texts = SCENE_TEXTS.get(image.frame, [])
                return types.SimpleNamespace(
                    hit=bool(texts),
                    all_results=[types.SimpleNamespace(text=text, box=[0, 0, 10, 10])
                                 for text in texts],
                )
            return None

        context.run_recognition = run_recognition
        self.jdc.time = FakeClock()
        return context, controller

    def test_already_home_makes_no_click(self):
        context, controller = self.make_context(["home"])
        self.assertTrue(self.jdc.escape_to_home(context, reason="t"))
        self.assertEqual([], controller.clicks)

    def test_map_page_is_left_by_back_arrow(self):
        context, controller = self.make_context(["map", "home"])
        self.assertTrue(self.jdc.escape_to_home(context, reason="t"))
        self.assertEqual([(75, 45)], controller.clicks)

    def test_card_detail_is_closed_before_map_back(self):
        context, controller = self.make_context(["card_detail", "map", "home"])
        self.assertTrue(self.jdc.escape_to_home(context, reason="t"))
        self.assertEqual([(1075, 650), (75, 45)], controller.clicks)

    def test_battle_result_is_closed_at_center(self):
        context, controller = self.make_context(["battle_result", "home"])
        self.assertTrue(self.jdc.escape_to_home(context, reason="t"))
        self.assertEqual([(640, 400)], controller.clicks)

    def test_unknown_page_never_clicks(self):
        """认不到的页一律停手：不盲点。"""
        context, controller = self.make_context(["unknown"])
        self.assertFalse(self.jdc.escape_to_home(context, reason="t"))
        self.assertEqual([], controller.clicks)

    def test_gives_up_after_max_rounds(self):
        context, controller = self.make_context(["map"] * 8)
        self.assertFalse(self.jdc.escape_to_home(context, reason="t", max_rounds=3))
        self.assertEqual(3, len(controller.clicks))


class EntryConfigGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jbt, cls.jdc, cls.entries = load_modules()

    def setUp(self):
        self.set_calls = []
        self.saved_set_entry = self.jdc.set_entry_config
        self.saved_escape = self.jdc.escape_to_home
        self.jdc.set_entry_config = lambda count, until_empty: self.set_calls.append(
            (count, until_empty))
        self.diag = Recorder()
        self.entries.diag = self.diag
        self.addCleanup(self._restore)

    def _restore(self):
        self.jdc.set_entry_config = self.saved_set_entry
        self.jdc.escape_to_home = self.saved_escape

    def run_config(self, home_ok):
        self.escape_calls = []
        self.jdc.escape_to_home = lambda context, reason="", max_rounds=None: (
            self.escape_calls.append(reason) or home_ok)
        argv = types.SimpleNamespace(
            custom_action_param=json.dumps({"count": 3, "until_empty": "false"}))
        return self.entries.JdcEntryConfig().run(object(), argv)

    def test_aborts_when_front_page_cannot_be_cleared(self):
        result = self.run_config(home_ok=False)
        self.assertFalse(result, "前置页收不回来时必须 abort，不能继续盲等 首页_出击")
        self.assertEqual(1, len(self.set_calls), "入场配置仍应先写入")
        fails = self.diag.of("fail")
        self.assertTrue(fails, "abort 必须写清现场")
        self.assertIn("角斗场·进入配置前置页", fails[0][1])

    def test_passes_when_home_is_reachable(self):
        result = self.run_config(home_ok=True)
        self.assertTrue(result)
        self.assertEqual([], self.diag.of("fail"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
