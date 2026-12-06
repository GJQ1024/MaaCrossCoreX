# -*- coding: utf-8 -*-
"""pass_claim 动作回归测试（P-122）。

三层，任何一层单独改坏都能红：
1. 动作层：agent/ui_mask.py 的 PassClaimAction 在脚本化 OCR/弹窗下的行为
   （找不到按钮/有按钮无弹窗/有弹窗多轮/上限/状态重置）；
2. 真帧层：2026-11-20 14:25 事故帧离线 OCR —— 整屏能读到「全部领取」在 (1130,304,91,28)，
   而旧节点 ROI [760,190,280,330] 内一条都读不到，把 P-122 的 ROI 真因钉死；
3. 管线层（与 test_claim_pipeline.py 分工）：本文件只守动作语义，管线契约在另一个文件。

真帧缺失或 MaaFW 不可用时 skip 并打印原因，绝不静默通过。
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
AGENT_DIR = Path(os.environ.get("MCC_PASS_CLAIM_AGENT_DIR") or (ROOT / "agent"))
# 红证用：指向改动前的 agent 目录副本（git show HEAD:agent/ui_mask.py 覆盖后跑，必须红）。

# 2026-11-20 14:25 事故同窗帧：勘探任务弹窗，「全部领取」在右侧 (1130,304,91,28)。
FRAME_PASS_DIALOG = Path("E:/MAA-screenshots/2026-11-20/领取奖励(邮箱+每日+通行证)/142518-983.png")
# 2026-11-16 同页帧：任务行全是「已领取/前往」，按钮仍在 —— 证明按钮是常驻元素。
FRAME_PASS_ALL_DONE = Path("E:/MAA-screenshots/2026-11-16/领取奖励(邮箱+每日+通行证)/115014-649.png")

OLD_CLAIM_ROI = [760, 190, 280, 330]
CLAIM_BOX = (1130, 304, 91, 28)
CLAIM_CENTER = (CLAIM_BOX[0] + CLAIM_BOX[2] // 2, CLAIM_BOX[1] + CLAIM_BOX[3] // 2)
# 脚本里的行内「领取」框 (930,300,45,24) 的中心：P-221 起行内优先，点击落点改成它
ROW_LEGACY_CENTER = (930 + 45 // 2, 300 + 24 // 2)
CLAIM_LABELS = ["全部领取", "领取奖励"]


# ---------------------------------------------------------------------------
# 用 stub maa 导入真实 agent/ui_mask.py（不连设备、不启 agent server）
# ---------------------------------------------------------------------------

def _agent_dir_on_path():
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))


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
    _agent_dir_on_path()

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
        class RunArg:  # noqa: N801 - 对齐 maa 嵌套类名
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
        if "ui_mask" in sys.modules:
            module = sys.modules["ui_mask"]
        else:
            module = importlib.import_module("ui_mask")
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    _UI_MASK = module
    return module


# ---------------------------------------------------------------------------
# 脚本化上下文：OCR 与弹窗探测都由计划表驱动，_shot 只发递增帧号
# ---------------------------------------------------------------------------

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
        self.shots = 0

    def post_screencap(self):
        self.shots += 1
        return _Handle("frame-%d" % self.shots)

    def post_click(self, x, y):
        self.clicks.append((int(x), int(y)))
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
        self.node_name = "pass_claim_test"


class _Box:
    """Maa 的 box 形状（x/y/width/height 属性）。"""

    def __init__(self, x, y, w, h):
        self.x, self.y, self.width, self.height = x, y, w, h
        self._seq = (x, y, w, h)

    def __getitem__(self, index):
        return self._seq[index]

    def __iter__(self):
        return iter(self._seq)


class _UiMaskCase(unittest.TestCase):
    """把 ui_mask 的 OCR/弹窗/关闭三件事换成计划表，保留动作主体逻辑。"""

    def setUp(self):
        self.ui_mask = _load_ui_mask()
        self.tmp = ROOT / ".tmp" / "pass_claim_test"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.event_path = self.tmp / "ui_mask_events.jsonl"
        if self.event_path.exists():
            self.event_path.unlink()
        self.ui_mask.EVENT_PATH = self.event_path
        self.ui_mask.MASK_FAIL_DIR = self.tmp / "mask_fail"
        self.ui_mask.PASS_CLAIM_STATE["claimed"] = 0
        self.ui_mask.PASS_CLAIM_STATE["stages"] = []
        self._saved = {
            "_ocr_items": self.ui_mask._ocr_items,
            "_probe_preset": self.ui_mask._probe_preset,
            "_close_mask": self.ui_mask._close_mask,
        }
        try:
            import diag

            self.diag = diag
            self._saved_diag = diag._STEP_FILE
            diag._STEP_FILE = self.tmp / "task_steps.jsonl"
            if self._saved_diag == diag._STEP_FILE:
                self._saved_diag = None
        except Exception:  # noqa: BLE001 - 没有 diag 也不影响动作语义
            self.diag = None
            self._saved_diag = None
        self.closed = []

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(self.ui_mask, name, value)
        if self.diag is not None and self._saved_diag is not None:
            self.diag._STEP_FILE = self._saved_diag
        self.ui_mask.PASS_CLAIM_STATE["claimed"] = 0
        self.ui_mask.PASS_CLAIM_STATE["stages"] = []

    # -- 计划表挂钩 ---------------------------------------------------------
    def script(self, ocr_plan, popup_plan):
        """ocr_plan: 每次整屏 OCR 读到 [(text, (x,y,w,h))]；popup_plan: 每次探测 True/False。"""
        ocr_calls = {"n": 0}
        popup_calls = {"n": 0}

        def fake_ocr(context, image, roi):
            index = min(ocr_calls["n"], len(ocr_plan) - 1)
            ocr_calls["n"] += 1
            return list(ocr_plan[index])

        def fake_probe(context, image, preset):
            index = min(popup_calls["n"], len(popup_plan) - 1)
            popup_calls["n"] += 1
            if popup_plan[index]:
                return _Box(536, 174, 197, 50), {"preset": preset, "kind": "ocr", "text": "获得物品"}
            return None, {"preset": preset, "kind": "ocr"}

        def fake_close(context, preset, spec):
            self.closed.append(preset)
            return True, "复核消失"

        self.ui_mask._ocr_items = fake_ocr
        self.ui_mask._probe_preset = fake_probe
        self.ui_mask._close_mask = fake_close
        self.ocr_calls = ocr_calls
        self.popup_calls = popup_calls

    def events(self):
        if not self.event_path.exists():
            return []
        return [json.loads(line) for line in self.event_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def run_action(self, param, context=None):
        context = context or _FakeContext()
        action = self.ui_mask.PassClaimAction()
        ok = action.run(context, _Argv(param))
        return ok, context


# ---------------------------------------------------------------------------
# 1) 动作层
# ---------------------------------------------------------------------------

class PassClaimActionTests(_UiMaskCase):
    def test_no_claim_button_means_nothing_to_claim(self):
        items = [("已领取", (900, 300, 60, 24)), ("前往", (1150, 380, 50, 24))]
        self.script([items], [False])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "first": True})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [])
        results = [event["result"] for event in self.events()]
        self.assertIn("nothing", results)

    def test_claim_click_closes_item_popup_then_stops(self):
        with_button = [("全部领取", CLAIM_BOX), ("领取", (930, 300, 45, 24))]
        without = [("已领取", (930, 300, 60, 24))]
        self.script([with_button, without], [True])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "first": True})
        self.assertTrue(ok)
        # P-221：行内「领取」优先（点常驻「全部领取」= 点在抽屉外的等级页上，会关掉任务抽屉）
        self.assertEqual(context.controller.clicks, [ROW_LEGACY_CENTER])
        self.assertEqual(self.closed, ["item_popup"])
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["claimed"], 1)
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["stages"], ["通行证每日"])
        self.assertIn("claimed", [event["result"] for event in self.events()])

    def test_button_without_popup_and_pending_row_is_unconfirmed_not_silent(self):
        items = [("全部领取", CLAIM_BOX), ("领取", (930, 300, 45, 24))]
        self.script([items], [False])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "first": True})
        self.assertTrue(ok, "领不到也不许把任务打挂：半路失败会打断后续阶段与统计配对")
        self.assertEqual(len(context.controller.clicks), 1)
        self.assertEqual(self.closed, [])
        results = [event["result"] for event in self.events()]
        self.assertIn("unconfirmed", results)
        self.assertNotIn("claimed", results)

    def test_button_without_popup_and_no_pending_row_is_no_claimable(self):
        items = [("全部领取", CLAIM_BOX), ("已领取", (930, 300, 60, 24))]
        self.script([items], [False])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS,
                                       "first": True})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [], "常驻按钮不算可领，不许盲点")
        results = [event["result"] for event in self.events()]
        self.assertIn("no_claimable", results)

    def test_multiple_popups_are_each_verified_and_counted(self):
        with_button = [("全部领取", CLAIM_BOX), ("领取", (930, 300, 45, 24))]
        without = [("已领取", (930, 300, 60, 24))]
        self.script([with_button, with_button, with_button, without], [True, True, True])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "first": True})
        self.assertTrue(ok)
        self.assertEqual(len(context.controller.clicks), 3)
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["claimed"], 3)

    def test_idle_batch_button_alone_is_never_clicked(self):
        """只有常驻「全部领取」时不能点：没有可领内容时点它会关掉任务面板（19:06 实机）。"""
        with_button = [("全部领取", CLAIM_BOX)]
        self.script([with_button], [False])
        ok, context = self.run_action(
            {"stage": "通行证每周", "labels": CLAIM_LABELS, "max_rounds": 6}
        )
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [])
        results = [event["result"] for event in self.events()]
        self.assertIn("no_claimable", results)

    def test_batch_claims_once_then_stops_without_reclick(self):
        """行内有可领时点一次就收工（P-221 起点行内「领取」），绝不重复点（18:54 实机）。"""
        with_row = [("全部领取", CLAIM_BOX), ("领取", (930, 300, 45, 24))]
        claimed_all = [("全部领取", CLAIM_BOX), ("已领取", (930, 300, 60, 24))]
        self.script([with_row, claimed_all], [True])
        ok, context = self.run_action(
            {"stage": "通行证每周", "labels": CLAIM_LABELS, "max_rounds": 6}
        )
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [ROW_LEGACY_CENTER])
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["claimed"], 1)
        results = [event["result"] for event in self.events()]
        self.assertIn("stop_after_claim", results)

    def test_max_rounds_caps_an_endless_pending_row(self):
        """行内一直出现新的「领取」时，仍由 max_rounds 收口，不许无限点。"""
        row = [("领取", (930, 300, 45, 24))]
        self.script([row], [True])
        ok, context = self.run_action(
            {"stage": "通行证每周", "labels": CLAIM_LABELS, "max_rounds": 2}
        )
        self.assertTrue(ok)
        self.assertEqual(len(context.controller.clicks), 2)
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["claimed"], 2)

    def test_first_round_resets_module_state(self):
        self.ui_mask.PASS_CLAIM_STATE["claimed"] = 7
        self.ui_mask.PASS_CLAIM_STATE["stages"] = ["通行证每日"]
        self.script([[("已领取", (930, 300, 60, 24))]], [False])
        ok, _context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "first": True})
        self.assertTrue(ok)
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["claimed"], 0)
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["stages"], [])

    def test_later_stage_without_pending_row_stays_quiet(self):
        self.ui_mask.PASS_CLAIM_STATE["claimed"] = 2
        self.ui_mask.PASS_CLAIM_STATE["stages"] = ["通行证每日"]
        items = [("全部领取", CLAIM_BOX), ("已领取", (930, 300, 60, 24))]
        self.script([items], [False])
        ok, _context = self.run_action({"stage": "通行证每周", "labels": CLAIM_LABELS})
        self.assertTrue(ok)
        self.assertIn("no_claimable", [event["result"] for event in self.events()])



# ---------------------------------------------------------------------------
# 2) 真帧层：把 ROI 真因钉死
# ---------------------------------------------------------------------------

_OCR = None


def _load_ocr():
    global _OCR
    if _OCR is not None:
        return _OCR
    sandbox_bin = Path("D:/Trae-CN/MAA/sandbox/venv/Lib/site-packages/maa/bin")
    fallback_bin = ROOT / "install" / "runtimes" / "win-x64" / "native"
    os.environ.setdefault(
        "MAAFW_BINARY_PATH", str(sandbox_bin if sandbox_bin.is_dir() else fallback_bin)
    )
    if str(ROOT / "tools") not in sys.path:
        sys.path.insert(0, str(ROOT / "tools"))
    import ocr_screenshot

    from maa.library import Library

    if Library.is_agent_server():
        Library._is_agent_server = False
        Library._api_properties_initialized = False
        Library.open(Path(os.environ["MAAFW_BINARY_PATH"]), agent_server=False)
        Library._set_api_properties()
    _OCR = ocr_screenshot
    return _OCR


class PassClaimFrameTests(unittest.TestCase):
    def setUp(self):
        if not FRAME_PASS_DIALOG.exists():
            raise unittest.SkipTest("缺事故帧：%s" % FRAME_PASS_DIALOG)
        try:
            # _load_ocr 自己会 import ocr_screenshot → maa；系统 python 3.13 没有 maa 时必须
            # 记 skip 而不是 error（否则整套工具在无 maa 环境下永远假红）。
            self.ocr = _load_ocr()
            image = self.ocr.read_png(FRAME_PASS_DIALOG)
            self.tasker, self.controller = self.ocr.build_tasker(image)
        except (SystemExit, Exception) as exc:  # noqa: BLE001
            raise unittest.SkipTest("离线 OCR 不可用（%s: %s）" % (exc.__class__.__name__, exc))
        self.image = image

    def probe(self, roi):
        self.controller.set_image(self.image)
        return self.ocr.probe(self.tasker, self.image, roi)

    def test_full_screen_ocr_finds_claim_all_outside_old_roi(self):
        rows = self.probe([0, 0, 1280, 720])
        hits = [row for row in rows if "全部领取" in row["text"]]
        self.assertTrue(hits, "整屏应能读到「全部领取」；读到 %r" % [row["text"] for row in rows])
        box = hits[0]["pipeline_1280"]
        self.assertLessEqual(abs(box[0] - CLAIM_BOX[0]), 8, "按钮横坐标应与实测量级一致：%s" % (box,))
        self.assertLessEqual(abs(box[1] - CLAIM_BOX[1]), 8, "按钮纵坐标应与实测量级一致：%s" % (box,))

    def test_old_claim_roi_never_sees_the_button(self):
        rows = self.probe(OLD_CLAIM_ROI)
        labels = [row["text"] for row in rows if any(word in row["text"] for word in CLAIM_LABELS)]
        self.assertEqual(labels, [], "旧 ROI %s 里不该出现领奖按钮文案，读到 %r" % (OLD_CLAIM_ROI, labels))
        self.assertGreater(CLAIM_BOX[0], OLD_CLAIM_ROI[0] + OLD_CLAIM_ROI[2] - 1,
                           "按钮必须整个落在旧 ROI 右边界之外（P-122 的根因）")

    def test_claim_button_is_persistent_even_when_everything_claimed(self):
        if not FRAME_PASS_ALL_DONE.exists():
            self.skipTest("缺对照帧：%s" % FRAME_PASS_ALL_DONE)
        image = self.ocr.read_png(FRAME_PASS_ALL_DONE)
        self.controller.set_image(image)
        rows = self.ocr.probe(self.tasker, image, [0, 0, 1280, 720])
        texts = [row["text"] for row in rows]
        self.assertTrue(any("全部领取" in text for text in texts),
                        "按钮是常驻元素，全靠不存在来判断可领会漏领；读到 %r" % texts)


if __name__ == "__main__":
    unittest.main()
