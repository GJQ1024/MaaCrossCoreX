"""P-130 契约测试：深塔计划「活动卡不在首屏」时的找卡链不许死锁，也不许静默成功。

背景（2026-11-20 起）：深塔计划任务从「出击 → 活动探索」进页后，只在单帧单 ROI 里找一次
「深塔计划」卡名；142708 帧那张卡中心≈1354（视口外）⇒ 读不到。旧链路把
深塔计划_活动卡左滑（ui_swipe slow_left）和 深塔计划_活动卡未找到 都挂在 活动卡.next 里，
而 MaaFW 只在「当前节点扫 next 超时」或「动作失败」时才走 on_error ⇒ 卡名不命中时两条出口
都不可达，父节点 深塔计划_已在活动探索页 等满 20s 默认 reco_timeout 后整任务失败（可达性死锁）。

修法（本文件把五件事钉住，防止回退）：
  1. 活动卡.next 只留 [深塔计划_入口]（点完立即命中的 DirectHit），滑动出口全部改走 on_error；
  2. 显式复查链 锚点 → 活动卡 →左滑1→ 复查1 →左滑2→ 复查2 →未找到，两级滑动各带 on_error，
     不依赖任何 DirectHit 分流器（旧提案的 深塔计划_判据1/2/3 被否）；
  3. 卡行锚点带 pre_wait_freezes 400ms/0.95，防「锚点已画、卡行未画完」白滑一次；
  4. 两次滑动仍读不到卡 ⇒ 活动卡未找到 用 Custom mainstory abort 明确失败，不许以正常完成收尾；
  5. 「标题已认、结构卡名一条没读到」⇒ 锚点未就绪 abort（页面未渲染就不许盲滑），
     且 已在活动探索页 / 锚点 两个 timeout 收紧到 4000ms（实测 OCR 424–719ms，6–9 倍余量），
     最坏路径「进页→点卡完成」按实测分项 = 12.45s + 点击后 2.5s = 14.95s < 20s。
  6. （P-144）两处滑动改用 slow_left_verified 预设：滑完必须在卡行带内测到位移（frame_diff_roi），
     位移 < SWIPE_MOVE_THRESHOLD ⇒ ui_swipe 返回 False ⇒ 走 左滑1.on_error（→ 左滑2 → 未找到 abort）。
     实机现场「起点 (1100,430) 落在卡行留白上 ⇒ 手势被吞 ⇒ frame_diff=0.000」以前会 return True
     （动作成功但零状态变化），现在必须判成无效，且不许用加延时/放宽阈值来让它「过」。

跑法（不需要 maa 包，纯 JSON 契约）：

    cd D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework
    D:/Trae-CN/MAA/sandbox/venv/Scripts/python.exe -m unittest tools.test_shenta_card_scan -v
"""

from __future__ import annotations

import importlib
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "活动-深塔计划.json"

CONFIG_KEY = "$__mpe_config_活动-深塔计划"
ENTRY = "深塔计划_入口"
PAGE_TITLE = "深塔计划_已在活动探索页"
ANCHOR = "深塔计划_活动探索页锚点"
ANCHOR_NOT_READY = "深塔计划_锚点未就绪"  # 标题已认但结构卡名一条没读到 ⇒ 不盲滑，直接 abort
CARD = "深塔计划_活动卡"
SWIPE1 = "深塔计划_活动卡左滑1"
PROBE1 = "深塔计划_活动卡复查1"
SWIPE2 = "深塔计划_活动卡左滑2"
PROBE2 = "深塔计划_活动卡复查2"
NOT_FOUND = "深塔计划_活动卡未找到"
OLD_SWIPE = "深塔计划_活动卡左滑"  # 旧节点：不可达，已被 左滑1 取代

SWIPES = [SWIPE1, SWIPE2]
CARD_PROBES = [CARD, PROBE1, PROBE2]  # 三处「读卡名」的节点，没命中时只能走 on_error
NEW_NODES = [ANCHOR, ANCHOR_NOT_READY, SWIPE1, SWIPE2, PROBE1, PROBE2]
# 需要 timeout 的新节点：timeout 是「本节点扫自己 next 的预算」（PipelineTask.cpp:154-158），
# 无 next 的终端 abort 节点（锚点未就绪 / 活动卡未找到）设了也没有作用，故与既有先例一致不设。
NEW_TIMED_NODES = [ANCHOR, SWIPE1, SWIPE2, PROBE1, PROBE2]
MODIFIED_NODES = [PAGE_TITLE, CARD, NOT_FOUND]
REMOVED_NODES = [OLD_SWIPE]

# 「一次卡名都没读到」时的现场顺序（锚点命中后等卡超时 → 滑 → 复查 → 再滑 → 再复查 → 放弃）
MISS_CHAIN = [
    ENTRY,
    PAGE_TITLE,
    ANCHOR,
    CARD,
    SWIPE1,
    PROBE1,
    SWIPE2,
    PROBE2,
    NOT_FOUND,
]

# any-of 正则：两对变体都收（实帧文本是「后角色恢复」「闽限禁区」），多收变体不增加风险
ANCHOR_EXPECTED = [
    "后关闭",
    "后恢复",
    "后角色恢复",
    "永境战域",
    "香川大典",
    "闵限禁区",
    "闽限禁区",
    "历战试炼",
    "末日战线",
]
CARD_ROI = [0, 470, 1280, 64]
ANCHOR_ROI = [0, 180, 1280, 360]
TITLE_ROI = [560, 70, 240, 50]

EXPECTED_NODE_COUNT = 20  # 19 个业务节点 + 1 个 MPE 配置键
EXPECTED_NODES = {
    CONFIG_KEY,
    "深塔计划_任务",
    ENTRY,
    "深塔计划_首页出击",
    "深塔计划_出击页活动探索入口",
    PAGE_TITLE,
    ANCHOR,
    ANCHOR_NOT_READY,
    CARD,
    SWIPE1,
    PROBE1,
    SWIPE2,
    PROBE2,
    NOT_FOUND,
    "深塔计划_已在楼层页",
    "深塔计划_详情已开",
    "深塔计划_点开第1层",
    "深塔计划_已到详情",
    "深塔计划_回主界面",
    "深塔计划_任务完成",
}


# ---------------------------------------------------------------------------
# P-144：滑动「执行了但没动」必须判成失败（而不是 success）
# ---------------------------------------------------------------------------

AGENT_DIR = ROOT / "agent"
SWIPE_PRESET = "slow_left_verified"  # 深塔两处滑动改用的预设（require_move=True）
SHARED_SWIPE_PRESET = "slow_left"  # 另外 3 个任务共用的预设，P-144 本轮不动（爆炸半径）
CARD_ROW_ROI = [0, 200, 1280, 400]  # 卡行带：卡面 228~588、卡名 470~534，避开标题栏 0~180
CARD_ROW_TOP, CARD_ROW_BOTTOM = 228, 588
BLANK_START_X = 900  # 实机现场：卡只铺到 x≈900，右侧留白
# 实机证据（.tmp/p130-live/swipe-events.jsonl）：真位移 13.169、无效 0.000
OBSERVED_MOVED_DIFF = 13.169
OBSERVED_STUCK_DIFF = 0.0
OTHER_SLOW_LEFT_FILES = {
    "香川大典": ROOT / "assets" / "resource" / "pipeline" / "base" / "活动-香川大典.json",
    "末日战线": ROOT / "assets" / "resource" / "pipeline" / "base" / "末日战线.json",
    "通用": ROOT / "assets" / "resource" / "pipeline" / "base" / "通用.json",
    # P-234：阀限禁区 已按「归位+多屏扫描」切到 slow_left_verified（见 tools/test_threshold_zone_scan.py），
    # 故从本表移出；这里只守 P-144 当时未动的三个消费者。
}

try:  # 像素级判据要 numpy；纯 JSON 契约测试不依赖它
    import numpy as np
except Exception:  # pragma: no cover - 缺 numpy 时像素用例 skip
    np = None

NEED_NUMPY = unittest.skipUnless(np is not None, "缺 numpy，跳过像素级位移判据用例")


def _agent_dir_on_path():
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))


def _ui_common():
    """真实 agent/ui_common.py（判据/阈值/预设的唯一来源）。"""
    _agent_dir_on_path()
    import ui_common

    return ui_common


_UI_MASK = None


def _module_with(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def _load_ui_mask():
    """用假的 maa 包导入真实 agent/ui_mask.py，拿到 UiSwipeAction（不连设备）。"""
    global _UI_MASK
    if _UI_MASK is not None:
        return _UI_MASK
    _agent_dir_on_path()

    class _FakeAgentServer:
        actions = {}
        recognitions = {}

        @classmethod
        def custom_action(cls, name):
            def _register(obj):
                cls.actions[name] = obj
                return obj

            return _register

        @classmethod
        def custom_recognition(cls, name):
            def _register(obj):
                cls.recognitions[name] = obj
                return obj

            return _register

    class _StubContext:
        pass

    class _StubCustomAction:
        class RunArg:  # noqa: N801 - 对齐 maa 的嵌套类名
            pass

    class _StubCustomRecognition:
        class AnalyzeArg:  # noqa: N801
            pass

    stubs = {
        "maa": _module_with("maa"),
        "maa.agent": _module_with("maa.agent"),
        "maa.agent.agent_server": _module_with("maa.agent.agent_server", AgentServer=_FakeAgentServer),
        "maa.context": _module_with("maa.context", Context=_StubContext),
        "maa.custom_action": _module_with("maa.custom_action", CustomAction=_StubCustomAction),
        "maa.custom_recognition": _module_with("maa.custom_recognition", CustomRecognition=_StubCustomRecognition),
    }
    stubs["maa"].agent = stubs["maa.agent"]
    stubs["maa"].custom_action = stubs["maa.custom_action"]
    stubs["maa"].custom_recognition = stubs["maa.custom_recognition"]
    stubs["maa"].context = stubs["maa.context"]
    stubs["maa.agent"].agent_server = stubs["maa.agent.agent_server"]

    saved = {name: sys.modules.get(name) for name in stubs}
    try:
        sys.modules.update(stubs)
        if "ui_mask" in sys.modules:
            module = sys.modules["ui_mask"]
        else:
            module = importlib.import_module("ui_mask")
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    _UI_MASK = module
    return module


def _has_image_writer():
    for name in ("cv2", "PIL"):
        try:
            __import__(name)
            return True
        except Exception:
            continue
    return False


def _frame(card_right=BLANK_START_X, shift=0):
    """合成一帧 1280x720 活动探索页：卡行只铺到 card_right（右侧留白），shift>0 表示卡行整体横移。

    几何取自实机帧 .tmp/shenta_evidence/shenta_card_20261120_235716.png：
    标题栏 y≈70-110、进度条 y≈160-180、卡行 y≈228-588、卡名带 y≈470-534。
    """
    frame = np.full((720, 1280, 3), 18, dtype=np.uint8)
    frame[70:120, 300:900] = 200  # 标题「活动探索」
    frame[160:180, 20:1260] = 120  # 顶部进度条（会随进度变化）
    row = frame[CARD_ROW_TOP:CARD_ROW_BOTTOM]
    for x0, x1, level in ((30, 280, 90), (280, 530, 60), (530, 790, 150), (790, card_right, 45)):
        if x1 > x0:
            row[:, x0:x1] = level
    row[470 - CARD_ROW_TOP:534 - CARD_ROW_TOP, 30:card_right:60] = 235  # 卡名带
    if shift:
        row[:, :] = np.roll(row, shift, axis=1)
    return frame


class _FakeWait:
    def __init__(self, value=None):
        self._value = value

    def wait(self):
        return self

    def get(self):
        return self._value


class _FakeController:
    def __init__(self, frames, swipes):
        self._frames = list(frames)
        self.swipes = swipes

    def post_screencap(self):
        frame = self._frames.pop(0) if len(self._frames) > 1 else self._frames[0]
        return _FakeWait(frame)

    def post_swipe(self, x1, y1, x2, y2, duration):
        self.swipes.append((int(x1), int(y1), int(x2), int(y2), int(duration)))
        return _FakeWait(None)


class _FakeTasker:
    def __init__(self, controller):
        self.controller = controller


class _FakeContext:
    def __init__(self, controller):
        self.tasker = _FakeTasker(controller)


class _FakeArgv:
    def __init__(self, param):
        self.custom_action_param = param
        self.custom_recognition_param = None


class _FakeDiag:
    """接住 diag.fail（约定：动作 return False 之前必须调用）。"""

    def __init__(self):
        self.fail_calls = []

    def fail(self, cond, actual, expect=None, frame=None, step=None):
        if cond:
            self.fail_calls.append({"actual": actual, "expect": expect, "frame": frame, "step": step})
        return False

    def judge(self, *args, **kwargs):
        return True

    def stage(self, *args, **kwargs):
        return None

    def notify(self, *args, **kwargs):
        return None


def _pipeline():
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def _exits(node):
    """节点的全部图边：next + on_error，统一成 list。"""
    out = []
    for key in ("next", "on_error"):
        value = node.get(key)
        if value is None:
            continue
        out.extend(value if isinstance(value, list) else [value])
    return [x for x in out if not str(x).startswith("[")]


def _miss_only_edges(name, node):
    """模拟「一次卡名都没读到」的现场：读卡节点只许走 on_error，其余节点正常两条出口都算。"""
    if name in CARD_PROBES:
        value = node.get("on_error")
        if value is None:
            return []
        return [value] if isinstance(value, str) else list(value)
    return _exits(node)


def _miss_path(data):
    """从入口 BFS 到 未找到 的路径（读卡节点按 miss 语义展开）。返回节点列表，不可达返回 None。

    miss 语义：读卡节点（活动卡/复查1/复查2）在「一次卡名都没读到」的现场不可能走 next（那是点卡
    成功后去入口），只能走 on_error；其余节点两条出口都算。
    """
    parent = {ENTRY: None}
    queue = [ENTRY]
    while queue:
        cur = queue.pop(0)
        if cur == NOT_FOUND:
            path = []
            while cur is not None:
                path.append(cur)
                cur = parent[cur]
            return list(reversed(path))
        node = data.get(cur)
        if node is None:
            continue
        for nxt in _miss_only_edges(cur, node):
            if nxt in parent or nxt not in data:
                continue
            parent[nxt] = cur
            queue.append(nxt)
    return None


class ShentaCardScanReachabilityTests(unittest.TestCase):
    """① 活动卡.next 不许再挂滑动/未找到；② 一次卡名都没读到也能走到 未找到。"""

    def test_card_next_has_no_swipe_exit(self):
        data = _pipeline()
        card = data[CARD]
        self.assertEqual(card.get("next"), [ENTRY], "活动卡.next 只许留点卡成功后的入口")
        for swipe in SWIPES + [OLD_SWIPE]:
            self.assertNotIn(swipe, card.get("next") or [], f"活动卡.next 又挂回了 {swipe}")
        self.assertEqual(card.get("on_error"), [SWIPE1], "活动卡 读不到/点不动时要转第一次左滑")

    def test_old_swipe_node_is_gone_and_unreferenced(self):
        data = _pipeline()
        self.assertNotIn(OLD_SWIPE, data, "不可达的旧节点 活动卡左滑 应已删除")
        for name, node in data.items():
            if name == CONFIG_KEY:
                continue
            with self.subTest(node=name):
                self.assertNotIn(OLD_SWIPE, _exits(node), f"{name} 还引用着已删除的 {OLD_SWIPE}")

    def test_abort_reachable_without_any_card_hit(self):
        data = _pipeline()
        path = _miss_path(data)
        self.assertIsNotNone(path, "一次卡名都没读到时走不到 活动卡未找到 ⇒ 可达性死锁又回来了")
        self.assertEqual(path[-1], NOT_FOUND, f"miss 路径必须以明确失败收尾：{path}")
        for name in (SWIPE1, SWIPE2):
            self.assertIn(name, path, f"miss 路径漏了 {name}：{path}")

        # 现场顺序：锚点 → 活动卡（读不到）→ 左滑1 → 复查1 → 左滑2 → 复查2 → 未找到。
        # 每一跳都必须是被允许的 miss 出口（读卡节点的 next 是「命中后要点卡」，现场走不到）。
        for cur, nxt in zip(MISS_CHAIN, MISS_CHAIN[1:]):
            with self.subTest(hop=f"{cur} → {nxt}"):
                self.assertIn(cur, data, f"节点不存在：{cur}")
                self.assertIn(nxt, data, f"节点不存在：{nxt}")
                allowed = _miss_only_edges(cur, data[cur])
                self.assertIn(nxt, allowed, f"{cur} 在 miss 现场走不到 {nxt}（允许：{allowed}）")

    def test_miss_chain_never_advances_through_a_card_hit(self):
        data = _pipeline()
        for cur, nxt in zip(MISS_CHAIN, MISS_CHAIN[1:]):
            if cur in CARD_PROBES and nxt == ENTRY:
                self.fail(f"{cur} 在 miss 现场靠 next 去了 入口，等于「点了就算成功」")

    def test_on_error_chain_wiring(self):
        data = _pipeline()
        self.assertEqual(data[ANCHOR].get("on_error"), [SWIPE1], "锚点等不到卡名 ⇒ 左滑1")
        self.assertEqual(data[CARD].get("on_error"), [SWIPE1], "活动卡 点不动 ⇒ 左滑1")
        self.assertEqual(data[SWIPE1].get("next"), [PROBE1], "左滑1 之后必须复查1")
        self.assertEqual(data[SWIPE1].get("on_error"), [SWIPE2], "复查1 没命中（扫 next 超时记在左滑1 上）⇒ 左滑2")
        self.assertEqual(data[PROBE1].get("on_error"), [SWIPE2], "复查1 点不动 ⇒ 左滑2")
        self.assertEqual(data[SWIPE2].get("next"), [PROBE2], "左滑2 之后必须复查2")
        self.assertEqual(data[SWIPE2].get("on_error"), [NOT_FOUND], "复查2 没命中 ⇒ 未找到")
        self.assertEqual(data[PROBE2].get("on_error"), [NOT_FOUND], "复查2 点不动 ⇒ 未找到")
        for probe in CARD_PROBES:
            self.assertEqual(data[probe].get("next"), [ENTRY], f"{probe} 命中卡后只许去入口")


class ShentaCardScanNoDispatcherTests(unittest.TestCase):
    """③ 链路上不许出现「DirectHit + 多出口试探」的分流器（旧提案 判据1/2/3 被否）。"""

    def test_no_judgement_nodes(self):
        data = _pipeline()
        for name in data:
            self.assertNotRegex(name, r"判据[0-9]", f"{name} 是被否掉的 DirectHit 分流器写法")

    def test_chain_direct_hit_nodes_are_action_or_terminal(self):
        data = _pipeline()
        path = _miss_path(data)
        self.assertIsNotNone(path, "miss 路径不可达，先修 ①")
        for name in path:
            node = data[name]
            if node.get("recognition") != "DirectHit":
                continue
            if name == ENTRY:
                continue  # 任务入口是既有节点（next 列表按顺序试探页面状态），不属于本次分流器禁令
            with self.subTest(node=name):
                is_action = node.get("action") == "Custom" and node.get(
                    "custom_action"
                ) in ("ui_swipe", "mainstory")
                if is_action:
                    self.assertLessEqual(len(node.get("next") or []), 1, f"{name} 动作节点只许一个后继")
                    self.assertLessEqual(len(node.get("on_error") or []), 1, f"{name} 动作节点只许一个失败出口")
                else:
                    self.assertFalse(node.get("next"), f"{name} 是无出口终止节点，不许挂下一挑")
                    self.assertFalse(node.get("on_error"), f"{name} 是无出口终止节点，不许挂兜底")


class ShentaCardScanFailClosedTests(unittest.TestCase):
    """④ 找不到卡不许 DoNothing 静默成功，必须 abort 且文案写清「横向滑动」。"""

    def test_not_found_is_visible_abort(self):
        node = _pipeline()[NOT_FOUND]
        self.assertEqual(node.get("recognition"), "DirectHit")
        self.assertEqual(node.get("action"), "Custom")
        self.assertEqual(node.get("custom_action"), "mainstory")
        param = node.get("custom_action_param") or {}
        self.assertEqual(param.get("operation"), "abort", "未找到 必须走 abort，不许正常完成")
        self.assertIn("横向滑动", param.get("reason", ""), "失败原因要写明「两次完整横向滑动后仍未读到卡」")
        self.assertIn("深塔计划", param.get("reason", ""), "失败原因要点名是哪张卡")
        self.assertFalse(node.get("next"), "失败节点后面不许再挂兜底 next")
        self.assertFalse(node.get("on_error"), "失败节点不许再挂 on_error")
        focus = node.get("focus", "")
        self.assertIn("明确失败", focus, "focus 要写清这是明确失败")
        self.assertIn("不许以正常完成收尾", focus, "focus 要禁止静默成功")
        self.assertIn("不许据此自动判定活动下线", focus, "focus 要禁止据此判定活动结束")


class ShentaCardScanTimingTests(unittest.TestCase):
    """⑤ §5 交付一致性：锚点带 pre_wait_freezes + timeout，其余新节点补 timeout。"""

    def test_anchor_waits_for_stable_card_row(self):
        node = _pipeline()[ANCHOR]
        self.assertEqual(node.get("recognition"), "OCR")
        self.assertEqual(node.get("expected"), ANCHOR_EXPECTED, "锚点 expected 与口径不一致")
        self.assertEqual(node.get("roi"), ANCHOR_ROI)
        self.assertEqual(node.get("threshold"), 0.5)
        self.assertEqual(node.get("action"), "DoNothing")
        self.assertEqual(
            node.get("pre_wait_freezes"),
            {"time": 400, "threshold": 0.95},
            "锚点必须等卡行画完（防白滑一次把深塔卡滑出视野）",
        )
        self.assertEqual(node.get("timeout"), 4000, "锚点 timeout 应是 4000（等卡名出现的预算，实测 463–540ms）")

    def test_all_new_nodes_have_timeout(self):
        data = _pipeline()
        for name in NEW_TIMED_NODES:
            with self.subTest(node=name):
                self.assertIsInstance(data[name].get("timeout"), int, f"{name} 缺 timeout")
        self.assertEqual(data[PAGE_TITLE].get("timeout"), 4000, "已在活动探索页 的 timeout 应是 4000（等锚点出现的预算）")
        for name in CARD_PROBES:
            self.assertEqual(data[name].get("timeout"), 3000, f"{name} 的 timeout 应是 3000")
        for name in SWIPES:
            self.assertEqual(data[name].get("timeout"), 3000, f"{name} 的 timeout 应是 3000")

    def test_title_and_card_thresholds_are_tightened(self):
        data = _pipeline()
        self.assertEqual(data[PAGE_TITLE].get("threshold"), 0.5, "标题阈值 0.2→0.5 是加严，别退回 0.2")
        self.assertEqual(data[PAGE_TITLE].get("roi"), TITLE_ROI, "标题 ROI 已被实帧验证，别改")
        for name in CARD_PROBES:
            with self.subTest(node=name):
                self.assertEqual(data[name].get("threshold"), 0.5, f"{name} 阈值应是 0.5")
                self.assertEqual(data[name].get("expected"), "深塔计划")
                self.assertEqual(data[name].get("roi"), CARD_ROI)


class ShentaCardScanSwipeTests(unittest.TestCase):
    """⑥ 滑动一律走 ui_common 的 slow_left_verified 预设、post_delay 800，不许加 sleep / 额外延时。"""

    def test_swipes_use_verified_slow_left_preset(self):
        data = _pipeline()
        for name in SWIPES:
            node = data[name]
            with self.subTest(node=name):
                self.assertEqual(node.get("recognition"), "DirectHit", "滑动是动作节点，识别用 DirectHit")
                self.assertEqual(node.get("action"), "Custom")
                self.assertEqual(node.get("custom_action"), "ui_swipe")
                self.assertEqual(
                    node.get("custom_action_param"),
                    {"preset": SWIPE_PRESET},
                    "滑动参数只许引用预设名（几何/判据都在 ui_common，JSON 不写坐标与阈值）",
                )
                self.assertEqual(node.get("post_delay"), 800, "post_delay 应为 800，不要加额外延时")

    def test_no_extra_sleep_anywhere(self):
        data = _pipeline()
        for name, node in data.items():
            if name == CONFIG_KEY:
                continue
            with self.subTest(node=name):
                self.assertNotIn("pre_delay", node, f"{name} 出现了额外延时 pre_delay")
                self.assertNotIn("sleep", node, f"{name} 出现了 sleep")


class ShentaCardScanPageGuardTests(unittest.TestCase):
    """页面未确认时不许盲滑：结构锚点一条没读到 ⇒ 锚点未就绪 abort，绝不滑。

    MaaFW 语义（PipelineTask.cpp:45 把「正在扫 next 的节点」当 pretask，:83-87 扫 next 超时取
    pretask.on_error）决定了失败出口挂在哪：「锚点自己没命中」触发的是 已在活动探索页.on_error，
    而 锚点.on_error 表示「锚点已命中、但它等的 活动卡 在 4000ms 内没出现」——那是卡序/卡位问题，
    页面渲染已被锚点命中确认，滑一次是安全的；若把 abort 挂到 锚点.on_error，深塔卡在屏外时第一次
    就中止，等于把 P-130 原样复现。所以 fail-closed 挂在「标题已认、结构没认」这个真实盲滑风险点上。
    """

    def test_page_unconfirmed_miss_aborts_without_swiping(self):
        data = _pipeline()
        node = data[ANCHOR_NOT_READY]
        self.assertEqual(node.get("recognition"), "DirectHit")
        self.assertEqual(node.get("action"), "Custom")
        self.assertEqual(node.get("custom_action"), "mainstory")
        param = node.get("custom_action_param") or {}
        self.assertEqual(param.get("operation"), "abort", "页面未确认必须 abort，不许继续")
        self.assertIn("活动探索", param.get("reason", ""), "原因要写明已读到活动探索标题")
        self.assertIn("结构锚点", param.get("reason", ""), "原因要写明结构锚点一条都没读到")
        self.assertIn("未做任何滑动", param.get("reason", ""), "原因要写明没做过滑动")
        self.assertFalse(node.get("next"), "abort 节点不许挂 next")
        self.assertFalse(node.get("on_error"), "abort 节点不许挂 on_error")
        focus = node.get("focus", "")
        self.assertIn("明确失败", focus)
        self.assertIn("不许盲滑", focus, "focus 要禁止在页面未确认时滑动")
        self.assertIn("不许以正常完成收尾", focus)

        # 真实盲滑风险点 = 标题已认、结构没认：已在活动探索页.on_error 必须直达 abort，且不许是滑动
        self.assertEqual(data[PAGE_TITLE].get("on_error"), [ANCHOR_NOT_READY], "页面未确认时必须 fail-closed")
        for swipe in SWIPES + [OLD_SWIPE]:
            self.assertNotIn(swipe, data[PAGE_TITLE].get("on_error") or [], "标题级的 miss 不许盲滑")

    def test_swipe_is_only_entered_from_a_page_confirmed_node(self):
        """滑动入口只许来自「本节点识别已命中」的节点；且它们自己就是页面确认者。"""
        data = _pipeline()
        into_swipe1 = {n for n, node in data.items() if n != CONFIG_KEY and SWIPE1 in _exits(node)}
        into_swipe2 = {n for n, node in data.items() if n != CONFIG_KEY and SWIPE2 in _exits(node)}
        self.assertEqual(into_swipe1, {ANCHOR, CARD}, f"能进第一次滑动的只许是 锚点/活动卡，实际 {into_swipe1}")
        self.assertEqual(into_swipe2, {SWIPE1, PROBE1}, f"能进第二次滑动的只许是 左滑1/复查1，实际 {into_swipe2}")
        # 锚点作为滑动入口的前提：它自己命中就代表卡行结构已出现（有冻结等待 + 结构 expected）
        anchor = data[ANCHOR]
        self.assertEqual(anchor.get("pre_wait_freezes"), {"time": 400, "threshold": 0.95})
        self.assertGreaterEqual(len(anchor.get("expected") or []), 3, "锚点必须有结构卡名判据才算页面确认")


class ShentaCardScanInventoryTests(unittest.TestCase):
    """⑦ 新/改节点数与预计一致，且新节点都带 next_doc 与画布坐标。"""

    def test_node_inventory_matches_plan(self):
        data = _pipeline()
        self.assertEqual(set(data), EXPECTED_NODES, "节点集合与本次改动清单不一致")
        self.assertEqual(len(data), EXPECTED_NODE_COUNT, f"顶层键应是 {EXPECTED_NODE_COUNT} 个")
        for name in NEW_NODES + MODIFIED_NODES:
            with self.subTest(node=name):
                self.assertIn(name, data)
        for name in REMOVED_NODES:
            self.assertNotIn(name, data, f"{name} 应已删除")
        self.assertEqual(len(NEW_NODES), 6, "本次新增 6 个节点：锚点 / 锚点未就绪 / 左滑1 / 复查1 / 左滑2 / 复查2")
        self.assertEqual(len(MODIFIED_NODES), 3, "本次修改 3 个节点：已在活动探索页 / 活动卡 / 未找到")

    def test_new_nodes_carry_doc_and_position(self):
        data = _pipeline()
        for name in NEW_NODES + MODIFIED_NODES:
            node = data[name]
            with self.subTest(node=name):
                self.assertGreaterEqual(
                    len(node.get("next_doc", "")), 40, f"{name} 缺 next_doc（要写为什么这样连/几何依据/预算）"
                )
                code = node.get("$__mpe_code") or {}
                position = code.get("position") or {}
                self.assertIsInstance(position.get("x"), int, f"{name} 丢了 $__mpe_code.position.x")
                self.assertIsInstance(position.get("y"), int, f"{name} 丢了 $__mpe_code.position.y")


class ShentaCardScanSwipeEvidenceContractTests(unittest.TestCase):
    """⑧ P-144：滑动节点必须要求「看得见的位移」，无效时走既有失败分支（不新增分流器/兜底节点）。"""

    def test_verified_preset_requires_move_and_reuses_geometry(self):
        common = _ui_common()
        self.assertIn(SWIPE_PRESET, common.SWIPE_PRESETS, "预设未登记 ⇒ pipeline 引用了不存在的判据")
        spec = common.SWIPE_PRESETS[SWIPE_PRESET]
        base = common.SWIPE_PRESETS[SHARED_SWIPE_PRESET]
        self.assertTrue(spec.get("require_move"), "深塔的滑动必须要求位移，否则还是「滑了没动也报成功」")
        for key in ("begin", "end", "duration", "repeat"):
            with self.subTest(key=key):
                self.assertEqual(spec.get(key), base.get(key), f"{key} 必须复用 slow_left（坐标只存一处）")
        self.assertEqual(spec.get("diff_roi"), CARD_ROW_ROI, "位移取样必须限定卡行带")

    def test_diff_roi_covers_card_name_band_and_skips_top_bar(self):
        roi = _ui_common().SWIPE_PRESETS[SWIPE_PRESET]["diff_roi"]
        x, y, w, h = roi
        self.assertEqual((x, w), (0, 1280), "横向要覆盖整行（卡从任意位置滑进来都看得见）")
        self.assertLessEqual(y, CARD_ROW_TOP, f"ROI 上沿 {y} 没盖住卡行顶 {CARD_ROW_TOP}")
        self.assertGreaterEqual(y + h, 534, "ROI 下沿要盖住卡名带（y≈470-534）")
        self.assertGreaterEqual(y, 180, "ROI 不许伸进标题栏（倒计时/进度条会变，会伪造成位移）")
        self.assertLessEqual(y + h, 720, "ROI 不许越出画面")

    def test_ineffective_swipe_reuses_existing_failure_branch(self):
        data = _pipeline()
        self.assertEqual(data[SWIPE1].get("on_error"), [SWIPE2], "左滑1 判无效 ⇒ 既有失败分支 左滑2")
        self.assertEqual(data[SWIPE2].get("on_error"), [NOT_FOUND], "左滑2 判无效 ⇒ 既有失败分支 未找到")
        self.assertFalse(data[NOT_FOUND].get("next"), "失败节点后面不许挂兜底 next")
        self.assertEqual(set(data), EXPECTED_NODES, "修 P-144 不许新增节点（会变成新分流器/新兜底）")

    def test_not_found_reason_names_the_move_check(self):
        param = _pipeline()[NOT_FOUND].get("custom_action_param") or {}
        reason = param.get("reason", "")
        self.assertIn("横向滑动", reason, "失败原因仍要写明「两次横向滑动」")
        self.assertIn("位移", reason, "失败原因要写明滑动是否真的推动了卡行（P-144 的判据）")

    def test_other_slow_left_consumers_not_switched(self):
        """slow_left 另被 3 个任务共用：P-144 只切深塔两处，别顺手改共用预设（爆炸半径）。

        P-234 单独把 阀限禁区 切到 slow_left_verified（它自己的测试守着），所以不在这张表里。
        """
        for label, path in OTHER_SLOW_LEFT_FILES.items():
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=label):
                self.assertIn(f'"preset": "{SHARED_SWIPE_PRESET}"', text, f"{label} 的滑动参数应保持 slow_left")
                self.assertNotIn(SWIPE_PRESET, text, f"{label} 不该被本轮切换")


@NEED_NUMPY
class ShentaCardSwipeVerdictTests(unittest.TestCase):
    """⑨ 位移判据（ui_common 纯函数）：实测两侧分开、只看卡行带、共用预设控制流不变。"""

    def test_roi_full_frame_equals_plain_frame_diff(self):
        common = _ui_common()
        a, b = _frame(), _frame(shift=270)
        self.assertEqual(common.frame_diff_roi(a, b, None), common.frame_diff(a, b), "不传 roi 必须与旧判据逐位一致")
        self.assertEqual(common.frame_diff_roi(a, b), common.frame_diff(a, b))

    def test_evidence_values_land_on_opposite_sides(self):
        common = _ui_common()
        spec = common.SWIPE_PRESETS[SWIPE_PRESET]
        self.assertEqual(common.swipe_verdict(spec, OBSERVED_MOVED_DIFF), (True, "moved"))
        ok, label = common.swipe_verdict(spec, OBSERVED_STUCK_DIFF)
        self.assertFalse(ok, f"frame_diff=0.000 被判成 {label} ⇒ P-144 的假成功又回来了")
        self.assertEqual(label, "ineffective", "零位移必须给可判定的「无效」标签")

    def test_threshold_keeps_two_fold_margin_below_real_move(self):
        common = _ui_common()
        self.assertGreater(common.SWIPE_MOVE_THRESHOLD, 0, "阈值必须为正（0 会把任意噪声当位移）")
        self.assertLess(
            common.SWIPE_MOVE_THRESHOLD,
            OBSERVED_MOVED_DIFF / 2,
            "阈值要离实测真位移 13.169 至少 2 倍余量，别贴着噪声",
        )

    def test_roi_ignores_progress_bar_change_that_full_frame_reads_as_move(self):
        common = _ui_common()
        a = _frame()
        b = _frame()
        b[160:180, :] = 220  # 顶部进度条变化（与滑动无关）
        roi = common.SWIPE_PRESETS[SWIPE_PRESET]["diff_roi"]
        self.assertGreater(
            common.frame_diff(a, b),
            common.SWIPE_MOVE_THRESHOLD,
            "整帧判据本来就会把进度条变化算成位移 —— 这正是必须限定卡行带的原因",
        )
        self.assertEqual(common.frame_diff_roi(a, b, roi), 0.0, "卡行带内没动 ⇒ 判据必须说没位移")

    def test_roi_sees_the_270px_row_shift(self):
        common = _ui_common()
        roi = common.SWIPE_PRESETS[SWIPE_PRESET]["diff_roi"]
        shift = 270  # 对照实验：从 x=900 起手左拖后卡行真横移 270px
        diff = common.frame_diff_roi(_frame(), _frame(shift=shift), roi)
        self.assertGreater(diff, common.SWIPE_MOVE_THRESHOLD, f"真横移 {shift}px 必须判 moved（实得 {diff:.2f}）")
        self.assertTrue(common.swipe_verdict(common.SWIPE_PRESETS[SWIPE_PRESET], diff)[0])

    def test_shared_preset_keeps_old_control_flow(self):
        """slow_left 的 4 个消费者不要求位移：零位移也只记录，不判失败（本轮不改它们）。"""
        common = _ui_common()
        base = common.SWIPE_PRESETS[SHARED_SWIPE_PRESET]
        self.assertFalse(base.get("require_move"), "共用预设不许被顺带开启判据")
        self.assertEqual(common.swipe_verdict(base, OBSERVED_STUCK_DIFF), (True, "stable"))


@NEED_NUMPY
class ShentaCardSwipeActionTests(unittest.TestCase):
    """⑩ 真实 UiSwipeAction：帧一样 ⇒ False（diag.fail + 事件 ineffective + 留帧）；真横移 ⇒ True。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="p144_swipe_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _run_swipe(self, frames, param=None):
        module = _load_ui_mask()
        fake_diag = _FakeDiag()
        saved = (module.diag, module.EVENT_PATH, module.MASK_FAIL_DIR)
        module.diag = fake_diag
        module.EVENT_PATH = self.tmp / "ui_mask_events.jsonl"
        module.MASK_FAIL_DIR = self.tmp / "mask_fail"

        def _restore():
            module.diag, module.EVENT_PATH, module.MASK_FAIL_DIR = saved

        self.addCleanup(_restore)
        swipes = []
        context = _FakeContext(_FakeController(frames, swipes))
        argv = _FakeArgv(param if param is not None else {"preset": SWIPE_PRESET})
        result = module.UiSwipeAction().run(context, argv)
        return result, swipes, fake_diag

    def _events(self):
        path = self.tmp / "ui_mask_events.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_identical_frames_fail_closed(self):
        frame = _frame()
        result, _, fake_diag = self._run_swipe([frame, frame.copy()])
        self.assertFalse(result, "画面零变化却 return True ⇒ 「动作成功但无状态变化」，P-144 的假成功")
        self.assertEqual(len(fake_diag.fail_calls), 1, "判无效之前必须 diag.fail 留证（项目约定）")
        actual = fake_diag.fail_calls[0]["actual"]
        self.assertIn("0.00", actual, f"失败信息要带真实画面差：{actual}")
        self.assertIn("位移", actual, f"失败信息要写明「无位移」：{actual}")
        events = self._events()
        self.assertEqual(events[-1]["result"], "ineffective", f"事件流水要留判据结果：{events[-1]}")
        self.assertIn("diff=0.00", events[-1]["detail"])
        if _has_image_writer():
            self.assertTrue(list((self.tmp / "mask_fail").glob("*.png")), "判无效必须留帧到 mask_fail")

    def test_blank_right_margin_start_produces_no_false_success(self):
        """实机现场复刻：起点 (1100,430) 落在卡行留白 ⇒ 手势被吞 ⇒ 必须判无效而非 success。"""
        spec = _ui_common().SWIPE_PRESETS[SWIPE_PRESET]
        self.assertGreater(
            spec["begin"][0], BLANK_START_X, "预设起点应落在留白区（与实机 miss 现场同几何）"
        )
        frame = _frame(card_right=BLANK_START_X)
        result, swipes, fake_diag = self._run_swipe([frame, frame.copy()])
        self.assertFalse(result, "起点落在留白上时手势无效，不许再报 success")
        self.assertEqual(len(fake_diag.fail_calls), 1)
        self.assertEqual(len(swipes), 1, "只滑一次就该判无效并返回，不许多滑")
        self.assertEqual(
            swipes[0], (1100, 430, 200, 435, 900), "滑动坐标必须来自 preset（JSON/测试都不许另抄一份）"
        )

    def test_real_row_shift_passes(self):
        result, _, fake_diag = self._run_swipe([_frame(), _frame(shift=270)])
        self.assertTrue(result, "卡行真横移 270px 却判失败 ⇒ 会误伤正常流程")
        self.assertEqual(fake_diag.fail_calls, [], "有位移就不许 diag.fail")
        self.assertEqual(self._events()[-1]["result"], "moved")

    def test_shared_preset_still_returns_true(self):
        """共用预设 slow_left 的 4 个消费者：本轮保持原控制流（只记录，不判失败）。"""
        frame = _frame()
        result, _, fake_diag = self._run_swipe([frame, frame.copy()], param={"preset": SHARED_SWIPE_PRESET})
        self.assertTrue(result, "共用预设的控制流本轮不动（切换要单独评估爆炸半径）")
        self.assertEqual(fake_diag.fail_calls, [])


if __name__ == "__main__":
    unittest.main()
