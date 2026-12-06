# -*- coding: utf-8 -*-
"""P-218 离线回归：竞技场战斗超时看门狗「抢跑」+ 撤退链缺结算页守卫。

实机证据（2026-11-26 17:16:35 run，总管已核实）：
- `dist/B/logs/agent-20261126.log:49` 17:18:28.866 看门狗触发（HUD 首现后 60s 未结算），
  第 1/2 次主动撤退；:52 点暂停 (1215,53)；:53「暂停菜单未确认」；:56「撤退链走完仍退不出去」。
- `dist/B/screenshots/2026-11-26/竞技场/171832-254.png` 却是 **17:18:32 的「战斗胜利」结算页**
  （比看门狗晚 3.4s）⇒ 战斗其实打赢了：看门狗在胜利页出现前 3.4s 就撤退，撤退链又在
  胜利页上找「暂停菜单」，当然找不到，最后 abort 重启游戏并把任务判失败。

本文件钉住四条（改回旧行为即红）：
1. 默认看门狗 >= 120s（实机一场 60–90s，60s 太紧）；可用 ARENA_BATTLE_WATCHDOG_SEC 覆盖，
   非法值（0/负数/非数字）必须回落到默认值；
2. 当前帧已在结算页（胜利/失败/奖励）时，撤退入口直接放行：不点暂停、不抓第二帧、
   不走 _retreat_abort，watchdog_armed=False、decision=evaluate（让 Pipeline 走结算链）；
3. 非结算页仍走原撤退链（点暂停 -> 找不到暂停菜单 -> abort），不是把撤退关掉；
4. 进 _retreat_abort 之前必须**再抓一帧重判结算页**：3 秒窗口内页面变成胜利页时不重启游戏，
   而是放行给结算链（用假 context 记录「点击/截图」调用顺序来证明这一帧真的取了）。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock


TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TOOLS_DIR)
AGENT_DIR = os.path.join(REPO_ROOT, "agent")

WATCHDOG_ENV = "ARENA_BATTLE_WATCHDOG_SEC"
SETTLEMENT_TAGS = ("victory", "defeat", "reward")


def _install_maa_stub():
    """arena_pipeline 顶部 import maa；离线测试用魔法属性桩顶替（同 test_jdc_* 惯例）。"""
    if "maa" in sys.modules:
        return

    class _Meta(type):
        def __getattr__(cls, name):
            if name.startswith("__"):
                raise AttributeError(name)
            stub = type(name, (), {})
            setattr(cls, name, stub)
            return stub

    def make(name):
        return _Meta(name, (), {})

    maa = types.ModuleType("maa")
    sys.modules["maa"] = maa
    for full, attr in (
        ("maa.custom_recognition", "CustomRecognition"),
        ("maa.custom_action", "CustomAction"),
        ("maa.context", "Context"),
        ("maa.tasker", "Tasker"),
        ("maa.resource", "Resource"),
        ("maa.event", "Event"),
    ):
        module = types.ModuleType(full)
        setattr(module, attr, make(attr))
        sys.modules[full] = module
        setattr(maa, full.split(".")[1], module)


_MODULE = None


def arena_module():
    """加载 agent/arena_pipeline.py（只需加载一次；_SESSION 由用例自己清空）。"""
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    _install_maa_stub()
    if AGENT_DIR not in sys.path:
        sys.path.insert(0, AGENT_DIR)
    spec = importlib.util.spec_from_file_location(
        "arena_pipeline_watchdog_under_test", os.path.join(AGENT_DIR, "arena_pipeline.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _MODULE = module
    return module


# --- 假设备 -----------------------------------------------------------------


class _FakeImage:
    """够用的假帧：只要 shape / tobytes（_click_1280 与 _same_frame 只用这两个）。"""

    def __init__(self, tag):
        self.tag = tag
        self.shape = (720, 1280, 3)

    def tobytes(self):
        return self.tag.encode("utf-8")


class _Result:
    def wait(self):
        return self

    def get(self):
        return ""


class _FakeController:
    def __init__(self, context):
        self.context = context

    def post_click(self, x, y):
        self.context.clicks.append((x, y))
        self.context.events.append(("click", (x, y)))
        return _Result()

    def post_shell(self, *args, **kwargs):
        self.context.events.append(("shell", args))
        return _Result()


class _FakeTasker:
    def __init__(self, context):
        self.controller = _FakeController(context)


class _FakeContext:
    """假 context：截图与点击都计数，事件按发生顺序记进 events。"""

    def __init__(self, pages):
        self.pages = list(pages)
        self.shots = 0
        self.clicks = []
        self.events = []
        self.recognitions = []
        self.tasker = _FakeTasker(self)

    def screencap(self):
        tag = self.pages[min(self.shots, len(self.pages) - 1)]
        self.shots += 1
        self.events.append(("shot", tag))
        return _FakeImage(tag)

    def run_recognition(self, name, image, pipeline_override=None):
        self.recognitions.append(name)
        return None  # 暂停菜单/退出弹窗一律不命中，走「找不到菜单」分支


class _FakeEngine:
    def __init__(self, context, arena_list=False):
        self.context = context
        self.arena_list = arena_list
        self.clicked_nodes = []

    def _shot(self, context):
        return context.screencap()

    def _is_victory_page(self, ctx, img):
        return img.tag == "victory"

    def _is_defeat_page(self, ctx, img):
        return img.tag == "defeat"

    def _is_reward_page(self, ctx, img, allow_color_fallback=False):
        return img.tag == "reward"

    def _is_arena_list(self, ctx, img):
        return self.arena_list or img.tag == "arena"

    def _counter_current(self, *args, **kwargs):
        return 3

    def _click_node(self, ctx, name):
        self.clicked_nodes.append(name)
        return True


class _FakeTime:
    """替掉 arena_pipeline 里的 time：sleep 不真睡，只推进逻辑时钟。"""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self):
        return self.now

    def time(self):
        return 1700000000.0 + self.now


def _fresh_session(module, **extra):
    module._SESSION.clear()
    module._SESSION.update({
        "watchdog_armed": True,
        "battle_deadline": None,
        "decision": "retreat",
        "retreats": 1,
        "restarts": 0,
        "victory_seen": False,
        "reward_seen": False,
        "pending_result": None,
        "hud_first_seen": None,
    })
    module._SESSION.update(extra)


def run_retreat(module, pages, *, arena_list=False):
    """跑一次 _retreat_battle，返回可核对的现场。"""
    context = _FakeContext(pages)
    engine = _FakeEngine(context, arena_list=arena_list)
    _fresh_session(module)
    fake_time = _FakeTime()
    restarts = []

    def _restart(_context):
        restarts.append(1)
        return True

    with mock.patch.object(module, "time", fake_time), \
            mock.patch.object(module, "_restart_game", _restart):
        ok = module._retreat_battle(context, engine)
    return SimpleNamespace(
        ok=ok,
        context=context,
        engine=engine,
        restarts=len(restarts),
        session=dict(module._SESSION),
        sleeps=fake_time.sleeps,
    )


class ArenaWatchdogTest(unittest.TestCase):

    def setUp(self):
        self.module = arena_module()
        _fresh_session(self.module)
        os.environ.pop(WATCHDOG_ENV, None)

    def tearDown(self):
        os.environ.pop(WATCHDOG_ENV, None)
        self.module._SESSION.clear()

    # 1 ---------------------------------------------------------------
    def test_01_default_watchdog_is_at_least_120s(self):
        module = self.module
        self.assertGreaterEqual(
            module.BATTLE_WATCHDOG_SEC, 120,
            "看门狗默认值仍 <120s：实机一场 60–90s，60s 会在胜利页出现前抢跑（P-218）",
        )
        _fresh_session(module, hud_first_seen=1000.0)
        self.assertAlmostEqual(
            module._watchdog_deadline(),
            1000.0 + module.BATTLE_WATCHDOG_SEC,
            msg="_watchdog_deadline 必须按（HUD 首现 + 看门狗秒数）计算",
        )

    # 1b --------------------------------------------------------------
    def test_02_watchdog_env_override(self):
        module = self.module
        self.assertEqual(module._watchdog_sec(), module.BATTLE_WATCHDOG_SEC)
        with mock.patch.dict(os.environ, {WATCHDOG_ENV: "150"}):
            self.assertEqual(module._watchdog_sec(), 150)
            _fresh_session(module, hud_first_seen=100.0)
            self.assertAlmostEqual(module._watchdog_deadline(), 250.0)
        for bad in ("abc", "0", "-5", ""):
            with mock.patch.dict(os.environ, {WATCHDOG_ENV: bad}):
                self.assertEqual(
                    module._watchdog_sec(), module.BATTLE_WATCHDOG_SEC,
                    "非法覆盖值 %r 必须回落到默认值（不允许把看门狗关掉）" % bad,
                )

    # 2 ---------------------------------------------------------------
    def test_03_settlement_page_never_clicks_pause(self):
        for tag in SETTLEMENT_TAGS:
            with self.subTest(page=tag):
                state = run_retreat(self.module, [tag])
                self.assertTrue(state.ok, "结算页上撤退入口必须直接放行（return True）")
                self.assertEqual(state.context.clicks, [], "结算页上不许点暂停")
                self.assertEqual(state.context.shots, 1, "结算页上入口一帧即可判定，不该多抓")
                self.assertEqual(state.restarts, 0, "结算页上不许走 abort 重启游戏")
                self.assertFalse(state.session["watchdog_armed"], "结算页上必须解除看门狗")
                self.assertIsNone(state.session["battle_deadline"])
                self.assertEqual(state.session["decision"], "evaluate", "必须交回 Pipeline 结算链")

    # 2b --------------------------------------------------------------
    def test_04_arena_list_still_skips_retreat(self):
        # P-059 既有行为：已回到对手列表时撤退链本来就不该动手，本次改动不许改坏它。
        state = run_retreat(self.module, ["arena"])
        self.assertTrue(state.ok)
        self.assertEqual(state.context.clicks, [])
        self.assertEqual(state.restarts, 0)
        self.assertEqual(state.session["decision"], "evaluate")
        self.assertFalse(state.session["watchdog_armed"])

    # 3 ---------------------------------------------------------------
    def test_05_non_settlement_page_still_runs_retreat_chain(self):
        state = run_retreat(self.module, ["battle"])
        self.assertEqual(len(state.context.clicks), 2, "非结算页仍要点两次暂停（原有撤退链）")
        self.assertEqual(
            state.restarts, 1,
            "非结算页找不到暂停菜单时必须仍走 abort（本次不许把撤退链关掉）",
        )
        self.assertEqual(state.session["decision"], "stop_battle_restart")
        # 最后一帧仍是战斗页 ⇒ abort 前那次复核取到的是战斗页，不是结算页
        self.assertEqual(state.context.events[-1][0], "shot")
        self.assertEqual(state.context.events[-1][1], "battle")

    # 4 ---------------------------------------------------------------
    def test_06_abort_rechecks_frame_before_restart(self):
        # 两次点暂停之间画面仍是战斗页，但 abort 前的复核帧已变成胜利页（实机 3.4s 窗口）。
        pages = ["battle", "battle", "battle", "battle", "victory"]
        state = run_retreat(self.module, pages)
        last_click = max(
            index for index, event in enumerate(state.context.events) if event[0] == "click"
        )
        last_shot = max(
            index for index, event in enumerate(state.context.events) if event[0] == "shot"
        )
        self.assertGreater(
            last_shot, last_click,
            "进 _retreat_abort 前必须再抓一帧重判结算页（最后一个事件应是截图）",
        )
        self.assertEqual(state.context.events[last_shot][1], "victory")
        self.assertTrue(state.ok)
        self.assertEqual(state.restarts, 0, "复核已是结算页时不许重启游戏")
        self.assertEqual(state.session["decision"], "evaluate")
        self.assertFalse(state.session["watchdog_armed"])

    # 4b --------------------------------------------------------------
    def test_07_abort_reason_says_settlement_was_ruled_out(self):
        state = run_retreat(self.module, ["battle"])
        reasons = state.session.get("retreat_diag") or []
        text = " ".join(str(item) for item in reasons)
        self.assertIn("非结算页", text, "diag 必须写清「已判非结算页才撤退」，别只写找不到菜单")


if __name__ == "__main__":
    unittest.main(verbosity=2)
