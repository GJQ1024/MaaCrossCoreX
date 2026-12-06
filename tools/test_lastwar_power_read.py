# -*- coding: utf-8 -*-
"""P-242 历战：编队页「战力：N」读数。

真机（2026-11-29 04:27 第三跑）：快照发生在 3x3 编队页，但 `TEAM_POWER_ROI` 是照
队伍页量的 [120,138,150,32]，在编队页只框到数字尾巴，读出 `战力=438`；
04:18 那帧离线 OCR 同 ROI 读到的也是 `135`（tools/fixtures/lastwar/
formation_power_51035.png，真机截图）。加宽到 [40,130,240,44] 后同帧读出
`战力：51035`（0.998）。

本测试锁三件事：
  1. ROI 必须整块包住真机实测的文字框 [46,145,95,19]，高度给足；
  2. 有 `战力：N` 前缀才采纳；
  3. 只有半截数字（无「战力」前缀）→ None + warning，绝不猜。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")

if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import test_lastwar_team as base  # noqa: E402

#: 真机实测文字框（formation_power_51035.png，1280x720 基准）
REAL_BOX = [46, 145, 95, 19]


def load_team():
    return base.load_team_module()


class PowerRoiTest(unittest.TestCase):

    def test_roi_covers_measured_box(self):

        roi = load_team().TEAM_POWER_ROI
        x, y, w, h = roi
        bx, by, bw, bh = REAL_BOX

        self.assertTrue(x <= bx and y <= by, "ROI 左上必须包住文字框")
        self.assertTrue(
            x + w >= bx + bw + 8 and y + h >= by + bh + 8,
            "ROI 右下还要留余量，别把数字尾巴切掉（旧 ROI 就切成「135」）",
        )
        self.assertGreaterEqual(h, 40, "高度给足，避免只框到数字上半/下半")


class ReadTeamPowerTest(unittest.TestCase):

    def _read(self, words):

        mod = load_team()
        saved = base._patch(
            mod,
            _ocr_words=lambda ctx, image, roi: words,
            log=base.types.SimpleNamespace(warning=lambda *a, **k: None),
        )

        try:
            return mod.read_team_power(base.FakeContext(), "frame.png")
        finally:
            base._restore(mod, saved)

    def test_real_frame_text_reads_power(self):

        self.assertEqual(self._read([{"text": "战力：51035", "box": REAL_BOX}]), 51035)

    def test_half_number_without_prefix_is_none(self):

        self.assertIsNone(self._read([{"text": "135", "box": [120, 144, 22, 22]}]))

    def test_garbage_text_is_none(self):

        self.assertIsNone(self._read([{"text": "等坊", "box": [778, 96, 60, 20]}]))


if __name__ == "__main__":
    unittest.main()
