#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""官服 / B 服「渠道包名」单一事实源的离线回归锁。

背景（P-232）：包名曾被两套开关同时决定 —— 实例「资源」（官服 / B 服，决定是否加载 overlay）
与任务选项「游戏渠道」（给 启动游戏 / 关闭游戏_停止 下发 pipeline_override.package）。
用户只切资源、选项还停在 B服 时，StartApp 起的就是 bilibili 包（官服启动错包）。
修法：包名只由资源包决定，overlay 提供 package，「游戏渠道」选项退役。

本文件锁住 12 件事（改动方向见 docs/decisions-官服渠道-20261128.md）：
  1. 官服 资源的 path 恰好是 [resource, resource/official]
  2. B 服 资源的 path 恰好是 [resource, resource/bilibili]
  3. 「游戏渠道」选项仍存在（旧配置兼容），但任何 case 都不再带 pipeline_override（防复辟）
  4. 任务「启动游戏」的 option 列表里没有「游戏渠道」
  5. 四副本（assets / install / dist/A / dist/B）的官服 path 一致
  6. 四副本都带了 official overlay（startup.json / shutdown.json），且与 assets 逐字节一致
  7. official/pipeline/startup.json 的 启动游戏 = StartApp + com.megagame.crosscore
  8. official/pipeline/shutdown.json 的 关闭游戏 / 关闭游戏_停止 = StopApp + 官服包名
  9. bilibili/pipeline/shutdown.json 的 关闭游戏 / 关闭游戏_停止 = StopApp + B服包名
 10. 两个 shutdown overlay 的 next 都指回 关闭游戏_并关闭模拟器 / 关闭游戏_仅关闭游戏（关闭游戏_停止 另带 post_delay 2000）
 11. base pipeline 的 启动游戏 仍是 StartApp + B服兜底包名，且官服包名只出现在 official overlay 里
 12. 「游戏渠道」的 label 已标明废弃（别再当有效开关 UI 文案）

跑法（工作目录 MCC_Framework；tools 不是包，python -m unittest 会 ModuleNotFoundError，必须直接跑脚本）：
    dist/B/python/python.exe tools/test_channel_resource_bundle.py

红证（指向改造前快照，同一个脚本应失败）：
    MCC_BUNDLE_ROOT=<快照目录> dist/B/python/python.exe tools/test_channel_resource_bundle.py
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path


DEFAULT_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("MCC_BUNDLE_ROOT") or DEFAULT_ROOT).resolve()

COPY_ROOTS = ("assets", "install", "dist/A", "dist/B")
OFFICIAL_PKG = "com.megagame.crosscore"
BILIBILI_PKG = "com.megagame.crosscore.bilibili"
RESOURCE_BASE = "{PROJECT_DIR}/resource"
OFFICIAL_PATH = [RESOURCE_BASE, RESOURCE_BASE + "/official"]
BILIBILI_PATH = [RESOURCE_BASE, RESOURCE_BASE + "/bilibili"]
SHUTDOWN_NEXT = ["关闭游戏_并关闭模拟器", "关闭游戏_仅关闭游戏"]

BASE_STARTUP = "assets/resource/pipeline/base/启动游戏.json"
OFFICIAL_STARTUP = "assets/resource/official/pipeline/startup.json"
OFFICIAL_SHUTDOWN = "assets/resource/official/pipeline/shutdown.json"
BILIBILI_SHUTDOWN = "assets/resource/bilibili/pipeline/shutdown.json"


def configure_stdout() -> None:
    """Windows 控制台默认 GBK，中文断言信息会 UnicodeEncodeError，统一改 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def load(relative: str):
    path = ROOT / relative
    if not path.is_file():
        raise AssertionError("缺少文件：" + relative + "（根目录 " + str(ROOT) + "）")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise AssertionError("JSON 解析失败：" + relative + " -> " + str(exc))


def interface(copy_root: str):
    return load(copy_root + "/interface.json")


def resource_paths(doc) -> dict:
    paths = {}
    for item in doc.get("resource") or []:
        paths[item.get("name")] = item.get("path")
    return paths


def tasks(doc) -> dict:
    return {item.get("name"): item for item in doc.get("task") or []}


def node(relative: str, name: str) -> dict:
    doc = load(relative)
    if not isinstance(doc.get(name), dict):
        raise AssertionError(relative + " 里没有节点 " + name)
    return doc[name]


class ChannelResourceBundleTest(unittest.TestCase):
    """渠道包名只由资源决定：接口、overlay、副本、base 兜底四层一起锁。"""

    def test_01_official_resource_path(self) -> None:
        paths = resource_paths(interface("assets"))
        self.assertIn("官服", paths, "interface.json 缺少「官服」资源")
        self.assertEqual(OFFICIAL_PATH, paths["官服"], "官服 资源的 path 必须是 [resource, resource/official]")

    def test_02_bilibili_resource_path(self) -> None:
        paths = resource_paths(interface("assets"))
        self.assertIn("B 服", paths, "interface.json 缺少「B 服」资源")
        self.assertEqual(BILIBILI_PATH, paths["B 服"], "B 服 资源的 path 必须是 [resource, resource/bilibili]")

    def test_03_game_channel_option_has_no_pipeline_override(self) -> None:
        options = interface("assets").get("option") or {}
        self.assertIn("游戏渠道", options, "「游戏渠道」选项应保留（删掉会让旧配置里的选择项解析失败）")
        option = options["游戏渠道"]
        self.assertEqual("select", option.get("type"), "「游戏渠道」应仍是 select")
        cases = option.get("cases") or []
        self.assertTrue(cases, "「游戏渠道」至少要留 cases，否则旧配置的 default_case 无处落")
        names = [case.get("name") for case in cases]
        self.assertEqual(["B服（bilibili）", "官服"], names, "cases 顺序/名称不应改动（default_case 与之绑定）")
        for case in cases:
            for key, value in case.items():
                self.assertNotEqual(
                    "pipeline_override",
                    key,
                    "复辟：case " + str(case.get("name")) + " 又带上了 pipeline_override，包名会重新被选项覆盖",
                )
                self.assertIsNot(value, None, "case " + str(case.get("name")) + " 的 " + key + " 不应为 null")
            self.assertIn("name", case, "case 缺少 name：" + repr(case))

    def test_04_startup_task_does_not_offer_channel(self) -> None:
        task = tasks(interface("assets")).get("启动游戏")
        self.assertIsNotNone(task, "interface.json 缺少任务「启动游戏」")
        offered = task.get("option") or []
        self.assertNotIn("游戏渠道", offered, "任务「启动游戏」不应再提供「游戏渠道」选项")
        self.assertEqual(["MuMu实例", "模拟器自动启动", "每次重新检测连接"], offered)

    def test_05_copies_agree_on_official_path(self) -> None:
        seen = {}
        for copy_root in COPY_ROOTS:
            paths = resource_paths(interface(copy_root))
            self.assertIn("官服", paths, copy_root + "/interface.json 缺少「官服」资源")
            seen[copy_root] = paths["官服"]
            self.assertEqual(OFFICIAL_PATH, paths["官服"], copy_root + "/interface.json 的官服 path 与 assets 不一致")
        self.assertEqual(1, len(set(tuple(value) for value in seen.values())), "四副本官服 path 不一致：" + repr(seen))

    def test_06_copies_carry_official_overlay(self) -> None:
        sources = {}
        for relative in ("official/pipeline/startup.json", "official/pipeline/shutdown.json"):
            source = ROOT / "assets" / "resource" / relative
            self.assertTrue(source.is_file(), "assets 缺 resource/" + relative)
            sources[relative] = source.read_bytes() if source.is_file() else b""
        for copy_root in COPY_ROOTS[1:]:
            for relative, expected in sources.items():
                path = ROOT / copy_root / "resource" / relative
                self.assertTrue(path.is_file(), copy_root + " 漏拷 resource/" + relative)
                self.assertEqual(expected, path.read_bytes(), copy_root + "/resource/" + relative + " 与 assets 内容不一致")

    def test_07_official_startup_overlay(self) -> None:
        node_ = node(OFFICIAL_STARTUP, "启动游戏")
        self.assertEqual("StartApp", node_.get("action"), "官服 startup overlay 的 启动游戏 必须是 StartApp")
        self.assertEqual(OFFICIAL_PKG, node_.get("package"), "官服 startup overlay 必须下发官服包名")

    def test_08_official_shutdown_overlay(self) -> None:
        for name in ("关闭游戏", "关闭游戏_停止"):
            node_ = node(OFFICIAL_SHUTDOWN, name)
            self.assertEqual("StopApp", node_.get("action"), "官服 shutdown overlay 的 " + name + " 必须是 StopApp")
            self.assertEqual(OFFICIAL_PKG, node_.get("package"), "官服 shutdown overlay 的 " + name + " 包名错")

    def test_09_bilibili_shutdown_overlay(self) -> None:
        for name in ("关闭游戏", "关闭游戏_停止"):
            node_ = node(BILIBILI_SHUTDOWN, name)
            self.assertEqual("StopApp", node_.get("action"), "B 服 shutdown overlay 的 " + name + " 必须是 StopApp")
            self.assertEqual(BILIBILI_PKG, node_.get("package"), "B 服 shutdown overlay 的 " + name + " 包名错")

    def test_10_shutdown_overlay_next(self) -> None:
        for relative in (OFFICIAL_SHUTDOWN, BILIBILI_SHUTDOWN):
            self.assertEqual(SHUTDOWN_NEXT, node(relative, "关闭游戏").get("next"), relative + " 的 关闭游戏 next 必须指回收尾节点")
            stop_node = node(relative, "关闭游戏_停止")
            self.assertEqual(["关闭游戏_并关闭模拟器"], stop_node.get("next"), relative + " 的 关闭游戏_停止 next 必须指回关闭模拟器分支")
            self.assertEqual(["关闭游戏_仅关闭游戏"], stop_node.get("on_error"), relative + " 的 关闭游戏_停止 on_error 必须兜底仅关闭游戏分支")
            self.assertEqual(
                2000,
                stop_node.get("post_delay"),
                relative + " 的 关闭游戏_停止 应保留 post_delay 2000（等应用退干净）",
            )

    def test_11_base_startup_node_not_rewritten(self) -> None:
        base = node(BASE_STARTUP, "启动游戏")
        self.assertEqual("StartApp", base.get("action"), "base pipeline 的 启动游戏 仍应是 StartApp")
        self.assertEqual(
            BILIBILI_PKG,
            base.get("package"),
            "base pipeline 的 启动游戏 只允许保留 B服兜底包名，官服值必须由 overlay 提供",
        )
        # 全仓扫一遍：启动游戏 的 package 只允许出现在 base 与两个 overlay 里，官服值只允许 official overlay 持有。
        found = {}
        for path in sorted((ROOT / "assets").rglob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError):
                continue
            if not isinstance(doc, dict):
                continue
            item = doc.get("启动游戏")
            if isinstance(item, dict) and "package" in item:
                found[path.relative_to(ROOT).as_posix()] = item["package"]
        expected = {
            BASE_STARTUP: BILIBILI_PKG,
            OFFICIAL_STARTUP: OFFICIAL_PKG,
            "assets/resource/bilibili/pipeline/startup.json": BILIBILI_PKG,
        }
        self.assertEqual(expected, found, "启动游戏.package 的持有者/取值被改写了：" + repr(found))

    def test_12_game_channel_label_marks_deprecated(self) -> None:
        option = (interface("assets").get("option") or {})["游戏渠道"]
        label = option.get("label") or ""
        self.assertIn("已废弃", label, "「游戏渠道」的 label 必须写明已废弃，否则用户仍会去切它")
        self.assertIn("资源", label, "label 应指路到左上角「资源」选择")


def main() -> int:
    configure_stdout()
    print("根目录: " + str(ROOT))
    program = unittest.main(exit=False, argv=[sys.argv[0], "-v"])
    return 0 if program.result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
