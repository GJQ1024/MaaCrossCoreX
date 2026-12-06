# -*- coding: utf-8 -*-
"""P-256：退出编队页以「当帧能看到队伍页」为准，不看节点返回。

真机事故（2026-11-30 18:15:00，.tmp/p253/run_p254_main.txt 第 393–397 行）：
  换完人后调「历战试炼_编队_退出回队伍页」（custom_action = jdc_team_back）时框架报
  「Action is null」，节点 Failed 但不抛异常 ⇒ 旧实现只 catch 异常、_team_page_visible
  又已失败，于是直接判「没回到队伍页」，整段换队作废。实际只要自己点一次左上返回就能回去。

口径（本文件钉住）：
- 节点跑完看不到队伍页 → 自己点左上返回，最多 LEAVE_TRIES 次，任一次看到就 return True；
- 始终看不到 → return False（不假装成功）。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402  复用 maa stub / _patch


class LeaveFormationTest(unittest.TestCase):

    def setUp(self):

        self.mod = base.load_team_module()
        self.mod.TEAM_EXIT_ENTRY = "历战试炼_编队_退出回队伍页"
        self.mod.TEAM_PAGE_ROI = [915, 614, 316, 85]
        self.mod.LEAVE_TRIES = 2
        self.clicks = []
        self.ran = []

        class Ctx(object):

            def run_task(inner, entry):

                self.ran.append(entry)
                return {"entry": entry}

        self.ctx = Ctx()
        base._patch(self.mod, _screencap=lambda context: object())
        base._patch(self.mod, _click=lambda context, x, y: self.clicks.append((x, y)))

    def test_manual_back_recovers_when_node_fails(self):
        """节点 Failed（读不到队伍页）→ 点返回后回到队伍页 = True。"""

        seen = {"n": 0}

        def visible(context, image):

            seen["n"] += 1
            return seen["n"] >= 2

        base._patch(self.mod, _team_page_visible=visible)
        self.assertTrue(self.mod._leave_formation(self.ctx))
        self.assertEqual(self.ran, ["历战试炼_编队_退出回队伍页"])
        self.assertEqual(self.clicks, [(79, 31)], "必须自己点一次左上返回")

    def test_gives_up_when_team_page_never_appears(self):

        base._patch(self.mod, _team_page_visible=lambda context, image: False)
        self.assertFalse(self.mod._leave_formation(self.ctx))
        self.assertEqual(len(self.clicks), self.mod.LEAVE_TRIES, "每轮都要点一次返回")

    def test_no_click_when_node_already_worked(self):

        base._patch(self.mod, _team_page_visible=lambda context, image: True)
        self.assertTrue(self.mod._leave_formation(self.ctx))
        self.assertEqual(self.clicks, [], "已经回到队伍页就不该再点返回")


if __name__ == "__main__":
    unittest.main()
