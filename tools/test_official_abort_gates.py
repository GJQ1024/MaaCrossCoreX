# -*- coding: utf-8 -*-
"""P-233 官服「登录页 / 资源下载页」明确中止闸门回归测试。

现场（2026-11-28 19:48，包名修复后首启官服）：进入首页（timeout 180000）的 next 里
没有任何节点能命中这两个页面 ——
  * 官服登录页：没有自动登录态，必须人工短信验证码；
  * 官服资源下载页：首次启动要下约 2975.4MB。
于是管线只能干等 180s 后 pretask timeout，日志只留 reco_timeout，用户看不懂。

覆盖四层，任何一层单独改坏都能红：
1. 管线层 assets/resource/pipeline/base/启动游戏.json：两个闸门节点存在、recognition=OCR、
   expected 精确、roi 落在 1280x720 内且面积有界；action=Custom + task_fail 契约
   （reason / cleanup_entry 齐全，next / on_error 显式留空）；
2. 接线层：进入首页.next 的前两个元素就是这两个闸门（顺序断言，防止以后被挤到后面），
   其余 18 条原有出口原样保留；
3. 契约层：cleanup_entry 指向真实存在的收尾节点、task_fail 在 agent/my_action.py 注册；
4. 真帧离线 OCR：登录页帧 / 下载页帧在节点配置的 ROI 内命中原样关键词，且命中框落在 ROI 内；
   反向断言干净首页帧两个 ROI 都不命中、两页互不串台。

真帧已入库 tools/fixtures/official/（1280x720，来源与 sha256 见该目录 README.md），
缺帧或 maa 不可用时 skip 并打印原因，绝不静默通过 —— 静默通过等于把「干等 180s」的风险藏起来。

离线 OCR 跑法（必须给 Windows 绝对路径的 MAAFW_BINARY_PATH；路径分隔符按 Windows 习惯写反斜杠）::

    MAAFW_BINARY_PATH=...\MCC_Framework\dist\B\runtimes\win-x64\native \
        dist/B/python/python.exe tools/test_official_abort_gates.py

本文件不连设备、不点任何东西：识别走 MaaFramework 离线 Tasker（静态帧控制器）。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
PLAYBOOK = PIPELINE_DIR / "base" / "启动游戏.json"
AGENT_ACTION = ROOT / "agent" / "my_action.py"
FIXTURE_DIR = ROOT / "tools" / "fixtures" / "official"

# 真帧（P-233 入库）：登录页 / 资源下载页。
FRAME_LOGIN = FIXTURE_DIR / "shot_85s_login.png"
FRAME_DOWNLOAD = FIXTURE_DIR / "03_47s_download.png"
# 负样本：仓库既有干净主界面帧。
FRAME_HOME = ROOT / "tools" / "fixtures" / "mask" / "home_clean.png"

FIXTURE_SHA256 = {
    "shot_85s_login.png": "ee8b59c51ece48b2521f713d6b14ecbd3ed4c89bf42312d0c1d6dab8b29509f2",
    "03_47s_download.png": "c6df6c844bcb420685003803a8bc9956712ecd048033da31e133ffa09c50eda2",
}
HOME_FRAME_SHA256 = "a9aa3a358705c3064a068cf0718efa48a74667ed9ae4425c3fd18f0e3eb5c397"

SCREEN_W, SCREEN_H = 1280, 720

LOGIN_NODE = "启动_官服登录闸"
DOWNLOAD_NODE = "启动_官服下载闸"
ENTER_NODE = "进入首页"
CLEANUP_ENTRY = "通用_回主界面并结束"

LOGIN_EXPECTED = ["请输入手机号码", "获取验证码"]
DOWNLOAD_EXPECTED = ["当前需要更新", "游戏资源"]
LOGIN_ROI = [380, 220, 520, 340]
DOWNLOAD_ROI = [300, 620, 700, 80]

LOGIN_REASON = (
    "官服尚未登录：请在模拟器里手动完成一次官服登录（手机号 + 验证码），"
    "登录后保持登录态再重跑任务"
)
DOWNLOAD_REASON = (
    "官服首次启动需下载约 3GB 游戏资源：请先手动进入游戏让资源下载完成"
    "（或换已更新好的账号），再重跑任务"
)

# 2026-11-28 改前的 进入首页.next 全量（加闸门后其余 18 条必须逐字保留、顺序不变）。
ORIGINAL_ENTER_NEXT = [
    "首页标志1",
    "首页标志2",
    "[JumpBack]通用-遮罩处理",
    "[JumpBack]子任务_点击首页按钮",
    "[JumpBack]子任务_点击返回",
    "[JumpBack]子任务_获得物品",
    "[JumpBack]子任务_点击取消",
    "[JumpBack]子任务_点击确认",
    "[JumpBack]子任务_点击同意",
    "[JumpBack]子任务_关闭促销弹窗",
    "[JumpBack]子任务_关闭公告",
    "[JumpBack]子任务_关闭周年公告",
    "签到",
    "开始游戏",
    "下载资源",
    "启动_唤醒待机页面",
    "启动角色界面",
    "[JumpBack]启动游戏",
]

# 真帧实测分数（见 tools/fixtures/official/README.md）：留 0.8 下限，别写成 0.99 的脆断言。
MIN_SCORE = 0.80


# ---------------------------------------------------------------------------
# 管线 JSON
# ---------------------------------------------------------------------------

def _load_playbook():
    return json.loads(PLAYBOOK.read_text(encoding="utf-8"))


def _node(name):
    data = _load_playbook()
    if name not in data:
        raise AssertionError("%s 里没有节点 %r" % (PLAYBOOK.relative_to(ROOT), name))
    return data[name]


def _all_nodes():
    """全仓节点索引：跨文件引用（cleanup_entry 之类）在别的 json 里。"""
    nodes = {}
    for path in sorted(PIPELINE_DIR.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, node in data.items():
            if not name.startswith("$__"):
                nodes.setdefault(name, (path, node))
    return nodes


def _roi_of(node):
    roi = node.get("roi")
    if not isinstance(roi, list) or len(roi) != 4:
        raise AssertionError("roi 必须是 4 元列表，实际 %r" % (roi,))
    return [int(v) for v in roi]


def _png_size(path):
    data = Path(path).read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AssertionError("不是 PNG：%s" % path)
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


# ---------------------------------------------------------------------------
# 离线 OCR：复用 test_exit_confirm_mask.py 的装载器（含 AgentServer→Framework 切换）
# ---------------------------------------------------------------------------

_SUPPORT = None


def _support():
    """借用既有测试的 _load_ocr：它处理了「进程被切成 AgentServer 模式」的坑。"""
    global _SUPPORT
    if _SUPPORT is not None:
        return _SUPPORT
    # 先定好 Framework 模式的 DLL 目录（dist/B 随包发布，与 dist/B/python 的 maa 同源）。
    for candidate in (
        ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native",
        ROOT / "install" / "runtimes" / "win-x64" / "native",
    ):
        if candidate.is_dir() and any(candidate.glob("MaaTasker*")):
            os.environ.setdefault("MAAFW_BINARY_PATH", str(candidate))
            break
    spec = importlib.util.spec_from_file_location(
        "_p233_support", TOOLS_DIR / "test_exit_confirm_mask.py"
    )
    if spec is None or spec.loader is None:
        raise unittest.SkipTest("找不到 tools/test_exit_confirm_mask.py，无法复用离线 OCR 装载器")
    module = importlib.util.module_from_spec(spec)
    sys.modules["_p233_support"] = module
    spec.loader.exec_module(module)
    _SUPPORT = module
    return module


class _OcrHarness:
    """一次 build_tasker，多帧复用：每帧 OCR 约 1-3s，建 Tasker 约 2-3s。"""

    def __init__(self):
        self.ocr = _support()._load_ocr()
        self._tasker = None
        self._controller = None

    def rows(self, frame, roi):
        if not Path(frame).is_file():
            raise unittest.SkipTest("缺帧：%s" % frame)
        try:
            image = self.ocr.read_png(Path(frame))
            if self._tasker is None:
                self._tasker, self._controller = self.ocr.build_tasker(image)
            self._controller.set_image(image)
            return self.ocr.probe(self._tasker, image, list(roi))
        except unittest.SkipTest:
            raise
        except BaseException as exc:  # noqa: BLE001 - maa 缺失/加载失败一律 skip 并说明
            raise unittest.SkipTest("离线 OCR 不可用（%s: %s）" % (exc.__class__.__name__, exc))


_HARNESS = None


def _harness():
    global _HARNESS
    if _HARNESS is None:
        _HARNESS = _OcrHarness()
    return _HARNESS


tearDownModule = _support().tearDownModule


def _find_row(rows, keyword):
    for row in rows:
        if keyword in str(row.get("text") or ""):
            return row
    return None


def _texts(rows):
    return [str(row.get("text") or "") for row in rows]


def _box_in_roi(box, roi, min_ratio=0.9):
    """命中框需基本落在 ROI 内（允许 OCR 框贴边溢出 10%）。"""
    bx, by, bw, bh = (int(v) for v in box[:4])
    rx, ry, rw, rh = (int(v) for v in roi[:4])
    ix = max(0, min(bx + bw, rx + rw) - max(bx, rx))
    iy = max(0, min(by + bh, ry + rh) - max(by, ry))
    inter = ix * iy
    area = max(bw * bh, 1)
    return inter / float(area) >= min_ratio


# ---------------------------------------------------------------------------
# 1) 节点契约
# ---------------------------------------------------------------------------

class GateNodeContractTest(unittest.TestCase):
    def setUp(self):
        self.data = _load_playbook()

    def test_login_gate_defined(self):
        self.assertIn(LOGIN_NODE, self.data, "启动游戏.json 缺少 %r" % LOGIN_NODE)
        self.assertIsInstance(self.data[LOGIN_NODE], dict)

    def test_download_gate_defined(self):
        self.assertIn(DOWNLOAD_NODE, self.data, "启动游戏.json 缺少 %r" % DOWNLOAD_NODE)
        self.assertIsInstance(self.data[DOWNLOAD_NODE], dict)

    def test_login_gate_ocr_keywords(self):
        node = self.data[LOGIN_NODE]
        self.assertEqual(node.get("recognition"), "OCR")
        self.assertEqual(node.get("expected"), LOGIN_EXPECTED)

    def test_download_gate_ocr_keywords(self):
        node = self.data[DOWNLOAD_NODE]
        self.assertEqual(node.get("recognition"), "OCR")
        self.assertEqual(node.get("expected"), DOWNLOAD_EXPECTED)

    def test_login_gate_roi_inside_screen(self):
        node = self.data[LOGIN_NODE]
        roi = _roi_of(node)
        self.assertEqual(roi, LOGIN_ROI, "登录闸 ROI 与真帧量好的区域不一致")
        x, y, w, h = roi
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + w, SCREEN_W)
        self.assertLessEqual(y + h, SCREEN_H)
        # 每次 进入首页 扫描都会跑这两个 OCR：面积必须有界（防止有人改成全屏）。
        self.assertLessEqual(w * h, SCREEN_W * SCREEN_H * 0.5, "登录闸 ROI 超过半屏，扫描开销失控")
        self.assertLessEqual(node.get("timeout", 20000), 5000, "闸门 timeout 必须短，别干等")

    def test_download_gate_roi_inside_screen(self):
        node = self.data[DOWNLOAD_NODE]
        roi = _roi_of(node)
        self.assertEqual(roi, DOWNLOAD_ROI, "下载闸 ROI 与真帧量好的区域不一致")
        x, y, w, h = roi
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(x + w, SCREEN_W)
        self.assertLessEqual(y + h, SCREEN_H)
        self.assertLessEqual(w * h, SCREEN_W * SCREEN_H * 0.5, "下载闸 ROI 超过半屏，扫描开销失控")
        self.assertLessEqual(node.get("timeout", 20000), 5000, "闸门 timeout 必须短，别干等")

    def _assert_task_fail_contract(self, name, expected_reason):
        node = self.data[name]
        self.assertEqual(node.get("recognition"), "OCR", "%s 必须是识别型" % name)
        self.assertEqual(node.get("action"), "Custom", "%s 必须走 Custom 动作" % name)
        self.assertEqual(node.get("custom_action"), "task_fail", "%s 必须接 task_fail" % name)
        param = node.get("custom_action_param")
        self.assertIsInstance(param, dict, "%s 的 custom_action_param 必须是对象" % name)
        self.assertEqual(param.get("reason"), expected_reason, "%s 的 reason 与登记口径不一致" % name)
        self.assertEqual(param.get("cleanup_entry"), CLEANUP_ENTRY, "%s 的收尾入口不一致" % name)
        # next / on_error 必须显式留空：收尾识别成功会把 error_handling 清零判成功。
        self.assertIn("next", node, "%s 必须显式写 next: []" % name)
        self.assertEqual(node["next"], [])
        self.assertIn("on_error", node, "%s 必须显式写 on_error: []" % name)
        self.assertEqual(node["on_error"], [])
        # 不许有副作用：不点击、不写绝对坐标。
        self.assertNotIn("target", node)
        self.assertNotIn("target_offset", node)

    def test_login_gate_task_fail_contract(self):
        self._assert_task_fail_contract(LOGIN_NODE, LOGIN_REASON)

    def test_download_gate_task_fail_contract(self):
        self._assert_task_fail_contract(DOWNLOAD_NODE, DOWNLOAD_REASON)

    def test_cleanup_entry_points_to_real_node(self):
        nodes = _all_nodes()
        self.assertIn(
            CLEANUP_ENTRY, nodes,
            "%r 在全仓 pipeline 里不存在 —— context.run_task 会抛异常、收尾落空" % CLEANUP_ENTRY,
        )
        path, node = nodes[CLEANUP_ENTRY]
        self.assertTrue(node.get("next") or node.get("on_error"), "收尾节点自身没有任何出口")

    def test_task_fail_action_registered(self):
        source = AGENT_ACTION.read_text(encoding="utf-8")
        self.assertIn('@AgentServer.custom_action("task_fail")', source,
                      "agent/my_action.py 里找不到 task_fail 注册")
        self.assertIn("cleanup_entry", source, "task_fail 不再读 cleanup_entry，契约变了")


# ---------------------------------------------------------------------------
# 2) 接线：闸门必须是最前两个出口
# ---------------------------------------------------------------------------

class EnterHomeWiringTest(unittest.TestCase):
    def setUp(self):
        self.enter = _node(ENTER_NODE)
        self.next = list(self.enter.get("next") or [])

    def test_gates_are_first_two_next(self):
        self.assertGreaterEqual(len(self.next), 2, "%s.next 至少要有两个闸门" % ENTER_NODE)
        self.assertEqual(
            self.next[:2], [LOGIN_NODE, DOWNLOAD_NODE],
            "进入首页.next 的前两位必须是 [%s, %s]，实际 %r"
            % (LOGIN_NODE, DOWNLOAD_NODE, self.next[:4]),
        )

    def test_existing_next_entries_preserved(self):
        self.assertEqual(
            self.next[2:], ORIGINAL_ENTER_NEXT,
            "加闸门后原有出口被改动/重排了；其余 %d 条必须逐字保留" % len(ORIGINAL_ENTER_NEXT),
        )
        self.assertEqual(len(self.next), len(ORIGINAL_ENTER_NEXT) + 2)

    def test_enter_timeout_still_guarded(self):
        # 闸门是「提前中止」，180s 兜底 timeout 仍在（闸门没命中时行为不变）。
        self.assertEqual(self.enter.get("timeout"), 180000)


# ---------------------------------------------------------------------------
# 3) 真帧来源与尺寸
# ---------------------------------------------------------------------------

class FixtureProvenanceTest(unittest.TestCase):
    def test_fixtures_match_recorded_sha256(self):
        for name, want in FIXTURE_SHA256.items():
            path = FIXTURE_DIR / name
            self.assertTrue(path.is_file(), "缺帧：%s（见 tools/fixtures/official/README.md）" % path)
            got = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertEqual(got, want, "%s 被替换或改动，来源不再是 P-233 现场帧" % name)
        readme = (FIXTURE_DIR / "README.md").read_text(encoding="utf-8")
        for name, want in FIXTURE_SHA256.items():
            self.assertIn(name, readme, "README 未登记 %s" % name)
            self.assertIn(want, readme, "README 未登记 %s 的 sha256" % name)
        self.assertIn(".tmp/channel-test/shot_85s.png", readme)
        self.assertIn(".tmp/official/03_47s.png", readme)

    def test_fixtures_are_1280x720(self):
        for name in FIXTURE_SHA256:
            self.assertEqual(_png_size(FIXTURE_DIR / name), (SCREEN_W, SCREEN_H), name)
        self.assertTrue(FRAME_HOME.is_file(), "缺负样本帧：%s" % FRAME_HOME)
        self.assertEqual(
            hashlib.sha256(FRAME_HOME.read_bytes()).hexdigest(), HOME_FRAME_SHA256,
            "负样本干净首页帧被替换",
        )
        self.assertEqual(_png_size(FRAME_HOME), (SCREEN_W, SCREEN_H))


# ---------------------------------------------------------------------------
# 4) 真帧离线 OCR：正向 + 反向
# ---------------------------------------------------------------------------

class OfficialFrameOcrTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = _harness()
        cls.login_node = _node(LOGIN_NODE)
        cls.download_node = _node(DOWNLOAD_NODE)

    def _probe(self, frame, node):
        roi = _roi_of(node)
        rows = self.ocr.rows(frame, roi)
        return roi, rows

    def test_login_frame_hits_login_roi(self):
        roi, rows = self._probe(FRAME_LOGIN, self.login_node)
        for keyword in LOGIN_EXPECTED:
            row = _find_row(rows, keyword)
            self.assertIsNotNone(
                row, "登录页帧在 ROI %r 内没命中 %r；实得 %r" % (roi, keyword, _texts(rows))
            )
            self.assertGreaterEqual(
                float(row.get("score") or 0.0), MIN_SCORE,
                "%r 的 OCR 分数过低：%r" % (keyword, row),
            )
            self.assertTrue(
                _box_in_roi(row.get("box"), roi),
                "%r 的命中框 %r 不在 ROI %r 内" % (keyword, row.get("box"), roi),
            )

    def test_download_frame_hits_download_roi(self):
        roi, rows = self._probe(FRAME_DOWNLOAD, self.download_node)
        for keyword in DOWNLOAD_EXPECTED:
            row = _find_row(rows, keyword)
            self.assertIsNotNone(
                row, "下载页帧在 ROI %r 内没命中 %r；实得 %r" % (roi, keyword, _texts(rows))
            )
            self.assertGreaterEqual(
                float(row.get("score") or 0.0), MIN_SCORE,
                "%r 的 OCR 分数过低：%r" % (keyword, row),
            )
            self.assertTrue(
                _box_in_roi(row.get("box"), roi),
                "%r 的命中框 %r 不在 ROI %r 内" % (keyword, row.get("box"), roi),
            )

    def test_home_frame_misses_login_roi(self):
        roi, rows = self._probe(FRAME_HOME, self.login_node)
        hits = [kw for kw in LOGIN_EXPECTED if _find_row(rows, kw)]
        self.assertEqual(hits, [], "干净首页在登录闸 ROI %r 误命中 %r；实得 %r"
                         % (roi, hits, _texts(rows)))

    def test_home_frame_misses_download_roi(self):
        roi, rows = self._probe(FRAME_HOME, self.download_node)
        hits = [kw for kw in DOWNLOAD_EXPECTED if _find_row(rows, kw)]
        self.assertEqual(hits, [], "干净首页在下载闸 ROI %r 误命中 %r；实得 %r"
                         % (roi, hits, _texts(rows)))

    def test_login_frame_misses_download_roi(self):
        roi, rows = self._probe(FRAME_LOGIN, self.download_node)
        hits = [kw for kw in DOWNLOAD_EXPECTED if _find_row(rows, kw)]
        self.assertEqual(hits, [], "登录页串台到下载闸 ROI %r：%r；实得 %r"
                         % (roi, hits, _texts(rows)))

    def test_download_frame_misses_login_roi(self):
        roi, rows = self._probe(FRAME_DOWNLOAD, self.login_node)
        hits = [kw for kw in LOGIN_EXPECTED if _find_row(rows, kw)]
        self.assertEqual(hits, [], "下载页串台到登录闸 ROI %r：%r；实得 %r"
                         % (roi, hits, _texts(rows)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
