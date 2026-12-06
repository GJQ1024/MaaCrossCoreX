# -*- coding: utf-8 -*-
"""P-249：撤人之后重新筛阵营再拖入（用户 2026-11-29「先拖下，再筛选拉人」）。

背景（真机第 3 轮 23:30 / 23:41）：撤人要进队伍页认人，回到编队页时筛选已被复位成
「全部」、列表也滚过，pin 记的是旧状态，于是「撤人后候选列表里找不到 旋律/裂空」。
修法不是保住旧筛选，而是把顺序改成「撤完再筛」：每次拖入前 _ensure_faction_filter
强制重筛并复核，筛不上就 abort，绝不盲拖。
"""

import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")


def _load_helper():

    path = os.path.join(TOOLS, "test_lastwar_place_retry.py")
    spec = importlib.util.spec_from_file_location("lastwar_rescreen_helper", path)

    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


HELPER = _load_helper()
load_team_module = HELPER.load_team_module
_Patch = HELPER._Patch
_FakeDiag = HELPER._FakeDiag


class EnsureFactionFilterTest(unittest.TestCase):
    """_ensure_faction_filter：清 pin → 重筛 → 复核按钮文案。"""

    def _run(self, apply_ok=True, state="筛选中"):

        mod = load_team_module()
        mod._reset_swap_state()
        mod._SWAP["pinned_faction"] = "气象"

        diag = _FakeDiag()
        calls = {"apply": [], "filter_state": 0}

        def _apply(context, faction):

            calls["apply"].append(faction)
            calls["pinned_at_apply"] = mod._SWAP.get("pinned_faction")

            return apply_ok

        def _state(context, image):

            calls["filter_state"] += 1

            return state

        with _Patch(
            mod,
            _apply_faction_filter=_apply,
            _read_filter_state=_state,
            _screencap=lambda ctx: object(),
            log=HELPER._FakeLog() if hasattr(HELPER, "_FakeLog") else mod.log,
            diag=diag,
        ):

            ok = mod._ensure_faction_filter(object(), "虫洞")

        return mod, diag, calls, ok

    def test_rescreen_success(self):

        mod, diag, calls, ok = self._run()

        self.assertTrue(ok)
        self.assertEqual(calls["apply"], ["虫洞"])
        # 调用 _apply_faction_filter 时 pin 必须已经清空（否则 _apply 会直接沿用旧筛选）
        self.assertIsNone(calls["pinned_at_apply"])
        self.assertEqual(calls["filter_state"], 1)
        self.assertFalse(diag.fails)

    def test_rescreen_not_applied_aborts(self):

        mod, diag, calls, ok = self._run(state="筛选")

        self.assertFalse(ok)
        self.assertEqual(calls["apply"], ["虫洞"])

    def test_rescreen_panel_missing_aborts(self):

        mod, diag, calls, ok = self._run(apply_ok=False)

        self.assertFalse(ok)
        self.assertEqual(calls["filter_state"], 0)

    def test_unreadable_label_is_not_fatal(self):

        mod, diag, calls, ok = self._run(state=None)

        self.assertTrue(ok)
        self.assertEqual(calls["apply"], ["虫洞"])


class PlanOrderTest(unittest.TestCase):
    """_apply_plan：每个格子的顺序必须是 撤人 → 重筛 → 拖入。"""

    def _run(self, faction="虫洞", ensure_ok=True, cell=1):

        mod = load_team_module()
        mod._reset_swap_state()

        diag = _FakeDiag()
        seq = []

        def _clear(context, target, expected=None):

            seq.append(("clear", target))

            return True, "赤夕"

        def _ensure(context, name):

            seq.append(("ensure", name))

            return ensure_ok

        def _place(context, name, target, placed=None):

            seq.append(("place", name, target))

            return True

        def _abort(context, snapshot, changed, cleared, placed=None, **kw):

            seq.append(("abort",))

            return False

        states = ["occupied", "occupied", "empty", "empty", "empty", "empty", "empty", "empty", "empty"]

        with _Patch(
            mod,
            _screencap=lambda ctx: object(),
            _read_board_snapshot=lambda ctx: {"power": 1, "count": 5, "roster": []},
            _write_state=lambda ctx, snap: None,
            read_team_count=lambda ctx, img: 4,
            board_states=lambda img, roi=None, context=None: list(states),
            read_cell_state=lambda img, idx, roi=None, context=None: "occupied",
            _clear_cell=_clear,
            _ensure_faction_filter=_ensure,
            _place_candidate=_place,
            _abort_apply=_abort,
            _save_frame=lambda ctx, tag: None,
            diag=diag,
        ):

            plan = {"chosen": [{"name": "幽兰", "cell": cell}], "reason": "test"}
            ok = mod._apply_plan(object(), plan, faction=faction)

        return mod, diag, seq, ok

    def test_order_is_clear_then_rescreen_then_place(self):

        mod, diag, seq, ok = self._run()

        self.assertTrue(ok)
        kinds = [item[0] for item in seq]
        self.assertEqual(kinds, ["clear", "ensure", "place"])
        self.assertEqual(seq[1], ("ensure", "虫洞"))
        self.assertEqual(seq[2], ("place", "幽兰", 1))

    def test_rescreen_failure_aborts_before_drag(self):

        mod, diag, seq, ok = self._run(ensure_ok=False)

        self.assertFalse(ok)
        kinds = [item[0] for item in seq]
        self.assertEqual(kinds, ["clear", "ensure", "abort"])
        self.assertTrue(any("重筛阵营失败" in item["cond"] for item in diag.fails))

    def test_missing_faction_still_places(self):

        mod, diag, seq, ok = self._run(faction="")

        self.assertTrue(ok)
        kinds = [item[0] for item in seq]
        self.assertEqual(kinds, ["clear", "place"])


if __name__ == "__main__":
    unittest.main(verbosity=2)