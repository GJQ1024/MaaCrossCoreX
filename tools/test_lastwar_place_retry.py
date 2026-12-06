# -*- coding: utf-8 -*-
"""P-245：入队拖拽重试 + 兜底认人基线（agent/lastwar_team.py）的离线测试。

背景（真机 2026-11-29 05:08）：
  1. 收尾还原时「波塞冬 → 格 2」一次拖拽没生效就放弃，队伍留成 4/5；
  2. 兜底认人一直拿**开局快照**的队伍名单做基线，第一次换人后必然读到
     「缺 2 人 + 多 1 人」，第二个格永远认不出被撤的是谁。

这里只用桩替换 I/O 原语（截图/拖拽/读上阵数），被测逻辑走真实代码。
"""

import importlib.util
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
MODULE_PATH = os.path.join(AGENT, "lastwar_team.py")


def _install_maa_stub():
    """假 maa 包：只满足 import，不连设备。"""

    if "maa" in sys.modules and getattr(sys.modules["maa"], "_p245_stub", False):
        return

    maa = types.ModuleType("maa")
    maa._p245_stub = True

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

    custom_action.CustomAction = CustomAction
    context_mod.Context = object
    tasker_mod.Tasker = object
    controller_mod.Controller = object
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

    _install_maa_stub()

    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)

    spec = importlib.util.spec_from_file_location("lastwar_team_p245", MODULE_PATH)

    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % MODULE_PATH)

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class _FakeDiag(object):

    def __init__(self):

        self.fails = []
        self.infos = []
        self.warnings = []

    def fail(self, cond, actual=None, expect=None, **kw):

        self.fails.append({"cond": cond, "actual": actual, "expect": expect})

    def info(self, *a, **k):

        self.infos.append((a, k))

    def warning(self, *a, **k):

        self.warnings.append((a, k))

    def stage(self, *a, **k):
        pass

    def done(self, *a, **k):
        pass


class _Patch(object):

    def __init__(self, mod, **kw):

        self.mod = mod
        self.kw = kw
        self.saved = {}

    def __enter__(self):

        for name, value in self.kw.items():

            self.saved[name] = getattr(self.mod, name)
            setattr(self.mod, name, value)

        return self

    def __exit__(self, *exc):

        for name, value in self.saved.items():
            setattr(self.mod, name, value)

        return False


class PlaceRetryTest(unittest.TestCase):
    """_place_candidate 包装器：只有「上阵数没涨、无吐司」这一档重拖。"""

    def _run(self, counts, blocked=False, roster=lambda ctx: None):
        """counts = 每次 read_team_count 依次返回的上阵数。

        roster：桩 read_roster 的返回值（None = 读不出队伍实名，走旧的重拖路径）。
        """

        mod = load_team_module()
        mod._reset_swap_state()

        if roster == "page_lost":

            def _roster_stub(ctx):

                mod._SWAP["page_lost"] = True
                return None

            roster = _roster_stub

        diag = _FakeDiag()
        swipes = []
        seq = list(counts)

        def _count(context, image):

            if not seq:
                return seq_last[0]

            value = seq.pop(0)
            seq_last[0] = value
            return value

        seq_last = [None]

        with _Patch(
            mod,
            diag=diag,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda ctx: object(),
            _locate_slot=lambda ctx, image, name, allow_filter=True: 0,
            _ensure_card_fully_visible=lambda ctx, name, slot: slot,
            _slot_name=lambda ctx, slot: "波塞冬",
            read_team_count=_count,
            read_team_power=lambda ctx, image: None,
            read_place_blocked=lambda ctx, image: blocked,
            read_roster=roster,
            _find_name_box=lambda ctx, image, name: None,
            _scroll_candidates_to_top=lambda ctx: True,
            _locate_slot_from_top=lambda ctx, name: 0,
            _swipe=lambda ctx, sx, sy, tx, ty, *a: swipes.append((sx, sy, tx, ty)),
        ):

            ok = mod._place_candidate(None, "波塞冬", 1, set())

        return mod, ok, swipes, diag

    def test_first_drag_not_taking_then_retry_succeeds(self):

        mod, ok, swipes, diag = self._run([5, 5, 5, 6])

        self.assertTrue(ok)
        self.assertEqual(len(swipes), 2)
        self.assertEqual(diag.fails, [])

    def test_all_attempts_failing_reports_once(self):

        tries = load_team_module().PLACE_TRIES

        mod, ok, swipes, diag = self._run([5, 5] * tries)

        self.assertFalse(ok)
        self.assertEqual(len(swipes), tries)
        self.assertEqual(len(diag.fails), 1)
        self.assertIn("连拖", diag.fails[0]["cond"])

    def test_toast_rejection_does_not_retry(self):

        mod, ok, swipes, diag = self._run([5, 5], blocked=True)

        self.assertFalse(ok)
        self.assertEqual(len(swipes), 1)
        self.assertEqual(len(diag.fails), 1)
        self.assertIn("拖入被拒", diag.fails[0]["cond"])

    def test_single_success_does_not_retry(self):

        mod, ok, swipes, diag = self._run([4, 5])

        self.assertTrue(ok)
        self.assertEqual(len(swipes), 1)
        self.assertEqual(diag.fails, [])

    def test_roster_shows_name_then_no_retry(self):
        # P-238：上阵数没涨，但队伍页实名里已有目标角色 ⇒ 按已入队处理，不再重拖。
        mod, ok, swipes, diag = self._run([5, 5], roster=lambda ctx: ["波塞冬", "乌琳"])

        self.assertTrue(ok)
        self.assertEqual(len(swipes), 1, "实名已确认就不该再拖一次")
        self.assertEqual(diag.fails, [])

    def test_roster_missing_name_then_still_retries(self):
        # 实名明确没有目标角色 ⇒ 确实是没拖进去，走原重拖路径。
        mod, ok, swipes, diag = self._run(
            [5, 5, 5, 6], roster=lambda ctx: ["乌琳", "洛贝拉"]
        )

        self.assertTrue(ok)
        self.assertEqual(len(swipes), 2)
        self.assertEqual(diag.fails, [])

    def test_page_lost_aborts_without_retry(self):
        # 读不到队伍实名时不能猜：直接失败（否则重拖会把已换好的人再换一次）。
        mod, ok, swipes, diag = self._run([5, 5], roster="page_lost")

        self.assertFalse(ok)
        self.assertEqual(len(swipes), 1, "读不到实名时不应重拖")
        self.assertTrue(diag.fails)
        self.assertIn("读不到队伍实名", diag.fails[0]["cond"])

    def test_constants_and_state_reset(self):

        mod = load_team_module()

        self.assertGreaterEqual(mod.PLACE_TRIES, 2)
        self.assertGreater(mod.PLACE_RETRY_SETTLE, 0)
        self.assertIn("place_retry", mod._SWAP)

        mod._SWAP["place_retry"] = True
        mod._reset_swap_state()

        self.assertFalse(mod._SWAP["place_retry"])


class TopScrollFallbackTest(unittest.TestCase):
    """P-239：名字框读不出时先回顶，再按名字框反推落点；不按已错位的静态网格拖。"""

    def test_top_scroll_then_name_box(self):

        mod = load_team_module()
        mod._reset_swap_state()

        diag = _FakeDiag()
        swipes = []
        counts = [4, 5]
        boxes = [None] * mod.SLOT_NAME_TRIES + [(783, 177, 82, 22)]

        with _Patch(
            mod,
            diag=diag,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda ctx: object(),
            _locate_slot=lambda ctx, image, name, allow_filter=True: 2,
            build_character_slots=lambda: [{"drag_point": (900, 300)} for _ in range(9)],
            _ensure_card_fully_visible=lambda ctx, name, slot: slot,
            _slot_name=lambda ctx, slot: "女王蜂",
            _find_name_box=lambda ctx, image, name: boxes.pop(0) if boxes else None,
            read_team_count=lambda ctx, image: counts.pop(0) if counts else 5,
            read_team_power=lambda ctx, image: None,
            read_place_blocked=lambda ctx, image: False,
            verify_cell_occupied=lambda image, cell, context=None: True,
            read_roster=lambda ctx: None,
            _swipe=lambda ctx, sx, sy, tx, ty, *a: swipes.append((sx, sy, tx, ty)),
        ):
            ok = mod._place_candidate_once(None, "女王蜂", 3)

        self.assertTrue(ok, diag.fails)
        top_scrolls = [item for item in swipes if item[:2] == (860, 300)]
        drags = [item for item in swipes if item[:2] != (860, 300)]
        self.assertTrue(top_scrolls, "名字框读不出时应先回顶")
        self.assertEqual(len(drags), 1, "拖拽本身应只有一次 motionevent 序列")
        self.assertEqual(diag.fails, [])


class LiveTeamNamesTest(unittest.TestCase):
    """兜底认人的基线必须是「当前队伍名单」，不能一直用开局快照。"""

    def _source(self):

        with open(MODULE_PATH, "r", encoding="utf-8") as handle:
            return handle.read()

    def test_apply_plan_tracks_live_team_names(self):

        source = self._source()

        self.assertIn(
            'live_team_names = [name for name in (snapshot.get("team_names") or []) if name]',
            source,
        )
        self.assertIn("_clear_cell(context, cell, live_team_names)", source)
        self.assertIn("live_team_names.remove(raw_name)", source)
        self.assertIn("live_team_names.append(placed_name)", source)

    def test_clear_cell_no_longer_reads_snapshot_directly(self):

        source = self._source()

        self.assertNotIn('context, cell, snapshot.get("team_names")', source)


class IdentityRelocateTest(unittest.TestCase):
    """候选卡名字读错（OCR 噪声）时，按名字重定位一次再决定拖不拖。

    真机 2026-11-29 14:16：slot0 把「女王蜂」读成「女十整」→ 旧代码直接 abort，
    整轮换队作废并触发还原。读错一次不等于拖错人，重找一次就能救回来。
    """

    def _place(self, reads, locate_seq):
        mod = load_team_module()
        mod._reset_swap_state()
        diag = _FakeDiag()
        swipes = []
        names = list(reads)
        slots = list(locate_seq)
        counts = [4, 5]

        def _slot_name(ctx, slot):
            return names.pop(0) if names else None

        def _locate(ctx, image, name, allow_filter=True):
            return slots.pop(0) if slots else None

        with _Patch(
            mod,
            diag=diag,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda ctx: object(),
            _locate_slot=_locate,
            build_character_slots=lambda: [{"drag_point": (900, 300)} for _ in range(9)],
            _ensure_card_fully_visible=lambda ctx, name, slot: slot,
            _slot_name=_slot_name,
            _find_name_box=lambda ctx, image, name: None,
            read_team_count=lambda ctx, image: counts.pop(0) if counts else 5,
            read_team_power=lambda ctx, image: None,
            read_place_blocked=lambda ctx, image: False,
            verify_cell_occupied=lambda image, cell, context=None: True,
            _scroll_candidates_to_top=lambda ctx: True,
            _locate_slot_from_top=lambda ctx, name: 0,
            _swipe=lambda ctx, sx, sy, tx, ty, *a: swipes.append((sx, sy, tx, ty)),
        ):
            ok = mod._place_candidate_once(None, "女王蜂", 3)

        return mod, ok, swipes, diag

    def test_misread_then_relocated_still_drags(self):
        # 第一次定位 slot0 读成「女十整」；重定位到 slot4，读回「女王蜂」
        mod, ok, swipes, diag = self._place(["女十整", "女王蜂"], [0, 4])
        self.assertTrue(ok, diag.fails)
        self.assertEqual(len(swipes), 1)
        self.assertEqual(diag.fails, [])

    def test_relocate_also_fails_then_aborts(self):
        mod, ok, swipes, diag = self._place(["女十整", "女十整"], [0, 4])
        self.assertFalse(ok)
        self.assertEqual(swipes, [], "复核不过绝不能拖")
        self.assertTrue(diag.fails)
        self.assertTrue(
            any("候选卡" in item["cond"] for item in diag.fails),
            "abort 原因必须落在候选卡身份/定位上：%r" % (diag.fails,),
        )


class LocateFromTopTest(unittest.TestCase):
    """P-239：扫出来的 slot 只对那一帧有效；必须先回顶、再逐屏读、命中即返回该帧的 slot。"""

    def _run(self, screens):

        mod = load_team_module()
        diag = _FakeDiag()
        swipes = []
        queue = list(screens)
        calls = {"tops": 0}

        def _top(ctx):

            calls["tops"] += 1
            return True

        def _read(ctx, image):

            return (queue.pop(0) if queue else {}, {})

        with _Patch(
            mod,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda ctx: object(),
            _scroll_candidates_to_top=_top,
            _read_candidates=_read,
            _faction_hits=lambda names, faction=None: {
                name: slot for name, slot in (names or {}).items() if isinstance(slot, int)
            },
            _swipe=lambda ctx, sx, sy, tx, ty, *a: swipes.append((sx, sy, tx, ty)),
        ):
            slot = mod._locate_slot_from_top(None, "裂空")

        return slot, swipes, calls

    def test_hit_on_first_screen_needs_no_swipe(self):

        slot, swipes, calls = self._run([{"裂空": 5}])

        self.assertEqual(slot, 5)
        self.assertEqual(calls["tops"], 1, "必须先回顶再读")
        self.assertEqual(swipes, [], "第一屏就命中，不该再滑")

    def test_hit_on_second_screen_returns_that_slot(self):

        slot, swipes, calls = self._run([{}, {"裂空": 8}])

        self.assertEqual(slot, 8)
        self.assertEqual(calls["tops"], 1)
        self.assertEqual(len(swipes), 1, "第一屏没命中才下滑一屏")

    def test_not_found_returns_none(self):

        slot, swipes, _calls = self._run([{}, {}, {}, {}])

        self.assertIsNone(slot)


class NoBlindDragTest(unittest.TestCase):
    """P-240：回顶后既读不到名字框、也没有当帧命中时，绝不按静态网格盲拖。"""

    def _run(self, fresh_slot, counts=(5, 5, 5, 5)):

        mod = load_team_module()
        diag = _FakeDiag()
        swipes = []
        seq = list(counts)
        seq_last = [5]

        def _count(context, image):

            if not seq:
                return seq_last[0]

            value = seq.pop(0)
            seq_last[0] = value
            return value

        with _Patch(
            mod,
            diag=diag,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda ctx: object(),
            _locate_slot=lambda ctx, image, name, allow_filter=True: 2,
            _ensure_card_fully_visible=lambda ctx, name, slot: slot,
            _slot_name=lambda ctx, slot: "裂空",
            read_team_count=_count,
            read_team_power=lambda ctx, image: None,
            read_place_blocked=lambda ctx, image: None,
            read_roster=lambda ctx: ["洛贝拉"],
            _find_name_box=lambda ctx, image, name: None,
            _scroll_candidates_to_top=lambda ctx: True,
            _locate_slot_from_top=lambda ctx, name: fresh_slot,
            _swipe=lambda ctx, sx, sy, tx, ty, *a: swipes.append((sx, sy, tx, ty)),
        ):

            ok = mod._place_candidate(None, "裂空", 3, set())

        return ok, swipes, diag

    def test_unknown_position_never_drags(self):

        ok, swipes, diag = self._run(None)

        self.assertFalse(ok)
        self.assertEqual(swipes, [], "定位不可信时一次都不许拖")
        self.assertTrue(any("没有" in str(f.get("cond")) for f in diag.fails), diag.fails)

    def test_verified_position_still_drags(self):

        ok, swipes, _diag = self._run(2, counts=(5, 6))

        self.assertEqual(len(swipes), 1)


class P238NoneCountRosterTest(unittest.TestCase):
    """P-238：read_team_count 读不出（before/after 为 None）时也要先走 toast + 队伍实名核对。"""

    def _run(self, counts, occupied=True, blocked=False, roster=lambda ctx: None):
        mod = load_team_module()
        mod._reset_swap_state()

        if roster == "page_lost":
            def _roster_stub(ctx):
                mod._SWAP["page_lost"] = True
                return None
            roster = _roster_stub

        diag = _FakeDiag()
        swipes = []
        seq = list(counts)
        seq_last = [None]

        def _count(context, image):
            if not seq:
                return seq_last[0]
            val = seq.pop(0)
            seq_last[0] = val
            return val

        with _Patch(
            mod,
            diag=diag,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda ctx: object(),
            _locate_slot=lambda ctx, image, name, allow_filter=True: 0,
            _ensure_card_fully_visible=lambda ctx, name, slot: slot,
            _slot_name=lambda ctx, slot: "波塞冬",
            read_team_count=_count,
            read_team_power=lambda ctx, image: None,
            read_place_blocked=lambda ctx, image: blocked,
            verify_cell_occupied=lambda image, cell, context=None: occupied,
            read_roster=roster,
            _find_name_box=lambda ctx, image, name: (783, 177, 82, 22),
            _scroll_candidates_to_top=lambda ctx: True,
            _locate_slot_from_top=lambda ctx, name: 0,
            _swipe=lambda ctx, sx, sy, tx, ty, *a: swipes.append((sx, sy, tx, ty)),
        ):
            ok = mod._place_candidate(None, "波塞冬", 1, set())

        return mod, ok, swipes, diag

    def test_none_count_occupied_but_roster_missing_retries_instead_of_false_ok(self):
        # 计数读不出且像素被旧卡误判 occupied=True，但实名没有目标角色 ⇒ 不能误判成功，先重拖再由实名确认
        rosters = [["乌琳", "洛贝拉"], ["波塞冬", "乌琳"]]
        mod, ok, swipes, diag = self._run(
            [None, None],
            occupied=True,
            roster=lambda ctx: rosters.pop(0),
        )
        self.assertTrue(ok)
        self.assertEqual(len(swipes), 2)
        self.assertEqual(diag.fails, [])

    def test_none_count_roster_confirms_without_retry(self):
        # 计数读不出，occupied=False，但队伍页实名已经有目标角色 ⇒ 按已入队处理
        mod, ok, swipes, diag = self._run(
            [4, None],
            occupied=False,
            roster=lambda ctx: ["波塞冬", "乌琳"],
        )
        self.assertTrue(ok)
        self.assertEqual(len(swipes), 1)
        self.assertEqual(diag.fails, [])

    def test_none_count_page_lost_aborts_without_pixel_fallback(self):
        # 计数读不出且回不到队伍页时，即使 occupied=True 也不能凭像素猜成功
        mod, ok, swipes, diag = self._run(
            [None, None],
            occupied=True,
            roster="page_lost",
        )
        self.assertFalse(ok)
        self.assertEqual(len(swipes), 1)
        self.assertTrue(any("队伍实名" in f["cond"] for f in diag.fails), diag.fails)


if __name__ == "__main__":
    unittest.main(verbosity=2)
