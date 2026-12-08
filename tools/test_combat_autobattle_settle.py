# -*- coding: utf-8 -*-
"""战斗纠正闸：结算页提前退出（2026-11-29 真机空等 65 秒 × 2 的回归）。

真机证据：11:51:13 的帧 115113-055.png 已经是「战斗胜利 量产型防卫用机兵-困难」，
combat.autobattle 仍在 11:52:16、11:53:22 各报一次「战斗 HUD 未确认：65 秒内…」。
结算页上没有自动战斗 HUD，颜色与 AutoOff 判据永远不可能成立——本用例盯的是
「看到结算页就立刻放行，不点、不失败」，以及「看不到结算页仍然按原逻辑等预算」。
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "agent"


class _AnalyzeResult:
    def __init__(self, box=None, detail=None):
        self.box = box
        self.detail = detail


class _StubCustomRecognition:
    AnalyzeResult = _AnalyzeResult


class _ActionStopped(Exception):
    pass


def _install_stubs():
    """只桩 maa 与 stop_guard 两个依赖，不碰真 AgentServer。"""
    maa = types.ModuleType("maa")
    maa_cr = types.ModuleType("maa.custom_recognition")
    maa_cr.CustomRecognition = _StubCustomRecognition
    maa.custom_recognition = maa_cr
    guard = types.ModuleType("stop_guard")
    guard.ActionStopped = _ActionStopped
    guard.ensure_running = lambda context: None
    stubs = {
        "maa": maa,
        "maa.custom_recognition": maa_cr,
        "stop_guard": guard,
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    return saved


def _restore(saved):
    for name, old in saved.items():
        if old is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = old


_MODULE = None


def _module():
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    saved = _install_stubs()
    try:
        spec = importlib.util.spec_from_file_location(
            "_p242_combat_autobattle", AGENT_DIR / "combat_autobattle.py"
        )
        if spec is None or not (AGENT_DIR / "combat_autobattle.py").exists():
            raise AssertionError("缺 agent/combat_autobattle.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    finally:
        _restore(saved)
    _MODULE = module
    return module


class _Rd:
    def __init__(self, hit, box=None):
        self.hit = bool(hit)
        self.best_result = types.SimpleNamespace(box=list(box)) if box else None


class _Controller:
    def __init__(self, image):
        self.image = image
        self.clicks = []

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return self

    def post_screencap(self):
        return self

    def wait(self):
        return self

    def get(self):
        return self.image


class _Ctx:
    """run_recognition 按 expected 文案判命中：只认 hits 里登记的词。"""

    def __init__(self, hits=None, image=None):
        self.hits = dict(hits or {})
        self.calls = []
        self.controller = _Controller(
            image if image is not None else np.zeros((720, 1280, 3), dtype=np.uint8)
        )
        self.tasker = types.SimpleNamespace(controller=self.controller)

    def run_recognition(self, name, image=None, pipeline_override=None):
        node = (pipeline_override or {}).get(name, {})
        self.calls.append((name, list(node.get("expected") or [])))
        for word in node.get("expected") or []:
            if word in self.hits:
                return _Rd(True, self.hits[word])
        return _Rd(False)


class _Argv:
    def __init__(self, image):
        self.image = image
        self.custom_recognition_param = {"expected": "on"}


class SettleExitTest(unittest.TestCase):
    def setUp(self):
        self.mod = _module()
        self._saved = (
            self.mod.CONFIRM_BUDGET_SEC,
            self.mod.CONFIRM_FRAME_GAP_SEC,
            self.mod.IDLE_FRAME_GAP_SEC,
            self.mod.SETTLE_LOG_GAP_SEC,
        )
        self.mod.reset_hud_clock()
        self.mod._SETTLE_LOGGED = None

    def tearDown(self):
        (
            self.mod.CONFIRM_BUDGET_SEC,
            self.mod.CONFIRM_FRAME_GAP_SEC,
            self.mod.IDLE_FRAME_GAP_SEC,
            self.mod.SETTLE_LOG_GAP_SEC,
        ) = self._saved
        self.mod._SETTLE_LOGGED = None

    def test_victory_page_declines_hit_without_click(self):
        """结算页 → 本闸返回 None（不认领命中），点结算页交给主链结算节点。"""
        ctx = _Ctx({"战斗胜利": [13, 13, 400, 147]})
        rec = self.mod.CombatAutoStateRecognition()
        with self.assertLogs("combat.autobattle", level="INFO") as logs:
            result = rec.analyze(ctx, _Argv(ctx.controller.image))
        self.assertIsNone(result, "结算页不许被自动战斗闸认领（认领会 [JumpBack] 热循环）")
        self.assertIn("结算页命中", "\n".join(logs.output))
        self.assertIn("victory", "\n".join(logs.output))
        self.assertEqual(ctx.controller.clicks, [], "结算页上不许再点自动战斗开关")

    def test_defeat_page_declines_hit(self):
        for defeat_text in ("战斗失败", "战斗实败"):
            with self.subTest(text=defeat_text):
                self.mod._SETTLE_LOGGED = None
                ctx = _Ctx({defeat_text: [42, 39, 332, 92]})
                rec = self.mod.CombatAutoStateRecognition()
                result = rec.analyze(ctx, _Argv(ctx.controller.image))
                self.assertIsNone(result)
                self.assertEqual(ctx.controller.clicks, [])

    def test_settle_log_is_throttled(self):
        """同一场结算反复判到，日志 5 秒只允许一行（真机热循环刷了 90+ 行）。"""
        self.mod.SETTLE_LOG_GAP_SEC = 5.0
        ctx = _Ctx({"战斗胜利": [13, 13, 400, 147]})
        rec = self.mod.CombatAutoStateRecognition()
        with self.assertLogs("combat.autobattle", level="INFO") as logs:
            for _ in range(5):
                self.assertIsNone(rec.analyze(ctx, _Argv(ctx.controller.image)))
        settle_lines = [l for l in logs.output if "结算页命中" in l]
        self.assertEqual(len(settle_lines), 1, "结算日志必须节流成一行")

    def test_settle_check_precedes_hud_wait(self):
        """先判结算页：第一轮识别就该问结算 ROI，而不是先等 HUD。"""
        ctx = _Ctx({"战斗胜利": [13, 13, 400, 147]})
        rec = self.mod.CombatAutoStateRecognition()
        rec.analyze(ctx, _Argv(ctx.controller.image))
        first_node = ctx.calls[0][0]
        self.assertEqual(first_node, self.mod.SETTLE_NODE)
        self.assertIn("战斗胜利", ctx.calls[0][1])

    def test_no_settle_page_keeps_old_budget_behaviour(self):
        """既没有 HUD 也没有结算页时，仍然按原逻辑耗尽预算再报错（不静默成功）。"""
        self.mod.CONFIRM_BUDGET_SEC = 0.3
        self.mod.CONFIRM_FRAME_GAP_SEC = 0.05
        self.mod.IDLE_FRAME_GAP_SEC = 0.05
        ctx = _Ctx({})
        rec = self.mod.CombatAutoStateRecognition()
        with self.assertLogs("combat.autobattle", level="ERROR") as logs:
            result = rec.analyze(ctx, _Argv(ctx.controller.image))
        self.assertIsNone(result)
        joined = "\n".join(logs.output)
        self.assertIn("战斗 HUD 未确认", joined)
        self.assertNotIn("战斗已结束", joined)


if __name__ == "__main__":
    unittest.main()
