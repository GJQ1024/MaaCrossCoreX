# -*- coding: utf-8 -*-
"""P-257：队列打完后「先还原再领奖励」的决策分支。

真机事故（2026-11-30 18:18:32，.tmp/p253/run_p254_main.txt 尾部）：
  气象阵营换队失败后回到关卡详情页，决策走「队列已空」分支时抛
  NameError: name 'param' is not defined（agent/lastwar_page.py 的 DecideAction.run
  只 _param(argv) 没接返回值），异常被 ctypes 回调吞掉，节点照样 Succeeded，
  于是「历战试炼-结束还原」永远不被挂上，P-251 的收尾还原在真机上根本触发不到。

口径（本文件钉住）：
- 队列空 + 没传开关 → 改道「历战试炼-结束还原」，phase=restore；
- 队列空 + restore_after_run=false（含字符串 "no"/"0"/""/"false"）→ 旧行为，改道领奖励，phase=done；
- 两条路都不许抛异常。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_page as base  # noqa: E402  复用状态文件沙箱与 ctx 桩


class QueueEmptyRestoreTest(base._StateCase):
    """队列空时按开关决定「先还原」还是「直接领奖励」。"""

    def _decide(self, param=None):

        ctx = base._Ctx()
        ok = self.action("lastwar_decide").run(
            ctx, base._Argv("历战试炼-决策", param or {}, base._blank_image())
        )
        return ok, ctx

    def _seed_empty(self):

        self.stub_detail_page(True)
        self.write_state(queue=[], index=0, current={})

    def test_empty_queue_defaults_to_restore_first(self):

        self._seed_empty()
        ok, ctx = self._decide()
        self.assertTrue(ok)
        self.assertEqual(ctx.nexts[-1], ("历战试炼-决策", ["历战试炼-结束还原"]))
        self.assertEqual(self.read_state()["phase"], "restore")

    def test_switch_off_keeps_old_reward_flow(self):

        self._seed_empty()
        ok, ctx = self._decide({"restore_after_run": False})
        self.assertTrue(ok)
        self.assertEqual(ctx.nexts[-1], ("历战试炼-决策", ["历战演练-任务奖励领取"]))
        self.assertEqual(self.read_state()["phase"], "done")

    def test_string_false_values_are_off(self):

        for raw in ("no", "0", "", "false"):

            with self.subTest(raw=raw):

                self._seed_empty()
                ok, ctx = self._decide({"restore_after_run": raw})
                self.assertTrue(ok)
                self.assertEqual(ctx.nexts[-1][1], ["历战演练-任务奖励领取"])

    def test_string_true_keeps_restore(self):

        self._seed_empty()
        ok, ctx = self._decide({"restore_after_run": "Yes"})
        self.assertTrue(ok)
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-结束还原"])

    def test_non_empty_queue_never_restores(self):
        """队列没打完就不许提前收尾还原（否则每轮都还原一次队伍）。"""

        self.stub_detail_page(True)
        queue = base._items(("山脉", "普通"))
        self.write_state(queue=queue, index=0, current=dict(queue[0]), team_ready_faction="山脉")
        old = self.page.lock_ratios
        self.page.lock_ratios = lambda image: {"普通": 0.0, "困难": 0.0, "地狱": 0.0}
        try:
            ok, ctx = self._decide()
        finally:
            self.page.lock_ratios = old
        self.assertTrue(ok)
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-选难度"])
        self.assertNotEqual(self.read_state().get("phase"), "restore")


if __name__ == "__main__":
    unittest.main()
