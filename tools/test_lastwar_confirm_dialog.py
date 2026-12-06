# -*- coding: utf-8 -*-
"""历战试炼·撤人二次确认弹窗（P-237e）的离线测试。

真机根因（dist/B/logs/agent-20261129.log 00:14:06-00:14:07）：
  _clear_cell 拖拽把卡拖回候选区 -> 游戏弹「是否把角色移除出队伍？」模态框 ->
  代码从不点「确定」-> 弹窗压暗画面 -> verify_cell_empty 把压暗格子误判成「空」->
  _locate_slot 重读候选列表时角色其实还在棋盘上、列表里没有 -> 换队失败。
  失败后 _return_to_detail 三次点返回 (80,46) 全被模态框吞掉。

真帧：tools/fixtures/lastwar/formation_confirm_remove.png
  sha256 436788c81cef045a1109a4f79e3e188468b722f7458954d5efbeccbe5e25e55d
  1280x720 / 431857 B / 2026.11.29-00.14.07.223_历战试炼_编队换人
  离线 OCR（tools/ocr_screenshot.py --roi 250 150 800 380 MAAFW_BINARY_PATH=dist/B/...）：
    提示 1.000 / 是否把角色移除出队伍？ 0.989 / 取消 0.999 / 确定 0.999
    取消中心 (478,449)；确定中心 (803,448)
  同帧像素读数：格1 mean=60.9 std=11.1（旧判据 empty，真值是被弹窗压暗）。

覆盖用例见各类 docstring；a/d/f 在改前必须红。
"""

import hashlib
import importlib.util
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402  复用同一套 stub / FakeContext / _patch

ROOT = base.ROOT
AGENT = base.AGENT
FIXTURES = base.FIXTURES
TEAM_PATH = os.path.join(AGENT, "lastwar_team.py")
PAGE_PATH = os.path.join(AGENT, "lastwar_page.py")

FORMATION_PAGE = os.path.join(FIXTURES, "formation_page.png")
REMOVE_FRAME = os.path.join(FIXTURES, "formation_confirm_remove.png")
REMOVE_FRAME_SHA256 = "436788c81cef045a1109a4f79e3e188468b722f7458954d5efbeccbe5e25e55d"

# 真帧 OCR 原文与 box（x, y, w, h）——不要改，改了就对不上真机证据。
DIALOG_ROWS = (
    {"text": "提示", "box": (288, 175, 52, 30)},
    {"text": "是否把角色移除出队伍？", "box": (532, 309, 208, 20)},
    {"text": "取消", "box": (453, 435, 50, 29)},
    {"text": "确定", "box": (780, 435, 47, 26)},
)
CONFIRM_POINT = (803, 448)
CANCEL_POINT = (478, 449)

#: 页面 ROI（与 agent/lastwar_team.py / lastwar_page.py 常量同值，测试里只做映射键）
DIALOG_ROI = (250, 150, 800, 380)
DETAIL_ANCHOR_ROI = (430, 510, 220, 80)
DETAIL_TAB_ROI = (300, 600, 500, 60)
TEAM_PAGE_ROI = (915, 614, 316, 85)
FORMATION_ROI = (47, 544, 87, 80)

GRID_START = (268, 246)  # grid_centers()[0]
RETURN_POINT = (933, 400)


def _load(path, name):
    base._install_maa_stub()
    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_team():
    return _load(TEAM_PATH, "lastwar_team_confirm_under_test")


def load_page():
    """page 模块要 maa.agent.agent_server；在 base 的 stub 上补这一层，不连设备。"""
    base._install_maa_stub()
    maa = sys.modules["maa"]
    if not hasattr(maa, "agent"):
        agent_mod = types.ModuleType("maa.agent")
        server_mod = types.ModuleType("maa.agent.agent_server")

        class AgentServer(object):
            actions = {}
            recognitions = {}

            @classmethod
            def custom_action(cls, name):
                return lambda fn: fn

            @classmethod
            def custom_recognition(cls, name):
                return lambda fn: fn

        server_mod.AgentServer = AgentServer
        agent_mod.agent_server = server_mod
        maa.agent = agent_mod
        sys.modules["maa.agent"] = agent_mod
        sys.modules["maa.agent.agent_server"] = server_mod
    return _load(PAGE_PATH, "lastwar_page_confirm_under_test")


def _fake_diag():
    fails = []
    notifies = []
    diag = types.SimpleNamespace(
        fail=lambda *a, **k: fails.append((a, k)),
        notify=lambda *a, **k: notifies.append((a, k)),
        stage=lambda *a, **k: None,
        done=lambda *a, **k: None,
    )
    return diag, fails, notifies


def _patch_all(mod, **kw):
    saved = base._patch(mod, **kw)
    return saved


# ------------------------------------------------------------------
# a/b/c/i：_clear_cell 的弹窗确认与重试
# ------------------------------------------------------------------

class ClearCellConfirmTest(unittest.TestCase):

    def _env(self, mod, dialog, names, confirm_lands):
        state = {"dialog": dialog, "removed": False}

        def screencap(ctx):
            return FORMATION_PAGE

        def ocr(ctx, image, roi):
            key = tuple(roi)
            if key == tuple(mod.DIALOG_ROI):
                return [dict(r) for r in DIALOG_ROWS] if state["dialog"] else []
            if key == tuple(mod.LIST_ROI):
                rows = []
                listed = list(names)
                if state["removed"]:
                    listed.append("新撤")
                for index, name in enumerate(listed):
                    rows.append(
                        {
                            "text": name,
                            "box": (778 + (index % 3) * 166, 90 + (index // 3) * 138, 60, 22),
                        }
                    )
                return rows
            return []

        def click(ctx, x, y):
            ctx.tasker.controller.post_click(int(x), int(y))
            if confirm_lands and (int(x), int(y)) == CONFIRM_POINT:
                state["dialog"] = False

        def swipe(ctx, *args, **kwargs):
            ctx.tasker.controller.post_swipe(*args)
            if (int(args[2]), int(args[3])) == RETURN_POINT:
                state["removed"] = True

        return state, dict(
            _screencap=screencap,
            _ocr_words=ocr,
            _click=click,
            _swipe=swipe,
            _identify_removed_from_team_page=lambda ctx, expected: (
                "阿尔卑斯",
                "队伍页名单 diff=1",
            ),
            # P-269：认人（详情页）另有专门测试；这里只验确认弹窗分支，认人桩成读不出。
            identify_cell_by_detail=lambda ctx, cell, expected=None: None,
        )

    def _run(self, mod, dialog, names, confirm_lands, cell=0, name="阿尔卑斯"):
        mod.take_request()
        diag, fails, _notifies = _fake_diag()
        _state, fakes = self._env(mod, dialog=dialog, names=names, confirm_lands=confirm_lands)
        fakes["diag"] = diag
        saved = _patch_all(mod, **fakes)
        context = base.FakeContext()
        try:
            result = mod._clear_cell(context, cell, [name] if name else None)
        finally:
            base._restore(mod, saved)
        ok = result[0] if isinstance(result, tuple) else result
        return ok, context, fails

    def test_a_dialog_confirm_then_empty_and_name_visible(self):
        """a：拖后弹窗 -> 点「确定」-> 格子空 + 候选能按名字找到 -> True。"""

        mod = load_team()
        ok, context, fails = self._run(mod, dialog=True, names=("阿尔卑斯", "昆仑·不朽"),
                                      confirm_lands=True)

        self.assertTrue(ok, fails)
        self.assertEqual(context.tasker.controller.clicks, [CONFIRM_POINT])
        drags = [
            s[:4]
            for s in context.tasker.controller.swipes
            if (s[2], s[3]) == RETURN_POINT
        ]
        self.assertEqual(
            drags,
            [(GRID_START[0], GRID_START[1], RETURN_POINT[0], RETURN_POINT[1])],
        )

    def test_b_no_dialog_does_not_click_confirm(self):
        """b：弹窗不出现 -> 不点「确定」，直接复核通过。"""

        mod = load_team()
        ok, context, fails = self._run(mod, dialog=False, names=("阿尔卑斯",),
                                      confirm_lands=True)

        self.assertTrue(ok, fails)
        self.assertEqual(context.tasker.controller.clicks, [], "没有弹窗就不该点确定")

    def test_c_still_occupied_retries_then_fails_with_reason(self):
        """c：点「确定」后格子仍占 -> 重试后 fail，diag 有可读 reason。"""

        mod = load_team()
        ok, context, fails = self._run(mod, dialog=True, names=("阿尔卑斯",),
                                      confirm_lands=True, cell=1, name="阿尔卑斯")

        self.assertFalse(ok, "格 1 在真帧里是占用的，撤不掉必须失败")
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("撤人未生效", str(fails[0][0]))
        self.assertIn("仍", str(fails[0][1].get("actual")))
        drags = [
            s for s in context.tasker.controller.swipes if (s[2], s[3]) == RETURN_POINT
        ]
        self.assertGreaterEqual(len(drags), 2, "必须重试过，不是一次就放弃")

    def test_i_confirm_click_not_landing_fails_readable(self):
        """i：点了「确定」弹窗还在 -> 不把压暗画面当空，fail 且 reason 可读。"""

        mod = load_team()
        ok, context, fails = self._run(mod, dialog=True, names=("阿尔卑斯",),
                                      confirm_lands=False)

        self.assertFalse(ok)
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("弹窗", str(fails[0][0]))
        self.assertEqual(len(context.tasker.controller.clicks), 2, "「确定」按约定最多点 2 次")


# ------------------------------------------------------------------
# d/e：弹窗存在时棋盘读数必须 unknown（真帧像素断言）
# ------------------------------------------------------------------

class FailClosedBoardReadTest(unittest.TestCase):

    def _context_with_remove_dialog(self, mod):
        context = base.FakeContext()

        def ocr(ctx, image, roi):
            if tuple(roi) == tuple(mod.DIALOG_ROI):
                return [dict(r) for r in DIALOG_ROWS]
            return []

        saved = _patch_all(mod, _ocr_words=ocr)
        return context, saved

    def test_d_verify_empty_unknown_when_dialog_present(self):
        """d：真帧上格 1 像素=empty，但弹窗在 -> read_cell_state/verify_cell_empty 必须 unknown。"""

        mod = load_team()

        self.assertTrue(os.path.isfile(REMOVE_FRAME), REMOVE_FRAME)
        with open(REMOVE_FRAME, "rb") as fp:
            digest = hashlib.sha256(fp.read()).hexdigest()
        self.assertEqual(digest, REMOVE_FRAME_SHA256,
                         "失败帧被替换/重存过，OCR 与像素断言就不再是同一张画")

        # 改前行为（取证用）：纯像素判据把被压暗的格 1 当空。
        self.assertTrue(mod.verify_cell_empty(REMOVE_FRAME, 1))

        context, saved = self._context_with_remove_dialog(mod)
        try:
            self.assertEqual(mod.read_cell_state(REMOVE_FRAME, 1, context=context), "unknown")
            self.assertFalse(mod.verify_cell_empty(REMOVE_FRAME, 1, context=context))
            self.assertEqual(
                mod.board_states(REMOVE_FRAME, context=context),
                ["unknown"] * 9,
                "弹窗压暗整页时 9 格都必须 unknown，不能有格读成 empty",
            )
        finally:
            base._restore(mod, saved)

    def test_e_verify_occupied_unknown_when_dialog_present(self):
        """e：格 4 像素=占用，弹窗在时 verify_cell_occupied 也必须 unknown（False）。"""

        mod = load_team()
        self.assertTrue(mod.verify_cell_occupied(REMOVE_FRAME, 4))

        context, saved = self._context_with_remove_dialog(mod)
        try:
            self.assertEqual(mod.read_cell_state(REMOVE_FRAME, 4, context=context), "unknown")
            self.assertFalse(mod.verify_cell_occupied(REMOVE_FRAME, 4, context=context))
        finally:
            base._restore(mod, saved)


# ------------------------------------------------------------------
# f/g：_return_to_detail 的模态框处理（lastwar_page.py）
# ------------------------------------------------------------------

def _rows_for(image):
    def ocr(ctx, image_arg, roi):
        key = tuple(roi)
        if image == "dialog":
            if key == DIALOG_ROI:
                return [dict(r) for r in DIALOG_ROWS]
            if key == FORMATION_ROI:
                return [{"text": "清空队伍", "box": [52, 596, 60, 20], "score": 0.99}]
            return []
        if image == "weird":
            if key == DIALOG_ROI:
                return [
                    {"text": "提示", "box": [288, 175, 52, 30], "score": 1.0},
                    {"text": "确定", "box": [780, 435, 47, 26], "score": 0.99},
                    {"text": "取消", "box": [453, 435, 50, 29], "score": 0.99},
                ]
            if key == FORMATION_ROI:
                return [{"text": "清空队伍", "box": [52, 596, 60, 20], "score": 0.99}]
            return []
        if image == "formation":
            if key == FORMATION_ROI:
                return [{"text": "清空队伍", "box": [52, 596, 60, 20], "score": 0.99}]
            return []
        if image == "detail":
            if key == DETAIL_ANCHOR_ROI:
                return [{"text": "难度选择", "box": [470, 540, 120, 40], "score": 0.99}]
            return []
        return []

    return ocr


class ReturnToDetailModalTest(unittest.TestCase):

    def _run(self, seq):
        page = load_page()
        context = base.FakeContext()
        shots = list(seq)
        diag, fails, _notifies = _fake_diag()

        def shot(ctx):
            return shots.pop(0) if len(shots) > 1 else shots[0]

        saved = base._patch(page, _shot=shot, diag=diag)
        base._patch(page, _ocr_rows=lambda ctx, image, roi: _rows_for(image)(ctx, image, roi))
        try:
            ok = page._return_to_detail(context, None)
        finally:
            base._restore(page, saved)
        return ok, context, fails

    def test_f_remove_dialog_cancel_then_back_reaches_detail(self):
        """f：编队页遇「移除出队伍」弹窗 -> 先取消再返回 -> True。"""

        ok, context, fails = self._run(["dialog", "formation", "detail"])

        self.assertTrue(ok, fails)
        self.assertEqual(
            context.tasker.controller.clicks,
            [CANCEL_POINT, page_back_point()],
            "先点「取消」（放弃撤人）再点返回，不能直接连点返回",
        )

    def test_g_unknown_dialog_zero_blind_clicks(self):
        """g：未知弹窗（有确定/取消但正文不认识）-> 零盲点、返回 False。"""

        ok, context, fails = self._run(["weird"])

        self.assertFalse(ok)
        self.assertEqual(context.tasker.controller.clicks, [], "未知弹窗不许盲点")
        self.assertEqual(len(fails), 1, fails)
        self.assertIn("弹窗", str(fails[0][1].get("actual")) if fails else "")


def page_back_point():
    return (80, 46)


# ------------------------------------------------------------------
# h：候选偏好（有足够无角标候选时不选带角标的）
# ------------------------------------------------------------------

class BadgePreferencePinningTest(unittest.TestCase):

    def test_h_prefer_unbadged_when_enough(self):
        """h：11 名候选里够 2 个无角标 -> 绝不选带 02 的那张。"""

        mod = load_team()
        hits = {"阿尔卑斯": 1, "昆仑·不朽": 7, "幽兰": 6}
        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {7: "02"},
            hits,
            need=2,
            cells=[1, 3],
            faction="",
        )

        self.assertTrue(plan["ok"], plan)
        chosen = [item["name"] for item in plan["chosen"]]
        self.assertEqual(chosen, ["阿尔卑斯", "幽兰"])
        self.assertNotIn("昆仑·不朽", chosen, "带 02 角标（已在第二队）的卡只能是低优先")
        self.assertEqual(plan["stats"]["badged_excluded"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
