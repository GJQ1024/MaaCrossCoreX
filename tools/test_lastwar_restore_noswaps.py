# -*- coding: utf-8 -*-
"""P-268：没有换人流水时，读不到编队页不算还原失败（真机 2026-11-30 21:54 的假失败）。

那一轮是用 `--task 历战试炼-读取任务奖励` 单独跑探测：奖励页读到 17 条阵营行全是 1/1、
计划 0 项，于是直接走到收尾还原；state 文件的 swaps 已被上一次成功还原清空（基线保留），
队伍其实没被这次任务动过，但还原仍按「基线重建」去读队伍 —— 从任务奖励页退两轮都没看到
队伍页锚点 -> `收尾还原失败：读不到队伍名单` -> 一次本来没事的任务被判 task_fail。

判据：swaps 为空 = 没有要撤的东西。有流水时必须失败（撤过人却没还原，队伍是脏的）。
"""

from __future__ import annotations

import os
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402
from test_lastwar_restore_plan import fake_diag, _quiet_time, load_team  # noqa: E402


def _baseline(swaps=None):
    return {
        "count": 2,
        "team_power": 51035,
        "cells": [0, 5],
        "team_names": ["波塞冬", "乌琳"],
        "run_id": int(time.time()),
        "swaps": list(swaps or []),
    }


class RestoreNoSwapsTest(unittest.TestCase):

    def _run(self, mod, swaps, open_ok):
        diag, fails, dones, _stages = fake_diag()
        saved = base._patch(
            mod,
            _load_state_file=lambda: _baseline(swaps),
            _open_formation_for_restore=lambda ctx: (
                open_ok,
                "" if open_ok else "回不到编队页",
            ),
            _back_to_rewards_after_restore=lambda ctx: True,
            _undo_swaps=lambda ctx, baseline: "流水撤销失败" if swaps else "",
            _baseline_problems=lambda ctx, baseline, require_names=True: [],
            _reapply_baseline=lambda ctx, cells, names: "",
            _save_frame=lambda ctx, tag: "frame.png",
            _screencap=lambda ctx: "frame.png",
            read_team_count=lambda ctx, image: 5,
            read_team_power=lambda ctx, image: 51035,
            _record=lambda ok, msg: None,
            diag=diag,
            time=_quiet_time(),
        )
        try:
            ok = mod.restore_after_run(base.FakeContext())
        finally:
            base._restore(mod, saved)
        return ok, fails, dones

    def test_no_swaps_unreachable_formation_is_not_a_failure(self):
        mod = load_team()
        ok, fails, dones = self._run(mod, swaps=[], open_ok=False)
        self.assertTrue(ok, "没换过人就没有要还原的东西，不能因为进不去编队页判失败")
        self.assertEqual(fails, [])
        self.assertEqual(len(dones), 1)
        self.assertIn("无需还原", dones[0][0][1])

    def test_swaps_present_unreachable_formation_still_fails(self):
        mod = load_team()
        ok, fails, dones = self._run(
            mod,
            swaps=[{"op": "clear", "cell": 0, "name": "幽兰", "ts": int(time.time())}],
            open_ok=False,
        )
        self.assertFalse(ok, "撤过人却进不去编队页 = 队伍可能脏着，必须失败")
        self.assertEqual(dones, [])
        self.assertEqual(len(fails), 1)


if __name__ == "__main__":
    unittest.main()
