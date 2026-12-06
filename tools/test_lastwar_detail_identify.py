# -*- coding: utf-8 -*-
"""P-269：撤人前先点格子进详情页读名字（离线，桩掉模板匹配与 OCR）。

真机背景（2026-11-30 22:05，D:/Trae-CN/MAA/.tmp/p253/run_p268_main2.txt）：
撤 格6 后「改用队伍页名单 diff 认人」，5 个名字槽只读出 3 个（洛贝拉、瑞泽、赤夕），
diff 变成 2 人 -> 认不出撤掉的是谁 -> 换队中断、队伍留在 4/5。

真机探针（23:46–00:05，.tmp/p269/probe*.log）证明另一条路可用：点格子 -> 卡旁操作栏
最上面是「详情」 -> 点进去整屏名字（字号最大） -> OCR 左上名字 -> 系统 BACK 回编队页。
图标位置随列/行变化，所以按钮位置必须模板匹配（lastwar/cell_detail_icon.png，33x35）。

本文件不连设备：TemplateMatch 与 OCR 都从 FakeContext.run_recognition 返回。
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402


class _Item(object):

    def __init__(self, text=None, box=None, score=0.0):
        self.text = text
        self.box = box
        self.score = score
        if box:
            self.x, self.y, self.width, self.height = box


class _Result(object):

    def __init__(self, best, all_results):
        self.best_result = best
        self.all_results = list(all_results)


class _Controller(object):

    def __init__(self):
        self.keys = []

    def post_press_key(self, key):
        self.keys.append(key)
        return self

    def wait(self):
        return self


class _Ctx(object):
    """run_recognition 同时服务 TemplateMatch（详情图标）与 OCR（详情页名字）。"""

    def __init__(self, icon=(289, 336, 33, 35), rows=None, icon_after_back=None):
        self.icon = icon
        self.icon_after_back = icon_after_back
        self.rows = rows or {}
        self.clicks = []
        self.back_count = 0
        self.controller = _Controller()
        self.tasker = type("T", (), {"controller": self.controller})()

    def click(self, x, y):
        self.clicks.append((int(x), int(y)))

    def run_recognition(self, node, image, pipeline_override=None):
        cfg = (pipeline_override or {}).get(node) or {}

        if cfg.get("recognition") == "TemplateMatch":
            icon = self.icon

            if self.back_count and self.icon_after_back is not None:
                icon = self.icon_after_back

            if not icon:
                return _Result(None, [])

            return _Result(_Item(box=icon, score=0.98), [_Item(box=icon, score=0.98)])

        roi = tuple(cfg.get("roi") or ())
        items = [_Item(text=t, box=b, score=0.95) for t, b in (self.rows.get(roi) or [])]

        return _Result(items[0] if items else None, items)


def _noop(*_a, **_k):
    return None


class DetailIdentifyTest(unittest.TestCase):

    def setUp(self):
        self.mod = base.load_team_module()
        self.mod._SWAP.clear()

    def _patch(self, ctx, **extra):
        kw = dict(
            _screencap=lambda context: object(),
            _click=lambda context, x, y: ctx.click(x, y),
            _save_frame=_noop,
            read_cell_state=lambda image, cell, context=None: "occupied",
            _back_from_detail=self._fake_back(ctx),
        )
        kw.update(extra)
        return base._patch(self.mod, **kw)

    def _fake_back(self, ctx):
        def _back(context):
            ctx.back_count += 1

        return _back

    def test_identify_reads_name_on_detail_page(self):
        ctx = _Ctx(
            icon=(289, 336, 33, 35),
            rows={(40, 118, 240, 120): [("裂空", (60, 140, 80, 40))]},
            icon_after_back=None,
        )
        saved = self._patch(ctx)
        try:
            name = self.mod.identify_cell_by_detail(ctx, 1, ["裂空"])
        finally:
            base._restore(self.mod, saved)

        self.assertEqual(name, "裂空")
        cx, cy = self.mod.grid_centers()[1]
        self.assertEqual(ctx.clicks[0], (int(cx), int(cy)))
        # 详情按钮中心 = 模板框中心（289+16, 336+17）
        self.assertIn((305, 353), ctx.clicks)
        self.assertEqual(ctx.back_count, 1)

    def test_missing_icon_returns_none_without_back(self):
        ctx = _Ctx(icon=None)
        saved = self._patch(ctx)
        try:
            name = self.mod.identify_cell_by_detail(ctx, 1, ["裂空"])
        finally:
            base._restore(self.mod, saved)

        self.assertIsNone(name)
        self.assertEqual(ctx.back_count, 0)
        cx, cy = self.mod.grid_centers()[1]
        # 每次失败都会再点一次同格取消选中，所以两轮共 4 次点击，全部落在格心上。
        self.assertEqual(ctx.clicks, [(int(cx), int(cy))] * (self.mod.DETAIL_IDENTIFY_TRIES * 2))

    def test_expected_names_match_returns_original(self):
        ctx = _Ctx(rows={(40, 118, 240, 120): [("没收录甲", (60, 140, 80, 40))]})
        saved = self._patch(ctx)
        try:
            name = self.mod.identify_cell_by_detail(ctx, 1, ["没收录甲"])
        finally:
            base._restore(self.mod, saved)

        self.assertEqual(name, "没收录甲")

    def test_ascii_name_is_not_accepted(self):
        ctx = _Ctx(
            rows={
                (40, 118, 240, 120): [("CINNABAR", (60, 140, 120, 30))],
                (26, 100, 340, 160): [],
            }
        )
        saved = self._patch(ctx)
        try:
            name = self.mod.identify_cell_by_detail(ctx, 1, [])
        finally:
            base._restore(self.mod, saved)

        self.assertIsNone(name)

    def test_noisy_row_is_split(self):
        candidates = self.mod._detail_name_candidates("瑞泽、无标签")
        self.assertIn("瑞泽", candidates)
        self.assertNotIn("无标签", candidates)
        self.assertEqual(self.mod._detail_name_candidates("无标签"), ["无标签"])

    def test_unresolved_name_is_registered_for_recognition_only(self):
        # 真机格8 的「瑞泽」两表都没有；unresolved 登记后能认人，但不属于任何阵营。
        self.assertEqual(self.mod.resolve_character_name("瑞泽"), "瑞泽")
        self.assertIsNone(self.mod.faction_of("瑞泽"))

    def test_clear_cell_uses_detail_name_without_team_page(self):
        ctx = _Ctx()
        saved = self._patch(
            ctx,
            identify_cell_by_detail=lambda context, cell, names=None: "裂空",
            read_cell_state=lambda image, cell, context=None: "empty",
            _swipe=_noop,
            _confirm_remove_dialog=lambda context, image: "closed",
            _identify_removed_from_team_page=_raise,
        )
        try:
            ok, name = self.mod._clear_cell(ctx, 6, ["裂空"], True)
        finally:
            base._restore(self.mod, saved)

        self.assertTrue(ok)
        self.assertEqual(name, "裂空")


def _raise(*_a, **_k):
    raise AssertionError("认出名字后不该再退队伍页做名单 diff")


if __name__ == "__main__":
    unittest.main()
