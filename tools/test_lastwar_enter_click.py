# -*- coding: utf-8 -*-
"""P-241 历战：队伍页点角色卡进编队页——点击矩形 + 重试（离线测试）。

真机证据（2026-11-29 04:13）：`历战试炼-进入编队页` 的 target 是 [453,340,100,100]，
MaaFW 在矩形内随机取点，实际点在 (475,437) —— 那是卡片下半的「等级.N」条，
点下去画面毫无变化；同一页点 (503,390) 立刻进 3x3 编队页（.tmp/p240/08/09 两帧）。
上层 8s 认不到「清空队伍」⇒ task_fail「点了角色卡但没进编队页」。

本测试锁：
  1. 点击矩形收窄到卡面插画（30x30，整块落在安全区），中心与 agent 的 ROLE_CARD_POINT 一致；
  2. 编队页认不到时先重试一次（max_hit 有限、用尽直接 task_fail，不成环）；
  3. agent 侧 `_enter_formation` 点卡最多 ROLE_CARD_TRIES 次，全失败仍 fail-closed。
"""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402

PIPELINE = os.path.join(ROOT, "assets", "resource", "pipeline", "base", "历战试炼.json")

ENTER = "历战试炼-进入编队页"
RETRY = "历战试炼-进入编队页_重试"
FORMATION = "历战试炼-编队页"
FAIL_NODE = "历战试炼-编队页_未确认"


def load_pipeline():
    with open(PIPELINE, encoding="utf-8") as handle:
        return json.load(handle)


def load_team():
    return base.load_team_module()


class ClickRectTest(unittest.TestCase):

    def test_rect_is_small_and_inside_card_art(self):

        node = load_pipeline()[ENTER]
        x, y, w, h = node["target"]

        self.assertEqual((w, h), (30, 30), "矩形必须收窄，别让随机点飘到等级条上")
        self.assertTrue(470 <= x and x + w <= 545, "横向要落在第 3 张卡面内")
        self.assertTrue(350 <= y and y + h <= 415, "纵向要避开 y>=430 的等级条")

    def test_rect_center_matches_agent_point(self):

        mod = load_team()
        x, y, w, h = load_pipeline()[ENTER]["target"]

        self.assertEqual((x + w // 2, y + h // 2), tuple(mod.ROLE_CARD_POINT))


class RetryWiringTest(unittest.TestCase):

    def test_formation_failure_goes_to_retry_once(self):

        pipe = load_pipeline()

        self.assertEqual(pipe[FORMATION]["on_error"], [RETRY])
        self.assertLessEqual(pipe[RETRY]["max_hit"], 3, "重试必须有上限")
        self.assertEqual(pipe[RETRY]["on_error"], [FAIL_NODE], "重试用尽要直接 task_fail")
        self.assertEqual(pipe[RETRY]["next"], [FORMATION])

    def test_retry_does_not_form_a_cycle(self):

        pipe = load_pipeline()

        # 唯一成环路径：编队页 -> 重试 -> 编队页；重试有 max_hit 且用尽走 task_fail。
        self.assertIn("max_hit", pipe[RETRY])
        self.assertEqual(pipe[FAIL_NODE]["next"], [])
        self.assertEqual(pipe[FAIL_NODE]["on_error"], [])
        self.assertEqual(pipe[RETRY]["target"], pipe[ENTER]["target"])

    def test_retry_node_is_reachable(self):

        pipe = load_pipeline()

        self.assertIn(RETRY, pipe[FORMATION]["on_error"])

    def test_every_reference_exists(self):

        pipe = load_pipeline()
        missing = []

        for name, node in pipe.items():

            if not isinstance(node, dict):
                continue

            for ref in (node.get("next") or []) + (node.get("on_error") or []):

                if not isinstance(ref, str):
                    continue

                target = ref.replace("[JumpBack]", "").strip()

                # 只校验本文件内部引用；通用_*/子任务_* 定义在别的 pipeline 文件里。
                if not target.startswith("历战试炼"):
                    continue

                if target not in pipe:
                    missing.append((name, target))

        self.assertEqual(missing, [])


class AgentClickRetryTest(unittest.TestCase):

    def _env(self, clicks, anchors):
        """anchors: 每次点击后的可见性序列。"""

        mod = load_team()
        state = {"i": 0}

        def click(ctx, x, y):

            clicks.append((x, y))
            state["i"] += 1

        def screencap(ctx):

            return "frame.png"

        def anchor_visible(ctx, image):

            idx = min(state["i"], len(anchors) - 1)

            return anchors[idx]

        saved = base._patch(
            mod,
            _click=click,
            _screencap=screencap,
            _anchor_visible=anchor_visible,
            _team_page_visible=lambda ctx, image: True,
            diag=base.types.SimpleNamespace(
                stage=lambda *a, **k: None,
                fail=lambda *a, **k: None,
                notify=lambda *a, **k: None,
                done=lambda *a, **k: None,
            ),
        )

        return mod, saved

    def test_retries_then_enters(self):

        clicks = []
        mod, saved = self._env(clicks, [False, False, True])

        try:
            ok, _image, reason = mod._enter_formation(base.FakeContext(), "frame.png")
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok, reason)
        self.assertEqual(len(clicks), 2)

    def test_all_attempts_fail_closed_with_reason(self):

        clicks = []
        mod, saved = self._env(clicks, [False])

        try:
            ok, _image, reason = mod._enter_formation(base.FakeContext(), "frame.png")
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok)
        self.assertEqual(len(clicks), mod.ROLE_CARD_TRIES)
        self.assertIn("编队页", reason)


if __name__ == "__main__":
    unittest.main()
