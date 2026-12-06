# -*- coding: utf-8 -*-
"""P-238：历战换人接入阵营表（agent/characters_faction.json）。

真机背景：2026-11-29 02:16–02:40 在 127.0.0.1:16416 逐阵营「筛选 → 所属小队」
抓了 39 帧，人工复核出 125 个角色 → 所属小队，写进 characters_faction.json；
其中 aliases 是同一批抓取里实际观察到的 OCR 误读（游戏写「袅韵」、OCR 只读出「韵」）。

本文件钉住的口径：
- faction_of 先查 factions 正向表、再查 aliases；查不到返回 None；
- resolve_character_name 精确命中 characters.json 或阵营表即返回；alias 先于模糊；
  模糊候选集扩到两表并集，但 2 字只认精确、>=3 字才允许 0.75 唯一相似；
- 昆仑（山脉）与 昆仑·不朽（不朽）、卡提那（灭刃）与 卡提那·联域（联域）
  各自归自己阵营，不许互相串；
- 阵营表缺失只 warning 一次并降级为「仅后缀」，绝不抛异常。
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402  复用 maa stub / _patch


def load_team():
    return base.load_team_module()


def _patch(mod, **kw):
    return base._patch(mod, **kw)


def _reset(mod):
    reset = getattr(mod, "_reset_faction_cache", None)

    if reset is not None:
        reset()


class FactionOfTest(unittest.TestCase):
    """faction_of：正向表 + 别名；未知名字返回 None。"""

    def test_faction_of_known_members(self):
        mod = load_team()

        expected = {
            "袅韵": "乐团",
            "卡提那": "灭刃",
            "卡提那·联域": "联域",
            "昆仑": "山脉",
            "昆仑·不朽": "不朽",
        }

        for name, faction in expected.items():
            with self.subTest(name=name):
                self.assertEqual(mod.faction_of(name), faction)

    def test_faction_of_alias_member(self):
        mod = load_team()

        self.assertEqual(mod.faction_of("韵"), "乐团")
        self.assertEqual(mod.faction_of("绯"), "不朽")

    def test_faction_of_unknown_is_none(self):
        mod = load_team()

        self.assertIsNone(mod.faction_of("不存在的卡"))
        self.assertIsNone(mod.faction_of(""))


class AliasResolveTest(unittest.TestCase):
    """alias 必须先于模糊匹配，返回 alias 指向的正式名。"""

    def test_alias_returns_official_name(self):
        mod = load_team()

        expected = {
            "韵": "袅韵",
            "绯": "绯猁",
            "熔": "熔铄",
            "夜": "夜暝",
        }

        for raw, real in expected.items():
            with self.subTest(raw=raw):
                self.assertEqual(mod.resolve_character_name(raw), real)

    def test_alias_beats_fuzzy(self):
        mod = load_team()

        # 2 字的「琵音」若走模糊根本不可能命中；alias 必须直接给 琶音。
        self.assertEqual(mod.resolve_character_name("琵音"), "琶音")

    def test_non_alias_short_name_still_requires_exact(self):
        mod = load_team()

        self.assertIsNone(
            mod.resolve_character_name("卡提"),
            "2 字且不是 alias，绝不允许模糊/包含",
        )


class ResolveWithFactionTableTest(unittest.TestCase):
    """精确命中阵营表即返回；昆仑 不许被并到 昆仑·不朽。"""

    def test_bare_kunlun_resolves_to_itself(self):
        mod = load_team()

        self.assertEqual(mod.resolve_character_name("昆仑"), "昆仑")
        self.assertNotEqual(mod.resolve_character_name("昆仑"), "昆仑·不朽")

    def test_faction_suffix_name_resolves(self):
        mod = load_team()

        self.assertEqual(mod.resolve_character_name("天丛云·山脉"), "天丛云·山脉")
        self.assertEqual(mod.resolve_character_name("天丛云"), "天丛云")
        self.assertNotEqual(
            mod.resolve_character_name("天丛云"),
            "天丛云·山脉",
        )

    def test_two_char_non_table_name_stays_none(self):
        mod = load_team()

        # 洛贝拉在 characters.json 里（但没有阵营归属），精确命中仍返回自身；
        # 阵营表缺失的只是「所属小队」，不能因此把角色判成不存在。
        self.assertEqual(mod.resolve_character_name("洛贝拉"), "洛贝拉")
        self.assertIsNone(mod.faction_of("洛贝拉"))
        self.assertIsNone(mod.resolve_character_name("不存在的卡"))


class FactionHitsTest(unittest.TestCase):
    """_faction_hits：无后缀也能归阵营；按 faction 过滤时不串阵营；重名只认首个。"""

    def test_no_suffix_name_is_still_a_member(self):
        mod = load_team()

        hits = mod._faction_hits({0: "袅韵"})

        self.assertIn("袅韵", hits)
        self.assertIsNone(mod.faction_suffix("袅韵"))
        self.assertEqual(mod.faction_of("袅韵"), "乐团")

    def test_faction_filter_does_not_cross_kunlun(self):
        mod = load_team()
        names = {0: "昆仑", 1: "昆仑·不朽"}

        mountain = mod._faction_hits(names, faction="山脉")
        immortal = mod._faction_hits(names, faction="不朽")

        self.assertEqual(mountain, {"昆仑": 0})
        self.assertEqual(immortal, {"昆仑·不朽": 1})

    def test_faction_filter_does_not_cross_katina(self):
        mod = load_team()
        names = {2: "卡提那", 3: "卡提那·联域"}

        self.assertEqual(mod._faction_hits(names, faction="灭刃"), {"卡提那": 2})
        self.assertEqual(
            mod._faction_hits(names, faction="联域"),
            {"卡提那·联域": 3},
        )

    def test_unowned_character_dropped_from_faction_candidates(self):
        mod = load_team()

        # 洛贝拉/乌琳 这类 harvest 的 unresolved 在 characters.json 里、但阵营表没收录：
        # fail-closed 不当作任何阵营候选（宁可少一张，也不能放它去拖错卡）。
        hits = mod._faction_hits(
            {0: "洛贝拉", 1: "袅韵", 2: "昆仑"},
            faction="山脉",
        )

        self.assertNotIn("洛贝拉", hits, "阵营表无归属的卡不参与任何阵营")
        self.assertEqual(hits.get("昆仑"), 2)
        self.assertNotIn("袅韵", hits, "已知属于乐团的卡不能混进山脉")

    def test_same_name_keeps_first_slot(self):
        mod = load_team()

        hits = mod._faction_hits({4: "袅韵", 1: "袅 韵"})

        self.assertEqual(hits.get("袅韵"), 1)


class MissingFactionMapTest(unittest.TestCase):
    """文件缺失：只 warning、faction_of 返回 None、任务不崩。"""

    def test_missing_file_warns_once_and_degrades(self):
        mod = load_team()
        tmp = tempfile.mkdtemp(prefix="p238_nofaction_")
        saved = _patch(mod, FACTION_MAP_PATH=os.path.join(tmp, "missing.json"))

        try:
            _reset(mod)

            with self.assertLogs(mod.log, level="WARNING") as captured:
                self.assertIsNone(mod.faction_of("袅韵"))

            joined = "\n".join(captured.output)
            self.assertIn("阵营表", joined)
            self.assertIn("·后缀", joined)

            # 没有阵营表时 昆仑 只在 characters.json 里？没有 ⇒ 必须 fail-closed。
            self.assertIsNone(mod.resolve_character_name("昆仑"))
        finally:
            _patch(mod, **saved)
            _reset(mod)
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
