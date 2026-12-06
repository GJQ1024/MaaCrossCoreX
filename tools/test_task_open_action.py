# -*- coding: utf-8 -*-
"""task_open 动作回归测试（P-200：每日任务入口与通行证入口同型缺陷）。

钉死三件事：
1. 底栏「任务」图标不在老 ROI [640,600,120,100] 覆盖范围内时，宽 ROI 仍能找到并点开；
   同屏横幅长句「完成任务可退还…」不许抢走点击。
2. 入口被左侧活动栏遮住时先点中部空白收起，而不是去按返回；只有确认不在主界面才按返回。
3. 打不开时返回 False（配管线节点不写 on_error ⇒ 任务判失败），不再靠
   [JumpBack]子任务_进入首页 回跳启动链形成无进展死循环。

MCC_TASK_OPEN_AGENT_DIR 可指向改动前的 agent 目录副本做红证。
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
AGENT_DIR = Path(os.environ.get("MCC_TASK_OPEN_AGENT_DIR") or (ROOT / "agent"))

OLD_ENTRY_ROI = [640, 600, 120, 100]     # 老节点 领奖_进每日任务 的 ROI
TASK_BOX = (696, 668, 37, 21)            # 2026-11-25 实帧：任务 @696,668
TASK_CENTER = (TASK_BOX[0] + TASK_BOX[2] // 2, TASK_BOX[1] + TASK_BOX[3] // 2)
SHIFTED_TASK_BOX = (880, 668, 37, 21)    # 底栏被左侧活动栏挤开后的位置（老 ROI 之外）
SHIFTED_CENTER = (SHIFTED_TASK_BOX[0] + SHIFTED_TASK_BOX[2] // 2,
                  SHIFTED_TASK_BOX[1] + SHIFTED_TASK_BOX[3] // 2)
BOTTOM_BAR = [(608, 668, 37, 20, "基地"), (781, 668, 39, 21, "编队"),
              (1034, 667, 60, 23, "补给站"), (1130, 598, 104, 54, "出击")]
COLLAPSE_POINT = (637, 407)
EXIT_CANCEL = (555, 404)
TASK_PAGE = [(60, 300, 40, 20, "日常"), (60, 370, 40, 20, "周常")]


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
        self.node_name = "task_open_test"


def _items(rows):
    ordered = sorted(rows, key=lambda row: row[1])
    return [(row[4], (row[0], row[1], row[2], row[3])) for row in ordered]


class _TaskOpenCase(unittest.TestCase):
    def setUp(self):
        self.ui_mask = _load_ui_mask()
        self.tmp = ROOT / ".tmp" / "task_open_test"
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
        calls = {"n": 0}

        def fake_ocr(context, image, roi):
            index = min(calls["n"], len(plans) - 1)
            calls["n"] += 1
            return _items(plans[index])

        self.ui_mask._ocr_items = fake_ocr
        self.ocr_calls = calls

    def run_action(self, context, param=None):
        action = self.ui_mask.TaskOpenAction()
        return action.run(context, _Argv(param or {"label": "领奖每日"}))


class TaskOpenTests(_TaskOpenCase):
    def test_already_on_task_page_touches_nothing(self):
        ctx = _FakeContext()
        self.script([TASK_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.clicks, [])
        self.assertEqual(ctx.controller.keys, [])

    def test_entry_outside_old_roi_is_found_and_clicked(self):
        """底栏被挤开、入口落在老 ROI 之外时仍能点到。"""
        ctx = _FakeContext()
        screen = BOTTOM_BAR + [(*SHIFTED_TASK_BOX, "任务")]
        old_roi_hits = [row for row in [SHIFTED_TASK_BOX]
                        if OLD_ENTRY_ROI[0] <= row[0] <= OLD_ENTRY_ROI[0] + OLD_ENTRY_ROI[2]
                        and OLD_ENTRY_ROI[1] <= row[1] <= OLD_ENTRY_ROI[1] + OLD_ENTRY_ROI[3]]
        self.assertEqual(old_roi_hits, [], "入口必须在老 ROI 之外，否则本用例失去意义")
        self.script([screen, TASK_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.clicks, [SHIFTED_CENTER])

    def test_banner_sentence_never_wins_over_the_icon(self):
        """横幅长句「完成任务可退还…」也含「任务」，必须点图标框而不是横幅。"""
        ctx = _FakeContext()
        screen = BOTTOM_BAR + [(540, 610, 300, 20, "完成任务可退还大量培养素材"),
                              (*TASK_BOX, "任务")]
        self.script([screen, TASK_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.clicks, [TASK_CENTER])

    def test_collapse_left_panel_before_clicking_again(self):
        """入口被左侧活动栏挡住时：先点中部空白收起，而不是按返回。"""
        ctx = _FakeContext()
        covered = BOTTOM_BAR[:1] + BOTTOM_BAR[3:]          # 只剩基地/出击，任务被遮
        self.script([covered, BOTTOM_BAR + [(*TASK_BOX, "任务")], TASK_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.clicks, [COLLAPSE_POINT, TASK_CENTER])
        self.assertEqual(ctx.controller.keys, [])

    def test_back_only_when_not_on_main_screen(self):
        ctx = _FakeContext()
        self.script([[(60, 300, 60, 20, "公告")], TASK_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.keys, [4])
        self.assertEqual(ctx.controller.clicks, [])

    def test_exit_confirmation_is_cancelled_first(self):
        ctx = _FakeContext()
        dialog = BOTTOM_BAR + [(560, 250, 160, 30, "确认退出?"), (690, 390, 60, 30, "确定")]
        self.script([dialog, TASK_PAGE])
        self.assertTrue(self.run_action(ctx))
        self.assertEqual(ctx.controller.clicks, [EXIT_CANCEL])
        self.assertEqual(ctx.controller.keys, [], "有确认弹窗时不许盲按返回（会退到桌面）")

    def test_page_is_polled_after_click(self):
        ctx = _FakeContext()
        screen = BOTTOM_BAR + [(*TASK_BOX, "任务")]
        self.script([screen, screen, TASK_PAGE])
        self.assertTrue(self.run_action(ctx, {"label": "领奖每日", "max_attempts": 1,
                                             "polls": 4, "poll_wait": 0.2}))
        self.assertEqual(ctx.controller.clicks, [TASK_CENTER])

    def test_never_opening_returns_false_and_leaves_frame(self):
        ctx = _FakeContext()
        covered = BOTTOM_BAR[:1] + BOTTOM_BAR[3:]
        self.script([covered])
        self.assertFalse(self.run_action(ctx, {"label": "领奖每日", "max_attempts": 2,
                                              "max_collapses": 1, "poll_wait": 0.2}))
        self.assertEqual(ctx.controller.clicks, [COLLAPSE_POINT], "只收起一次，不无界重试")
        self.assertEqual([call[0] for call in self.diag_calls], ["fail"])
        self.assertTrue(any("task_open" in name for name in self.saved_frames))
        events = [json.loads(line) for line in self.event_path.read_text("utf-8").splitlines()]
        self.assertTrue(any(ev["result"] == "failed" for ev in events))

    def test_clicked_but_page_never_appears_returns_false(self):
        ctx = _FakeContext()
        screen = BOTTOM_BAR + [(*TASK_BOX, "任务")]
        self.script([screen])
        self.assertFalse(self.run_action(ctx, {"label": "领奖每日", "max_attempts": 2,
                                              "max_collapses": 0, "polls": 2, "poll_wait": 0.2}))
        self.assertEqual(ctx.controller.clicks, [TASK_CENTER, TASK_CENTER])


if __name__ == "__main__":
    unittest.main()
