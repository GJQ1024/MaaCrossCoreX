# -*- coding: utf-8 -*-
"""P-255：占 2 格、但 characters.json 没有 buffPattern 的角色必须排除。

真机事故（2026-11-30 18:12，.tmp/p253/run_p254_main.txt）：
  山脉阵营的候选计划把「天丛云·山脉」选进换人名单（它在 characters_faction.json 里，
  但 characters.json 里没有 buffPattern），pick_candidates 按「没有 buffPattern ⇒ 1 格」
  放行 → 连拖 3 次都不生效 → 记「入队未生效，上阵仍 4/5」→ 山脉整段剔除、队伍被撤 2 人
  （靠收尾还原补回 裂空/炙夏）。

口径（本文件钉住）：
- 用户 11-28 21:58 定过「2 格角色严格不用」，即使空位够也不降级；
- width 未知时只能保守按 1 格，所以已知 2 格名字进 TWO_CELL_NAMES 常量，补一行即可；
- 排除只统计在 two_cell_excluded，不冒充其它失败原因。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402


def load_team():

    return base.load_team_module()


class TwoCellExclusionTest(unittest.TestCase):

    def test_a_montagnes_excluded_even_without_buff_pattern(self):

        mod = load_team()
        result = mod.pick_candidates([], {}, {"天丛云·山脉": 2}, need=1, cells=[1])

        self.assertFalse(result["ok"])
        self.assertEqual(result["chosen"], [])
        self.assertEqual(result["stats"]["two_cell_excluded"], 1)

    def test_b_poseidon_excluded_by_buff_pattern(self):

        mod = load_team()
        chars = [{"name": "波塞冬", "buffPattern": [[1, 2, 0], [1, 2, 1], [1, 1, 0]]}]
        result = mod.pick_candidates(chars, {}, {"波塞冬": 4}, need=1, cells=[1])

        self.assertFalse(result["ok"])
        self.assertEqual(result["stats"]["two_cell_excluded"], 1)

    def test_c_single_cell_member_still_chosen(self):

        mod = load_team()
        result = mod.pick_candidates([], {}, {"裂空": 1}, need=1, cells=[1])

        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual([c["name"] for c in result["chosen"]], ["裂空"])

    def test_d_two_cell_skipped_but_other_member_used(self):

        mod = load_team()
        hits = {"天丛云·山脉": 0, "阿尔卑斯": 3}
        result = mod.pick_candidates([], {}, hits, need=1, cells=[1])

        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual([c["name"] for c in result["chosen"]], ["阿尔卑斯"])
        self.assertEqual(result["stats"]["two_cell_excluded"], 1)


if __name__ == "__main__":
    unittest.main()
