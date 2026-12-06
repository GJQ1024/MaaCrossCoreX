# -*- coding: utf-8 -*-
"""P-239 历战换人：候选名单 diff 认人 + 失败还原（离线测试）。

设计依据（lead 2026-11-29 m00922）：
  - 放弃逐格点选/放大镜/详情页 OCR 读名（真机 130s 仍失败）；
  - 撤人后用候选名单 B-A 恰好 1 个名字认出被撤的是谁；
  - 还原按撤人逆序拖回，并复核上阵数与战力；还原永不判成功。

复用 tools/test_lastwar_team.py 的 maa stub / FakeContext / _patch。
"""

import hashlib
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402

FIXTURE = os.path.join(
    ROOT, "tools", "fixtures", "lastwar", "formation_cell6_empty_raw_kunlun.png"
)
FIXTURE_SHA256 = "9209ca73d47235378bd616056e50244437909d2692d94fbcacca85b439a5017a"


def load_team():
    return base.load_team_module()


def fake_diag():
    fails = []
    notifies = []
    stages = []

    diag = types.SimpleNamespace(
        fail=lambda *a, **k: fails.append((a, k)),
        notify=lambda *a, **k: notifies.append((a, k)),
        stage=lambda *a, **k: stages.append((a, k)),
        done=lambda *a, **k: None,
    )

    return diag, fails, notifies, stages


class SimTeam(object):
    """最小队伍模型：board={cell: name}、候选名单、上阵数、战力。"""

    def __init__(self, board=None, names=None, count=None):
        self.board = dict(board or {})
        self.names = set(names or [])
        self.count = len(self.board) if count is None else count

    def states(self):
        result = []
        for cell in range(9):
            result.append("occupied" if cell in self.board else "empty")
        return result

    def power(self):
        # 真机实测：满队 51035，缺 1 人 41878。这里只要求「人数不同 -> 战力不同」。
        return 51035 if self.count >= 5 else 41878

    def remove(self, cell, added=()):
        # 候选名单的“真实”变化由测试显式给 added 模拟，避免把 diff=0 写成必然 1。
        name = self.board.pop(cell, None)
        if name is not None:
            self.count -= 1
        self.names.update(added)
        return name

    def add(self, cell, name):
        self.board[cell] = name
        self.count += 1
        self.names.discard(name)


def _env(mod, team, **overrides):
    """给被测模块打上最小环境补丁；返回 base._patch 的 saved。"""

    saved = base._patch(
        mod,
        _screencap=lambda ctx: "frame.png",
        board_states=lambda image, roi=None, context=None: team.states(),
        read_cell_state=lambda image, cell, roi=None, context=None: (
            "occupied" if cell in team.board else "empty"
        ),
        read_team_count=lambda ctx, image: team.count,
        read_team_power=lambda ctx, image: team.power(),
        _save_frame=lambda ctx, tag: None,
    )
    saved.update(base._patch(mod, **overrides))
    return saved


def _plan(cells_names):
    return {
        "ok": True,
        "chosen": [{"cell": cell, "name": name} for cell, name in cells_names],
    }


class P243WindowedClearTest(unittest.TestCase):
    """P-243：两次读名单同一窗口（先卷顶 + 顶部/下扫一屏并集），失败走队伍页兜底。"""

    def _run_clear(self, fallback, expected=None, page_lost=False):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        mod._reset_swap_state()

        team = SimTeam(
            board={1: "波塞冬", 5: "乌琳", 6: "雪女", 7: "阿卡", 8: "米迦"},
            names=set(),
        )
        fb_calls = []

        def fallback_fn(ctx, expected_names):
            fb_calls.append(list(expected_names or []))
            if page_lost:
                mod._SWAP["page_lost"] = True
            return fallback

        saved = _env(
            mod,
            team,
            diag=diag,
            _identify_removed_from_team_page=fallback_fn,
            _confirm_remove_dialog=lambda ctx, image: "confirmed",
            _swipe=lambda ctx, sx, sy, tx, ty, duration=0: (
                team.remove(1) if (tx, ty) == mod.RETURN_POINT else None
            ),
            _save_frame=lambda ctx, tag: None,
        )

        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="INFO") as captured:
                    result = mod._clear_cell(context, 1, expected)
        finally:
            base._restore(mod, saved)

        return mod, result, fails, fb_calls, "\n".join(captured.output)

    def test_team_page_diff_identifies_and_marks_dirty(self):
        mod, (ok, name), fails, fb, text = self._run_clear(
            ("波塞冬", "队伍页名单 diff=1（缺 波塞冬）"),
            expected=["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
        )

        self.assertTrue(ok)
        self.assertEqual(name, "波塞冬")
        self.assertEqual(fails, [])
        self.assertTrue(mod._SWAP["dirty"], "格已撤空必须置 dirty")
        self.assertEqual(mod._SWAP["unknown_cell"], None)
        self.assertEqual(fb, [["波塞冬", "乌琳", "雪女", "阿卡", "米迦"]])
        self.assertIn("队伍页名单 diff=1", text)
        self.assertIn("格2 = 波塞冬", text)

    def test_team_page_unknown_fails_closed_with_readable_reason(self):
        mod, (ok, name), fails, _fb, _text = self._run_clear(
            (None, "队伍页名单 diff=2（缺 波塞冬、乌琳；多 无）"),
            expected=["波塞冬", "乌琳"],
        )

        self.assertFalse(ok)
        self.assertIsNone(name)
        self.assertTrue(mod._SWAP["dirty"])
        self.assertEqual(mod._SWAP["unknown_cell"], 1)
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("认不出被撤的是谁", str(fails[0][0]))
        actual = str(fails[0][1].get("actual") or "")
        self.assertIn("队伍页名单 diff=2", actual)
        self.assertIn("格 2 已撤空", actual)

    def test_page_lost_is_reported_and_blocks_further_blind_actions(self):
        mod, (ok, _name), fails, _fb, _text = self._run_clear(
            (None, "队伍页名单 diff=0"), page_lost=True
        )

        self.assertFalse(ok)
        self.assertEqual(len(fails), 1, fails)
        actual = str(fails[0][1].get("actual") or "")
        self.assertIn("回不到编队页", actual)
        self.assertIn("不再盲点", actual)

    def test_dirty_unknown_never_says_no_restore_needed(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        mod._reset_swap_state()
        mod._SWAP["dirty"] = True
        mod._SWAP["unknown_cell"] = 1
        restored = []

        saved = _env(
            mod,
            SimTeam(board={}),
            diag=diag,
            _restore_to_snapshot=lambda *a, **k: restored.append(a),
            _save_frame=lambda ctx, tag: None,
        )

        try:
            with self.assertLogs("laa.lastwar_team", level="INFO") as captured:
                ok = mod._abort_apply(context, {"count": 5}, False, [])
        finally:
            base._restore(mod, saved)

        text = "\n".join(captured.output)
        self.assertFalse(ok)
        self.assertNotIn("不需要还原", text)
        self.assertEqual(restored, [], "认不出人时不能假装还原成功")
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("已撤掉格 2 的队员但认不出是谁", str(fails[0][1].get("actual") or ""))
        self.assertIn("请手动把第1战队补回 5/5", str(fails[0][1].get("actual") or ""))

    def test_dirty_with_known_cleared_names_calls_restore(self):
        mod = load_team()
        context = base.FakeContext()
        diag, _f, _n, _s = fake_diag()
        mod._reset_swap_state()
        mod._SWAP["dirty"] = True
        restored = []

        saved = _env(
            mod,
            SimTeam(board={1: "波塞冬"}),
            diag=diag,
            _restore_to_snapshot=lambda *a, **k: restored.append(a),
        )

        try:
            ok = mod._abort_apply(context, {"count": 5}, False, [(1, "波塞冬")])
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok)
        self.assertEqual(len(restored), 1)


class P243TeamPageFallbackTest(unittest.TestCase):
    """队伍页 5 卡名字兜底：集合 diff 恰好 1 人才认，回不去编队页不盲点。"""

    def test_reads_team_page_and_finds_the_missing_name(self):
        mod = load_team()
        context = base.FakeContext()
        saved = base._patch(
            mod,
            _go_to_team_page=lambda ctx: "team.png",
            _read_team_names=lambda ctx, image: ["波塞冬", "乌琳", "雪女", "阿卡"],
            _enter_formation=lambda ctx, image: (True, image, ""),
        )

        try:
            name, detail = mod._identify_removed_from_team_page(
                context, ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"]
            )
        finally:
            base._restore(mod, saved)

        self.assertEqual(name, "米迦")
        self.assertIn("diff=1", detail)

    def test_extra_name_or_two_missing_names_fails_closed(self):
        mod = load_team()
        context = base.FakeContext()
        saved = base._patch(
            mod,
            _go_to_team_page=lambda ctx: "team.png",
            _read_team_names=lambda ctx, image: ["波塞冬", "乌琳", "雪女", "路人"],
            _enter_formation=lambda ctx, image: (True, image, ""),
        )

        try:
            name, detail = mod._identify_removed_from_team_page(
                context, ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"]
            )
        finally:
            base._restore(mod, saved)

        self.assertIsNone(name)
        self.assertIn("缺 阿卡、米迦", detail)
        self.assertIn("多 路人", detail)

    def test_cannot_return_to_formation_sets_page_lost(self):
        mod = load_team()
        context = base.FakeContext()
        mod._reset_swap_state()
        saved = base._patch(
            mod,
            _go_to_team_page=lambda ctx: "team.png",
            _read_team_names=lambda ctx, image: ["波塞冬", "乌琳", "雪女", "阿卡"],
            _enter_formation=lambda ctx, image: (False, image, "认不到编队页锚点"),
        )

        try:
            name, detail = mod._identify_removed_from_team_page(
                context, ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"]
            )
        finally:
            base._restore(mod, saved)

        self.assertIsNone(name)
        self.assertTrue(mod._SWAP["page_lost"])
        self.assertIn("回不到编队页", detail)


class P243SnapshotTeamNamesTest(unittest.TestCase):
    """快照加队伍名单；读不全只告警，回不到编队页才 fail-closed。"""

    def _snapshot(self, names, enter_ok=True):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        saved = base._patch(
            mod,
            diag=diag,
            _reset_faction_filter=lambda ctx: True,
            _scan_candidate_names=lambda ctx, slow=False: {"灼碧"},
            read_team_count=lambda ctx, image: 5,
            read_team_power=lambda ctx, image: 51035,
            _go_to_team_page=lambda ctx: "team.png",
            _read_team_names=lambda ctx, image: list(names),
            _enter_formation=lambda ctx, image: (
                (True, image, "") if enter_ok else (False, image, "认不到编队页锚点")
            ),
            _screencap=lambda ctx: "frame.png",
        )

        text = ""
        try:
            with mock.patch.object(mod.time, "sleep"):
                if enter_ok:
                    with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
                        snapshot = mod._read_board_snapshot(context)
                    text = "\n".join(captured.output)
                else:
                    snapshot = mod._read_board_snapshot(context)
        finally:
            base._restore(mod, saved)

        return snapshot, fails, text

    def test_incomplete_team_names_only_warn_and_keep_main_path(self):
        snapshot, fails, text = self._snapshot(["波塞冬", "乌琳", "雪女", "阿卡"])

        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["team_names"], [])
        self.assertIn("队伍名单兜底不可用", text)
        self.assertEqual(fails, [])

    def test_cannot_return_to_formation_is_fail_closed(self):
        snapshot, fails, _text = self._snapshot(
            ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"], enter_ok=False
        )

        self.assertIsNone(snapshot)
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("读队伍名单后回不到编队页", str(fails[0][0]))

    def test_team_name_classifier_drops_labels_and_digits(self):
        mod = load_team()
        words = [
            {"text": "等级.90", "box": (40, 395, 60, 20)},
            {"text": "波塞冬", "box": (100, 395, 60, 20)},
            {"text": "Lv.80", "box": (160, 395, 40, 20)},
            {"text": "乌琳", "box": (200, 395, 40, 20)},
            {"text": "波塞冬", "box": (260, 395, 60, 20)},
        ]

        self.assertEqual(mod.classify_team_names(words), ["波塞冬", "乌琳"])


class RestoreTest(unittest.TestCase):
    """还原：逆序拖回、复核人数/战力、失败点名待补、永不判成功。"""

    def _team_after_two_clears(self):
        team = SimTeam(
            board={6: "雪女", 7: "阿卡", 8: "米迦"},
            count=3,
        )
        team.names.update({"波塞冬", "灼碧"})
        return team

    def test_restore_places_in_reverse_order_and_verifies(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        team = self._team_after_two_clears()
        calls = []

        def place(ctx, name, cell, placed=None):
            calls.append((name, cell))
            team.add(cell, name)
            return True

        saved = _env(mod, team, diag=diag, _place_candidate=place)

        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="INFO") as captured:
                    problems = mod._restore_to_snapshot(
                        context,
                        {"count": 5, "team_power": 51035},
                        [(1, "波塞冬"), (5, "乌琳")],
                    )
        finally:
            base._restore(mod, saved)

        self.assertEqual(problems, [], fails)
        self.assertEqual(calls, [("乌琳", 5), ("波塞冬", 1)], "必须按撤人逆序补回")
        text = "\n".join(captured.output)
        self.assertIn("已还原撤销的 2 人", text)
        self.assertIn("上阵回到 5/5", text)

    def test_restore_failure_names_cells_and_characters(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        team = self._team_after_two_clears()
        frames = []

        saved = _env(
            mod,
            team,
            diag=diag,
            _place_candidate=lambda ctx, name, cell, placed=None: False,
            _save_frame=lambda ctx, tag: frames.append(tag),
        )

        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="WARNING"):
                    problems = mod._restore_to_snapshot(
                        context,
                        {"count": 5, "team_power": 51035},
                        [(1, "波塞冬"), (5, "乌琳")],
                    )
        finally:
            base._restore(mod, saved)

        self.assertEqual(len(problems), 4, problems)  # 两格 + 人数 + 战力
        joined = "；".join(problems)
        self.assertIn("格2 待补 波塞冬（当前空）", joined)
        self.assertIn("格6 待补 乌琳（当前空）", joined)
        self.assertIn("上阵 3/5（应为 5/5）", joined)
        self.assertEqual(len(fails), 1)
        actual = str(fails[0][1].get("actual") or "")
        self.assertIn("未能自动还原，请手动补回", actual)
        self.assertIn("格2 待补 波塞冬", actual)
        self.assertEqual(frames, ["lastwar_restore"])

    def test_restore_clears_new_cards_before_putting_old_ones_back(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        # 格2 被本轮新放的阿尔卑斯占着；格6 已撤空。
        team = SimTeam(
            board={1: "阿尔卑斯", 6: "雪女", 7: "阿卡", 8: "米迦"},
            names={"波塞冬", "乌琳", "灼碧"},
            count=4,
        )
        cleared = []
        places = []

        def clear(ctx, cell, expected_team_names=None):
            name = team.board.pop(cell, None)
            if name is None:
                return False, None
            team.count -= 1
            team.names.add(name)
            cleared.append((cell, name))
            return True, name

        def place(ctx, name, cell, placed=None):
            places.append((name, cell))
            team.add(cell, name)
            return True

        saved = _env(
            mod,
            team,
            diag=diag,
            _clear_cell=clear,
            _place_candidate=place,
        )

        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="INFO") as captured:
                    problems = mod._restore_to_snapshot(
                        context,
                        {"count": 5, "team_power": 51035},
                        [(1, "波塞冬"), (5, "乌琳")],
                        placed=[(1, "阿尔卑斯")],
                    )
        finally:
            base._restore(mod, saved)

        self.assertEqual(problems, [], fails)
        self.assertEqual(cleared, [(1, "阿尔卑斯")], "必须先撤掉本轮新放的卡")
        self.assertEqual(places, [("乌琳", 5), ("波塞冬", 1)])

    def test_restore_baseline_excludes_already_cleared(self):
        """还原基线必须排除本轮已撤掉的人（真机 2026-11-29 14:16 diff=3 的根因）。

        快照队伍名单里还留着已撤的两人，若原样交给 _clear_cell 做 diff，活队伍里
        永远「缺 2~3 人」，认人必然失败、还原也随之崩。
        """
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        team = SimTeam(
            board={3: "幽兰", 7: "阿卡", 8: "米迦", 9: "雪女"},
            names={"波塞冬", "乌琳", "灼碧", "巨灵"},
            count=4,
        )
        seen_expected = []

        def clear(ctx, cell, expected_team_names=None):
            seen_expected.append(list(expected_team_names or []))
            name = team.board.pop(cell, None)
            if name is None:
                return False, None
            team.count -= 1
            team.names.add(name)
            return True, name

        saved = _env(mod, team, diag=diag, _clear_cell=clear, _place_candidate=lambda *a, **k: True)

        try:
            with mock.patch.object(mod.time, "sleep"):
                mod._restore_to_snapshot(
                    context,
                    {"count": 5, "team_power": 51035, "team_names": ["洛贝拉", "瑞泽", "赤夕", "缇尔锋", "伊根·灭刃"]},
                    [(3, "缇尔锋"), (6, "伊根·灭刃")],
                    placed=[(3, "幽兰")],
                )
        finally:
            base._restore(mod, saved)

        self.assertTrue(seen_expected, "还原必须先撤掉本轮新放的卡")
        baseline = seen_expected[0]
        self.assertNotIn("缇尔锋", baseline, "已撤的人不能留在还原基线里")
        self.assertNotIn("伊根·灭刃", baseline, "已撤的人不能留在还原基线里")
        self.assertIn("幽兰", baseline, "本轮新放的卡才是活队伍的一部分")
        self.assertIn("洛贝拉", baseline)

    def test_no_cleared_means_no_restore(self):
        mod = load_team()
        context = base.FakeContext()
        diag, _f, _n, _s = fake_diag()
        team = SimTeam(board={1: "洛贝拉"}, count=1)
        calls = []

        saved = _env(
            mod,
            team,
            diag=diag,
            _place_candidate=lambda *a, **k: calls.append(a) or True,
        )

        try:
            problems = mod._restore_to_snapshot(
                context, {"count": 1, "team_power": 51035}, []
            )
        finally:
            base._restore(mod, saved)

        self.assertEqual(problems, [])
        self.assertEqual(calls, [], "没撤人就不许乱拖")


class ApplyPlanRestoreTest(unittest.TestCase):
    """换人中途失败必须还原，且还原不得把任务判成功。"""

    def test_failure_after_two_clears_restores_and_returns_false(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()

        team = SimTeam(
            board={1: "波塞冬", 5: "乌琳", 6: "雪女", 7: "阿卡", 8: "米迦"},
            names={"灼碧", "赤髓"},
        )
        clear_calls = []
        place_calls = []
        frames = []
        snapshot = {
            "count": 5,
            "team_power": 51035,
            "candidate_names": ["灼碧"],
            "task_run": 0,
            "created_at": "test",
        }

        def fake_clear(ctx, cell, expected=None):
            name = team.board.pop(cell, None)
            if name is None:
                return False, None
            team.count -= 1
            team.names.add(name)
            clear_calls.append(cell)
            return True, name

        def fake_place(ctx, name, cell, placed=None):
            place_calls.append((name, cell))
            if name == "天丛云·山脉":
                return False
            team.add(cell, name)
            return True

        saved = _env(
            mod,
            team,
            diag=diag,
            _read_board_snapshot=lambda ctx: dict(snapshot),
            _write_state=lambda ctx, snap: None,
            _clear_cell=fake_clear,
            _place_candidate=fake_place,
            _save_frame=lambda ctx, tag: frames.append(tag),
        )

        plan = _plan([(1, "阿尔卑斯"), (5, "天丛云·山脉")])

        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="INFO"):
                    ok = mod._apply_plan(context, plan)
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok, "中途失败绝不能判成功")
        self.assertEqual(clear_calls, [1, 5, 1], "第 3 次是还原时撤掉本轮新放的阿尔卑斯")
        restore_places = [c for c in place_calls if c[0] in ("乌琳", "波塞冬")]
        self.assertEqual(restore_places, [("乌琳", 5), ("波塞冬", 1)])
        self.assertEqual(team.count, 5)
        self.assertEqual(team.board, {1: "波塞冬", 5: "乌琳", 6: "雪女", 7: "阿卡", 8: "米迦"})
        self.assertEqual(frames, [], "还原成功不该落诊断帧")

    def test_abort_before_any_change_does_not_restore(self):
        mod = load_team()
        context = base.FakeContext()
        diag, _f, _n, _s = fake_diag()
        team = SimTeam(
            board={1: "波塞冬", 5: "乌琳", 6: "雪女", 7: "阿卡", 8: "米迦"},
        )
        touched = []

        saved = _env(
            mod,
            team,
            diag=diag,
            _read_board_snapshot=lambda ctx: {
                "count": 5,
                "team_power": 51035,
                "candidate_names": [],
            },
            _write_state=lambda ctx, snap: None,
            _clear_cell=lambda ctx, cell, expected=None: (False, None),
            _restore_to_snapshot=lambda *a, **k: touched.append(a),
        )

        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="INFO") as captured:
                    ok = mod._apply_plan(context, _plan([(1, "阿尔卑斯")]))
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok)
        self.assertEqual(touched, [], "一次都没改动队伍时不许白读屏白点击")
        self.assertIn("换人还没改动队伍，不需要还原", "\n".join(captured.output))


class SnapshotTest(unittest.TestCase):
    """快照只读三量；不再点格/放大镜/详情页。"""

    def test_snapshot_reads_count_power_and_candidates_only(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()

        def forbidden(*a, **k):
            raise AssertionError("快照阶段不许逐格读名/点格")

        saved = base._patch(
            mod,
            diag=diag,
            _reset_faction_filter=lambda ctx: True,
            _scan_candidate_names=lambda ctx, slow=False: {"灼碧", "赤髓"},
            read_team_count=lambda ctx, image: 5,
            read_team_power=lambda ctx, image: 51035,
            _go_to_team_page=lambda ctx: "team.png",
            _read_team_names=lambda ctx, image: ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
            _enter_formation=lambda ctx, image: (True, image, ""),
            read_cell_state=forbidden,
            _read_filter_state=lambda ctx, image: "筛选",
            _screencap=lambda ctx: "frame.png",
        )

        try:
            snapshot = mod._read_board_snapshot(context)
        finally:
            base._restore(mod, saved)

        self.assertIsNotNone(snapshot, fails)
        self.assertEqual(snapshot["count"], 5)
        self.assertEqual(snapshot["team_power"], 51035)
        self.assertEqual(snapshot["candidate_names"], ["灼碧", "赤髓"])
        self.assertEqual(
            snapshot["team_names"], ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"]
        )

    def test_filter_reset_failure_only_warns(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()

        saved = base._patch(
            mod,
            diag=diag,
            _reset_faction_filter=lambda ctx: False,
            _scan_candidate_names=lambda ctx, slow=False: {"灼碧"},
            read_team_count=lambda ctx, image: 5,
            read_team_power=lambda ctx, image: 51035,
            _go_to_team_page=lambda ctx: "team.png",
            _read_team_names=lambda ctx, image: ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
            _enter_formation=lambda ctx, image: (True, image, ""),
            _screencap=lambda ctx: "frame.png",
        )

        try:
            with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
                snapshot = mod._read_board_snapshot(context)
        finally:
            base._restore(mod, saved)

        self.assertIsNotNone(snapshot, "筛选复位失败只告警，不中断快照")
        self.assertIn("筛选没能复位成「全部」", "\n".join(captured.output))
        self.assertEqual(fails, [])

    def test_restore_max_tries_is_importable(self):
        mod = load_team()
        self.assertGreaterEqual(mod.RESTORE_MAX_TRIES, 1)

    def test_detail_page_helpers_are_gone(self):
        mod = load_team()

        for name in (
            "read_cell_name",
            "_find_detail_icon",
            "_open_detail_page",
            "_deselect_cell",
            "_detail_page_visible",
            "_snapshot_pass",
        ):
            self.assertFalse(hasattr(mod, name), name + " 应已删除（P-239 放弃读名链）")


class EnsureCardVisibleTest(unittest.TestCase):
    """首行卡顶被裁时先滚动，再按名字重新定位。"""

    def test_scrolls_when_card_top_is_clipped(self):
        mod = load_team()
        context = base.FakeContext()
        swipes = []
        slots = [3]

        def locate(ctx, image, name, allow_filter=False):
            return slots.pop(0) if slots else 3

        saved = base._patch(
            mod,
            LIST_TOP=(50, 228, 366, 504),
            _locate_slot=locate,
            _swipe=lambda ctx, sx, sy, tx, ty, duration=0: swipes.append((sx, sy, tx, ty)),
            _screencap=lambda ctx: "frame.png",
        )

        try:
            with mock.patch.object(mod.time, "sleep"):
                slot = mod._ensure_card_fully_visible(context, "乌琳", 0)
        finally:
            base._restore(mod, saved)

        self.assertEqual(slot, 3)
        self.assertEqual(
            swipes,
            [mod.LIST_SCROLL_FROM + mod.LIST_SCROLL_TO],
        )


class FixtureTest(unittest.TestCase):

    def test_real_failure_frame_is_unchanged(self):
        self.assertTrue(os.path.exists(FIXTURE), FIXTURE)
        with open(FIXTURE, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        self.assertEqual(digest, FIXTURE_SHA256)


if __name__ == "__main__":
    unittest.main(verbosity=2)
