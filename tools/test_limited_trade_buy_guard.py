# -*- coding: utf-8 -*-
"""P-168 限时贸易「买错商品」修复的离线回归（新文件，不动既有测试）。

背景（实机证据 .tmp/verify-1126/cases/）：
- limited-ONE/20261126-012100：01:21:44 计划 R4精力芯片箱 → 01:21:46 弹窗实为
  R5精力芯片箱 108000，买完 607957→499957，随后 01:21:51 「未能打开详情」任务失败。
- limited-FALLBACK/20261126-012439：01:25:11 计划 R4装填芯片箱 → 弹窗 R5装填芯片箱 120000。
共同点：货架最左列被裁成「精力芯片箱」「装填芯片箱」（无 R5 前缀），旧 _canonical_item
反向唯一命中白名单里的 R4 同名箱 ⇒ 物理上的 R5 卡被当成 R4 卡点击购买。

覆盖四件事：
① _canonical_item 稀有度前缀守卫（精确 / 正向 / 反向三分支 + 整屏 scan_items 端到端）
② 购买确认弹窗核对（一致放行 / 名称不一致取消且不点购买 / 售价读不到不猜）
③ LimitedTradeChipRewardFlow._is_detail_open 对 R4/R5 两种详情布局都成立
④ 详情行 ROI 覆盖 4 行技能的实测 OCR 框（含 R4 首行特防的联合带）

红证：把 LIMITED_TRADE_MODULE 指向修复前的副本，同一条用例必须 FAIL ——
  LIMITED_TRADE_MODULE=.tmp/red-buyguard/limited_trade_head.py <venv python> -m unittest tools.test_limited_trade_buy_guard -v
绿证：<venv python> -m unittest tools.test_limited_trade_buy_guard -v
"""

from pathlib import Path
import importlib.util
import json
import logging
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

from viewport import scale_point, scale_roi  # noqa: E402


# 被测模块：默认工作树的 agent/limited_trade.py（绿证）；LIMITED_TRADE_MODULE 指旧副本即红证。
_MODULE_PATH = Path(
    os.environ.get("LIMITED_TRADE_MODULE") or (ROOT / "agent" / "limited_trade.py")
)
_spec = importlib.util.spec_from_file_location("limited_trade_buy_guard_under_test", _MODULE_PATH)
_lt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lt
_spec.loader.exec_module(_lt)

LOG_NAME = "laa.limited_trade"

# case1 01:21:11 实机白名单（7 项，只有 R4）
WHITELIST_R4 = [
    "R4装填芯片箱", "R4精力芯片箱", "R4连击芯片箱", "R4痛击芯片箱",
    "R4扩大芯片箱", "R4重击芯片箱", "R4特防芯片箱",
]


# --------------------------------------------------------------------------- 假设备
class _Image:
    """1280x720 帧：viewport.image_size 走 .shape[:2]。"""

    shape = (720, 1280, 3)


IMAGE = _Image()


class _Chain:
    def __init__(self, value):
        self._value = value

    def wait(self):
        return self

    def get(self):
        return self._value


class _Result:
    def __init__(self, text, box):
        self.text = text
        self.box = box


class _Detail:
    def __init__(self, hits):
        self.hit = True
        self.best_result = None
        self.all_results = [_Result(text, box) for text, box in hits]


class _Controller:
    def __init__(self):
        self.clicks = []
        self.swipes = []

    def post_screencap(self):
        return _Chain(IMAGE)

    def post_click(self, x, y):
        self.clicks.append((int(x), int(y)))
        return _Chain(None)

    def post_swipe(self, x1, y1, x2, y2, duration):
        self.swipes.append((x1, y1, x2, y2, duration))
        return _Chain(None)


class _OcrMap:
    """把 (节点, 参考 ROI) 映射成假 OCR 结果；查找时用运行时缩放后的 ROI 做键。"""

    def __init__(self, entries=(), scale=True):
        self._entries = {}
        for node, roi, hits in entries:
            # scale=True：ROI 是 1920 参考基准（详情弹窗那套，走 scale_roi）；
            # scale=False：ROI 是 1280 画布（确认弹窗那套，框架自己映射，不套 scale_roi）。
            key = tuple(scale_roi(IMAGE, roi) if scale else roi)
            self._entries[(node, key)] = list(hits)

    def lookup(self, node, roi):
        key = (node, tuple(roi) if roi else (0, 0, 0, 0))
        return self._entries.get(key, [])


class _Context:
    def __init__(self, ocr_map=None):
        self.tasker = type("Tasker", (), {"controller": _Controller()})()
        self._ocr_map = ocr_map or _OcrMap()
        self.calls = []

    def run_recognition(self, node, image, pipeline_override=None):
        override = (pipeline_override or {}).get(node, {})
        roi = override.get("roi")
        self.calls.append((node, tuple(roi) if roi else None))
        hits = self._ocr_map.lookup(node, roi)
        if hits is None:
            return None
        return _Detail(hits)


class _Argv:
    def __init__(self, params):
        self.custom_action_param = params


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


def counts(stats):
    return int((stats or {}).get("missing_rarity") or 0)


# --------------------------------------------------------------------------- ① 稀有度守卫
class CanonicalItemRarityGuardTest(unittest.TestCase):
    def test_exact_match_unchanged(self):
        stats = {}
        with _Logs() as logs:
            self.assertEqual(
                _lt._canonical_item("R4精力芯片箱", WHITELIST_R4, stats=stats),
                "R4精力芯片箱",
            )
        self.assertEqual(counts(stats), 0)
        self.assertFalse(logs.any(logging.WARNING))

    def test_forward_containment_still_matches(self):
        """正向包含：OCR 串更长（带「获得…×1」），候选名自身带前缀且确实出现在串里。"""
        stats = {}
        self.assertEqual(
            _lt._canonical_item("获得R4特防芯片箱", WHITELIST_R4, stats=stats),
            "R4特防芯片箱",
        )
        self.assertEqual(counts(stats), 0)

    def test_truncated_without_rarity_is_rejected(self):
        """根因：货架最左列被裁成「精力芯片箱」（无 R5），旧码反向唯一命中 R4精力芯片箱。"""
        stats = {}
        with _Logs() as logs:
            self.assertIsNone(_lt._canonical_item("精力芯片箱", WHITELIST_R4, stats=stats))
        self.assertEqual(counts(stats), 1)
        warnings = logs.at(logging.WARNING)
        self.assertTrue(warnings, "缺少稀有度前缀必须留一条 warning")
        self.assertIn("缺少稀有度前缀", warnings[0])
        self.assertIn("精力芯片箱", warnings[0])

    def test_truncated_with_rarity_still_matches(self):
        """货架截断「R4蓄能芯」仍命中（前缀在，只缺尾巴）。"""
        choices = WHITELIST_R4 + ["R4蓄能芯片箱"]
        stats = {}
        self.assertEqual(_lt._canonical_item("R4蓄能芯", choices, stats=stats), "R4蓄能芯片箱")
        self.assertEqual(counts(stats), 0)

    def test_rarity_mismatch_is_rejected(self):
        """文本带 R5、白名单只有 R4 同技能名：不许串稀有度（只能是 None，不能命中 R4）。"""
        stats = {}
        self.assertIsNone(_lt._canonical_item("R5精力芯片箱", WHITELIST_R4, stats=stats))
        self.assertEqual(counts(stats), 0)
        # R4/R5 都在白名单时按精确匹配各认各的，不许串稀
        choices = WHITELIST_R4 + ["R5精力芯片箱"]
        self.assertEqual(_lt._canonical_item("R5精力芯片箱", choices, stats=stats), "R5精力芯片箱")
        self.assertEqual(_lt._canonical_item("R4精力芯片箱", choices, stats=stats), "R4精力芯片箱")

    def test_ambiguous_truncated_name_stays_unmatched(self):
        choices = WHITELIST_R4 + ["R5精力芯片箱"]
        stats = {}
        self.assertIsNone(_lt._canonical_item("精力芯片箱", choices, stats=stats))
        self.assertEqual(counts(stats), 0)

    def test_scan_items_drops_truncated_card_and_binds_price(self):
        """整屏端到端：被裁卡片不进货架记录，同排带前缀的卡片照常绑定价格。"""
        ocr = _OcrMap([
            ("LimitedTradeProductOCR", [0, 0, 0, 0], [
                ("精力芯片箱", (249, 537, 88, 22)),
                ("R4精力芯片箱", (434, 537, 119, 22)),
                ("108000", (261, 581, 65, 19)),
                ("20000", (449, 579, 89, 23)),
            ]),
        ])
        context = _Context(ocr)
        engine = _lt.LimitedTradeEngine()
        stats = {}
        with _Logs() as logs:
            items = engine.scan_items(context, IMAGE, WHITELIST_R4, "second", 0, stats=stats)
        self.assertEqual([item["name"] for item in items], ["R4精力芯片箱"])
        self.assertEqual(items[0]["price"], 20000)
        self.assertEqual(counts(stats), 1)
        self.assertTrue(any("缺少稀有度前缀" in message for message in logs.at(logging.WARNING)))


class ScanPagesSessionTest(unittest.TestCase):
    """scan_pages 要把「读数不全」和「计划价」落到 _SESSION，确认闸才有依据。"""

    def setUp(self):
        _lt._SESSION.clear()

    def tearDown(self):
        _lt._SESSION.clear()

    def test_scan_pages_records_prices_and_missing_rarity(self):
        ocr = _OcrMap([
            ("LimitedTradeProductOCR", [0, 0, 0, 0], [
                ("精力芯片箱", (249, 537, 88, 22)),
                ("R4精力芯片箱", (434, 537, 119, 22)),
                ("108000", (261, 581, 65, 19)),
                ("20000", (449, 579, 89, 23)),
            ]),
        ])
        settings = dict(_lt.DEFAULT_SETTINGS)
        settings["strategies"] = dict(
            _lt.DEFAULT_SETTINGS["strategies"], chip_boxes=_lt.STRATEGY_ONE
        )
        _lt._SESSION.update({
            "initialized": True,
            "whitelist": list(WHITELIST_R4),
            "settings": settings,
            "stage": "first",
        })
        context = _Context(ocr)
        action = _lt.LimitedTradeSetupAction()
        self.assertTrue(action.run(context, _Argv('{"operation": "scan_pages"}')))
        # 两页各扫一次，同一张被裁卡片在两页都算一处读数不全
        self.assertEqual(_lt._SESSION.get("missing_rarity"), 2)
        self.assertEqual((_lt._SESSION.get("prices") or {}).get("R4精力芯片箱"), 20000)
        self.assertNotIn("精力芯片箱", _lt._SESSION.get("pending") or [])


# --------------------------------------------------------------------------- ② 确认闸
class VerifyConfirmVerdictTest(unittest.TestCase):
    def test_same_name_and_price_passes(self):
        verdict = _lt.verify_purchase_confirm("R4精力芯片箱", 108000, "R4精力芯片箱", 108000)
        self.assertTrue(verdict["ok"], verdict)

    def test_name_mismatch_blocks(self):
        verdict = _lt.verify_purchase_confirm("R4精力芯片箱", 108000, "R5精力芯片箱", 108000)
        self.assertFalse(verdict["ok"])
        self.assertIn("商品名", verdict["reason"])

    def test_unreadable_price_blocks(self):
        verdict = _lt.verify_purchase_confirm("R4精力芯片箱", 108000, "R4精力芯片箱", None)
        self.assertFalse(verdict["ok"])
        self.assertIn("售价", verdict["reason"])

    def test_unknown_planned_price_only_checks_name(self):
        """规划价缺失是常态（货架「@ 20000」不是 price 标记），计划价 None 时只核商品名。"""
        verdict = _lt.verify_purchase_confirm("R4特防芯片箱", None, "R4特防芯片箱", 20000)
        self.assertTrue(verdict["ok"], verdict)

    def test_unreadable_popup_name_blocks(self):
        verdict = _lt.verify_purchase_confirm("R4精力芯片箱", 108000, None, 108000)
        self.assertFalse(verdict["ok"])


class PurchaseConfirmGateActionTest(unittest.TestCase):
    """假 OCR 驱动 operation=verify_purchase_confirm。"""

    def setUp(self):
        _lt._SESSION.clear()
        _lt._SESSION.update({
            "initialized": True,
            "whitelist": list(WHITELIST_R4),
            "stage": "second",
            "second_pending": ["R4精力芯片箱", "R4特防芯片箱"],
            "pending": ["R4特防芯片箱"],
            "attempted": ["R4精力芯片箱"],
            "current_item": "R4精力芯片箱",
            "buy_attempt": "R4精力芯片箱",
            "prices": {"R4精力芯片箱": 108000, "R4特防芯片箱": None},
            "skipped": [],
        })

    def tearDown(self):
        _lt._SESSION.clear()

    def _context(self, popup_name, popup_price, button=True):
        entries = []
        if popup_name is not None:
            entries.append(("LimitedTradeProductOCR", _lt.CONFIRM_NAME_ROI,
                            [(popup_name, (722, 305, 116, 24))]))
        if popup_price is not None:
            entries.append(("LimitedTradeProductOCR", _lt.CONFIRM_PRICE_ROI,
                            [(str(popup_price), (753, 226, 79, 28))]))
        if button:
            entries.append(("LimitedTradeProductOCR", _lt.CONFIRM_BUY_BUTTON_ROI,
                            [("购买", (854, 524, 52, 26))]))
        return _Context(_OcrMap(entries, scale=False))

    def _run(self, context):
        return _lt.LimitedTradeSetupAction().run(
            context, _Argv('{"operation": "verify_purchase_confirm"}')
        )

    def test_matching_popup_allows_purchase_and_clicks_nothing(self):
        context = self._context("R4精力芯片箱", 108000)
        with _Logs() as logs:
            self.assertTrue(self._run(context))
        self.assertEqual(context.tasker.controller.clicks, [])
        self.assertFalse(logs.any(logging.ERROR))
        self.assertEqual(_lt._SESSION.get("skipped"), [])

    def test_name_mismatch_cancels_without_clicking_buy(self):
        """实机 case1 形状：计划 R4精力 108000，弹窗 R5精力 108000。"""
        context = self._context("R5精力芯片箱", 108000)
        with _Logs() as logs:
            self.assertFalse(self._run(context))
        clicks = context.tasker.controller.clicks
        self.assertEqual(clicks, [scale_point((1280, 720), _lt.CONFIRM_CLOSE_POINT)],
                         "只允许点弹窗关闭 X，绝不允许点购买")
        buy_area = list(_lt.CONFIRM_BUY_BUTTON_ROI)  # 1280 画布，与实际点击像素同一空间
        for x, y in clicks:
            inside = (buy_area[0] <= x <= buy_area[0] + buy_area[2]
                      and buy_area[1] <= y <= buy_area[1] + buy_area[3])
            self.assertFalse(inside, "取消时不许点购买按钮")
        errors = logs.at(logging.ERROR)
        self.assertTrue(errors)
        self.assertIn("购买确认弹窗与计划商品不一致", errors[0])
        self.assertIn("R5精力芯片箱", errors[0])
        skipped = _lt._SESSION.get("skipped") or []
        self.assertEqual([entry["name"] for entry in skipped], ["R4精力芯片箱"])
        self.assertIsNone(_lt._SESSION.get("current_item"))
        # 跳过而不是整任务失败：不动失败标记、不清 pending、不进终态
        self.assertFalse(_lt._SESSION.get("locate_failed"))
        self.assertEqual(_lt._SESSION.get("stage"), "second")
        self.assertEqual(_lt._SESSION.get("pending"), ["R4特防芯片箱"])

    def test_repeat_purchase_skip_removes_item_from_pending(self):
        """「购买所有本商品」时被跳过的商品要从待购清单里摘掉，否则会一直重选同一件。"""
        _lt._SESSION["pending"] = ["R4精力芯片箱"]
        _lt._SESSION["second_pending"] = ["R4精力芯片箱", "R4特防芯片箱"]
        _lt._SESSION["all_target"] = "R4精力芯片箱"
        context = self._context("R5精力芯片箱", 108000)
        with _Logs():
            self.assertFalse(self._run(context))
        self.assertNotIn("R4精力芯片箱", _lt._SESSION.get("pending") or [])
        self.assertNotIn("R4精力芯片箱", _lt._SESSION.get("second_pending") or [])
        self.assertEqual(_lt._SESSION.get("second_pending"), ["R4特防芯片箱"])
        self.assertIsNone(_lt._SESSION.get("all_target"))
        self.assertIn("R4精力芯片箱", _lt._SESSION.get("skipped_names") or [])

    def test_unreadable_price_cancels(self):
        context = self._context("R4精力芯片箱", None)
        with _Logs() as logs:
            self.assertFalse(self._run(context))
        self.assertEqual(context.tasker.controller.clicks,
                         [scale_point((1280, 720), _lt.CONFIRM_CLOSE_POINT)])
        self.assertTrue(logs.any(logging.ERROR))
        self.assertEqual(len(_lt._SESSION.get("skipped") or []), 1)

    def test_unknown_planned_price_only_checks_name(self):
        _lt._SESSION["current_item"] = "R4特防芯片箱"
        _lt._SESSION["buy_attempt"] = "R4特防芯片箱"
        context = self._context("R4特防芯片箱", 20000)
        with _Logs() as logs:
            self.assertTrue(self._run(context))
        self.assertEqual(context.tasker.controller.clicks, [])
        self.assertFalse(logs.any(logging.ERROR))


class PurchaseConfirmPipelineWiringTest(unittest.TestCase):
    def _pipeline(self):
        path = ROOT / "assets" / "resource" / "pipeline" / "base" / "限时贸易.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_popup_check_sits_between_card_click_and_buy(self):
        data = self._pipeline()
        self.assertEqual(data["Buy_something"]["next"], "限时贸易_购买确认核对")
        node = data["限时贸易_购买确认核对"]
        self.assertEqual(node["action"], "Custom")
        self.assertEqual(node["custom_action"], "limited_trade_setup")
        self.assertEqual(node["custom_action_param"]["operation"], "verify_purchase_confirm")
        self.assertIn("Buyit", node["next"])
        self.assertIn("限时贸易_购买确认取消", node["on_error"])
        self.assertEqual(data["限时贸易_购买确认取消"]["next"], "限时贸易_购买分派")
        # Buyit 自身的 ^购买$ 闸保持不变（兜底仍在）
        self.assertEqual(data["Buyit"]["expected"], ["^购买$"])


# --------------------------------------------------------------------------- ③ 详情打开判据
R5_TITLE = ("R5精力输入芯片", (582, 146, 135, 27))   # 0017_012148.png：y146-173，旧标题带下沿之外
R5_ROW0 = ("精力", (533, 266, 43, 26))
R4_TITLE = ("R4特防存储芯片", (584, 123, 134, 22))   # 0012_012137.png：y123-145，旧标题带之内
R4_ROW0 = ("特防", (534, 239, 43, 27))


class DetailOpenTest(unittest.TestCase):
    def setUp(self):
        self.flow = _lt.LimitedTradeChipRewardFlow()

    def _context(self, title, row0):
        entries = [
            ("ChipPageText", self.flow.detail_title_roi, [title] if title else []),
            ("ChipSkillName", self.flow.detail_name_rois[0], [row0] if row0 else []),
        ]
        return _Context(_OcrMap(entries))

    def test_r5_layout_is_open(self):
        self.assertTrue(self.flow._is_detail_open(self._context(R5_TITLE, R5_ROW0), IMAGE))

    def test_r4_layout_is_open(self):
        self.assertTrue(self.flow._is_detail_open(self._context(R4_TITLE, R4_ROW0), IMAGE))

    def test_obtain_item_page_is_not_detail(self):
        """0013_012139.png 只有「获得物品」，不是详情页。"""
        entries = [("ChipPageText", self.flow.detail_title_roi, [("获得物品", (533, 169, 203, 58))])]
        self.assertFalse(self.flow._is_detail_open(_Context(_OcrMap(entries)), IMAGE))

    def test_title_without_skill_row_is_not_detail(self):
        self.assertFalse(self.flow._is_detail_open(self._context(R5_TITLE, None), IMAGE))

    def test_shared_constants_untouched(self):
        import chip_filter_flow
        from daily_chip_rewards import DailyChipRewardFlow

        self.assertEqual([list(roi) for roi in chip_filter_flow.DETAIL_NAME_ROIS[0:1]],
                         [[790, 308, 225, 56]])
        self.assertEqual(list(DailyChipRewardFlow.detail_name_rois[0]), [790, 370, 225, 56])
        self.assertNotEqual(list(self.flow.detail_name_rois[0]),
                            list(DailyChipRewardFlow.detail_name_rois[0]))


# --------------------------------------------------------------------------- ④ 行 ROI 实测覆盖
# 1280x720 实测 OCR 框（左上角 x, y, w, h）
R5_MEASURED_NAMES = [(533, 266, 43, 26), (533, 316, 43, 26), (534, 366, 42, 25), (534, 416, 43, 26)]
R5_MEASURED_LEVELS = [(705, 267, 89, 24), (705, 317, 91, 24), (705, 367, 89, 24), (702, 415, 94, 28)]
R4_MEASURED_FIRST = (534, 239, 43, 27)


def contains(outer, box, tolerance=1):
    left, top = outer[0], outer[1]
    right, bottom = left + outer[2], top + outer[3]
    x, y, w, h = box
    return (left - tolerance <= x and top - tolerance <= y
            and x + w <= right + tolerance and y + h <= bottom + tolerance)


class DetailRowRoiTest(unittest.TestCase):
    def setUp(self):
        self.flow = _lt.LimitedTradeChipRewardFlow()

    def test_four_name_rows_cover_measured_boxes(self):
        self.assertEqual(len(self.flow.detail_name_rois), 4)
        for index, box in enumerate(R5_MEASURED_NAMES):
            roi1280 = scale_roi(IMAGE, self.flow.detail_name_rois[index])
            self.assertTrue(contains(roi1280, box),
                            "第%d行技能名 ROI %s 未覆盖实测框 %s" % (index, roi1280, box))

    def test_four_level_rows_cover_measured_boxes(self):
        self.assertEqual(len(self.flow.detail_level_rois), 4)
        for index, box in enumerate(R5_MEASURED_LEVELS):
            roi1280 = scale_roi(IMAGE, self.flow.detail_level_rois[index])
            self.assertTrue(contains(roi1280, box),
                            "第%d行等级 ROI %s 未覆盖实测框 %s" % (index, roi1280, box))

    def test_first_row_band_also_covers_r4_first_skill(self):
        """R4 详情首行是「特防」且比 R5 首行高 27px，首行 ROI 必须是联合带。"""
        roi1280 = scale_roi(IMAGE, self.flow.detail_name_rois[0])
        self.assertTrue(contains(roi1280, R4_MEASURED_FIRST), roi1280)
        self.assertTrue(contains(roi1280, R5_MEASURED_NAMES[0]), roi1280)

    def test_rows_do_not_overlap_neighbour_rows(self):
        """行 ROI 不许跨到下一行，否则配对会错行（行距 50px@1280）。"""
        rois = [scale_roi(IMAGE, roi) for roi in self.flow.detail_name_rois]
        for index in range(1, len(rois)):
            previous_bottom = rois[index - 1][1] + rois[index - 1][3]
            self.assertLessEqual(previous_bottom, rois[index][1])

    def test_lock_offset_lands_on_reward_lock_toggle(self):
        """首行技能名 1280 y=266 → 参考 399，减 154 ≈ 245，落在锁键 y 区间 [220,255]。"""
        first_name_y = R5_MEASURED_NAMES[0][1] * 1080 / 720
        point_y = max(self.flow.detail_lock_y_min,
                      min(self.flow.detail_lock_y_max, first_name_y - self.flow.detail_lock_y_offset))
        self.assertGreaterEqual(point_y, 220)
        self.assertLessEqual(point_y, 255)


class DescribeScanMissingRarityTest(unittest.TestCase):
    def test_missing_rarity_shows_in_reason_without_breaking_text(self):
        live = [{"name": "R4灵巧芯片箱", "price": 20000}]
        report = _lt.describe_scan(live, [], [], 0, missing_rarity=2)
        self.assertEqual(report.get("missing_rarity"), 2)
        self.assertIn("读数不全", report["reason"])
        self.assertIn("识别到 1 件商品", report["reason"])

    def test_zero_missing_rarity_keeps_old_text(self):
        live = [{"name": "R4灵巧芯片箱", "price": 20000}]
        report = _lt.describe_scan(live, [], [], 0)
        self.assertNotIn("读数不全", report["reason"])


if __name__ == "__main__":
    unittest.main()
