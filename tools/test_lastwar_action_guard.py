# -*- coding: utf-8 -*-
"""P-240 历战换人：动作层「异常不得冒充成功」+ 未定义名防线（离线测试）。

背景（2026-11-29 03:59 真机）：`_reset_faction_filter` 用了从未定义的
`FILTER_SETTLE`，抛 NameError；MaaFW 的 ctypes 回调把异常吞掉并返回
`ret=true`，动作被判 Succeeded，而上层 team_request 读到计划阶段就写好的
`ok=True`，于是「换队没做」被当成就绪 —— 后面节点空转 20s 才报失败。

本测试锁四件事：
  1. `FILTER_SETTLE` 已定义且为正数；
  2. 模块里没有未定义的名字（AST 扫描，防同类回归）；
  3. `LastwarTeamAction.run` 把异常转成 False + 留痕，而不是冒成功；
  4. `ok=True` 只在换人 + 退出都成功后写进 last_result()（计划阶段不许写）。

复用 tools/test_lastwar_team.py 的 maa stub / FakeContext / _patch。
"""

import ast
import builtins
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402

MODULE_PATH = os.path.join(ROOT, "agent", "lastwar_team.py")


def load_team():
    return base.load_team_module()


def _fake_diag(fails):
    return types.SimpleNamespace(
        fail=lambda *a, **k: fails.append((a, k)),
        notify=lambda *a, **k: None,
        stage=lambda *a, **k: None,
        done=lambda *a, **k: None,
    )


def _plan_ok_env(mod, apply_plan, leave_formation=None, fails=None):
    """把 handle_request 铺到「计划已出 → 执行」这一步，其余全桩掉。"""

    return base._patch(
        mod,
        _screencap=lambda ctx: "frame.png",
        _enter_formation=lambda ctx, image: (True, image, ""),
        _apply_faction_filter=lambda ctx, faction: True,
        _read_candidates=lambda ctx, image: ({}, []),
        pick_candidates=lambda *a, **k: {
            "ok": True,
            "reason": "已选 2 人：阿尔卑斯(格2)",
            "chosen": [],
            "stats": {},
        },
        _apply_plan=apply_plan,
        _leave_formation=leave_formation or (lambda ctx: True),
        diag=_fake_diag(fails if fails is not None else []),
    )


class UndefinedNameTest(unittest.TestCase):

    def test_filter_settle_defined(self):

        mod = load_team()

        value = getattr(mod, "FILTER_SETTLE", None)

        self.assertIsNotNone(value, "FILTER_SETTLE 必须定义（真机 NameError 的根因）")
        self.assertIsInstance(value, float)
        self.assertGreater(value, 0)

    def test_no_undefined_globals(self):

        with open(MODULE_PATH, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())

        self.assertEqual(_undefined_names(tree), {}, "存在未定义的名字（同类回归）")


class ActionGuardTest(unittest.TestCase):

    def test_run_converts_exception_to_failure(self):

        mod = load_team()
        mod.take_request()

        fails = []
        saved = base._patch(
            mod,
            handle_request=mock_raise(RuntimeError("boom: FILTER_SETTLE")),
            diag=_fake_diag(fails),
        )

        try:
            ok = mod.LastwarTeamAction().run(base.FakeContext(), _Argv({"faction": "山脉"}))
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok, "异常必须judged为失败，不许冒成功")
        self.assertTrue(fails, "异常要留 diag.fail 痕迹")
        last = mod.last_result()
        self.assertFalse(last.get("ok"))
        self.assertIn("异常", last.get("reason", ""))

    def test_plan_phase_does_not_write_ok(self):

        mod = load_team()
        mod.take_request()

        seen = {}

        def apply_plan(ctx, plan, faction=None):

            seen["last"] = mod.last_result()

            return False

        saved = _plan_ok_env(mod, apply_plan)

        try:
            ok = mod.handle_request(base.FakeContext(), _Argv({"faction": "山脉", "cells": [1, 5], "need": 2}))
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok)
        self.assertFalse(
            seen["last"].get("ok"),
            "执行前 last_result() 不能是 ok=True（真机就是这样把失败当成就绪）",
        )

    def test_success_writes_ok_after_apply(self):

        mod = load_team()
        mod.take_request()

        seen = {}

        def apply_plan(ctx, plan, faction=None):

            seen["during"] = mod.last_result()

            return True

        saved = _plan_ok_env(mod, apply_plan)

        try:
            ok = mod.handle_request(base.FakeContext(), _Argv({"faction": "山脉", "cells": [1, 5], "need": 2}))
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok)
        self.assertFalse(seen["during"].get("ok"), "apply 期间还不能算成功")
        self.assertTrue(mod.last_result().get("ok"), "全部成功后才写 ok=True")


def _undefined_names(tree):
    """返回 {未定义名: 首次行号}；带作用域（函数参数/局部赋值/推导式变量都算定义）。"""

    defined = set(dir(builtins))

    for node in ast.walk(tree):

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)

        elif isinstance(node, ast.Assign):

            for target in node.targets:

                for name in ast.walk(target):

                    if isinstance(name, ast.Name):
                        defined.add(name.id)

        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            defined.add(node.target.id)

        elif isinstance(node, (ast.Import, ast.ImportFrom)):

            for alias in node.names:
                defined.add(alias.asname or alias.name.split(".")[0])

    missing = {}

    class Visitor(ast.NodeVisitor):

        def __init__(self):

            self.scopes = [set(defined)]

        def _function(self, node):

            local = set(arg.arg for arg in node.args.args + node.args.kwonlyargs)

            if node.args.vararg:
                local.add(node.args.vararg.arg)

            if node.args.kwarg:
                local.add(node.args.kwarg.arg)

            for inner in ast.walk(node):

                if isinstance(inner, ast.Name) and isinstance(inner.ctx, (ast.Store, ast.Del)):
                    local.add(inner.id)

                if isinstance(inner, (ast.Import, ast.ImportFrom)):

                    for alias in inner.names:
                        local.add(alias.asname or alias.name.split(".")[0])

                if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and inner is not node:
                    local.add(inner.name)

                if isinstance(inner, ast.ExceptHandler) and inner.name:
                    local.add(inner.name)

                if isinstance(inner, ast.Lambda):
                    local.update(arg.arg for arg in inner.args.args)

                if isinstance(inner, ast.comprehension):

                    for target in ast.walk(inner.target):

                        if isinstance(target, ast.Name):
                            local.add(target.id)

            self.scopes.append(local)

            for child in ast.iter_child_nodes(node):
                self.visit(child)

            self.scopes.pop()

        visit_FunctionDef = _function
        visit_AsyncFunctionDef = _function

        def visit_Name(self, node):

            if isinstance(node.ctx, ast.Load) and node.id != "__file__":

                if not any(node.id in scope for scope in reversed(self.scopes)):
                    missing.setdefault(node.id, node.lineno)

    Visitor().visit(tree)

    return missing


def mock_raise(exc):

    def _raise(*a, **k):
        raise exc

    return _raise


class _Argv(object):
    def __init__(self, custom_action_param):

        self.custom_action_param = custom_action_param


if __name__ == "__main__":
    unittest.main()
