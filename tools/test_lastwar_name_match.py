# -*- coding: utf-8 -*-
"""P-237h：历战换人「名字别名拖错卡」——名字解析必须严格化。

真机事故（2026-11-29 01:26:5x，dist/B/logs/agent-20261129.log）：
  候选列表第 3 行第 1 列被 OCR 读成「昆仑」（等级 23，maafw 原始 OCR
  {"text":"昆仑","box":[785,457,27,15],"score":0.9787}），
  resolve_character_name("昆仑") 因「短名被长名包含 -> ratio 0.99」被判成
  「昆仑·不朽」（90 级，slot7），于是拖起点变成 (850,435) = 23 级昆仑那张卡，
  拖偏/错人，整任务失败。

口径（本文件钉住）：
- 归一化后精确命中即返回；2 字及以下必须精确，绝不做包含/相似别名；
- 唯一的模糊只有「raw 长度 >= 3 且 similarity >= 0.75 且该相似名唯一」；
- 未收录（两表都没有正式名）按「·阵营」后缀推阵营，只用于阵营归属；
  无后缀又查不到的卡不当作任何阵营候选；
- P-238：characters_faction.json 收录的 125 个名字精确命中即返回（昆仑就是山脉的昆仑）；
- _faction_hits 同一正式名只认第一次出现。
"""

import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402  复用 maa stub / _patch


def load_team():
    return base.load_team_module()


def _patch(mod, **kw):
    return base._patch(mod, **kw)


class ResolveStrictNameTest(unittest.TestCase):
    """a/b/c：2 字短名绝不被长名吃掉；正式名精确命中；未收录不硬猜。"""

    def test_a_bare_kunlun_is_not_aliased_to_kunlun_buxiu(self):
        mod = load_team()

        self.assertEqual(
            mod.resolve_character_name("昆仑"),
            "昆仑",
            "2 字的「昆仑」必须精确命中阵营表里的昆仑，绝不能被并到「昆仑·不朽」",
        )
        self.assertNotEqual(mod.resolve_character_name("昆仑"), "昆仑·不朽")

    def test_b_recorded_full_name_resolves_to_itself(self):
        mod = load_team()

        self.assertEqual(mod.resolve_character_name("昆仑·不朽"), "昆仑·不朽")

    def test_c_unrecorded_tiancongyun_is_none(self):
        mod = load_team()

        self.assertEqual(
            mod.resolve_character_name("天丛云·山脉"),
            "天丛云·山脉",
            "P-238 阵营表收录后，精确命中就返回自身，不再按未收录处理",
        )
        self.assertEqual(mod.resolve_character_name("天丛云"), "天丛云")

    def test_d_two_char_names_require_exact_hit(self):
        mod = load_team()

        # 精确命中：卡提那 就是 卡提那（不是 卡提那·联域）
        self.assertEqual(mod.resolve_character_name("卡提那"), "卡提那")
        # 2 字前缀 / 2 字后缀都不得靠「包含」别名
        self.assertIsNone(mod.resolve_character_name("卡提"))
        self.assertIsNone(mod.resolve_character_name("联域"))

    def test_e_exact_wins_over_fuzzy_sibling(self):
        mod = load_team()

        self.assertEqual(mod.resolve_character_name("卡提那·联域"), "卡提那·联域")


class ResolveFuzzyBoundaryTest(unittest.TestCase):
    """d/e：3 字以上只允许「唯一相似且 >= 0.75」；0.74 不放行。"""

    def test_f_three_char_unique_similarity_hits(self):
        mod = load_team()

        self.assertEqual(
            mod.resolve_character_name("灼碧碧"),
            "灼碧",
            "3 字、唯一相似（0.80）允许命中",
        )

    def test_g_ratio_exactly_075_is_accepted(self):
        mod = load_team()
        saved = _patch(mod, CHARACTERS=[{"name": "AAAY"}])
        try:
            # SequenceMatcher("AAAX","AAAY").ratio() == 2*3/8 == 0.75
            self.assertEqual(mod.resolve_character_name("AAAX"), "AAAY")
        finally:
            base._restore(mod, saved)

    def test_h_ratio_074_is_rejected(self):
        mod = load_team()
        saved = _patch(mod, CHARACTERS=[{"name": "K" * 37 + "B" * 13}])
        try:
            # 2*37/100 == 0.74 < NAME_SIMILARITY_MIN
            self.assertIsNone(mod.resolve_character_name("K" * 37 + "C" * 13))
        finally:
            base._restore(mod, saved)

    def test_i_ambiguous_similarity_is_rejected(self):
        mod = load_team()
        # 两个候选都 >= 0.75 -> 不唯一 -> fail-closed
        saved = _patch(mod, CHARACTERS=[{"name": "AAAY"}, {"name": "AAAZ"}])
        try:
            self.assertIsNone(mod.resolve_character_name("AAAX"))
        finally:
            base._restore(mod, saved)


class NormalizeNameTest(unittest.TestCase):
    """i：OCR 空格 / 全角点 / 间隔号都要归一化后再比。"""

    def test_j_spaces_and_dot_variants(self):
        mod = load_team()

        for text in ("昆仑·不朽", "昆仑 ・ 不朽", "昆仑．不朽", " 昆仑 · 不朽 "):
            self.assertEqual(
                mod.resolve_character_name(text),
                "昆仑·不朽",
                "归一化没吃掉分隔符/空格：%r" % (text,),
            )

    def test_k_normalize_strips_dot_and_space(self):
        mod = load_team()

        self.assertEqual(mod._normalize_name(" 天丛云 · 山脉 "), "天丛云山脉")
        self.assertEqual(mod._normalize_name("昆仑．不朽"), "昆仑不朽")


class FactionHitsTest(unittest.TestCase):
    """b/c：_faction_hits 保持「一个正式名只认首次」，未收录按后缀推阵营并汇总告警。"""

    def test_l_duplicate_formal_name_keeps_first_slot(self):
        mod = load_team()

        hits = mod._faction_hits({0: "灼碧", 5: "灼碧"})

        self.assertEqual(hits, {"灼碧": 0})

    def test_m_unrecorded_name_with_faction_suffix_is_attributed(self):
        mod = load_team()

        with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
            hits = mod._faction_hits({3: "不存在·山脉", 4: "昆仑"})

        text = "\n".join(captured.output)

        self.assertEqual(hits.get("不存在·山脉"), 3, "后缀可推阵营的未收录卡要保留")
        self.assertEqual(hits.get("昆仑"), 4, "P-238 后昆仑是阵营表正式名，精确命中")
        self.assertIn("未收录", text)
        self.assertIn("山脉", text, "日志要写出按后缀推到的阵营")
        self.assertIn("不存在·山脉", text, "解析失败不许静默丢弃，要汇总点名")
        self.assertIn("阵营表也没有", text)

    def test_n_suffix_faction_helper_only_knows_six_factions(self):
        mod = load_team()

        self.assertEqual(mod.faction_suffix("天丛云·山脉"), "山脉")
        self.assertEqual(mod.faction_suffix("伊根·灭刃"), "灭刃")
        self.assertIsNone(mod.faction_suffix("卡提那·联域"), "联域不在历战 6 阵营里")
        self.assertIsNone(mod.faction_suffix("昆仑"), "无后缀 -> 推不出阵营")


class ResolveWarningTest(unittest.TestCase):
    """c：解析失败要留下 raw + 最接近名字 + ratio，方便事后定位收录缺口。"""

    def test_o_warning_contains_raw_closest_and_ratio(self):
        mod = load_team()

        with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
            self.assertIsNone(mod.resolve_character_name("不存在的卡"))

        text = "\n".join(captured.output)

        self.assertIn("不存在的卡", text)
        self.assertIn("最接近", text, "要写出最接近的正式名")
        self.assertIn("ratio", text)
        self.assertIn("阵营表也没有", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
