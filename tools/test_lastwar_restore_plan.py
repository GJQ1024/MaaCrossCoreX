# -*- coding: utf-8 -*-
"""P-251 历战收尾还原：格位基线 + plan_restore + restore_after_run（离线测试）。

用户 2026-11-30 m15688/m15703 口径：
  - 打完把队伍还原到「本次任务开跑前」的样子；
  - 还原失败 ⇒ 任务判失败（不静默 succeeded），并给出「格N 应为 XXX」；
  - 开关 restore_after_run 默认开。

复用 tools/test_lastwar_team.py 的 maa stub / FakeContext / _patch。
"""

import os
import sys
import tempfile
import time
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402


def load_team():
    return base.load_team_module()


def fake_diag():
    fails = []
    dones = []
    stages = []

    diag = types.SimpleNamespace(
        fail=lambda *a, **k: fails.append((a, k)),
        notify=lambda *a, **k: None,
        stage=lambda *a, **k: stages.append((a, k)),
        done=lambda *a, **k: dones.append((a, k)),
    )

    return diag, fails, dones, stages


def _quiet_time(now=None):
    return types.SimpleNamespace(
        sleep=lambda *_a, **_k: None,
        time=lambda: time.time() if now is None else now,
        strftime=time.strftime,
    )


class PlanRestoreTest(unittest.TestCase):
    """plan_restore：只认格位配对，读不全就不猜。"""

    def test_same_layout_is_noop(self):
        mod = load_team()
        plan = mod.plan_restore([0, 5, 6, 7, 8], ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
                                [0, 5, 6, 7, 8], ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"])
        self.assertTrue(plan["noop"])
        self.assertEqual(plan["clear"], [])
        self.assertEqual(plan["place"], [])
        self.assertIn("一致", plan["reason"])

    def test_wrong_members_clear_and_place(self):
        mod = load_team()
        plan = mod.plan_restore([0, 5], ["波塞冬", "乌琳"], [0, 5], ["幽兰", "女王蜂"])
        self.assertFalse(plan["noop"])
        self.assertEqual(plan["clear"], [0, 5])
        self.assertEqual(plan["place"], [(0, "波塞冬"), (5, "乌琳")])
        self.assertFalse(plan["uncertain"])

    def test_extra_cell_is_cleared(self):
        mod = load_team()
        plan = mod.plan_restore([0], ["波塞冬"], [0, 7], ["波塞冬", "赤夕"])
        self.assertFalse(plan["noop"])
        self.assertEqual(plan["clear"], [7])
        self.assertEqual(plan["place"], [])

    def test_missing_cell_is_placed(self):
        mod = load_team()
        plan = mod.plan_restore([0, 7], ["波塞冬", "赤夕"], [0], ["波塞冬"])
        self.assertEqual(plan["clear"], [])
        self.assertEqual(plan["place"], [(7, "赤夕")])
        self.assertFalse(plan["noop"], "缺人时必须给 place，不能 no-op")

    def test_names_short_is_uncertain(self):
        mod = load_team()
        plan = mod.plan_restore([0, 5, 6], ["波塞冬", "乌琳", "雪女"],
                                [0, 5, 7], ["波塞冬", "乌琳"])
        self.assertTrue(plan["uncertain"])
        self.assertEqual(plan["clear"], [7])
        self.assertEqual(plan["place"], [])
        self.assertFalse(plan["noop"])
        self.assertIn("没读全", plan["reason"])

    def test_no_baseline_is_noop(self):
        mod = load_team()
        for cells, names in (([], []), ([0, 5], []), (None, ["波塞冬"])):
            plan = mod.plan_restore(cells, names, [0], ["幽兰"])
            self.assertTrue(plan["noop"])
            self.assertIn("没有可用的队伍基线", plan["reason"])


class BaselineFreshTest(unittest.TestCase):
    """_baseline_fresh：只有「带格位+名字且没过期」的盘上基线才沿用它。"""

    def test_without_cells_is_not_fresh(self):
        mod = load_team()
        data = {"team_names": ["波塞冬"], "run_id": int(time.time()), "cells": None}
        self.assertFalse(mod._baseline_fresh(data))

    def test_without_names_is_not_fresh(self):
        mod = load_team()
        data = {"team_names": [], "run_id": int(time.time()), "cells": [0]}
        self.assertFalse(mod._baseline_fresh(data))

    def test_expired_is_not_fresh(self):
        mod = load_team()
        data = {
            "team_names": ["波塞冬"],
            "cells": [0],
            "run_id": int(time.time()) - mod.BASELINE_TTL - 60,
        }
        self.assertFalse(mod._baseline_fresh(data))

    def test_fresh_baseline_is_kept(self):
        mod = load_team()
        data = {"team_names": ["波塞冬"], "cells": [0], "run_id": int(time.time()) - 60}
        self.assertTrue(mod._baseline_fresh(data))


class WriteStateBaselineTest(unittest.TestCase):
    """_write_state：同一任务里后续阵营不许覆盖收尾要用的基线。"""

    def test_fresh_baseline_is_not_overwritten(self):
        mod = load_team()
        tmpdir = tempfile.mkdtemp(prefix="p251_")
        path = os.path.join(tmpdir, "lastwar_state.json")
        existing = {
            "count": 5,
            "team_power": 51035,
            "cells": [0, 5, 6, 7, 8],
            "team_names": ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
            "run_id": int(time.time()) - 120,
            "created_at": "2026-11-30 04:00:00",
        }
        snapshot = {"count": 4, "team_power": 41878, "cells": [0, 5, 6, 7],
                    "team_names": ["幽兰", "女王蜂", "雪女", "阿卡"], "run_id": 1800000000}

        saved = base._patch(mod, SNAPSHOT_PATH=path, _load_state_file=lambda: dict(existing))
        try:
            mod._write_state(None, snapshot)
        finally:
            base._restore(mod, saved)

        self.assertFalse(os.path.exists(path), "沿用基线时不该写盘")
        self.assertEqual(snapshot["run_id"], existing["run_id"])
        self.assertEqual(snapshot["created_at"], "2026-11-30 04:00:00")

    def test_stale_baseline_is_replaced_with_cells(self):
        mod = load_team()
        tmpdir = tempfile.mkdtemp(prefix="p251_")
        path = os.path.join(tmpdir, "lastwar_state.json")
        stale = {"team_names": ["旧人"], "cells": [3], "run_id": 1, "count": 1}
        snapshot = {"count": 5, "team_power": 51035, "cells": [0, 5, 6, 7, 8],
                    "team_names": ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"], "run_id": 42}

        saved = base._patch(mod, SNAPSHOT_PATH=path, _load_state_file=lambda: dict(stale))
        try:
            mod._write_state(None, snapshot)
        finally:
            base._restore(mod, saved)

        import json

        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)

        self.assertEqual(data["cells"], [0, 5, 6, 7, 8])
        self.assertEqual(data["team_names"], ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"])
        self.assertEqual(data["run_id"], 42)


class RestoreAfterRunTest(unittest.TestCase):
    """restore_after_run：成功回基线，失败必须 False + diag.fail 带人工补人清单。"""

    def _env(self, mod, baseline, board, power=51035, open_ok=True, roster=None,
             place_ok=True, remove_ok=True, left=None):
        diag, fails, dones, stages = fake_diag()
        state = {"board": dict(board), "power": power}
        calls = {"remove": [], "place": [], "open": []}

        def open_fn(ctx):
            calls["open"].append(1)
            return (True, "") if open_ok else (False, "回不到编队页")

        def remove_fn(ctx, cell):
            calls["remove"].append(int(cell))
            if not remove_ok:
                return False
            state["board"].pop(int(cell), None)
            return True

        def clear_fn(ctx, cell, expected=None, identify=True):
            calls["remove"].append(int(cell))
            calls.setdefault("identify", []).append(identify)
            if not remove_ok:
                return False, None
            return True, state["board"].pop(int(cell), None)

        def place_fn(ctx, name, cell):
            calls["place"].append((int(cell), name))
            if not place_ok:
                return False
            state["board"][int(cell)] = name
            return True

        def board_states_fn(image, roi=None, context=None):
            return [
                "occupied" if index in state["board"] else "empty"
                for index in range(9)
            ]

        def roster_fn(ctx):
            # P-252：默认按当前棋盘推导（撤/补之后名单会变），显式传 list 时用固定名单
            if callable(roster):
                return list(roster(state["board"]))
            return list(roster) if roster is not None else list(state["board"].values())

        saved = base._patch(
            mod,
            _load_state_file=lambda: dict(baseline),
            _open_formation_for_restore=open_fn,
            read_roster=roster_fn,
            board_states=board_states_fn,
            read_team_power=lambda ctx, image: state["power"],
            read_team_count=lambda ctx, image: len(state["board"]),
            _remove_cell_for_restore=remove_fn,
            _clear_cell=clear_fn,
            _place_candidate=place_fn,
            _reset_faction_filter=lambda ctx: True,
            _snapshot_problems=lambda ctx, snap, pairs: list(left or []),
            _save_frame=lambda ctx, tag: "frame.png",
            _screencap=lambda ctx: "frame.png",
            _record=lambda ok, msg: None,
            diag=diag,
            time=_quiet_time(),
        )

        return saved, calls, fails, dones, stages

    def test_no_baseline_done_without_touching_board(self):
        mod = load_team()
        saved, calls, fails, dones, _stages = self._env(mod, {}, {})
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok)
        self.assertEqual(calls["open"], [])
        self.assertEqual(calls["remove"], [])
        self.assertEqual(calls["place"], [])
        self.assertEqual(fails, [])
        self.assertEqual(len(dones), 1)
        self.assertIn("无需还原", dones[0][0][1])

    def test_already_equal_is_done(self):
        mod = load_team()
        baseline = {"count": 2, "team_power": 51035, "cells": [0, 5],
                    "team_names": ["波塞冬", "乌琳"], "run_id": int(time.time())}
        saved, calls, fails, dones, _stages = self._env(
            mod, baseline, {0: "波塞冬", 5: "乌琳"}, roster=["波塞冬", "乌琳"])
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok)
        self.assertEqual(calls["remove"], [])
        self.assertEqual(calls["place"], [])
        self.assertEqual(fails, [])
        self.assertEqual(len(dones), 1)

    def test_swapped_team_is_restored(self):
        mod = load_team()
        baseline = {"count": 2, "team_power": 51035, "cells": [0, 5],
                    "team_names": ["波塞冬", "乌琳"], "run_id": int(time.time())}
        saved, calls, fails, dones, _stages = self._env(
            mod, baseline, {0: "幽兰", 5: "女王蜂"}, left=[])
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok, "撤完补齐 + 复核无问题应判成功")
        # P-252：留 1 人撑住页面（保留格 2 = 幽兰），撤格 6，先把波塞冬放进格 6，
        # 队伍回到 2 人才撤掉格 2 的幽兰，最后把乌琳放进格 2 —— 全程 ≥1 人。
        self.assertEqual(calls["remove"], [5, 0])
        self.assertEqual(sorted(calls["place"]), [(0, "乌琳"), (5, "波塞冬")])
        self.assertEqual(fails, [])
        self.assertEqual(len(dones), 1)
        self.assertIn("已还原", dones[0][0][1])

    def test_same_members_different_layout_is_accepted(self):
        """P-252：不承诺谁站哪格 —— 名字集合/占格集合都对就算还原到位。"""

        mod = load_team()
        baseline = {"count": 2, "team_power": 51035, "cells": [0, 5],
                    "team_names": ["波塞冬", "乌琳"], "run_id": int(time.time())}
        saved, calls, fails, dones, _stages = self._env(
            mod, baseline, {0: "乌琳", 5: "波塞冬"})
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok)
        self.assertEqual(calls["remove"], [], "同一批人换个格不该动队伍")
        self.assertEqual(calls["place"], [])
        self.assertEqual(fails, [])
        self.assertEqual(len(dones), 1)

    def test_extra_cell_is_cleared_then_members_restored(self):
        """多出来的人（基线外占用）必须撤掉，撤完按基线补齐。"""

        mod = load_team()
        baseline = {"count": 1, "team_power": 51035, "cells": [0],
                    "team_names": ["波塞冬"], "run_id": int(time.time())}
        saved, calls, fails, _dones, _stages = self._env(
            mod, baseline, {0: "波塞冬", 7: "赤夕"})
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok)
        self.assertEqual(calls["remove"], [7], "只撤多出来的格 8；保留格 2 里就是波塞冬")
        self.assertEqual(calls["place"], [])
        self.assertEqual(fails, [])


    def test_cannot_open_formation_fails_with_hint(self):
        mod = load_team()
        # P-268：只有「有换人流水」时才要求必须能进编队页；没有流水且进不去 = 没东西可还原，
        # 走 test_no_swaps_unreachable_formation_is_not_a_failure。这里给一条流水钉住严格行为。
        baseline = {"count": 2, "team_power": 51035, "cells": [0, 5],
                    "team_names": ["波塞冬", "乌琳"], "run_id": int(time.time()),
                    "swaps": [{"op": "clear", "cell": 0, "name": "幽兰",
                               "prev": None, "ts": int(time.time())}]}
        saved, calls, fails, dones, _stages = self._env(
            mod, baseline, {0: "幽兰", 5: "女王蜂"}, open_ok=False)
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok, "回不到编队页必须判失败")
        self.assertEqual(calls["remove"], [])
        self.assertEqual(dones, [])
        self.assertEqual(len(fails), 1)
        kwargs = fails[0][1]
        self.assertIn("格", kwargs.get("expect") or "")
        self.assertIn("波塞冬", kwargs.get("expect") or "")
        self.assertEqual(kwargs.get("frame"), "frame.png")

    def test_place_failure_fails(self):
        mod = load_team()
        baseline = {"count": 1, "team_power": 51035, "cells": [0],
                    "team_names": ["波塞冬"], "run_id": int(time.time())}
        saved, calls, fails, _dones, _stages = self._env(
            mod, baseline, {0: "幽兰"}, roster=["幽兰"], place_ok=False)
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok)
        self.assertEqual(calls["remove"], [0], "唯一一格被外人占着，只能先撤它腾位置")
        self.assertEqual(calls["place"], [(0, "波塞冬")])
        self.assertEqual(len(fails), 1)
        self.assertIn("放不回", fails[0][1].get("actual") or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class UndoSwapsTest(unittest.TestCase):
    """P-253：收尾还原走「换人流水逆向」，不依赖队伍页名单。"""

    def _env(self, mod, baseline, board, power=51035):
        diag, fails, dones, stages = fake_diag()
        state = {"board": dict(board)}
        calls = {"remove": [], "place": [], "identify": [], "roster": [], "open": []}

        def open_fn(ctx):
            calls["open"].append(1)
            return True, ""

        def clear_fn(ctx, cell, expected=None, identify=True):
            calls["remove"].append(int(cell))
            calls["identify"].append(identify)
            return True, state["board"].pop(int(cell), None)

        def place_fn(ctx, name, cell):
            calls["place"].append((int(cell), name))
            state["board"][int(cell)] = name
            return True

        def roster_fn(ctx):
            calls["roster"].append(1)
            raise AssertionError("流水逆向不该读队伍页名单")

        saved = base._patch(
            mod,
            _load_state_file=lambda: dict(baseline),
            _open_formation_for_restore=open_fn,
            read_roster=roster_fn,
            board_states=lambda image, roi=None, context=None: [
                "occupied" if index in state["board"] else "empty" for index in range(9)
            ],
            read_team_power=lambda ctx, image: power,
            read_team_count=lambda ctx, image: len(state["board"]),
            _clear_cell=clear_fn,
            _place_candidate=place_fn,
            _reset_faction_filter=lambda ctx: True,
            _save_frame=lambda ctx, tag: "frame.png",
            _screencap=lambda ctx: "frame.png",
            _record=lambda ok, msg: None,
            diag=diag,
            time=_quiet_time(),
        )

        return saved, calls, fails, dones, state

    def test_place_then_clear_undone_in_reverse(self):
        mod = load_team()
        baseline = {
            "count": 2,
            "team_power": 51035,
            "cells": [0, 5],
            "team_names": ["波塞冬", "乌琳"],
            "run_id": int(time.time()),
            "swaps": [
                {"op": "clear", "cell": 0, "name": "波塞冬"},
                {"op": "place", "cell": 0, "name": "幽兰"},
            ],
        }
        saved, calls, fails, dones, state = self._env(mod, baseline, {0: "幽兰", 5: "乌琳"})
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok, "流水逆向应把队伍还原到基线")
        self.assertEqual(calls["remove"], [0], "先撤掉本轮放进去的幽兰")
        self.assertEqual(calls["place"], [(0, "波塞冬")], "再把波塞冬放回格 1")
        self.assertEqual(calls["identify"], [False], "撤销放人不需要认人")
        self.assertEqual(calls["roster"], [], "流水逆向不该碰队伍页名单")
        self.assertEqual(state["board"], {0: "波塞冬", 5: "乌琳"})
        self.assertEqual(fails, [])
        self.assertEqual(len(dones), 1)

    def test_extra_placement_beyond_baseline_is_undone(self):
        mod = load_team()
        baseline = {
            "count": 1,
            "team_power": 51035,
            "cells": [0],
            "team_names": ["波塞冬"],
            "run_id": int(time.time()),
            "swaps": [{"op": "place", "cell": 7, "name": "赤夕"}],
        }
        saved, calls, fails, dones, state = self._env(mod, baseline, {0: "波塞冬", 7: "赤夕"})
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok)
        self.assertEqual(calls["remove"], [7])
        self.assertEqual(calls["place"], [])
        self.assertEqual(state["board"], {0: "波塞冬"})
        self.assertEqual(fails, [])

    def test_undo_failure_falls_back_and_reports(self):
        mod = load_team()
        baseline = {
            "count": 2,
            "team_power": 51035,
            "cells": [0, 5],
            "team_names": ["波塞冬", "乌琳"],
            "run_id": int(time.time()),
            "swaps": [{"op": "clear", "cell": 0, "name": "波塞冬"}],
        }
        saved, calls, fails, dones, _state = self._env(mod, baseline, {0: "幽兰", 5: "乌琳"})
        # 放不回人 → 流水逆向失败 → 回落到「按基线重建」，把重建也钉成失败
        base._patch(
            mod,
            _place_candidate=lambda ctx, name, cell: False,
            read_roster=lambda ctx: None,
            _reapply_baseline=lambda ctx, cells, names: "重建也失败了",
        )
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok, "放不回去必须判失败，不能静默成功")
        self.assertEqual(len(fails), 1)
        self.assertIn("格", fails[0][1].get("expect", ""))


class BaselineProblemsNoNamesTest(unittest.TestCase):
    """P-253：require_names=False 时完全不读队伍页名单。"""

    def test_skips_roster(self):
        mod = load_team()
        saved = base._patch(
            mod,
            read_roster=lambda ctx: (_ for _ in ()).throw(AssertionError("不该读名单")),
            board_states=lambda image, roi=None, context=None: [
                "occupied" if index in (0, 5) else "empty" for index in range(9)
            ],
            read_team_power=lambda ctx, image: 51035,
            read_team_count=lambda ctx, image: 2,
            _screencap=lambda ctx: "frame.png",
        )
        try:
            problems = mod._baseline_problems(
                base.FakeContext(),
                {"cells": [0, 5], "team_names": ["波塞冬", "乌琳"], "count": 2,
                 "team_power": 51035},
                require_names=False,
            )
        finally:
            base._restore(mod, saved)

        self.assertEqual(problems, [])



if __name__ == "__main__":
    unittest.main(verbosity=2)


class CollapseSwapsTest(unittest.TestCase):
    """P-258：15 步来回搬人的流水折叠成「每格开跑前的样子」，不再逐条回放。"""

    def setUp(self):

        self.mod = base.load_team_module()

    def _collapsed(self, swaps, initial=None):
        """只跑折叠逻辑：把 _place_candidate/_clear_cell 换成记录器。"""

        calls = []
        state = dict(initial or {})

        def fake_state(cells, cell, context=None):

            return "occupied" if state.get(cell) else "empty"

        def fake_clear(context, cell, expected=None, identify=True):

            calls.append(("clear", cell))
            name = state.pop(cell, None)
            return True, name

        def fake_place(context, name, cell):

            calls.append(("place", cell, name))
            state[cell] = name
            return True

        base._patch(self.mod, _state_at=fake_state)
        base._patch(self.mod, _screencap=lambda context: object())
        base._patch(self.mod, board_states=lambda image, context=None: {})
        base._patch(self.mod, _clear_cell=fake_clear)
        base._patch(self.mod, _place_candidate=fake_place)
        base._patch(self.mod, _reset_faction_filter=lambda context: True)
        return calls, state

    def test_flapping_history_collapses_to_two_cells(self):
        """真机 15 步：格2 裂空→阿尔卑斯→旋律→莉普丝→裂空，格6 炙夏→皮洛可→刃齿。"""

        mod = self.mod
        cells = [0, 4]
        swaps = [
            {"op": "clear", "cell": cells[0], "name": "裂空"},
            {"op": "place", "cell": cells[0], "name": "阿尔卑斯"},
            {"op": "clear", "cell": cells[1], "name": "炙夏"},
            {"op": "clear", "cell": cells[0], "name": "裂空"},
            {"op": "place", "cell": cells[0], "name": "旋律"},
            {"op": "clear", "cell": cells[1], "name": "炙夏"},
            {"op": "place", "cell": cells[1], "name": "皮洛可"},
            {"op": "clear", "cell": cells[0], "name": "旋律"},
            {"op": "place", "cell": cells[0], "name": "莉普丝"},
            {"op": "clear", "cell": cells[1], "name": "皮洛可"},
            {"op": "place", "cell": cells[1], "name": "刃齿"},
            {"op": "clear", "cell": cells[0], "name": "莉普丝"},
            {"op": "place", "cell": cells[0], "name": "裂空"},
            {"op": "clear", "cell": cells[1], "name": "刃齿"},
            {"op": "place", "cell": cells[1], "name": "炙夏"},
        ]
        calls, _state = self._collapsed(swaps)
        self.assertEqual(
            mod._undo_swaps(None, {"swaps": swaps}),
            "",
        )
        #: 只有两格被碰，且每格「先撤后放」，绝不逐条回放 15 步。
        self.assertEqual(calls, [
            ("place", cells[0], "裂空"),
            ("place", cells[1], "炙夏"),
        ])

    def test_cell_added_during_run_is_cleared_only(self):

        swaps = [
            {"op": "place", "cell": 6, "name": "临时"},
            {"op": "clear", "cell": 0, "name": "波塞冬"},
        ]
        calls, _state = self._collapsed(swaps, initial={6: "临时"})
        self.assertEqual(self.mod._undo_swaps(None, {"swaps": swaps}), "")
        #: 格位按升序处理：格2 先放回波塞冬，格7 再撤掉本轮临时放进去的人。
        self.assertEqual(calls, [
            ("place", 0, "波塞冬"),
            ("clear", 6),
        ])

    def test_no_swaps_is_noop(self):

        self.assertEqual(self.mod._undo_swaps(None, {"swaps": []}), "")
