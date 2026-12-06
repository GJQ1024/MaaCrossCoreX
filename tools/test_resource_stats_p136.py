# -*- coding: utf-8 -*-
"""P-136 剩余两项回归：
1. 图标未命中时用 fixed_roi 兜底 OCR 的结果只能是证据，不能是成功读数；
2. 体力上限 max 必须来自 OCR 文本（或实例配置），不得硬编码 240。

全部离线：猴补 _match_icon / _ocr_number，不需要设备、不需要 OCR 引擎。
用法：python -m unittest -v tools/test_resource_stats_p136.py
红测：MCC_RESOURCE_STATS_AGENT_DIR 指向改前 agent 副本，本文件必须变红。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

_AGENT_DIR = Path(os.environ.get("MCC_RESOURCE_STATS_AGENT_DIR")
                  or (Path(__file__).resolve().parent.parent / "agent"))
if str(_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_DIR))
# 红测时 _AGENT_DIR 只有旧版 resource_stats.py，diag/ui_mask 仍从仓库 agent 目录借（追加在末尾）
_REPO_AGENT_DIR = Path(__file__).resolve().parent.parent / "agent"
if _AGENT_DIR != _REPO_AGENT_DIR and str(_REPO_AGENT_DIR) not in sys.path:
    sys.path.append(str(_REPO_AGENT_DIR))

# 用临时目录覆盖数据路径，避免污染真实账本
import tempfile  # noqa: E402

os.environ["RESOURCE_STATS_DIR"] = tempfile.mkdtemp(prefix="resource_stats_p136_")

import resource_stats as rs  # noqa: E402

LOGGER = "laa.resource_stats"
ICON_BOX = (468, 28, 52, 52)


def _fake_context():
    # read_frame 不直接用 context；_match_icon / _ocr_number 都被打桩
    return SimpleNamespace()


def _roi_for(key):
    """图标命中后，该资源实际下发的 OCR ROI（icon_box + ocr_offset）。"""
    ix, iy, _iw, _ih = ICON_BOX
    dx, dy, ow, oh = rs.RESOURCES[key]["ocr_offset"]
    return (ix + dx, iy + dy, ow, oh)


class _Patched:
    """临时替换 _match_icon / _ocr_number，退出时还原。"""

    def __init__(self, icon_hit=True, texts=None, fallback_texts=None):
        self.icon_hit = icon_hit
        self.texts = texts or {}
        self.fallback_texts = fallback_texts or {}
        self._old_icon = None
        self._old_ocr = None

    def __enter__(self):
        self._old_icon, self._old_ocr = rs._match_icon, rs._ocr_number
        rs._match_icon = lambda context, image, template: (ICON_BOX if self.icon_hit else None)
        table = dict(self.fallback_texts) if not self.icon_hit else dict(self.texts)
        if self.icon_hit:
            by_roi = {_roi_for(key): text for key, text in table.items()}
        else:
            by_roi = {tuple(rs.RESOURCES[key]["fixed_roi"]): text for key, text in table.items()}
        rs._ocr_number = lambda context, image, roi: (by_roi.get(tuple(roi)), 0.99, None)
        return self

    def __exit__(self, *exc):
        rs._match_icon, rs._ocr_number = self._old_icon, self._old_ocr
        return False


class FixedRoiFallbackTests(unittest.TestCase):
    """缺口 1：固定 ROI 只作兜底证据，不作成功读数。"""

    def test_fixed_roi_ocr_is_evidence_not_success(self):
        # 图标全部未命中，只有 fixed_roi 能 OCR 出 240/240（旧实现会当成成功读数）
        with self.assertLogs(LOGGER, level="INFO") as logs, _Patched(
                icon_hit=False, fallback_texts={"ap": "240/240"}):
            readings = rs.read_frame(_fake_context(), "frame")

        ap = readings["ap"]
        self.assertFalse(ap.success, "固定 ROI 兜底不得置 success=True")
        self.assertIsNone(ap.value, "固定 ROI 兜底不得产出 value")
        self.assertEqual(ap.raw, "240/240", "兜底 OCR 文本必须留在 raw 里可查")
        self.assertEqual(tuple(ap.fallback_roi or ()), tuple(rs.RESOURCES["ap"]["fixed_roi"]),
                         "兜底用的固定 ROI 必须留在证据字段里")

        rec = ap.to_dict()
        self.assertEqual(rec["raw"], "240/240")
        self.assertEqual(tuple(rec["fallback_roi"]), tuple(rs.RESOURCES["ap"]["fixed_roi"]))
        self.assertEqual(rec["fallback_value"], {"current": 240, "max": 240},
                         "兜底「若采信会解析成什么」要留证据，但 value 仍为 None")

        text = "\n".join(logs.output)
        self.assertIn("240/240", text)
        self.assertIn("固定 ROI", text)

    def test_all_three_downgraded_when_icons_miss(self):
        with self.assertLogs(LOGGER, level="INFO"), _Patched(
                icon_hit=False,
                fallback_texts={"ap": "240/240", "coin": "420957", "gem": "8316"}):
            readings = rs.read_frame(_fake_context(), "frame")
        for key in ("ap", "coin", "gem"):
            self.assertFalse(readings[key].success, "%s 不应因固定 ROI 兜底而成功" % key)
            self.assertIsNone(readings[key].value)
            self.assertIsNotNone(readings[key].raw)
            self.assertIsNotNone(readings[key].fallback_roi)

    def test_icon_hit_path_still_succeeds(self):
        """不许因为缺口 1 把本来能成功的图标锚定路径也弄失败。"""
        with _Patched(icon_hit=True,
                      texts={"ap": "180/300", "coin": "420957", "gem": "8316"}):
            readings = rs.read_frame(_fake_context(), "frame")
        for key in ("ap", "coin", "gem"):
            self.assertTrue(readings[key].success, "%s 图标命中时必须仍然成功" % key)
        self.assertEqual(readings["coin"].value, 420957)
        self.assertIsNone(readings["ap"].fallback_roi,
                          "正常路径不应带兜底证据字段")


class ApMaxSourceTests(unittest.TestCase):
    """缺口 2：max 来自文本，不硬编码 240。"""

    def test_text_max_300_is_used(self):
        self.assertEqual(rs.parse_ap("180/300"), {"current": 180, "max": 300})
        with _Patched(icon_hit=True, texts={"ap": "180/300"}):
            readings = rs.read_frame(_fake_context(), "frame")
        ap = readings["ap"]
        self.assertTrue(ap.success)
        self.assertEqual(ap.value, {"current": 180, "max": 300})
        self.assertNotEqual(ap.value["max"], 240)

    def test_no_text_max_leaves_max_none(self):
        self.assertEqual(rs.parse_ap("200"), {"current": 200, "max": None})
        with _Patched(icon_hit=True, texts={"ap": "200"}):
            readings = rs.read_frame(_fake_context(), "frame")
        ap = readings["ap"]
        self.assertTrue(ap.success)
        self.assertEqual(ap.value, {"current": 200, "max": None})
        self.assertIsNone(ap.to_dict()["value"]["max"])

    def test_noisy_suffix_does_not_write_240_into_max(self):
        """5HZ1240 这类丢了斜杠的文本：只救 current，不许把 240 当 max 写进结果。"""
        parsed = rs.parse_ap("5HZ1240")
        self.assertEqual(parsed["current"], 51)
        self.assertIsNone(parsed["max"], "上限未知时必须 None，不得回填 240")

    def test_explicit_text_max_240_still_accepted(self):
        """文本明确写了 /240 时 max=240 是「读到的」，不是硬编码。"""
        self.assertEqual(rs.parse_ap("201/240"), {"current": 201, "max": 240})


if __name__ == "__main__":
    unittest.main(verbosity=2)
