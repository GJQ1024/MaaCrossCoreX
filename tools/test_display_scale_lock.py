# -*- coding: utf-8 -*-
"""P-207 回归：截图必须被归一到 1280x720（短边 720），否则全仓 ROI 静默错位。

2026-11-26 真机实测（1080p 设备 + Maa 探针，证据见 docs/decisions-ROI基准依赖720归一-20261126.md）：

- `adb shell wm size 1080x1920` 后 `adb exec-out screencap` 是 1920x1080；
- 同一台机器上 `maa.controller.AdbController.post_screencap()` 默认返回 **1280x720**；
- 显式 `set_screenshot_target_long_side(1920)` 后才变 1920x1080，且此时
  pipeline roi `[60,840,1800,240]` 命中底部按钮条（基地/任务/编队，y≈1004），
  `[40,560,1200,160]` 只命中 1 个残框 ⇒ **pipeline 的 roi 按截图绝对像素解释，不做缩放**。

即：`pipeline_override` 的 1280 基准 roi 与 agent 侧 1920 基准（走 scale_roi）之所以
同时成立，靠的是「截图永远是 1280x720」这一个前提。该前提由两处共同保证：
resource 的 controller 配置 `display_short_side: 720`（壳会调用
SetOption_ScreenshotTargetShortSide）与 MaaFramework 默认长边 1280。

改这个配置 = 全仓 pipeline roi 静默错位；本文件钉住它，改红之前先读上面的决策文档。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
IFACE = REPO_ROOT / "assets" / "interface.json"
GENERIC = REPO_ROOT / "assets" / "resource" / "pipeline" / "base" / "通用.json"

EXPECTED_SHORT_SIDE = 720
EXPECTED_OCR_PROBE_ROI = [0, 0, 1280, 720]
FORBIDDEN_KEYS = ("display_long_side", "display_raw", "display_expand")


def load(path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


class DisplayScaleLockTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.iface = load(IFACE)

    def _controllers(self):
        return list(self.iface.get("controller") or [])

    def test_controller_pins_short_side_720(self):
        controllers = self._controllers()
        self.assertTrue(controllers, "interface.json 没有任何 controller 配置")
        for controller in controllers:
            self.assertEqual(
                controller.get("display_short_side"), EXPECTED_SHORT_SIDE,
                "controller %r 的 display_short_side 必须锁在 720：截图短边一动，"
                "全仓 pipeline 的 1280 基准 roi 就会静默错位（P-207）"
                % (controller.get("name"),),
            )

    def test_no_competing_scale_options(self):
        for controller in self._controllers():
            for key in FORBIDDEN_KEYS:
                self.assertNotIn(
                    key, controller,
                    "controller %r 不许同时设置 %s：它与 display_short_side 互斥，"
                    "会把截图换成另一种尺寸（P-207）" % (controller.get("name"), key),
                )

    def test_ocr_probe_covers_exactly_1280x720(self):
        node = load(GENERIC)["通用_OCR探针"]
        self.assertEqual(
            node.get("roi"), EXPECTED_OCR_PROBE_ROI,
            "通用_OCR探针 是全仓 OCR 复用的整帧入口，roi 必须正好覆盖 1280x720 截图；"
            "换分辨率/换基准会让所有 pipeline_override OCR 一起错位（P-207）",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
