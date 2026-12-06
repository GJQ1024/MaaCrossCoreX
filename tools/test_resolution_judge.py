# -*- coding: utf-8 -*-
"""16:9 归一判据的离线回归（docs/decisions-分辨率适配-20261124.md 方案 2）。

判据唯一源是 scripts/device_judge.py：
    pred_w = round(720 * w / h)      # w > h，720 = assets/interface.json 的 display_short_side
    通过 ⇔ abs(pred_w - 1280) <= 1   # ±1 吸收 python 半偶取整与 C# AwayFromZero 的差异

判的是「MaaFW 归一后是不是 1280x720 基准画布」，不是「原始帧是不是 1280x720」；
依据 MaaFramework source/MaaFramework/Controller/ControllerAgent.cpp:1268-1325。

路径注入用 append 而不是 insert(0)：先红验证需要前置一份改前的 device_judge.py 副本
（b/.tmp/res169/run_red.py 干这个），append 保证副本优先被 import。
"""

import os
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS = str(ROOT / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.append(_SCRIPTS)

import device_judge  # noqa: E402


# 6 种真 16:9，归一后都应是 1280x720
ACCEPTED_16_9 = (
    (1280, 720),
    (1600, 900),
    (1920, 1080),
    (2560, 1440),
    (3840, 2160),
    (960, 540),
)

# 非 16:9 必须拒绝：16:10 / 20:9 / 21:9 / 竖屏
REJECTED_NON_16_9 = (
    (1920, 1200),   # 16:10 → 1152x720
    (2400, 1080),   # 20:9  → 1600x720
    (1680, 720),    # 21:9  → 1680x720
    (720, 1280),    # 竖屏  → 720x1280
)


def _with_strict(value):
    """临时设置 MCC_STRICT_720P（unittest 无 pytest 的 monkeypatch，用 env 直改 + finally 还原）。"""
    class _Ctx:
        def __enter__(self):
            self._old = os.environ.get("MCC_STRICT_720P")
            if value is None:
                os.environ.pop("MCC_STRICT_720P", None)
            else:
                os.environ["MCC_STRICT_720P"] = value
            return self

        def __exit__(self, *exc):
            if self._old is None:
                os.environ.pop("MCC_STRICT_720P", None)
            else:
                os.environ["MCC_STRICT_720P"] = self._old
            return False

    return _Ctx()


class NormalizedSizeTest(unittest.TestCase):
    def test_16_9_family_all_normalize_to_baseline_canvas(self):
        for w, h in ACCEPTED_16_9:
            with self.subTest(size="%dx%d" % (w, h)):
                self.assertEqual(device_judge.normalized_size(w, h), (1280, 720),
                                 "%dx%d 归一后应是 1280x720" % (w, h))

    def test_non_16_9_normalized_sizes(self):
        expect = {
            (1920, 1200): (1152, 720),
            (2400, 1080): (1600, 720),
            (1680, 720): (1680, 720),
            (720, 1280): (720, 1280),
        }
        for (w, h), norm in expect.items():
            with self.subTest(size="%dx%d" % (w, h)):
                self.assertEqual(device_judge.normalized_size(w, h), norm)


class SizeVerdictAcceptTest(unittest.TestCase):
    def test_all_16_9_resolutions_pass(self):
        for w, h in ACCEPTED_16_9:
            with self.subTest(size="%dx%d" % (w, h)):
                ok, reason = device_judge.size_verdict(w, h)
                self.assertTrue(ok, "%dx%d 应通过，实际拒绝：%s" % (w, h, reason))
                self.assertEqual(reason, "")

    def test_is_16x9_720_equivalent_matches_verdict(self):
        for w, h in ACCEPTED_16_9 + REJECTED_NON_16_9:
            with self.subTest(size="%dx%d" % (w, h)):
                self.assertEqual(device_judge.is_16x9_720_equivalent(w, h),
                                 device_judge.size_verdict(w, h)[0])


class SizeVerdictRejectTest(unittest.TestCase):
    def test_non_16_9_rejected_and_reason_names_predicted_size(self):
        for w, h in REJECTED_NON_16_9:
            with self.subTest(size="%dx%d" % (w, h)):
                ok, reason = device_judge.size_verdict(w, h)
                self.assertFalse(ok, "%dx%d 应拒绝，实际通过" % (w, h))
                pred_w, pred_h = device_judge.normalized_size(w, h)
                self.assertIn("%dx%d" % (w, h), reason, "reason 应含原始尺寸")
                self.assertIn("%dx%d" % (pred_w, pred_h), reason, "reason 应含预测归一尺寸")

    def test_reject_reason_is_actionable(self):
        ok, reason = device_judge.size_verdict(1920, 1200)
        self.assertFalse(ok)
        # 原始 + 预测 + 基准画布，一句能看懂
        for needle in ("1920x1200", "1152x720", "1280x720"):
            self.assertIn(needle, reason)
        # 可执行建议：docs/device.md:404-418 的三个 16:9 档位
        for needle in ("tablet.2", "tablet.0", "tablet.3",
                       "1280x720", "1920x1080", "960x540"):
            self.assertIn(needle, reason, "reason 缺档位建议 %s" % needle)
        self.assertIn("重启实例", reason)

    def test_portrait_reason_says_portrait(self):
        ok, reason = device_judge.size_verdict(720, 1280)
        self.assertFalse(ok)
        self.assertTrue("竖屏" in reason or "方形" in reason, reason)

    def test_invalid_dimensions_rejected(self):
        for w, h in ((0, 0), (1280, 0), (0, 720), (-1280, 720)):
            with self.subTest(size="%dx%d" % (w, h)):
                self.assertFalse(device_judge.size_verdict(w, h)[0])


class Strict720pSwitchTest(unittest.TestCase):
    """MCC_STRICT_720P=1 退回旧口径（发版降级开关）。"""

    def test_strict_mode_rejects_full_hd(self):
        with _with_strict("1"):
            self.assertTrue(device_judge.strict_720p())
            ok, reason = device_judge.size_verdict(1920, 1080)
            self.assertFalse(ok, "strict 下 1920x1080 必须拒绝")
            self.assertIn("MCC_STRICT_720P=1", reason)

    def test_strict_mode_still_accepts_baseline(self):
        with _with_strict("1"):
            self.assertTrue(device_judge.size_verdict(1280, 720)[0])

    def test_strict_mode_off_by_default_and_by_other_values(self):
        with _with_strict(None):
            self.assertFalse(device_judge.strict_720p())
            self.assertTrue(device_judge.size_verdict(1920, 1080)[0])
        for value in ("0", "", "true", "yes", " 1x "):
            with self.subTest(value=value), _with_strict(value):
                self.assertFalse(device_judge.strict_720p(), "只有 1 才算开启")
                self.assertTrue(device_judge.size_verdict(1920, 1080)[0])


class ToleranceBoundaryTest(unittest.TestCase):
    """±1 容差的两侧边界。"""

    def test_1920x1081_passes_at_pred_1279(self):
        self.assertEqual(device_judge.normalized_size(1920, 1081), (1279, 720))
        ok, reason = device_judge.size_verdict(1920, 1081)
        self.assertTrue(ok, "pred_w=1279 在 ±1 容差内，应通过：%s" % reason)

    def test_1920x1079_passes_at_pred_1281(self):
        self.assertEqual(device_judge.normalized_size(1920, 1079), (1281, 720))
        ok, reason = device_judge.size_verdict(1920, 1079)
        self.assertTrue(ok, "pred_w=1281 在 ±1 容差内，应通过：%s" % reason)

    def test_1280x723_rejected_at_pred_1275(self):
        self.assertEqual(device_judge.normalized_size(1280, 723), (1275, 720))
        ok, reason = device_judge.size_verdict(1280, 723)
        self.assertFalse(ok, "pred_w=1275 超出 ±1，必须拒绝")
        self.assertIn("1275x720", reason)


class JudgeFrameWiringTest(unittest.TestCase):
    """judge_frame 必须把尺寸门换成 size_verdict（不是只改了函数没人调）。"""

    def _frame(self, w, h):
        return {"w": w, "h": h, "fill": 1.0, "bbox_w": 1920, "bbox_h": 1080}

    def test_1080p_frame_passes(self):
        result = device_judge.judge_frame(self._frame(1920, 1080))
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["w"], result["h"]), (1920, 1080))

    def test_16_10_frame_rejected_with_predicted_size(self):
        result = device_judge.judge_frame(self._frame(1920, 1200))
        self.assertFalse(result["ok"])
        self.assertIn("1920x1200", result["reason"])
        self.assertIn("1152x720", result["reason"])

    def test_black_frame_still_rejected_after_size_gate(self):
        result = device_judge.judge_frame({"w": 1920, "h": 1080, "fill": 0.0})
        self.assertFalse(result["ok"])
        self.assertIn("全黑", result["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
