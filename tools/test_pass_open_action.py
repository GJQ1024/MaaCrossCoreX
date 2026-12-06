# -*- coding: utf-8 -*-
"""pass_open 动作回归测试（P-122 追查出的入口缺陷）。

钉死两件事：
1. 主界面左栏出现「公告」项时，老 ROI [0,80,160,80] 里读不到「勘探指南」；
   pass_open 用左栏宽 ROI 仍能找到并点开（这个用例在旧实现下必须红）。
2. 入口打不开时动作返回 False（配管线节点不写 on_error ⇒ 任务判失败），
   不再靠 [JumpBack]子任务_进入首页 回跳启动链形成死循环。

MCC_PASS_OPEN_AGENT_DIR 可指向改动前的 agent 目录副本做红证。
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(os.environ.get("MCC_PASS_OPEN_AGENT_DIR") or (ROOT / "agent"))

# 主界面左栏：公告项在顶部，勘探指南被挤到 y>160（2026-11-25 冷启动实测）。
OLD_ENTRY_ROI = [0, 80, 160, 80]
ANNOUNCE_BOX = (53, 82, 67, 29)          # 「·公告」
ENTRY_BOX = (52, 168, 96, 26)            # 「勘探指南」（老 ROI 外）
ENTRY_CENTER = (ENTRY_BOX[0] + ENTRY_BOX[2] // 2, ENTRY_BOX[1] + ENTRY_BOX[3] // 2)
BOTTOM_BAR = [(1040, 668, 60, 25, "补给站"), (612, 660, 40, 22, "基地"), (1180, 660, 46, 22, "出击")]
PASS_PAGE = [(48, 90, 253, 74, "勘探指南"), (49, 451, 83, 24, "基础勘探"), (48, 661, 81, 24, "高级勘探")]


def _module_with(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


_UI_MASK = None


def _load_ui_mask():
    global _UI_MASK
    if _UI_MASK is not None:
        return _UI_MASK
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))

    class _FakeAgentServer:
        actions = {}
        recognitions = {}

        @classmethod
        def custom_action(cls, name):
            def _register(obj):
                cls.actions[name] = obj
                return obj

            return _register

        @classmethod
        def custom_recognition(cls, name):
            def _register(obj):
                cls.recognitions[name] = obj
                return obj

            return _register

    class _StubContext:
        pass

    class _StubCustomAction:
        class RunArg:  # noqa: N801
            pass

    class _StubCustomRecognition:
        class AnalyzeArg:  # noqa: N801
            pass

    stubs = {
        "maa": _module_with("maa"),
        "maa.agent": _module_with("maa.agent"),
        "maa.agent.agent_server": _module_with("maa.agent.agent_server", AgentServer=_FakeAgentServer),
        "maa.context": _module_with("maa.context", Context=_StubContext),
        "maa.custom_action": _module_with("maa.custom_action", CustomAction=_StubCustomAction),
        "maa.custom_recognition": _module_with("maa.custom_recognition", CustomRecognition=_StubCustomRecognition),
    }
    stubs["maa"].agent = stubs["maa.agent"]
    stubs["maa"].custom_action = stubs["maa.custom_action"]
    stubs["maa"].custom_recognition = stubs["maa.custom_recognition"]
    stubs["maa"].context = stubs["maa.context"]
    stubs["maa.agent"].agent_server = stubs["maa.agent.agent_server"]

    saved = {name: sys.modules.get(name) for name in stubs}
    try:
        sys.modules.update(stubs)
        module = sys.modules.get("ui_mask") or importlib.import_module("ui_mask")
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    _UI_MASK = module
    return module


class _Handle:
    def __init__(self, value):
        self._value = value

    def wait(self):
        return self

    def get(self):
        return self._value


class _FakeController:
    def __init__(self):
        self.clicks = []
        self.swipes = []
        self.keys = []
        self.shots = 0

    def post_screencap(self):
        self.shots += 1
        return _Handle("frame-%d" % self.shots)

    def post_click(self, x, y):
        self.clicks.append((int(x), int(y)))
        return _Handle(True)

    def post_swipe(self, x1, y1, x2, y2, duration):
        self.swipes.append((int(x1), int(y1), int(x2), int(y2), int(duration)))
        return _Handle(True)

    def post_press_key(self, key):
        self.keys.append(int(key))
        return _Handle(True)


class _FakeTasker:
    def __init__(self, controller):
        self.controller = controller


class _FakeContext:
    def __init__(self):
        self.controller = _FakeController()
        self.tasker = _FakeTasker(self.controller)


class _Argv:
    def __init__(self, param):
        self.custom_action_param = json.dumps(param, ensure_ascii=False)
        self.node_name = "pass_open_test"


def _items(rows):
    """[(x, y, w, h, text)] -> [(text, (x, y, w, h))]，按 y 排序模拟 OCR 输出。"""
    ordered = sorted(rows, key=lambda row: row[1])
    return [(row[4], (row[0], row[1], row[2], row[3])) for row in ordered]


class _PassOpenCase(unittest.TestCase):
    def setUp(self):
        self.ui_mask = _load_ui_mask()
        self.tmp = ROOT / ".tmp" / "pass_open_test"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.event_path = self.tmp / "ui_mask_events.jsonl"
        if self.event_path.exists():
            self.event_path.unlink()
        self.ui_mask.EVENT_PATH = self.event_path
        self.ui_mask.MASK_FAIL_DIR = self.tmp / "mask_fail"
        self._saved = {"_ocr_items": self.ui_mask._ocr_items,
                       "_save_frame": self.ui_mask._save_frame}
        self.saved_frames = []
        self.diag_calls = []

        def fake_frame(context, label, image=None):
            self.saved_frames.append(label)
            return str(self.tmp / ("%s.png" % label))

        self.ui_mask._save_frame = fake_frame
        if hasattr(self.ui_mask, "diag") and hasattr(self.ui_mask.diag, "fail"):
            diag = self.ui_mask.diag
            self._saved_diag = {"fail": diag.fail, "done": diag.done, "judge": diag.judge,
                                "_STEP_FILE": getattr(diag, "_STEP_FILE", None)}
            diag._STEP_FILE = self.tmp / "task_steps.jsonl"
            diag.fail = lambda *a, **k: self.diag_calls.append(("fail", a, k))
            diag.done = lambda *a, **k: self.diag_calls.append(("done", a, k))
            diag.judge = lambda *a, **k: self.diag_calls.append(("judge", a, k))
        else:
            self._saved_diag = None

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(self.ui_mask, name, value)
        if self._saved_diag:
            diag = self.ui_mask.diag
            diag.fail = self._saved_diag["fail"]
            diag.done = self._saved_diag["done"]
            diag.judge = self._saved_diag["judge"]
            if self._saved_diag["_STEP_FILE"] is not None:
                diag._STEP_FILE = self._saved_diag["_STEP_FILE"]

    def script(self, plans):
        """plans: 每次整屏 OCR 的结果列表（列表用尽后沿用最后一次）。"""
        calls = {"n": 0}

        def fake_ocr(context, image, roi):
            index = min(calls["n"], len(plans) - 1)
            calls["n"] += 1
            return _items(plans[index])

        self.ui_mask._ocr_items = fake_ocr
        self.ocr_calls = calls

    def run_action(self, context, param=None):
        action = self.ui_mask.PassOpenAction()
        return action.run(context, _Argv(param or {"label": "领奖"}))


class PassOpenTests(_PassOpenCase):
    def test_already_on_pass_page_touches_nothing(self):
        ctx = _FakeContext()
        self.script([PASS_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.clicks, [])
        self.assertEqual(ctx.controller.swipes, [])
        self.assertEqual(ctx.controller.keys, [])

    def test_entry_outside_old_roi_is_found_and_clicked(self):
        ctx = _FakeContext()
        # 第一帧：主界面，左栏顶部「公告」，勘探指南在 y=168（老 ROI [0,80,160,80] 之外）
        main_screen = BOTTOM_BAR + [(*ANNOUNCE_BOX, "·公告"), (*ENTRY_BOX, "勘探指南")]
        self.script([main_screen, PASS_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.clicks, [ENTRY_CENTER])
        old_roi_hits = [row for row in [ENTRY_BOX] if
                        OLD_ENTRY_ROI[1] <= row[1] <= OLD_ENTRY_ROI[1] + OLD_ENTRY_ROI[3]]
        self.assertEqual(old_roi_hits, [], "老 ROI 必须读不到该入口，否则本用例失去意义")

    def test_swipe_left_column_then_click(self):
        ctx = _FakeContext()
        self.script([BOTTOM_BAR, BOTTOM_BAR + [(*ENTRY_BOX, "勘探指南")], PASS_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(len(ctx.controller.swipes), 1)
        self.assertEqual(ctx.controller.clicks, [ENTRY_CENTER])

    def test_back_only_when_not_on_main_screen(self):
        ctx = _FakeContext()
        # 不是主界面（没有底栏），也没有入口
        self.script([[(*ANNOUNCE_BOX, "公告")], PASS_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.keys, [4])
        self.assertEqual(ctx.controller.swipes, [])
        self.assertEqual(ctx.controller.clicks, [])

    def test_never_opening_returns_false_and_leaves_frame(self):
        ctx = _FakeContext()
        self.script([BOTTOM_BAR])
        self.assertFalse(self.run_action(ctx, {"label": "领奖", "max_attempts": 2, "max_swipes": 1}))
        self.assertEqual(len(ctx.controller.swipes), 1, "只滑 max_swipes 次，不无界重试")
        self.assertEqual([call[0] for call in self.diag_calls], ["fail"])
        self.assertTrue(any("pass_open" in name for name in self.saved_frames))
        events = [json.loads(line) for line in self.event_path.read_text("utf-8").splitlines()]
        self.assertTrue(any(ev["result"] == "failed" for ev in events))

    def test_entry_clicked_but_page_never_appears_returns_false(self):
        ctx = _FakeContext()
        main_screen = BOTTOM_BAR + [(*ENTRY_BOX, "勘探指南")]
        self.script([main_screen])  # 点了入口，但之后仍是主界面
        self.assertFalse(self.run_action(ctx, {"label": "领奖", "max_attempts": 2, "max_swipes": 0}))
        self.assertEqual(ctx.controller.clicks, [ENTRY_CENTER, ENTRY_CENTER])

    def test_page_is_polled_after_click(self):
        """点完入口要轮询页面：入场动画期间单拍一张会扑空（2026-11-25 19:41 实机）。"""
        ctx = _FakeContext()
        main_screen = BOTTOM_BAR + [(*ENTRY_BOX, "勘探指南")]
        self.script([main_screen, main_screen, PASS_PAGE])
        self.assertTrue(self.run_action(ctx, {"label": "领奖", "max_attempts": 1,
                                             "polls": 4, "poll_wait": 0.2}))
        self.assertEqual(ctx.controller.clicks, [ENTRY_CENTER])

    def test_banner_text_in_left_roi_is_ignored(self):
        ctx = _FakeContext()
        # 左栏外（x>320）出现的「勘探指南」不能点
        self.script([BOTTOM_BAR + [(900, 300, 120, 20, "勘探指南")], PASS_PAGE])
        self.assertTrue(self.run_action(ctx, {"label": "领奖", "max_attempts": 2, "max_swipes": 0}))
        self.assertEqual(ctx.controller.clicks, [], "只允许点左栏入口")


if __name__ == "__main__":
    unittest.main()
