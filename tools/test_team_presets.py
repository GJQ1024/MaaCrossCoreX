# -*- coding: utf-8 -*-
"""通用编队预设模块单元测试（agent/team_presets.py）。"""

import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
MODULE_PATH = os.path.join(AGENT, "team_presets.py")


def _install_maa_stub():
    if "maa" in sys.modules and hasattr(sys.modules["maa"], "custom_recognition"):
        return

    maa = types.ModuleType("maa")
    custom_action = types.ModuleType("maa.custom_action")
    custom_recognition = types.ModuleType("maa.custom_recognition")
    context_mod = types.ModuleType("maa.context")

    class CustomAction(object):
        class RunArg(object):
            pass

        def run(self, context, argv):
            raise NotImplementedError

    class CustomRecognition(object):
        class AnalyzeArg(object):
            pass

        class AnalyzeResult(object):
            def __init__(self, box=(0, 0, 0, 0), detail=None):
                self.box = box
                self.detail = detail

        def analyze(self, context, argv):
            raise NotImplementedError

    class Context(object):
        pass

    custom_action.CustomAction = CustomAction
    custom_recognition.CustomRecognition = CustomRecognition
    context_mod.Context = Context

    maa.custom_action = custom_action
    maa.custom_recognition = custom_recognition
    maa.context = context_mod

    sys.modules["maa"] = maa
    sys.modules["maa.custom_action"] = custom_action
    sys.modules["maa.custom_recognition"] = custom_recognition
    sys.modules["maa.context"] = context_mod


def load_team_presets_module():
    _install_maa_stub()
    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)
    spec = importlib.util.spec_from_file_location("team_presets_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TeamPresetsPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_team_presets_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.primary = os.path.join(self.tmpdir.name, "team_presets.json")
        self.legacy = os.path.join(self.tmpdir.name, "ability_team_presets.json")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_primary_and_legacy_paths(self):
        self.assertTrue(self.mod.PRESETS_PATH.endswith(os.path.join("config", "team_presets.json")))
        self.assertTrue(self.mod.LEGACY_PRESETS_PATH.endswith(os.path.join("config", "ability_team_presets.json")))

    def test_migrates_from_legacy_when_primary_missing(self):
        legacy_payload = {
            "version": 1,
            "presets": {
                "preset_1": {
                    "source": "first_team",
                    "cells": {"0": "幽兰", "4": "乌琳"},
                    "tall_cells": [],
                }
            },
        }
        with open(self.legacy, "w", encoding="utf-8") as fh:
            json.dump(legacy_payload, fh, ensure_ascii=False)

        loaded = self.mod.load_preset_from_file(path=self.primary, legacy_path=self.legacy)
        self.assertEqual(loaded["presets"]["preset_1"]["cells"], {"0": "幽兰", "4": "乌琳"})
        # 自动迁移写入主路径
        self.assertTrue(os.path.isfile(self.primary))
        with open(self.primary, "r", encoding="utf-8") as fh:
            migrated = json.load(fh)
        self.assertEqual(migrated["presets"]["preset_1"]["cells"], {"0": "幽兰", "4": "乌琳"})

    def test_save_preset_from_formation_notifies_gui(self):
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value="frame"),
            mock.patch.object(self.mod, "_detect_occupied_and_tall", return_value=([0, 4], [])),
            mock.patch.object(
                self.mod.lw,
                "identify_cell_by_detail",
                side_effect=lambda _ctx, cell, expected_names=None: {0: "幽兰", 4: "乌琳"}[cell],
            ),
            mock.patch.object(self.mod.diag, "notify") as mock_notify,
        ):
            ok = self.mod.save_preset_from_formation(None, slot="preset_2", path=self.primary)

        self.assertTrue(ok)
        self.assertTrue(self.mod.is_preset_ready("preset_2", path=self.primary))
        mock_notify.assert_called_once()
        msg = mock_notify.call_args[0][0]
        self.assertIn("预设方案2", msg)
        self.assertIn("2人", msg)
        self.assertIn("幽兰 / 乌琳", msg)
        self.assertEqual(mock_notify.call_args[1].get("level"), "success")

    def test_save_preset_from_formation_detects_team_2_and_team_3(self):
        for team_label in ("第2战队", "第3战队"):
            with self.subTest(team=team_label):
                with (
                    mock.patch.object(self.mod.lw, "_screencap", return_value="frame"),
                    mock.patch.object(self.mod, "_detect_occupied_and_tall", return_value=([1, 5], [])),
                    mock.patch.object(
                        self.mod.lw,
                        "_ocr_words",
                        return_value=[{"text": team_label, "box": (30, 20, 120, 32)}],
                    ),
                    mock.patch.object(
                        self.mod.lw,
                        "identify_cell_by_detail",
                        side_effect=lambda _ctx, cell, expected_names=None: {1: "琶音", 5: "荧"}[cell],
                    ),
                    mock.patch.object(self.mod.diag, "notify"),
                ):
                    ok = self.mod.save_preset_from_formation(object(), slot="preset_3", path=self.primary)

                self.assertTrue(ok)
                loaded = self.mod.load_preset_from_file(path=self.primary)
                self.assertEqual(loaded["presets"]["preset_3"]["source"], team_label)
                self.assertEqual(loaded["presets"]["preset_3"]["cells"], {"1": "琶音", "5": "荧"})

    def test_save_preset_from_formation_falls_back_when_team_name_unreadable(self):
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value="frame"),
            mock.patch.object(self.mod, "_detect_occupied_and_tall", return_value=([0], [])),
            mock.patch.object(self.mod.lw, "read_team_count", return_value=None),
            mock.patch.object(self.mod.lw, "_ocr_words", side_effect=RuntimeError("ocr down")),
            mock.patch.object(self.mod.lw, "identify_cell_by_detail", return_value="幽兰"),
            mock.patch.object(self.mod.diag, "notify"),
        ):
            ok = self.mod.save_preset_from_formation(object(), slot="preset_1", path=self.primary)

        self.assertTrue(ok)
        loaded = self.mod.load_preset_from_file(path=self.primary)
        self.assertEqual(loaded["presets"]["preset_1"]["source"], self.mod.DEFAULT_MANUAL_SOURCE)

    def test_save_preset_no_retry_when_expected_5_all_read(self):
        roster = {0: "幽兰", 1: "琶音", 3: "乌琳", 4: "荧", 7: "昆仑"}
        with (
            mock.patch.object(self.mod.lw, "_screencap", return_value="frame") as mock_cap,
            mock.patch.object(self.mod, "_detect_occupied_and_tall", return_value=([0, 1, 3, 4, 7], [])) as mock_detect,
            mock.patch.object(self.mod.lw, "read_team_count", return_value=5),
            mock.patch.object(
                self.mod.lw,
                "identify_cell_by_detail",
                side_effect=lambda _ctx, cell, expected_names=None: roster[cell],
            ) as mock_identify,
            mock.patch.object(self.mod.diag, "notify") as mock_notify,
        ):
            ok = self.mod.save_preset_from_formation(None, slot="preset_1", path=self.primary)

        self.assertTrue(ok)
        self.assertEqual(mock_cap.call_count, 1)
        self.assertEqual(mock_detect.call_count, 1)
        self.assertEqual(mock_identify.call_count, 5)
        mock_notify.assert_called_once()
        self.assertEqual(mock_notify.call_args[1].get("level"), "success")

    def test_save_preset_retries_once_when_first_pass_misses_one(self):
        calls = []
        roster = {0: "幽兰", 1: "琶音", 3: "乌琳", 4: "荧", 7: "昆仑"}

        def fake_identify(_ctx, cell, expected_names=None):
            calls.append(cell)
            # 格 4 首轮返回 None，补读一轮返回角色名
            if cell == 4 and calls.count(4) == 1:
                return None
            return roster[cell]

        with (
            mock.patch.object(self.mod.lw, "_screencap", side_effect=["frame1", "frame2"]) as mock_cap,
            mock.patch.object(
                self.mod,
                "_detect_occupied_and_tall",
                side_effect=[([0, 1, 3, 4, 7], []), ([0, 1, 3, 4, 7], [])],
            ) as mock_detect,
            mock.patch.object(self.mod.lw, "read_team_count", return_value=5),
            mock.patch.object(self.mod.lw, "identify_cell_by_detail", side_effect=fake_identify) as mock_identify,
            mock.patch.object(self.mod.diag, "notify") as mock_notify,
        ):
            ok = self.mod.save_preset_from_formation(None, slot="preset_1", path=self.primary)

        self.assertTrue(ok)
        self.assertEqual(mock_cap.call_count, 2)
        self.assertEqual(mock_detect.call_count, 2)
        self.assertEqual(mock_identify.call_count, 6)
        loaded = self.mod.load_preset_from_file(path=self.primary)
        self.assertEqual(len(loaded["presets"]["preset_1"]["cells"]), 5)
        mock_notify.assert_called_once()
        self.assertEqual(mock_notify.call_args[1].get("level"), "success")

    def test_save_preset_warns_when_still_short_after_retry(self):
        roster = {0: "幽兰", 1: "琶音", 3: "乌琳", 4: None, 7: "昆仑"}
        with (
            mock.patch.object(self.mod.lw, "_screencap", side_effect=["frame1", "frame2"]) as mock_cap,
            mock.patch.object(
                self.mod,
                "_detect_occupied_and_tall",
                side_effect=[([0, 1, 3, 4, 7], []), ([0, 1, 3, 4, 7], [])],
            ) as mock_detect,
            mock.patch.object(self.mod.lw, "read_team_count", return_value=5),
            mock.patch.object(
                self.mod.lw,
                "identify_cell_by_detail",
                side_effect=lambda _ctx, cell, expected_names=None: roster[cell],
            ) as mock_identify,
            mock.patch.object(self.mod.diag, "notify") as mock_notify,
        ):
            ok = self.mod.save_preset_from_formation(None, slot="preset_1", path=self.primary)

        self.assertTrue(ok)
        self.assertEqual(mock_cap.call_count, 2)
        self.assertEqual(mock_detect.call_count, 2)
        self.assertEqual(mock_identify.call_count, 6)
        loaded = self.mod.load_preset_from_file(path=self.primary)
        self.assertEqual(len(loaded["presets"]["preset_1"]["cells"]), 4)
        mock_notify.assert_called_once()
        msg = mock_notify.call_args[0][0]
        self.assertIn("应读5人，实读4人", msg)
        self.assertEqual(mock_notify.call_args[1].get("level"), "warning")

    def test_save_preset_merges_adjacent_same_name_tall_cells_and_retries(self):
        # 模拟未合并的竖长卡 occupied=[0, 2, 3, 5]：
        # 格 2 与格 5 同列相邻均识别为「拉」；格 0 首轮漏识、补读一轮识别为「袅韵」，格 3 为「乌琳」。
        calls = []

        def fake_identify(_ctx, cell, expected_names=None):
            calls.append(cell)
            if cell == 0:
                return None if calls.count(0) == 1 else "袅韵"
            return {2: "拉", 3: "乌琳", 5: "拉"}.get(cell)

        with (
            mock.patch.object(self.mod.lw, "_screencap", side_effect=["frame1", "frame2"]) as mock_cap,
            mock.patch.object(
                self.mod,
                "_detect_occupied_and_tall",
                side_effect=[([0, 2, 3, 5], []), ([0, 2, 3, 5], [])],
            ) as mock_detect,
            mock.patch.object(self.mod.lw, "read_team_count", return_value=3),
            mock.patch.object(self.mod.lw, "identify_cell_by_detail", side_effect=fake_identify),
            mock.patch.object(self.mod.diag, "notify") as mock_notify,
        ):
            ok = self.mod.save_preset_from_formation(None, slot="preset_2", path=self.primary)

        self.assertTrue(ok)
        # 扣除重复的「拉」(2/5) 后首轮仅剩 2 人 (< 3)，必须触发补读一轮补齐第 3 人「袅韵」
        self.assertEqual(mock_cap.call_count, 2)
        self.assertEqual(mock_detect.call_count, 2)
        loaded = self.mod.load_preset_from_file(path=self.primary)
        preset = loaded["presets"]["preset_2"]
        self.assertEqual(preset["cells"], {"0": "袅韵", "2": "拉", "3": "乌琳"})
        self.assertEqual(preset["tall_cells"], [2])
        self.assertNotIn("5", preset["cells"])
        mock_notify.assert_called_once()
        self.assertEqual(mock_notify.call_args[1].get("level"), "success")


class TeamPresetPipelineContractTest(unittest.TestCase):
    def test_manual_entry_requires_formation_page_and_fails_closed_without_home_fallback(self):
        pipeline_path = os.path.join(ROOT, "assets", "resource", "pipeline", "base", "通用-编队预设.json")
        with open(pipeline_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)

        entry = data["编队预设"]
        self.assertEqual(entry["next"], ["编队预设_确认编队页"])
        self.assertEqual(entry["on_error"], ["编队预设_未确认"])

        confirm = data["编队预设_确认编队页"]
        self.assertEqual(confirm["recognition"], "OCR")
        self.assertEqual(confirm["expected"], ["清空队伍"])
        self.assertEqual(confirm["next"], ["编队预设_执行保存"])
        self.assertEqual(confirm["on_error"], ["编队预设_未确认"])

        save_node = data["编队预设_执行保存"]
        self.assertEqual(save_node["next"], ["编队预设_保存完成"])
        self.assertEqual(data["编队预设_保存完成"]["action"], "DoNothing")
        self.assertEqual(data["编队预设_保存完成"]["next"], [])

        fail_node = data["编队预设_未确认"]
        self.assertEqual(fail_node["action"], "Custom")
        self.assertEqual(fail_node["custom_action"], "task_fail")
        self.assertEqual(fail_node["next"], [])
        self.assertEqual(fail_node["on_error"], [])
        self.assertNotIn("cleanup_entry", fail_node["custom_action_param"])

        # 能力测验自动读取第1战队回退链保持完整
        self.assertIn("通用_读取第1战队并缓存_入口闸", data)
        self.assertIn("通用_读取第1战队_确认页", data)
        self.assertIn("通用_读取第1战队_执行保存", data)


class TeamPresetActionsAndRecognitionTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_team_presets_module()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.primary = os.path.join(self.tmpdir.name, "team_presets.json")
        self.orig_primary = self.mod.PRESETS_PATH
        self.orig_legacy = self.mod.LEGACY_PRESETS_PATH
        self.mod.PRESETS_PATH = self.primary
        self.mod.LEGACY_PRESETS_PATH = os.path.join(self.tmpdir.name, "missing_legacy.json")

    def tearDown(self):
        self.mod.PRESETS_PATH = self.orig_primary
        self.mod.LEGACY_PRESETS_PATH = self.orig_legacy
        self.tmpdir.cleanup()

    def test_ready_recognition_and_check_action(self):
        self.mod.save_preset_to_file("preset_1", {"0": "幽兰"}, path=self.primary)

        reco = self.mod.TeamPresetReady()
        r_arg = self.mod.CustomRecognition.AnalyzeArg()
        r_arg.custom_recognition_param = json.dumps({"team_source": "preset_1"})
        res = reco.analyze(None, r_arg)
        self.assertIsNotNone(res)
        self.assertTrue(res.detail["ready"])

        check = self.mod.TeamPresetCheckAction()
        a_arg = self.mod.CustomAction.RunArg()
        a_arg.custom_action_param = json.dumps({"team_source": "preset_1"})
        self.assertTrue(check.run(None, a_arg))

        a_arg.custom_action_param = json.dumps({"team_source": "preset_2"})
        self.assertFalse(check.run(None, a_arg))


if __name__ == "__main__":
    unittest.main()
