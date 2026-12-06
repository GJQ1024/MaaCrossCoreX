# -*- coding: utf-8 -*-
"""P-168（限时贸易所）六条拍板的离线回归：购买策略选择语义。

新增文件，不动 tools/test_limited_trade.py（既有 43 例）。
⑥「购买所有本商品」= 买到缺货（2026-11-26 落地）：计划仍每件 1 次，买到缺货由
购买循环实现（确认买到后用当前帧重读货架，仍可买就把同一件留在 pending 继续买），
护栏 MAX_PURCHASES_ALL=20 / NO_PROGRESS_LIMIT=2。

红证：把 LIMITED_TRADE_MODULE 指向旧副本，同一条用例必须 FAIL ——
  LIMITED_TRADE_MODULE=.tmp/red-all/limited_trade_head.py \
      python -m unittest tools.test_limited_trade_strategies.AllRepeatPurchaseTest -v

运行：python -m unittest tools.test_limited_trade_strategies -v
"""

from pathlib import Path
import contextlib
import importlib.util
import json
import logging
import os
import sys
import unittest


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

# 被测模块：默认工作树的 agent/limited_trade.py（绿证），设 LIMITED_TRADE_MODULE
# 指向旧副本即为红证（旧码没有重复购买入口，AllRepeatPurchaseTest 必然 FAIL）。
_MODULE_PATH = Path(
    os.environ.get("LIMITED_TRADE_MODULE") or (ROOT / "agent" / "limited_trade.py")
)
_spec = importlib.util.spec_from_file_location("limited_trade_under_test", _MODULE_PATH)
_lt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lt
_spec.loader.exec_module(_lt)

CATEGORY_ORDER = _lt.CATEGORY_ORDER
CHIP_TYPES = _lt.CHIP_TYPES
DEFAULT_SETTINGS = _lt.DEFAULT_SETTINGS
PURCHASE_STRATEGIES = _lt.PURCHASE_STRATEGIES
STRATEGY_ALL = _lt.STRATEGY_ALL
STRATEGY_DISCOUNT = _lt.STRATEGY_DISCOUNT
STRATEGY_FALLBACK = _lt.STRATEGY_FALLBACK
STRATEGY_ONE = _lt.STRATEGY_ONE
_select_case = _lt._select_case
select_purchase_plan = _lt.select_purchase_plan
LOG_NAME = "laa.limited_trade"

def item(name, page, x, y, offset=0, price=None, discounted=None, discount_text=None):
    """构造一条 scan_items 产出的货架记录（字段名与生产代码一致）。"""
    record = {"name": name, "page": page, "x": x, "y": y, "world_x": x + offset}
    if price is not None:
        record["price"] = price
    if discounted is not None:
        record["discounted"] = discounted
    if discount_text is not None:
        record["discount_text"] = discount_text
    return record


def settings_with(**overrides):
    table = {category: STRATEGY_ONE for category in CATEGORY_ORDER}
    table.update(overrides)
    return {"strategies": table}


class OneStrategyTest(unittest.TestCase):
    """①「仅购买一个本商品」= 每种符合条件的商品各买 1 件。"""

    def test_one_strategy_takes_every_qualifying_item_not_just_the_first(self):
        # 同一视觉行里 4 件素材：旧实现只留空间序第一件，新语义每件各 1 件。
        first = [
            item("亚金合金", "first", 100, 100, price=1000),
            item("亚金电池", "first", 300, 100, price=30000),
            item("亚金组件", "first", 500, 100, price=9000),
            item("亚金半导体", "first", 700, 100, price=12000),
        ]
        second_names, first_names = select_purchase_plan(
            first, [], settings_with(materials=STRATEGY_ONE)
        )
        self.assertEqual(second_names, [])
        self.assertEqual(
            first_names, ["亚金合金", "亚金电池", "亚金组件", "亚金半导体"]
        )
        self.assertEqual(len(first_names), 4)  # 不是「只取第一件」

    def test_one_strategy_across_two_pages_buys_each_name_once(self):
        # 两个 world：第一页 3 件、左拖后第二页 2 件，其中「亚金电池」两页都出现。
        first = [
            item("亚金电池", "first", 100, 100, price=30000),
            item("涅槃剂", "first", 300, 100, price=5000),
            item("进化之息", "first", 100, 300, price=92800),
        ]
        second = [
            item("亚金组件", "second", 700, 100, offset=260, price=9000),
            item("亚金电池", "second", 500, 100, offset=260, price=30000),
        ]
        second_names, first_names = select_purchase_plan(
            first, second, settings_with(materials=STRATEGY_ONE)
        )
        # 同名跨页只买 1 次，且归属按空间序（去重后取 second 页记录）
        self.assertEqual(second_names, ["亚金电池", "亚金组件"])
        self.assertEqual(first_names, ["涅槃剂", "进化之息"])
        names = second_names + first_names
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(len(names), 4)


class FallbackStrategyTest(unittest.TestCase):
    """② FALLBACK = 其它策略都没选中任何商品时，按类各买 1 件最便宜的。"""

    def test_fallback_stays_idle_when_another_category_selected(self):
        first = [
            item("亚金电池", "first", 100, 100, price=30000),
            item("涅槃剂", "first", 300, 100, price=5000),
            item("进化之息", "first", 500, 100, price=92800),
            item("技能3", "first", 700, 300),
        ]
        second_names, first_names = select_purchase_plan(
            first, [],
            settings_with(materials=STRATEGY_FALLBACK, training=STRATEGY_ONE),
        )
        self.assertEqual(second_names, [])
        # 技能书选中了 1 件 ⇒ 素材的兜底整类不参与（全局门，见 limited_trade.py:401）
        self.assertEqual(first_names, ["技能3"])

    def test_fallback_triggers_and_buys_only_one_cheapest_per_category(self):
        first = [
            item("亚金电池", "first", 100, 100, price=30000),
            item("涅槃剂", "first", 300, 100, price=5000),
            item("进化之息", "first", 500, 100, price=92800),
        ]
        second_names, first_names = select_purchase_plan(
            first, [], settings_with(materials=STRATEGY_FALLBACK)
        )
        self.assertEqual(second_names, [])
        self.assertEqual(first_names, ["涅槃剂"])  # 最便宜，且只 1 件

    def test_fallback_buys_cheapest_of_each_fallback_category(self):
        first = [
            item("亚金电池", "first", 100, 100, price=30000),
            item("涅槃剂", "first", 300, 100, price=5000),
            item("稀有模块", "first", 100, 300, price=20000),
            item("定制模块", "first", 300, 300, price=9000),
        ]
        second_names, first_names = select_purchase_plan(
            first, [],
            settings_with(materials=STRATEGY_FALLBACK, modules=STRATEGY_FALLBACK),
        )
        self.assertEqual(second_names, [])
        self.assertEqual(first_names, ["涅槃剂", "定制模块"])

    def test_fallback_skips_category_whose_prices_are_all_unreadable(self):
        first = [
            item("亚金电池", "first", 100, 100),   # 读不到价格
            item("亚金组件", "first", 300, 100),   # 读不到价格
            item("定制模块", "first", 100, 300, price=9000),
        ]
        with self.assertLogs("laa.limited_trade", level="WARNING") as logs:
            second_names, first_names = select_purchase_plan(
                first, [],
                settings_with(materials=STRATEGY_FALLBACK, modules=STRATEGY_FALLBACK),
            )
        self.assertEqual(second_names, [])
        # 素材类一件都不猜；模块类照常买最便宜
        self.assertEqual(first_names, ["定制模块"])
        self.assertTrue(any("不猜价格" in line for line in logs.output), logs.output)

    def test_fallback_never_compares_unpriced_items(self):
        first = [
            item("亚金电池", "first", 100, 100),               # 无价：可能最便宜也不能选
            item("亚金组件", "first", 300, 100, price=9000),
            item("涅槃剂", "first", 500, 100, price=5000),
        ]
        with self.assertLogs("laa.limited_trade", level="WARNING") as logs:
            second_names, first_names = select_purchase_plan(
                first, [], settings_with(materials=STRATEGY_FALLBACK)
            )
        self.assertEqual(second_names, [])
        self.assertEqual(first_names, ["涅槃剂"])
        self.assertTrue(
            any("排除在比价之外" in line for line in logs.output), logs.output
        )


class DiscountStrategyTest(unittest.TestCase):
    """①③配套：DISCOUNT = 只买带折扣角标的；读不到折扣不算特价。"""

    def test_discount_takes_only_marked_items(self):
        first = [
            item("亚金电池", "first", 100, 100, price=30000, discounted=False),
            item("涅槃剂", "first", 300, 100, price=5000,
                 discounted=True, discount_text="-10%"),
            item("亚金组件", "first", 500, 100, price=1000, discounted=False),
        ]
        second_names, first_names = select_purchase_plan(
            first, [], settings_with(materials=STRATEGY_DISCOUNT)
        )
        self.assertEqual(second_names, [])
        # 更便宜的「亚金组件」没有折扣角标 ⇒ 不选；只买带折扣的「涅槃剂」
        self.assertEqual(first_names, ["涅槃剂"])

    def test_discount_selection_suppresses_fallback_categories(self):
        first = [
            item("亚金电池", "first", 100, 100, price=30000,
                 discounted=True, discount_text="-30%"),
            item("定制模块", "first", 100, 300, price=9000),
        ]
        second_names, first_names = select_purchase_plan(
            first, [],
            settings_with(materials=STRATEGY_DISCOUNT, modules=STRATEGY_FALLBACK),
        )
        self.assertEqual(second_names, [])
        self.assertEqual(first_names, ["亚金电池"])


class InterfaceContractTest(unittest.TestCase):
    """③ 常量/默认值/界面文案必须一致。"""

    def setUp(self):
        self.interface = json.loads(
            (ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig")
        )

    def test_strategy_constants_and_defaults(self):
        self.assertEqual(
            PURCHASE_STRATEGIES,
            (STRATEGY_ALL, STRATEGY_ONE, STRATEGY_FALLBACK, STRATEGY_DISCOUNT),
        )
        self.assertEqual(STRATEGY_ALL, "购买所有本商品")
        self.assertEqual(STRATEGY_ONE, "仅购买一个本商品")
        self.assertEqual(STRATEGY_FALLBACK, "当没有其他满足要求商品时购买本商品")
        self.assertEqual(STRATEGY_DISCOUNT, "只购买特价商品")
        self.assertEqual(
            DEFAULT_SETTINGS["strategies"],
            {category: STRATEGY_ONE for category in CATEGORY_ORDER},
        )
        self.assertIs(DEFAULT_SETTINGS["chip_boxes"], False)

    def test_interface_select_defaults_to_one_strategy(self):
        options = self.interface["option"]
        for category in ("素材", "技能书", "模块", "芯片箱"):
            select = options["限时贸易_%s购买策略" % category]
            self.assertEqual(
                [case["name"] for case in select["cases"]],
                list(PURCHASE_STRATEGIES),
                category,
            )
            self.assertEqual(select["default_case"], STRATEGY_ONE, category)
            # ③ 界面必须标清消耗
            self.assertIn("买到缺货（消耗最大）", select["doc"], category)
            self.assertIn("每种符合条件的商品各买 1 件", select["doc"], category)
            self.assertIn("最便宜", select["doc"], category)
            self.assertIn("折扣角标", select["doc"], category)

    def test_chip_type_checkboxes_stay_in_sync_with_whitelist_config(self):
        # ⑤ 数据驱动的落点：界面清单必须等于 CHIP_TYPES（配置派生），否则勾了也不买
        chip_types = self.interface["option"]["限时贸易_芯片箱类型"]
        self.assertEqual([case["name"] for case in chip_types["cases"]], list(CHIP_TYPES))
        self.assertEqual(chip_types["default_case"], list(CHIP_TYPES))


class SavedConfigTest(unittest.TestCase):
    """③ 补充风险：界面改默认值只影响新建实例，存量实例按 index 生效。"""

    def test_saved_index_keeps_its_strategy_regardless_of_new_default(self):
        # _select_case 优先 selected_case，其次按 index 取 PURCHASE_STRATEGIES[index]
        self.assertEqual(
            _select_case({"index": 0}, PURCHASE_STRATEGIES, STRATEGY_ONE), STRATEGY_ALL
        )
        self.assertEqual(
            _select_case({"index": 2}, PURCHASE_STRATEGIES, STRATEGY_ONE),
            STRATEGY_FALLBACK,
        )
        self.assertEqual(
            _select_case({"index": 3}, PURCHASE_STRATEGIES, STRATEGY_ONE),
            STRATEGY_DISCOUNT,
        )
        # 没有该选项时才落到新默认值
        self.assertEqual(_select_case(None, PURCHASE_STRATEGIES, STRATEGY_ONE), STRATEGY_ONE)


class _LogCapture(logging.Handler):
    """抓 laa.limited_trade 的日志消息（getMessage()，与 %s 渲染后的文本逐字比较）。"""

    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


@contextlib.contextmanager
def captured_logs():
    """临时挂一个 handler 收 laa.limited_trade 的消息（顺手放开 INFO 级）。"""
    capture = _LogCapture()
    logger = logging.getLogger(LOG_NAME)
    old_level = logger.level
    logger.addHandler(capture)
    logger.setLevel(logging.DEBUG)
    try:
        yield capture
    finally:
        logger.removeHandler(capture)
        logger.setLevel(old_level)


def capture_plan_logs(first, second, settings):
    """跑一次 select_purchase_plan，返回 (plan, 日志消息列表)。"""
    capture = _LogCapture()
    logger = logging.getLogger(LOG_NAME)
    old_level = logger.level
    logger.addHandler(capture)
    logger.setLevel(logging.DEBUG)
    try:
        plan = select_purchase_plan(first, second, settings)
    finally:
        logger.removeHandler(capture)
        logger.setLevel(old_level)
    return plan, capture.messages


# 旧码（HEAD）实测金标：同一份货架、同一组 settings 下 select_purchase_plan 的计划与日志。
# 三件读不到价格（技能2 / 稀有模块 / R5装填芯片箱）用来同时验「不猜价格」。
GOLDEN_FIRST = [
    item("亚金电池", "first", 100, 100, price=1800),
    item("涅槃剂", "first", 300, 100, price=900),
    item("技能2", "first", 500, 100),
    item("技能3", "first", 700, 100, price=1200, discounted=True, discount_text="1-10%"),
    item("稀有模块", "first", 900, 100),
    item("定制模块", "first", 1100, 100, price=3200),
    item("凝胶", "first", 100, 320),
]
GOLDEN_SECOND = [
    item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500),
    item("R5装填芯片箱", "second", 900, 100, offset=260),
    item("荧晶单元", "second", 1100, 100, offset=260, price=700, discounted=True, discount_text="-10%"),
]
FALLBACK_WARNINGS = [
    "限时贸易所兜底策略：materials 类有 1 件读不到价格，已排除在比价之外",
    "限时贸易所兜底策略：training 类有 1 件读不到价格，已排除在比价之外",
    "限时贸易所兜底策略：modules 类有 1 件读不到价格，已排除在比价之外",
    "限时贸易所兜底策略：chip_boxes 类有 1 件读不到价格，已排除在比价之外",
]


class _ScriptedShelfEngine:
    """按脚本顺序返回货架的假 engine：只模拟 scan_items 的返回，不做任何 OCR。

    这里验的是购买循环的决策（同一件买到缺货），不是识别；识别由
    tools/test_limited_trade.py 的真实 OCR 用例覆盖。脚本元素为「这一轮货架上
    能解析出的记录列表」，用完后返回空列表（等价于读不到任何商品）。
    """

    def __init__(self, rounds):
        self.rounds = [list(round) for round in rounds]
        self.scans = 0
        self.sleeps = 0

    def shot(self, context):
        return "frame"

    def scan_items(self, context, image, choices, page):
        self.scans += 1
        if self.rounds:
            return [dict(record) for record in self.rounds.pop(0)]
        return []

    def sleep(self, context, seconds):
        self.sleeps += 1
        return None


class OtherStrategiesUnchangedTest(unittest.TestCase):
    """③ 回归护栏：ONE / FALLBACK / DISCOUNT 的计划与日志必须与改动前逐字一致。"""

    def test_one_strategy_output_is_unchanged(self):
        plan, messages = capture_plan_logs(GOLDEN_FIRST, GOLDEN_SECOND, settings_with())
        self.assertEqual(
            plan,
            (
                ["R4装填芯片箱", "R5装填芯片箱", "荧晶单元"],
                ["亚金电池", "涅槃剂", "技能2", "技能3", "稀有模块", "定制模块", "凝胶"],
            ),
        )
        self.assertEqual(messages, [])

    def test_fallback_only_when_nothing_else_selected_is_unchanged(self):
        plan, messages = capture_plan_logs(
            GOLDEN_FIRST, GOLDEN_SECOND, settings_with(materials=STRATEGY_DISCOUNT)
        )
        self.assertEqual(
            plan,
            (
                ["R4装填芯片箱", "R5装填芯片箱", "荧晶单元"],
                ["技能2", "技能3", "稀有模块", "定制模块"],
            ),
        )
        self.assertEqual(messages, [])

    def test_fallback_all_categories_output_is_unchanged(self):
        settings = settings_with(**{category: STRATEGY_FALLBACK for category in CATEGORY_ORDER})
        plan, messages = capture_plan_logs(GOLDEN_FIRST, GOLDEN_SECOND, settings)
        self.assertEqual(
            plan,
            (["R4装填芯片箱", "荧晶单元"], ["技能3", "定制模块"]),
        )
        self.assertEqual(messages, FALLBACK_WARNINGS)

    def test_discount_only_output_is_unchanged(self):
        settings = settings_with(**{category: STRATEGY_DISCOUNT for category in CATEGORY_ORDER})
        plan, messages = capture_plan_logs(GOLDEN_FIRST, GOLDEN_SECOND, settings)
        self.assertEqual(plan, (["荧晶单元"], ["技能3"]))
        self.assertEqual(messages, [])

    def test_mixed_settings_output_is_unchanged(self):
        # 混合里也带一个 ALL 类别：ALL 只改购买循环，计划与日志仍与旧码逐字一致。
        settings = settings_with(
            materials=STRATEGY_DISCOUNT,
            training=STRATEGY_ONE,
            modules=STRATEGY_FALLBACK,
            chip_boxes=STRATEGY_ALL,
        )
        plan, messages = capture_plan_logs(GOLDEN_FIRST, GOLDEN_SECOND, settings)
        self.assertEqual(
            plan,
            (["R4装填芯片箱", "R5装填芯片箱", "荧晶单元"], ["技能2", "技能3"]),
        )
        self.assertEqual(messages, [])


class AllStrategyGapTest(unittest.TestCase):
    """③ 后半「购买所有本商品」= 买到缺货（2026-11-26 落地）。"""

    def test_all_strategy_has_repeat_purchase_machinery(self):
        # 旧码只有 selected.extend(candidates)：计划每件 1 行，买完就从 pending 消失，
        # ALL 与 ONE 完全相同。这条用例在旧副本上必须 FAIL（红证）。
        for name in (
            "is_repeat_purchase_item",
            "all_rebuy_step",
            "apply_all_outcome",
            "_repeat_purchase_after_balance",
        ):
            self.assertTrue(
                hasattr(_lt, name),
                "缺少 %s：「购买所有本商品」与「仅购买一个本商品」一样每件只买 1 件" % name,
            )
        self.assertEqual(getattr(_lt, "MAX_PURCHASES_ALL", None), 20)
        self.assertEqual(getattr(_lt, "NO_PROGRESS_LIMIT", None), 2)

    def test_all_strategy_plan_is_still_one_line_per_item(self):
        # 计划仍每件 1 行是刻意的：重复购买靠购买循环保留 pending，不往计划里塞重复条目，
        # 这样 ONE / FALLBACK / DISCOUNT 的计划与日志才能逐字不变。
        first = [
            item("亚金电池", "first", 100, 100, price=30000),
            item("涅槃剂", "first", 300, 100, price=5000),
        ]
        one_plan = select_purchase_plan(first, [], settings_with(materials=STRATEGY_ONE))
        all_plan = select_purchase_plan(first, [], settings_with(materials=STRATEGY_ALL))
        self.assertEqual(all_plan, one_plan)


class AllRepeatPurchaseTest(unittest.TestCase):
    """③ 后半：同一件一直买到缺货（纯函数判定 + 购买循环接线）。"""

    def _require(self, name):
        value = getattr(_lt, name, None)
        self.assertIsNotNone(
            value, "旧码没有 %s：ALL 买到第一件就结束，没有重复购买" % name
        )
        return value

    def _session(self, **overrides):
        session = _lt._SESSION
        session.clear()
        session.update(
            {
                "settings": settings_with(chip_boxes=STRATEGY_ALL),
                "whitelist": ["R4装填芯片箱"],
                "stage": "second",
                "pending": ["R4装填芯片箱", "R5装填芯片箱"],
                "second_pending": ["R4装填芯片箱", "R5装填芯片箱"],
                "first_pending": [],
                "coin_confirmed": True,
                "all_counts": {},
                "all_purchases": 0,
                "all_stalls": 0,
            }
        )
        session.update(overrides)
        return session

    def test_rebuy_keeps_the_same_item_while_it_stays_purchasable(self):
        step = self._require("all_rebuy_step")
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        first = step(record, 1000, 550, bought_times=0, all_purchases=0, stalls=0)
        self.assertTrue(first["rebuy"])
        self.assertTrue(first["confirmed"])
        self.assertEqual(first["bought"], 1)
        self.assertEqual(first["total"], 1)
        second = step(
            record, 550, 100,
            bought_times=first["bought"], all_purchases=first["total"],
            stalls=first["stalls"],
        )
        self.assertTrue(second["rebuy"])
        self.assertEqual(second["bought"], 2)
        self.assertEqual(second["total"], 2)

    def test_sold_out_shelf_stops_buying(self):
        step = self._require("all_rebuy_step")
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        record["sold_out"] = True
        outcome = step(record, 1000, 550)
        self.assertTrue(outcome["confirmed"])
        self.assertFalse(outcome["rebuy"])
        self.assertIn("已售罄", outcome["reason"])

    def test_unreadable_price_stops_buying_without_guessing(self):
        step = self._require("all_rebuy_step")
        record = item("R4装填芯片箱", "second", 700, 100, offset=260)  # 没有 price
        outcome = step(record, 1000, 550)
        self.assertFalse(outcome["rebuy"])
        self.assertTrue(outcome["warn"])
        self.assertIn("价格读不到", outcome["reason"])

    def test_item_missing_from_shelf_stops_buying(self):
        step = self._require("all_rebuy_step")
        outcome = step(None, 1000, 550)
        self.assertFalse(outcome["rebuy"])
        self.assertTrue(outcome["warn"])
        self.assertIn("找不到", outcome["reason"])

    def test_two_progressless_rounds_stop_the_loop(self):
        step = self._require("all_rebuy_step")
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        first = step(record, 1000, 1000)  # 余额没变 ⇒ 没买到
        self.assertFalse(first["confirmed"])
        self.assertEqual(first["stalls"], 1)
        self.assertTrue(first["rebuy"])  # 第 1 次没进展：再给一次机会
        second = step(
            record, 1000, 1000,
            bought_times=first["bought"], all_purchases=first["total"],
            stalls=first["stalls"],
        )
        self.assertEqual(second["stalls"], 2)
        self.assertFalse(second["rebuy"])  # 连续第 2 次没进展：停
        self.assertTrue(second["warn"])

    def test_single_round_cap_is_twenty_purchases(self):
        step = self._require("all_rebuy_step")
        self.assertEqual(_lt.MAX_PURCHASES_ALL, 20)
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        outcome = step(record, 1000, 550, bought_times=19, all_purchases=19)
        self.assertTrue(outcome["limited"])
        self.assertFalse(outcome["rebuy"])
        self.assertEqual(outcome["total"], 20)

    def test_confirmed_purchase_keeps_item_pending_until_sold_out(self):
        apply = self._require("apply_all_outcome")
        step = self._require("all_rebuy_step")
        session = self._session()
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        keep = step(record, 1000, 550)
        apply(session, "R4装填芯片箱", keep)
        self.assertEqual(session["all_target"], "R4装填芯片箱")
        # 还在 pending 里 ⇒ 下一轮购买分派仍会定位并点它（这就是「一直买到缺货」）
        self.assertIn("R4装填芯片箱", session["pending"])
        self.assertEqual(session["all_counts"]["R4装填芯片箱"], 1)
        sold = dict(record)
        sold["sold_out"] = True
        stop = step(
            sold, 550, 100,
            bought_times=keep["bought"], all_purchases=keep["total"],
            stalls=keep["stalls"],
        )
        apply(session, "R4装填芯片箱", stop)
        self.assertIsNone(session["all_target"])
        self.assertEqual(session["pending"], ["R5装填芯片箱"])
        self.assertEqual(session["second_pending"], ["R5装填芯片箱"])
        self.assertEqual(session["all_counts"]["R4装填芯片箱"], 2)

    def test_round_cap_drops_all_items_of_that_category(self):
        apply = self._require("apply_all_outcome")
        step = self._require("all_rebuy_step")
        session = self._session(pending=["R4装填芯片箱", "R5装填芯片箱", "亚金电池"])
        session["second_pending"] = ["R4装填芯片箱", "R5装填芯片箱", "亚金电池"]
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        capped = step(record, 1000, 550, bought_times=19, all_purchases=19)
        apply(session, "R4装填芯片箱", capped)
        self.assertTrue(session["all_limited"])
        self.assertIsNone(session["all_target"])
        # ALL 类别的两件都摘掉，素材（ONE）不受影响
        self.assertEqual(session["pending"], ["亚金电池"])
        self.assertEqual(session["second_pending"], ["亚金电池"])

    def test_is_repeat_purchase_item_follows_per_category_strategy(self):
        is_repeat = self._require("is_repeat_purchase_item")
        self.assertTrue(is_repeat("R4装填芯片箱", settings_with(chip_boxes=STRATEGY_ALL)))
        self.assertFalse(is_repeat("R4装填芯片箱", settings_with(chip_boxes=STRATEGY_ONE)))
        self.assertFalse(is_repeat("亚金电池", settings_with(chip_boxes=STRATEGY_ALL)))
        self.assertTrue(is_repeat("亚金电池", settings_with(materials=STRATEGY_ALL)))

    def test_purchase_loop_buys_same_item_until_sold_out(self):
        helper = self._require("_repeat_purchase_after_balance")
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        sold = dict(record)
        sold["sold_out"] = True
        engine = _ScriptedShelfEngine([[record], [record], [sold]])
        session = self._session()
        with captured_logs() as capture:
            for before, after in ((1000, 550), (550, 100), (100, 0)):
                session["buy_attempt"] = "R4装填芯片箱"  # 每轮由购买识别填入
                helper(engine, None, before, after)
        self.assertEqual(engine.scans, 3)  # 每次购买后用当前帧重读一次货架
        self.assertEqual(session["all_purchases"], 3)
        self.assertEqual(session["all_counts"]["R4装填芯片箱"], 3)
        self.assertEqual(session["pending"], ["R5装填芯片箱"])
        self.assertIsNone(session["all_target"])
        purchase_lines = [
            text for text in capture.messages if text.startswith("购买所有本商品：第")
        ]
        self.assertEqual(
            purchase_lines,
            [
                "购买所有本商品：第1次 R4装填芯片箱（余额 1000→550）",
                "购买所有本商品：第2次 R4装填芯片箱（余额 550→100）",
                "购买所有本商品：第3次 R4装填芯片箱（余额 100→0）",
            ],
        )
        self.assertTrue(capture.messages[-1].startswith("购买所有本商品：R4装填芯片箱 停止继续购买"))
        self.assertIn("已售罄", capture.messages[-1])

    def test_two_progressless_rounds_stop_the_loop_in_the_wiring(self):
        helper = self._require("_repeat_purchase_after_balance")
        record = item("R4装填芯片箱", "second", 700, 100, offset=260, price=4500)
        engine = _ScriptedShelfEngine([[record], [record]])
        session = self._session()
        with captured_logs() as capture:
            for _ in range(2):
                session["buy_attempt"] = "R4装填芯片箱"
                helper(engine, None, 1000, 1000)
        self.assertEqual(session["all_purchases"], 0)
        self.assertEqual(session["pending"], ["R5装填芯片箱"])
        self.assertFalse(session.get("all_limited", False))
        self.assertIn("连续2次余额未变", capture.messages[-1])

    def test_missing_item_on_shelf_stops_and_keeps_a_frame(self):
        helper = self._require("_repeat_purchase_after_balance")
        other = item("R5装填芯片箱", "second", 900, 100, offset=260, price=4500)
        engine = _ScriptedShelfEngine([[other]])  # 货架能读，但这件不在上面了
        saved = []
        original = _lt._save_frame
        _lt._save_frame = lambda image, tag: saved.append(tag) or "all_rebuy_missing.png"
        session = self._session()
        try:
            with captured_logs() as capture:
                session["buy_attempt"] = "R4装填芯片箱"
                helper(engine, None, 1000, 550)
        finally:
            _lt._save_frame = original
        self.assertEqual(saved, ["all_rebuy_missing"])
        self.assertEqual(session["pending"], ["R5装填芯片箱"])
        self.assertIn("找不到", capture.messages[-1])

    def test_non_all_item_does_not_touch_the_shelf(self):
        helper = self._require("_repeat_purchase_after_balance")
        engine = _ScriptedShelfEngine([[]])
        session = self._session(
            settings=settings_with(),
            whitelist=["亚金电池"],
            stage="first",
            pending=["亚金电池"],
            first_pending=["亚金电池"],
            second_pending=[],
        )
        with captured_logs() as capture:
            session["buy_attempt"] = "亚金电池"
            helper(engine, None, 1000, 900)
        self.assertEqual(engine.scans, 0)  # 其它策略不重读货架
        self.assertEqual(session["pending"], ["亚金电池"])  # 也不动队列
        self.assertNotIn("all_target", session)
        self.assertEqual(capture.messages, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
