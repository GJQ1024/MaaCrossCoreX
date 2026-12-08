"""Offline checks for name+price shelf resolution in store_purchase."""
from pathlib import Path
import json
import sys


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import store_purchase as store  # noqa: E402


def entry(name, price, row=0, col=0, soldout=False, remain=1):
    return {
        "name": name,
        "price": price,
        "remain": remain,
        "soldout": soldout,
        "center": (col, row),
        "raw_price": "" if price is None else str(price),
        "page_row": row,
        "page_col": col,
    }


def names(resolved):
    return [(item.get("name"), item.get("price"), e["price"]) for _i, item, e in resolved]


def test_unique_price_name_only_is_bought():
    items = [{"name": "构建蓝图"}]
    shelf = [entry("构建蓝图", 180)]
    resolved = store._resolve_shelf(shelf, items)
    assert names(resolved) == [("构建蓝图", None, 180)]


def test_unique_price_keeps_buying_after_ladder_raise():
    items = [{"name": "构建蓝图"}]
    shelf = [entry("构建蓝图", 240)]  # 第二件涨价，仍应命中
    resolved = store._resolve_shelf(shelf, items)
    assert names(resolved) == [("构建蓝图", None, 240)]


def test_same_name_multi_price_without_price_is_ambiguous():
    items = [{"name": "数据协议"}]
    shelf = [entry("数据协议", 10, col=0), entry("数据协议", 30, col=1)]
    assert store._resolve_shelf(shelf, items) == []


def test_same_name_multi_price_with_price_picks_tier():
    items = [{"name": "数据协议", "price": 30}]
    shelf = [entry("数据协议", 10, col=0), entry("数据协议", 30, col=1)]
    resolved = store._resolve_shelf(shelf, items)
    assert names(resolved) == [("数据协议", 30, 30)]


def test_same_name_multi_price_missing_tier_is_skipped():
    items = [{"name": "数据协议", "price": 500}]
    shelf = [entry("数据协议", 10, col=0), entry("数据协议", 30, col=1)]
    assert store._resolve_shelf(shelf, items) == []


def test_invalid_price_is_skipped():
    items = [{"name": "数据协议", "price": "三十"}]
    shelf = [entry("数据协议", 10, col=0), entry("数据协议", 30, col=1)]
    assert store._resolve_shelf(shelf, items) == []


def test_pinned_slot_follows_ladder_raise():
    items = [{"name": "数据协议", "price": 30}]
    anchors = {0: (0, 0, 2)}
    shelf = [
        entry("数据协议", 10, col=0),
        entry("数据协议", 45, col=2),  # 命中档位涨价，格位不变
    ]
    resolved = store._resolve_shelf(shelf, items, anchors, page=0)
    assert names(resolved) == [("数据协议", 30, 45)]


def test_pinned_slot_missing_falls_back_to_price():
    items = [{"name": "数据协议", "price": 30}]
    anchors = {0: (0, 0, 9)}
    shelf = [entry("数据协议", 10, col=0), entry("数据协议", 30, col=1)]
    resolved = store._resolve_shelf(shelf, items, anchors, page=0)
    assert names(resolved) == [("数据协议", 30, 30)]


def test_duplicate_same_price_cards_are_both_kept():
    items = [{"name": "R4升级芯片"}]
    shelf = [
        entry("R4升级芯片", 720, col=0),
        entry("R4升级芯片", 720, col=1, soldout=True, remain=0),
    ]
    resolved = store._resolve_shelf(shelf, items)
    assert len(resolved) == 2
    assert [e["soldout"] for _i, _item, e in resolved] == [False, True]


def test_multi_price_still_ambiguous_when_cheap_tier_sold_out():
    items = [{"name": "数据协议"}]
    shelf = [
        entry("数据协议", 10, col=0, soldout=True, remain=0),
        entry("数据协议", 30, col=1),
    ]
    assert store._resolve_shelf(shelf, items) == []


def test_whitelist_order_is_preserved():
    items = [{"name": "破碎程式x50"}, {"name": "高纯硅化剂"}]
    shelf = [entry("高纯硅化剂", 1200, col=0), entry("破碎程式x50", 600, col=1)]
    resolved = store._resolve_shelf(shelf, items)
    assert names(resolved) == [("破碎程式x50", None, 600), ("高纯硅化剂", None, 1200)]


def test_scan_page_keeps_duplicate_names():
    layout = {
        "columns": [100, 300],
        "cell_w": 200,
        "pages": [{"name_y": 100, "price_y": 150, "remain_y": 80}],
    }

    class _Shot:
        def wait(self):
            return self

        def get(self):
            return None

    class _Controller:
        def post_screencap(self):
            return _Shot()

    class _Tasker:
        controller = _Controller()

    class _Ctx:
        tasker = _Tasker()

    original = store._ocr

    def fake_ocr(_context, roi, _image=None):
        top = roi[1]
        col = roi[0] + roi[2] // 2
        if top == layout["pages"][0]["name_y"] - 18:
            return [("数据协议", [roi[0], roi[1], roi[2], roi[3]])]
        if top == layout["pages"][0]["price_y"] - 22:
            return [("10" if col == 100 else "30", [roi[0], roi[1], roi[2], roi[3]])]
        return [("剩余 1", [roi[0], roi[1], roi[2], roi[3]])]

    store._ocr = fake_ocr
    try:
        shelf = store._scan_page(_Ctx(), layout)
    finally:
        store._ocr = original

    assert len(shelf) == 2
    assert [(e["name"], e["price"]) for e in shelf] == [("数据协议", 10), ("数据协议", 30)]


def _w(name, price, suffix=None, **kwargs):
    """白名单条目（shelf 侧）；name_suffix 只配在白名单上，不配在 OCR 结果上。"""
    item = entry(name, price, **kwargs)
    if suffix:
        item["name_suffix"] = suffix
    return item


def test_suffix_matches_any_prefix():
    items = [{"name": "虫洞传说星尘"}]
    shelf = [_w("虫洞传说星尘", 5000, "传说星尘")]
    resolved = store._resolve_shelf(shelf, items)
    assert names(resolved) == [("虫洞传说星尘", None, 5000)]


def test_suffix_matches_le_quan_prefix():
    # production 侧白名单带 name_suffix；OCR 只给货架名「乐团传说星尘」
    items = [{"name": "乐团传说星尘"}]
    shelf = [_w("虫洞传说星尘", 5000, "传说星尘")]
    resolved = store._resolve_shelf(shelf, items)
    assert names(resolved) == [("乐团传说星尘", None, 5000)]


def test_suffix_requires_explicit_name_suffix():
    # 白名单不配 name_suffix 就不放宽：传说星尘 不能命中 虫洞传说星尘
    items = [{"name": "传说星尘"}]
    shelf = [entry("虫洞传说星尘", 5000)]
    assert store._resolve_shelf(shelf, items) == []


def test_suffix_does_not_match_currency_suffix():
    # 生产形状：券类白名单条目**不配** name_suffix，所以 罕见星尘 不能命中 罕见星尘券x20
    items = [{"name": "罕见星尘"}]
    shelf = [entry("罕见星尘券x20", 100)]
    assert store._resolve_shelf(shelf, items) == []


def test_suffix_is_applied_to_shelf_name_not_whitelist_name():
    # 白名单名自带后缀时，后缀必须比在 OCR 货架名上：券类不能被当成星尘买入
    items = [{"name": "传说星尘券x5"}]
    shelf = [_w("虫洞传说星尘", 5000, "传说星尘")]
    assert store._resolve_shelf(shelf, items) == []


def test_suffix_legend_does_not_match_rare_entry():
    items = [{"name": "乐团传说星尘"}]
    shelf = [_w("虫洞罕见星尘", 5000, "罕见星尘")]
    assert store._resolve_shelf(shelf, items) == []


def test_roman_ocr_aliases_match_whitelist():
    shelf = [entry("武装技能训练III", 1500)]
    for ocr_name in ("武装技能训练川", "武装技能训练Ⅲ"):
        items = [{"name": ocr_name}]
        resolved = store._resolve_shelf(shelf, items)
        assert names(resolved) == [(ocr_name, None, 1500)]

    assert store._shelf_name_matches("武装技能训练III", "武装技能训练川", "")
    assert store._shelf_name_matches("武装技能训练III", "武装技能训练Ⅲ", "")
    assert store._shelf_name_matches("武装技能训练Ⅱ", "武装技能训练II", "")
    assert store._shelf_name_matches("武装技能训练Ⅰ", "武装技能训练I", "")


def test_roman_ocr_alias_does_not_corrupt_non_trailing_chuan():
    assert not store._shelf_name_matches("香III大典", "香川大典", "")
    assert store._resolve_shelf([entry("香III大典", 1500)], [{"name": "香川大典"}]) == []


def _run_action_with_fakes(
    *,
    shelf_pages,
    balances,
    modal_pages,
    whitelist_items,
    max_items=20,
    balance_floor=0,
    max_pages=1,
):
    """用离线桩跑 StorePurchaseAction.run，返回 (ok, clicks, run_notes)。"""
    clicks = []
    balance_iter = iter(balances)
    modal_iter = iter(modal_pages)
    page_state = {"idx": 0, "swipes": 0}
    notes = []

    class _Waitable:
        def __init__(self, val=None):
            self._val = val

        def wait(self):
            return self

        def get(self):
            return self._val

    class _Controller:
        def post_screencap(self):
            return _Waitable(None)

        def post_click(self, x, y):
            clicks.append((x, y))
            return _Waitable()

        def post_click_key(self, key):
            clicks.append(("KEY", key))
            return _Waitable()

        def post_swipe(self, *args):
            page_state["swipes"] += 1
            page_state["idx"] = min(page_state["idx"] + 1, len(shelf_pages) - 1)
            return _Waitable()

    class _Tasker:
        controller = _Controller()

    class _Ctx:
        tasker = _Tasker()

    class _Arg:
        custom_action_param = json.dumps({"store_key": "gladiator_shop", "max_items": max_items})

    layout = {
        "label": "测试商店",
        "balance_roi": [0, 0, 10, 10],
        "grid_roi": [0, 10, 100, 100],
        "ignore_rois": [],
        "columns": [100],
        "cell_w": 50,
        "pages": [{"name_y": 100, "price_y": 150, "remain_y": 80}],
        "max_pages": max_pages,
    }

    orig = {
        "STORE_LAYOUT": store.STORE_LAYOUT,
        "_load_whitelist": store._load_whitelist,
        "_panel_selected": store._panel_selected,
        "_recent_marker": store._recent_marker,
        "_begin_run": store._begin_run,
        "_finish_run": store._finish_run,
        "_save_frame": store._save_frame,
        "_read_balance": store._read_balance,
        "_scan_page": store._scan_page,
        "_ocr": store._ocr,
        "sleep": store.time.sleep,
    }

    store.STORE_LAYOUT = {"gladiator_shop": layout}
    store._load_whitelist = lambda: {
        "gladiator_shop": {
            "enabled": True,
            "balance_floor": balance_floor,
            "items": whitelist_items,
        }
    }
    store._panel_selected = lambda _layout: None
    store._recent_marker = lambda _k: None
    store._begin_run = lambda _k: "fake_marker"
    store._finish_run = lambda _m, bought, note="": notes.append((bought, note))
    store._save_frame = lambda _c, _tag: None
    store._read_balance = lambda _c, _roi: next(balance_iter)
    store._scan_page = lambda _c, _layout: shelf_pages[page_state["idx"]].pop(0)
    store._ocr = lambda _c, roi, _img=None: (
        [] if roi == layout["grid_roi"] else next(modal_iter)
    )
    store.time.sleep = lambda _s: None

    try:
        ok = store.StorePurchaseAction().run(_Ctx(), _Arg())
    finally:
        store.STORE_LAYOUT = orig["STORE_LAYOUT"]
        store._load_whitelist = orig["_load_whitelist"]
        store._panel_selected = orig["_panel_selected"]
        store._recent_marker = orig["_recent_marker"]
        store._begin_run = orig["_begin_run"]
        store._finish_run = orig["_finish_run"]
        store._save_frame = orig["_save_frame"]
        store._read_balance = orig["_read_balance"]
        store._scan_page = orig["_scan_page"]
        store._ocr = orig["_ocr"]
        store.time.sleep = orig["sleep"]

    return ok, clicks, notes


def test_repeat_purchase_until_soldout():
    # 2026-12-06 改为允许同一商品持续复购直到售罄/余额不足（不再每轮每种限 1 件）
    shelf_seq = [
        [entry("构建蓝图", 100, col=0, remain=2)],
        [entry("构建蓝图", 100, col=0, remain=1)],
        [entry("构建蓝图", 100, col=0, soldout=True, remain=0)],
    ]
    # 2 轮购买弹窗（每轮：弹窗内容 + 获得物品 + 确定）
    modals = [
        [("购买", [500, 500, 100, 40])], [("获得物品", [500, 300, 100, 30])], [],
        [("购买", [500, 500, 100, 40])], [("获得物品", [500, 300, 100, 30])], [],
    ]
    ok, _clicks, notes = _run_action_with_fakes(
        shelf_pages=[shelf_seq],
        balances=[300, 200, 100],
        modal_pages=modals,
        whitelist_items=[{"name": "构建蓝图", "currency": "ingame", "enabled": True}],
        max_items=5,
    )
    assert ok is True
    assert notes == [(2, "")]


def test_buy_one_clicks_max_and_validates_multi_unit_delta():
    # 弹窗有「最大」按钮（在弹窗居中区域内）时，先点「最大」再点「购买」，多份扣款（150 = 3×50）校验通过
    shelf_seq = [
        [entry("强化芯片", 50, col=0, remain=3)],
        [entry("强化芯片", 50, col=0, soldout=True, remain=0)],
    ]
    modals = [
        [
            ("最大", [700, 400, 80, 40]),
            ("购买", [550, 500, 100, 40]),
        ],
        [],
        [],
    ]
    ok, clicks, notes = _run_action_with_fakes(
        shelf_pages=[shelf_seq],
        balances=[200, 50],
        modal_pages=modals,
        whitelist_items=[{"name": "强化芯片", "currency": "ingame", "enabled": True}],
        max_items=5,
    )
    assert ok is True
    assert notes == [(1, "")]
    # 点击顺序：商品卡 (0, 0) -> 最大 (740, 420) -> 购买 (600, 520)
    assert clicks[:3] == [(0, 0), (740, 420), (600, 520)]


def test_buy_one_without_max_button_buys_single_unit():
    # 弹窗无「最大」按钮时直接点「购买」，单份扣款 50 校验通过
    shelf_seq = [
        [entry("强化芯片", 50, col=0, remain=1)],
        [entry("强化芯片", 50, col=0, soldout=True, remain=0)],
    ]
    modals = [
        [("购买", [550, 500, 100, 40])],
        [],
        [],
    ]
    ok, clicks, notes = _run_action_with_fakes(
        shelf_pages=[shelf_seq],
        balances=[200, 150],
        modal_pages=modals,
        whitelist_items=[{"name": "强化芯片", "currency": "ingame", "enabled": True}],
        max_items=5,
    )
    assert ok is True
    assert notes == [(1, "")]
    assert clicks[:2] == [(0, 0), (600, 520)]


def test_delta_not_multiple_of_price_fails():
    # 异常扣款（不能被单价整除，如单价 50 扣款 70）仍判 delta_mismatch 失败
    shelf_seq = [[entry("强化芯片", 50, col=0, remain=2)]]
    modals = [[("购买", [550, 500, 100, 40])], [], []]
    ok, _clicks, notes = _run_action_with_fakes(
        shelf_pages=[shelf_seq],
        balances=[200, 130],
        modal_pages=modals,
        whitelist_items=[{"name": "强化芯片", "currency": "ingame", "enabled": True}],
        max_items=5,
    )
    assert ok is False
    assert notes[0][1].startswith("delta_mismatch")


def test_unaffordable_item_is_skipped_and_later_item_is_bought():
    # 商品 A 单价 > 余额（买不起）时跳过 A，继续购买排在后面的便宜商品 B
    shelf_seq = [
        [
            entry("高纯硅化剂", 1200, col=0, remain=1),
            entry("破碎程式x50", 100, col=1, remain=1),
        ],
        [
            entry("高纯硅化剂", 1200, col=0, remain=1),
            entry("破碎程式x50", 100, col=1, soldout=True, remain=0),
        ],
    ]
    modals = [[("购买", [550, 500, 100, 40])], [], []]
    ok, clicks, notes = _run_action_with_fakes(
        shelf_pages=[shelf_seq],
        balances=[150, 50],
        modal_pages=modals,
        whitelist_items=[
            {"name": "高纯硅化剂", "currency": "ingame", "enabled": True},
            {"name": "破碎程式x50", "currency": "ingame", "enabled": True},
        ],
        max_items=5,
    )
    assert ok is True
    assert notes == [(1, "")]
    # 点的是商品 B (col=1, row=0) 而非商品 A (col=0, row=0)
    assert clicks[0] == (1, 0)


def test_whitelist_mirror_uses_name_suffix():
    data = json.loads((ROOT / "config" / "purchase_whitelist.json").read_text(encoding="utf-8"))
    items = {item["name"]: item for item in data["stores"]["mirror_shop"]["items"]}
    assert items["虫洞传说星尘"]["name_suffix"] == "传说星尘"
    assert items["虫洞罕见星尘"]["name_suffix"] == "罕见星尘"
    # 只有两条星尘放宽前缀，券类不放宽（否则 罕见星尘券x20 会被当成 罕见星尘）
    assert not items["传说星尘券x5"].get("name_suffix")
    assert not items["罕见星尘券x20"].get("name_suffix")


def test_interface_mirror_cases_match_whitelist_names():
    # 面板 case 名必须与白名单 name 完全一致（_enabled_items 取交集；只改一侧会静默不买）
    whitelist = json.loads((ROOT / "config" / "purchase_whitelist.json").read_text(encoding="utf-8"))
    known = {item["name"] for item in whitelist["stores"]["mirror_shop"]["items"]}
    interface = json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8"))
    cases = [case["name"] for case in interface["option"]["镜像竞技兑换_物品选择"]["cases"]]
    assert set(cases) <= known


def main():
    tests = [value for key, value in sorted(globals().items()) if key.startswith("test_")]
    for test in tests:
        test()
    print(f"STORE_PURCHASE_OK ({len(tests)} tests)")


if __name__ == "__main__":
    main()
