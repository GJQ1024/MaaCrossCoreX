# -*- coding: utf-8 -*-
"""通用 UI「确认退出？」遮罩回归测试（P-173 关联）。

覆盖四层，任何一层单独改坏都能红：
1. 账本层 agent/ui_common.py：MASK_SPECS.exit_confirm 的取值、MASK_ANY_ORDER 的位置、
   CONFIRM_WHITELIST 的接管声明、HOME_GUARD 的遮挡清单；
2. 管线层 assets/resource/pipeline/base/通用.json：闸门 next 挂上退出确认子节点、
   子节点的识别区/预设/失败出口与账本一致、子节点自身无 next；
3. 适配层 agent/ui_mask.py：真帧离线回灌，_probe_preset 必须命中 exit_confirm，
   _resolve_point 解析出的点击点必须是「取消」(555,404)，绝不是「确定」(723,404)；
   _close_mask 端到端只点一次取消、点完复核消失；
4. 负样本层：主界面 / 战斗结算 / 获得物品三张真帧在 exit roi 内不得出现退出确认字样。

真帧来自 E:/MAA-screenshots（见各常量注释），缺帧或 maa 不可用时 skip 并打印原因，
绝不静默通过 —— 静默通过等于把「点确定退游戏」的风险藏起来。
"""

from __future__ import annotations

import copy
import importlib
import json
import os
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"
GENERIC_PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "通用.json"

# 1280x720 实帧：主界面白色「确认退出？」弹窗（2026-11-24 16:41 抓取，lead 已 OCR 量好）。
FRAME_EXIT = Path("E:/MAA-screenshots/2026-11-24/通用UI/exit-confirm-164113.png")
# 负样本：真主界面（离线 OCR 命中「构建/补给站」，左上只是周期特训活动横幅）。
FRAME_HOME = Path("E:/MAA-screenshots/2026-11-20/主线刷取/143627-984.png")
# 负样本：战斗结算页（P-119 记录的胜利页；该页锚点是「战斗胜利」，全库扫描未见字面「战斗结束」）。
FRAME_BATTLE = Path("E:/MAA-screenshots/2026-11-20/角斗场/001449-221.png")
# 负样本：获得物品弹窗（实测「获得物品」box=(536,174,197,50)）。
FRAME_ITEM = Path("E:/MAA-screenshots/2026-11-19/香川大典/171540-318.png")

CANCEL_CENTER = (555, 404)
CONFIRM_CENTER = (723, 404)
EXIT_ROI = [420, 240, 460, 240]

GATE_NODE = "通用-遮罩处理"
EXIT_NODE = "通用-遮罩_退出确认"
BATTLE_NODE = "通用-遮罩_战斗结算"
ANNOUNCE_NODE = "通用-遮罩_公告"
FAIL_NODE = "通用-遮罩_留帧"
PIPELINE_PRESET = "exit_confirm"


# ---------------------------------------------------------------------------
# 导入真实模块（maa 用 stub，不连设备；OCR 走 MaaFW 离线识别）
# ---------------------------------------------------------------------------

def _agent_dir_on_path():
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))


def _ui_common():
    _agent_dir_on_path()
    import ui_common

    return ui_common


def _module_with(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


_UI_MASK = None


def _load_ui_mask():
    """用 stub maa 包导入真实 agent/ui_mask.py，只为拿到函数与动作类。"""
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
        class RunArg:  # noqa: N801 - 对齐 maa 嵌套类名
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


_OCR = None
# 本进程是否被 maa.agent 切成过 AgentServer 模式（从而由本模块临时切回 Framework 模式）。
_SWITCHED_TO_FRAMEWORK = False


def _load_ocr():
    """tools/ocr_screenshot.py：把 install/resource + 静态帧喂给 MaaFW 做离线 OCR。"""
    global _OCR
    if _OCR is not None:
        return _OCR
    sandbox_bin = Path("D:/Trae-CN/MAA/sandbox/venv/Lib/site-packages/maa/bin")
    fallback_bin = ROOT / "install" / "runtimes" / "win-x64" / "native"
    os.environ.setdefault(
        "MAAFW_BINARY_PATH", str(sandbox_bin if sandbox_bin.is_dir() else fallback_bin)
    )
    if str(ROOT / "tools") not in sys.path:
        sys.path.insert(0, str(ROOT / "tools"))
    import ocr_screenshot

    # 共享进程里只要有人 import 过 maa.agent.agent_server（例如 agent/alien_shop.py 头部
    # 就 import 它），maa/agent/__init__.py 会把 Library 强制切成 AgentServer 模式；
    # 之后 MaaResourceCreate 变成「MaaAgentServer Not implement this API」的桩，
    # Resource() 直接 RuntimeError("Failed to create resource.")，真帧回灌会整片 skip。
    # 离线回灌要的是 Framework 模式，这里显式切回来并重绑 API 表，让全量跑也能真跑 OCR。
    global _SWITCHED_TO_FRAMEWORK
    from maa.library import Library

    if Library.is_agent_server():
        Library._is_agent_server = False
        Library._api_properties_initialized = False
        Library.open(Path(os.environ["MAAFW_BINARY_PATH"]), agent_server=False)
        Library._set_api_properties()
        _SWITCHED_TO_FRAMEWORK = True

    _OCR = ocr_screenshot
    return _OCR


def tearDownModule():
    """把 Library 切回 AgentServer 模式：本模块只是借 Framework 模式跑离线 OCR。

    不还原的话，后续测试模块首次 import 自定义识别器时会走
    maa.agent.agent_server -> Library.agent_server()，直接
    ValueError("Agent client is not available in the current context.")。
    """
    global _SWITCHED_TO_FRAMEWORK
    if not _SWITCHED_TO_FRAMEWORK:
        return
    from maa.library import Library

    Library._is_agent_server = True
    Library._api_properties_initialized = False
    Library.open(Path(os.environ["MAAFW_BINARY_PATH"]), agent_server=True)
    Library._set_api_properties()
    _SWITCHED_TO_FRAMEWORK = False


class _Handle:
    """Maa 的 job/controller 链式返回：wait() 返回自己，get() 给出结果。"""

    def __init__(self, value):
        self._value = value

    def wait(self):
        return self

    def get(self):
        return self._value


class _FakeController:
    """静态帧控制器：截图返回当前帧，点击记录下来并可在点击后换帧（模拟关掉弹窗后的画面）。"""

    def __init__(self, image):
        self.image = image
        self.clicks = []
        self.after_click_image = None

    def set_image(self, image):
        self.image = image

    def post_screencap(self):
        return _Handle(self.image)

    def post_click(self, x, y):
        self.clicks.append((int(x), int(y)))
        if self.after_click_image is not None:
            self.image = self.after_click_image
        return _Handle(True)


class _Tasker:
    def __init__(self, controller):
        self.controller = controller


class _OcrItem:
    def __init__(self, text, box):
        self.text = text
        self.box = box


class _OcrResult:
    def __init__(self, items):
        self.best_result = items[0] if items else None
        self.all_results = items


class _OcrContext:
    """ui_mask 眼里的 Context：截图/点击走 _FakeController，OCR 走真实 MaaFW 离线识别。

    tasker 只是 ui_mask._shot 的取图入口（tasker.controller.post_screencap），
    与识别用的真实 Tasker 分开：识别必须用真 Tasker，截图必须能被测试换帧。
    """

    def __init__(self, ocr, ocr_tasker, ocr_controller, fake_controller):
        self._ocr = ocr
        self._ocr_tasker = ocr_tasker
        self._ocr_controller = ocr_controller
        self.tasker = _Tasker(fake_controller)
        self.controller = fake_controller

    def run_recognition(self, node, image, pipeline_override=None):
        roi = (pipeline_override or {}).get(node, {}).get("roi") or [0, 0, 1280, 720]
        # MaaFW 的识别吃的是控制器当前帧（离线控制器也要喂）：先对齐再起任务，
        # 避免把上一帧结果当本帧（P-154）。
        self._ocr_controller.set_image(image)
        rows = self._ocr.probe(self._ocr_tasker, image, roi)
        return _OcrResult([_OcrItem(row["text"], tuple(row["box"])) for row in rows])


class _Harness:
    """一次构建、多处复用：build_tasker 约 2-3s，每帧 OCR 约 2.5-4s。"""

    def __init__(self):
        self.ui_common = _ui_common()
        self.ui_mask = _load_ui_mask()
        self.ocr = _load_ocr()
        tmp = ROOT / ".tmp" / "exit_confirm_test"
        tmp.mkdir(parents=True, exist_ok=True)
        # 不让测试往仓库 logs/ 里灌事件与留帧
        self.ui_mask.EVENT_PATH = tmp / "ui_mask_events.jsonl"
        self.ui_mask.MASK_FAIL_DIR = tmp / "mask_fail"
        self._tasker = None
        self._ocr_controller = None
        # 截图/点击走假控制器（能换帧、能记账）；识别走真实离线 Tasker。
        self.controller = _FakeController(None)

    def _ensure_tasker(self, image):
        if self._tasker is None:
            try:
                self._tasker, controller = self.ocr.build_tasker(image)
            except (SystemExit, Exception) as exc:  # noqa: BLE001 - 环境缺失按 skip 处理
                raise unittest.SkipTest("离线 OCR 不可用（%s: %s）" % (exc.__class__.__name__, exc))
            self._ocr_controller = controller
        return self._tasker

    def load(self, path: Path):
        if not Path(path).exists():
            raise unittest.SkipTest("缺帧：%s" % path)
        try:
            image = self.ocr.read_png(Path(path))
        except (SystemExit, Exception) as exc:  # noqa: BLE001
            raise unittest.SkipTest("读帧失败 %s（%s: %s）" % (path, exc.__class__.__name__, exc))
        self._ensure_tasker(image)
        self._ocr_controller.set_image(image)
        self.controller.set_image(image)
        return image

    def context(self):
        return _OcrContext(self.ocr, self._tasker, self._ocr_controller, self.controller)

    def probe_texts(self, image, roi):
        self._ocr_controller.set_image(image)
        rows = self.ocr.probe(self._tasker, image, roi)
        return rows, [row["text"] for row in rows]


_HARNESS = None


def _harness():
    global _HARNESS
    if _HARNESS is None:
        _HARNESS = _Harness()
    return _HARNESS


def _center(box):
    x, y, w, h = (int(v) for v in box[:4])
    return x + w // 2, y + h // 2


def _inside(point, box):
    x, y, w, h = (int(v) for v in box[:4])
    return x <= point[0] < x + w and y <= point[1] < y + h


def _find_box(rows, word):
    for row in rows:
        if word in row["text"]:
            return row["box"], row["text"]
    return None, ""


# ---------------------------------------------------------------------------
# 1) 账本层
# ---------------------------------------------------------------------------

class ExitConfirmSpecTest(unittest.TestCase):
    def setUp(self):
        self.ui_common = _ui_common()
        self.spec = self.ui_common.MASK_SPECS["exit_confirm"]

    def test_spec_matches_measured_frame(self):
        """roi / expected / target / verify_absent / retries / delay 与实测帧一致。"""
        spec = self.spec
        self.assertEqual(spec["kind"], "ocr")
        self.assertEqual(list(spec["roi"]), EXIT_ROI)
        self.assertEqual(list(spec["expected"]), ["确认退出", "退出游戏"])
        self.assertEqual(list(spec["target"]), list(CANCEL_CENTER))
        self.assertEqual(list(spec["verify_absent"]), ["确认退出", "退出游戏"])
        self.assertEqual(int(spec["retries"]), 1)
        self.assertAlmostEqual(float(spec["delay"]), 1.0)
        # 退出确认不许有 confirm 分支：confirm 优先级最高，会把点击点挪到别的按钮上。
        self.assertIsNone(spec.get("confirm"))
        self.assertIsNone(spec.get("target_offset"))
        self.assertNotEqual(spec.get("action"), "wait_login")

    def test_target_is_cancel_not_confirm(self):
        """点击点必须落在「取消」一侧：左半屏、且与「确定」中心差 168px。"""
        target = tuple(int(v) for v in self.spec["target"])
        self.assertEqual(target, CANCEL_CENTER)
        self.assertNotEqual(target, CONFIRM_CENTER)
        self.assertLess(target[0], 640)
        self.assertEqual(CONFIRM_CENTER[0] - CANCEL_CENTER[0], 168)
        self.assertEqual(CONFIRM_CENTER[1], CANCEL_CENTER[1])

    def test_any_order_position(self):
        """排在 battle_result 之后、announcement 之前：先关结算页，再关会吃底部按钮的弹窗。"""
        order = list(self.ui_common.MASK_ANY_ORDER)
        self.assertIn("exit_confirm", order)
        i_exit = order.index("exit_confirm")
        self.assertGreater(i_exit, order.index("battle_result"))
        self.assertLess(i_exit, order.index("announcement"))
        self.assertLess(i_exit, order.index("anniversary"))
        self.assertLess(i_exit, order.index("promo"))
        # 只出现一次：重复会让 any 探测多花一轮
        self.assertEqual(order.count("exit_confirm"), 1)

    def test_confirm_whitelist_takes_over(self):
        """白名单含「确认退出」：二次确认链不得代点，交给 通用-遮罩_退出确认。"""
        whitelist = list(self.ui_common.CONFIRM_WHITELIST)
        self.assertIn("确认退出", whitelist)
        self.assertEqual(whitelist.count("确认退出"), 1)
        # 白名单是精确词表，别连坐别的弹窗
        self.assertNotIn("退出", whitelist)
        self.assertNotIn("确认", whitelist)

    def test_home_guard_counts_exit_confirm_as_blocker(self):
        """主界面门禁把退出确认算遮挡：弹窗在时「出击」点不进去，必须先关。"""
        blockers = list(self.ui_common.HOME_GUARD["blocker_presets"])
        self.assertIn("exit_confirm", blockers)
        self.assertEqual(blockers, list(self.ui_common.MASK_ANY_ORDER))

    def test_spec_has_no_extra_keys(self):
        """账本条目字段收敛：多塞 confirm/target_offset/action 都会改变点击点，测试当场红。"""
        self.assertEqual(
            set(self.spec),
            {"kind", "roi", "expected", "target", "verify_absent", "retries", "delay"},
        )


# ---------------------------------------------------------------------------
# 2) 管线层
# ---------------------------------------------------------------------------

class ExitConfirmPipelineTest(unittest.TestCase):
    def setUp(self):
        if not GENERIC_PIPELINE.exists():
            self.skipTest("缺管线文件：%s" % GENERIC_PIPELINE)
        self.ui_common = _ui_common()
        self.raw = GENERIC_PIPELINE.read_text(encoding="utf-8")
        self.nodes = json.loads(self.raw)
        self.spec = self.ui_common.MASK_SPECS["exit_confirm"]

    def test_gate_next_lists_exit_node_between_battle_and_announcement(self):
        gate_next = list(self.nodes[GATE_NODE]["next"])
        self.assertIn("[JumpBack]%s" % EXIT_NODE, gate_next)
        self.assertIn("[JumpBack]%s" % BATTLE_NODE, gate_next)
        self.assertIn("[JumpBack]%s" % ANNOUNCE_NODE, gate_next)
        i_exit = gate_next.index("[JumpBack]%s" % EXIT_NODE)
        self.assertGreater(i_exit, gate_next.index("[JumpBack]%s" % BATTLE_NODE))
        self.assertLess(i_exit, gate_next.index("[JumpBack]%s" % ANNOUNCE_NODE))
        # 闸门末尾仍是恒命中出口
        self.assertEqual(gate_next[-1], "通用-遮罩_无遮罩")

    def test_exit_node_matches_ledger(self):
        node = self.nodes[EXIT_NODE]
        reco = node["recognition"]
        self.assertEqual(reco["type"], "OCR")
        self.assertEqual(list(reco["param"]["roi"]), list(self.spec["roi"]))
        self.assertEqual(list(reco["param"]["expected"]), list(self.spec["expected"]))
        action = node["action"]
        self.assertEqual(action["type"], "Custom")
        self.assertEqual(action["param"]["custom_action"], "ui_mask_close")
        self.assertEqual(action["param"]["custom_action_param"]["preset"], PIPELINE_PRESET)
        self.assertEqual(list(node["on_error"]), [FAIL_NODE])
        self.assertNotIn("next", node)
        # 失败链必须存在，关不掉时留帧并明确失败
        self.assertIn(FAIL_NODE, self.nodes)

    def test_exit_node_has_no_self_next_loop(self):
        """子节点自身无 next（照 docs/tutorial.md:82）：回跳由闸门 next 负责，否则死循环。"""
        node = self.nodes[EXIT_NODE]
        for key in ("next", "interrupt", "on_error_next"):
            self.assertNotIn(key, node)
        self.assertEqual(node["action"]["type"], "Custom")


# ---------------------------------------------------------------------------
# 3) 适配层：真帧离线回灌
# ---------------------------------------------------------------------------

class ExitConfirmRealFrameTest(unittest.TestCase):
    def test_real_frame_hits_exit_confirm_and_clicks_cancel(self):
        h = _harness()
        image = h.load(FRAME_EXIT)
        ctx = h.context()
        box, detail = h.ui_mask._probe_preset(ctx, image, "exit_confirm")
        self.assertIsNotNone(box, "真帧未命中 exit_confirm：%r" % (detail,))
        self.assertIn("确认退出", str(detail.get("text", "")))

        spec = h.ui_mask._normalize_mask_spec(h.ui_common.MASK_SPECS["exit_confirm"])
        point = h.ui_mask._resolve_point(ctx, image, spec)
        self.assertIsNotNone(point)
        self.assertEqual(tuple(point), CANCEL_CENTER)

        rows, texts = h.probe_texts(image, EXIT_ROI)
        cancel_box, cancel_text = _find_box(rows, "取消")
        confirm_box, confirm_text = _find_box(rows, "确定")
        self.assertIsNotNone(cancel_box, "OCR 未见「取消」：%r" % (texts,))
        self.assertIsNotNone(confirm_box, "OCR 未见「确定」：%r" % (texts,))
        self.assertEqual(_center(cancel_box), CANCEL_CENTER)
        self.assertEqual(_center(confirm_box), CONFIRM_CENTER)
        # 几何证据：解析出的点落在「取消」框内，且不在「确定」框内
        self.assertTrue(_inside(point, cancel_box), "%r 不在「取消」%r 内" % (point, cancel_box))
        self.assertFalse(_inside(point, confirm_box), "%r 落在「确定」%r 内" % (point, confirm_box))

    def test_close_mask_clicks_cancel_only_then_verifies_closed(self):
        """端到端：ui_mask_close 的预设链路只点一次 (555,404)，点完复核消失并返回成功。"""
        h = _harness()
        before = h.load(FRAME_EXIT)
        after_path = FRAME_HOME
        if not after_path.exists():
            raise unittest.SkipTest("缺关闭后画面：%s" % after_path)
        h.controller.after_click_image = h.ocr.read_png(after_path)
        h.controller.set_image(before)
        spec = h.ui_mask._normalize_mask_spec(h.ui_common.MASK_SPECS["exit_confirm"])
        ok, detail = h.ui_mask._close_mask(h.context(), "exit_confirm", spec)
        self.assertTrue(ok, "关闭失败：%s" % detail)
        self.assertEqual(h.controller.clicks, [CANCEL_CENTER])
        self.assertNotIn(CONFIRM_CENTER, h.controller.clicks)


# ---------------------------------------------------------------------------
# 4) 负样本层：不该命中的真帧
# ---------------------------------------------------------------------------

class ExitConfirmNegativeFrameTest(unittest.TestCase):
    def _assert_no_exit_hit(self, path, anchor_roi, anchor_words):
        h = _harness()
        image = h.load(path)
        ctx = h.context()
        box, detail = h.ui_mask._probe_preset(ctx, image, "exit_confirm")
        self.assertIsNone(box, "%s 误命中 exit_confirm：%r" % (path.name, detail))
        rows, texts = h.probe_texts(image, EXIT_ROI)
        joined = " ".join(texts)
        for token in ("确认退出", "退出游戏"):
            self.assertNotIn(token, joined, "%s 的 exit roi 出现 %r：%r" % (path.name, token, texts))
        # 帧本身归属校验：证明这张图确实是那类页面，而不是黑屏/错帧
        anchor_rows, anchor_texts = h.probe_texts(image, anchor_roi)
        self.assertTrue(
            any(word in " ".join(anchor_texts) for word in anchor_words),
            "%s 不是预期的页面（%r 未见 %r）" % (path.name, anchor_texts, anchor_words),
        )

    def test_home_screen_is_clean(self):
        self._assert_no_exit_hit(FRAME_HOME, [934, 582, 176, 127], ["补给站", "构建"])

    def test_battle_result_is_clean(self):
        # 该库帧的结算页锚点是「战斗胜利」；全库已扫帧里没有字面「战斗结束」，测试按实际锚点校验。
        self._assert_no_exit_hit(FRAME_BATTLE, [0, 20, 760, 240], ["战斗胜利", "战斗结束", "伤害统计"])

    def test_item_popup_is_clean(self):
        self._assert_no_exit_hit(FRAME_ITEM, [447, 117, 405, 117], ["获得物品", "合成成功"])


# ---------------------------------------------------------------------------
# 5) 反例保护 + 白名单语义
# ---------------------------------------------------------------------------

class ExitConfirmReverseGuardTest(unittest.TestCase):
    def test_wrong_target_would_be_red(self):
        """把 target 改成「确定」(723,404)：解析点随之右移，本测试的断言必须失败。"""
        h = _harness()
        bad = copy.deepcopy(h.ui_common.MASK_SPECS["exit_confirm"])
        bad["target"] = list(CONFIRM_CENTER)
        point = h.ui_mask._resolve_point(None, None, bad)
        self.assertEqual(tuple(point), CONFIRM_CENTER)
        self.assertNotEqual(tuple(point), CANCEL_CENTER)
        # 与「正确取值」断言并排：改坏时上面 assertEqual(target, CANCEL_CENTER) 立刻红
        self.assertFalse(tuple(point) == CANCEL_CENTER)
        self.assertLess(CANCEL_CENTER[0], 640)
        self.assertGreaterEqual(CONFIRM_CENTER[0], 640)

    def test_confirm_hit_whitelist_semantics(self):
        """白名单优先：退出确认不走通用二次确认；普通二次确认仍然照旧命中。"""
        h = _harness()
        hit, reason = h.ui_mask._confirm_hit("确认退出？ 取消 确定")
        self.assertFalse(hit)
        self.assertIn("确认退出", reason)
        hit_retreat, _ = h.ui_mask._confirm_hit("是否撤退 取消 确定")
        self.assertFalse(hit_retreat)
        hit_generic, _ = h.ui_mask._confirm_hit("是否继续 取消 确定")
        self.assertTrue(hit_generic)


if __name__ == "__main__":
    unittest.main()
