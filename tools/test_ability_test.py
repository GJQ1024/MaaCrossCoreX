# -*- coding: utf-8 -*-
"""能力测验 · 编队预设与自动编队单元测试（agent/ability_test.py）。"""

import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
MODULE_PATH = os.path.join(AGENT, "ability_test.py")


def _install_maa_stub():
    """安装最小 maa stub（含 CustomAction 与 CustomRecognition）。"""
    if "maa" in sys.modules and hasattr(sys.modules["maa"], "custom_recognition"):
        return

    maa = types.ModuleType("maa")
    maa._ability_test_stub = True

    class _Job(object):
        def wait(self):
            return self

        def get(self):
            return None

    class _Resource(object):
        def __init__(self, *a, **k):
            pass

        def override_pipeline(self, *a, **k):
            return True

    custom_action = types.ModuleType("maa.custom_action")
    custom_recognition = types.ModuleType("maa.custom_recognition")
    context_mod = types.ModuleType("maa.context")
    tasker_mod = types.ModuleType("maa.tasker")
    controller_mod = types.ModuleType("maa.controller")
    resource_mod = types.ModuleType("maa.resource")
    vision_mod = types.ModuleType("maa.vision")

    class CustomAction(object):
        class RunArg(object):
            pass

        def run(self, context, argv):
            raise NotImplementedError

    class CustomRecognition(object):
        class AnalyzeArg(object):
            pass

        class AnalyzeResult(object):
            def __init__(self, box=(0, 0, 0, 0), detail=None):
                self.box = box
                self.detail = detail

        def analyze(self, context, argv):
            raise NotImplementedError

    class Context(object):
        pass

    class Tasker(object):
        pass

    class Controller(object):
        pass

    custom_action.CustomAction = CustomAction
    custom_recognition.CustomRecognition = CustomRecognition
    context_mod.Context = Context
    tasker_mod.Tasker = Tasker
    controller_mod.Controller = Controller
    resource_mod.Resource = _Resource
    vision_mod.Job = _Job

    maa.custom_action = custom_action
    maa.custom_recognition = custom_recognition
    maa.context = context_mod
    maa.tasker = tasker_mod
    maa.controller = controller_mod
    maa.resource = resource_mod
    maa.vision = vision_mod
    maa.Resource = _Resource
    maa.Job = _Job

    sys.modules["maa"] = maa
    sys.modules["maa.custom_action"] = custom_action
    sys.modules["maa.custom_recognition"] = custom_recognition
    sys.modules["maa.context"] = context_mod
    sys.modules["maa.tasker"] = tasker_mod
    sys.modules["maa.controller"] = controller_mod
    sys.modules["maa.resource"] = resource_mod
    sys.modules["maa.vision"] = vision_mod


def load_ability_module():
    _install_maa_stub()
    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)
    spec = importlib.util.spec_from_file_location("ability_test_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PresetPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_ability_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.preset_file = os.path.join(self.tmpdir.name, "ability_team_presets.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_preset_path_isolated_from_lastwar_state(self):
        self.assertTrue(self.mod.PRESETS_PATH.endswith("team_presets.json"))
        self.assertTrue(self.mod.LEGACY_PRESETS_PATH.endswith("ability_team_presets.json"))
        self.assertNotIn("lastwar_state.json", self.mod.PRESETS_PATH)

    def test_save_and_load_preset(self):
        self.assertFalse(self.mod.is_preset_ready("preset_1", path=self.preset_file))

        saved = self.mod.save_preset_to_file(
            slot="preset_1",
            cells={"0": "幽兰", "1": "波塞冬", "4": "乌琳"},
            tall_cells=[1],
            source="first_team",
            path=self.preset_file,
        )
        self.assertEqual(saved["cells"], {"0": "幽兰", "1": "波塞冬", "4": "乌琳"})
        self.assertEqual(saved["tall_cells"], [1])
        self.assertTrue(self.mod.is_preset_ready("preset_1", path=self.preset_file))
        self.assertFalse(self.mod.is_preset_ready("preset_2", path=self.preset_file))
        self.assertFalse(self.mod.is_preset_ready("first_team", path=self.preset_file))

        loaded = self.mod.load_preset_from_file(path=self.preset_file)
        self.assertEqual(loaded["version"], 1)
        self.assertIn("preset_1", loaded["presets"])

        # 保存 preset_2 不应覆盖 preset_1
        self.mod.save_preset_to_file(
            slot="preset_2",
            cells={"2": "赤夕"},
            path=self.preset_file,
        )
        loaded2 = self.mod.load_preset_from_file(path=self.preset_file)
        self.assertEqual(loaded2["presets"]["preset_1"]["cells"]["0"], "幽兰")
        self.assertEqual(loaded2["presets"]["preset_2"]["cells"], {"2": "赤夕"})


class AbilityTestPresetReadyRecognitionTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_ability_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.preset_file = os.path.join(self.tmpdir.name, "team_presets.json")
        self.orig_path = self.mod.tp.PRESETS_PATH
        self.orig_legacy = self.mod.tp.LEGACY_PRESETS_PATH
        self.mod.tp.PRESETS_PATH = self.preset_file
        self.mod.tp.LEGACY_PRESETS_PATH = os.path.join(self.tmpdir.name, "ability_team_presets.json")

    def tearDown(self):
        self.mod.tp.PRESETS_PATH = self.orig_path
        self.mod.tp.LEGACY_PRESETS_PATH = self.orig_legacy
        self.tmpdir.cleanup()

    def _make_argv(self, param):
        argv = self.mod.CustomRecognition.AnalyzeArg()
        argv.custom_recognition_param = json.dumps(param)
        return argv

    def test_returns_result_when_preset_ready(self):
        self.mod.save_preset_to_file(
            slot="preset_1",
            cells={"0": "幽兰"},
            path=self.preset_file,
        )
        reco = self.mod.AbilityTestPresetReady()
        res = reco.analyze(None, self._make_argv({"team_source": "preset_1"}))
        self.assertIsNotNone(res)
        self.assertEqual(res.box, (0, 0, 1, 1))
        self.assertTrue(res.detail["ready"])

    def test_returns_none_when_preset_missing_or_first_team(self):
        self.mod.save_preset_to_file(
            slot="preset_1",
            cells={"0": "幽兰"},
            path=self.preset_file,
        )
        reco = self.mod.AbilityTestPresetReady()
        self.assertIsNone(reco.analyze(None, self._make_argv({"team_source": "preset_2"})))
        self.assertIsNone(reco.analyze(None, self._make_argv({"team_source": "first_team"})))


class ApplyTeamTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_ability_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.preset_file = os.path.join(self.tmpdir.name, "ability_team_presets.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_apply_team_places_by_cell_and_skips_blocked(self):
        self.mod.save_preset_to_file(
            slot="preset_1",
            cells={"0": "幽兰", "2": "禁出击角色", "4": "乌琳"},
            path=self.preset_file,
        )

        clicks = []
        swipes = []
        team_count = {"value": 2}
        blocked_next = {"flag": False}

        def fake_screencap(_ctx):
            return "frame"

        def fake_click(_ctx, x, y):
            clicks.append((x, y))
            if (x, y) == self.mod.CLEAR_TEAM_BUTTON:
                team_count["value"] = 0

        def fake_swipe(_ctx, sx, sy, tx, ty, duration=None):
            swipes.append((sx, sy, tx, ty))
            # 拖到格 2 时模拟触发「不可出击」
            centers = self.mod.lw.grid_centers()
            if (tx, ty) == centers[2]:
                blocked_next["flag"] = True
            elif (tx, ty) in (centers[0], centers[4]):
                blocked_next["flag"] = False
                team_count["value"] += 1

        def fake_read_team_count(_ctx, _img):
            return team_count["value"]

        def fake_read_candidates(_ctx, _img):
            return ({0: "幽兰", 1: "禁出击角色", 2: "乌琳"}, {})

        def fake_find_name_box(_ctx, _img, name):
            idx = {"幽兰": 0, "禁出击角色": 1, "乌琳": 2}[name]
            return [780 + idx * 166, 177, 82, 22]

        def fake_read_blocked(_ctx, _img):
            return blocked_next["flag"]

        def fake_verify_occupied(_img, _cell, context=None):
            return not blocked_next["flag"]

        with (
            mock.patch.object(self.mod.lw, "_screencap", side_effect=fake_screencap),
            mock.patch.object(self.mod.lw, "_click", side_effect=fake_click),
            mock.patch.object(self.mod.lw, "_swipe", side_effect=fake_swipe),
            mock.patch.object(self.mod.lw, "read_team_count", side_effect=fake_read_team_count),
            mock.patch.object(self.mod.lw, "_confirm_remove_dialog", return_value="absent"),
            mock.patch.object(self.mod, "_scroll_ability_candidates_to_top", return_value=True),
            mock.patch.object(self.mod, "_ensure_sort_by_team", return_value=True),
            mock.patch.object(self.mod.lw, "_read_candidates", side_effect=fake_read_candidates),
            mock.patch.object(self.mod.lw, "_find_name_box", side_effect=fake_find_name_box),
            mock.patch.object(self.mod.lw, "verify_cell_occupied", side_effect=fake_verify_occupied),
            mock.patch.object(self.mod, "read_ability_place_blocked", side_effect=fake_read_blocked),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
            mock.patch.object(self.mod.lw.time, "sleep", return_value=None),
        ):
            ok = self.mod.apply_team_from_preset(
                None,
                team_source="preset_1",
                path=self.preset_file,
            )

        self.assertTrue(ok)
        # 1) 触发了清空队伍 + 完成后点返回地图
        self.assertIn(self.mod.CLEAR_TEAM_BUTTON, clicks)
        self.assertEqual(clicks[-1], self.mod.BACK_TO_MAP_BUTTON)
        # 2) 3 个角色各拖拽 1 次（遇到不可出击不死循环重试）
        self.assertEqual(len(swipes), 3)
        centers = self.mod.lw.grid_centers()
        self.assertEqual((swipes[0][2], swipes[0][3]), centers[0])
        self.assertEqual((swipes[1][2], swipes[1][3]), centers[2])
        self.assertEqual((swipes[2][2], swipes[2][3]), centers[4])
        # 3) 最终上阵 2 人（幽兰 + 乌琳）
        self.assertEqual(team_count["value"], 2)

    def test_ensure_sort_by_team_switches_when_not_team(self):
        clicks = []
        ocr_calls = []

        def fake_ocr(_ctx, _img, roi):
            ocr_calls.append(roi)
            if roi == self.mod.SORT_BUTTON_ROI:
                # 第一次读到「等级」，第二次确认读到「编队」
                if len([r for r in ocr_calls if r == self.mod.SORT_BUTTON_ROI]) == 1:
                    return [{"text": "等级", "box": [922, 16, 197, 40]}]
                return [{"text": "编队", "box": [922, 16, 197, 40]}]
            if roi == self.mod.SORT_MENU_ROI:
                return [
                    {"text": "战力", "box": [950, 120, 120, 30]},
                    {"text": "编队", "box": [950, 480, 120, 36]},
                ]
            return []

        def fake_click(_ctx, x, y):
            clicks.append((x, y))

        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value="frame"),
            mock.patch.object(self.mod.lw, "_ocr_words", side_effect=fake_ocr),
            mock.patch.object(self.mod.lw, "_click", side_effect=fake_click),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
        ):
            ok = self.mod._ensure_sort_by_team(None)

        self.assertTrue(ok)
        self.assertEqual(clicks, [self.mod.SORT_BUTTON, (1010, 498)])

    def test_candidate_scroll_uses_column_seam_x933(self):
        swipes = []

        def fake_swipe(_ctx, sx, sy, tx, ty, duration=None):
            swipes.append((sx, sy, tx, ty))

        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value="frame"),
            mock.patch.object(self.mod.lw, "_swipe", side_effect=fake_swipe),
            mock.patch.object(self.mod.lw, "_read_candidates", return_value=({}, {})),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
            mock.patch.object(self.mod.lw.time, "sleep", return_value=None),
        ):
            placed = set()
            res = self.mod._place_character_in_ability_team(None, "不存在", 0, placed)

        self.assertEqual(res, "missing")
        self.assertTrue(len(swipes) > 0)
        for sx, _sy, tx, _ty in swipes:
            self.assertEqual(sx, 933)
            self.assertEqual(tx, 933)

    def test_tall_card_occupying_next_cell_does_not_false_succeed(self):
        swipes = []

        def fake_swipe(_ctx, sx, sy, tx, ty, duration=None):
            swipes.append((sx, sy, tx, ty))

        with (
            mock.patch.object(self.mod, "_scroll_ability_candidates_to_top", return_value=True),
            mock.patch.object(self.mod.lw, "_screencap", return_value="frame"),
            mock.patch.object(self.mod.lw, "_swipe", side_effect=fake_swipe),
            mock.patch.object(self.mod.lw, "_read_candidates", return_value=({0: "波塞冬"}, {})),
            mock.patch.object(self.mod.lw, "_find_name_box", return_value=[780, 220, 82, 22]),
            mock.patch.object(self.mod.lw, "_find_card_box_for_slot", return_value=[770, 160, 120, 100]),
            # 上阵人数始终 1（竖长卡占了下一格导致 occupied=True，但 count 没增加）
            mock.patch.object(self.mod.lw, "read_team_count", return_value=1),
            mock.patch.object(self.mod.lw, "verify_cell_occupied", return_value=True),
            mock.patch.object(self.mod, "read_ability_place_blocked", return_value=False),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
            mock.patch.object(self.mod.lw.time, "sleep", return_value=None),
        ):
            placed = set()
            res = self.mod._place_character_in_ability_team(None, "波塞冬", 3, placed)

        self.assertEqual(res, "missing")
        self.assertEqual(placed, set())
        # 首次拖入 + 当前屏微调重拖一次
        self.assertEqual(len(swipes), 2)

    def test_half_visible_card_nudges_and_reacquires_drag_point(self):
        swipes = []
        frames = iter(["frame0", "frame1", "frame2"])
        team_count = {"value": 0}

        def fake_screencap(_ctx):
            return next(frames, "frame2")

        def fake_swipe(_ctx, sx, sy, tx, ty, duration=None):
            swipes.append((sx, sy, tx, ty))
            centers = self.mod.lw.grid_centers()
            if (tx, ty) == centers[0]:
                team_count["value"] = 1

        def fake_find_name_box(_ctx, img, _name):
            # 第一帧顶部半露 (y=120 < 145)；微滑后第二帧回到完整位置 (y=210)
            if img == "frame0":
                return [780, 120, 82, 22]
            return [780, 210, 82, 22]

        with (
            mock.patch.object(self.mod, "_scroll_ability_candidates_to_top", return_value=True),
            mock.patch.object(self.mod.lw, "_screencap", side_effect=fake_screencap),
            mock.patch.object(self.mod.lw, "_swipe", side_effect=fake_swipe),
            mock.patch.object(self.mod.lw, "_read_candidates", return_value=({0: "乌琳"}, {})),
            mock.patch.object(self.mod.lw, "_find_name_box", side_effect=fake_find_name_box),
            mock.patch.object(self.mod.lw, "read_team_count", side_effect=lambda _c, _i: team_count["value"]),
            mock.patch.object(self.mod.lw, "verify_cell_occupied", return_value=True),
            mock.patch.object(self.mod, "read_ability_place_blocked", return_value=False),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
            mock.patch.object(self.mod.lw.time, "sleep", return_value=None),
        ):
            placed = set()
            res = self.mod._place_character_in_ability_team(None, "乌琳", 0, placed)

        self.assertEqual(res, "placed")
        self.assertIn("乌琳", placed)
        # 第一步为沿列缝 x=933 向下微滑，第二步才从重取的完整卡面坐标拖入格子 0
        self.assertEqual(swipes[0], self.mod.ABILITY_NUDGE_DOWN_FROM_TOP)
        self.assertEqual(swipes[1][:2], self.mod.lw.drag_point_from_name_box([780, 210, 82, 22]))


class MapNodeAndBuffTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_ability_module()

    def test_extract_map_nodes_filters_left_and_sorts(self):
        rows = [
            {"text": "01", "box": [80, 250, 40, 30]},
            {"text": "05", "box": [520, 300, 40, 30]},
            {"text": "03", "box": [310, 280, 40, 30]},
            {"text": "99", "box": [600, 280, 40, 30]},
        ]
        nodes = self.mod.extract_map_nodes(rows)
        self.assertEqual([n["text"] for n in nodes], ["03", "05"])

    def test_find_yellow_node_candidates_detects_bar_and_ignores_gray(self):
        import numpy as np

        gray_img = np.full((720, 1280, 3), 120, dtype=np.uint8)
        self.assertEqual(self.mod.find_yellow_node_candidates(gray_img), [])

        img = gray_img.copy()
        # 模拟 04 节点亮黄底条：x=180..370, y=272..294 (190x22 = 4180 px)
        img[272:294, 180:370] = [240, 190, 20]
        # 模拟一处小噪点（10x10 = 100 px），应被过滤
        img[220:230, 800:810] = [245, 200, 10]

        candidates = self.mod.find_yellow_node_candidates(img)
        self.assertEqual(len(candidates), 1)
        cx, cy = candidates[0]
        self.assertTrue(260 <= cx <= 290)
        self.assertTrue(275 <= cy <= 290)

    def test_select_playable_map_node_falls_back_to_yellow_when_ocr_misses_04(self):
        import numpy as np

        img = np.full((720, 1280, 3), 120, dtype=np.uint8)
        img[272:294, 180:370] = [240, 190, 20]

        clicks = []

        def fake_click(_ctx, x, y):
            clicks.append((x, y))

        # OCR 只识出 05/06（均未解锁，点后不弹确定），漏掉了 04
        ocr_rows = [
            {"text": "05", "box": [520, 300, 40, 30]},
            {"text": "06", "box": [720, 300, 40, 30]},
        ]

        def fake_drawer_confirm(_ctx, _img):
            # 只有点中亮黄条 04 区域（x in 180..370）才弹出「确定」
            return bool(clicks) and (180 <= clicks[-1][0] <= 370)

        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(self.mod.lw, "_ocr_words", return_value=ocr_rows),
            mock.patch.object(self.mod.lw, "_click", side_effect=fake_click),
            mock.patch.object(self.mod, "_drawer_confirm_visible", side_effect=fake_drawer_confirm),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
        ):
            ok = self.mod.select_playable_map_node(None)

        self.assertTrue(ok)
        self.assertEqual(len(clicks), 1)
        self.assertTrue(180 <= clicks[0][0] <= 370)

    def test_select_playable_map_node_dedups_yellow_and_ocr_within_60px(self):
        import numpy as np

        img = np.full((720, 1280, 3), 120, dtype=np.uint8)
        img[272:294, 180:370] = [240, 190, 20]

        clicks = []

        def fake_click(_ctx, x, y):
            clicks.append((x, y))

        # 04 与亮黄条中心距离 < 60px，05 在远处
        ocr_rows = [
            {"text": "04", "box": [255, 270, 40, 30]},
            {"text": "05", "box": [520, 300, 40, 30]},
        ]

        def fake_drawer_confirm(_ctx, _img):
            # 模拟亮黄条误触发（未弹确定），且 04 因距离 <60px 不应重复点，直接尝试 05 并弹确定
            return bool(clicks) and clicks[-1][0] >= 500

        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(self.mod.lw, "_ocr_words", return_value=ocr_rows),
            mock.patch.object(self.mod.lw, "_click", side_effect=fake_click),
            mock.patch.object(self.mod.lw, "_swipe", return_value=None),
            mock.patch.object(self.mod, "_drawer_confirm_visible", side_effect=fake_drawer_confirm),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
        ):
            ok = self.mod.select_playable_map_node(None)

        self.assertTrue(ok)
        # 1 次亮黄条 + 1 次 05（跳过距离 < 60px 的 04）
        self.assertEqual(len(clicks), 2)
        self.assertTrue(180 <= clicks[0][0] <= 370)
        self.assertEqual(clicks[1], (540, 315))

    def test_select_playable_map_node_swipes_left_when_left_edge_half_visible(self):
        import numpy as np

        gray_img = np.full((720, 1280, 3), 120, dtype=np.uint8)
        # 场景：05 节点半露在最左边缘 x=76..136 (< MAP_LEFT_SKIP_X=150)
        left_edge_img = gray_img.copy()
        left_edge_img[280:302, 76:136] = [240, 190, 20]

        # 向右滑后仍无节点
        right_img = gray_img.copy()

        # 向左滑两次后，05 节点落入视野 x=380..540 (>= 150)
        left_settled_img = gray_img.copy()
        left_settled_img[280:302, 380:540] = [240, 190, 20]

        screen_state = {"pos": 0}
        swipes = []
        clicks = []

        def fake_screencap(_ctx):
            if screen_state["pos"] == 0:
                return left_edge_img
            if screen_state["pos"] > 0:
                return right_img
            if screen_state["pos"] == -1:
                return left_settled_img
            return gray_img

        def fake_swipe(_ctx, sx, sy, tx, ty, duration=None):
            swipes.append((sx, sy, tx, ty))
            if (sx, sy, tx, ty) == self.mod.MAP_SWIPE_RIGHT:
                screen_state["pos"] += 1
            elif (sx, sy, tx, ty) == self.mod.MAP_SWIPE_LEFT:
                screen_state["pos"] -= 1

        def fake_click(_ctx, x, y):
            clicks.append((x, y))

        def fake_drawer_confirm(_ctx, _img):
            return bool(clicks) and (380 <= clicks[-1][0] <= 540)

        with (
            mock.patch.object(self.mod.lw, "_screencap", side_effect=fake_screencap),
            mock.patch.object(self.mod.lw, "_ocr_words", return_value=[]),
            mock.patch.object(self.mod.lw, "_swipe", side_effect=fake_swipe),
            mock.patch.object(self.mod.lw, "_click", side_effect=fake_click),
            mock.patch.object(self.mod, "_drawer_confirm_visible", side_effect=fake_drawer_confirm),
            mock.patch.object(self.mod.time, "sleep", return_value=None),
        ):
            ok = self.mod.select_playable_map_node(None)

        self.assertTrue(ok)
        # 依次：向右滑 1 次 → 向左滑回（第 1 次）→ 向左滑检查左侧（第 2 次）命中 05
        self.assertEqual(
            swipes,
            [
                self.mod.MAP_SWIPE_RIGHT,
                self.mod.MAP_SWIPE_LEFT,
                self.mod.MAP_SWIPE_LEFT,
            ],
        )
        self.assertEqual(len(clicks), 1)
        self.assertTrue(380 <= clicks[0][0] <= 540)


class RoundCounterAndNotifyTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_ability_module()

    def test_parse_run_count(self):
        self.assertEqual(self.mod.parse_run_count(""), 1)
        self.assertEqual(self.mod.parse_run_count(None), 1)
        self.assertEqual(self.mod.parse_run_count("0"), 1)
        self.assertEqual(self.mod.parse_run_count("abc"), 1)
        self.assertEqual(self.mod.parse_run_count("5"), 5)
        self.assertEqual(self.mod.parse_run_count("120"), 99)

    def test_next_round_continue_and_finish_without_duplicate_notify(self):
        self.mod.init_runs("2")
        self.mod.begin_round()
        self.mod._ROUND_STATE["current_stage"] = "07"
        self.mod._ROUND_STATE["score"] = "1250"

        notices = []
        reco = self.mod.AbilityTestNextRound()
        argv = self.mod.CustomRecognition.AnalyzeArg()

        with mock.patch.object(self.mod.diag, "notify", side_effect=lambda m, level="warn": notices.append((m, level))):
            res1 = reco.analyze(None, argv)
            res2 = reco.analyze(None, argv)

        self.assertIsNotNone(res1)
        self.assertEqual(res1.box, (433, 382, 211, 53))
        self.assertEqual(res1.detail, {"run": 1, "total": 2})
        self.assertIsNotNone(res2)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0][1], "warn")
        self.assertIn("第 1/2 轮结果：打到第 07 关失败（累计积分 1250）", notices[0][0])

        # 第 2 轮通关
        self.mod.begin_round()
        self.mod.mark_cleared()
        self.mod._ROUND_STATE["current_stage"] = "10"
        self.mod._ROUND_STATE["score"] = "2400"
        notices.clear()
        with mock.patch.object(self.mod.diag, "notify", side_effect=lambda m, level="warn": notices.append((m, level))):
            res3 = reco.analyze(None, argv)
        self.assertIsNone(res3)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0][1], "success")
        self.assertIn("第 2/2 轮结果：通关第 10 关（累计积分 2400）", notices[0][0])

    def test_report_abort_only_when_started_and_unreported(self):
        self.mod.init_runs("2")
        notices = []
        with mock.patch.object(self.mod.diag, "notify", side_effect=lambda m, level="warn": notices.append((m, level))):
            self.assertFalse(self.mod.report_round_abort())
            self.mod.begin_round()
            self.mod._ROUND_STATE["current_stage"] = "04"
            self.assertTrue(self.mod.report_round_abort())
            self.assertFalse(self.mod.report_round_abort())
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0][1], "err")
        self.assertIn("第 1/2 轮异常中止（当前第 04 关）", notices[0][0])

    def test_record_settlement_and_stage_from_yellow_node(self):
        import numpy as np

        self.mod.init_runs("1")
        self.mod.begin_round()
        img = np.full((720, 1280, 3), 120, dtype=np.uint8)
        img[272:294, 200:360] = [240, 190, 20]
        ocr_rows = [{"text": "06", "box": [260, 270, 40, 30]}]

        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(self.mod.lw, "_ocr_words", return_value=ocr_rows),
            mock.patch.object(self.mod.lw, "_click"),
            mock.patch.object(self.mod, "_drawer_confirm_visible", return_value=True),
            mock.patch.object(self.mod.time, "sleep"),
        ):
            ok = self.mod._try_select_node_on_screen(None)

        self.assertTrue(ok)
        self.assertEqual(self.mod._ROUND_STATE["current_stage"], "06")
        self.assertEqual(self.mod._ROUND_STATE["battles_entered"], 1)

        clicks = []
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(self.mod.lw, "_ocr_words", return_value=[{"text": "1,850", "box": [160, 280, 100, 30]}]),
            mock.patch.object(self.mod.lw, "_click", side_effect=lambda _c, x, y: clicks.append((x, y))),
        ):
            self.assertTrue(self.mod.record_settlement_and_close(None))

        self.assertEqual(self.mod._ROUND_STATE["score"], "1850")
        self.assertEqual(clicks, [self.mod.SETTLEMENT_CLOSE_POINT])


class SaveEmptySlotTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_ability_module()
        self.mod.init_runs("1")
        self.mod.begin_round()

    def test_prefers_first_empty_slot(self):
        clicks = []
        # 槽位 1 已有存档，槽位 2、3 为暂无存档，最后一次 OCR 识别保存按钮
        ocr_seq = [
            [{"text": "积分 1200", "box": [60, 260, 120, 30]}],
            [{"text": "暂无存档", "box": [100, 380, 90, 25]}],
            [{"text": "保存", "box": [1180, 565, 70, 40]}],
        ]
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=object()),
            mock.patch.object(self.mod.lw, "_ocr_words", side_effect=ocr_seq),
            mock.patch.object(self.mod.lw, "_click", side_effect=lambda _c, x, y: clicks.append((x, y))),
            mock.patch.object(self.mod.time, "sleep"),
        ):
            ok = self.mod.save_to_empty_slot(None)

        self.assertTrue(ok)
        self.assertTrue(self.mod._ROUND_STATE["cleared"])
        # 槽位 2 中心 (48+117, 352+44) = (165, 396)，随后点保存按钮中心 (1215, 585)
        self.assertEqual(clicks, [(165, 396), (1215, 585)])

    def test_all_slots_full_falls_back_with_warning(self):
        clicks = []
        notices = []
        ocr_seq = [
            [{"text": "积分 1000", "box": [60, 260, 120, 30]}],
            [{"text": "积分 1200", "box": [60, 360, 120, 30]}],
            [{"text": "积分 1400", "box": [60, 460, 120, 30]}],
            [{"text": "积分 1600", "box": [60, 560, 120, 30]}],
            [],
        ]
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=object()),
            mock.patch.object(self.mod.lw, "_ocr_words", side_effect=ocr_seq),
            mock.patch.object(self.mod.lw, "_click", side_effect=lambda _c, x, y: clicks.append((x, y))),
            mock.patch.object(self.mod.diag, "notify", side_effect=lambda m, level="warn": notices.append((m, level))),
            mock.patch.object(self.mod.time, "sleep"),
        ):
            ok = self.mod.save_to_empty_slot(None)

        self.assertTrue(ok)
        self.assertEqual(clicks, [self.mod.SAVE_BUTTON_FALLBACK])
        self.assertEqual(notices, [("能力测验：未检测到空存档，将覆盖默认槽位保存", "warn")])


class WaitBattleAndRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_ability_module()
        self.mod.init_runs("1")
        self.mod.begin_round()

    def _make_context(self, stopping_seq=None):
        ctx = types.SimpleNamespace()
        seq = list(stopping_seq or [])

        class _Tasker(object):
            @property
            def stopping(self_inner):
                if seq:
                    return seq.pop(0)
                return False

        ctx.tasker = _Tasker()
        return ctx

    def test_init_runs_resets_restarts(self):
        self.mod._ROUND_STATE["restarts"] = 1
        self.mod.init_runs("2")
        self.assertEqual(self.mod._ROUND_STATE["restarts"], 0)
        self.assertEqual(self.mod._ROUND_STATE["total_runs"], 2)

    def test_stale_frame_triggers_restart_once_and_blocks_second(self):
        import numpy as np

        ctx = self._make_context()
        static_img = np.full((720, 1280, 3), 100, dtype=np.uint8)
        clock = {"t": 0.0}

        def fake_monotonic():
            return clock["t"]

        def fake_sleep(sec):
            clock["t"] += sec

        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=static_img),
            mock.patch.object(self.mod.lw, "_ocr_words", return_value=[]),
            mock.patch.object(self.mod, "_restart_game", return_value=True) as mock_restart,
            mock.patch.object(self.mod.diag, "notify"),
            mock.patch.object(self.mod.diag, "fail") as mock_fail,
            mock.patch.object(self.mod.time, "monotonic", side_effect=fake_monotonic),
            mock.patch.object(self.mod.time, "sleep", side_effect=fake_sleep),
        ):
            ok1 = self.mod.wait_battle_result(ctx, stale_sec=6.0, max_wait_sec=30.0)
            self.assertTrue(ok1)
            self.assertEqual(self.mod._ROUND_STATE["restarts"], 1)
            self.assertEqual(mock_restart.call_count, 1)

            # 第二次静止超时：restarts 已达 MAX_RESTARTS_PER_TASK=1，不再重启，返回 False
            clock["t"] = 0.0
            ok2 = self.mod.wait_battle_result(ctx, stale_sec=6.0, max_wait_sec=30.0)
            self.assertFalse(ok2)
            self.assertEqual(self.mod._ROUND_STATE["restarts"], 1)
            self.assertEqual(mock_restart.call_count, 1)
            self.assertEqual(mock_fail.call_count, 1)

    def test_changing_frames_do_not_trigger_stale_restart(self):
        import numpy as np

        ctx = self._make_context()
        clock = {"t": 0.0}
        step = {"i": 0}

        def fake_screencap(_ctx):
            step["i"] += 1
            # 前 4 帧像素变化 > 2.0，第 5 帧命中进度结算
            val = (step["i"] * 20) % 250
            return np.full((720, 1280, 3), val, dtype=np.uint8)

        def fake_ocr(_ctx, _img, roi=None):
            if step["i"] >= 5 and roi == [20, 20, 480, 260]:
                return [{"text": "进度结算", "box": [40, 40, 120, 30]}]
            return []

        with (
            mock.patch.object(self.mod.lw, "_screencap", side_effect=fake_screencap),
            mock.patch.object(self.mod.lw, "_ocr_words", side_effect=fake_ocr),
            mock.patch.object(self.mod, "_restart_game") as mock_restart,
            mock.patch.object(self.mod.time, "monotonic", side_effect=lambda: clock["t"]),
            mock.patch.object(self.mod.time, "sleep", side_effect=lambda s: clock.__setitem__("t", clock["t"] + s)),
        ):
            ok = self.mod.wait_battle_result(ctx, stale_sec=4.0, max_wait_sec=30.0)

        self.assertTrue(ok)
        self.assertEqual(self.mod._ROUND_STATE["restarts"], 0)
        mock_restart.assert_not_called()

    def test_recover_screen_recognizes_known_pages_and_start_game(self):
        import numpy as np

        ctx = self._make_context()
        img = np.zeros((720, 1280, 3), dtype=np.uint8)

        # 1) 进度结算直接返回 True
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(
                self.mod.lw,
                "_ocr_words",
                side_effect=lambda _c, _i, roi=None: [{"text": "进度结算", "box": [40, 40, 100, 30]}]
                if roi == [20, 20, 480, 260]
                else [],
            ),
        ):
            self.assertTrue(self.mod.recover_ability_screen(ctx))

        # 2) 增益三选一直接返回 True
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(
                self.mod.lw,
                "_ocr_words",
                side_effect=lambda _c, _i, roi=None: [{"text": "选择增益", "box": [300, 80, 120, 30]}]
                if roi == [200, 40, 1000, 620]
                else [],
            ),
        ):
            self.assertTrue(self.mod.recover_ability_screen(ctx))

        # 3) 测验hub（常规测试 + 极限测试）直接返回 True
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(
                self.mod.lw,
                "_ocr_words",
                side_effect=lambda _c, _i, roi=None: (
                    [{"text": "常规测试", "box": [420, 360, 100, 30]}]
                    if roi == [400, 340, 300, 120]
                    else ([{"text": "极限测试", "box": [980, 360, 100, 30]}] if roi == [950, 330, 260, 120] else [])
                ),
            ),
        ):
            self.assertTrue(self.mod.recover_ability_screen(ctx))

        # 4) 启动页「开始游戏」点击进入并等待回到主界面
        clicks = []
        poll = {"n": 0}

        def fake_ocr_start(_c, _i, roi=None):
            poll["n"] += 1
            if poll["n"] <= 10 and roi == [580, 462, 121, 40]:
                return [{"text": "开始游戏", "box": [600, 470, 80, 24]}]
            if poll["n"] > 10 and roi == [1094, 539, 176, 175]:
                return [{"text": "出击", "box": [1140, 600, 80, 30]}]
            return []

        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value=img),
            mock.patch.object(self.mod.lw, "_ocr_words", side_effect=fake_ocr_start),
            mock.patch.object(self.mod.lw, "_click", side_effect=lambda _c, x, y: clicks.append((x, y))),
            mock.patch.object(self.mod.time, "sleep"),
            mock.patch.object(self.mod.time, "monotonic", side_effect=[0.0, 1.0, 2.0, 3.0, 4.0]),
        ):
            self.assertTrue(self.mod.recover_ability_screen(ctx))
        self.assertIn((640, 482), clicks)


if __name__ == "__main__":
    unittest.main()
