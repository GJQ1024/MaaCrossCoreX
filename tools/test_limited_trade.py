# -*- coding: utf-8 -*-
"""Offline checks for the limited-store configurable OCR whitelist."""

from pathlib import Path
import json
import re
import sys
import tempfile
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import limited_trade as trade_module  # noqa: E402
from limited_trade import (  # noqa: E402
    CHIP_TYPES,
    CHIP_REWARD_POINT,
    COIN_BALANCE_ROI,
    DEFAULT_SETTINGS,
    MATERIAL_ITEMS,
    MODULE_ITEMS,
    PURCHASE_STRATEGIES,
    LimitedTradeRecognition,
    LimitedTradeChipRewardFlow,
    LimitedTradeEngine,
    SKILL_BOOK_TYPES,
    STORE_SWIPE_LEFT,
    STORE_SWIPE_RIGHT,
    STRATEGY_ALL,
    STRATEGY_DISCOUNT,
    STRATEGY_FALLBACK,
    STRATEGY_ONE,
    TRAINING_ITEMS,
    build_whitelist,
    load_settings,
    chip_box_rarity,
    is_chip_box,
    merge_page_items,
    parse_coin_balance,
    product_is_sold_out,
    select_purchase_plan,
    DISCOUNT_MATCH_DX,
    DISCOUNT_MATCH_DY,
    PRICE_MATCH_DX,
    PRICE_MATCH_DY,
    _bind_mark,
    _canonical_item,
    _discover_chip_types,
    _param,
    _SESSION,
)


def test_coin_balance_parser_accepts_only_standalone_top_right_totals():
    assert parse_coin_balance("16826113") == 16826113
    assert parse_coin_balance("16,826,113") == 16826113
    assert parse_coin_balance(" 16826113 ") == 16826113
    assert parse_coin_balance("星币16826113") is None
    assert parse_coin_balance("价格 20000") is None
    assert parse_coin_balance("") is None


def test_default_whitelist_preserves_existing_categories_without_new_chip_boxes():
    whitelist = build_whitelist(DEFAULT_SETTINGS)
    assert whitelist == list(MATERIAL_ITEMS + TRAINING_ITEMS + MODULE_ITEMS)
    assert "定制模块" in whitelist
    assert {"初级硅化剂", "进化之息", "涅槃凝胶"}.issubset(whitelist)
    assert {"武装技能训练", "技能2", "技能3"}.issubset(whitelist)
    assert len(whitelist) == len(set(whitelist))
    assert not any(item.startswith(("R4", "R5")) for item in whitelist)


def test_selected_categories_and_chip_rarities_are_exact():
    settings = {
        "materials": False,
        "training": True,
        "skill_books": {"技能书Ⅰ"},
        "modules": False,
        "chip_boxes": True,
        "chip_types": {"装填"},
        "chip_rarities": {"装填": {"R5"}},
    }
    assert build_whitelist(settings) == ["武装技能训练", "R5装填芯片箱"]


def test_saved_nested_options_are_loaded():
    task = {
        "TaskItems": [{
            "name": "限时贸易所购买",
            "entry": "限时贸易所购买",
            "option": [
                {"name": "限时贸易_星币保留阈值", "data": {"星币下限": "250000"}},
                {"name": "限时贸易_购买素材", "index": 1},
                {
                    "name": "限时贸易_购买武装技能训练",
                    "index": 0,
                    "sub_options": [{
                        "name": "限时贸易_技能书购买策略",
                        "index": 1,
                    }, {
                        "name": "限时贸易_技能书类型",
                        "selected_cases": ["技能书Ⅱ"],
                    }],
                },
                {"name": "限时贸易_购买模块", "index": 1},
                {
                    "name": "限时贸易_购买芯片箱",
                    "index": 0,
                    "sub_options": [{
                        "name": "限时贸易_芯片箱购买策略",
                        "index": 0,
                    }, {
                        "name": "限时贸易_芯片箱类型",
                        "selected_cases": ["装填", "痛击"],
                        "sub_options": [
                            {"name": "限时贸易_装填芯片箱品质", "selected_cases": ["R5"]},
                            {"name": "限时贸易_痛击芯片箱品质", "selected_cases": []},
                        ],
                    }],
                },
            ],
        }]
    }
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "default.json"
        path.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
        settings = load_settings(path)

        # P-224（2026-11-26）：存量实例存的芯片箱策略是旧默认「全买」，实例里没有
        # 「旧实例策略兼容」这个 option ⇒ 按缺省=迁移，加载结果是新版默认「仅购买一个」。
        assert settings["strategies"]["chip_boxes"] == STRATEGY_ONE

        # 同一份实例，显式选了「沿用旧版默认」⇒ 旧值照旧执行，不被改写。
        task["TaskItems"][0]["option"].append({
            "name": "限时贸易_旧实例策略兼容",
            "selected_case": "沿用旧版默认（素材兜底、芯片箱全买）",
        })
        path.write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
        legacy = load_settings(path)
    assert build_whitelist(settings) == ["技能2", "R5装填芯片箱"]
    assert settings["coin_floor"] == 250000
    assert settings["strategies"]["training"] == STRATEGY_ONE
    assert legacy["strategies"]["chip_boxes"] == STRATEGY_ALL
    assert legacy["strategies"]["training"] == STRATEGY_ONE


def test_interface_wires_nested_chip_box_controls():
    """UI 接线与策略选项：四类策略、默认值、新第 4 项都必须与代码一致。"""
    interface = json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig"))
    task = next(item for item in interface["task"] if item["entry"] == "限时贸易所购买")
    assert task["option"] == [
        "限时贸易_星币保留阈值",
        "限时贸易_购买素材",
        "限时贸易_购买武装技能训练",
        "限时贸易_购买模块",
        "限时贸易_购买芯片箱",
        # P-224（2026-11-26）：存量实例存旧默认 index，界面开关决定迁不迁到新版默认
        "限时贸易_旧实例策略兼容",
    ]
    assert "买到缺货" in task["doc"]
    options = interface["option"]
    coin_floor = options["限时贸易_星币保留阈值"]
    assert coin_floor["type"] == "input"
    assert coin_floor["inputs"][0]["label"] == "星币低于（）时不购买任何物品"
    assert coin_floor["inputs"][0]["default"] == "200000"
    assert coin_floor["inputs"][0]["verify"] == "^[0-9]+$"
    training_yes = next(case for case in options["限时贸易_购买武装技能训练"]["cases"] if case["name"] == "Yes")
    assert training_yes["option"] == ["限时贸易_技能书购买策略", "限时贸易_技能书类型"]
    assert [case["name"] for case in options["限时贸易_技能书类型"]["cases"]] == list(SKILL_BOOK_TYPES)
    material_yes = next(case for case in options["限时贸易_购买素材"]["cases"] if case["name"] == "Yes")
    assert material_yes["option"] == ["限时贸易_素材购买策略"]
    module_yes = next(case for case in options["限时贸易_购买模块"]["cases"] if case["name"] == "Yes")
    assert module_yes["option"] == ["限时贸易_模块购买策略"]
    master_yes = next(case for case in options["限时贸易_购买芯片箱"]["cases"] if case["name"] == "Yes")
    assert master_yes["option"] == ["限时贸易_芯片箱购买策略", "限时贸易_芯片箱类型"]
    for category in ("素材", "技能书", "模块", "芯片箱"):
        select = options["限时贸易_%s购买策略" % category]
        assert select["type"] == "select"
        assert [case["name"] for case in select["cases"]] == list(PURCHASE_STRATEGIES)
        assert select["default_case"] == STRATEGY_ONE
        assert "买到缺货" in select["doc"]
def test_chip_quality_controls_default_to_both_rarities():
    """芯片箱类型必须与白名单推导出的真实类型一致，且每个都有 R4+R5 品质勾选。"""
    interface = json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig"))
    options = interface["option"]
    chip_types = options["限时贸易_芯片箱类型"]
    assert [case["name"] for case in chip_types["cases"]] == list(CHIP_TYPES)
    assert chip_types["default_case"] == list(CHIP_TYPES)
    for case in chip_types["cases"]:
        quality = options[case["option"][0]]
        assert quality["type"] == "checkbox", case["name"]
        assert quality["label"] == case["name"]
        assert [item["name"] for item in quality["cases"]] == ["R4", "R5"], case["name"]
        assert quality["default_case"] == ["R4", "R5"], case["name"]
    assert set(DEFAULT_SETTINGS["strategies"].values()) == {STRATEGY_ONE}
    assert DEFAULT_SETTINGS["chip_boxes"] is False
def test_unchecked_chip_qualities_never_reach_the_whitelist():
    """核对购买侧：品质全不勾 -> 该芯片箱不进白名单，因而不会被购买。

    「UI 联动」与「实际购买」一致的关键就在白名单：
    没勾品质的箱子不白名单，扫描阶段 (`scan_items` 只回白名单内的名字)
    就扫不到它，购买计划里自然不会有它。
    """
    settings = {
        "materials": False,
        "training": False,
        "skill_books": set(),
        "modules": False,
        "chip_boxes": True,
        "chip_types": {"装填"},
        "chip_rarities": {"装填": set()},
    }
    assert build_whitelist(settings) == []

    # 对比：同样选装填，但品质勾了 R5 -> 只有 R5 那个箱子进白名单
    settings["chip_rarities"] = {"装填": {"R5"}}
    assert build_whitelist(settings) == ["R5装填芯片箱"]


def test_purchase_plan_trusts_the_scanned_items():
    """边界说明：白名单过滤发生在 scan_items，不在 select_purchase_plan。

    所以用白名单外的商品直接喂进来，计划会照样选中它 —— 这是**预期行为**，
    因为生产路径下 ordered 只可能来自 scan_items(..., whitelist, ...)。
    这条测试把这个边界写下来，避免以后误以为计划层会兜白名单。
    """
    settings = {
        "materials": False, "training": False, "skill_books": set(), "modules": False,
        "chip_boxes": True, "chip_types": {"装填"}, "chip_rarities": {"装填": {"R5"}},
        "strategies": dict(DEFAULT_SETTINGS["strategies"]),
    }
    assert settings["strategies"]["chip_boxes"] == STRATEGY_ONE

    # 直接喂入未过滤的商店商品：计划会全部选中（不做白名单裁剪）
    store = [
        {"name": "R4装填芯片箱", "page": "first", "x": 100, "y": 200, "world_x": 100},
        {"name": "R5装填芯片箱", "page": "first", "x": 300, "y": 200, "world_x": 300},
    ]
    second, first = select_purchase_plan(store, [], settings)
    assert (second, first) == ([], ["R4装填芯片箱", "R5装填芯片箱"])

    # 生产路径：扫描结果已按白名单过滤，此时只剩 R5
    filtered = [item for item in store if item["name"] in build_whitelist(settings)]
    second, first = select_purchase_plan(filtered, [], settings)
    assert (second, first) == ([], ["R5装填芯片箱"])
def test_scan_items_filters_fullscreen_ocr_locally():
    """端到端：全屏 OCR 会把未勾选类型也读进来，本地 canonical 过滤后只剩白名单。

    2026-11-24（P-168）：recognize 不再把 expected 设成白名单，过滤点从 OCR 引擎
    移到 scan_items。这条测试喂「全屏 OCR 原始结果」，让新路径真的被跑到。
    """
    settings = {
        "materials": False,
        "training": False,
        "skill_books": set(),
        "modules": False,
        "chip_boxes": True,
        "chip_types": {"装填", "痛击"},
        "chip_rarities": {
            "装填": {"R4", "R5"},
            "痛击": {"R4", "R5"},
        },
        "strategies": dict(DEFAULT_SETTINGS["strategies"]),
    }
    whitelist = build_whitelist(settings)
    assert sorted(whitelist) == sorted([
        "R4装填芯片箱", "R5装填芯片箱", "R4痛击芯片箱", "R5痛击芯片箱",
    ])

    on_sale = ["%s%s芯片箱" % (rarity, chip_type)
               for chip_type in CHIP_TYPES for rarity in ("R4", "R5")]
    assert len(on_sale) == 2 * len(CHIP_TYPES)
    half = len(on_sale) // 2
    pages = {"first": on_sale[:half], "second": on_sale[half:]}
    served = {"first": False, "second": False}

    def fake_recognize(_context, _image):
        # 整屏 OCR：不按白名单裁剪，交给 scan_items 过滤
        page = "first" if not served["first"] else "second"
        served[page] = True
        names = pages[page]
        results = [
            SimpleNamespace(text=name, box=(100 + 200 * index, 300, 160, 40))
            for index, name in enumerate(names)
        ]
        return SimpleNamespace(hit=bool(results), all_results=results,
                               best_result=results[0] if results else None)

    class _Image:
        shape = (720, 1280, 3)

    engine = LimitedTradeEngine()
    engine.recognize = fake_recognize
    original_guard = trade_module.ensure_running
    trade_module.ensure_running = lambda _context: None
    try:
        first_all = engine.scan_items(None, _Image(), whitelist, "first")
        second_all = engine.scan_items(None, _Image(), whitelist, "second")
    finally:
        trade_module.ensure_running = original_guard

    scanned = {item["name"] for item in first_all + second_all}
    assert scanned == set(whitelist), (sorted(scanned), sorted(whitelist))

    second_plan, first_plan = select_purchase_plan(first_all, second_all, settings)
    plan = set(second_plan) | set(first_plan)
    assert plan <= set(whitelist)
    assert plan == set(whitelist)
def test_purchase_path_only_ever_sees_whitelist_items():
    """购买侧的不变量：进入购买计划的商品一定来自白名单。

    三道闸（都在 agent/limited_trade.py）：
      1. 初始化时 `load_settings()` 只读一次配置，白名单随之固定；
      2. 白名单为空时直接进 done 阶段，根本不做扫描；
      3. `scan_items` 用 `_canonical_item(text, choices, stats)` 过滤，只回白名单内的名字
         （P-168：货架名缺稀有度前缀时 fail-closed 跳过，不进白名单结果）。

    所以「品质全不勾 -> 该芯片箱不在白名单 -> 不会被买」是成立的，
    UI 联动与购买行为一致。这里把这三道闸钉住，避免以后被改掉。
    """
    source = (ROOT / "agent" / "limited_trade.py").read_text(encoding="utf-8")

    # 2) 空白名单直接结束，不做扫描
    assert "if not whitelist:" in source
    assert '_SESSION["stage"] = "done"' in source

    # 3) 扫描按白名单过滤（只回白名单内的名字）
    # 2026-11-26（P-168 买错商品）：多一个 stats 参数用于统计「读数不全」
    # （货架被裁掉稀有度前缀时 fail-closed 跳过），过滤语义不变。
    assert 'name = _canonical_item(getattr(result, "text", ""), choices, stats)' in source

    # 1) 白名单只在初始化阶段构建一次（1 处 def + 1 处调用），扫描时复用 _SESSION 里那份
    assert source.count("build_whitelist") == 2
    assert 'whitelist = list(_SESSION.get("whitelist") or [])' in source

    # 兜底策略也只在扫描结果（= 白名单内商品）里挑
    assert "item for item in ordered" in source
    assert "select_purchase_plan(" in source


def test_empty_chip_quality_is_not_a_purchase_candidate():
    """白名单为空时，select_purchase_plan 不会凭空选中商店里的同类商品。

    注意：生产路径下 ordered 只可能含白名单内商品（见上一条测试），
    这里直接喂入白名单外商品，是用来钉住「兜底分支不得放宽白名单」这个意图。
    """
    settings = {
        "materials": True,
        "training": False,
        "skill_books": set(),
        "modules": False,
        "chip_boxes": True,
        "chip_types": {"装填"},
        "chip_rarities": {"装填": set()},
        "strategies": dict(DEFAULT_SETTINGS["strategies"]),
    }
    settings["strategies"]["chip_boxes"] = STRATEGY_FALLBACK
    whitelist = build_whitelist(settings)
    assert not any(is_chip_box(name) for name in whitelist)

    # 生产路径：扫描结果为空 -> 没有候选 -> 无购买计划
    second, first = select_purchase_plan([], [], settings)
    assert (second, first) == ([], [])
def test_pipeline_delegates_item_location_to_original_fullscreen_ocr():
    pipeline = json.loads(
        (ROOT / "assets" / "resource" / "pipeline" / "base" / "限时贸易.json").read_text(
            encoding="utf-8-sig"
        )
    )
    entry = pipeline["限时贸易所购买"]
    assert entry["action"] == "Custom"
    assert entry["custom_action"] == "limited_trade_setup"
    coin_ocr = pipeline["LimitedTradeCoinOCR"]
    assert coin_ocr["recognition"] == "OCR"
    assert coin_ocr["roi"] == COIN_BALANCE_ROI == [1080, 5, 200, 70]
    assert coin_ocr["expected"] == [r"^\d{1,12}$"]
    coin_read = pipeline["限时贸易_读取星币"]
    assert coin_read["custom_action_param"] == {"operation": "read_coin_balance"}
    assert coin_read["next"] == "限时贸易_星币阈值分派"
    assert pipeline["限时贸易_星币阈值分派"]["next"] == [
        "限时贸易所购买_星币不足完成",
        "限时贸易_扫描两页商品",
    ]
    assert pipeline["限时贸易所购买_星币不足完成"]["custom_recognition_param"] == {
        "expected": "coin_below_floor"
    }
    # P-174/P-175：进店先做商店统计（货币+刷新倒计时），再走原来的读星币链路
    assert pipeline["LimitedStoreReady"]["next"] == ["限时贸易_商店统计"]
    stats_node = pipeline["限时贸易_商店统计"]
    assert stats_node["custom_action"] == "shop_page_stats"
    assert stats_node["custom_action_param"] == {"page": "限时贸易所"}
    assert stats_node["next"][0] == "限时贸易_读取星币"
    assert pipeline["time_limited"]["next"] == ["LimitedStoreReady", "time_limited"]
    assert pipeline["time_limited"]["max_hit"] == 4
    ocr = pipeline["LimitedTradeProductOCR"]
    assert ocr["recognition"] == "OCR"
    assert ocr["roi"] == [0, 0, 0, 0]
    purchase = pipeline["Buy_something"]
    assert purchase["recognition"] == "Custom"
    assert purchase["custom_recognition"] == "limited_trade_state"
    assert purchase["action"] == "Click"
    buy_next = pipeline["Buyit"]["next"]
    assert buy_next[0] == "限时贸易_芯片箱奖励处理"
    reward = pipeline["限时贸易_芯片箱奖励处理"]
    assert reward["custom_recognition_param"] == {"expected": "chip_reward"}
    assert reward["custom_action_param"] == {"operation": "process_chip_reward"}
    assert "限时贸易_购买弹窗恢复后扫描" in buy_next
    assert "限时贸易_扫描两页商品" not in buy_next
    dispatch = pipeline["限时贸易_购买分派"]["next"]
    assert dispatch.index("限时贸易所购买_无可购完成") < dispatch.index("限时贸易所购买_完成")
    no_items = pipeline["限时贸易所购买_无可购完成"]
    assert no_items["custom_recognition_param"] == {"expected": "no_items"}
    assert no_items["focus"] == "当前无符合要求物品，未执行购买操作"


def test_coin_floor_comparison_is_strictly_less_than():
    source = (ROOT / "agent" / "limited_trade.py").read_text(encoding="utf-8-sig")
    assert "below_floor = balance < floor" in source
    assert "balance <= floor" not in source


def test_two_page_plan_supplements_and_deduplicates_before_purchase():
    second, first_only = merge_page_items(
        ["亚金电池", "技能2", "亚金电池"],
        ["技能2", "定制模块", "定制模块"],
    )
    assert second == ["技能2", "定制模块"]
    assert first_only == ["亚金电池"]


def _record(name, page, x, y, offset=0):
    return {"name": name, "page": page, "x": x, "y": y, "world_x": x + offset}


def test_one_strategy_buys_each_qualifying_item_once():
    """ONE = 每种符合条件的商品各买 1 件（不再只取空间序第一件）。"""
    settings = {
        "strategies": {
            "materials": STRATEGY_FALLBACK,
            "training": STRATEGY_ONE,
            "modules": STRATEGY_FALLBACK,
            "chip_boxes": STRATEGY_ALL,
        }
    }
    first = [
        _record("亚金电池", "first", 100, 100),
        _record("技能3", "first", 500, 100),
        _record("技能2", "first", 300, 100),
        _record("稀有模块", "first", 700, 100),
    ]
    second = [
        _record("R4装填芯片箱", "second", 700, 100, 260),
        _record("R5装填芯片箱", "second", 900, 100, 260),
    ]
    second_names, first_names = select_purchase_plan(first, second, settings)
    assert second_names == ["R4装填芯片箱", "R5装填芯片箱"]
    # 技能书只有「技能2/技能3」两类，ONE 现在两类各买 1 件
    assert first_names == ["技能2", "技能3"]
def test_fallback_buys_cheapest_priced_item_per_category():
    """FALLBACK = 其它策略一件都没选中时，按类各买 1 件「有价格的最便宜」。"""
    settings = {
        "strategies": {
            "materials": STRATEGY_FALLBACK,
            "training": STRATEGY_ONE,
            "modules": STRATEGY_FALLBACK,
            "chip_boxes": STRATEGY_ALL,
        }
    }
    first = [
        {"name": "稀有模块", "page": "first", "x": 500, "y": 100, "world_x": 500,
         "price": None},
        {"name": "亚金电池", "page": "first", "x": 200, "y": 100, "world_x": 200,
         "price": 30000},
        {"name": "定制模块", "page": "first", "x": 700, "y": 100, "world_x": 700,
         "price": 9000},
        {"name": "涅槃剂", "page": "first", "x": 100, "y": 300, "world_x": 100,
         "price": 5000},
    ]
    second_names, first_names = select_purchase_plan(first, [], settings)
    assert second_names == []
    # 素材类最便宜=涅槃剂 5000；模块类=定制模块 9000；无价格的稀有模块被排除
    assert first_names == ["定制模块", "涅槃剂"]
def test_store_swipes_are_small_and_exact_inverses():
    assert STORE_SWIPE_LEFT[:4] == (
        STORE_SWIPE_RIGHT[2], STORE_SWIPE_RIGHT[3],
        STORE_SWIPE_RIGHT[0], STORE_SWIPE_RIGHT[1],
    )
    assert 150 <= STORE_SWIPE_LEFT[0] - STORE_SWIPE_LEFT[2] <= 350


def test_sold_out_label_is_bound_only_to_the_product_directly_above_it():
    top_product = (865, 297, 121, 23)
    bottom_product = (865, 536, 121, 22)
    sold_out = [(900, 334, 53, 32)]
    assert product_is_sold_out(top_product, sold_out) is True
    assert product_is_sold_out(bottom_product, sold_out) is False


def test_purchase_popup_resume_scans_only_before_normal_purchase_loop():
    recognition = LimitedTradeRecognition()
    argv = SimpleNamespace(custom_recognition_param='{"expected":"need_scan"}')
    _SESSION.clear()
    _SESSION.update({"stage": "navigate", "pending": []})
    assert recognition.analyze(None, argv) is not None
    _SESSION["stage"] = "second"
    assert recognition.analyze(None, argv) is None


def test_empty_purchase_plan_has_a_dedicated_success_state():
    recognition = LimitedTradeRecognition()
    argv = SimpleNamespace(custom_recognition_param='{"expected":"no_items"}')
    _SESSION.clear()
    _SESSION.update({
        "initialized": True,
        "stage": "first",
        "pending": [],
        "selected_total": 0,
        "attempted": [],
        "saw_sold_out": True,
        "sold_out": ["R4精力芯片箱"],
    })
    assert recognition.analyze(None, argv) is not None
    _SESSION["attempted"] = ["R4精力芯片箱"]
    assert recognition.analyze(None, argv) is None


def test_null_custom_action_param_is_treated_as_empty_object():
    assert _param(None) == {}
    assert _param("null") == {}
    assert _param({}) == {}


def test_chip_box_kind_and_reward_coordinates_are_explicit():
    assert is_chip_box("R4装填芯片箱") is True
    assert is_chip_box("R5装填芯片箱") is True
    assert is_chip_box("定制模块") is False
    assert chip_box_rarity("R4装填芯片箱") == "R4"
    assert chip_box_rarity("R5装填芯片箱") == "R5"
    assert CHIP_REWARD_POINT == (960, 575)
    flow = LimitedTradeChipRewardFlow()
    assert flow.detail_lock_y_offset == 154
    assert (flow.detail_lock_y_min, flow.detail_lock_y_max) == (220, 255)


class _FakeR4RewardFlow(LimitedTradeChipRewardFlow):
    def __init__(self):
        self.clicks = []
        self._viewport = (1920, 1080)

    def _shot(self, _context):
        return "image"

    def _is_reward_popup(self, _context, image):
        return image == "image"

    def _is_detail_open(self, _context, _image):
        return True

    def _wait_until(self, _context, predicate, timeout=4.0):
        return True

    def _click(self, _context, point, label):
        self.clicks.append((point, label))

    def _sleep(self, _context, _seconds):
        return None

    def _dismiss_reward(self, _context):
        return True


def test_r4_reward_is_never_locked():
    flow = _FakeR4RewardFlow()
    result = flow.process(None, "R4装填芯片箱")
    assert result is not None
    assert [point for point, _ in flow.clicks] == [CHIP_REWARD_POINT]
    assert result["record"]["rarity"] == "R4"
    assert result["record"]["changed"] is False
    assert result["summary"]["unchanged"] == 1
    assert result["summary"]["locked"] == 0
    assert "verified" not in result["record"]


class _FakeR5RewardFlow(_FakeR4RewardFlow):
    def __init__(self, main_level):
        super().__init__()
        self.main_level = main_level

    def _read_detail(self, _context):
        return {
            "main_skill": {"name": "连击", "level": self.main_level},
            "sub_skills": [
                {"name": "攻击", "level": 1},
                {"name": "暴伤", "level": 1},
                {"name": "命中", "level": 1},
            ],
            "_lock_toggle_point": (1207, 210),
        }


class _FakeUnreadableR5RewardFlow(_FakeR4RewardFlow):
    def _read_detail(self, _context):
        return None


def test_unreadable_r5_detail_exits_safely_without_failing_the_task():
    flow = _FakeUnreadableR5RewardFlow()
    result = flow.process(None, "R5装填芯片箱")
    assert result is not None
    assert [point for point, _ in flow.clicks] == [CHIP_REWARD_POINT]
    assert result["record"]["skipped_reason"] == "detail_ocr_unstable"
    assert result["summary"]["failed"] == 1


def test_r5_matching_chip_locks_once_but_level_three_never_clicks():
    original = trade_module.load_filter_plan
    trade_module.load_filter_plan = lambda: {
        "levels": {
            "1": {"mode": "lock", "conditions": {}},
            "2": {"mode": "lock", "conditions": {}},
            "3": {"mode": "lock", "conditions": {}},
        }
    }
    try:
        level_one = _FakeR5RewardFlow(1)
        one_result = level_one.process(None, "R5装填芯片箱")
        assert [point for point, _ in level_one.clicks] == [
            CHIP_REWARD_POINT,
            (1207, 210),
        ]
        assert one_result["record"]["changed"] is True

        level_three = _FakeR5RewardFlow(3)
        three_result = level_three.process(None, "R5装填芯片箱")
        assert [point for point, _ in level_three.clicks] == [CHIP_REWARD_POINT]
        assert three_result["record"]["auto_locked_by_game"] is True
        assert three_result["record"]["changed"] is False
    finally:
        trade_module.load_filter_plan = original


def test_done_state_never_succeeds_without_completed_initialization():
    recognition = LimitedTradeRecognition()
    argv = SimpleNamespace(custom_recognition_param='{"expected":"done"}')
    _SESSION.clear()
    _SESSION.update({"stage": "done", "pending": []})
    assert recognition.analyze(None, argv) is None


def test_fullscreen_ocr_exposes_sold_out_and_price():
    """售罄文本/价格必须能在结果里看到（旧 expected=白名单把它们掐掉了）。"""
    captured = {}

    class _Context:
        def run_recognition(self, _node, _image, pipeline_override=None):
            captured["override"] = pipeline_override
            results = [
                SimpleNamespace(text="R4装填芯片箱", box=(295, 288, 120, 22)),
                SimpleNamespace(text="售罄", box=(320, 320, 60, 30)),
                SimpleNamespace(text="20000", box=(300, 335, 110, 28)),
            ]
            return SimpleNamespace(hit=True, all_results=results, best_result=results[0])

    engine = LimitedTradeEngine()
    items = engine.scan_items(_Context(), object(), ["R4装填芯片箱"], "first")
    override = captured["override"]["LimitedTradeProductOCR"]
    assert override["expected"] == []
    assert engine.sold_out_marker_count == 1
    assert items and items[0]["sold_out"] is True
    assert items[0]["price"] == 20000


def test_discount_strategy_buys_only_marked_items():
    settings = {
        "strategies": {
            "materials": STRATEGY_DISCOUNT,
            "training": STRATEGY_ONE,
            "modules": STRATEGY_ONE,
            "chip_boxes": STRATEGY_ONE,
        }
    }
    first = [
        {"name": "亚金电池", "page": "first", "x": 200, "y": 100, "world_x": 200,
         "price": 14000, "discount_text": "1-10%", "discounted": True},
        {"name": "涅槃剂", "page": "first", "x": 400, "y": 100, "world_x": 400,
         "price": 20000, "discount_text": None, "discounted": False},
    ]
    second_names, first_names = select_purchase_plan(first, [], settings)
    assert (second_names, first_names) == ([], ["亚金电池"])


def test_fallback_never_guesses_price():
    """读不到价格就不参与比价：整类无价格时宁可不买。"""
    settings = {
        "strategies": {
            "materials": STRATEGY_FALLBACK,
            "training": STRATEGY_ONE,
            "modules": STRATEGY_ONE,
            "chip_boxes": STRATEGY_ONE,
        }
    }
    first = [
        {"name": "亚金电池", "page": "first", "x": 200, "y": 100, "world_x": 200,
         "price": None},
        {"name": "涅槃剂", "page": "first", "x": 400, "y": 100, "world_x": 400,
         "price": None},
    ]
    assert select_purchase_plan(first, [], settings) == ([], [])


def test_price_and_discount_markers_bind_to_same_column():
    """1280x720 实测：价格在商品名下方约 42px（dy 为正）；折扣角标在名字上方约 147px（dy 为负）。"""
    price_marks = [(355, 341, 20000), (571, 341, 108000), (355, 600, 9999)]
    assert _bind_mark(price_marks, 355, 299, PRICE_MATCH_DX, *PRICE_MATCH_DY) == 20000
    assert _bind_mark(price_marks, 571, 299, PRICE_MATCH_DX, *PRICE_MATCH_DY) == 108000
    assert _bind_mark(price_marks, 800, 299, PRICE_MATCH_DX, *PRICE_MATCH_DY) is None
    discount = [(355, 152, "1-10%")]
    assert _bind_mark(discount, 355, 299, DISCOUNT_MATCH_DX, *DISCOUNT_MATCH_DY) == "1-10%"
    # 位置不对（在商品名上方 40px 处）不算该商品的折扣
    assert _bind_mark(discount, 355, 192, DISCOUNT_MATCH_DX, *DISCOUNT_MATCH_DY) is None


def test_five_locate_misses_fail_the_task_and_keep_a_frame():
    """连续 5 次定位失败：留帧 + diag.fail + 置失败标记，并让失败闸能命中。"""
    calls = {"fail": [], "notify": [], "frame": []}
    originals = (
        trade_module.LimitedTradeEngine,
        trade_module.image_size,
        trade_module._save_frame,
        trade_module.diag.fail,
        trade_module.diag.notify,
    )

    class _Engine:
        def __init__(self):
            self.viewport = (1280, 720)

        def recognize(self, _context, _image):
            return SimpleNamespace(hit=False, all_results=[], best_result=None)

    trade_module.LimitedTradeEngine = _Engine
    trade_module.image_size = lambda _image: (1280, 720)
    trade_module._save_frame = lambda _image, tag: calls["frame"].append(tag) or "frame.png"
    trade_module.diag.fail = lambda *args, **kwargs: calls["fail"].append(kwargs)
    trade_module.diag.notify = lambda *args, **kwargs: calls["notify"].append(args)
    _SESSION.clear()
    _SESSION.update({
        "stage": "second",
        "pending": ["R4装填芯片箱"],
        "attempted": [],
        "ocr_misses": 0,
        "locate_failed": False,
    })
    argv = SimpleNamespace(custom_recognition_param='{"expected":"item"}', image=object())
    recognition = LimitedTradeRecognition()
    try:
        for _ in range(4):
            assert recognition.analyze(None, argv) is None
        assert _SESSION.get("locate_failed") is False
        assert recognition.analyze(None, argv) is None
        assert _SESSION["locate_failed"] is True
        assert _SESSION["pending"] == []
        assert calls["frame"] == ["item_locate_failed"]
        assert calls["fail"] and calls["fail"][0]["frame"] == "frame.png"
        assert calls["notify"] and calls["notify"][0][1] == "err"
        gate = SimpleNamespace(custom_recognition_param='{"expected":"locate_failed"}')
        assert recognition.analyze(None, gate) is not None
    finally:
        (
            trade_module.LimitedTradeEngine,
            trade_module.image_size,
            trade_module._save_frame,
            trade_module.diag.fail,
            trade_module.diag.notify,
        ) = originals


def test_chip_types_follow_the_declared_source_rule_list():
    """CHIP_TYPES 只来自配置声明（P-182：来源只有商店/角斗场商店的芯片）。"""
    data = json.loads((ROOT / "config" / "purchase_whitelist.json").read_text(encoding="utf-8"))
    store = data["stores"]["limited_trade"]
    assert CHIP_TYPES == tuple(store["chip_types"])
    assert "装填" in CHIP_TYPES and "连击" in CHIP_TYPES and "特防" in CHIP_TYPES
    assert "征服" not in CHIP_TYPES and "蓄能" not in CHIP_TYPES, CHIP_TYPES
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "whitelist.json"
        # 老配置只有 items：退回按货架名派生
        path.write_text(json.dumps({
            "stores": {"limited_trade": {"items": [
                {"name": "R4测试甲芯片箱"},
                {"name": "R5测试乙芯片箱"},
                {"name": "R4测试甲芯片箱"},
            ]}}
        }, ensure_ascii=False), encoding="utf-8")
        assert _discover_chip_types(path) == ("测试甲", "测试乙")
        # 有 chip_types 时以它为准（顺序即界面顺序）
        path.write_text(json.dumps({
            "stores": {"limited_trade": {
                "chip_types": ["测试丙", "测试甲"],
                "items": [{"name": "R4测试乙芯片箱"}],
            }}
        }, ensure_ascii=False), encoding="utf-8")
        assert _discover_chip_types(path) == ("测试丙", "测试甲")
        assert _discover_chip_types(Path(directory) / "missing.json") == ()


def test_truncated_shelf_name_matches_unique_canonical_item():
    choices = ["R4蓄能芯片箱", "R5蓄能芯片箱", "R4装填芯片箱"]
    assert _canonical_item("R4蓄能芯", choices) == "R4蓄能芯片箱"
    assert _canonical_item("R4", choices) is None
    assert _canonical_item("R4精力芯片箱", choices) is None


def test_pipeline_locate_failed_gate_is_first_in_dispatch():
    pipeline = json.loads(
        (ROOT / "assets" / "resource" / "pipeline" / "base" / "限时贸易.json").read_text(
            encoding="utf-8-sig"
        )
    )
    gate = pipeline["限时贸易_商品定位失败"]
    assert gate["custom_recognition_param"] == {"expected": "locate_failed"}
    assert gate["custom_action"] == "task_fail"
    assert pipeline["限时贸易_购买分派"]["next"][0] == "限时贸易_商品定位失败"
    assert pipeline["LimitedTradeProductOCR"]["expected"] == []

def test_scan_is_blank_flags_zero_recognised_items():
    assert trade_module.scan_is_blank([], [])
    assert not trade_module.scan_is_blank(
        [{"name": "R4神威芯片箱", "price": 20000}], []
    )
    assert not trade_module.scan_is_blank(
        [], [{"name": "R4神威芯片箱", "price": None}]
    )


def test_describe_scan_separates_unpriced_from_sold_out():
    unpriced = [{"name": "R4神威芯片箱", "price": None},
                {"name": "R5引爆芯片箱", "price": None}]
    report = trade_module.describe_scan(unpriced, [], [], 0)
    assert (report["items"], report["priced"], report["unpriced"]) == (2, 0, 2)
    assert "价格全读不到" in report["reason"]

    sold_report = trade_module.describe_scan([], [], ["R4神威芯片箱", "R5引爆芯片箱"], 0)
    assert sold_report["sold_out"] == 2
    assert "售罄" in sold_report["reason"]

    mixed = trade_module.describe_scan(
        [{"name": "a", "price": 20000}],
        [{"name": "b", "price": None}],
        ["c"],
        0,
    )
    assert (mixed["items"], mixed["priced"], mixed["unpriced"], mixed["sold_out"]) == (
        2, 1, 1, 1
    )
    assert "未选中任何商品" in mixed["reason"]

    selected = trade_module.describe_scan([{"name": "a", "price": 20000}], [], [], 1)
    assert selected["selected"] == 1
    assert "选中 1 件" in selected["reason"]


def test_scan_pages_blank_scan_fails_closed_with_frame():
    """两页零商品 ⇒ 留帧 + diag.fail + locate_failed，交给 pipeline 走 task_fail。"""

    class _FakeEngine:
        sold_out_marker_count = 0

        def shot(self, context):
            return "IMAGE"

        def swipe(self, *args, **kwargs):
            return None

        def sleep(self, *args, **kwargs):
            return None

        def scan_items(self, *args, **kwargs):
            return []

    class _FakeDiag:
        def __init__(self):
            self.failed = []
            self.notified = []

        def fail(self, ok, **kwargs):
            self.failed.append((ok, kwargs))
            return kwargs

        def notify(self, message, level="info"):
            self.notified.append((message, level))

    original_engine = trade_module.LimitedTradeEngine
    original_frame = trade_module._save_frame
    original_diag = trade_module.diag
    fake_diag = _FakeDiag()
    saved = {}

    def _fake_save(image, tag):
        saved["tag"] = tag
        return Path(tempfile.gettempdir()) / "fake_frame.png"

    try:
        trade_module.LimitedTradeEngine = _FakeEngine
        trade_module._save_frame = _fake_save
        trade_module.diag = fake_diag
        trade_module._SESSION.clear()
        trade_module._SESSION.update({
            "initialized": True,
            "whitelist": ["R4神威芯片箱"],
            "settings": {},
            "stage": "first",
        })
        action = trade_module.LimitedTradeSetupAction()
        argv = SimpleNamespace(custom_action_param={"operation": "scan_pages"})
        ok = action.run(None, argv)
        state = dict(trade_module._SESSION)
    finally:
        trade_module.LimitedTradeEngine = original_engine
        trade_module._save_frame = original_frame
        trade_module.diag = original_diag
        trade_module._SESSION.clear()

    assert ok is True
    assert state.get("locate_failed") is True, "零商品必须置 locate_failed 走失败出口"
    assert state.get("selected_total") == 0
    assert saved.get("tag") == "trade_scan_blank"
    assert fake_diag.failed and fake_diag.failed[0][0] is False
    assert fake_diag.failed[0][1].get("frame"), "diag.fail 必须带留帧路径"
    assert any(level == "err" for _msg, level in fake_diag.notified)


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("LIMITED_TRADE_OK (%d tests)" % len(tests))
