# -*- coding: utf-8 -*-
"""历战试炼·编队换人原语（agent/lastwar_team.py）的离线测试。

真帧来源（见 .tmp/p237/recon.md 第 1 节）：
  tools/fixtures/lastwar/formation_page.png = 编队页 639fca4d...（1280x720）
  tools/fixtures/lastwar/filter_panel.png  = 筛选面板 abf2f359...
被测模块按路径加载，不依赖 agent/ 在 sys.path 上。
"""

import importlib.util
import json
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
FIXTURES = os.path.join(ROOT, "tools", "fixtures", "lastwar")

MODULE_PATH = os.path.join(AGENT, "lastwar_team.py")


def _install_maa_stub():
    """假 maa 包：只满足 import，不连设备。"""

    if "maa" in sys.modules and getattr(
        sys.modules["maa"], "_lastwar_test_stub", False
    ):
        return

    maa = types.ModuleType("maa")
    maa._lastwar_test_stub = True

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

    maa.Resource = _Resource
    maa.Job = _Job

    custom_action = types.ModuleType("maa.custom_action")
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

    class Context(object):
        pass

    class Tasker(object):
        pass

    class Controller(object):
        pass

    custom_action.CustomAction = CustomAction
    context_mod.Context = Context
    tasker_mod.Tasker = Tasker
    controller_mod.Controller = Controller
    resource_mod.Resource = _Resource
    vision_mod.Job = _Job

    maa.custom_action = custom_action
    maa.context = context_mod
    maa.tasker = tasker_mod
    maa.controller = controller_mod
    maa.resource = resource_mod
    maa.vision = vision_mod

    sys.modules["maa"] = maa
    sys.modules["maa.custom_action"] = custom_action
    sys.modules["maa.context"] = context_mod
    sys.modules["maa.tasker"] = tasker_mod
    sys.modules["maa.controller"] = controller_mod
    sys.modules["maa.resource"] = resource_mod
    sys.modules["maa.vision"] = vision_mod


def load_team_module():
    """按路径加载被测模块（红证阶段该文件不存在 -> ImportError）。"""

    _install_maa_stub()

    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)

    spec = importlib.util.spec_from_file_location(
        "lastwar_team_under_test",
        MODULE_PATH,
    )

    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % MODULE_PATH)

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


def _fixture(name):
    return os.path.join(FIXTURES, name)


def _names(mod):
    return [c["name"] for c in mod.CHARACTERS]


# ------------------------------------------------------------------
# 几何
# ------------------------------------------------------------------

class GridGeometryTest(unittest.TestCase):

    def test_grid_centers_match_measured(self):

        mod = load_team_module()

        self.assertEqual(
            mod.grid_centers(),
            [
                (268, 246), (423, 246), (578, 246),
                (268, 400), (423, 400), (578, 400),
                (268, 554), (423, 554), (578, 554),
            ],
        )

    def test_build_character_slots_four_rows(self):

        mod = load_team_module()

        slots = mod.build_character_slots(rows=4)

        self.assertEqual(len(slots), 12)
        self.assertEqual([s["slot"] for s in slots], list(range(12)))
        self.assertEqual(slots[0]["drag_point"], (850, 159))
        self.assertEqual(slots[0]["badge_roi"], [906, 94, 19, 16])
        # 第 4 行第 1 列（拉所在位）
        self.assertEqual(slots[9]["drag_point"], (850, 573))
        # 每行列步距 166 / 行步距 138
        self.assertEqual(slots[1]["drag_point"][0] - slots[0]["drag_point"][0], 166)
        self.assertEqual(slots[3]["drag_point"][1] - slots[0]["drag_point"][1], 138)

    def test_cell_count_from_buff_pattern(self):

        mod = load_team_module()

        counts = {c["name"]: mod.cell_width(c) for c in mod.CHARACTERS}

        self.assertEqual(counts["拉"], 2)
        self.assertEqual(counts["卡提那·联域"], 2)
        self.assertEqual(counts["琶音"], 2)
        self.assertEqual(counts["袅韵"], 2)
        self.assertEqual(counts["波塞冬"], 2)
        self.assertEqual(counts["努特"], 2)
        self.assertEqual(counts["灼碧"], 1)
        self.assertEqual(
            sum(1 for v in counts.values() if v == 2),
            6,
        )


# ------------------------------------------------------------------
# 角标解析
# ------------------------------------------------------------------

class BadgeParsingTest(unittest.TestCase):

    def test_read_badges_parses_02_03(self):

        mod = load_team_module()

        got = mod.read_badges([
            {"slot": 3, "text": "02"},
            {"slot": 7, "text": "03"},
            {"slot": 2, "text": "等级"},
            {"slot": 11, "text": "LV"},
            {"slot": 5, "text": ""},
        ])

        self.assertEqual(got, {3: "02", 7: "03"})

    def test_read_badges_drops_out_of_range_and_bad_text(self):

        mod = load_team_module()

        got = mod.read_badges([
            {"slot": 99, "text": "01"},
            {"slot": -1, "text": "02"},
            {"slot": 4, "text": "123"},
            {"slot": 6, "text": " 04 "},
        ])

        self.assertEqual(got, {6: "04"})

    def test_classify_list_words_splits_names_and_badges(self):

        mod = load_team_module()

        words = [
            {"text": "02", "box": (906, 94, 19, 16)},
            {"text": "灼碧", "box": (795, 194, 60, 22)},
            {"text": "等级", "box": (868, 190, 40, 18)},
            {"text": "拉", "box": (795, 560, 60, 22)},
            {"text": "02", "box": (906, 508, 19, 16)},
        ]

        names, badges = mod.classify_list_words(words)

        self.assertEqual(badges, {0: "02", 9: "02"})
        self.assertEqual(names, {0: "灼碧", 9: "拉"})


# ------------------------------------------------------------------
# 选人
# ------------------------------------------------------------------

class PickCandidatesTest(unittest.TestCase):

    def test_pick_prefers_single_cell_without_badge(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {
                "拉": 0,             # 2 格
                "卡提那·联域": 1,     # 2 格
                "琶音": 2,           # 2 格
                "灼碧": 3,
                "赤夕": 4,
            },
            need=2,
            cells=[0, 4],
        )

        self.assertTrue(plan["ok"])
        self.assertEqual([c["name"] for c in plan["chosen"]], ["灼碧", "赤夕"])
        self.assertEqual([c["cell"] for c in plan["chosen"]], [0, 4])
        self.assertEqual(plan["stats"]["two_cell_excluded"], 3)

    def test_pick_excludes_badged_cards(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {3: "02", 4: "02"},          # 灼碧、赤夕都在别的编队
            {"灼碧": 3, "赤夕": 4, "昆仑·不朽": 5, "幽兰": 6},
            need=2,
            cells=[0, 4],
        )

        self.assertTrue(plan["ok"])
        self.assertEqual(
            [c["name"] for c in plan["chosen"]],
            ["昆仑·不朽", "幽兰"],
        )
        self.assertEqual(plan["stats"]["badged_excluded"], 2)

    def test_pick_never_uses_two_cell_even_with_free_cells(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {"拉": 0, "卡提那·联域": 1, "琶音": 2, "袅韵": 3},
            need=2,
            cells=[0, 1, 2, 3, 4, 5, 6, 7, 8],   # 九格全空
        )

        self.assertFalse(plan["ok"])
        self.assertEqual(plan["chosen"], [])
        self.assertIn("2 格", plan["reason"])
        self.assertEqual(plan["stats"]["two_cell_excluded"], 4)

    def test_pick_skips_two_cell_with_only_adjacent_cells_checked(self):

        mod = load_team_module()

        # 2 格角色若被误放行，这两格正好上下相邻；必须仍然不选
        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {"拉": 0},
            need=1,
            cells=[0, 3],
        )

        self.assertFalse(plan["ok"])
        self.assertEqual(plan["chosen"], [])

    def test_pick_never_outside_checked_cells(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {"灼碧": 0, "赤夕": 1, "昆仑·不朽": 2, "幽兰": 3},
            need=2,
            cells=[2, 6],
        )

        self.assertTrue(plan["ok"])
        self.assertEqual([c["cell"] for c in plan["chosen"]], [2, 6])

    def test_pick_stops_when_need_satisfied(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {"灼碧": 0, "赤夕": 1, "昆仑·不朽": 2, "幽兰": 3, "利兹": 4},
            need=2,
            cells=[0, 1, 2, 3, 4],
        )

        self.assertTrue(plan["ok"])
        self.assertEqual(len(plan["chosen"]), 2)
        self.assertEqual(plan["stats"]["eligible"], 5)

    def test_pick_aborts_when_not_enough_candidates(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {"灼碧": 0},
            need=2,
            cells=[0, 1],
        )

        self.assertFalse(plan["ok"])
        self.assertEqual(plan["chosen"], [])
        self.assertIn("实得 1", plan["reason"])

    def test_pick_aborts_when_faction_hit_empty(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {},
            need=2,
            cells=[0, 1],
        )

        self.assertFalse(plan["ok"])
        self.assertEqual(plan["chosen"], [])
        self.assertIn("0 命中", plan["reason"])

    def test_pick_aborts_when_checked_cells_too_few(self):

        mod = load_team_module()

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {},
            {"灼碧": 0, "赤夕": 1},
            need=2,
            cells=[0],
        )

        self.assertFalse(plan["ok"])
        self.assertEqual(plan["chosen"], [])
        self.assertIn("勾选格", plan["reason"])

    def test_pick_rejects_bad_cell_input(self):

        mod = load_team_module()

        for bad_cells in ([0, 0], [0, 9], [-1, 2], ["x", 1]):

            plan = mod.pick_candidates(
                mod.CHARACTERS,
                {},
                {"灼碧": 0, "赤夕": 1},
                need=1,
                cells=bad_cells,
            )

            self.assertFalse(plan["ok"], "cells=%r 应被拒" % (bad_cells,))
            self.assertEqual(plan["chosen"], [])


# ------------------------------------------------------------------
# 待办状态
# ------------------------------------------------------------------

class RequestStateTest(unittest.TestCase):

    def test_request_team_stores_and_take_clears(self):

        mod = load_team_module()

        mod.take_request()   # 清空

        mod.request_team("山脉", [0, 4])

        pending = mod.take_request()

        self.assertEqual(pending["faction"], "山脉")
        self.assertEqual(pending["cells"], [0, 4])
        self.assertEqual(pending["need"], 2)
        self.assertIsNone(mod.take_request())

    def test_request_team_validation(self):

        mod = load_team_module()

        bad_calls = [
            ("碎星", [0]),          # 不是历战阵营
            ("山脉", [0, 0]),        # 重复格
            ("山脉", [9]),           # 越界
            ("山脉", [-1, 0]),       # 越界
            ("山脉", []),            # 空格
            ("山脉", [0], 2),        # need > 勾选格
            ("山脉", [0, 1], 0),     # need < 1
        ]

        for args in bad_calls:

            with self.assertRaises(ValueError, msg="args=%r 应被拒" % (args,)):

                mod.request_team(*args)

    def test_request_team_accepts_all_six_factions(self):

        mod = load_team_module()

        for faction in mod.FACTIONS:

            mod.request_team(faction, [3, 5])

            pending = mod.take_request()

            self.assertEqual(pending["faction"], faction)


# ------------------------------------------------------------------
# 棋盘像素判据（真帧）
# ------------------------------------------------------------------

class BoardPixelTest(unittest.TestCase):

    def test_board_states_on_real_frame(self):

        mod = load_team_module()

        states = mod.board_states(_fixture("formation_page.png"))

        self.assertEqual(
            states,
            [
                "empty", "occupied", "empty",
                "empty", "occupied", "occupied",
                "occupied", "occupied", "occupied",
            ],
        )

    def test_verify_cell_empty_and_occupied_on_real_frame(self):

        mod = load_team_module()

        image = _fixture("formation_page.png")

        self.assertTrue(mod.verify_cell_empty(image, 0))
        self.assertFalse(mod.verify_cell_occupied(image, 0))
        self.assertTrue(mod.verify_cell_occupied(image, 1))
        self.assertFalse(mod.verify_cell_empty(image, 1))

    def test_verify_invalid_index_fail_closed(self):

        mod = load_team_module()

        image = _fixture("formation_page.png")

        for index in (9, -1, None, "1"):

            self.assertFalse(mod.verify_cell_empty(image, index))
            self.assertFalse(mod.verify_cell_occupied(image, index))


# ------------------------------------------------------------------
# Custom action（假 context，断言零拖拽）
# ------------------------------------------------------------------

class _Job(object):

    def wait(self):
        return self

    def get(self):
        return None


class FakeController(object):

    def __init__(self):

        self.clicks = []
        self.swipes = []

    def post_click(self, x, y):

        self.clicks.append((int(x), int(y)))
        return _Job()

    def post_swipe(self, sx, sy, tx, ty, duration=0):

        self.swipes.append((int(sx), int(sy), int(tx), int(ty)))
        return _Job()

    def post_screencap(self):

        return _Job()


class FakeContext(object):

    def __init__(self):

        self.tasker = types.SimpleNamespace(controller=FakeController())
        self.tasks = []

        class _Rec(object):

            def wait(self):
                return self

            def get(self):
                return None

        self._rec = _Rec

    def run_recognition(self, *a, **k):

        return self._rec()

    def run_task(self, entry):

        self.tasks.append(entry)
        return _Job()


class _Argv(object):

    def __init__(self, param):

        self.custom_action_param = json.dumps(param, ensure_ascii=False)


def _patch(mod, **kw):

    saved = {}

    for name, value in kw.items():

        saved[name] = getattr(mod, name)
        setattr(mod, name, value)

    return saved


def _restore(mod, saved):

    for name, value in saved.items():
        setattr(mod, name, value)


class HandleRequestTest(unittest.TestCase):

    def test_abort_insufficient_candidates_does_not_drag(self):

        mod = load_team_module()
        mod.take_request()

        context = FakeContext()

        words = [
            # P-238：阵营表无归属的「拉」不再算候选；换成真正的山脉卡（昆仑），
            # 才能复现「只凑到 1 格」这条分支。
            {"text": "昆仑", "box": (795, 560, 60, 22)},
            {"text": "02", "box": (906, 508, 19, 16)},
            {"text": "琶音", "box": (795, 630, 60, 22)},
        ]

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _anchor_visible=lambda ctx, image: True,
            _apply_faction_filter=lambda ctx, faction: True,
            _ocr_words=lambda ctx, image, roi: words,
        )

        try:
            ok = mod.handle_request(
                context,
                _Argv({"faction": "山脉", "cells": [0, 4], "need": 2}),
            )
        finally:
            _restore(mod, saved)

        self.assertTrue(ok)
        self.assertEqual(context.tasker.controller.swipes, [])
        self.assertEqual(context.tasker.controller.clicks, [])
        self.assertFalse(mod._STATE["last"]["ok"])
        self.assertIn("2 格", mod._STATE["last"]["reason"])

    def test_missing_formation_anchor_fail_closed(self):

        mod = load_team_module()
        mod.take_request()

        context = FakeContext()

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _anchor_visible=lambda ctx, image: False,
            _team_page_visible=lambda ctx, image: False,
        )

        try:
            ok = mod.handle_request(
                context,
                _Argv({"faction": "山脉", "cells": [0, 4], "need": 2}),
            )
        finally:
            _restore(mod, saved)

        # P-237c：编队页和队伍页都不成立 → fail-closed，返回 False（pipeline 落
        # 历战试炼-换队_未确认 可读失败出口），仍然零点击零拖拽。
        self.assertFalse(ok)
        self.assertEqual(context.tasker.controller.swipes, [])
        self.assertEqual(context.tasker.controller.clicks, [])
        self.assertIn("编队页", mod._STATE["last"]["reason"])
        self.assertIn("队伍页", mod._STATE["last"]["reason"])

    def test_team_page_enters_formation_by_clicking_role_card(self):

        mod = load_team_module()
        mod.take_request()

        context = FakeContext()

        anchors = iter([False, True])

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _anchor_visible=lambda ctx, image: next(anchors, True),
            _team_page_visible=lambda ctx, image: True,
            _apply_faction_filter=lambda ctx, faction: True,
        )

        try:
            mod.handle_request(
                context,
                _Argv({"faction": "山脉", "cells": [0, 4], "need": 2}),
            )
        finally:
            _restore(mod, saved)

        # 先在队伍页：只点一次角色卡 (503,390) 进编队页，绝不拖拽。
        self.assertEqual(context.tasker.controller.clicks, [mod.ROLE_CARD_POINT])
        self.assertEqual(context.tasker.controller.swipes, [])

    def test_team_page_click_not_landing_fails_closed(self):

        mod = load_team_module()
        mod.take_request()

        context = FakeContext()

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _anchor_visible=lambda ctx, image: False,
            _team_page_visible=lambda ctx, image: True,
            _apply_faction_filter=lambda ctx, faction: True,
        )

        try:
            ok = mod.handle_request(
                context,
                _Argv({"faction": "山脉", "cells": [0, 4], "need": 2}),
            )
        finally:
            _restore(mod, saved)

        self.assertFalse(ok)
        # P-241：一次没进编队页会重试，最多 ROLE_CARD_TRIES 次（同一坐标，不盲点别处）。
        self.assertEqual(
            context.tasker.controller.clicks,
            [mod.ROLE_CARD_POINT] * mod.ROLE_CARD_TRIES,
        )
        self.assertEqual(context.tasker.controller.swipes, [], "点角色卡进不去时绝不拖格子")
        self.assertIn("编队页", mod._STATE["last"]["reason"])

    def test_leave_formation_requires_team_page(self):

        mod = load_team_module()

        context = FakeContext()

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _team_page_visible=lambda ctx, image: False,
        )
        try:
            arrived = mod._leave_formation(context)
        finally:
            _restore(mod, saved)

        self.assertFalse(arrived, "退出后认不到「开始行动」不算回到队伍页")
        self.assertIn("历战试炼_编队_退出回队伍页", context.tasks)

        context2 = FakeContext()
        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _team_page_visible=lambda ctx, image: True,
        )
        try:
            arrived = mod._leave_formation(context2)
        finally:
            _restore(mod, saved)

        self.assertTrue(arrived)

    def test_unknown_faction_from_param_fail_closed(self):

        mod = load_team_module()
        mod.take_request()

        context = FakeContext()

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _anchor_visible=lambda ctx, image: True,
        )

        try:
            ok = mod.handle_request(
                context,
                _Argv({"faction": "碎星", "cells": [0, 4], "need": 2}),
            )
        finally:
            _restore(mod, saved)

        self.assertTrue(ok)
        self.assertEqual(context.tasker.controller.clicks, [])
        self.assertEqual(context.tasker.controller.swipes, [])


# ------------------------------------------------------------------
# 夹具与筛选面板
# ------------------------------------------------------------------

class FixtureTest(unittest.TestCase):

    def test_fixtures_present(self):

        for name in ("formation_page.png", "filter_panel.png"):

            path = _fixture(name)

            self.assertTrue(os.path.isfile(path), path)
            self.assertGreater(os.path.getsize(path), 100 * 1024, path)

    def test_faction_chips_cover_six_factions(self):

        mod = load_team_module()

        self.assertEqual(
            sorted(mod.FACTIONS),
            sorted(["山脉", "乐团", "不朽", "气象", "虫洞", "灭刃"]),
        )

        for faction in mod.FACTIONS:

            self.assertIn(faction, mod.FACTION_CHIP)

        for chip in mod.FACTION_CHIP.values():

            x, y = chip

            self.assertTrue(300 <= x <= 1100, chip)
            self.assertTrue(180 <= y <= 300, chip)


# ------------------------------------------------------------------
# 槽位会变：拖入前必须按名字重读候选列表（lead review 2026-11-28 第 1 条）
# ------------------------------------------------------------------

class PlaceAfterClearTest(unittest.TestCase):

    def test_place_uses_fresh_slot_after_list_shift(self):

        mod = load_team_module()
        context = FakeContext()

        # 撤人后候选列表多了一张卡：灼碧 从 slot 3 整体后移到 slot 4。
        # 仍用撤人前读到的 slot 3 就会拖错人（错人也照样占格成功，不报错）。
        names = {4: "灼碧"}

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _read_candidates=lambda ctx, image: (names, {}),
            _slot_name=lambda ctx, slot: "灼碧",
            read_roster=lambda ctx: None,
            verify_cell_occupied=lambda image, index, roi=None, context=None: True,
        )

        try:
            ok = mod._place_candidate(context, "灼碧", 0)
        finally:
            _restore(mod, saved)

        self.assertTrue(ok)

        slots = mod.build_character_slots()
        self.assertEqual(slots[4]["drag_point"], (1016, 297))

        # P-239：名字框读不出时会先回顶候选列表（4 次滑动），那几次不算拖拽。
        top = mod.CANDIDATE_TOP_SCROLL[:2]
        drags = [item for item in context.tasker.controller.swipes if item[:2] != top]
        self.assertEqual(drags, [(1016, 297, 268, 246)])

    def test_place_missing_name_aborts_with_zero_drag(self):

        mod = load_team_module()
        context = FakeContext()

        fails = []
        fake_diag = types.SimpleNamespace(
            fail=lambda *a, **k: fails.append((a, k)),
            notify=lambda *a, **k: None,
            stage=lambda *a, **k: None,
            done=lambda *a, **k: None,
        )

        saved = _patch(
            mod,
            _screencap=lambda ctx: object(),
            _read_candidates=lambda ctx, image: ({0: "灼碧"}, {}),
            diag=fake_diag,
        )

        try:
            ok = mod._place_candidate(context, "赤夕", 0)
        finally:
            _restore(mod, saved)

        self.assertFalse(ok)
        # P-239：_locate_slot 会先慢扫（下滑/上滑各一屏）再断定找不到；
        # 允许这两次列表滚动，但绝不允许任何一次拖向九宫格。
        allowed = {mod.CANDIDATE_SCAN_DOWN, mod.CANDIDATE_SCAN_UP}
        self.assertTrue(all(swipe in allowed for swipe in context.tasker.controller.swipes))
        self.assertEqual(len(fails), 1)
        self.assertIn("找不到", str(fails[0][0]))
        self.assertIn("赤夕", str(fails[0][0]))

    def test_apply_plan_rejects_duplicate_names(self):

        mod = load_team_module()
        context = FakeContext()

        plan = {
            "ok": True,
            "chosen": [
                {"name": "灼碧", "slot": 3, "cell": 0, "width": 1},
                {"name": "灼碧", "slot": 7, "cell": 4, "width": 1},
            ],
        }

        saved = _patch(mod, _screencap=lambda ctx: object())

        try:
            ok = mod._apply_plan(context, plan)
        finally:
            _restore(mod, saved)

        self.assertFalse(ok)
        self.assertEqual(context.tasker.controller.swipes, [])


# ------------------------------------------------------------------
# 上层可读结果（lead review 第 2 条）
# ------------------------------------------------------------------

class LastResultTest(unittest.TestCase):

    def test_last_result_empty_before_any_run(self):

        mod = load_team_module()

        self.assertEqual(mod.last_result(), {})

    def test_last_result_reflects_skip_and_is_a_copy(self):

        mod = load_team_module()

        mod._skip("测试原因")

        result = mod.last_result()

        self.assertFalse(result["ok"])
        self.assertIn("测试原因", result["reason"])

        result["reason"] = "被外部改掉"

        self.assertIn("测试原因", mod.last_result()["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
