# -*- coding: utf-8 -*-
"""P-252 历战格位基线：竖长卡占两格要合并 + 还原补人前复位筛选（离线测试）。

真机 2026-11-30 15:04（第 6 轮）：
  - 快照读到 6 个占用格、上阵数 5 -> 「格位基线不采用：格2/格5/格6/格7/格8/格9」；
    格2 的波塞冬是竖长卡，上下两格都被读成占用。
  - 收尾还原补「波塞冬」时筛选还钉在「山脉」，列表里没有虫洞的波塞冬 -> 拖一次就放弃，
    队伍停在 4/5、战力 37328。
"""

import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402
import test_lastwar_restore as restore_base  # noqa: E402


def load_team():
    return base.load_team_module()


def fake_diag():
    fails = []
    dones = []
    notifies = []
    stages = []
    diag = base.types.SimpleNamespace(
        fail=lambda *a, **k: fails.append((a, k)),
        notify=lambda *a, **k: notifies.append((a, k)),
        stage=lambda *a, **k: stages.append((a, k)),
        done=lambda *a, **k: dones.append((a, k)),
    )
    return diag, fails, dones, stages


def _patch_seams(mod, mapping):
    """把 _seam_min_mean 换成字典查表：{(上格, 下格): 最暗行亮度}。"""

    def fake(array, cell, roi=None):
        return mapping.get((cell, cell + 3))

    return base._patch(mod, _seam_min_mean=fake)


class MergeTallCellsTest(unittest.TestCase):
    """占用格多于上阵数时，只按「接缝没有深色边框」认竖长卡，认不出就不猜。"""

    def test_equal_count_is_returned_as_is(self):
        mod = load_team()
        self.assertEqual(mod.merge_tall_cells([0, 5, 6, 7, 8], 5), [0, 5, 6, 7, 8])

    def test_tall_card_pair_is_merged_to_top_cell(self):
        mod = load_team()
        saved = _patch_seams(mod, {(1, 4): 141.6, (2, 5): 61.5, (0, 3): 38.4})
        try:
            with self.assertLogs("laa.lastwar_team", level="INFO") as captured:
                merged = mod.merge_tall_cells([1, 4, 5, 6, 7, 8], 5, array=object())
        finally:
            base._restore(mod, saved)

        self.assertEqual(merged, [1, 5, 6, 7, 8], "竖长卡保上格、弃下格")
        text = "\n".join(captured.output)
        self.assertIn("判为一张竖长卡", text)

    def test_ambiguous_seam_refuses_to_merge(self):
        mod = load_team()
        saved = _patch_seams(mod, {(1, 4): 60.0, (2, 5): 55.0})
        try:
            with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
                merged = mod.merge_tall_cells([1, 4, 5, 6, 7, 8], 5, array=object())
        finally:
            base._restore(mod, saved)

        self.assertIsNone(merged, "接缝有深色边框 = 两张独立卡，不许合并")
        self.assertIn("不认作竖长卡", "\n".join(captured.output))

    def test_no_vertical_pair_returns_none(self):
        mod = load_team()
        merged = mod.merge_tall_cells([0, 1, 2, 3, 4, 5], 5)
        self.assertIsNone(merged)

    def test_no_array_cannot_merge(self):
        mod = load_team()
        self.assertIsNone(mod.merge_tall_cells([1, 4, 5, 6, 7, 8], 5, array=None))

    def test_two_tall_cards_merge_twice(self):
        mod = load_team()
        saved = _patch_seams(mod, {(0, 3): 150.0, (1, 4): 145.0, (2, 5): 40.0})
        try:
            merged = mod.merge_tall_cells([0, 1, 3, 4, 5, 6, 7], 5, array=object())
        finally:
            base._restore(mod, saved)

        self.assertEqual(merged, [0, 1, 5, 6, 7])


class SnapshotTallMergeTest(unittest.TestCase):
    """快照：6 个占用格 + 上阵 5 -> 合并出 5 格基线（不再整条丢弃）。"""

    def test_six_cells_are_merged_into_baseline(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _d, _s = fake_diag()

        saved = base._patch(
            mod,
            diag=diag,
            _reset_faction_filter=lambda ctx: True,
            _scan_candidate_names=lambda ctx, slow=False: {"灼碧"},
            board_states=lambda image, roi=None, context=None: [
                "occupied" if index in (1, 4, 5, 6, 7, 8) else "empty" for index in range(9)
            ],
            read_team_count=lambda ctx, image: 5,
            read_team_power=lambda ctx, image: 51035,
            _go_to_team_page=lambda ctx: "team.png",
            _read_team_names=lambda ctx, image: ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
            _enter_formation=lambda ctx, image: (True, image, ""),
            _screencap=lambda ctx: "frame.png",
            _to_rgb_array=lambda image: object(),
            _read_filter_state=lambda ctx, image: "筛选",
        )
        saved.update(_patch_seams(mod, {(1, 4): 141.6, (0, 3): 38.4, (2, 5): 61.5}))

        try:
            snapshot = mod._read_board_snapshot(context)
        finally:
            base._restore(mod, saved)

        self.assertIsNotNone(snapshot, fails)
        self.assertEqual(snapshot["cells"], [1, 5, 6, 7, 8])
        self.assertEqual(fails, [])


class RestoreAfterRunTallTest(unittest.TestCase):
    """收尾还原：当前棋盘也按同一规则归一，否则 6 vs 5 永远判 uncertain。"""

    def test_tall_card_board_is_recognised_as_same_layout(self):
        mod = load_team()
        diag, fails, dones, _stages = fake_diag()
        baseline = {
            "count": 5,
            "team_power": 51035,
            "cells": [1, 5, 6, 7, 8],
            "team_names": ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
            "run_id": time.time(),
        }
        placed = []

        saved = base._patch(
            mod,
            _load_state_file=lambda: dict(baseline),
            _open_formation_for_restore=lambda ctx: (True, ""),
            read_roster=lambda ctx: ["波塞冬", "乌琳", "雪女", "阿卡", "米迦"],
            board_states=lambda image, roi=None, context=None: [
                "occupied" if index in (1, 4, 5, 6, 7, 8) else "empty" for index in range(9)
            ],
            read_team_power=lambda ctx, image: 51035,
            read_team_count=lambda ctx, image: 5,
            _remove_cell_for_restore=lambda ctx, cell: placed.append(("remove", cell)) or True,
            _place_candidate=lambda ctx, name, cell: placed.append(("place", name)) or True,
            _reset_faction_filter=lambda ctx: True,
            _snapshot_problems=lambda ctx, snap, pairs: [],
            _save_frame=lambda ctx, tag: "frame.png",
            _screencap=lambda ctx: "frame.png",
            _to_rgb_array=lambda image: object(),
            _record=lambda ok, msg: None,
            diag=diag,
            time=base.types.SimpleNamespace(
                sleep=lambda *a, **k: None, time=time.time, strftime=time.strftime
            ),
        )
        saved.update(_patch_seams(mod, {(1, 4): 141.6, (0, 3): 30.0, (2, 5): 40.0}))

        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok, fails)
        self.assertEqual(placed, [], "同一布局不该动棋盘")
        self.assertEqual(len(dones), 1)
        self.assertEqual(fails, [])


class RestoreFilterResetTest(unittest.TestCase):
    """补人被撤的旧卡前必须复位筛选；重试之间也要复位。"""

    def test_filter_is_reset_before_place_and_between_retries(self):
        mod = load_team()
        context = base.FakeContext()
        diag, fails, _n, _s = fake_diag()
        team = restore_base.SimTeam(board={6: "雪女", 7: "阿卡", 8: "米迦"}, count=3)
        team.names.update({"波塞冬", "乌琳"})
        resets = []
        attempts = []

        def place(ctx, name, cell, placed=None):
            attempts.append(name)
            if name == "乌琳" and attempts.count("乌琳") == 1:
                return False
            team.add(cell, name)
            return True

        saved = restore_base._env(
            mod,
            team,
            diag=diag,
            read_roster=lambda ctx: ["雪女", "阿卡", "米迦"],
            _place_candidate=place,
            _reset_faction_filter=lambda ctx: (resets.append(len(attempts)), True)[1],
        )

        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="DEBUG"):
                    problems = mod._restore_to_snapshot(
                        context,
                        {"count": 5, "team_power": None},
                        [(1, "波塞冬"), (5, "乌琳")],
                    )
        finally:
            base._restore(mod, saved)

        self.assertEqual(problems, [])
        self.assertGreaterEqual(len(resets), 2, "补人前复位一次 + 重试前再复位")
        self.assertEqual(attempts, ["乌琳", "乌琳", "波塞冬"], "第一次失败后要重试同一张卡")



class SeamRelaxTest(unittest.TestCase):
    """P-253：绝对阈值漏判时用「比次亮候选高 20%」的相对判据，且不许乱合并。"""

    def _array(self, seams, base=30.0):
        """按 {上面格: 接缝亮度} 造一张 720x1280 的图（接缝带里画一条最暗行）。"""

        import numpy as np

        array = np.full((720, 1280, 3), 180.0, dtype=np.float32)
        x, y, w, h = mod_roi()
        cw = w / 3.0
        ch = h / 3.0

        # 先给所有竖排组合画一条「卡片分界线」（暗），再按 seams 覆盖成本例的读数。
        # 判据是「接缝带里最暗一行」：分界线越暗 = 越像两张卡；越亮 = 越像一张竖长卡。
        for cell in range(6):
            row, col = divmod(cell, 3)
            x0 = int(x + col * cw + 30)
            x1 = int(x + (col + 1) * cw - 30)
            yb = int(y + (row + 1) * ch)
            array[yb, x0:x1, :] = 45.0

        for cell, seam in seams.items():
            row, col = divmod(cell, 3)
            x0 = int(x + col * cw + 30)
            x1 = int(x + (col + 1) * cw - 30)
            yb = int(y + (row + 1) * ch)
            array[yb, x0:x1, :] = seam

        return array

    def test_relax_merges_when_clearly_brighter(self):
        mod = load_team()
        array = self._array({1: 98.1, 5: 73.4}, base=30.0)
        merged = mod.merge_tall_cells([1, 4, 5, 6, 7, 8], 5, array)
        self.assertEqual(merged, [1, 5, 6, 7, 8])

    def test_relax_rejects_close_runner_up(self):
        mod = load_team()
        array = self._array({1: 100.0, 5: 95.0}, base=30.0)
        self.assertIsNone(mod.merge_tall_cells([1, 4, 5, 6, 7, 8], 5, array))

    def test_relax_rejects_below_floor(self):
        mod = load_team()
        array = self._array({1: 80.0, 5: 20.0}, base=30.0)
        self.assertIsNone(mod.merge_tall_cells([1, 4, 5, 6, 7, 8], 5, array))


def mod_roi():
    mod = load_team()
    return list(mod.FORMATION_ROI)[:4]


if __name__ == "__main__":
    unittest.main(verbosity=2)
