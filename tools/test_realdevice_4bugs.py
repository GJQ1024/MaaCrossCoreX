# -*- coding: utf-8 -*-
"""2026-12-06 实机 4 项 OCR/ROI 缺陷离线回归测试。"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline" / "base"
AGENT_DIR = ROOT / "agent"

FRAME_THRESHOLD = ROOT / "dist" / "B" / "debug" / "on_error" / "2026.12.06-17.59.52.138_阀限禁区_卡片.png"
FRAME_MIRROR = ROOT / "dist" / "B" / "debug" / "on_error" / "2026.12.06-18.04.50.647_镜像_模拟军演.png"
FRAME_DEFEAT = ROOT / "dist" / "B" / "debug" / "on_error" / "2026.12.06-18.10.04.585_竞技场_自动战斗确认失败.png"


def _load_json(name: str) -> dict:
    return json.loads((PIPELINE_DIR / name).read_text(encoding="utf-8"))


def _ocr_param(node: dict) -> dict:
    rec = node.get("recognition")
    if isinstance(rec, dict):
        return rec.get("param") or {}
    return node


def _match_expected(text: str, expected: list[str]) -> bool:
    for pat in expected:
        if re.search(pat, text):
            return True
    return False


_SUPPORT = None
_HARNESS = None


def _harness():
    global _SUPPORT, _HARNESS
    if _HARNESS is not None:
        return _HARNESS
    native = ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native"
    if native.is_dir():
        os.environ.setdefault("MAAFW_BINARY_PATH", str(native))
    spec = importlib.util.spec_from_file_location("_fix4_ecm", ROOT / "tools" / "test_exit_confirm_mask.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_fix4_ecm"] = mod
    spec.loader.exec_module(mod)
    _SUPPORT = mod
    ocr = mod._load_ocr()

    class _H:
        def __init__(self):
            self._tasker = None
            self._ctrl = None

        def probe(self, frame: Path, roi: list[int]) -> list[dict]:
            if not frame.is_file():
                raise unittest.SkipTest(f"缺帧: {frame}")
            img = ocr.read_png(frame)
            if self._tasker is None:
                self._tasker, self._ctrl = ocr.build_tasker(img)
            self._ctrl.set_image(img)
            return ocr.probe(self._tasker, img, list(roi))

    _HARNESS = _H()
    return _HARNESS


def tearDownModule():
    if _SUPPORT is not None:
        _SUPPORT.tearDownModule()


class RealDevice4BugsContractTests(unittest.TestCase):
    def test_1_morizhanxian_task_reward_substring_matches_misread(self):
        data = _load_json("末日战线.json")
        for name in ("末日战线_已击败_再判闸", "末日战线_领取再判闸"):
            expected = _ocr_param(data[name])["expected"]
            self.assertEqual(expected, ["任务奖励"], name)
            self.assertTrue(_match_expected("显任务奖励", expected), name)

    def test_2_threshold_zone_detail_anchors_boss_agnostic(self):
        data = _load_json("阀限禁区.json")
        for name in ("阀限禁区_已在详情页", "阀限禁区_页判据", "阀限禁区_页标题", "阀限禁区_战后已回页"):
            param = _ocr_param(data[name])
            self.assertEqual(param["roi"], [20, 560, 240, 140], name)
            self.assertEqual(param["expected"], ["禁区商店", "奖励预览"], name)
            self.assertNotIn("巨蟹座", param["expected"], name)

    def test_3_mirror_arena_roi_covers_left_card_only(self):
        data = _load_json("镜像竞技商店购买.json")
        param = _ocr_param(data["镜像_点镜像竞技"])
        rx, ry, rw, rh = param["roi"]
        # 左卡文字实测 [158, 406, 192, 51] 须完全在 ROI 内；右卡 [664, 408, 191, 48] 不得落入
        self.assertLessEqual(rx, 158)
        self.assertGreaterEqual(rx + rw, 158 + 192)
        self.assertLessEqual(rx + rw, 664)

    def test_4_defeat_misread_included_everywhere(self):
        if str(AGENT_DIR) not in sys.path:
            sys.path.insert(0, str(AGENT_DIR))
        import combat_autobattle
        import ui_common

        spec = ui_common.MASK_SPECS["battle_result"]
        self.assertIn("战斗实败", spec["expected"])
        self.assertIn("战斗实败", spec["verify_absent"])
        defeat_kws = [kws for kind, kws, _roi in combat_autobattle.SETTLE_ROIS if kind == "defeat"][0]
        self.assertIn("战斗实败", defeat_kws)

        arena = _load_json("模拟军演.json")
        self.assertIn("战斗实败", _ocr_param(arena["ArenaDefeat"])["expected"])

        fa = _load_json("阀限禁区.json")
        self.assertIn("战斗实败", _ocr_param(fa["阀限禁区_战斗等待"])["expected"])
        self.assertIn("战斗实败", _ocr_param(fa["阀限禁区_战斗失败"])["expected"])

        mori = _load_json("末日战线.json")
        self.assertIn("战斗实败", _ocr_param(mori["末日战线_战斗等待"])["expected"])
        self.assertIn("战斗实败", _ocr_param(mori["末日战线_战斗失败"])["expected"])
        self.assertIn("^战斗实败$", _ocr_param(mori["末日战线_战后判据_闸"])["expected"])


class RealDevice4BugsOcrTests(unittest.TestCase):
    def test_threshold_detail_frame_hits_boss_agnostic_anchor(self):
        data = _load_json("阀限禁区.json")
        param = _ocr_param(data["阀限禁区_页判据"])
        rows = _harness().probe(FRAME_THRESHOLD, param["roi"])
        texts = [r.get("text") or "" for r in rows]
        self.assertTrue(any(_match_expected(t, param["expected"]) for t in texts), texts)

    def test_mirror_frame_hits_left_card_without_right_card(self):
        data = _load_json("镜像竞技商店购买.json")
        param = _ocr_param(data["镜像_点镜像竞技"])
        rows = _harness().probe(FRAME_MIRROR, param["roi"])
        texts = [r.get("text") or "" for r in rows]
        self.assertTrue(any(_match_expected(t, param["expected"]) for t in texts), texts)
        self.assertFalse(any("军演竞技" in t for t in texts), texts)

    def test_arena_defeat_frame_hits_arena_defeat_and_mask(self):
        if str(AGENT_DIR) not in sys.path:
            sys.path.insert(0, str(AGENT_DIR))
        import ui_common

        arena = _load_json("模拟军演.json")
        defeat_param = _ocr_param(arena["ArenaDefeat"])
        rows1 = _harness().probe(FRAME_DEFEAT, defeat_param["roi"])
        texts1 = [r.get("text") or "" for r in rows1]
        self.assertTrue(any(_match_expected(t, defeat_param["expected"]) for t in texts1), texts1)

        mask_spec = ui_common.MASK_SPECS["battle_result"]
        rows2 = _harness().probe(FRAME_DEFEAT, mask_spec["roi"])
        texts2 = [r.get("text") or "" for r in rows2]
        self.assertTrue(any(_match_expected(t, mask_spec["expected"]) for t in texts2), texts2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
