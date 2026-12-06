# -*- coding: utf-8 -*-
"""发布配置容错：config/purchase_whitelist.json 缺失时的报错与 fail-closed 行为。

背景（2026-11-26）：白名单是运行期必需配置，但 tools/install.py 以前从不复制 config，
打包版里商店任务直接 FileNotFoundError、芯片箱整类静默不买。本文件锁定三件事：

1. 仓库里的白名单必须可解析、能派生芯片类型，且 store_purchase 与 limited_trade 口径一致；
2. 真缺了的时候，报错文案必须点名「缺少 config/purchase_whitelist.json（发布产物必须带上该配置）」，
   不能静默，也不能是裸 FileNotFoundError；
3. 容错后行为不变：_discover_chip_types 仍返回 ()（fail-closed），其它异常仍按原样抛。

运行：python -m unittest tools.test_whitelist_publish -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import limited_trade  # noqa: E402
import store_purchase  # noqa: E402


WHITELIST = ROOT / "config" / "purchase_whitelist.json"
MISSING_MARK = "缺少 config/purchase_whitelist.json（发布产物必须带上该配置）"
STORE_MISSING_MESSAGE = (
    "缺少 config/purchase_whitelist.json（发布产物必须带上该配置），"
    "商店任务无法按白名单运行"
)


class RepoWhitelistTest(unittest.TestCase):
    """发布清单里的那份文件本身必须能被两个模块直接消费。"""

    def test_repo_whitelist_is_publishable_and_parseable(self):
        self.assertTrue(WHITELIST.is_file(), f"仓库缺少发布配置：{WHITELIST}")
        data = json.loads(WHITELIST.read_text(encoding="utf-8-sig"))
        self.assertIsInstance(data.get("stores"), dict)
        limited = data["stores"].get("limited_trade")
        self.assertIsInstance(limited, dict)
        self.assertTrue(limited.get("chip_types"), "limited_trade.chip_types 不能为空")
        # 同一份文件，store_purchase 的读取口径也必须能过。
        with mock.patch.object(store_purchase, "WHITELIST_PATH", WHITELIST):
            self.assertIsInstance(store_purchase._load_whitelist(), dict)

    def test_chip_types_are_discovered_from_repo_whitelist(self):
        discovered = limited_trade._discover_chip_types(WHITELIST)
        self.assertTrue(discovered, "仓库白名单应能派生出芯片类型")
        # 模块级常量就是这份配置派生出来的（不是硬编码的旧商品名）
        self.assertEqual(tuple(discovered), tuple(limited_trade.CHIP_TYPES))


class MissingWhitelistTest(unittest.TestCase):
    """文件缺失时的两处出口：一个 fail-closed + ERROR，一个 RuntimeError 点名路径。"""

    def test_chip_types_fall_closed_with_error_log(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "config" / "purchase_whitelist.json"
            with self.assertLogs("laa.limited_trade", level="ERROR") as logs:
                result = limited_trade._discover_chip_types(missing)
            self.assertEqual((), result, "缺配置必须 fail-closed（返回空元组）")
            self.assertEqual(1, len(logs.records), logs.output)
            self.assertIn(MISSING_MARK, logs.records[0].getMessage())
            self.assertIn(str(missing), logs.records[0].getMessage())

    def test_broken_json_still_falls_closed_with_error_log(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            broken = Path(temp_dir) / "purchase_whitelist.json"
            broken.write_text("{not json", encoding="utf-8")
            with self.assertLogs("laa.limited_trade", level="ERROR") as logs:
                result = limited_trade._discover_chip_types(broken)
            self.assertEqual((), result)
            self.assertEqual(1, len(logs.records), logs.output)
            # 坏 JSON 不是「缺文件」，不该冒充缺配置文案
            self.assertNotIn(MISSING_MARK, logs.records[0].getMessage())

    def test_store_purchase_raises_actionable_runtime_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "config" / "purchase_whitelist.json"
            with mock.patch.object(store_purchase, "WHITELIST_PATH", missing):
                with self.assertRaises(RuntimeError) as ctx:
                    store_purchase._load_whitelist()
        self.assertEqual(STORE_MISSING_MESSAGE, str(ctx.exception))
        self.assertNotIsInstance(ctx.exception, FileNotFoundError)

    def test_store_purchase_keeps_broken_json_error(self):
        # 文件在但内容坏掉：仍是 json 解析错误，不被新的容错分支吞掉。
        with tempfile.TemporaryDirectory() as temp_dir:
            broken = Path(temp_dir) / "purchase_whitelist.json"
            broken.write_text("{not json", encoding="utf-8")
            with mock.patch.object(store_purchase, "WHITELIST_PATH", broken):
                with self.assertRaises(json.JSONDecodeError):
                    store_purchase._load_whitelist()

    def test_store_purchase_keeps_missing_stores_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "purchase_whitelist.json"
            path.write_text('{"version": 1}', encoding="utf-8")
            with mock.patch.object(store_purchase, "WHITELIST_PATH", path):
                with self.assertRaises(ValueError):
                    store_purchase._load_whitelist()


if __name__ == "__main__":
    unittest.main(verbosity=2)
