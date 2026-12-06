# -*- coding: utf-8 -*-
"""通行证领奖选点：行内优先 + 任务抽屉右边界护栏（P-221）。

背景（2026-11-26 17:32:42 实机 run，日志与两帧离线 OCR 已核实）：
    17:34:06,767 [领奖] 通行证每日 第1轮：点「全部领取」@(1175,318) box=(1130,304,91,28)
    17:34:08 点后无弹窗（no_claimable）
  box=(1130,304,91,28) 是**任务抽屉外**等级页右栏的常驻同名按钮（抽屉实测 x∈[168,1122]，
  行内按钮是「领取奖励」box=(941,198,91,28)）。点它既没领到奖，又把抽屉点关，
  随后 通行证_切每周 在等级页找不到页签 → 20s 超时
  （dist/B/logs/task_runs/20261126_173242_026_领奖_记忆门禁_failed.json: reco_timeout:通行证_每日领奖励）。

本文件守 5 件事，每条都对应一个已经发生过的错法：
  1. 行内「领取/领取奖励」与常驻「全部领取」同存 ⇒ 必须点行内（旧代码 batch 优先 ⇒ 红）；
  2. 行内无可点、只有常驻按钮时，选点函数仍返回 batch —— 点不点由 run() 的保守策略决定；
  3. 抽屉可见、且命中的点击点落在抽屉右边界外 ⇒ 该 batch 候选作废（17:34 穿透事故）；
  4. no_claimable / nothing / unconfirmed 的行为与旧版一致（不把 19:06、P-122 已闭环的改坏）；
  5. 点击坐标仍是 OCR 框中心（截图恒 1280×720，见 decisions-ROI基准依赖720归一-20261126），
     并钉住「不做二次缩放」：scale_point((1280,720), p) == p。

复用 tools/test_pass_claim_action.py 的 stub maa 加载器与脚本化上下文（不重复造轮子，也不删它的用例）。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from test_pass_claim_action import (  # noqa: E402 - 必须先补 sys.path
    CLAIM_BOX,
    CLAIM_CENTER,
    CLAIM_LABELS,
    _load_ocr,
    _load_ui_mask,
    _UiMaskCase,
)

# 2026-11-26 17:34:03 帧（任务抽屉打开）实测几何（1280×720 截图坐标）。
PANEL_TAB = (234, 152, 104, 30)     # 「每日任务」页签 —— 抽屉可见的判据（_pass_claim_page_visible）
ROW_BOX = (941, 198, 91, 28)        # 抽屉内行按钮「领取奖励」
ROW_CENTER = (ROW_BOX[0] + ROW_BOX[2] // 2, ROW_BOX[1] + ROW_BOX[3] // 2)  # (986, 212)
PANEL_RIGHT_MEASURED = 1122         # 抽屉右边界实测；常驻按钮左边缘 1130 在它之外
FRAME_P221 = ROOT / "dist" / "B" / "screenshots" / "2026-11-26" / "领取奖励" / "173403-218.png"


class PassClaimChoiceTests(_UiMaskCase):
    """选点函数与动作层的组合行为（OCR/弹窗全部脚本化）。"""

    def choice(self, items):
        return self.ui_mask._pass_claim_choice(items)

    # -- 1) 行内优先 --------------------------------------------------------
    def test_row_wins_when_row_and_persistent_batch_coexist(self):
        """行内「领取奖励」+ 常驻「全部领取」同存 ⇒ 点行内框中心，绝不点常驻按钮。"""
        panel = [("每日任务", PANEL_TAB), ("全部领取", CLAIM_BOX), ("领取奖励", ROW_BOX)]
        done = [("每日任务", PANEL_TAB), ("全部领取", CLAIM_BOX), ("已领取", ROW_BOX)]
        self.script([panel, done], [True])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "first": True})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [ROW_CENTER],
                         "必须点行内「领取奖励」，点 (1175,318) 会穿透到抽屉外的等级页并把抽屉点关")
        self.assertNotIn(CLAIM_CENTER, context.controller.clicks)
        self.assertEqual(self.ui_mask.PASS_CLAIM_STATE["claimed"], 1)
        self.assertEqual(self.closed, ["item_popup"])

    def test_choice_reason_is_row(self):
        panel = [("每日任务", PANEL_TAB), ("全部领取", CLAIM_BOX), ("领取奖励", ROW_BOX)]
        box, text, reason = self.choice(panel)
        self.assertEqual(reason, "row")
        self.assertEqual(box, ROW_BOX)
        self.assertEqual(text, "领取奖励")

    # -- 2) 只有常驻按钮时选点函数仍返回 batch（点不点由 run() 决定）-------
    def test_batch_is_selected_when_no_row(self):
        items = [("全部领取", CLAIM_BOX), ("已领取", ROW_BOX)]
        box, text, reason = self.choice(items)
        self.assertEqual(reason, "batch")
        self.assertEqual(box, CLAIM_BOX)

    # -- 3) 抽屉右边界护栏 --------------------------------------------------
    def test_batch_hit_outside_panel_is_dropped_when_panel_visible(self):
        """抽屉可见 + 命中点击点在抽屉右边界外 ⇒ 候选作废（P-221 的正解）。"""
        items = [("每日任务", PANEL_TAB), ("已领取", ROW_BOX), ("全部领取", CLAIM_BOX)]
        box, text, reason = self.choice(items)
        self.assertIsNone(box)
        self.assertEqual(reason, "batch_outside")

        self.script([items], [False])
        ok, context = self.run_action({"stage": "通行证每周", "labels": CLAIM_LABELS, "max_rounds": 6})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [], "抽屉外的常驻按钮一次都不许点")
        results = [event["result"] for event in self.events()]
        self.assertIn("no_claimable", results)
        details = " ".join(str(event.get("detail")) for event in self.events())
        self.assertIn("batch_outside", details, "归因要写清是「命中在抽屉外」，别再只写 no_claimable")

    def test_batch_inside_panel_stays_a_candidate(self):
        """护栏只排除落在抽屉外的命中，不许把抽屉内的同名列一起废掉。

        抽屉内的「已领取」行也算锚点（它才给出抽屉真实内宽 ≈1032）；
        只有命中点在所有抽屉内元素右侧时才判越界。
        """
        items = [("每日任务", PANEL_TAB), ("已领取", ROW_BOX), ("全部领取", (900, 304, 91, 28))]
        box, text, reason = self.choice(items)
        self.assertEqual(reason, "batch")
        self.assertEqual(box, (900, 304, 91, 28))

    def test_panel_right_is_derived_from_panel_content(self):
        """边界用抽屉内可读元素（页签 + 行内按钮）推导，永远小于抽屉外的按钮左边缘。"""
        items = [("每日任务", PANEL_TAB), ("领取奖励", ROW_BOX), ("全部领取", CLAIM_BOX)]
        right = self.ui_mask._pass_claim_panel_right(items)
        self.assertLess(right, CLAIM_BOX[0], "抽屉边界必须挡住 (1130,304) 那个抽屉外按钮")
        self.assertLessEqual(right, PANEL_RIGHT_MEASURED)
        # 一个抽屉内元素都读不到时退回实测常量，不许变成 0（否则护栏等于全放行/全拦）
        self.assertEqual(self.ui_mask._pass_claim_panel_right([("全部领取", CLAIM_BOX)]),
                         PANEL_RIGHT_MEASURED)

    # -- 4) 旧行为不许改坏 --------------------------------------------------
    def test_persistent_button_alone_is_never_clicked(self):
        """行内已领取 + 常驻按钮 + 抽屉不可见 ⇒ 不点，记 no_claimable（19:06 修法）。"""
        items = [("全部领取", CLAIM_BOX), ("已领取", ROW_BOX)]
        self.script([items], [False])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [])
        self.assertIn("no_claimable", [event["result"] for event in self.events()])

    def test_nothing_to_claim_when_no_button_at_all(self):
        items = [("已领取", ROW_BOX), ("前往", (1150, 380, 50, 24))]
        self.script([items], [False])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "first": True})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [])
        self.assertIn("nothing", [event["result"] for event in self.events()])

    def test_row_only_without_popup_is_unconfirmed(self):
        """行内有「领取」但点后没有获得物品弹窗 ⇒ 点 1 次 + unconfirmed（P-122 口径）。"""
        items = [("每日任务", PANEL_TAB), ("领取", (930, 300, 45, 24))]
        self.script([items], [False])
        ok, context = self.run_action({"stage": "通行证每周", "labels": CLAIM_LABELS, "max_rounds": 1})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [(930 + 22, 300 + 12)])
        results = [event["result"] for event in self.events()]
        self.assertIn("unconfirmed", results)
        self.assertNotIn("claimed", results)

    # -- 5) 坐标口径 --------------------------------------------------------
    def test_click_point_is_box_center_without_double_scaling(self):
        import viewport

        items = [("领取奖励", ROW_BOX)]
        self.script([items], [True])
        ok, context = self.run_action({"stage": "通行证每日", "labels": CLAIM_LABELS, "max_rounds": 1})
        self.assertTrue(ok)
        self.assertEqual(context.controller.clicks, [ROW_CENTER])
        self.assertEqual(viewport.REFERENCE_SIZE, (1920, 1080))
        # 截图恒 1280×720（P-207）：OCR 框已是截图坐标，点它不会二次缩放。
        # 反证口径：把该点按 1920 基准记的坐标经 scale_point 落回 1280，必须还原成同一个像素
        # （若有人给 OCR 框再套一次 scale_point，会得到 (657,141) 这类 ×0.667 错位点）。
        baseline_1920 = (round(ROW_CENTER[0] * 1920 / 1280), round(ROW_CENTER[1] * 1080 / 720))
        self.assertEqual(viewport.scale_point((1280, 720), baseline_1920), ROW_CENTER)
        self.assertNotEqual(viewport.scale_point((1280, 720), ROW_CENTER), ROW_CENTER)


class PassClaimChoiceFrameTests(unittest.TestCase):
    """真帧：用 17:34:03 事故帧的离线 OCR 结果跑选点，钉住「选行内、不选抽屉外」。"""

    def setUp(self):
        if not FRAME_P221.exists():
            raise unittest.SkipTest("缺 17:34:03 事故帧：%s" % FRAME_P221)
        try:
            self.ocr = _load_ocr()
            image = self.ocr.read_png(FRAME_P221)
            self.tasker, self.controller = self.ocr.build_tasker(image)
        except (SystemExit, Exception) as exc:  # noqa: BLE001 - 离线 OCR 不可用就跳过
            raise unittest.SkipTest("离线 OCR 不可用（%s: %s）" % (exc.__class__.__name__, exc))
        self.items = [(row["text"], tuple(row["pipeline_1280"]))
                      for row in self.ocr.probe(self.tasker, image, [0, 0, 1280, 720])]
        self.ui_mask = _load_ui_mask()

    def test_real_frame_choice_picks_row_inside_panel(self):
        box, text, reason = self.ui_mask._pass_claim_choice(self.items)
        self.assertEqual(reason, "row", "实机行按钮文案是「领取奖励」，抽屉外还有「全部领取」")
        self.assertIn("领取奖励", text)
        self.assertLessEqual(abs(box[0] - ROW_BOX[0]), 8, "行内按钮横坐标应与实测一致：%s" % (box,))
        self.assertTrue(any(abs(box[1] - y) <= 8 for y in (198, 315, 428, 546)),
                        "行内按钮纵坐标应落在实测四行之一：%s" % (box,))

    def test_real_frame_panel_right_excludes_persistent_button(self):
        right = self.ui_mask._pass_claim_panel_right(self.items)
        batch = [box for text, box in self.items if "全部领取" in text]
        self.assertTrue(batch, "整屏应能读到抽屉外的「全部领取」")
        self.assertLess(right, batch[0][0],
                        "抽屉边界 %d 必须小于抽屉外按钮左边缘 %d" % (right, batch[0][0]))


if __name__ == "__main__":
    unittest.main()
