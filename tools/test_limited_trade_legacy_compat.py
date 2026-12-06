# -*- coding: utf-8 -*-
"""P-224 回归：限时贸易「旧实例策略兼容」开关（存量实例的旧默认值要不要按新版默认解释）。

背景：存量实例 dist/B/config/instances/default.json 里存的是旧默认 index
（素材=2 兜底、芯片箱=0 全买、技能书=3 只买特价、模块=2 兜底）。实例存的是 index，
不会跟着 interface.json 的 default_case 变，所以新增界面开关
「限时贸易_旧实例策略兼容」决定这两类旧默认值照旧执行还是迁到「仅购买一个本商品」。
技能书与模块不受影响；用户在界面里显式选过的别的策略（如只买特价）不会被改写。

覆盖：
① 选项缺失 → 按迁移（素材 2→仅购买一个、芯片箱 0→仅购买一个）
② 选项显式「迁移到新版默认」→ 同上，且每个改写项各一条 log.info
③ 选项显式「沿用旧版默认」→ 素材仍兜底、芯片箱仍全买，一条说明日志
④ 选项用 index 形式（0=迁移 / 1=沿用）
⑤ 存量素材=只买特价(3) → 迁移模式下不被改写，且无该类的迁移日志
⑥ 存量芯片箱=仅购买一个(1) → 迁移模式下保持 1，且无该类的迁移日志
⑦ 技能书(3)、模块(2) 在任何模式下都不变
⑧ 实例里没有这个 task / 文件坏 → 不抛异常，回落 DEFAULT_SETTINGS
⑨ 策略用 selected_case 字符串（不是 index）也能生效
⑩ interface.json 侧：选项名/label/default_case/cases 顺序/task option 登记

红证（改动前）：新常量还不存在 ⇒ 依赖它的用例 AttributeError，其余行为断言 FAIL。
绿证：<dist/B/python/python.exe> -m unittest tools.test_limited_trade_legacy_compat -v
"""

from pathlib import Path
import contextlib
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
_spec = importlib.util.spec_from_file_location("limited_trade_legacy_under_test", _MODULE_PATH)
_lt = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _lt
_spec.loader.exec_module(_lt)

INTERFACE = ROOT / "assets" / "interface.json"
LOG_NAME = "laa.limited_trade"
TASK_NAME = "商店购买_限时贸易所购买"
TASK_ENTRY = "限时贸易所购买"

STRATEGY_OPTIONS = {
    "materials": "限时贸易_素材购买策略",
    "training": "限时贸易_技能书购买策略",
    "modules": "限时贸易_模块购买策略",
    "chip_boxes": "限时贸易_芯片箱购买策略",
}
SWITCH_OPTIONS = {
    "materials": "限时贸易_购买素材",
    "training": "限时贸易_购买武装技能训练",
    "modules": "限时贸易_购买模块",
    "chip_boxes": "限时贸易_购买芯片箱",
}
LEGACY_INSTANCE_STRATEGIES = {
    "materials": 2,     # 当没有其他满足要求商品时购买本商品（旧默认）
    "training": 3,      # 只购买特价商品（用户定的，不许动）
    "modules": 2,       # 当没有其他满足要求商品时购买本商品（不许动）
    "chip_boxes": 0,    # 购买所有本商品（旧默认）
}
_MISSING = object()


@contextlib.contextmanager
def capture_logs():
    """收集 laa.limited_trade 的 INFO 日志（不用 assertLogs，避免「一条都没有」时误报）。"""
    logger = logging.getLogger(LOG_NAME)
    records = []

    class _Handler(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = _Handler(level=logging.DEBUG)
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)


def _strategy_entry(category, value):
    entry = {"name": STRATEGY_OPTIONS[category]}
    if isinstance(value, str):
        entry["selected_case"] = value
    else:
        entry["index"] = value
    return entry


def build_instance(strategies=None, compat=_MISSING, include_task=True, nested=True):
    """造一份最小实例 JSON（结构对齐 MAA 实例：策略挂在开关的 sub_options 下）。"""
    table = dict(LEGACY_INSTANCE_STRATEGIES)
    table.update(strategies or {})
    options = []
    for category in ("materials", "training", "modules", "chip_boxes"):
        strategy = _strategy_entry(category, table[category])
        if nested:
            options.append(
                {
                    "name": SWITCH_OPTIONS[category],
                    "index": 0,  # cases = (Yes, No) ⇒ index 0 = 打开
                    "sub_options": [strategy],
                }
            )
        else:
            options.append(strategy)
    if compat is not _MISSING:
        options.append(compat if isinstance(compat, dict) else {"name": compat})
    doc = {
        "InstanceName": "P224 测试实例",
        "TaskItems": (
            [{"name": TASK_NAME, "entry": TASK_ENTRY, "option": options}]
            if include_task else []
        ),
    }
    return doc


class LegacyCompatTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="p224_legacy_")
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = Path(self._tmp.name)

    def write_instance(self, payload, name="default.json"):
        path = self.tmpdir / name
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def load(self, payload):
        with capture_logs() as records:
            settings = _lt.load_settings(str(self.write_instance(payload)))
        return settings, [record.getMessage() for record in records]

    def compat_option(self, case_name):
        return {"name": _lt.STRATEGY_COMPAT_OPTION, "selected_case": case_name}

    def compat_option_index(self, index):
        return {"name": _lt.STRATEGY_COMPAT_OPTION, "index": index}


class MigrateByDefaultTest(LegacyCompatTestBase):
    """① 选项缺失 = 按迁移（延续 2026-11-26 拍板）。"""

    def test_missing_option_migrates_legacy_defaults(self):
        settings, messages = self.load(build_instance())
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_ONE)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ONE)
        self.assertTrue(
            any("materials" in m and "迁移到新版默认" in m for m in messages),
            messages,
        )
        self.assertTrue(
            any("chip_boxes" in m and "迁移到新版默认" in m for m in messages),
            messages,
        )

    def test_explicit_migrate_case(self):
        payload = build_instance(compat=self.compat_option(_lt.STRATEGY_COMPAT_MIGRATE))
        settings, messages = self.load(payload)
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_ONE)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ONE)
        migration = [m for m in messages if "旧实例策略兼容" in m]
        self.assertEqual(len(migration), 2, messages)
        self.assertTrue(any(m.startswith("限时贸易旧实例策略兼容：materials ") for m in migration))
        self.assertTrue(any("→ 仅购买一个本商品" in m for m in migration))

    def test_compat_index_zero_means_migrate(self):
        payload = build_instance(compat=self.compat_option_index(0))
        settings, _ = self.load(payload)
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_ONE)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ONE)


class LegacyModeTest(LegacyCompatTestBase):
    """② 显式「沿用旧版默认」= 原样执行。"""

    def test_explicit_legacy_case_keeps_index_values(self):
        payload = build_instance(compat=self.compat_option(_lt.STRATEGY_COMPAT_LEGACY))
        settings, messages = self.load(payload)
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_FALLBACK)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ALL)
        self.assertTrue(any("按实例存的原样执行" in m for m in messages), messages)
        self.assertFalse(any("→ 仅购买一个本商品" in m for m in messages), messages)

    def test_compat_index_one_means_legacy(self):
        payload = build_instance(compat=self.compat_option_index(1))
        settings, _ = self.load(payload)
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_FALLBACK)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ALL)


class ExplicitChoicesUntouchedTest(LegacyCompatTestBase):
    """③ 只改写「值等于旧默认」的项，用户显式选过的不动。"""

    def test_discount_materials_not_rewritten(self):
        payload = build_instance(
            strategies={"materials": 3},
            compat=self.compat_option(_lt.STRATEGY_COMPAT_MIGRATE),
        )
        settings, messages = self.load(payload)
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_DISCOUNT)
        self.assertFalse(any(m.startswith("限时贸易旧实例策略兼容：materials ") for m in messages))
        # 芯片箱仍是旧默认 ⇒ 只有它被迁移
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ONE)

    def test_one_chip_boxes_not_rewritten_and_no_log(self):
        payload = build_instance(
            strategies={"chip_boxes": 1},
            compat=self.compat_option(_lt.STRATEGY_COMPAT_MIGRATE),
        )
        settings, messages = self.load(payload)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ONE)
        self.assertFalse(any(m.startswith("限时贸易旧实例策略兼容：chip_boxes ") for m in messages))

    def test_training_and_modules_untouched_in_both_modes(self):
        for compat in (
            self.compat_option(_lt.STRATEGY_COMPAT_MIGRATE),
            self.compat_option(_lt.STRATEGY_COMPAT_LEGACY),
            _MISSING,
        ):
            payload = build_instance(compat=compat)
            settings, _ = self.load(payload)
            self.assertEqual(settings["strategies"]["training"], _lt.STRATEGY_DISCOUNT)
            self.assertEqual(settings["strategies"]["modules"], _lt.STRATEGY_FALLBACK)


class FallbackTest(LegacyCompatTestBase):
    """④ 读不到就回落 DEFAULT_SETTINGS（既有 except 分支），不抛异常。"""

    def test_missing_task_falls_back_to_defaults(self):
        with capture_logs() as records:
            settings = _lt.load_settings(str(self.write_instance(build_instance(include_task=False))))
        self.assertEqual(settings["strategies"], dict(_lt.DEFAULT_SETTINGS["strategies"]))
        self.assertTrue(any("使用安全默认值" in r.getMessage() for r in records))

    def test_broken_json_falls_back_to_defaults(self):
        with capture_logs() as records:
            settings = _lt.load_settings(str(self.write_instance("{not json")))
        self.assertEqual(settings["strategies"], dict(_lt.DEFAULT_SETTINGS["strategies"]))
        self.assertTrue(any("使用安全默认值" in r.getMessage() for r in records))

    def test_missing_file_falls_back_to_defaults(self):
        settings = _lt.load_settings(str(self.tmpdir / "nope.json"))
        self.assertEqual(settings["strategies"], dict(_lt.DEFAULT_SETTINGS["strategies"]))


class StringFormTest(LegacyCompatTestBase):
    """⑤ selected_case 字符串（不是 index）也生效。"""

    def test_strategy_selected_case_strings_migrate(self):
        payload = build_instance(
            strategies={
                "materials": _lt.STRATEGY_FALLBACK,
                "chip_boxes": _lt.STRATEGY_ALL,
            },
            compat=self.compat_option(_lt.STRATEGY_COMPAT_MIGRATE),
            nested=False,
        )
        settings, messages = self.load(payload)
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_ONE)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ONE)
        self.assertEqual(len([m for m in messages if "旧实例策略兼容" in m]), 2)

    def test_strategy_selected_case_string_legacy_mode_keeps_value(self):
        payload = build_instance(
            strategies={
                "materials": _lt.STRATEGY_FALLBACK,
                "chip_boxes": _lt.STRATEGY_ALL,
            },
            compat=self.compat_option(_lt.STRATEGY_COMPAT_LEGACY),
            nested=False,
        )
        settings, _ = self.load(payload)
        self.assertEqual(settings["strategies"]["materials"], _lt.STRATEGY_FALLBACK)
        self.assertEqual(settings["strategies"]["chip_boxes"], _lt.STRATEGY_ALL)


class ConstantsContractTest(unittest.TestCase):
    """⑥ 常量契约（agent 与界面靠这些字符串对齐）。"""

    def test_legacy_defaults_mapping(self):
        self.assertEqual(
            _lt.LEGACY_STRATEGY_DEFAULTS,
            {"materials": _lt.STRATEGY_FALLBACK, "chip_boxes": _lt.STRATEGY_ALL},
        )

    def test_compat_cases_order(self):
        self.assertEqual(
            _lt.STRATEGY_COMPAT_CASES,
            ("迁移到新版默认（素材/芯片箱仅购买一个）", "沿用旧版默认（素材兜底、芯片箱全买）"),
        )
        self.assertEqual(_lt.STRATEGY_COMPAT_OPTION, "限时贸易_旧实例策略兼容")


class InterfaceJsonTest(unittest.TestCase):
    """⑦ interface.json 侧接线。"""

    @classmethod
    def setUpClass(cls):
        cls.doc = json.loads(INTERFACE.read_text(encoding="utf-8"))

    def test_option_definition(self):
        body = self.doc["option"]["限时贸易_旧实例策略兼容"]
        self.assertEqual(body["type"], "select")
        self.assertEqual(body["label"], "旧实例策略兼容")
        self.assertEqual(
            body["default_case"], "迁移到新版默认（素材/芯片箱仅购买一个）"
        )
        self.assertEqual(
            [case["name"] for case in body["cases"]],
            [
                "迁移到新版默认（素材/芯片箱仅购买一个）",
                "沿用旧版默认（素材兜底、芯片箱全买）",
            ],
        )
        # doc 必须写清「只影响值仍是旧默认值的项」
        self.assertIn("旧默认值", body["doc"])
        self.assertIn("不会被改写", body["doc"])
        self.assertIn("技能书与模块不受影响", body["doc"])

    def test_task_option_list_includes_compat_at_end(self):
        task = next(
            item for item in self.doc["task"]
            if item.get("name") == TASK_NAME and item.get("entry") == TASK_ENTRY
        )
        self.assertEqual(
            task["option"],
            [
                "限时贸易_星币保留阈值",
                "限时贸易_购买素材",
                "限时贸易_购买武装技能训练",
                "限时贸易_购买模块",
                "限时贸易_购买芯片箱",
                "限时贸易_旧实例策略兼容",
            ],
        )


if __name__ == "__main__":
    unittest.main()
