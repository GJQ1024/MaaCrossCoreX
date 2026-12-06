# -*- coding: utf-8 -*-
"""P-248：候选卡身份核对改为「帧内名字框优先」的离线测试（agent/lastwar_team.py）。

背景（真机 2026-11-29 22:55，历战试炼 刃齿 阵营换队）：
  慢扫之后候选列表的行与 LIST_TOP 静态网格错开一行，静态 slot 的名字框读到了隔壁卡
  的「等级.10」，于是「候选卡身份不符，拒绝拖拽」直接判整轮换队失败——而那张卡就在
  这一屏，_locate_slot 也是按名字命中的。名字框是当帧 OCR 读出来的，位置跟着卡走，
  帧内按名字命中就应认为身份已确认（仍然是按名字拖，不能变成盲拖）。
"""

import importlib.util
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")


def _load_helper():

    path = os.path.join(TOOLS, "test_lastwar_place_retry.py")
    spec = importlib.util.spec_from_file_location("lastwar_place_retry_helper", path)

    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


HELPER = _load_helper()
load_team_module = HELPER.load_team_module
_Patch = HELPER._Patch
_FakeDiag = HELPER._FakeDiag

NAME_BOX = (783, 315, 82, 22)


class IdentityViaNameBoxTest(unittest.TestCase):
    """静态 slot 读错时，帧内名字框能命中就不该 abort。"""

    def _run(self, box):
        mod = load_team_module()
        mod._reset_swap_state()

        diag = _FakeDiag()
        swipes = []
        seq = [4, 5]

        def _count(context, image):

            if not seq:
                return 5

            return seq.pop(0)

        with _Patch(
            mod,
            diag=diag,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _screencap=lambda ctx: object(),
            _locate_slot=lambda ctx, image, name, allow_filter=True: 8,
            _ensure_card_fully_visible=lambda ctx, name, slot: slot,
            _slot_name=lambda ctx, slot: "等级.10",
            read_team_count=_count,
            read_team_power=lambda ctx, image: None,
            read_place_blocked=lambda ctx, image: False,
            read_roster=lambda ctx: None,
            _find_name_box=lambda ctx, image, name: box,
            _scroll_candidates_to_top=lambda ctx: True,
            _save_frame=lambda ctx, tag: None,
            _locate_slot_from_top=lambda ctx, name: 8,
            _swipe=lambda ctx, sx, sy, tx, ty, *a: swipes.append((sx, sy, tx, ty)),
        ):

            ok = mod._place_candidate(None, "刃齿", 1, set())

        return mod, ok, swipes, diag

    def test_frame_name_box_rescues_static_slot_mismatch(self):

        mod, ok, swipes, diag = self._run(NAME_BOX)

        self.assertTrue(ok, "帧内名字框命中就该继续拖")
        self.assertEqual(len(swipes), 1)
        self.assertEqual(swipes[0][:2], (850, 297), "落点应由名字框反推（783+67, 315-18）")
        self.assertEqual(
            [f["cond"] for f in diag.fails],
            [],
            "不该再报「候选卡身份不符」",
        )

    def test_no_name_box_still_refuses_blind_drag(self):

        mod, ok, swipes, diag = self._run(None)

        self.assertFalse(ok)
        self.assertEqual(swipes, [], "读不出名字框时一次都不许拖")
        self.assertTrue(diag.fails)
        self.assertIn("身份不符", diag.fails[0]["cond"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
