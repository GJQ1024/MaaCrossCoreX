# -*- coding: utf-8 -*-
"""P-222 回归：基建换班「驻员预设」点击落空 → 弹窗没开 → 整轮换班被判死。

实机证据（2026-11-26 17:26:35 run，已核实）：
  * dist/B/logs/task_runs/20261126_172635_018_基建_换班入口_failed.json
    node_failed=基建_换班门禁，unmet="基建_驻员状况：无匹配（all 为空）"；
  * dist/B/logs/infra_shift.log:55-58 17:27:32「合成工厂：预设弹窗没读到任何预设」；
  * 失败帧 sandbox/red_baseline/20261126_172732_fail_modal_合成工厂.png = 设施列表面板
    （没有任何预设弹窗）；
  * dist/B/logs/maafw_archive/maafw_20261126_172617_494491.log：17:27:25.085 抓到的是
    滚动动画中间帧，合成工厂名框 [343,356,59,25]；静止后 [343,342,67,21]，同行
    「驻员预设」[973,335,76,21]；17:27:25.214 post_click x=1015 y=360 ⇒ 比按钮底边
    356 低 4px，直接落空。

本文件钉住五件事（把旧逻辑改回去任一条即红）：
1. 同一行有「驻员预设」文字框时，点它的中心 (1011,345)，不再用 (+672,+4)；
2. 读不到该文字时才回退固定偏移 (1015,346)；
3. 行定位遇到滚动动画中间帧（y 356→350→342）会重试到连续帧稳定；
4. 点完弹窗为空时重定位再点一次（≤2 次），第二次命中后继续换班；
5. 单个设施失败只记 skipped，不终止整轮，总结果报跳过数。

设备全用假 Context / 假帧：真 Context.run_recognition 用同一套 ROI 分发
（左列设施名 / 右列「驻员预设」/ 弹窗 / 全局电力），所以被测的是真实的
_locate_row / _click_preset_button / _collect_presets / _process_facility 流程。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

import numpy as np


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
AGENT_DIR = REPO_ROOT / "agent"
MODULE_ALIAS = "infra_shift_p222"

REF_W, REF_H = 1280, 720
FACILITY_X = 343
NAME_W, NAME_H = 67, 21
PRESET_X, PRESET_W, PRESET_H = 973, 76, 21
# 弹窗里「使用」按钮（_parse_presets 只认这两段文字）
USE_X, USE_W, USE_H = 500, 60, 24
USE_DY = 30

RED_BGR = (60, 60, 200)
GREEN_BGR = (80, 200, 60)


# ---------------------------------------------------------------- maa 桩

def install_maa_stub():
    """离线环境没有 maa：只补 infra_shift/job_next 会 import 的两个子模块。"""
    if "maa" not in sys.modules:
        maa = types.ModuleType("maa")
        sys.modules["maa"] = maa
    maa = sys.modules["maa"]
    for full, attr in (("maa.custom_action", "CustomAction"), ("maa.context", "Context")):
        if full in sys.modules:
            continue
        module = types.ModuleType(full)
        setattr(module, attr, type(attr, (), {}))
        sys.modules[full] = module
        setattr(maa, full.split(".", 1)[1], module)


_MODULE = None


def infra_module():
    """按路径加载被测模块（每进程一次）。基线目录指向临时目录，避免污染 sandbox。"""
    global _MODULE
    if _MODULE is not None:
        return _MODULE
    install_maa_stub()
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    os.environ["INFRA_RED_BASELINE_DIR"] = tempfile.mkdtemp(prefix="p222_baseline_")
    spec = importlib.util.spec_from_file_location(MODULE_ALIAS, str(AGENT_DIR / "infra_shift.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_ALIAS] = module
    spec.loader.exec_module(module)
    _MODULE = module
    return module


# ---------------------------------------------------------------- 假设备

class Item:
    def __init__(self, text, box, score=0.99):
        self.text = text
        self.box = [int(v) for v in box]
        self.score = score


class Reco:
    def __init__(self, items):
        self.all_results = list(items)
        self.hit = bool(items)


class _Call:
    """post_screencap().wait().get() 这条链。"""

    def __init__(self, fn):
        self._fn = fn
        self._value = None

    def wait(self):
        self._value = self._fn()
        return self

    def get(self):
        return self._value


class FakeDevice:
    """一个可编程的基建面板：真布局 row_y（徽章/按钮） + 可选的动画名框 y。"""

    def __init__(self, slots):
        self.slots = slots
        self.row_y = {}            # 真实布局：设施名/徽章/「驻员预设」所在 y
        self.report_y = {}         # 逐帧 OCR *报出* 的名框 y（动画中间帧），空则同 row_y
        self.report_log = []       # [(设施, 报出的 y)]
        self.red_rows = set()      # 当前有红脸的设施
        self.no_preset_text = set()  # 右列永远读不到「驻员预设」
        self.text_after = {}       # 设施 -> 前 N 次右列 OCR 读不到「驻员预设」
        self._text_calls = {}
        self.clicks = []
        self.screencaps = 0
        self.modal_open = False
        self.modal_facility = None
        self.modal_rows = []

    # -- 帧
    def screencap(self):
        self.screencaps += 1
        image = np.zeros((REF_H, REF_W, 3), dtype=np.uint8)
        for name, y in self.row_y.items():
            color = RED_BGR if name in self.red_rows else GREEN_BGR
            for dx in self.slots.get(name, ()):
                self._paint(image, FACILITY_X + dx, y, color)
        return image

    @staticmethod
    def _paint(image, cx, cy, color, size=40):
        half = size // 2
        x0 = max(0, cx - half)
        y0 = max(0, cy - half)
        image[y0:y0 + size, x0:x0 + size] = color

    # -- 点击
    def click(self, x, y):
        self.clicks.append((int(x), int(y)))
        if self.modal_open:
            for row in self.modal_rows:
                bx, by = USE_X, row["y"] + USE_DY
                if bx <= x <= bx + USE_W and by <= y <= by + USE_H:
                    for other in self.modal_rows:
                        other["button"] = "使用"
                    row["button"] = "工作中"
                    self.red_rows.discard(self.modal_facility)
                    return
            return
        for name, row_y in self.row_y.items():
            bx, by = PRESET_X, row_y - 7
            if bx <= x <= bx + PRESET_W and by <= y <= by + PRESET_H:
                self.modal_open = True
                self.modal_facility = name
                self.modal_rows = [
                    {"number": 1, "button": "使用", "y": 150},
                    {"number": 2, "button": "使用", "y": 330},
                ]
                return

    def back(self):
        self.modal_open = False
        self.modal_facility = None
        self.modal_rows = []

    # -- OCR（按 ROI 分发，和被测代码的四种 ROI 一一对应）
    def ocr(self, roi):
        x, _y, w, _h = [int(v) for v in roi]
        if w >= 400:                       # 弹窗 _MODAL_ROI_REF 880 宽
            return self.modal_items()
        if x >= 950:                       # 全局电力 _POWER_ROI_REF x=980
            return self.global_items()
        if x >= 870:                       # 右列「驻员预设」列
            return self.preset_text_items()
        return self.name_items()           # 左列设施名

    def name_items(self):
        items = []
        for name, y in self.row_y.items():
            queue = self.report_y.get(name) or []
            reported = queue.pop(0) if queue else y
            self.report_log.append((name, reported))
            items.append(Item(name, [FACILITY_X, reported, NAME_W, NAME_H]))
        return items

    def preset_text_items(self):
        items = []
        for name, y in self.row_y.items():
            calls = self._text_calls.get(name, 0) + 1
            self._text_calls[name] = calls
            if name in self.no_preset_text:
                continue
            if calls <= self.text_after.get(name, 0):
                continue
            items.append(Item("驻员预设", [PRESET_X, y - 7, PRESET_W, PRESET_H]))
        return items

    def modal_items(self):
        if not self.modal_open:
            return []
        items = []
        for row in self.modal_rows:
            items.append(Item("预设%d" % row["number"], [250, row["y"], 90, 24]))
            items.append(Item(row["button"], [USE_X, row["y"] + USE_DY, USE_W, USE_H]))
        return items

    @staticmethod
    def global_items():
        return [
            Item("18/18 P", [1001, 30, 60, 22]),
            Item("831/1298 kW", [1125, 32, 112, 21]),
            Item("电力充裕", [1130, 74, 79, 23]),
        ]


class FakeController:
    def __init__(self, device):
        self.device = device

    def post_screencap(self):
        return _Call(self.device.screencap)

    def post_click(self, x, y):
        return _Call(lambda: self.device.click(x, y))

    def post_swipe(self, *_args, **_kwargs):
        return _Call(lambda: None)

    def post_press_key(self, _key):
        return _Call(self.device.back)


class FakeTasker:
    def __init__(self, device):
        self.controller = FakeController(device)


class FakeContext:
    def __init__(self, device):
        self.device = device
        self.tasker = FakeTasker(device)

    def run_recognition(self, node, image, pipeline_override=None):
        override = (pipeline_override or {}).get(node) or {}
        roi = override.get("roi") or [0, 0, REF_W, REF_H]
        return Reco(self.device.ocr(roi))


# ---------------------------------------------------------------- 用例

class InfraPresetClickTest(unittest.TestCase):

    def setUp(self):
        self.module = infra_module()
        self.device = FakeDevice(self.module.mood.FACILITY_SLOTS)
        self.context = FakeContext(self.device)
        self.notes = []
        self.saved_tags = []
        self.hints = []
        # 只把「写盘/等时间/写日志」换成假的；截图、点击、OCR、行定位一律走真代码
        self._orig = {}
        for name, value in (
            ("_sleep", lambda *_a, **_k: None),
            ("_note", lambda msg: self.notes.append(str(msg))),
            ("_save", lambda image, tag: self.saved_tags.append(tag)),
            ("_report_next_run", lambda swapped: self.hints.append(swapped)),
        ):
            self._orig[name] = getattr(self.module, name)
            setattr(self.module, name, value)

    def tearDown(self):
        for name, value in self._orig.items():
            setattr(self.module, name, value)

    def _button_point(self, name="合成工厂"):
        return (PRESET_X + PRESET_W // 2, self.device.row_y[name] - 7 + PRESET_H // 2)

    # ① 同一行有「驻员预设」文字框 → 点文字框中心
    def test_clicks_row_preset_text_center(self):
        self.device.row_y = {"合成工厂": 342}
        box = [FACILITY_X, 342, NAME_W, NAME_H]
        image = self.device.screencap()
        point = self.module._click_preset_button(self.context, box, image)
        self.assertEqual(point, (1011, 345))
        self.assertEqual(self.device.clicks[-1], (1011, 345))
        self.assertNotEqual(self.device.clicks[-1], (1015, 346),
                            "又退回固定偏移 (+672,+4) 了")

    # ② 读不到该文字 → 回退固定偏移
    def test_falls_back_to_fixed_offset_without_text(self):
        self.device.row_y = {"合成工厂": 342}
        self.device.no_preset_text = {"合成工厂"}
        box = [FACILITY_X, 342, NAME_W, NAME_H]
        image = self.device.screencap()
        point = self.module._click_preset_button(self.context, box, image)
        self.assertEqual(point, (1015, 346))
        self.assertEqual(self.device.clicks[-1], (1015, 346))
        self.assertTrue(any("回退固定偏移" in note for note in self.notes), self.notes)

    # ③ 行定位遇到动画中间帧要重试到稳定
    def test_locate_row_waits_until_frames_settle(self):
        self.device.row_y = {"合成工厂": 342}
        self.device.report_y = {"合成工厂": [356, 350, 342, 342]}
        box, image = self.module._locate_row(self.context, "合成工厂")
        self.assertIsNotNone(box)
        self.assertEqual(box[1], 342, "用了动画中间帧 y=356 定位")
        self.assertEqual([y for _n, y in self.device.report_log][:4], [356, 350, 342, 342])
        self.assertEqual(self.device.screencaps, 4, "没有逐帧比对就取框")
        self.assertEqual(image.shape[:2], (REF_H, REF_W))

    # ④ 点完弹窗为空 → 重定位再点一次（≤2 次），第二次命中后继续
    def test_retry_click_after_empty_modal(self):
        self.device.row_y = {"合成工厂": 342}
        self.device.red_rows = {"合成工厂"}
        # 名框这一轮一直报动画帧 y=356；真实按钮仍在 335..356
        self.device.report_y = {"合成工厂": [356] * 12}
        self.device.text_after = {"合成工厂": 1}  # 第一次右列读不到文字 → 兜底落空
        ok = self.module._process_facility(self.context, "合成工厂", {}, {})
        self.assertTrue(ok, "第二次点击命中后仍判失败：%s" % self.notes)
        preset_clicks = [c for c in self.device.clicks if c[0] > 900]
        self.assertEqual(preset_clicks[0], (1015, 360),
                         "第一次应当是兜底偏移（落空）")
        self.assertEqual(preset_clicks[1], self._button_point("合成工厂"),
                         "重算落点后应当点「驻员预设」文字框中心")
        self.assertFalse(self.device.red_rows & {"合成工厂"}, "切完预设没更新红脸")
        self.assertTrue(any(row["button"] == "工作中" for row in self.device.modal_rows)
                        or any("复核①通过" in note for note in self.notes), self.notes)

    # ⑤ 单设施失败只记 skipped，不终止整轮
    def test_single_facility_failure_does_not_kill_round(self):
        self.device.row_y = {"行星指挥部": 176, "能源发电站": 315, "合成工厂": 454}
        self.device.red_rows = {"能源发电站", "合成工厂"}
        # 该设施名框一直报动画帧 y=329（真实行在 315），两次点击都落空且读不到文字
        self.device.report_y = {"能源发电站": [329] * 12}
        self.device.no_preset_text = {"能源发电站"}
        ok = self.module.run_shift(self.context)
        self.assertTrue(ok, "单设施失败仍把整轮判死：%s" % self.notes)
        joined = " | ".join(self.notes)
        self.assertIn("能源发电站", joined)
        self.assertTrue(any("跳过 1 个" in note for note in self.notes), joined)
        self.assertTrue(any("合成工厂" in note for note in self.notes), joined)
        # 失败设施之后确实继续处理了下一个设施：合成工厂的「驻员预设」被点中
        self.assertTrue(any(c == self._button_point("合成工厂") for c in self.device.clicks),
                        "失败后没有继续处理下一个设施：%s" % self.device.clicks)
        self.assertEqual(self.hints, [True])


if __name__ == "__main__":
    unittest.main()
