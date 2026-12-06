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


def test_one_per_item_dedupes_two_prefixes_of_same_item():
    # 同屏 乐团传说星尘 + 虫洞传说星尘 都命中同一条目：一轮只买 1 件
    resolved = [
        (0, {"name": "虫洞传说星尘"}, entry("乐团传说星尘", 5000, col=0)),
        (0, {"name": "虫洞传说星尘"}, entry("虫洞传说星尘", 5000, col=1)),
    ]
    picked = store._one_per_item(resolved, set())
    assert len(picked) == 1


def test_one_per_item_skips_already_bought_item():
    resolved = [(0, {"name": "虫洞传说星尘"}, entry("虫洞传说星尘", 5000))]
    assert store._one_per_item(resolved, {0}) == []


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
