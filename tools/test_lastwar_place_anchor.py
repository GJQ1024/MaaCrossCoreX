# -*- coding: utf-8 -*-
"""P-246：占 2 格角色的拖拽锚点（agent/lastwar_team.py）的离线测试。

背景（真机 2026-11-29 05:44）：计划里「天丛云·山脉」→ 格6 连拖 3 次都没反应
（上阵数不涨、无 toast、格6 一直空）。它在 `agent/characters.json` 里没有记录，
宽度按 1 格规划；但面板里 2 格角色是竖向占位（波塞冬 = 格2+格5），拖到「下方被占」
的目标格时第二格放不进去 ⇒ 静默失败。修法：同一格重拖 PLACE_TRIES 次仍无反应时，
改用「正上方那格」当锚点，footprint 正好覆盖 {上方格, 目标格}。
"""

import importlib.util
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
MODULE_PATH = os.path.join(AGENT, "lastwar_team.py")


def _install_maa_stub():

    if "maa" in sys.modules and getattr(sys.modules["maa"], "_p246_stub", False):
        return

    maa = types.ModuleType("maa")
    maa._p246_stub = True

    class _Job(object):

        def wait(self):
            return self

        def get(self):
            return None

    class _Resource(object):

        def __init__(self, *a, **k):
            pass

        def override_pipeline(self, *a, **k):
            return True

    maa.Resource = _Resource
    maa.Job = _Job

    custom_action = types.ModuleType("maa.custom_action")
    context_mod = types.ModuleType("maa.context")
    tasker_mod = types.ModuleType("maa.tasker")
    controller_mod = types.ModuleType("maa.controller")
    resource_mod = types.ModuleType("maa.resource")
    vision_mod = types.ModuleType("maa.vision")

    class CustomAction(object):

        class RunArg(object):
            pass

        def run(self, context, argv):
            raise NotImplementedError

    custom_action.CustomAction = CustomAction
    context_mod.Context = object
    tasker_mod.Tasker = object
    controller_mod.Controller = object
    resource_mod.Resource = _Resource
    vision_mod.Job = _Job

    maa.custom_action = custom_action
    maa.context = context_mod
    maa.tasker = tasker_mod
    maa.controller = controller_mod
    maa.resource = resource_mod
    maa.vision = vision_mod

    sys.modules["maa"] = maa
    sys.modules["maa.custom_action"] = custom_action
    sys.modules["maa.context"] = context_mod
    sys.modules["maa.tasker"] = tasker_mod
    sys.modules["maa.controller"] = controller_mod
    sys.modules["maa.resource"] = resource_mod
    sys.modules["maa.vision"] = vision_mod


def load_team_module():

    _install_maa_stub()

    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)

    spec = importlib.util.spec_from_file_location("lastwar_team_p246", MODULE_PATH)

    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % MODULE_PATH)

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


class _FakeDiag(object):

    def __init__(self):

        self.fails = []
        self.infos = []

    def fail(self, cond, actual=None, expect=None, **kw):

        self.fails.append({"cond": cond, "actual": actual, "expect": expect})

    def info(self, *a, **k):
        pass

    def warning(self, *a, **k):
        pass

    def stage(self, *a, **k):
        pass

    def done(self, *a, **k):
        pass


class _Patch(object):

    def __init__(self, mod, **kw):

        self.mod = mod
        self.kw = kw
        self.saved = {}

    def __enter__(self):

        for name, value in self.kw.items():

            self.saved[name] = getattr(self.mod, name)
            setattr(self.mod, name, value)

        return self

    def __exit__(self, *exc):

        for name, value in self.saved.items():
            setattr(self.mod, name, value)

        return False


class PlaceAnchorsTest(unittest.TestCase):
    """place_anchors 只往上一格、不出九宫格、不跨列。"""

    def test_second_row_and_below_has_anchor_above(self):

        mod = load_team_module()

        self.assertEqual(mod.place_anchors(4), [4, 1])
        self.assertEqual(mod.place_anchors(5), [5, 2])
        self.assertEqual(mod.place_anchors(8), [8, 5])

    def test_first_row_has_no_anchor_above(self):

        mod = load_team_module()

        self.assertEqual(mod.place_anchors(0), [0])
        self.assertEqual(mod.place_anchors(1), [1])
        self.assertEqual(mod.place_anchors(2), [2])

    def test_anchor_never_crosses_column(self):

        mod = load_team_module()

        for cell in range(9):

            for anchor in mod.place_anchors(cell):
                self.assertGreaterEqual(anchor, 0)
                self.assertLess(anchor, 9)
                self.assertEqual(anchor % 3, cell % 3)

    def test_cell_columns_is_three(self):

        mod = load_team_module()

        self.assertEqual(mod.CELL_COLUMNS, 3)


class AnchorFallbackTest(unittest.TestCase):
    """包装器：只有「重拖也没反应」才换锚点；确定性拒绝不换。"""

    def _run(self, once):

        mod = load_team_module()
        mod._reset_swap_state()

        diag = _FakeDiag()
        calls = []

        def _once(context, name, cell, placed=None, anchor=None):

            calls.append(anchor)
            return once(mod, anchor, cell)

        with _Patch(
            mod,
            diag=diag,
            time=types.SimpleNamespace(sleep=lambda seconds: None),
            _place_candidate_once=_once,
            _save_frame=lambda ctx, tag: None,
        ):

            ok = mod._place_candidate(None, "天丛云·山脉", 5, set())

        return mod, ok, calls, diag

    def test_retry_exhausted_switches_to_anchor_above(self):

        cell = 5
        gate = cell - load_team_module().CELL_COLUMNS

        def once(mod, anchor, cell_):

            if anchor == gate:
                return True

            mod._SWAP["place_retry"] = True
            return False

        mod, ok, calls, diag = self._run(once)

        self.assertTrue(ok)
        self.assertEqual(calls, [cell] * mod.PLACE_TRIES + [gate])
        self.assertEqual(diag.fails, [])

    def test_deterministic_failure_does_not_switch_anchor(self):

        def once(mod, anchor, cell_):

            return False

        mod, ok, calls, diag = self._run(once)

        self.assertFalse(ok)
        self.assertEqual(calls, [5])
        self.assertEqual(diag.fails, [])

    def test_both_anchors_exhausted_reports_once(self):

        def once(mod, anchor, cell_):

            mod._SWAP["place_retry"] = True
            return False

        mod, ok, calls, diag = self._run(once)

        self.assertFalse(ok)
        self.assertEqual(calls, [5] * mod.PLACE_TRIES + [2] * mod.PLACE_TRIES)
        self.assertEqual(len(diag.fails), 1)
        self.assertIn("连拖", diag.fails[0]["cond"])
        self.assertIn("占 2 格", diag.fails[0]["actual"])


class SourceContractTest(unittest.TestCase):

    def _source(self):

        with open(MODULE_PATH, "r", encoding="utf-8") as handle:
            return handle.read()

    def test_once_accepts_anchor(self):

        self.assertIn(
            "def _place_candidate_once(context, name, cell, placed=None, anchor=None):",
            self._source(),
        )

    def test_drag_target_uses_anchor(self):

        self.assertIn("grid_centers()[cell if anchor is None else anchor]", self._source())

    def test_wrapper_iterates_anchors(self):

        source = self._source()

        self.assertIn("for anchor in place_anchors(cell):", source)
        self.assertIn("anchor=anchor", source)

    def test_no_duplicate_definition_left(self):

        source = self._source()

        for name in (
            "def _identify_removed_from_team_page(",
            "def _reset_faction_filter(",
            "def _confirm_remove_dialog(",
            "def _clear_cell(",
        ):
            self.assertEqual(source.count(name), 1, name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
