r"""parse_count 的严格/降级两条路径（P-127）。

真机证据：2026-11-20 14:28 末日战线次数区连续 34 次读到 "次数：313"（原文 3/3），
旧实现只认 \d+/\d+ ⇒ 判成「读不出」⇒ 页判据 56s 超时失败。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

import ui_common  # noqa: E402


class ParseCountStrictTest(unittest.TestCase):
    def test_slash(self):
        self.assertEqual(ui_common.parse_count("次数：3/3"), (3, 3))

    def test_fullwidth_slash_and_spaces(self):
        self.assertEqual(ui_common.parse_count("体力 105 ／ 240"), (105, 240))

    def test_text_list_is_joined(self):
        self.assertEqual(ui_common.parse_count(["次数", "2/5"]), (2, 5))

    def test_none_and_garbage(self):
        self.assertIsNone(ui_common.parse_count(None))
        self.assertIsNone(ui_common.parse_count(""))

    def test_strict_wins_when_both_possible(self):
        # 严格路径先命中，不走降级（避免把 10/3 读成 1/03 之类）
        self.assertEqual(ui_common.parse_count("次数 10/3"), (10, 3))


class ParseCountMisreadTest(unittest.TestCase):
    """斜杠被 OCR 读成 1/l/I 的降级（P-127 真机场景）。"""

    def test_incident_text_313(self):
        self.assertEqual(ui_common.parse_count("次数：313 次数：313"), (3, 3))

    def test_three_of_twelve(self):
        self.assertEqual(ui_common.parse_count("剩余 3112 次"), (3, 12))

    def test_stamina_105_of_240(self):
        self.assertEqual(ui_common.parse_count("体力 1051240"), (105, 240))

    def test_lowercase_l_and_pipe_like(self):
        self.assertEqual(ui_common.parse_count("次数：2l3"), (2, 3))
        self.assertEqual(ui_common.parse_count("次数：2I3"), (2, 3))

    def test_cur_greater_than_max_is_rejected(self):
        # 3/2 是倒挂，真值不可能是次数；宁可读不出也不猜
        self.assertIsNone(ui_common.parse_count("次数：312"))

    def test_token_without_context_is_not_guessed(self):
        # 裸数字串（战力/UID）不许当次数：没有「次数/剩余/体力/券」语境词
        self.assertIsNone(ui_common.parse_count("3151"))
        self.assertIsNone(ui_common.parse_count("100388474"))

    def test_length_gap_beyond_one_is_rejected(self):
        self.assertIsNone(ui_common.parse_count("次数：31512"))

    def test_leading_zero_rejected(self):
        self.assertIsNone(ui_common.parse_count("次数：013"))


if __name__ == "__main__":
    unittest.main()
