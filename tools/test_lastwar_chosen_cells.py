# -*- coding: utf-8 -*-
"""历战试炼·换人前先看「勾选格有没有队员」（P-237g）。

真机根因（总管 2026-11-29 真机，P-237f 已加容量守卫之后）：
  编队页第 1 战队上阵 5/5；九宫格里 格1/格3/格4/格5 是空的，格2/格6/格7/格8/格9 有队员。
  用户面板勾的是「格子1、格子3」——两格都空，need=2 永远放不进去，六个阵营全被剔除。
  P-237f 的容量守卫要等逐格循环里走到空格才触发，于是先撤掉一格再失败；用户只看到
  「上阵已满（5/5），勾选格 1 是空格」，不知道要改勾选。

本文件守的是 P-237g：
  a/b/c  勾选格里有空格 -> 换人前就 abort，零拖拽，文案点名「当前有队员的格子」
  d      勾选格都有人 -> 照旧「撤 1 -> 放 1 -> 撤 1 -> 放 1」
  e      board_states 出现 unknown -> fail-closed（不当空用、不拖）
  f      上阵计数读不到但勾选格都有人 -> 照旧放行
  g      真帧上 board_states 的 9 格读数
  h      P-237f 容量守卫仍在（兜「前置读到占用、循环里重读成空」的状态漂移）
  i      前置判据不依赖上阵计数（读不到计数也照样拦）

真帧：tools/fixtures/lastwar/formation_two_empty_checked.png
  = D:/Trae-CN/MAA/.tmp/p237f/nav2.png 原样拷贝（1280x720，逐字节一致）。
"""

import hashlib
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402  复用 maa stub / FakeContext / _patch

ROOT = base.ROOT
FIXTURES = base.FIXTURES

#: 编队页真帧（未改一个字节）：上阵 5/5，格1/3/4/5 空，格2/6/7/8/9 有队员。
FRAME = os.path.join(FIXTURES, "formation_two_empty_checked.png")
FRAME_SHA256 = "702ea152d8485aa9bec1548408ffcaa4790e5aeb09f57673f417f620b6d2992f"

#: 真帧实测九格三态（行优先，index 0-8）。
FRAME_STATES = [
    "empty", "occupied", "empty",
    "empty", "empty", "occupied",
    "occupied", "occupied", "occupied",
]

#: 真帧上「有队员」的格子（面板 1 基）：格2、格6、格7、格8、格9。
FRAME_OCCUPIED_LABELS = "格2、格6、格7、格8、格9"

#: 真帧来源（只在本机存在时做逐字节比对；缺失则跳过该一条）。
EVIDENCE_FRAME = os.path.abspath(
    os.path.join(ROOT, "..", "..", "..", "..", ".tmp", "p237f", "nav2.png")
)


def load_team():
    return base.load_team_module()


def _fake_diag():
    fails = []
    diag = types.SimpleNamespace(
        fail=lambda *a, **k: fails.append((a, k)),
        notify=lambda *a, **k: None,
        stage=lambda *a, **k: None,
        done=lambda *a, **k: None,
    )
    return diag, fails


def _plan(cells, names=None):
    """构造 pick_candidates 形状的计划；名字必须唯一（重复会被更早的闸拦掉）。"""

    names = list(names or ["阿尔卑斯", "昆仑·不朽", "灼碧"])[: len(cells)]

    return {
        "ok": True,
        "chosen": [
            {"name": name, "slot": index, "cell": cell, "width": 1}
            for index, (name, cell) in enumerate(zip(names, cells))
        ],
        "reason": "test",
        "stats": {"need": len(cells), "cells": len(cells)},
    }


def _fake_snapshot(names=None, team_power=50000, count=5):
    """P-239：快照 = 上阵数 + 战力 + 候选名单，不再有逐格名字。"""

    names = list(names) if names is not None else ["旧%d" % (index + 1) for index in range(count)]
    return {
        "count": count,
        "team_power": team_power,
        "candidate_names": names,
        "task_run": 0,
        "created_at": "test",
    }


def _run(cells, count=5, states=None, read_state=None, frame=FRAME):
    """跑一次 _apply_plan；返回 (mod, ok, fails, order, clear, place)。"""

    mod = load_team()
    diag, fails = _fake_diag()
    order = []

    clear = mock.Mock(
        side_effect=lambda ctx, cell, expected=None: order.append(("clear", cell))
        or (True, "旧%d" % (cell + 1))
    )
    place = mock.Mock(
        side_effect=lambda ctx, name, cell, placed=None: order.append(("place", cell))
        or True
    )

    patches = {
        "diag": diag,
        "_screencap": lambda ctx: frame,
        "read_team_count": lambda ctx, image: count,
        "_clear_cell": clear,
        "_place_candidate": place,
    }

    if states is not None:
        patches["board_states"] = lambda image, roi=None, context=None: list(states)

    if read_state is not None:
        patches["read_cell_state"] = read_state

    if states is None:
        patches["_read_board_snapshot"] = lambda ctx: _fake_snapshot()
    else:
        occupied = [index for index, state in enumerate(states) if state == "occupied"]
        patches["_read_board_snapshot"] = lambda ctx: _fake_snapshot(occupied)
    patches["_write_state"] = lambda ctx, snapshot: None
    patches["read_team_power"] = lambda ctx, image: 50000

    saved = base._patch(mod, **patches)

    try:
        with mock.patch.object(mod.time, "sleep"):
            ok = mod._apply_plan(base.FakeContext(), _plan(cells))
    finally:
        base._restore(mod, saved)

    return mod, ok, fails, order, clear, place


def _titles(fails):
    return [str(item[0][0] if item[0] else "") for item in fails]


class ChosenCellsPrecheckTest(unittest.TestCase):
    """a/b/c/i：勾选格里有空格 => 换人前 abort，零拖拽、零点击。"""

    def test_a_both_chosen_cells_empty_aborts_with_zero_drag(self):

        # 真机现场：勾「格子1、格子3」，两格都空，上阵 5/5。
        mod, ok, fails, order, clear, place = _run([0, 2])

        self.assertFalse(ok, "勾选格都是空格还敢撤人换人 = 必然失败")
        self.assertEqual(clear.call_count, 0, "前置判据命中时一次撤人都不许发")
        self.assertEqual(place.call_count, 0, "前置判据命中时一次拖入都不许发")
        self.assertEqual(order, [])
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("勾选的换人格子没有队员", _titles(fails)[0])

    def test_b_abort_message_names_cells_with_players(self):

        _mod, ok, fails, _order, _clear, _place = _run([0, 2])

        self.assertFalse(ok)
        self.assertEqual(len(fails), 1, fails)

        title = _titles(fails)[0]
        actual = str(fails[0][1].get("actual") or "")
        expect = str(fails[0][1].get("expect") or "")

        self.assertIn("勾选的换人格子没有队员", title)
        self.assertIn("格1", actual, "格号一律面板 1 基")
        self.assertIn("格3", actual)
        self.assertIn("5/5", actual)
        self.assertIn("换 2 个人没地方站", actual)
        self.assertIn("两个当前有队员的格子", expect)
        self.assertIn("格2", expect, "建议里要能直接抄：当前有队员的格子")
        self.assertIn("格6", expect)

    def test_b2_warning_lists_chosen_and_occupied_cells(self):

        with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
            _run([0, 2])

        text = "\n".join(captured.output)

        self.assertIn("勾选格占用：[格1 空、格3 空]", text)
        self.assertIn(
            "当前有队员的格子：[%s]" % (FRAME_OCCUPIED_LABELS,),
            text,
        )

    def test_c_one_chosen_cell_empty_falls_back_to_occupied(self):

        # 勾「格子1、格子2」：格1 空、格2 有队员、上阵 5/5，need=2。
        # P-270：至少有一格确实有队员 -> 空地那格改用 格6 顶（人选不变），别废掉整轮换队。
        _mod, ok, fails, order, clear, place = _run([0, 1])

        self.assertTrue(ok, fails)
        self.assertEqual(
            order,
            [("clear", 1), ("place", 1), ("clear", 5), ("place", 5)],
        )
        self.assertEqual(clear.call_count, 2)
        self.assertEqual(place.call_count, 2)

    def test_i_precheck_does_not_need_team_count(self):

        # 上阵计数读不到（None）时前置判据照样拦：空格就是空格，与计数无关。
        _mod, ok, fails, _order, clear, place = _run([0, 2], count=None)

        self.assertFalse(ok)
        self.assertEqual(clear.call_count, 0)
        self.assertEqual(place.call_count, 0)
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("勾选的换人格子没有队员", _titles(fails)[0])
        self.assertIn("?/5", str(fails[0][1].get("actual") or ""), "计数读不到写 ?/5，别猜")


class ChosenCellsNormalPathTest(unittest.TestCase):
    """d/f：勾选格都有队员 -> 照旧先撤后放。"""

    def test_d_all_chosen_occupied_clears_then_places(self):

        # 真机可用组合：格2、格6 都有队员。
        _mod, ok, fails, order, clear, place = _run([1, 5])

        self.assertTrue(ok, fails)
        self.assertEqual(order, [("clear", 1), ("place", 1), ("clear", 5), ("place", 5)])
        self.assertEqual(clear.call_count, 2)
        self.assertEqual(place.call_count, 2)
        self.assertEqual(fails, [])

    def test_f_unreadable_count_still_places_when_chosen_occupied(self):

        with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
            _mod, ok, fails, order, clear, place = _run([1, 5], count=None)

        self.assertTrue(ok, fails)
        self.assertEqual(place.call_count, 2)
        self.assertEqual(clear.call_count, 2)
        self.assertIn("上阵", "\n".join(captured.output))


class BoardUnknownFailClosedTest(unittest.TestCase):
    """e：九格读数出现 unknown => fail-closed（不当空、不拖）。"""

    def test_e_all_unknown_fails_closed(self):

        _mod, ok, fails, order, clear, place = _run(
            [1, 5], states=["unknown"] * 9
        )

        self.assertFalse(ok)
        self.assertEqual(order, [])
        self.assertEqual(clear.call_count, 0)
        self.assertEqual(place.call_count, 0)
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("棋盘读数不可用", _titles(fails)[0])
        self.assertIn("读不出", str(fails[0][1].get("actual") or ""))

    def test_e2_one_unknown_cell_also_fails_closed(self):

        # 勾选格都有队员，但九格里有一格读不出来 -> 仍按 fail-closed 处理，不把它当空。
        states = list(FRAME_STATES)
        states[8] = "unknown"

        _mod, ok, fails, order, _clear, _place = _run([1, 5], states=states)

        self.assertFalse(ok)
        self.assertEqual(order, [])
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("棋盘读数不可用", _titles(fails)[0])
        self.assertIn("格9", str(fails[0][1].get("actual") or ""))


class RealFrameBoardStatesTest(unittest.TestCase):
    """g：真帧上 board_states 的九格读数与现场一致（离线像素，不需要设备/OCR）。"""

    def test_g_real_frame_board_states(self):

        mod = load_team()

        self.assertEqual(mod.board_states(FRAME), FRAME_STATES)
        # _apply_plan 走的就是带 context 的这一路（弹窗扫描 + 像素三态）。
        self.assertEqual(
            mod.board_states(FRAME, context=base.FakeContext()), FRAME_STATES
        )

    def test_g2_fixture_is_byte_identical_to_evidence_frame(self):

        with open(FRAME, "rb") as fp:
            digest = hashlib.sha256(fp.read()).hexdigest()

        self.assertEqual(digest, FRAME_SHA256, "夹具必须与真机证据帧逐字节一致")

        if not os.path.isfile(EVIDENCE_FRAME):
            self.skipTest("本机没有证据帧 %s（只校验固定 sha256）" % (EVIDENCE_FRAME,))

        with open(EVIDENCE_FRAME, "rb") as fp:
            self.assertEqual(hashlib.sha256(fp.read()).hexdigest(), digest)


class CapacityGuardBackstopTest(unittest.TestCase):
    """h：P-237f 的容量守卫保留，兜「前置读到占用、循环里重读变空」的漂移。"""

    def test_h_capacity_guard_still_aborts_on_empty_target(self):

        # board_states 说勾选格有人（前置放行），循环里 read_cell_state 却读成空 -> 容量守卫。
        _mod, ok, fails, order, clear, place = _run(
            [2], states=["occupied"] * 9, read_state=lambda image, index, roi=None, context=None: "empty"
        )

        self.assertFalse(ok)
        self.assertEqual(order, [])
        self.assertEqual(clear.call_count, 0)
        self.assertEqual(place.call_count, 0)
        self.assertEqual(len(fails), 1, fails)
        actual = str(fails[0][1].get("actual") or "")
        self.assertIn("上阵已满", actual)
        self.assertIn("5/5", actual)
        self.assertIn("格 3", actual)


class ChosenCellsEmptySlotTest(unittest.TestCase):
    """P-267：勾选格里有空地且队里还有空位时，空地直接放人（不撤人、不算失败）。

    真机 2026-11-30 20:50：盘面 4/5（格6 空），勾选格 格2/格6 里只有 1 格有人，
    旧判据直接 abort，两个阵营都换不了人，整轮白跑。
    """

    def test_j_empty_cell_with_free_slot_places_without_clearing(self):

        # 格2 有队员、格4 空，上阵 4/5 -> 空地占第 5 个位，直接拖人进去。
        _mod, ok, fails, order, clear, place = _run([1, 3], count=4)

        self.assertTrue(ok, fails)
        self.assertEqual(order, [("clear", 1), ("place", 1), ("place", 3)])
        self.assertEqual(clear.call_count, 1, "空地不需要撤人")
        self.assertEqual(place.call_count, 2)

    def test_k_no_room_and_no_spare_cell_aborts(self):

        # 三个空格 + 上阵 4/5，且盘面只有 格2 一格有队员：补位也补不齐，才 abort。
        states = [
            "empty", "occupied", "empty",
            "empty", "empty", "empty",
            "empty", "empty", "empty",
        ]
        _mod, ok, fails, _order, clear, place = _run([0, 2, 4], count=4, states=states)

        self.assertFalse(ok)
        self.assertEqual(clear.call_count, 0)
        self.assertEqual(place.call_count, 0)
        self.assertEqual(len(fails), 1, fails)
        actual = str(fails[0][1].get("actual") or "")
        self.assertIn("没地方站", actual)
        self.assertIn("4/5", actual)


class ChosenCellsFillInTest(unittest.TestCase):
    """P-270：勾选格里有空地、队里又没空位时，改用当前有队员的格子补位。

    真机 2026-11-30 22:58：盘面 5/5、实例配置勾选格 格2/格6（格6 空），need=2。
    旧判据 usable=1 → abort「勾选格里只有 1 格有队员」，三个阵营全换不了人。
    用户勾的是「我要换两个人」，落到哪两格是执行细节 —— 空地没法用就换一格落点，
    人选与顺序不变。
    """

    def test_l_empty_checked_cell_falls_back_to_occupied_cell(self):

        # 上阵 5/5，勾选 格2（有队员）+ 格4（空）→ 格4 改用 格6（真帧第一个有队员的空闲格）。
        _mod, ok, fails, order, clear, place = _run([1, 3], count=5)

        self.assertTrue(ok, fails)
        self.assertEqual(
            order,
            [("clear", 1), ("place", 1), ("clear", 5), ("place", 5)],
            "空地那一格应改落到 格6（occupied_all 里第一个没被选中的格）",
        )
        self.assertEqual(clear.call_count, 2)
        self.assertEqual(place.call_count, 2)

    def test_m_enough_usable_cells_do_not_touch_other_cells(self):

        # 三个勾选格里有 1 个空地、上阵 4/5（还有 1 个空位）：容量够，不补位。
        _mod, ok, fails, order, _clear, _place = _run([1, 3, 5], count=4)

        self.assertTrue(ok, fails)
        self.assertEqual(
            order,
            [
                ("clear", 1), ("place", 1),
                ("clear", 5), ("place", 5),
                ("place", 3),
            ],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
