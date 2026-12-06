# -*- coding: utf-8 -*-
"""P-234 契约测试：阀限禁区「活动卡不在当前视口」时不许只朝一个方向滑，也不许空转报成功。

现场（2026-11-28 20:56:58–20:57:17，队列里跑 阀限禁区_记忆门禁，18.5s 报 succeeded，一场没打）::

    阀限禁区_判据 → 阀限禁区_首屏锚点(命中) → 阀限禁区_右滑 → 阀限禁区_判据二次
        → 阀限禁区_无进度退出 → 通用-返回主页

证据帧 dist/B/screenshots/2026-11-28/阈限禁区/205710-697.png（滑前）与 205711-716.png（滑后）：
滑前视口里只有 香川大典(左裁)/深塔计划/历战试炼/末日战线/实战预演，没有阀限禁区。
根因不是「卡不存在」，是方向：活动探索是水平轮播，同一队列里 20:56:23 的 香川大典 任务先把
列表滚到了右侧；旧链路只朝一个方向滑 1 次（slow_left = 手指向左拖、露出右侧内容）。
而卡片实际在列表最左端 —— 21:05:55 那次手动跑完 3 场的帧 210600-405.png 上，活动探索页停在
最左端，可见 永境战域 / 阀限禁区 / 香川大典 ⇒ 阀限禁区 在 香川大典 左边，只向右扫永远够不到。

本文件把六件事钉住（任何一条被改回旧写法都红）：

1. 归位先于扫描：活动探索页确认后先反向拖动（slow_right_rewind，到端即停）把列表退回最左端，
   再从最左端朝右扫；否则「卡在当前视口左侧」这种位置永远不可达；
2. 有界多屏扫描：每滑一屏都重找卡，最多 4 次 slow_left_verified，计数闸带 max_hit，
   预算用完 → 扫 next 超时 → 明确出口（不是静默通过、也不是无上限自环）；
3. 位移可判定：右滑改 slow_left_verified（require_move），手势被吞 → 动作失败 → 走失败出口；
4. 空转留痕：扫完仍未找到 → task_skip 写 WARNING（agent 日志里一眼看出为什么没跑），
   再走既有 无进度退出；次数 0/3 的出口同样留一行；
5. 识别语义不动：卡片/首屏锚点的 roi、expected、threshold 逐字冻结（本次只改「怎么滑」）；
6. 真帧回归：右端帧读不到卡（负样本）、左端帧读得到（正样本），且用的是管线里同一个 ROI/阈值。

跑法（不连设备；OCR 用 dist/B 自带 python + 随包原生库）::

    cd D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework
    MAAFW_BINARY_PATH=<repo>/dist/B/runtimes/win-x64/native \
        ./dist/B/python/python.exe tools/test_threshold_zone_scan.py

缺帧或 maa 不可用时 skip 并打印原因，绝不静默通过 —— 静默通过等于把「空转报成功」重新藏起来。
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

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
PIPELINE = PIPELINE_DIR / "base" / "阀限禁区.json"
AGENT_DIR = ROOT / "agent"
UI_COMMON = AGENT_DIR / "ui_common.py"
UI_MASK = AGENT_DIR / "ui_mask.py"
FIXTURE_DIR = TOOLS_DIR / "fixtures" / "threshold"

# 本任务节点名（改动后）
HEAD = "阀限禁区_记忆门禁"
GATE_NODE = "阀限禁区_判据"
CARD = "阀限禁区_卡片"
ANCHOR = "阀限禁区_首屏锚点"
REWIND = "阀限禁区_列表归位"
SWIPE = "阀限禁区_右滑"
PROBE = "阀限禁区_判据二次"
COUNT_GATE = "阀限禁区_扫描闸"
SWEEP_END = "阀限禁区_扫描无果退出"
NO_PROGRESS = "阀限禁区_无进度退出"
NO_ATTEMPTS = "阀限禁区_无次数"
ATTEMPTS_END = "阀限禁区_次数用完完成"
ATTEMPTS_NOTE = "阀限禁区_次数用完留痕"
HOME = "通用-返回主页"

NEW_NODES = [REWIND, COUNT_GATE, SWEEP_END, ATTEMPTS_NOTE]
MODIFIED_NODES = [ANCHOR, SWIPE, PROBE, NO_ATTEMPTS]
# 本次只改「怎么滑 / 滑完怎么收尾」，识别语义（roi/expected/threshold）逐字冻结
FROZEN_RECOGNITION = [CARD, ANCHOR, GATE_NODE, "阀限禁区_页判据", HEAD]

SWIPE_PRESET = "slow_left_verified"
REWIND_PRESET = "slow_right_rewind"
SHARED_PRESET = "slow_left"
CARD_ROW_ROI = [0, 200, 1280, 400]

SWEEP_BUDGET = 4  # 归位后最多扫 4 屏
REWIND_BUDGET = 5  # 归位最多反向拖 5 次（到端即停）
TOTAL_SWIPE_BUDGET = 9  # 归位 5 + 扫描 4：一次进页最多 9 个手势，必须有上限
MIN_SCREEN_SWEEPS = 6  # 4 次 900px 滑动要覆盖整条列表（实测卡距 ≈252–273px）

SCREEN_W, SCREEN_H = 1280, 720

FRAME_RIGHT = FIXTURE_DIR / "threshold_right_end.png"  # 列表停在右端：读不到卡
FRAME_LEFT = FIXTURE_DIR / "threshold_left_end.png"  # 列表停在最左端：读得到卡
FIXTURE_SHA256 = {
    "threshold_right_end.png": "e4a6c2bd93b7051c16ade03ea8b7ada254836c923cd988be0fbdb95f8b89dad1",
    "threshold_left_end.png": "07ce22001944e3123110fb3d4f12098d224ae5ef601c88136fd32fe147c4fde6",
}
# 实帧 OCR 实测：左端帧「阀限禁区」score 0.8214（真机把「阈」读成「阀」）。留 0.55 下限，不做脆断言。
MIN_SCORE = 0.55
RIGHT_END_CARDS = ["深塔计划", "历战试炼", "末日战线", "实战预演"]


# ---------------------------------------------------------------------------
# JSON / 图工具
# ---------------------------------------------------------------------------


def _pipeline():
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def _node(name):
    data = _pipeline()
    if name not in data:
        raise AssertionError("%s 里没有节点 %r" % (PIPELINE.relative_to(ROOT), name))
    node = data[name]
    if not isinstance(node, dict):
        raise AssertionError("%s 不是对象" % name)
    return node


def _reco(name_or_node):
    """节点识别参数：本文件用嵌套 recognition.type/param，别处用扁平 roi/expected，两种都吃。"""
    node = name_or_node if isinstance(name_or_node, dict) else _node(name_or_node)
    rec = node.get("recognition")
    out = {}
    if isinstance(rec, dict):
        out.update(rec.get("param") or {})
        if rec.get("type") is not None:
            out["type"] = rec.get("type")
        return out
    if rec is not None:
        out["type"] = rec
    for key in ("roi", "expected", "threshold"):
        if key in node:
            out[key] = node[key]
    return out


def _exits(node):
    """节点的全部图边：next + on_error，去掉 [JumpBack] 前缀后统一成 list。"""
    out = []
    for key in ("next", "on_error"):
        value = node.get(key)
        if value is None:
            continue
        out.extend(value if isinstance(value, list) else [value])
    return [str(x) for x in out if not str(x).startswith("[")]


def _all_nodes():
    """全仓节点索引（跨文件引用要能解析），并顺手查重名。"""
    index = {}
    duplicates = []
    for path in sorted(PIPELINE_DIR.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, node in data.items():
            if name.startswith("$__"):
                continue
            if name in index:
                duplicates.append((name, index[name][0].name, path.name))
            index.setdefault(name, (path, node))
    return index, duplicates


def _png_size(path):
    data = Path(path).read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AssertionError("不是 PNG：%s" % path)
    return struct.unpack(">II", data[16:24])


def _ui_common():
    """真实 agent/ui_common.py（预设几何/阈值的唯一来源）。"""
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    import ui_common

    return ui_common


def _preset(name):
    presets = _ui_common().SWIPE_PRESETS
    if name not in presets:
        raise AssertionError("ui_common.SWIPE_PRESETS 里没有预设 %r（pipeline 引用了不存在的判据）" % name)
    return presets[name]


# ---------------------------------------------------------------------------
# 离线 OCR：复用 test_exit_confirm_mask.py 的装载器（含 AgentServer→Framework 切换）
# ---------------------------------------------------------------------------

_SUPPORT = None


def _support():
    global _SUPPORT
    if _SUPPORT is not None:
        return _SUPPORT
    for candidate in (
        ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native",
        ROOT / "install" / "runtimes" / "win-x64" / "native",
    ):
        if candidate.is_dir() and any(candidate.glob("MaaTasker*")):
            os.environ.setdefault("MAAFW_BINARY_PATH", str(candidate))
            break
    spec = importlib.util.spec_from_file_location(
        "_p234_support", TOOLS_DIR / "test_exit_confirm_mask.py"
    )
    if spec is None or spec.loader is None:
        raise unittest.SkipTest("找不到 tools/test_exit_confirm_mask.py，无法复用离线 OCR 装载器")
    module = importlib.util.module_from_spec(spec)
    sys.modules["_p234_support"] = module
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


def tearDownModule():
    # 结构用例不依赖 maa：装载失败时这里什么都不做（OCR 用例自己 skip）
    if _SUPPORT is not None:
        _SUPPORT.tearDownModule()


def _texts(rows):
    return [str(row.get("text") or "") for row in rows]


def _find_row(rows, keyword):
    for row in rows:
        if keyword in str(row.get("text") or ""):
            return row
    return None


def _box_in_roi(box, roi, min_ratio=0.9):
    """命中框需基本落在 ROI 内（允许 OCR 框贴边溢出 1 成）。"""
    bx, by, bw, bh = (int(v) for v in box[:4])
    rx, ry, rw, rh = (int(v) for v in roi[:4])
    ix = max(0, min(bx + bw, rx + rw) - max(bx, rx))
    iy = max(0, min(by + bh, ry + rh) - max(by, ry))
    inter = ix * iy
    area = max(bw * bh, 1)
    return inter / float(area) >= min_ratio


# ---------------------------------------------------------------------------
# ① 滑动/扫描接线
# ---------------------------------------------------------------------------


class ScanWiringTests(unittest.TestCase):
    """滑动链必须是「归位 → 每屏重找卡 → 有界扫描 → 明确出口」。"""

    def setUp(self):
        self.data = _pipeline()

    def test_entry_dispatch_unchanged(self):
        self.assertEqual(
            self.data[GATE_NODE].get("next"),
            [CARD, ANCHOR, NO_PROGRESS],
            "判据 的三态分流是既有语义（有卡→点卡 / 别家卡锚点→找卡 / 都没有→无进度退出），不许趁这次改",
        )

    def test_anchor_rewinds_instead_of_single_swipe(self):
        self.assertEqual(
            self.data[ANCHOR].get("next"),
            [REWIND],
            "首屏锚点命中说明列表不在阀限禁区那一屏，必须先归位再扫，不许直接朝一个方向盲滑",
        )
        node = _node(REWIND)
        self.assertEqual(node.get("recognition"), "DirectHit", "归位是动作节点，识别用 DirectHit")
        self.assertEqual(node.get("action"), "Custom")
        self.assertEqual(node.get("custom_action"), "ui_swipe")
        self.assertEqual(
            node.get("custom_action_param"),
            {"preset": REWIND_PRESET},
            "手势几何/到端判据都在 ui_common，JSON 只许引用预设名",
        )
        self.assertEqual(node.get("post_delay"), 800, "归位后要等轮播停住再找卡")
        self.assertEqual(node.get("next"), [PROBE], "归位完先找一次卡（左端帧上卡就在眼前）")
        self.assertEqual(node.get("on_error"), [SWEEP_END], "归位失效也要落到明确出口")

    def test_probe_loops_back_to_card_or_sweep_gate(self):
        node = self.data[PROBE]
        reco = _reco(node)
        self.assertEqual(reco.get("type"), "OCR")
        self.assertEqual(reco.get("expected"), ["活动探索"])
        self.assertEqual(
            node.get("next"),
            [CARD, COUNT_GATE],
            "滑完每一屏都要重新找卡；找不到才进计数闸决定还能不能继续滑",
        )
        self.assertEqual(
            node.get("on_error"),
            [SWEEP_END],
            "扫 next 超时（= 计数闸预算用尽）必须是明确出口，不许留着裸超时",
        )
        self.assertIsInstance(node.get("timeout"), int, "判据二次 的扫 next 预算必须是显式整数")

    def test_sweep_gate_has_termination(self):
        node = _node(COUNT_GATE)
        self.assertEqual(node.get("recognition"), "DirectHit")
        self.assertEqual(node.get("action"), "DoNothing", "计数闸只做预算判定，不许有副作用")
        self.assertIsInstance(node.get("max_hit"), int, "计数闸必须有 Termination（max_hit）")
        self.assertEqual(node.get("max_hit"), SWEEP_BUDGET, "归位后最多扫 %d 屏" % SWEEP_BUDGET)
        self.assertGreaterEqual(node["max_hit"], 1, "max_hit 必须为正，否则等于一次滑动都不许做")
        self.assertEqual(node.get("next"), [SWIPE], "还有预算就再滑一屏")
        self.assertEqual(node.get("on_error"), [SWEEP_END], "闸自身出问题也要落到明确出口")
        self.assertNotIn(COUNT_GATE, _exits(node), "计数闸不许自环（自环必须靠 max_hit 兜底，这里不需要）")

    def test_right_swipe_uses_verified_preset_and_next_probe(self):
        node = self.data[SWIPE]
        self.assertEqual(node.get("recognition"), "DirectHit")
        self.assertEqual(node.get("action"), "Custom")
        self.assertEqual(node.get("custom_action"), "ui_swipe")
        self.assertEqual(
            node.get("custom_action_param"),
            {"preset": SWIPE_PRESET},
            "扫描必须要求「看得见的位移」：手势被吞时 slow_left 会静默通过（P-144 同款假成功）",
        )
        self.assertEqual(node.get("post_delay"), 800, "滑完等轮播停住再找卡")
        self.assertEqual(node.get("next"), [PROBE], "每滑一屏都要重新找卡")
        self.assertEqual(node.get("on_error"), [SWEEP_END], "位移判无效 → 明确出口，不许静默继续")

    def test_only_two_swipe_sites(self):
        swipes = [
            name
            for name, node in self.data.items()
            if isinstance(node, dict) and node.get("custom_action") == "ui_swipe"
        ]
        self.assertEqual(
            sorted(swipes), sorted([REWIND, SWIPE]),
            "一次进页只许这两个手势入口（归位 / 扫描），多出来的滑动等于预算失控",
        )

    def test_sweep_budget_covers_the_carousel(self):
        spec = _preset(SWIPE_PRESET)
        step = abs(int(spec["end"][0]) - int(spec["begin"][0]))
        covered = SWEEP_BUDGET * step
        self.assertGreaterEqual(
            covered, MIN_SCREEN_SWEEPS * 252,
            "4 次滑动要能扫过整条列表（实测卡距 252–273px，视口约 5 张卡）",
        )
        rewind = _preset(REWIND_PRESET)
        rewind_step = abs(int(rewind["end"][0]) - int(rewind["begin"][0]))
        self.assertGreaterEqual(
            REWIND_BUDGET * rewind_step, 3 * SCREEN_W,
            "归位预算要够把列表从最右端拖回最左端（至少 3 屏行程）",
        )
        self.assertLessEqual(
            REWIND_BUDGET + SWEEP_BUDGET, TOTAL_SWIPE_BUDGET,
            "总滑次数必须有上限（任务里已经出现过 797s 才跑完的现场，别再叠预算）",
        )


# ---------------------------------------------------------------------------
# ② 预设几何（ui_common）
# ---------------------------------------------------------------------------


class PresetTests(unittest.TestCase):
    """归位预设：手指向右拖（露出左侧内容），到端即停，且不把「到端滑不动」判成失败。"""

    def test_rewind_drags_right_and_reuses_geometry(self):
        spec = _preset(REWIND_PRESET)
        base = _preset(SHARED_PRESET)
        bx, by = (int(v) for v in spec["begin"])
        ex, ey = (int(v) for v in spec["end"])
        self.assertLess(bx, ex, "归位必须是手指向右拖（露出左侧内容），方向反了就还是找不到卡")
        # 归位 = slow_left 的原路反走：起点就是 slow_left 的终点、终点就是 slow_left 的起点。
        # 这样卡行 y（430/435）与行程都只有一处来源，将来调 slow_left 时归位自动跟着走。
        self.assertEqual(
            [bx, by], [int(v) for v in base["end"]],
            "归位起点应等于 slow_left 的终点（同一行、同一行程，几何只存一处）",
        )
        self.assertEqual(
            [ex, ey], [int(v) for v in base["begin"]],
            "归位终点应等于 slow_left 的起点（几何只存一处）",
        )
        self.assertEqual(spec.get("duration"), base.get("duration"), "时长与 slow_left 一致")
        for x, y in ((bx, by), (ex, ey)):
            self.assertTrue(0 <= x <= SCREEN_W and 0 <= y <= SCREEN_H, "滑动手势越出屏幕：%r" % ((x, y),))

    def test_rewind_stops_at_the_end(self):
        spec = _preset(REWIND_PRESET)
        self.assertTrue(spec.get("stop_on_stable"), "必须「到端即停」：否则每次都白滑满 5 次")
        self.assertEqual(spec.get("repeat"), REWIND_BUDGET, "归位预算 %d 次" % REWIND_BUDGET)
        self.assertGreaterEqual(spec.get("repeat", 0), 2, "至少两次才可能触发 stop_on_stable")
        self.assertFalse(
            spec.get("require_move"),
            "归位不许要求位移：到左端后「再滑不动」是预期结果，不是失败（否则左端帧直接报错）",
        )

    def test_verified_preset_contract(self):
        spec = _preset(SWIPE_PRESET)
        base = _preset(SHARED_PRESET)
        self.assertTrue(spec.get("require_move"), "扫描必须要求位移")
        self.assertEqual(list(spec.get("diff_roi") or []), CARD_ROW_ROI, "位移取样限定卡行带（避开标题/进度条）")
        for key in ("begin", "end", "duration"):
            self.assertEqual(spec.get(key), base.get(key), "%s 必须复用 slow_left（坐标只存一处）" % key)
        self.assertAlmostEqual(_ui_common().SWIPE_MOVE_THRESHOLD, 6.0, places=3, msg="位移阈值被改动了")
        self.assertAlmostEqual(_ui_common().SWIPE_STABLE_THRESHOLD, 4.0, places=3, msg="稳定阈值被改动了")

    def test_unsupported_preset_would_fail_loudly(self):
        """ui_swipe 遇到未登记预设是 log.error + return False（不是静默 True）——本文件靠它兜底。"""
        source = UI_MASK.read_text(encoding="utf-8")
        self.assertIn("SWIPE_PRESETS", source, "ui_swipe 不再读 ui_common.SWIPE_PRESETS，契约变了")
        self.assertIn("ineffective", source, "位移判无效的分支不见了")


# ---------------------------------------------------------------------------
# ③ 空转留痕 + 图完整性
# ---------------------------------------------------------------------------


class LoudTraceTests(unittest.TestCase):
    """扫完没找到 / 次数用完：agent 日志里必须能一眼看出为什么没跑。"""

    def test_sweep_end_is_loud_and_reuses_existing_exit(self):
        node = _node(SWEEP_END)
        self.assertEqual(node.get("recognition"), "DirectHit", "出口节点不依赖识别（同帧必然到达）")
        self.assertEqual(node.get("action"), "Custom")
        self.assertEqual(node.get("custom_action"), "task_skip", "必须用既有留痕动作写一行 WARNING")
        param = node.get("custom_action_param") or {}
        reason = str(param.get("reason") or "")
        for word in ("阀限禁区", "活动探索", "本次不执行"):
            self.assertIn(word, reason, "留痕文案缺关键词 %r：%r" % (word, reason))
        self.assertIn(str(SWEEP_BUDGET), reason, "文案要写清扫了几屏（预算 %d）" % SWEEP_BUDGET)
        self.assertIn("归位", reason, "文案要写清扫描是从归位之后开始的")
        self.assertEqual(node.get("next"), [NO_PROGRESS], "留痕后走既有 无进度退出（不写完成记录）")
        self.assertNotIn("target", node, "留痕节点不许有副作用（不点击）")

    def test_attempts_note_is_loud(self):
        node = _node(ATTEMPTS_NOTE)
        self.assertEqual(node.get("recognition"), "DirectHit")
        self.assertEqual(node.get("custom_action"), "task_skip")
        reason = str((node.get("custom_action_param") or {}).get("reason") or "")
        self.assertIn("0/3", reason, "次数用完的出口要写明 0/3")
        self.assertIn("本次不执行", reason)
        self.assertEqual(node.get("next"), [ATTEMPTS_END], "留痕后照旧写完成记录（次数真的用完了）")

    def test_attempts_zero_goes_through_note(self):
        self.assertEqual(
            _node(NO_ATTEMPTS).get("next"), [ATTEMPTS_NOTE],
            "次数 0/3 的出口必须先留一行日志再写完成记录",
        )
        self.assertEqual(_node(ATTEMPTS_END).get("custom_action"), "task_memory_complete")

    def test_task_skip_action_registered(self):
        source = UI_MASK.read_text(encoding="utf-8")
        self.assertIn('@AgentServer.custom_action("task_skip")', source, "agent/ui_mask.py 里找不到 task_skip 注册")
        self.assertIn("log.warning", source, "task_skip 不再写 WARNING，留痕失效")


class GraphIntegrityTests(unittest.TestCase):
    """无悬空引用、节点名全仓唯一、每条路径都到得了明确出口。"""

    def setUp(self):
        self.data = _pipeline()
        self.index, self.duplicates = _all_nodes()

    def test_node_names_are_unique_repo_wide(self):
        self.assertEqual(self.duplicates, [], "节点名重复：同名节点在 MaaFW 里会互相覆盖")
        for name in NEW_NODES + MODIFIED_NODES:
            self.assertIn(name, self.index, "%r 不在全仓 pipeline 索引里" % name)
        self.assertEqual(len({name for name in NEW_NODES}), len(NEW_NODES))
        self.assertTrue(set(NEW_NODES).issubset(set(self.data)), "新节点必须落在 阀限禁区.json 里")

    def test_no_dangling_references(self):
        dangling = []
        for name, node in self.data.items():
            if not isinstance(node, dict):
                continue
            for target in _exits(node):
                if target not in self.index:
                    dangling.append((name, target))
        self.assertEqual(dangling, [], "next/on_error 指向了不存在的节点：%r" % (dangling,))

    def test_every_node_reachable_from_head(self):
        seen = set()
        queue = [HEAD]
        while queue:
            current = queue.pop()
            if current in seen or current not in self.data:
                continue
            seen.add(current)
            for target in _exits(self.data[current]):
                if target in self.data and target not in seen:
                    queue.append(target)
        unreachable = sorted(set(self.data) - seen)
        self.assertEqual(unreachable, [], "这些节点从链首到不了（改动留下的死节点）：%r" % (unreachable,))

    def test_self_loops_are_bounded(self):
        for name, node in self.data.items():
            if not isinstance(node, dict) or name not in _exits(node):
                continue
            with self.subTest(node=name):
                self.assertIsInstance(node.get("max_hit"), int, "%s 自环却没有 max_hit（无上限）" % name)
                self.assertGreater(node["max_hit"], 0)

    def test_scan_paths_end_at_an_explicit_exit(self):
        """三条失败路径都必须落到 扫描无果退出 / 无进度退出，不许悬空、不许静默成功。"""
        self.assertEqual(_node(REWIND).get("on_error"), [SWEEP_END])
        self.assertEqual(_node(SWIPE).get("on_error"), [SWEEP_END])
        self.assertEqual(_node(PROBE).get("on_error"), [SWEEP_END])
        self.assertEqual(_node(COUNT_GATE).get("on_error"), [SWEEP_END])
        self.assertEqual(_node(SWEEP_END).get("next"), [NO_PROGRESS])
        self.assertIn(HOME, _node(NO_PROGRESS).get("next") or [], "无进度退出 仍要回主页")
        # 回主页 / 明确失败都必须在全仓存在
        for target in (HOME, "子任务_点击返回"):
            self.assertIn(target, self.index, "%r 不存在，路径会断" % target)

    def test_no_extra_delays_on_new_nodes(self):
        for name in NEW_NODES + MODIFIED_NODES:
            node = _node(name)
            with self.subTest(node=name):
                self.assertNotIn("pre_delay", node, "%s 出现了额外延时 pre_delay" % name)
                self.assertNotIn("sleep", node, "%s 出现了 sleep" % name)


class RecognitionFrozenTests(unittest.TestCase):
    """本次只改「怎么滑」：卡片/锚点的 roi、expected、threshold 一字不许动。"""

    def test_card_recognition_frozen(self):
        node = _node(CARD)
        reco = _reco(CARD)
        self.assertEqual(reco.get("type"), "OCR")
        self.assertEqual(reco.get("roi"), [0, 175, 1280, 420])
        self.assertEqual(reco.get("expected"), ["巨蟹座", "阀限禁区", "阈限禁区", "阔限禁区"])
        self.assertEqual(reco.get("threshold"), 0.2)
        self.assertEqual(node.get("pre_wait_freezes"), {"time": 800, "threshold": 0.95})
        self.assertEqual(node.get("action"), {"type": "Click"})
        self.assertEqual(node.get("post_delay"), 2500)
        self.assertEqual(node.get("next"), ["阀限禁区_页判据"])

    def test_anchor_recognition_frozen(self):
        node = _node(ANCHOR)
        reco = _reco(ANCHOR)
        self.assertEqual(reco.get("type"), "OCR")
        self.assertEqual(reco.get("roi"), [430, 175, 830, 420])
        self.assertEqual(reco.get("expected"), ["永境战域", "冥世试炼", "拟真演训", "异态侵蚀", "末日战线"])
        self.assertEqual(reco.get("threshold"), 0.2)
        self.assertEqual(node.get("action"), "DoNothing")

    def test_memory_gate_untouched(self):
        node = _node(HEAD)
        self.assertEqual(node.get("custom_action"), "task_memory_gate")
        self.assertEqual(
            node.get("custom_action_param"),
            {"task": "ThresholdZone", "cooldown_minutes": 0, "daily_limit": 1, "refresh_hour": 10},
        )
        self.assertEqual(node.get("next"), ["阀限禁区_入口"])
        self.assertEqual(node.get("on_error"), ["阀限禁区_记忆跳过"])

    def test_battle_chain_untouched(self):
        for name in ("阀限禁区_战斗入口", "阀限禁区_页判据", "阀限禁区_次数判据", "阀限禁区_页识别失败"):
            self.assertIn(name, _pipeline(), "战斗链路/页面判据节点被删了：%s" % name)
        self.assertEqual(
            _node("阀限禁区_页判据").get("next"),
            ["阀限禁区_次数判据", "阀限禁区_无次数", "阀限禁区_活动已结束", "阀限禁区_页标题"],
        )


# ---------------------------------------------------------------------------
# ④ 真帧回归（离线 OCR）
# ---------------------------------------------------------------------------


class FixtureProvenanceTests(unittest.TestCase):
    def test_frames_registered_with_sha256(self):
        for name, expected in FIXTURE_SHA256.items():
            path = FIXTURE_DIR / name
            self.assertTrue(path.is_file(), "缺帧：%s（从 dist/B/screenshots 复制，见该目录 README）" % path)
            with self.subTest(frame=name):
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                self.assertEqual(digest, expected, "%s 内容与登记不一致（换帧请同步 README/测试）" % name)
                self.assertEqual(_png_size(path), (SCREEN_W, SCREEN_H), "%s 必须是 1280x720" % name)

    def test_readme_documents_both_frames(self):
        readme = FIXTURE_DIR / "README.md"
        self.assertTrue(readme.is_file(), "fixtures 缺 README.md（来源/时间/界面要写清楚）")
        text = readme.read_text(encoding="utf-8")
        for name, digest in FIXTURE_SHA256.items():
            self.assertIn(name, text, "README 没登记 %s" % name)
            self.assertIn(digest[:16], text, "README 没登记 %s 的 sha256" % name)


class FrameRegressionTests(unittest.TestCase):
    """右端帧读不到卡（负样本）、左端帧读得到（正样本），判据用管线里同一个 ROI/阈值。"""

    def test_right_end_frame_has_no_threshold_card(self):
        """205710-697.png：列表停在右端，视口里只有别家的卡 —— 这是当时的 miss 现场。"""
        card = _reco(CARD)
        roi = card["roi"]
        rows = _harness().rows(FRAME_RIGHT, roi)
        texts = _texts(rows)
        self.assertTrue(texts, "右端帧 OCR 一行都没读出来，帧/ROI 有问题")
        for keyword in card["expected"]:
            with self.subTest(keyword=keyword):
                self.assertIsNone(_find_row(rows, keyword), "右端帧不该读到阀限禁区的卡名：%r" % (texts,))
        # 同一帧上确实有别的活动卡 ⇒ 证明 OCR 在跑，也证明「锚点命中但没卡」这个现场成立
        hits = [word for word in RIGHT_END_CARDS if _find_row(rows, word)]
        self.assertGreaterEqual(len(hits), 3, "右端帧上应至少读到 3 张别家卡，实得 %r" % (texts,))

    def test_right_end_frame_hits_anchor(self):
        """首屏锚点命中 ⇒ 旧链路就是从这里开始「只朝右滑 1 次」的，这条路径必须能进归位。"""
        anchor = _reco(ANCHOR)
        rows = _harness().rows(FRAME_RIGHT, anchor["roi"])
        hits = [word for word in anchor["expected"] if _find_row(rows, word)]
        self.assertTrue(hits, "右端帧连首屏锚点都不命中：现场与取证不一致，先核对帧")

    def test_left_end_frame_shows_the_card(self):
        """210600-405.png：列表停在最左端，阀限禁区 就在眼前（这次真打了 3 场）。"""
        card = _reco(CARD)
        rows = _harness().rows(FRAME_LEFT, card["roi"])
        row = None
        for keyword in card["expected"]:
            row = _find_row(rows, keyword)
            if row is not None:
                break
        self.assertIsNotNone(row, "左端帧读不到阀限禁区卡名（texts=%r）" % (_texts(rows),))
        self.assertGreaterEqual(
            float(row.get("score") or 0.0), MIN_SCORE,
            "卡名分数过低（真机把「阈」读成「阀」，实测 0.8214）：%r" % (row,),
        )
        self.assertGreaterEqual(
            float(row.get("score") or 0.0), float(card["threshold"]),
            "分数低于管线阈值 ⇒ 线上也读不到，阈值口径和现场不符：%r" % (row,),
        )
        self.assertTrue(_box_in_roi(row["box"], card["roi"]), "命中框跑出卡片 ROI：%r" % (row,))

    def test_left_end_frame_hits_anchor_too(self):
        anchor = _reco(ANCHOR)
        rows = _harness().rows(FRAME_LEFT, anchor["roi"])
        self.assertIsNotNone(_find_row(rows, "永境战域"), "左端帧的首屏锚点应命中（永境战域 金框那张）")


if __name__ == "__main__":
    unittest.main(verbosity=2)
