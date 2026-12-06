# -*- coding: utf-8 -*-
"""P-242：任务奖励页「任务行 ↔ 进度 N/M」配对的行级回归。

事故：2026-11-29 11:53:30 真机 diag.fail「山脉·普通 进度跳变（0/1 → 3/1）：一次战斗
不该 +3，疑似读错行」。帧：dist/B/debug/lastwar/verify_no_gain_20261129_115330.png。
该帧里任务奖励页已滚到中间：顶部被裁掉一行（只剩 1/1），下面是
「通关当期历战试炼5次 3/5」「山脉·普通 0/1」「乐团·普通 0/1」…

旧实现按固定行带 ROW_BANDS 归行：卡片里进度小字比标题低约 38px、卡片节距约 124px，
而每条带只有 113px。列表一滚动，标题与进度就跨带错位，「通关 5 次」的 3/5 被
配给了 山脉·普通，再拿计划 need=1 打印成「0/1 → 3/1」。

下面的坐标全部按该帧 / fixtures 的离线 OCR box 1:1 抄录（不做 OCR，用例毫秒级）。
"""
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import test_lastwar_page as tp  # 复用它的 maa 桩与 lastwar_page 装载器，不抄第二遍


def _line(text, x, y, w, h):
    return {"text": text, "box": [x, y, w, h], "score": 0.95}


#: fixtures/lastwar/reward_page_1.png（列表顶部）实测 box。
LINES_TOP = [
    _line("通关当期历战试炼5次", 117, 200, 215, 27),                      # cy=213
    _line("2/5", 566, 238, 39, 27),                                      # cy=251
    _line("使用至少两名山脉阵营的队员通过普通级别", 120, 326, 414, 22),   # cy=337
    _line("的挑战", 117, 356, 71, 28),                                    # cy=370
    _line("0/1", 572, 364, 30, 21),                                       # cy=374
    _line("使用至少两名乐团阵营的队员通过普通级别", 121, 450, 413, 23),  # cy=461
    _line("的挑战", 117, 480, 71, 28),                                    # cy=494
    _line("0/1", 572, 488, 29, 21),                                       # cy=498
    _line("使用至少两名不朽阵营的队员通过普通级别", 122, 574, 412, 18),  # cy=583
    _line("的挑战", 117, 604, 71, 28),                                    # cy=618
    _line("0/1", 572, 612, 30, 21),                                       # cy=622
]

#: dist/B/debug/lastwar/verify_no_gain_20261129_115330.png 实测 box（滚到中间，顶部缺一行）。
LINES_SCROLLED = [
    _line("1/1", 580, 186, 20, 16),                                       # cy=194，属主被裁出画面
    _line("通关当期历战试炼5次", 117, 268, 215, 27),                      # cy=281
    _line("3/5", 566, 305, 39, 27),                                       # cy=318
    _line("使用至少两名山脉阵营的队员通过普通级别", 120, 394, 414, 22),   # cy=405
    _line("的挑战", 117, 424, 71, 28),                                    # cy=438
    _line("0/1", 572, 432, 30, 21),                                       # cy=442
    _line("使用至少两名乐团阵营的队员通过普通级别", 121, 517, 413, 23),  # cy=528
    _line("的挑战", 117, 547, 71, 28),                                    # cy=561
    _line("0/1", 572, 557, 29, 21),                                       # cy=567
    _line("使用至少两名不朽阵营的队员通过普通级别", 122, 643, 412, 18),  # cy=652
]


def _shift(lines, dy):
    out = []
    for row in lines:
        x, y, w, h = row["box"]
        out.append({"text": row["text"], "box": [x, y + dy, w, h], "score": row["score"]})
    return out


def _rows_by_key(rows):
    return {(row["faction"], row["difficulty"]): row for row in rows}


class ParsePairingTest(unittest.TestCase):
    def setUp(self):
        self.page = tp._page()
        self._saved_page = self.page.reward_page_visible
        self.page.reward_page_visible = lambda *a, **k: True

    def _parse(self, lines):
        return self.page.parse_reward_rows(lines)

    def test_01_normal_row_reads_its_own_progress(self):
        """① 正常一屏：山脉·普通读到自己那一行；战斗后 1/1 = 0/1 → 1/1。"""
        rows, _ignored = self._parse(LINES_TOP)
        key = _rows_by_key(rows)
        self.assertEqual(sorted(key), [("不朽", "普通"), ("乐团", "普通"), ("山脉", "普通")])
        for (faction, difficulty), row in key.items():
            self.assertEqual((row["cur"], row["need"]), (0, 1), (faction, difficulty))
            self.assertEqual(row["need_chars"], 2)
            self.assertNotIn("ambiguous", row)

        after = [dict(row) for row in LINES_TOP]
        for row in after:
            if row["text"] == "0/1" and 360 <= row["box"][1] <= 380:
                row["text"] = "1/1"  # 打完一场：山脉那一行变成 1/1
        rows, _ignored = self._parse(after)
        mountain = _rows_by_key(rows)[("山脉", "普通")]
        self.assertEqual((mountain["cur"], mountain["need"]), (1, 1))
        result = self.page.verify_gain(0, mountain["cur"], "山脉", "普通", mountain["need"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["kind"], "gain")

    def test_02_scrolled_frame_never_borrows_clear_5_progress(self):
        """② 滚到中间、顶部缺行：山脉·普通 只能读 0/1，绝不能读到「通关 5 次」的 3/5。"""
        rows, ignored = self._parse(LINES_SCROLLED)
        key = _rows_by_key(rows)
        self.assertIn(("山脉", "普通"), key)
        mountain = key[("山脉", "普通")]
        self.assertEqual(
            (mountain["cur"], mountain["need"]),
            (0, 1),
            "把 3/5 粘到阵营行上就是 2026-11-29 11:53 的「0/1 → 3/1」",
        )
        reasons = " ".join(str(item.get("reason") or "") for item in ignored)
        self.assertIn("不是阵营行", reasons, "「通关当期历战试炼5次」的 3/5 必须被剔除")
        self.assertIn("不在任何卡片带内", reasons, "顶部被裁掉那行的 1/1 必须落空，不许乱配")

    def test_03_two_progress_in_one_card_is_ambiguous(self):
        """③ 同一张卡里读到两个 N/M：标歧义，不许任取第一个。"""
        lines = [
            _line("使用至少两名山脉阵营的队员通过普通级别", 120, 326, 414, 22),  # cy=337
            _line("0/1", 572, 364, 30, 21),                                       # cy=374
            _line("1/1", 566, 372, 39, 21),                                       # cy=382
        ]
        rows, ignored = self._parse(lines)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(len(row["ambiguous"]), 2, row["ambiguous"])
        self.assertIsNone(row["cur"])
        self.assertIsNone(row["need"])
        self.assertIn(
            "同一行读到",
            " ".join(str(item.get("reason") or "") for item in ignored),
        )

    def test_04_clear_5_progress_never_glued_to_faction_row(self):
        """④ 「通关当期历战试炼5次」3/5 独占一条带，带内进度归并前就被剔除。"""
        lines = [
            _line("通关当期历战试炼5次", 117, 268, 215, 27),                  # cy=281
            _line("3/5", 566, 305, 39, 27),                                   # cy=318
            _line("使用至少两名山脉阵营的队员通过普通级别", 120, 394, 414, 22),  # cy=405
        ]
        rows, ignored = self._parse(lines)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["cur"], rows[0]["need"]), (0, 1))
        self.assertNotEqual(rows[0]["cur"], 3)
        dropped = [item for item in ignored if "3/5" in str(item.get("text") or "")]
        self.assertTrue(dropped, ignored)
        self.assertIn("不是阵营行", dropped[0]["reason"])

    def test_05_band_pairs_survive_screen_offset(self):
        """⑤ 整批行整体下移（相当于页面再滚一屏）后，配对结果必须一致。"""
        base, _ = self._parse(LINES_TOP)
        base_key = {k: (row["cur"], row["need"]) for k, row in _rows_by_key(base).items()}
        for dy in (68, -68, 124):
            rows, _ignored = self._parse(_shift(LINES_TOP, dy))
            got = {k: (row["cur"], row["need"]) for k, row in _rows_by_key(rows).items()}
            self.assertEqual(got, base_key, "整体偏移 %dpx 后配对变了" % dy)


class VerifyAmbiguousAbortTest(tp._StateCase):
    """③ 的落点：歧义必须让复查明确失败并留帧，而不是拿第一个数继续判 +1。"""

    def test_verify_aborts_when_row_is_ambiguous(self):
        queue = [
            {"faction": "山脉", "difficulty": "普通", "need_chars": 2, "cur": 0, "need": 1},
            {"faction": "乐团", "difficulty": "普通", "need_chars": 2, "cur": 0, "need": 1},
        ]
        self.write_state(queue=queue, index=0, current=dict(queue[0]))
        ambiguous_row = {
            "faction": "山脉",
            "difficulty": "普通",
            "cur": None,
            "need": None,
            "need_chars": 2,
            "band": 1,
            "ambiguous": ["0/1", "1/1"],
        }
        old_scan = self.page.scan_reward_rows
        self.page.scan_reward_rows = lambda *a, **k: ([ambiguous_row], [])
        try:
            ok = self.action("lastwar_verify_progress").run(
                tp._Ctx(), tp._Argv("历战试炼-复查进度", {}, tp._blank_image())
            )
        finally:
            self.page.scan_reward_rows = old_scan
        self.assertFalse(ok, "歧义必须判失败")
        state = self.read_state()
        self.assertIn("同一行读到多个进度", state["aborted"])
        self.assertIn("山脉·普通", state["aborted"])
        self.assertEqual(state["skipped"][-1]["kind"], "ambiguous")
        self.assertEqual(state["index"], 0, "失败时不许推进队列下标")


if __name__ == "__main__":
    unittest.main()
