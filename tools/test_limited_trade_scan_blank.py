# -*- coding: utf-8 -*-
"""P-211 限时贸易「货架可读但白名单无货」被误判成识别异常的离线回归（新文件）。

背景（实机 2026-11-26 06:06，1280x720，0 花费）：
- 货架清清楚楚摆着 R5致命芯片箱 120000 / 武装技能训练II x2 30000 / R4神速芯片箱 20000 /
  R4神威芯片箱 20000 / 荧晶精华瓶 75000 / R5灵巧芯片箱 120000 / R4光幕芯片箱 18000(-10%) /
  R4震愕芯片箱 18000(-10%)，本轮白名单是 7 个 R4 芯片箱类型（装填/精力/连击/痛击/扩大/重击/特防），
  一个都不在货架上。
- 旧 scan_is_blank(first_all, second_all) 只看 scan_items 的返回值，而 scan_items 只返回
  **白名单命中项** ⇒ 两页都是空清单 ⇒ 判「页面/识别异常」⇒ 留帧 + diag.fail +
  locate_failed=True ⇒ 任务被判失败（日志：「限时贸易所两页整屏 OCR 均未识别到任何商品，
  判页面/识别异常转失败出口」）。

期望语义（本次落地）：
① 货架可读、但一件白名单商品都没有 → 不是异常，走「没有可购买商品」正常收尾（0 花费、success）；
② 货架真的不可读（连价格/折扣/售罄角标都没有）→ 保持识别异常 + 留帧 + task_fail
   （P-168 复核 B2 那条兜底不能丢）。

覆盖：
① 有价无白名单 → 不 blank，且走 pipeline 的「无可购完成」（no_items）成功出口；
② 两页真的全空 → blank + diag.fail + 定位失败出口；
③ 只有售罄角标、无白名单 → 不 blank（售罄也是「页面读得到」的证据）；
④ 只有星币 HUD 数字（右上角）→ 仍然 blank（HUD 不随货架消失，不能当证据）；
⑤ 端到端：film/0008_060647.png 的真实整帧 OCR 切片 + 7 项 R4 芯片箱白名单，
   复算 scan_pages，断言不报识别异常、0 购买、任务 success 路径。

红证：LIMITED_TRADE_MODULE=.tmp/red-scanblank/limited_trade_head.py（= git show
  HEAD:agent/limited_trade.py）跑本文件必须 FAIL —— ①③⑤ 全是「旧实现判 blank」的语义分歧。
绿证：<venv python> -m unittest tools.test_limited_trade_scan_blank -v
"""

from pathlib import Path
import importlib.util
import inspect
import json
import os
import re
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

_MODULE_PATH = Path(
    os.environ.get("LIMITED_TRADE_MODULE") or (ROOT / "agent" / "limited_trade.py")
)
_spec = importlib.util.spec_from_file_location("limited_trade_blank_under_test", _MODULE_PATH)
_lt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lt
_spec.loader.exec_module(_lt)

PIPELINE_PATH = ROOT / "assets" / "resource" / "pipeline" / "base" / "限时贸易.json"

# 旧模块只有两参 scan_is_blank；红证时按它的真实签名调用，让红证失败在语义上而不是
# 在 TypeError 上（否则看不出「哪条语义判反了」）。
_HAS_STATS_PARAM = len(inspect.signature(_lt.scan_is_blank).parameters) >= 3


def _is_blank(first_all, second_all, stats):
    if _HAS_STATS_PARAM:
        return _lt.scan_is_blank(first_all, second_all, stats)
    return _lt.scan_is_blank(first_all, second_all)


_HAS_SHELF_KW = "shelf_marks" in inspect.signature(_lt.describe_scan).parameters


def _describe(first_all, second_all, sold_out, selected_total, shelf_marks=0):
    if _HAS_SHELF_KW:
        return _lt.describe_scan(
            first_all, second_all, sold_out, selected_total, shelf_marks=shelf_marks,
        )
    return _lt.describe_scan(first_all, second_all, sold_out, selected_total)


def _shelf_marks(stats):
    helper = getattr(_lt, "shelf_readable_marks", None)
    if helper is None:  # 旧模块没有这个 helper：退化成旧口径（0 条证据）
        return 0
    return helper(stats)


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


class _Engine(_lt.LimitedTradeEngine):
    """把货架 OCR 换成一份固定切片；shot/swipe/sleep 全打桩，不碰真控制器。"""

    def __init__(self, hits):
        super().__init__()
        self.hits = list(hits)

    def recognize(self, context, image):
        return _Detail(self.hits)

    def shot(self, context):
        return IMAGE

    def swipe(self, context, rect, note=""):
        return None

    def sleep(self, context, seconds):
        return None


def _argv(params):
    return SimpleNamespace(
        custom_action_param=params, custom_recognition_param=params, image=IMAGE,
    )


# 2026-11-26 06:06:47 实机帧 .tmp/verify-1126/cases/limited-ONE/20261126-060616/film/
# 0008_060647.png 的整帧 OCR（1280 基准，53 行原样；含导航栏/侧栏噪声，不做清洗）。
SHELF_OCR_0008 = [
    ('推荐', (90, 124, 44, 25)),
    ('礼包', (90, 356, 44, 22)),
    ('时装商店', (92, 432, 78, 23)),
    ('图册交易所', (92, 509, 97, 23)),
    ('充值', (93, 203, 40, 22)),
    ('万物贸易所', (93, 663, 93, 22)),
    ('限时贸易所', (96, 586, 92, 22)),
    ('卡蒂雅推荐', (97, 279, 91, 22)),
    ('NEW', (176, 340, 37, 17)),
    ('1', (249, 281, 28, 15)),
    ('4000', (249, 342, 45, 20)),
    ('芯片箱', (250, 299, 60, 23)),
    ('0000', (250, 581, 48, 19)),
    ('11', (252, 521, 24, 11)),
    ('芯片箱', (252, 538, 56, 20)),
    ('刷新剩余时间：05：53:14', (257, 669, 228, 23)),
    ('一', (290, 97, 24, 18)),
    ('限时贸易所', (312, 96, 109, 24)),
    ('R5致命芯片箱', (405, 299, 120, 22)),
    ('120000', (416, 340, 97, 22)),
    ('荧晶精华瓶', (418, 537, 94, 22)),
    ('一', (424, 582, 21, 17)),
    ('剩余1', (428, 279, 66, 18)),
    ('剩余1', (433, 517, 68, 19)),
    ('75000', (442, 581, 68, 21)),
    ('DAT', (598, 406, 12, 5)),
    ('武装技能训练I1x2', (605, 299, 152, 22)),
    ('R5灵巧芯片箱', (622, 537, 119, 22)),
    ('30000', (637, 341, 88, 22)),
    ('剩余1', (648, 277, 64, 20)),
    ('剩余|1', (649, 517, 63, 19)),
    ('A', (650, 488, 24, 10)),
    ('120000', (658, 579, 72, 23)),
    ('1 -10%', (804, 390, 84, 22)),
    ('R4神速芯片箱', (837, 299, 120, 22)),
    ('R4光幕芯片箱', (837, 537, 119, 22)),
    ('←', (853, 342, 33, 20)),
    ('一', (858, 582, 22, 17)),
    ('剩余1', (860, 514, 68, 23)),
    ('剩余1', (866, 279, 59, 18)),
    ('18000', (878, 581, 62, 19)),
    ('20000', (881, 342, 59, 20)),
    ('-10%', (1018, 387, 87, 25)),
    ('器', (1029, 162, 20, 14)),
    ('R4神威芯片箱', (1053, 299, 120, 22)),
    ('R4震慢芯片箱', (1053, 537, 120, 22)),
    ('20000', (1068, 341, 89, 24)),
    ('心', (1076, 583, 22, 15)),
    ('剩余1', (1077, 517, 67, 19)),
    ('剩余|1', (1078, 279, 63, 18)),
    ('业', (1086, 488, 10, 7)),
    ('18000', (1097, 581, 59, 19)),
    ('379957', (1174, 35, 68, 21)),
]

# 本轮实机设置：只开芯片箱，类型 7 个，稀有度只勾 R4（agent.log 那行白名单 7 项）。
CHOICES = ["R4%s芯片箱" % t for t in ("装填", "精力", "连击", "痛击", "扩大", "重击", "特防")]

# 简化切片：两件有货、有价，但都不是白名单（R5 / 素材）。
PRICED_SHELF = [
    ("R5致命芯片箱", (405, 299, 120, 22)),
    ("120000", (416, 340, 97, 22)),
    ("荧晶精华瓶", (418, 537, 94, 22)),
    ("75000", (442, 581, 68, 21)),
]

# 只有售罄角标（P-209 实机帧里的写法「售馨」也要认）。
SOLD_OUT_SHELF = [
    ("售馨", (978, 336, 54, 31)),
    ("X已售馨", (906, 162, 92, 23)),
]

# 只有右上角星币 HUD：它不随货架一起消失，不能算「货架可读」。
COIN_ONLY_SHELF = [("379957", (1174, 35, 68, 21))]


def _new_stats():
    return {
        "missing_rarity": 0,
        "price_marks": 0,
        "discount_marks": 0,
        "sold_out_marks": 0,
    }


def _scan_both(hits, choices=None, stats=None):
    engine = _Engine(hits)
    stats = stats if stats is not None else _new_stats()
    choices = CHOICES if choices is None else choices
    first = engine.scan_items(None, IMAGE, choices, "first", 0, stats)
    second = engine.scan_items(
        None, IMAGE, choices, "second",
        _lt.STORE_SWIPE_LEFT[0] - _lt.STORE_SWIPE_LEFT[2], stats,
    )
    return first, second, stats, engine


class BlankDecisionTest(unittest.TestCase):
    """scan_is_blank：零白名单商品 ≠ 页面异常。"""

    def test_priced_shelf_without_whitelist_items_is_not_blank(self):
        first, second, stats, _engine = _scan_both(PRICED_SHELF)
        self.assertEqual((first, second), ([], []))
        self.assertGreater(stats.get("price_marks", 0), 0)
        self.assertFalse(
            _is_blank(first, second, stats),
            "货架读到价格角标就不是识别异常（P-211）",
        )

    def test_two_truly_empty_pages_are_blank(self):
        first, second, stats, _engine = _scan_both([])
        self.assertEqual((first, second), ([], []))
        self.assertEqual(_shelf_marks(stats), 0)
        self.assertTrue(
            _is_blank(first, second, stats),
            "两页一个字都没读到才是页面/识别异常（P-168 复核 B2 兜底）",
        )

    def test_sold_out_markers_alone_are_not_blank(self):
        first, second, stats, _engine = _scan_both(SOLD_OUT_SHELF)
        self.assertEqual((first, second), ([], []))
        self.assertGreater(stats.get("sold_out_marks", 0), 0)
        self.assertFalse(
            _is_blank(first, second, stats),
            "只剩售罄是正常无购，不是整屏读不到",
        )

    def test_coin_hud_alone_is_still_blank(self):
        first, second, stats, _engine = _scan_both(COIN_ONLY_SHELF)
        self.assertEqual((first, second), ([], []))
        self.assertEqual(
            stats.get("price_marks", 0), 0,
            "星币 HUD 在 COIN_BALANCE_ROI 里，不能算货架价格角标",
        )
        self.assertTrue(
            _is_blank(first, second, stats),
            "HUD 读得到不代表货架读得到，否则 P-168 B2 的兜底会被悄悄弄丢",
        )

    def test_whitelist_item_on_shelf_is_never_blank(self):
        first, second, stats, _engine = _scan_both([("R4装填芯片箱", (297, 299, 119, 22))])
        self.assertEqual([item["name"] for item in first], ["R4装填芯片箱"])
        self.assertFalse(_is_blank(first, second, stats))


class DescribeScanWordingTest(unittest.TestCase):
    """三种情形必须能读出区别：整屏读不到 / 有货但无白名单 / 有白名单货但没选中。"""

    def test_readable_shelf_without_whitelist_says_not_buying(self):
        reason = _describe([], [], [], 0, shelf_marks=28)["reason"]
        self.assertIn("都不是白名单商品", reason)
        self.assertIn("不购买", reason)
        self.assertNotIn("识别不到", reason)

    def test_blank_shelf_wording_unchanged(self):
        reason = _describe([], [], [], 0, shelf_marks=0)["reason"]
        self.assertIn("没有识别到可用商品", reason)

    def test_whitelist_goods_but_unpriced_wording_unchanged(self):
        live = [{"name": "R4神威芯片箱", "price": None, "sold_out": False}]
        reason = _describe(live, [], [], 0, shelf_marks=5)["reason"]
        self.assertIn("价格全读不到", reason)

    def test_sold_out_wording_still_wins(self):
        reason = _describe([], [], ["R4特防芯片箱"], 0, shelf_marks=3)["reason"]
        self.assertIn("均已售罄", reason)


DISPATCH_NODE = "限时贸易_购买分派"


def _pipeline():
    return json.loads(PIPELINE_PATH.read_text(encoding="utf-8-sig"))


def _dispatch_plan():
    """读 pipeline 里 购买分派 的真实顺序（带去重/去 [JumpBack] 前缀）。"""
    plan = []
    for node in _pipeline()[DISPATCH_NODE]["next"]:
        name = re.sub(r"^\[[^\]]*\]", "", str(node))
        entry = _pipeline().get(name) or {}
        expected = (entry.get("custom_recognition_param") or {}).get("expected")
        action = (entry.get("custom_action_param") or {}).get("operation")
        plan.append((name, expected, action))
    return plan


def _reset_session(whitelist=None):
    """按 setup 分支的键重建 _SESSION（不读 config/，保证离线可重复）。"""
    _lt._SESSION.clear()
    _lt._SESSION.update({
        "initialized": True,
        "whitelist": list(CHOICES if whitelist is None else whitelist),
        "settings": dict(_lt.DEFAULT_SETTINGS),
        "stage": "navigate",
        "first": [],
        "second": [],
        "first_pending": [],
        "second_pending": [],
        "pending": [],
        "attempted": [],
        "current_item": None,
        "chip_rewards": [],
        "sold_out": [],
        "saw_sold_out": False,
        "selected_total": 0,
        "ocr_misses": 0,
        "coin_confirmed": False,
        "prices": {},
        "missing_rarity": 0,
        "skipped": [],
        "skipped_names": [],
    })


class _Runner:
    """跑一次 scan_pages，并按 pipeline 的 购买分派 顺序模拟命中哪个出口。"""

    def __init__(self, hits):
        self.hits = list(hits)
        self.saved_frames = []
        self.diag_fails = []
        self.diag_notes = []
        self.session = None
        self.ok = None
        self.dispatch = []

    def __enter__(self):
        _reset_session()
        self._patches = [
            mock.patch.object(_lt, "LimitedTradeEngine", lambda: _Engine(self.hits)),
            mock.patch.object(_lt, "_save_frame", self._save_frame),
            mock.patch.object(_lt.diag, "fail", self._diag_fail),
            mock.patch.object(_lt.diag, "notify", self._diag_notify),
        ]
        for patch in self._patches:
            patch.start()
        return self

    def __exit__(self, *exc):
        for patch in reversed(self._patches):
            patch.stop()
        return False

    def _save_frame(self, image, tag):
        self.saved_frames.append(tag)
        return Path("needframes") / ("limited_trade_%s.png" % tag)

    def _diag_fail(self, cond, **kwargs):
        self.diag_fails.append((cond, kwargs))

    def _diag_notify(self, message, level="info"):
        self.diag_notes.append((level, message))

    def scan_pages(self):
        action = _lt.LimitedTradeSetupAction()
        self.ok = action.run(None, _argv({"operation": "scan_pages"}))
        self.session = dict(_lt._SESSION)
        return self

    def walk_dispatch(self, limit=6):
        """按 购买分派 的 next 顺序走：命中识别条件就停/执行动作，返回节点序列。"""
        recognition = _lt.LimitedTradeRecognition()
        action = _lt.LimitedTradeSetupAction()
        plan = _dispatch_plan()
        for _round in range(limit):
            for name, expected, operation in plan:
                if expected not in {"locate_failed", "no_items", "done", "return_first"}:
                    continue
                entry = _pipeline().get(name) or {}
                hit = recognition.analyze(
                    None, _argv(entry.get("custom_recognition_param") or {}),
                )
                if not hit:
                    continue
                self.dispatch.append(name)
                if expected == "return_first":
                    action.run(None, _argv({"operation": operation or "return_first"}))
                    break  # 回第一页后重新从派发头部走
                self.session = dict(_lt._SESSION)
                return self
            else:
                self.dispatch.append("<no-hit>")
                return self
        self.dispatch.append("<loop>")
        return self


class ScanPagesEndToEndTest(unittest.TestCase):
    """真实帧复算 + pipeline 真实派发顺序：0 购买必须是 success，不是识别异常。"""

    def test_0008_frame_is_no_purchase_not_an_anomaly(self):
        with _Runner(SHELF_OCR_0008) as runner:
            runner.scan_pages()
            runner.walk_dispatch()
        session = runner.session

        # 不允许走识别异常出口
        self.assertEqual(runner.diag_fails, [], "货架读得到就不许 diag.fail")
        self.assertNotIn("trade_scan_blank", runner.saved_frames)
        self.assertFalse(session.get("locate_failed"))

        # 0 购买、有证词、有留帧
        self.assertEqual(session.get("selected_total"), 0)
        self.assertEqual(runner.saved_frames, ["trade_no_candidates"])
        warnings = [msg for level, msg in runner.diag_notes if level == "warn"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("都不是白名单商品", warnings[0])
        self.assertEqual(session.get("sold_out"), [])
        self.assertFalse(session.get("saw_sold_out"))

        # 走「无可购完成」（no_items）这条 success 出口
        self.assertEqual(runner.dispatch, ["限时贸易_返回第一页", "限时贸易所购买_无可购完成"])

    def test_0008_frame_evidence_counts(self):
        _first, _second, stats, _engine = _scan_both(SHELF_OCR_0008)
        self.assertEqual(stats.get("price_marks"), 24)   # 每页 12 条数字价格条
        self.assertEqual(stats.get("discount_marks"), 4)  # 每页 2 条 -10%
        self.assertEqual(stats.get("sold_out_marks"), 0)  # 本帧没有售罄角标
        self.assertEqual(_shelf_marks(stats), 28)

    def test_truly_empty_shelf_still_fails_closed(self):
        with _Runner([]) as runner:
            runner.scan_pages()
            runner.walk_dispatch()
        session = runner.session

        self.assertTrue(session.get("locate_failed"))
        self.assertEqual(session.get("stage"), "done")
        self.assertEqual(runner.saved_frames, ["trade_scan_blank"])
        self.assertEqual(len(runner.diag_fails), 1)
        _cond, kwargs = runner.diag_fails[0]
        self.assertFalse(_cond)
        # 只认「两页整屏 OCR」这层语义，不锁死具体措辞：旧口径的
        # 「一个商品都没识别到」也算，证明这条兜底是保留而不是被改掉。
        self.assertIn("两页整屏 OCR", kwargs.get("actual", ""))
        self.assertEqual(kwargs.get("step"), "限时贸易_扫描两页商品")
        errors = [msg for level, msg in runner.diag_notes if level == "err"]
        self.assertEqual(len(errors), 1)
        self.assertIn("识别异常", errors[0])
        self.assertEqual(runner.dispatch, ["限时贸易_商品定位失败"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
