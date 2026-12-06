# -*- coding: utf-8 -*-
"""P-210 限时贸易：R5 芯片箱进白名单 + 「没归一化的芯片箱」点名日志（离线回归）。

背景（2026-11-26 实机 .tmp/verify-1126/cases/limited-FALLBACK/20261126-022301）：
货架在售 R5扩大 / R5收割 / R5神威 / R5装填（单价 120000），而运行期白名单只有 7 项 R4；
旧 scan_items 用 _canonical_item 过滤后直接 continue，日志只能说「两页商品均已售罄」或
「货架可读但都不是白名单商品」，看不出被过滤掉的正是 R5。

覆盖五件事：
① 稀有度口径已落到 config/purchase_whitelist.json 的 chip_rarities（缺键 / 非法值退回 R4+R5）
② R5 进白名单后能命中；R4 行为不变（关掉芯片箱、品质只勾 R4 两种情况白名单与旧版一致）
③ 截断串不带稀有度前缀时不许误配到 R5（R5 单价 120000，买错代价高）
④ 货架上像芯片箱却没归一化的串被计数 + 打一行日志，且不改变 scan_is_blank / describe_scan 判定
⑤ 四个购买策略在混合 R4+R5 货架上的选择不越界（白名单外、比价用 R4 更便宜）

绿证：<venv python> -m unittest tools.test_limited_trade_r5_whitelist -v
红证（HEAD 旧模块副本）：
  git show HEAD:agent/limited_trade.py > .tmp/red-p210/limited_trade_head.py
  LIMITED_TRADE_MODULE=.tmp/red-p210/limited_trade_head.py <venv python> -m unittest tools.test_limited_trade_r5_whitelist -v
"""

from pathlib import Path
import copy
import importlib.util
import json
import logging
import os
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

_MODULE_PATH = Path(
    os.environ.get("LIMITED_TRADE_MODULE") or (ROOT / "agent" / "limited_trade.py")
)
_spec = importlib.util.spec_from_file_location("limited_trade_r5_whitelist_under_test", _MODULE_PATH)
_lt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lt
_spec.loader.exec_module(_lt)

LOG_NAME = "laa.limited_trade"

# 芯片类型以仓库配置为唯一事实来源（config/purchase_whitelist.json 的 chip_types）。
CHIP_TYPES = tuple(_lt.CHIP_TYPES)
R4_CHIPS = ["R4%s芯片箱" % chip_type for chip_type in CHIP_TYPES]
R5_CHIPS = ["R5%s芯片箱" % chip_type for chip_type in CHIP_TYPES]


# --------------------------------------------------------------------------- 假设备
class _Image:
    shape = (720, 1280, 3)


IMAGE = _Image()


class _Result:
    def __init__(self, text, box):
        self.text = text
        self.box = box


class _Detail:
    def __init__(self, hits):
        self.hit = True
        self.best_result = None
        self.all_results = [_Result(text, box) for text, box in hits]


class _Context:
    def __init__(self, hits):
        self.hits = list(hits)

    def run_recognition(self, node, image, pipeline_override=None):
        return _Detail(self.hits)


class _Collector(logging.Handler):
    def __init__(self, sink):
        logging.Handler.__init__(self)
        self.sink = sink

    def emit(self, record):
        self.sink.append(record)


class _Logs:
    def __init__(self):
        self.records = []

    def __enter__(self):
        self._logger = logging.getLogger(LOG_NAME)
        self._old_level = self._logger.level
        self._logger.setLevel(logging.DEBUG)
        self._handler = _Collector(self.records)
        self._logger.addHandler(self._handler)
        return self

    def __exit__(self, *exc):
        self._logger.removeHandler(self._handler)
        self._logger.setLevel(self._old_level)
        return False

    def at(self, level):
        return [r.getMessage() for r in self.records if r.levelno == level]

    def any(self, level):
        return any(r.levelno == level for r in self.records)


def _write_config(tmpdir, store):
    path = Path(tmpdir) / "purchase_whitelist.json"
    path.write_text(
        json.dumps({"stores": {"limited_trade": store}}, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def _settings(chip_boxes=True, rarities=None, strategies=None):
    settings = copy.deepcopy(_lt.DEFAULT_SETTINGS)
    settings["chip_boxes"] = chip_boxes
    if rarities is not None:
        settings["chip_rarities"] = {
            chip_type: set(rarities) for chip_type in _lt.DEFAULT_SETTINGS["chip_rarities"]
        }
    if strategies is not None:
        settings["strategies"] = dict(_lt.DEFAULT_SETTINGS["strategies"])
        settings["strategies"]["chip_boxes"] = strategies
    return settings


def _chip_whitelist(settings):
    return [name for name in _lt.build_whitelist(settings) if _lt.item_category(name) == "chip_boxes"]


def _record(name, price, page="first", x=100.0, discounted=False, sold_out=False):
    return {
        "name": name,
        "page": page,
        "x": float(x),
        "y": 100.0,
        "world_x": float(x),
        "sold_out": sold_out,
        "price": price,
        "discount_text": "20%" if discounted else None,
        "discounted": discounted,
    }


# 2026-11-26 02:23:34 帧里 R5 在售那几件的实测框（1280 基准，含价格条）。
MIXED_SHELF = [
    ("R5收割芯片箱", (297, 299, 119, 22)),
    ("R5装填芯片箱", (945, 299, 119, 22)),
    ("R4装填芯片箱", (297, 537, 117, 22)),
    ("120000", (337, 342, 68, 21)),
    ("120000", (541, 341, 79, 22)),
    ("20000", (310, 578, 90, 24)),
]


# --------------------------------------------------------------------------- ① 稀有度口径
class RarityConfigTest(unittest.TestCase):
    def test_repo_config_declares_r4_and_r5(self):
        """仓库配置必须显式声明 R4+R5：这才是「放开 R5」的落点，不再靠模块常量。"""
        self.assertEqual(tuple(_lt.CHIP_RARITIES), ("R4", "R5"))

    def test_reads_declared_rarities_from_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_config(tmpdir, {"chip_rarities": ["R4", "R5"]})
            self.assertEqual(_lt._discover_chip_rarities(path), ("R4", "R5"))
            only_r4 = _write_config(tmpdir, {"chip_rarities": ["R4"]})
            self.assertEqual(_lt._discover_chip_rarities(only_r4), ("R4",))

    def test_normalises_and_drops_illegal_values(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_config(tmpdir, {"chip_rarities": ["r5", " R4 ", "R6", "", "R4"]})
            self.assertEqual(_lt._discover_chip_rarities(path), ("R5", "R4"))

    def test_missing_key_falls_back_to_r4_and_r5(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = _write_config(tmpdir, {"chip_types": ["装填"]})
            self.assertEqual(_lt._discover_chip_rarities(path), ("R4", "R5"))

    def test_missing_file_falls_back_to_r4_and_r5(self):
        self.assertEqual(
            _lt._discover_chip_rarities(Path(tempfile.gettempdir()) / "no_such_whitelist.json"),
            ("R4", "R5"),
        )


# --------------------------------------------------------------------------- ② R5 白名单 / R4 不变
class WhitelistR5Test(unittest.TestCase):
    def test_r5_chip_boxes_join_whitelist_when_enabled(self):
        chips = _chip_whitelist(_settings(chip_boxes=True))
        self.assertEqual(len(chips), 14)
        self.assertEqual(sorted(name for name in chips if name.startswith("R5")), sorted(R5_CHIPS))
        self.assertEqual(sorted(name for name in chips if name.startswith("R4")), sorted(R4_CHIPS))

    def test_r4_set_unchanged(self):
        """R4 那 7 项与旧版逐字相同，且非芯片箱条目一字不差（只多出 R5 那 7 项）。"""
        settings = _settings(chip_boxes=True)
        chips_off = set(_lt.build_whitelist(_settings(chip_boxes=False)))
        chips_on = set(_lt.build_whitelist(settings))
        self.assertEqual(sorted(chips_on - chips_off), sorted(R5_CHIPS + R4_CHIPS))
        self.assertEqual(sorted(chips_off), sorted(chips_on - set(R5_CHIPS) - set(R4_CHIPS)))

    def test_chip_boxes_off_still_buys_nothing_chip(self):
        self.assertEqual(_chip_whitelist(_settings(chip_boxes=False)), [])

    def test_narrowed_to_r4_keeps_old_seven(self):
        """实例配置品质只勾 R4（P-210 现场）⇒ 白名单仍只有 7 项 R4，行为不变。"""
        chips = _chip_whitelist(_settings(chip_boxes=True, rarities={"R4"}))
        self.assertEqual(sorted(chips), sorted(R4_CHIPS))

    def test_rarity_scope_logs_only_when_narrowed(self):
        with _Logs() as logs:
            _lt._log_rarity_scope(_settings(chip_boxes=True, rarities={"R4"}))
        warnings = logs.at(logging.WARNING)
        self.assertTrue(warnings, "品质只勾 R4 时必须留一行 warning")
        self.assertIn("收窄", warnings[0])
        self.assertIn("R5", warnings[0])

        with _Logs() as logs_full:
            _lt._log_rarity_scope(_settings(chip_boxes=True))
        self.assertFalse(logs_full.any(logging.WARNING), "R4+R5 全放行不该报警")

        with _Logs() as logs_off:
            _lt._log_rarity_scope(_settings(chip_boxes=False, rarities={"R4"}))
        self.assertFalse(logs_off.any(logging.WARNING), "没开芯片箱不该讨论稀有度")


# --------------------------------------------------------------------------- ③ 前缀守卫
class CanonicalRarityGuardTest(unittest.TestCase):
    """R5 单价 120000：串被裁掉前缀时，宁可不买也不能配到贵的 R5。"""

    def setUp(self):
        self.choices = R4_CHIPS + R5_CHIPS

    def test_r5_exact_match(self):
        stats = {}
        self.assertEqual(_lt._canonical_item("R5精力芯片箱", self.choices, stats=stats), "R5精力芯片箱")
        self.assertEqual(int(stats.get("missing_rarity") or 0), 0)

    def test_r4_exact_match_unchanged(self):
        stats = {}
        self.assertEqual(_lt._canonical_item("R4精力芯片箱", self.choices, stats=stats), "R4精力芯片箱")
        self.assertEqual(int(stats.get("missing_rarity") or 0), 0)

    def test_truncated_without_rarity_never_matches_r5(self):
        """R4+R5 都在白名单时，裸「精力芯片箱」两件候选都像 ⇒ 不许猜，直接 None。"""
        stats = {}
        with _Logs() as logs:
            self.assertIsNone(_lt._canonical_item("精力芯片箱", self.choices, stats=stats))
        self.assertEqual(int(stats.get("missing_rarity") or 0), 0)
        self.assertFalse([t for t in logs.at(logging.WARNING) if "缺少稀有度前缀" in t])

    def test_truncated_without_rarity_counts_missing_rarity_when_ambiguous_free(self):
        """白名单只有 R4 时，裸「精力芯片箱」曾被反向唯一命中成 R4 ⇒ 现须计数并跳过（P-168 口径）。"""
        stats = {}
        with _Logs() as logs:
            self.assertIsNone(_lt._canonical_item("精力芯片箱", R4_CHIPS, stats=stats))
        self.assertEqual(int(stats.get("missing_rarity") or 0), 1)
        warnings = logs.at(logging.WARNING)
        self.assertTrue(warnings)
        self.assertIn("缺少稀有度前缀", warnings[0])

    def test_truncated_chip_suffix_without_rarity_never_matches_r5(self):
        stats = {}
        self.assertIsNone(_lt._canonical_item("精力芯", self.choices, stats=stats))

    def test_r5_text_never_matches_r4_candidate(self):
        """R5 串对 R4-only 白名单必须是 None（不许把 R5 当 R4 买，也不许反过来）。"""
        stats = {}
        self.assertIsNone(_lt._canonical_item("R5精力芯片箱", R4_CHIPS, stats=stats))
        self.assertIsNone(_lt._canonical_item("R4精力芯片箱", R5_CHIPS, stats=stats))


# --------------------------------------------------------------------------- ④ 未归一化串点名
class UnmatchedChipBoxLogTest(unittest.TestCase):
    def setUp(self):
        self.engine = _lt.LimitedTradeEngine()

    def test_unmatched_r5_counted_and_logged(self):
        stats = {"missing_rarity": 0, "price_marks": 0, "discount_marks": 0, "sold_out_marks": 0}
        with _Logs() as logs:
            items = self.engine.scan_items(_Context(MIXED_SHELF), IMAGE, R4_CHIPS, "second", 0, stats=stats)
        self.assertEqual([item["name"] for item in items], ["R4装填芯片箱"])
        self.assertEqual(int(stats.get("unmatched_chip_box_marks") or 0), 2)
        self.assertEqual(sorted(stats.get("unmatched_chip_boxes") or []), ["R5收割芯片箱", "R5装填芯片箱"])
        warnings = [text for text in logs.at(logging.WARNING) if "没归一化到白名单" in text]
        self.assertTrue(warnings, "货架上有没归一化的芯片箱必须打一行日志")
        self.assertIn("R5装填芯片箱", warnings[0])
        self.assertIn("R5收割芯片箱", warnings[0])
        self.assertIn("2 件", warnings[0])

    def test_matched_chip_boxes_are_not_counted(self):
        """放行 R5 后，命中白名单的 R5装填 不该再被当成「没归一化」；只有类型本身没开（收割）才点名。"""
        stats = {}
        with _Logs() as logs:
            items = self.engine.scan_items(_Context(MIXED_SHELF), IMAGE, R4_CHIPS + R5_CHIPS, "second", 0, stats=stats)
        self.assertEqual(
            sorted(item["name"] for item in items),
            sorted(["R4装填芯片箱", "R5装填芯片箱"]),
        )
        self.assertEqual(list(stats.get("unmatched_chip_boxes") or []), ["R5收割芯片箱"])
        self.assertEqual(int(stats.get("unmatched_chip_box_marks") or 0), 1)
        warnings = [t for t in logs.at(logging.WARNING) if "没归一化到白名单" in t]
        self.assertTrue(warnings)
        self.assertIn("R5收割芯片箱", warnings[0])
        self.assertNotIn("R5装填芯片箱", warnings[0])

    def test_non_chip_box_text_is_not_counted(self):
        stats = {}
        with _Logs() as logs:
            self.engine.scan_items(_Context([("亚金合金", (965, 537, 77, 22))]), IMAGE, R4_CHIPS, "second", 0, stats=stats)
        self.assertEqual(list(stats.get("unmatched_chip_boxes") or []), [])
        self.assertFalse([t for t in logs.at(logging.WARNING) if "没归一化到白名单" in t])

    def test_blank_verdict_and_failure_path_unchanged(self):
        """整屏只有白名单外的 R5、且没有价格/折扣/售罄角标时，仍按旧口径判「可读但无商品」。"""
        shelf = [("R5装填芯片箱", (945, 299, 119, 22))]
        stats = {"missing_rarity": 0, "price_marks": 0, "discount_marks": 0, "sold_out_marks": 0}
        first = self.engine.scan_items(_Context(shelf), IMAGE, R4_CHIPS, "first", 0, stats=stats)
        second = self.engine.scan_items(_Context(shelf), IMAGE, R4_CHIPS, "second", 0, stats=stats)
        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertTrue(_lt.scan_is_blank(first, second, stats))
        report = _lt.describe_scan([], [], [], 0, unmatched_chip_boxes=len(stats["unmatched_chip_boxes"]))
        self.assertEqual(report["items"], 0)
        self.assertEqual(report["unmatched_chip_boxes"], 1)
        self.assertIn("没归一化到白名单", report["reason"])

    def test_describe_scan_without_unmatched_keeps_old_text(self):
        report = _lt.describe_scan([], [], ["R4装填芯片箱"], 0)
        self.assertNotIn("没归一化到白名单", report["reason"])
        self.assertEqual(report["unmatched_chip_boxes"], 0)


# --------------------------------------------------------------------------- ⑤ 四策略不越界
class StrategyOnMixedShelfTest(unittest.TestCase):
    def _scan(self, choices):
        stats = {"missing_rarity": 0, "price_marks": 0, "discount_marks": 0, "sold_out_marks": 0}
        engine = _lt.LimitedTradeEngine()
        return engine.scan_items(_Context(MIXED_SHELF), IMAGE, choices, "first", 0, stats=stats)

    def test_r4_only_whitelist_never_plans_r5(self):
        first = self._scan(R4_CHIPS)
        for strategy in _lt.PURCHASE_STRATEGIES:
            settings = _settings(chip_boxes=True, rarities={"R4"}, strategies=strategy)
            second_names, first_names = _lt.select_purchase_plan(first, [], settings)
            planned = second_names + first_names
            self.assertTrue(all(name in R4_CHIPS for name in planned), (strategy, planned))

    def test_full_whitelist_plans_r4_and_r5_for_one_and_all(self):
        first = self._scan(R4_CHIPS + R5_CHIPS)
        for strategy in (_lt.STRATEGY_ONE, _lt.STRATEGY_ALL):
            settings = _settings(chip_boxes=True, strategies=strategy)
            second_names, first_names = _lt.select_purchase_plan(first, [], settings)
            planned = set(second_names + first_names)
            self.assertEqual(planned, {"R4装填芯片箱", "R5装填芯片箱"})

    def test_discount_strategy_only_takes_discounted(self):
        first = [
            _record("R4装填芯片箱", 20000),
            _record("R5装填芯片箱", 120000),
            _record("R5收割芯片箱", 120000, discounted=True),
        ]
        settings = _settings(strategies=_lt.STRATEGY_DISCOUNT)
        second_names, first_names = _lt.select_purchase_plan(first, [], settings)
        self.assertEqual(second_names + first_names, ["R5收割芯片箱"])

    def test_fallback_takes_cheapest_priced_and_skips_r5_when_r4_exists(self):
        first = [
            _record("R4装填芯片箱", 20000),
            _record("R5装填芯片箱", 120000, x=10.0),
            _record("R5收割芯片箱", 120000),
        ]
        settings = _settings(strategies=_lt.STRATEGY_FALLBACK)
        second_names, first_names = _lt.select_purchase_plan(first, [], settings)
        self.assertEqual(second_names + first_names, ["R4装填芯片箱"])

    def test_fallback_excludes_unpriced_items_from_price_compare(self):
        first = [
            _record("R4装填芯片箱", None),
            _record("R4扩大芯片箱", 20000),
        ]
        settings = _settings(strategies=_lt.STRATEGY_FALLBACK)
        with _Logs() as logs:
            second_names, first_names = _lt.select_purchase_plan(first, [], settings)
        self.assertEqual(second_names + first_names, ["R4扩大芯片箱"])
        self.assertTrue([t for t in logs.at(logging.WARNING) if "读不到价格" in t])

    def test_one_and_all_still_skip_sold_out_and_unpriced(self):
        """策略只挑候选：售罄/读不到价由 scan_pages 与购买循环把关，这里只确认不越界到白名单外。"""
        first = [
            _record("R4装填芯片箱", 20000),
            _record("R5装填芯片箱", 120000, sold_out=True),
        ]
        for strategy in (_lt.STRATEGY_ONE, _lt.STRATEGY_ALL):
            settings = _settings(strategies=strategy)
            second_names, first_names = _lt.select_purchase_plan(first, [], settings)
            self.assertTrue(set(second_names + first_names) <= set(R4_CHIPS + R5_CHIPS))


if __name__ == "__main__":
    unittest.main()
