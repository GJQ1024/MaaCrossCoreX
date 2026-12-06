# -*- coding: utf-8 -*-
"""P-250：闭集后处理（限定词表 + 字形混淆表 + 唯一性）。

背景（真机第 3 轮 2026-11-29 23:44，虫洞）：「幽兰」被 OCR 读成「楼兰」，两字名只认精确
⇒ _faction_hits 把这张卡丢掉、身份核对再拒一次，整个虫洞阵营被剔除。
用户 2026-11-30 m15081 拍板走 A 路线：不改模型、不加包体，用「当前阵营名单 + 字形混淆表
+ 唯一性校验」把形近误识收口；闭集也认不出的原文落 config/lastwar_ocr_unknown.jsonl，
给将来微调 rec 攒样本。
"""

import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")


def _load_helper():

    path = os.path.join(TOOLS, "test_lastwar_place_retry.py")
    spec = importlib.util.spec_from_file_location("lastwar_closed_set_helper", path)

    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module


HELPER = _load_helper()
load_team_module = HELPER.load_team_module
_FakeDiag = HELPER._FakeDiag


def _synthetic_faction(mod, members, faction="虫洞"):
    """把阵营表换成合成名单，避免测试依赖真实角色收录。"""

    names = {}
    owner = {}

    for name in members:

        names[mod._normalize_name(name)] = name
        owner[mod._normalize_name(name)] = faction

    data = {
        "factions": {faction: list(members)},
        "aliases": {},
        "names": names,
        "name_faction": owner,
        "alias_target": {},
        "alias_faction": {},
    }

    mod._faction_data = lambda: data
    mod.CHARACTERS = []

    return data


class ResolveInFactionTest(unittest.TestCase):
    """闭集对齐：真实阵营表上的形近字 / 精确 / 跨阵营不串。"""

    def test_confusable_two_char_name(self):

        mod = load_team_module()

        self.assertEqual(mod.resolve_in_faction("楼兰", "虫洞"), "幽兰")

    def test_confusable_does_not_cross_faction(self):

        mod = load_team_module()

        self.assertIsNone(mod.resolve_in_faction("楼兰", "气象"))

    def test_exact_name_still_works(self):

        mod = load_team_module()

        self.assertEqual(mod.resolve_in_faction("幽兰", "虫洞"), "幽兰")
        self.assertEqual(mod.resolve_in_faction("裂空", "气象"), "裂空")

    def test_other_faction_member_rejected(self):

        mod = load_team_module()

        # 裂空在气象，不在虫洞 ⇒ 闭集内找不到，宁可 None
        self.assertIsNone(mod.resolve_in_faction("裂空", "虫洞"))

    def test_confusable_and_ambiguous_returns_none(self):

        mod = load_team_module()
        _synthetic_faction(mod, ["幽兰", "幽蓝"])

        # 两个候选的形近 key 分别是 幽兰 / 幽蓝，'幽岚' 对两边 ratio 都 0.5、打平 ⇒ 不猜
        self.assertIsNone(mod.resolve_in_faction("幽岚", "虫洞"))

    def test_confusable_unique_hit(self):

        mod = load_team_module()
        _synthetic_faction(mod, ["幽兰", "女王蜂"])

        self.assertEqual(mod.resolve_in_faction("楼兰", "虫洞"), "幽兰")


class NamesAgreeFactionTest(unittest.TestCase):
    """_names_agree：有阵营上下文时按闭集判定，无上下文保持原严格口径。"""

    def test_faction_context_accepts_confusable(self):

        mod = load_team_module()
        mod._reset_swap_state()
        mod._SWAP["faction"] = "虫洞"

        self.assertTrue(mod._names_agree("楼兰", "幽兰"))

    def test_without_faction_context_strict(self):

        mod = load_team_module()
        mod._reset_swap_state()
        mod._SWAP["faction"] = None

        self.assertFalse(mod._names_agree("楼兰", "幽兰"))

    def test_restore_style_name_falls_back(self):

        mod = load_team_module()
        mod._reset_swap_state()
        mod._SWAP["faction"] = "虫洞"

        # 收尾还原要按原队伍成员拖回，不能被当前阵营限制住
        self.assertTrue(mod._names_agree("昆仑·不朽", "昆仑·不朽"))


class FactionHitsClosedSetTest(unittest.TestCase):
    """_faction_hits：解析不到正式名时先走闭集，再退回 ·后缀 占位。"""

    def test_unresolved_name_recovered_by_closed_set(self):

        mod = load_team_module()

        hits = mod._faction_hits({0: "楼兰", 1: "女王蜂"}, faction="虫洞")

        self.assertEqual(hits.get("幽兰"), 0)
        self.assertEqual(hits.get("女王蜂"), 1)

    def test_no_faction_context_keeps_old_behaviour(self):

        mod = load_team_module()

        hits = mod._faction_hits({0: "楼兰"})

        self.assertNotIn("幽兰", hits)

    def test_unknown_name_recorded(self):

        mod = load_team_module()
        records = []

        def fake_record(raw, faction, best_name, ratio):

            records.append((raw, faction, best_name, ratio))

        mod._record_unknown_name = fake_record

        hits = mod._faction_hits({0: "楼壁"}, faction="虫洞")

        self.assertNotIn("幽兰", hits)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][0], "楼壁")
        self.assertEqual(records[0][1], "虫洞")


if __name__ == "__main__":

    unittest.main(verbosity=2)
