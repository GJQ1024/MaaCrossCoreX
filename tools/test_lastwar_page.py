# -*- coding: utf-8 -*-
"""历战试炼：任务奖励页解析 + 缺口计划 + 难度推进（红证先行）。

覆盖五层，任何一层单独改坏都能红：
1. 解析层 agent/lastwar_page.py: parse_reward_rows 用真帧 OCR 原文（tools/fixtures/lastwar/
   reward_page_1.png / reward_page_2.png）必须还原出 7 条阵营行，且「通关当期历战试炼5次」
   这种非阵营行要识别并忽略（含 2/5 进度，不能粘到阵营行上）；
2. 计划层: plan() 跳过 cur>=need、按阵营分组、普通/困难 need_chars=2、地狱 need_chars=1、
   遵守难度上限与单轮阵营上限、组成任务关闭时退化为三档各一场；
3. 难度锁判据: 真帧 difficulty_page.png 上 [tab中心x+25,607,30,25] 的白像素占比
   普通 0.0000 vs 困难/地狱/挑战 ≈0.42，阈值 0.15 两侧都有余量；挑战档永不入选；
4. 复查层: 战后进度没 +1 必须 abort 并留可读原因，不许当成功继续；
5. 管线/接口层: 旧缺陷（锁定模板 index 1、OCR「挑战」、死节点 高进度、无条件回难度选择）
   必须消失；interface.json 四个选项与「未开启活动」分组必须存在。

缺帧或 maa 不可用时 skip 并打印原因，绝不静默通过。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"
TOOLS_DIR = ROOT / "tools"
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "历战试炼.json"
INTERFACE = ROOT / "assets" / "interface.json"
FIXTURE_DIR = ROOT / "tools" / "fixtures" / "lastwar"
FRAME_PAGE1 = FIXTURE_DIR / "reward_page_1.png"
FRAME_PAGE2 = FIXTURE_DIR / "reward_page_2.png"
FRAME_DIFF = FIXTURE_DIR / "difficulty_page.png"

FACTIONS = ("山脉", "乐团", "不朽", "气象", "虫洞", "灭刃")
DIFFICULTIES = ("普通", "困难", "地狱")
TAB_CENTERS = {"普通": (357, 625), "困难": (478, 625), "地狱": (597, 625), "挑战": (718, 625)}
LOCK_WHITE_RATIO = 0.15

ACTION_NAMES = (
    "lastwar_read_reward",
    "lastwar_verify_progress",
    "lastwar_decide",
    "lastwar_team_request",
    "lastwar_back_to_detail",
    "lastwar_pick_difficulty",
)


# ---------------------------------------------------------------------------
# 复用既有测试的离线 OCR 装载器（同一份，不抄第二遍）
# ---------------------------------------------------------------------------

def _load_support():
    for candidate in (
        ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native",
        Path("D:/Trae-CN/MAA/sandbox/venv/Lib/site-packages/maa/bin"),
        ROOT / "install" / "runtimes" / "win-x64" / "native",
    ):
        if candidate.is_dir() and any(candidate.glob("MaaTasker*")):
            os.environ.setdefault("MAAFW_BINARY_PATH", str(candidate))
            break
    spec = importlib.util.spec_from_file_location(
        "_p237_support", TOOLS_DIR / "test_exit_confirm_mask.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["_p237_support"] = module
    spec.loader.exec_module(module)
    return module


_SUPPORT = _load_support()
tearDownModule = _SUPPORT.tearDownModule

_HARNESS = None


def _harness():
    global _HARNESS
    if _HARNESS is None:
        _HARNESS = _SUPPORT._Harness()
    return _HARNESS


# ---------------------------------------------------------------------------
# 用 stub maa 装载真实 agent/lastwar_page.py（只要函数与动作类，不连设备）
# ---------------------------------------------------------------------------

_PAGE = None
_REGISTRY = {"actions": {}, "recognitions": {}}


def _module_with(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def _stub_maa():
    class _FakeAgentServer:
        @staticmethod
        def custom_action(name):
            def _register(obj):
                _REGISTRY["actions"][name] = obj
                return obj

            return _register

        @staticmethod
        def custom_recognition(name):
            def _register(obj):
                _REGISTRY["recognitions"][name] = obj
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
        "maa.custom_recognition": _module_with(
            "maa.custom_recognition", CustomRecognition=_StubCustomRecognition
        ),
    }
    stubs["maa"].agent = stubs["maa.agent"]
    stubs["maa"].custom_action = stubs["maa.custom_action"]
    stubs["maa"].custom_recognition = stubs["maa.custom_recognition"]
    stubs["maa"].context = stubs["maa.context"]
    stubs["maa.agent"].agent_server = stubs["maa.agent.agent_server"]
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    return saved


def _page():
    """导入 agent/lastwar_page.py（stub maa，不注册到真 AgentServer）。"""
    global _PAGE
    if _PAGE is not None:
        return _PAGE
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    saved = _stub_maa()
    try:
        spec = importlib.util.spec_from_file_location(
            "_p237_lastwar_page", AGENT_DIR / "lastwar_page.py"
        )
        if spec is None or not (AGENT_DIR / "lastwar_page.py").exists():
            # 这个模块是本任务自己的交付物，缺了必须红（红证阶段就是预期红），不能 skip
            raise AssertionError("缺 agent/lastwar_page.py：本任务交付物，见 .tmp/ledger/p237-flow.md")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
    _PAGE = module
    return module


_REWARD_CACHE = {}


def _reward_lines(path: Path):
    """真帧一整页 OCR（每帧只跑一次）。"""
    key = str(path)
    if key not in _REWARD_CACHE:
        harness = _harness()
        image = harness.load(path)
        _REWARD_CACHE[key], _ = harness.probe_texts(image, [0, 0, 1280, 720])
    return [dict(row) for row in _REWARD_CACHE[key]]


def _rows_by_key(rows):
    return {(row["faction"], row["difficulty"]): row for row in rows}


def _syn(faction, difficulty, cur=0, need=1):
    return {"faction": faction, "difficulty": difficulty, "cur": cur, "need": need}


# ---------------------------------------------------------------------------
# 1) 解析层：真帧 OCR 原文
# ---------------------------------------------------------------------------

class ParseRewardRowsTest(unittest.TestCase):
    def test_page1_rows(self):
        """第 1 屏真帧：三条普通档阵营行，进度 0/1。"""
        page = _page()
        rows, _ignored = page.parse_reward_rows(_reward_lines(FRAME_PAGE1))
        self.assertEqual(
            [(r["faction"], r["difficulty"], r["cur"], r["need"]) for r in rows],
            [("山脉", "普通", 0, 1), ("乐团", "普通", 0, 1), ("不朽", "普通", 0, 1)],
        )
        self.assertEqual({r["need_chars"] for r in rows}, {2})

    def test_page1_non_faction_row_ignored(self):
        """「通关当期历战试炼5次」是非阵营行：进 ignored，且 2/5 不许粘到阵营行上。"""
        page = _page()
        rows, ignored = page.parse_reward_rows(_reward_lines(FRAME_PAGE1))
        texts = " ".join(item["text"] for item in ignored)
        self.assertIn("通关当期历战试炼", texts)
        self.assertTrue(any("非阵营" in item["reason"] for item in ignored))
        self.assertFalse(any("通关当期历战试炼" in r.get("text", "") for r in rows))
        self.assertEqual(sorted(r["cur"] for r in rows), [0, 0, 0])
        self.assertEqual(sorted(r["need"] for r in rows), [1, 1, 1])
        self.assertEqual({r["faction"] for r in rows}, {"山脉", "乐团", "不朽"})

    def test_page2_rows_and_need_chars(self):
        """第 2 屏真帧：困难 2 行 + 地狱 2 行；地狱文案是「至少一名」。"""
        page = _page()
        rows, _ignored = page.parse_reward_rows(_reward_lines(FRAME_PAGE2))
        self.assertEqual(
            [(r["faction"], r["difficulty"]) for r in rows],
            [("虫洞", "困难"), ("灭刃", "困难"), ("山脉", "地狱"), ("乐团", "地狱")],
        )
        by = _rows_by_key(rows)
        self.assertEqual(by[("虫洞", "困难")]["need_chars"], 2)
        self.assertEqual(by[("山脉", "地狱")]["need_chars"], 1)
        self.assertEqual(by[("乐团", "地狱")]["need_chars"], 1)
        self.assertTrue(all(r["cur"] == 0 and r["need"] == 1 for r in rows))

    def test_material_numbers_are_not_rows(self):
        """材料数字（30/10/20）与折行「的挑战」不许被当成阵营行或进度。"""
        page = _page()
        rows, _ignored = page.parse_reward_rows(_reward_lines(FRAME_PAGE2))
        self.assertEqual(len(rows), 4)
        self.assertFalse(any("的挑战" in r.get("text", "").replace("级别的挑战", "") for r in rows))
        self.assertFalse(any(r["faction"] in ("30", "10", "20") for r in rows))
        self.assertTrue(all(r["need"] == 1 for r in rows))

    def test_merge_rows_dedupes(self):
        """两屏合并：7 条阵营行，重复合并不产生重复项。"""
        page = _page()
        rows1, _ = page.parse_reward_rows(_reward_lines(FRAME_PAGE1))
        rows2, _ = page.parse_reward_rows(_reward_lines(FRAME_PAGE2))
        merged = page.merge_rows(rows1, rows2)
        self.assertEqual(len(merged), 7)
        self.assertEqual(len({(r["faction"], r["difficulty"]) for r in merged}), 7)
        again = page.merge_rows(merged, rows1)
        self.assertEqual(len(again), 7)


# ---------------------------------------------------------------------------
# 2) 计划层
# ---------------------------------------------------------------------------

class PlanTest(unittest.TestCase):
    def test_plan_skips_completed(self):
        page = _page()
        rows = [
            _syn("山脉", "普通", cur=1, need=1),
            _syn("山脉", "困难", cur=0, need=1),
            _syn("乐团", "普通", cur=1, need=1),
        ]
        plan = page.plan(rows)
        self.assertEqual([(i["faction"], i["difficulty"]) for i in plan], [("山脉", "困难")])

    def test_need_chars_by_difficulty(self):
        page = _page()
        rows = [_syn("山脉", d) for d in DIFFICULTIES]
        plan = page.plan(rows)
        self.assertEqual([i["need_chars"] for i in plan], [2, 2, 1])

    def test_plan_groups_faction_then_difficulty(self):
        """同阵营三档必须连在一起（一次换人连打三档），阵营按固定顺序。"""
        page = _page()
        rows = [_syn(f, d) for f in FACTIONS for d in DIFFICULTIES]
        plan = page.plan(rows)
        self.assertEqual(len(plan), 18)
        order = [(i["faction"], i["difficulty"]) for i in plan]
        self.assertEqual(order[:3], [("山脉", "普通"), ("山脉", "困难"), ("山脉", "地狱")])
        self.assertEqual(order[6:9], [("不朽", "普通"), ("不朽", "困难"), ("不朽", "地狱")])
        self.assertEqual({i["faction"] for i in plan}, set(FACTIONS))
        self.assertEqual(list(dict.fromkeys(i["faction"] for i in plan)), list(FACTIONS))

    def test_plan_respects_cap_and_faction_limit(self):
        page = _page()
        rows = [_syn(f, d) for f in FACTIONS for d in DIFFICULTIES]
        capped = page.plan(rows, cap="困难")
        self.assertEqual([i["difficulty"] for i in capped], ["普通", "困难"] * 6)
        limited = page.plan(rows, faction_limit=2)
        self.assertEqual(len(limited), 6)
        self.assertEqual([i["faction"] for i in limited], ["山脉"] * 3 + ["乐团"] * 3)

    def test_plan_without_faction_task(self):
        """组成任务关闭：不读行也退化为三档各一场，faction 为空。"""
        page = _page()
        plan = page.plan([], faction_task=False)
        self.assertEqual([i["difficulty"] for i in plan], list(DIFFICULTIES))
        self.assertEqual([i["faction"] for i in plan], ["", "", ""])
        self.assertEqual([i["need_chars"] for i in plan], [2, 2, 1])
        self.assertEqual([i["difficulty"] for i in page.plan([], faction_task=False, cap="普通")], ["普通"])

    def test_challenge_never_selected(self):
        """挑战档永不入选：解析层看到「挑战级别」直接丢弃，计划层不含挑战。"""
        page = _page()
        rows, ignored = page.parse_reward_rows(
            [{"text": "使用至少两名山脉阵营的队员通过挑战级别", "box": [118, 324, 419, 26], "score": 0.99}]
        )
        self.assertEqual(rows, [])
        self.assertTrue(any("挑战" in item["reason"] for item in ignored))
        plan = page.plan([_syn("山脉", d) for d in DIFFICULTIES], cap="地狱")
        self.assertEqual([i["difficulty"] for i in plan], ["普通", "困难", "地狱"])
        self.assertNotIn("挑战", [i["difficulty"] for i in plan])


# ---------------------------------------------------------------------------
# 3) 难度锁判据：真帧
# ---------------------------------------------------------------------------

class DifficultyLockTest(unittest.TestCase):
    def _ratios(self):
        harness = _harness()
        image = harness.load(FRAME_DIFF)
        return _page().lock_ratios(image)

    def test_lock_states_on_locked_frame(self):
        """真帧：只有普通解锁，困难/地狱/挑战都挂锁。"""
        page = _page()
        ratios = self._ratios()
        states = {d: r >= page.LOCK_WHITE_RATIO for d, r in ratios.items()}
        self.assertEqual(states, {"普通": False, "困难": True, "地狱": True, "挑战": True})

    def test_lock_threshold_margin(self):
        """阈值两侧留有余量：解锁 0.00，锁定 ≈0.42。"""
        page = _page()
        ratios = self._ratios()
        self.assertEqual(page.LOCK_WHITE_RATIO, LOCK_WHITE_RATIO)
        self.assertLess(ratios["普通"], 0.05)
        for diff in ("困难", "地狱", "挑战"):
            self.assertGreater(ratios[diff], 0.30)
            self.assertGreater(ratios[diff] / LOCK_WHITE_RATIO, 2.0)

    def test_lock_roi_is_right_of_tab_center(self):
        page = _page()
        for diff, (cx, cy) in TAB_CENTERS.items():
            roi = page.lock_roi(diff)
            self.assertEqual(roi[0], cx + 25)
            self.assertEqual(roi[1], 607)
            self.assertEqual(roi[2], 30)
            self.assertEqual(roi[3], 25)
            self.assertEqual(page.tab_center(diff), (cx, cy))
        self.assertNotIn("挑战", page.DIFFICULTIES)


# ---------------------------------------------------------------------------
# 4) 复查层：进度必须 +1
# ---------------------------------------------------------------------------

class ProgressVerifyTest(unittest.TestCase):
    def test_gain_plus_one_ok(self):
        page = _page()
        result = page.verify_gain(0, 1, "山脉", "普通")
        self.assertTrue(result["ok"])
        self.assertEqual((result["before"], result["after"]), (0, 1))

    def test_unchanged_aborts_with_reason(self):
        page = _page()
        for before, after in ((0, 0), (1, 1), (2, 2)):
            result = page.verify_gain(before, after, "乐团", "困难")
            self.assertFalse(result["ok"])
            self.assertIn("未增加", result["reason"])
            self.assertIn("乐团", result["reason"])
            self.assertIn("困难", result["reason"])

    def test_regressed_aborts_with_reason(self):
        page = _page()
        result = page.verify_gain(2, 1, "不朽", "普通")
        self.assertFalse(result["ok"])
        self.assertIn("回落", result["reason"])


# ---------------------------------------------------------------------------
# 4b) 换队失败必须拦住 / 格子未勾必须 abort / 总场次闸 / 复查留痕
# ---------------------------------------------------------------------------

class _Ctrl:
    def __init__(self):
        self.clicks = []

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return self

    def wait(self):
        return self


class _Ctx:
    def __init__(self):
        self.nexts = []
        self.tasks = []
        self.ctrl = _Ctrl()
        self.tasker = types.SimpleNamespace(controller=self.ctrl)

    def override_next(self, node, names):
        self.nexts.append((node, list(names)))

    def run_task(self, entry):
        self.tasks.append(entry)
        return {"entry": entry}


class _Argv:
    def __init__(self, node, param=None, image=None):
        self.node_name = node
        self.custom_action_param = json.dumps(param or {})
        self.image = image


def _blank_image():
    import numpy as np

    return np.zeros((720, 1280, 3), dtype=np.uint8)


class _StateCase(unittest.TestCase):
    """每个用例独立的状态文件与 debug 目录（不打脏真实 logs/debug）。"""

    def setUp(self):
        self.page = _page()
        self.tmp = tempfile.TemporaryDirectory()
        self._state_path = self.page.STATE_PATH
        self._debug_dir = self.page.DEBUG_DIR
        self.page.STATE_PATH = Path(self.tmp.name) / "lastwar_state.json"
        self.page.DEBUG_DIR = Path(self.tmp.name) / "debug"
        #: 复查的「先确认在任务奖励页」闸在离线用例里没有真帧可认，统一放行；
        #: 锚点与重开流程由 tools/test_lastwar_reward_page.py 单独钉死。
        old_anchor = self.page.reward_page_visible
        self.page.reward_page_visible = lambda *a, **k: True
        self.addCleanup(setattr, self.page, "reward_page_visible", old_anchor)

    def tearDown(self):
        self.page.STATE_PATH = self._state_path
        self.page.DEBUG_DIR = self._debug_dir
        self.tmp.cleanup()

    def write_state(self, **kw):
        state = self.page._default_state()
        state.update(kw)
        self.page.save_state(state)
        return state

    def read_state(self):
        return self.page.load_state()

    def action(self, name):
        return _REGISTRY["actions"][name]()

    def stub_detail_page(self, visible=True):
        """页面断言替身：离线用例没有真帧 OCR，默认按「在关卡详情页」放行。"""
        old = self.page.detail_page_visible
        self.page.detail_page_visible = lambda context, image=None: bool(visible)
        self.addCleanup(setattr, self.page, "detail_page_visible", old)
        return self.page.detail_page_visible


class _FakeTeam:
    TEAM_TASK_ENTRY = "历战试炼_编队换人"

    def __init__(self, last=None):
        self.last = dict(last or {})
        self.calls = []

    def request_team(self, faction, cells, need):
        self.calls.append((faction, list(cells), need))

    def last_result(self):
        return dict(self.last)


class _OldFakeTeam:
    """老模块：没有 last_result()。"""

    TEAM_TASK_ENTRY = "历战试炼_编队换人"

    def __init__(self):
        self.calls = []

    def request_team(self, faction, cells, need):
        self.calls.append((faction, list(cells), need))


def _items(*pairs):
    return [
        {"faction": faction, "difficulty": difficulty, "need_chars": 2, "cur": 0, "need": 1}
        for faction, difficulty in pairs
    ]


class TeamRequestBranchTest(_StateCase):
    def _run(self, module, param=None):
        ctx = _Ctx()
        argv = _Argv("历战试炼-换队", param, _blank_image())
        self.page.load_team_module = lambda: (module, "")
        return self.action("lastwar_team_request").run(ctx, argv), ctx

    def _seed(self):
        queue = _items(("山脉", "普通"), ("山脉", "困难"), ("山脉", "地狱"), ("乐团", "普通"))
        self.write_state(
            queue=queue,
            index=0,
            current=dict(queue[0]),
            team_ready_faction="",
        )

    def test_team_failure_drops_whole_faction(self):
        self._seed()
        module = _FakeTeam(
            {"ok": False, "reason": "山脉 候选不足（只找到 1 张）", "stats": {"候选": 1}}
        )
        ok, ctx = self._run(module, {"pick_1": True, "pick_2": True})
        self.assertTrue(ok, "换队失败应该记痕迹后继续决策，不是整任务失败")
        state = self.read_state()
        self.assertEqual(state["team_ready_faction"], "", "失败绝不能标记队伍就绪")
        self.assertEqual([i["faction"] for i in state["queue"]], ["乐团"])
        self.assertTrue(
            any(
                s.get("faction") == "山脉" and "候选不足" in s.get("reason", "")
                for s in state["skipped"]
            ),
            "skip 里要有阵营 + 可读原因：%r" % (state["skipped"],),
        )
        self.assertIn("stats", state["skipped"][-1])
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-换队_未确认"])
        self.assertNotIn("历战试炼-队伍页回详情", ctx.nexts[-1][1])

    def test_team_success_goes_back_to_detail_first(self):
        """P-242：换队完成停在队伍页，必须先回详情页——队伍页「开始行动」会用残留难度开战。"""
        self._seed()
        module = _FakeTeam({"ok": True})
        ok, ctx = self._run(module, {"pick_1": True, "pick_2": True})
        self.assertTrue(ok)
        state = self.read_state()
        self.assertEqual(state["team_ready_faction"], "山脉")
        self.assertEqual(len(state["queue"]), 4)
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-队伍页回详情"])
        self.assertNotIn("历战试炼-队伍页开始行动", ctx.nexts[-1][1])
        # P-237f：面板勾「格子1/格子2」= 内部 index 0/1（旧断言写成 [1, 2] 正是那个 1 基/0 基 bug）
        self.assertEqual(module.calls, [("山脉", [0, 1], 2)])

    def test_team_missing_last_result_treated_as_failure(self):
        self._seed()
        module = _OldFakeTeam()
        ok, ctx = self._run(module, {"pick_1": True, "pick_2": True})
        self.assertTrue(ok)
        state = self.read_state()
        self.assertEqual(state["team_ready_faction"], "")
        self.assertEqual([i["faction"] for i in state["queue"]], ["乐团"])
        self.assertIn("last_result", state["skipped"][-1]["reason"])
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-换队_未确认"])

    def test_team_failure_returns_to_detail_and_redecides(self):
        """换队失败但能退回关卡详情页：继续决策下一个阵营，不整任务失败。"""
        self._seed()
        module = _FakeTeam({"ok": False, "reason": "山脉 候选不足（只找到 1 张）"})
        old = self.page._return_to_detail
        self.page._return_to_detail = lambda context, image=None: True
        self.addCleanup(setattr, self.page, "_return_to_detail", old)
        ok, ctx = self._run(module, {"pick_1": True, "pick_2": True})
        self.assertTrue(ok)
        self.assertEqual(
            [i["faction"] for i in self.read_state()["queue"]],
            ["乐团"],
            "失败阵营要从队列里剔掉，其它阵营照跑",
        )
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-决策"])

    def test_team_failure_falls_back_to_task_fail_when_cannot_return(self):
        """退不回关卡详情页时落 task_fail，绝不硬开战、也绝不盲点返回键。"""
        self._seed()
        module = _FakeTeam({"ok": False, "reason": "山脉 候选不足"})
        old = self.page._return_to_detail
        self.page._return_to_detail = lambda context, image=None: False
        self.addCleanup(setattr, self.page, "_return_to_detail", old)
        ok, ctx = self._run(module, {"pick_1": True, "pick_2": True})
        self.assertTrue(ok)
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-换队_未确认"])
        self.assertEqual(ctx.ctrl.clicks, [], "不该在不确定的页面上点任何东西")

    def test_team_without_cells_aborts(self):
        self._seed()
        module = _FakeTeam({"ok": True})
        ok, ctx = self._run(module, {})
        self.assertFalse(ok, "没勾格子还去换人 = 动别人角色，必须 abort")
        state = self.read_state()
        self.assertIn("未勾选", state["aborted"])
        self.assertIn("九宫格", state["aborted"])
        self.assertEqual(state["phase"], "aborted")
        self.assertEqual(module.calls, [])
        self.assertEqual(ctx.nexts, [])


class DecidePageAssertTest(_StateCase):
    """P-237c：决策只能在关卡详情页读锁（不在详情页 → 明确原因 + 不盲判）。"""

    def _seed(self, ready=""):
        queue = _items(("山脉", "普通"))
        self.write_state(queue=queue, index=0, current=dict(queue[0]), team_ready_faction=ready)

    def _decide(self):
        ctx = _Ctx()
        ok = self.action("lastwar_decide").run(
            ctx, _Argv("历战试炼-决策", {}, _blank_image())
        )
        return ok, ctx

    def test_off_detail_page_never_reads_locks(self):
        self._seed()
        self.stub_detail_page(False)
        reads = []
        old = self.page.lock_ratios
        self.page.lock_ratios = lambda image: reads.append(image) or {}
        try:
            ok, ctx = self._decide()
        finally:
            self.page.lock_ratios = old
        self.assertFalse(ok, "不在关卡详情页必须 return False（不盲判）")
        self.assertEqual(reads, [], "不在详情页时绝不许读难度锁")
        self.assertEqual(ctx.nexts, [], "不盲判也不许改道去换队/选难度")
        self.assertEqual(self.read_state()["phase"], "page_mismatch")

    def test_on_detail_page_reads_locks_once_and_routes(self):
        self._seed(ready="山脉")
        self.stub_detail_page(True)
        reads = []
        old = self.page.lock_ratios
        self.page.lock_ratios = lambda image: reads.append(image) or {
            "普通": 0.0,
            "困难": 0.0,
            "地狱": 0.0,
        }
        try:
            ok, ctx = self._decide()
        finally:
            self.page.lock_ratios = old
        self.assertTrue(ok)
        self.assertEqual(len(reads), 1, "在详情页才读锁，且只读一次")
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-选难度"])

    def test_team_branch_routes_through_navigation_node(self):
        self._seed(ready="")
        self.stub_detail_page(True)
        old = self.page.lock_ratios
        self.page.lock_ratios = lambda image: {"普通": 0.0, "困难": 0.0, "地狱": 0.0}
        try:
            ok, ctx = self._decide()
        finally:
            self.page.lock_ratios = old
        self.assertTrue(ok)
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-开始战斗_换队"])


class BattleCapTest(_StateCase):
    def test_battles_cap_aborts_at_nineteenth(self):
        self.stub_detail_page(True)
        queue = _items(("山脉", "普通"), ("山脉", "困难"))
        self.write_state(queue=queue, index=0, current=dict(queue[0]), battles=18)
        ctx = _Ctx()
        ok = self.action("lastwar_decide").run(ctx, _Argv("历战试炼-决策", {}, _blank_image()))
        self.assertFalse(ok)
        state = self.read_state()
        self.assertIn("已打满 18 场", state["aborted"])
        self.assertEqual(ctx.nexts, [])

    def test_battle_counter_increments_when_pick(self):
        self.stub_detail_page(True)
        item = {"faction": "山脉", "difficulty": "普通", "need_chars": 2, "cur": 0, "need": 1}
        self.write_state(queue=[item], index=0, current=dict(item), battles=0,
                         team_ready_faction="山脉")
        old_title = self.page._title_matches
        self.page._title_matches = lambda context, difficulty: True
        try:
            ctx = _Ctx()
            ok = self.action("lastwar_pick_difficulty").run(
                ctx, _Argv("历战试炼-选难度", {}, _blank_image())
            )
        finally:
            self.page._title_matches = old_title
        self.assertTrue(ok)
        self.assertEqual(self.read_state()["battles"], 1)
        self.assertEqual(ctx.nexts[-1][1], ["历战试炼-开始战斗"])


class VerifyAbortDetailTest(_StateCase):
    def test_unchanged_records_skipped_and_scene(self):
        queue = _items(("山脉", "普通"), ("山脉", "困难"))
        self.write_state(queue=queue, index=0, current=dict(queue[0]))
        old_scan = self.page.scan_reward_rows
        self.page.scan_reward_rows = lambda *a, **k: (
            [{"faction": "山脉", "difficulty": "普通", "cur": 0, "need": 1}],
            [],
        )
        try:
            ctx = _Ctx()
            ok = self.action("lastwar_verify_progress").run(
                ctx, _Argv("历战试炼-复查进度", {}, _blank_image())
            )
        finally:
            self.page.scan_reward_rows = old_scan
        self.assertFalse(ok)
        state = self.read_state()
        self.assertIn("第 1/2 场", state["aborted"])
        self.assertIn("0/1 → 0/1", state["aborted"])
        self.assertIn("未增加", state["aborted"])
        skipped = state["skipped"][-1]
        self.assertEqual((skipped["faction"], skipped["difficulty"]), ("山脉", "普通"))
        self.assertIn("未增加", skipped["reason"])


# ---------------------------------------------------------------------------
# 5) 管线 / 接口层：旧缺陷不许回潮
# ---------------------------------------------------------------------------

class PipelineRegressionTest(unittest.TestCase):
    def setUp(self):
        self.pipeline = json.loads(PIPELINE.read_text(encoding="utf-8"))

    def test_old_defects_gone(self):
        text = PIPELINE.read_text(encoding="utf-8")
        self.assertNotIn("历战试炼-锁定.png", text)
        self.assertNotIn('"index"', text, "锁定模板 index 越界缺陷必须换掉")
        self.assertNotIn("历战试炼-高进度(暂时为大于10)", text, "死节点必须删掉")
        self.assertNotIn('"expected": "挑战"', text)
        # 难度推进不许无条件回难度选择（死循环）
        for name, node in self.pipeline.items():
            if "下一难度" in name:
                self.fail("旧的无条件「下一难度」节点必须删除：%s" % name)

    def test_entry_and_tail_preserved(self):
        # 2026-11-28 P-237b：入口改成自足链路（判面闸），旧 next 三项搬进闸；
        # 旧断言（entry 直接 next 关卡列表 / [JumpBack]通用-返回主页）已随入口改建同步。
        entry = self.pipeline["历战试炼"]
        self.assertEqual(entry["next"], ["历战试炼_入口_闸"], "入口只走判面闸（见 tools/test_lastwar_entry.py）")
        self.assertEqual(entry["max_hit"], 5)
        gate = self.pipeline["历战试炼_入口_闸"]
        self.assertEqual(
            gate["any_of"],
            ["历战试炼-关卡列表", "历战试炼_开场页", "历战试炼_已在活动探索页", "历战试炼_首页出击"],
        )
        self.assertIn("历战试炼-关卡列表", gate["next"])
        self.assertIn("[JumpBack]子任务_进入首页", gate["next"])
        self.assertIn("历战试炼_入口_未确认", gate["next"])
        self.assertNotIn("[JumpBack]通用-返回主页", entry["next"], "入口不再直连 通用-返回主页")
        self.assertIn("历战演练-一键领取", self.pipeline)
        self.assertIn("历战演练-任务奖励领取", self.pipeline)
        self.assertIn("通用-返回主页", self.pipeline["历战演练-一键领取"]["next"])
        # 2026-11-28 P-237c：盲点左上返回的「队伍页返回关卡详情」已删除，
        # 换队失败改走可读 task_fail；换队分支的页面导航节点必须都在。
        self.assertNotIn("历战试炼-队伍页返回关卡详情", self.pipeline)
        for name in (
            "历战试炼-关卡详情页",
            "历战试炼-开始战斗_换队",
            "历战试炼-队伍页",
            "历战试炼-进入编队页",
            "历战试炼-编队页",
            "历战试炼-换队_未确认",
            "历战试炼-决策_未确认",
        ):
            self.assertIn(name, self.pipeline)

    def test_custom_actions_wired(self):
        found = set()
        for node in self.pipeline.values():
            if isinstance(node, dict) and node.get("custom_action"):
                found.add(node["custom_action"])
        for name in ACTION_NAMES:
            self.assertIn(name, found)
        page = _page()
        self.assertEqual(set(_REGISTRY["actions"]), set(ACTION_NAMES))
        self.assertIs(page.__name__, page.__name__)

    def test_team_contract_importable(self):
        page = _page()
        self.assertTrue(callable(page.load_team_module) or hasattr(page, "load_team_module"))
        self.assertEqual(page.TEAM_NEED, 2)


class InterfaceOptionTest(unittest.TestCase):
    def setUp(self):
        self.interface = json.loads(INTERFACE.read_text(encoding="utf-8"))

    def test_options_exist(self):
        options = self.interface["option"]
        faction = options["历战试炼_阵营任务"]
        self.assertEqual(faction["type"], "select")
        self.assertEqual(faction["default_case"], "No")
        self.assertEqual([c["name"] for c in faction["cases"]], ["Yes", "No"])
        self.assertEqual(faction["label"], "做阵营通关任务")

        cells = options["历战试炼_可换人格子"]
        self.assertEqual(cells["type"], "checkbox")
        self.assertEqual(len(cells["cases"]), 9)
        self.assertEqual(cells["label"], "允许换人的九宫格格子（1–9，左上起横行）")

        cap = options["历战试炼_难度上限"]
        self.assertEqual(cap["type"], "select")
        self.assertEqual(cap["default_case"], "地狱")
        self.assertEqual([c["name"] for c in cap["cases"]], ["普通", "困难", "地狱"])

        limit = options["历战试炼_单轮阵营上限"]
        self.assertEqual(limit["type"], "select")
        self.assertEqual(limit["default_case"], "6")

    def test_task_references_options(self):
        task = next(t for t in self.interface["task"] if t["name"] == "历战试炼")
        for name in ("历战试炼_阵营任务", "历战试炼_可换人格子", "历战试炼_难度上限", "历战试炼_单轮阵营上限"):
            self.assertIn(name, task["option"])

    def test_inactive_group(self):
        names = [g["name"] for g in self.interface["group"]]
        self.assertIn("未开启活动", names)
        group = next(g for g in self.interface["group"] if g["name"] == "未开启活动")
        self.assertFalse(group["default_expand"])
        self.assertIn("预留", group["description"])


class BackToDetailActionTest(_StateCase):
    """换队完成后必须先回关卡详情页，否则队伍页的「开始行动」会用残留难度开战（缺陷 1）。"""

    def test_already_on_detail_page_passes_without_click(self):
        ctx = _Ctx()
        self.page.detail_page_visible = lambda context, image=None: True
        ok = self.action("lastwar_back_to_detail").run(
            ctx, _Argv("历战试炼-队伍页回详情", {}, _blank_image())
        )
        self.assertTrue(ok)
        self.assertEqual(ctx.ctrl.clicks, [], "已经在详情页就不该再点返回键")

    def test_team_page_backs_out_then_passes(self):
        ctx = _Ctx()
        # 点过返回键之后才算「到了详情页」，否则中途一次 preflight 就会让动作误判已到。
        self.page.detail_page_visible = lambda context, image=None: bool(ctx.ctrl.clicks)
        self.page._team_page_visible = lambda context, image: True
        self.page._formation_anchor_visible = lambda context, image: False
        self.page._shot = lambda context: _blank_image()
        ok = self.action("lastwar_back_to_detail").run(
            ctx, _Argv("历战试炼-队伍页回详情", {}, _blank_image())
        )
        self.assertTrue(ok)
        self.assertEqual(ctx.ctrl.clicks, [(80, 46)], "确认是队伍页才允许点左上返回")

    def test_unknown_page_never_clicks_and_fails(self):
        ctx = _Ctx()
        self.page.detail_page_visible = lambda context, image=None: False
        self.page._team_page_visible = lambda context, image: False
        self.page._formation_anchor_visible = lambda context, image: False
        ok = self.action("lastwar_back_to_detail").run(
            ctx, _Argv("历战试炼-队伍页回详情", {}, _blank_image())
        )
        self.assertFalse(ok, "认不出页面就必须失败落 task_fail，不许盲点返回键硬打")
        self.assertEqual(ctx.ctrl.clicks, [])


if __name__ == "__main__":
    unittest.main()


class ReturnToDetailTest(_StateCase):
    """换队失败后的页面恢复：只在确认的队伍页/编队页上点返回。"""

    def test_backs_out_of_team_page_then_detail(self):
        ctx = _Ctx()
        calls = {"detail": 0}

        def fake_detail(context, image=None):
            calls["detail"] += 1
            return calls["detail"] > 1

        self.page.detail_page_visible = fake_detail
        self.page._team_page_visible = lambda context, image: True
        self.page._formation_anchor_visible = lambda context, image: False
        self.page._shot = lambda context: _blank_image()
        self.assertTrue(self.page._return_to_detail(ctx, _blank_image()))
        self.assertEqual(ctx.ctrl.clicks, [(80, 46)])

    def test_unknown_page_never_clicks(self):
        ctx = _Ctx()
        self.page.detail_page_visible = lambda context, image=None: False
        self.page._team_page_visible = lambda context, image: False
        self.page._formation_anchor_visible = lambda context, image: False
        self.assertFalse(self.page._return_to_detail(ctx, _blank_image()))
        self.assertEqual(ctx.ctrl.clicks, [], "认不出页面时禁止盲点返回键")
