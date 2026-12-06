# -*- coding: utf-8 -*-
"""P-182：限时贸易所芯片箱白名单只收「来源只有商店」的芯片。

背景：白名单原先写死 11-05 货架上的 10 件芯片箱，货架轮换后整批匹配失效。
2026-11-25 用户口径（m12918/m13574）：按获取来源过滤——只有「每日商店（限时贸易所）」
和「角斗场商店兑换」这类商店来源的芯片才进白名单；主线可刷、周末嵌合可刷、
镜像竞技独有的一律排除。本文件把这条规则钉在配置上，防止以后又把可刷的芯片加回去。
"""

import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

from limited_trade import CHIP_TYPES, DEFAULT_SETTINGS, build_whitelist  # noqa: E402


CONFIG = json.loads((ROOT / "config" / "purchase_whitelist.json").read_text(encoding="utf-8-sig"))
INTERFACE = json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig"))
STORE = CONFIG["stores"]["limited_trade"]

# 图流（全芯片词条推荐—图流 26-10-28）+ wiki 核对：来源只有商店/角斗场商店的 7 个芯片。
SHOP_ONLY_CHIPS = ("装填", "精力", "连击", "痛击", "扩大", "重击", "特防")
# 被排除的芯片必须写明它多出来的那条来源，禁止无理由删除。
EXCLUDED = {
    "R4征服芯片箱": "主线",
    "R5钝化芯片箱": "主线",
    "R4神速芯片箱": "主线",
    "R5蓄能芯片箱": "主线",
    "R4屏障芯片箱": "主线",
    "R4乘风芯片箱": "主线",
    "R5光幕芯片箱": "主线",
    "R4神威芯片箱": "主线",
    "R4穿甲芯片箱": "嵌合",
    "R4重伤芯片箱": "主线",
    "R4协击芯片箱": "镜像竞技",
    "R4反击芯片箱": "镜像竞技",
}


def test_whitelist_only_keeps_shop_sourced_chips():
    assert tuple(STORE["chip_types"]) == SHOP_ONLY_CHIPS
    assert CHIP_TYPES == SHOP_ONLY_CHIPS, CHIP_TYPES
    rule = STORE["source_rule"]
    assert "商店" in rule and "角斗场" in rule and "主线" in rule


def test_kept_boxes_stay_disabled_until_user_approves_spending():
    for item in STORE["items"]:
        assert item["enabled"] is False, item
        assert item["currency"] == "ingame"
        assert isinstance(item["max_price"], int) and item["max_price"] > 0
        # items 里的货架名只能是白名单内芯片，防止又混进可刷芯片
        chip = item["name"][2:-3]
        assert chip in SHOP_ONLY_CHIPS, item


def test_excluded_chips_each_record_their_second_source():
    excluded = STORE["excluded_by_source_rule"]
    assert set(excluded) == set(EXCLUDED), sorted(set(EXCLUDED) ^ set(excluded))
    for name, marker in EXCLUDED.items():
        assert marker in excluded[name], (name, excluded[name])
    for name in EXCLUDED:
        assert name[2:-3] not in CHIP_TYPES, name


def test_shelf_unseen_types_are_declared_but_still_whitelisted():
    """图流标了来源、但货架还没实机见过的类型单独记着；白名单照样覆盖它们。"""
    unseen = set(STORE.get("unseen_shelf_types") or ())
    assert unseen <= set(SHOP_ONLY_CHIPS)
    assert set(SHOP_ONLY_CHIPS) - unseen <= {"装填", "痛击"}


def test_interface_only_exposes_the_kept_chip_types():
    options = INTERFACE["option"]
    types = options["限时贸易_芯片箱类型"]
    assert [case["name"] for case in types["cases"]] == list(CHIP_TYPES)
    assert types["default_case"] == list(CHIP_TYPES)
    quality = {name for name in options if name.endswith("芯片箱品质")}
    assert quality == {"限时贸易_%s芯片箱品质" % chip for chip in CHIP_TYPES}, quality
    for chip in CHIP_TYPES:
        box = options["限时贸易_%s芯片箱品质" % chip]
        assert box["label"] == chip
        assert [case["name"] for case in box["cases"]] == ["R4", "R5"]


def test_build_whitelist_never_emits_a_scrapable_chip_box():
    settings = dict(DEFAULT_SETTINGS)
    settings.update({
        "materials": False,
        "training": False,
        "skill_books": set(),
        "modules": False,
        "chip_boxes": True,
        "chip_types": set(CHIP_TYPES),
        "chip_rarities": {chip: {"R4", "R5"} for chip in CHIP_TYPES},
    })
    whitelist = set(build_whitelist(settings))
    assert whitelist == {"%s%s芯片箱" % (rarity, chip)
                         for chip in CHIP_TYPES for rarity in ("R4", "R5")}
    for chip in ("征服", "钝化", "神速", "蓄能", "屏障", "乘风", "光幕", "神威", "穿甲", "重伤"):
        assert not any(chip in name for name in whitelist), chip
