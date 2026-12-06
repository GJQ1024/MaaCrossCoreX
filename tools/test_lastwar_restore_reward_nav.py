#!/usr/bin/env python3
"""P-259 / P-261 / P-265：收尾还原后把界面带回「关卡详情」页的导航（离线）。

P-265：下游「历战演练-任务奖励领取」靠关卡详情页上的「任务目标」按钮识别，
所以导航的终点是关卡详情页；停在任务奖励页要退回去，不能当成功。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_lastwar_team as base  # noqa: E402  （复用模块加载与打桩工具）


class RewardNavTest(unittest.TestCase):

    def setUp(self):

        self.mod = base.load_team_module()

    def _run(self, pages, ignore=None):
        """pages: 初始页面；点击/OCR 由页面状态机推进。"""

        mod = self.mod
        state = {"page": pages, "ignore": dict(ignore or {})}
        clicks = []

        def words_for(roi):

            page = state["page"]

            if roi == mod.REWARD_TITLE_ROI and page == "reward":
                return [{"text": "任务奖励", "box": (90, 100, 160, 40)}]

            if roi == mod.HOME_ATTACK_ROI and page == "home":
                return [{"text": "出击", "box": (1240, 650, 60, 30)}]

            if roi == mod.EVENT_TITLE_ROI and page in ("event", "event_stale"):
                return [{"text": "活动探索", "box": (600, 80, 160, 30)}]

            if roi == mod.CAROUSEL_ROI and page in ("event", "event_stale"):
                return [{"text": "历战试炼", "box": (1060, 380, 130, 90)}]

            if roi == mod.SPECIAL_MISSION_ROI and page == "special":
                return [{"text": "特遣挑战", "box": (410, 406, 196, 51)}]

            if roi == mod.STAGE_LIST_WORD_ROI and page == "stages":
                return [{"text": "任务进度", "box": (60, 520, 120, 30)}]

            if roi == mod.DETAIL_WORD_ROI and page == "detail":
                return [{"text": "难度选择", "box": (430, 540, 300, 70)}]

            return []

        def fake_click(context, x, y):

            clicks.append((x, y))

            page = state["page"]
            ignore = state["ignore"]

            if page == "formation" and (x, y) == mod.BACK_POINT:
                state["page"] = "home"

            elif page == "home" and (x, y) == mod.HOME_ATTACK_POINT:
                state["page"] = "sortie"

            elif page == "sortie" and (x, y) == mod.ACTIVITY_ENTRY_POINT:
                state["page"] = "event"

            elif page in ("event", "event_stale"):

                if ignore.get("card", 0) > 0:
                    ignore["card"] -= 1
                    state["page"] = "event_stale"
                else:
                    state["page"] = "special"

            elif page == "special" and (x, y) == mod.SPECIAL_CONFIRM_POINT:

                if ignore.get("special", 0) > 0:
                    ignore["special"] -= 1
                else:
                    state["page"] = "stages"

            elif page == "stages" and (x, y) == mod.STAGE_FIRST_CARD_POINT:
                state["page"] = "detail"

            elif page == "detail" and (x, y) == mod.REWARD_OPEN_POINT:
                state["page"] = "reward"

            elif page == "reward" and (x, y) == mod.BACK_POINT:
                state["page"] = "detail"

        saved = base._patch(
            mod,
            _screencap=lambda context: object(),
            _ocr_words=lambda context, image, roi: words_for(list(roi)),
            _click=fake_click,
            _swipe=lambda *args, **kwargs: object(),
            _dismiss_exit_dialog=lambda context: False,
            _home_visible=lambda context, image: state["page"] == "home",
            time=type("T", (), {"sleep": staticmethod(lambda seconds: None)}),
        )

        try:
            return mod._back_to_rewards_after_restore(None), clicks
        finally:
            base._restore(mod, saved)

    def test_formates_back_home_then_opens_reward_page(self):

        ok, clicks = self._run("formation")

        self.assertTrue(ok)

        self.assertEqual(
            clicks,
            [
                self.mod.BACK_POINT,
                self.mod.HOME_ATTACK_POINT,
                self.mod.ACTIVITY_ENTRY_POINT,
                (1060 + 65, 380 + 45),
                self.mod.SPECIAL_CONFIRM_POINT,
                self.mod.STAGE_FIRST_CARD_POINT,
            ],
        )

    def test_already_on_detail_page_does_nothing(self):
        """还原完恰好停在关卡详情页：下游自己点「任务目标」，导航零点击。"""

        ok, clicks = self._run("detail")

        self.assertTrue(ok)

        self.assertEqual(clicks, [])

    def test_reward_page_backs_out_to_detail(self):
        """停在任务奖励页：下游节点认不到「任务目标」按钮，必须退回到详情页。"""

        ok, clicks = self._run("reward")

        self.assertTrue(ok)

        self.assertEqual(clicks, [self.mod.BACK_POINT])

    def test_opening_page_tap_ignored_is_retried(self):
        """真机 19:31：开场页点一下没生效，界面还停在开场页 —— 要再点，不是放弃。"""

        ok, clicks = self._run("formation", ignore={"special": 1})

        self.assertTrue(ok)
        self.assertEqual(clicks.count(self.mod.SPECIAL_CONFIRM_POINT), 2)
        self.assertEqual(clicks[-1], self.mod.STAGE_FIRST_CARD_POINT)

    def test_card_tap_ignored_reopens_card_from_event_page(self):
        """真机 19:42：还原后卡在活动探索页（卡没点开）—— 要重新找卡点开。"""

        ok, clicks = self._run("formation", ignore={"card": 1})

        self.assertTrue(ok)
        self.assertEqual(clicks.count((1060 + 65, 380 + 45)), 2)
        self.assertEqual(clicks[-1], self.mod.STAGE_FIRST_CARD_POINT)

    def test_unknown_page_gives_up_without_blind_taps(self):

        ok, clicks = self._run("locked")

        self.assertFalse(ok)

        #: 认不出页面 → 每轮只按一次返回，按满 REWARD_NAV_ROUNDS 轮后放弃；
        #: 全程不点出击 / 活动探索 / 首卡（不盲点）。
        self.assertEqual(clicks, [self.mod.BACK_POINT] * self.mod.REWARD_NAV_ROUNDS)


if __name__ == "__main__":
    unittest.main()
