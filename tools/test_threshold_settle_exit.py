from __future__ import annotations

import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "agent"


def load_action():
    sys.path.insert(0, str(AGENT))
    class Server:
        @staticmethod
        def custom_action(_name):
            return lambda cls: cls
        @staticmethod
        def custom_recognition(_name):
            return lambda cls: cls
    class Base:
        class RunArg: pass
    class RecBase:
        class AnalyzeArg: pass
    maa = types.ModuleType("maa")
    maa.agent = types.ModuleType("maa.agent")
    maa.agent.agent_server = types.ModuleType("maa.agent.agent_server")
    maa.agent.agent_server.AgentServer = Server
    maa.context = types.ModuleType("maa.context")
    maa.context.Context = object
    maa.custom_action = types.ModuleType("maa.custom_action")
    maa.custom_action.CustomAction = Base
    maa.custom_recognition = types.ModuleType("maa.custom_recognition")
    maa.custom_recognition.CustomRecognition = RecBase
    saved = {k: sys.modules.get(k) for k in ("maa", "maa.agent", "maa.agent.agent_server", "maa.context", "maa.custom_action", "maa.custom_recognition")}
    sys.modules.update({k: v for k, v in (("maa", maa), ("maa.agent", maa.agent), ("maa.agent.agent_server", maa.agent.agent_server), ("maa.context", maa.context), ("maa.custom_action", maa.custom_action), ("maa.custom_recognition", maa.custom_recognition))})
    try:
        sys.modules.pop("ui_mask", None)
        module = importlib.import_module("ui_mask")
    finally:
        for key, value in saved.items():
            if value is None: sys.modules.pop(key, None)
            else: sys.modules[key] = value
    return module


class ClickJob:
    def __init__(self, points, point=None): self.points, self.point = points, point
    def wait(self):
        if self.point is not None: self.points.append(self.point)
        return self
    def get(self): return object()


class Controller:
    def __init__(self): self.points = []
    def post_screencap(self): return ClickJob(self.points)
    def post_click(self, x, y):
        self.points.append((x, y))
        return ClickJob(self.points)


class Context:
    def __init__(self): self.tasker = types.SimpleNamespace(controller=Controller())


class ThresholdSettleExitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.mask = load_action()

    def test_pipeline_contract(self):
        data = json.loads((ROOT / "assets/resource/pipeline/base/阀限禁区.json").read_text(encoding="utf-8-sig"))
        node = data["阀限禁区_结算退出"]
        self.assertEqual(node["recognition"], "DirectHit")
        self.assertEqual(node["action"], {"type": "Custom", "param": {"custom_action": "ui_mask_close", "custom_action_param": {"preset": "battle_result"}}})
        self.assertEqual(node["next"], ["阀限禁区_页判据"])
        self.assertEqual(node["on_error"], ["阀限禁区_无进度退出"])
        self.assertNotIn("smart_back", json.dumps(node, ensure_ascii=False))

    def _run(self, visible):
        mask = self.mask
        ctx = Context()
        action = mask.UiMaskCloseAction()
        argv = types.SimpleNamespace(custom_action_param={"preset": "battle_result"})
        def dialog(_ctx, _image, _roi): return "战斗胜利" if visible else ""
        with patch.object(mask, "_dialog_text", side_effect=dialog), patch.object(mask, "_probe_preset", return_value=((600, 360, 80, 40), "visible")), patch.object(mask, "_residual_after_close", return_value="none"), patch.object(mask.time, "sleep"), patch.object(mask, "_save_frame", return_value="synthetic"), patch.object(mask.diag, "fail"):
            result = action.run(ctx, argv)
        return result, ctx.tasker.controller.points

    def test_clicks_battle_result_target_and_returns_true_when_gone(self):
        result, points = self._run(False)
        self.assertTrue(result)
        self.assertEqual(points, [(640, 400)])

    def test_retries_and_returns_false_when_still_visible(self):
        result, points = self._run(True)
        self.assertFalse(result)
        self.assertEqual(points, [(640, 400)] * 3)


if __name__ == "__main__": unittest.main()
