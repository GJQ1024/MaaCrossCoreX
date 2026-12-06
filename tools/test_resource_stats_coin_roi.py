# -*- coding: utf-8 -*-
"""P-213 回归测试：金币顶栏 OCR 框必须整串读全六位数（420957 不能读成 2095/12095）。

背景（真机 2026-11-26 10:59:46，case cases/limited-ONE/20261126-105818）：
旧 coin 框从图标右侧 37px 起、宽 113（fixed 700,32,95,28），真机把 420957 读成 "2095"，
P-212 的量级守卫按 50% 判成假账整笔拒收（coin delta=null + 证据帧）。
本文件用真机帧裁剪（tools/fixtures/resource_stats/coin_420957_topbar.png）贴回原位复算，
确定性地锁住「整串 6 位数可读」。

需要 OCR 引擎（maa + MAAFW_BINARY_PATH）；引擎不可用时整体跳过，不伪造通过。
用法：python tools/test_resource_stats_coin_roi.py
红测：MCC_RESOURCE_STATS_AGENT_DIR 指向改前 agent 副本（旧 ROI），本文件必须变红。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_AGENT_DIR = Path(os.environ.get("MCC_RESOURCE_STATS_AGENT_DIR")
                  or (Path(__file__).resolve().parent.parent / "agent"))
if str(_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_DIR))
# 红测时 _AGENT_DIR 只有旧版 resource_stats.py，diag/ui_mask 仍从仓库 agent 目录借（追加在末尾）
_REPO_AGENT_DIR = Path(__file__).resolve().parent.parent / "agent"
if _AGENT_DIR != _REPO_AGENT_DIR and str(_REPO_AGENT_DIR) not in sys.path:
    sys.path.append(str(_REPO_AGENT_DIR))

import resource_stats as rs  # noqa: E402

TOOLS_DIR = Path(__file__).resolve().parent
REPO = TOOLS_DIR.parent
FIXTURE = TOOLS_DIR / "fixtures" / "resource_stats" / "coin_420957_topbar.png"

# 真机 after 帧（logs/mask_fail/资源统计_拒收_金币_20261126105845026588_after_20261126_105946.png）
# 顶栏金币真值在 1280 画布上的文字框；fixture 就是该帧 (700,18)-(880,62) 的裁剪，贴回原位即还原。
TRUE_VALUE = 420957
TRUE_TEXT_BOX = (725, 31, 81, 23)
FIXTURE_ORIGIN = (700, 18)
# 旧 ROI（改前 coin 框的等价实际区域），用来证明这条测试真的能抓到回归
OLD_ROI = (690, 24, 133, 33)

_canvas_path: Path | None = None
_ocr_mod = None
_tasker = None
_image = None


def _load_ocr():
    """导入 OCR 工具并建 tasker；引擎不可用返回 None（由调用方 skip）。"""
    global _ocr_mod, _tasker
    if _tasker is not None:
        return _tasker
    if not FIXTURE.is_file():
        return None
    bin_path = os.environ.get("MAAFW_BINARY_PATH")
    if not bin_path or not Path(bin_path).is_dir():
        for cand in (REPO / "install" / "runtimes" / "win-x64" / "native",
                     Path("D:/Trae-CN/MAA/sandbox/MaaFramework-5.14.3/bin")):
            if cand.is_dir():
                os.environ["MAAFW_BINARY_PATH"] = str(cand)
                break
    try:
        sys.path.insert(0, str(TOOLS_DIR))
        import ocr_screenshot  # noqa: E402
    except Exception:  # maa 未安装 / 二进制缺失
        return None
    _ocr_mod = ocr_screenshot
    try:
        _tasker, _ = ocr_screenshot.build_tasker(_canvas())
    except Exception:
        return None
    return _tasker


def _canvas():
    """黑底 1280x720，把 fixture 贴回真机原位，其它区域留黑（不引入无关文字）。"""
    global _canvas_path, _image
    if _image is not None:
        return _image
    from PIL import Image
    canvas = Image.new("RGB", (1280, 720), (0, 0, 0))
    canvas.paste(Image.open(FIXTURE).convert("RGB"), FIXTURE_ORIGIN)
    _canvas_path = Path(tempfile.mkdtemp(prefix="coin_roi_")) / "canvas.png"
    canvas.save(_canvas_path)
    _image = _ocr_mod.read_png(_canvas_path)
    return _image


def _read(roi):
    """按给定 ROI 跑真实 OCR，返回 [(text, score)]。"""
    rows = _ocr_mod.probe(_tasker, _canvas(), list(roi))
    return [(r["text"], r["score"]) for r in rows]


def _contains(outer, inner):
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return ox <= ix and oy <= iy and ox + ow >= ix + iw and oy + oh >= iy + ih


class CoinRoiSpecTests(unittest.TestCase):
    """纯常量断言：不依赖 OCR 引擎。"""

    def test_icon_offset_roi_covers_full_six_digit_text(self):
        spec = rs.RESOURCES["coin"]
        dx, dy, w, h = spec["ocr_offset"]
        roi = (653 + dx, 28 + dy, w, h)  # 图标模板命中框左上角 (653,28)
        self.assertTrue(_contains(roi, TRUE_TEXT_BOX),
                        "coin ocr_offset 算出的 ROI %s 没覆盖真值文字框 %s" % (roi, TRUE_TEXT_BOX))

    def test_fixed_roi_covers_full_six_digit_text(self):
        roi = tuple(rs.RESOURCES["coin"]["fixed_roi"])
        self.assertTrue(_contains(roi, TRUE_TEXT_BOX),
                        "coin fixed_roi %s 没覆盖真值文字框 %s" % (roi, TRUE_TEXT_BOX))

    def test_other_resources_untouched(self):
        # P-213 只动金币；体力/粲晶的框保持原值（避免顺手改出回归）
        self.assertEqual(tuple(rs.RESOURCES["ap"]["fixed_roi"]), (534, 32, 110, 28))
        self.assertEqual(tuple(rs.RESOURCES["gem"]["fixed_roi"]), (882, 32, 70, 28))


class CoinRoiOcrTests(unittest.TestCase):
    """真机帧 + 真 OCR 引擎。"""

    def setUp(self):
        if _load_ocr() is None:
            self.skipTest("OCR 引擎不可用（maa / MAAFW_BINARY_PATH / fixture 缺失），跳过实读用例")

    def test_current_roi_reads_full_six_digits(self):
        spec = rs.RESOURCES["coin"]
        dx, dy, w, h = spec["ocr_offset"]
        rows = _read((653 + dx, 28 + dy, w, h))
        texts = [t for t, _ in rows]
        self.assertIn(str(TRUE_VALUE), texts,
                      "coin ROI 没能整串读出 %d，实读=%r" % (TRUE_VALUE, rows))

    def test_fixed_roi_reads_full_six_digits(self):
        rows = _read(tuple(rs.RESOURCES["coin"]["fixed_roi"]))
        self.assertIn(str(TRUE_VALUE), [t for t, _ in rows], "fixed_roi 实读=%r" % (rows,))

    def test_old_roi_would_truncate(self):
        """红证锚点：旧 ROI 在同一帧上读不出 420957（读成 2095/12095）。"""
        rows = _read(OLD_ROI)
        self.assertNotIn(str(TRUE_VALUE), [t for t, _ in rows],
                         "旧 ROI %s 竟然读对了，说明本测试已无法反映回归现场" % (OLD_ROI,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
