# -*- coding: utf-8 -*-
"""历战试炼·九宫格格子编号（面板 1 基 / 内部 0 基）与「上阵已满」容量守卫（P-237f）。

真机根因（dist/B/logs/agent-20261129.log，00:46:03 那轮；总管已实机验证）：
  面板勾「格子1 / 格子3」-> cells_from_param 直接把 1 / 3 当内部 index 用 ->
  实际动的是 index1（第 1 行第 2 列，有队员）和 index3（第 2 行第 1 列，空格）->
  index3 是空格，队伍已 5/5，游戏弹 toast「无法放置，上阵人数已满！」拒绝第 6 人 ->
  代码只看到「入队后格 3 读不到占用」，把「游戏拒绝」误报成「格子读不到」。
  同一错位还让「勾格子9」变成越界（_validate_cells 只认 0-8）。

真帧（原样拷贝，未改一个字节）：
  tools/fixtures/lastwar/formation_team_full.png = 失败帧
    2026.11.29-00.46.03.373_历战试炼_编队换人.png / 1280x720
    离线 OCR（roi [0,160,260,60]）-> 「上阵：5/5」box (47,174,84,22) score 0.990
    离线 OCR（roi [0,330,1280,90]）-> 「无法放置」box (509,352,92,15) score 0.995
  tools/fixtures/lastwar/formation_page2.png = 干净编队页（同 roi 无「无法放置」）

用例与任务单 a-j 的对应关系写在各类 docstring 里；a/b/c/d/e/f/g 在改前必须红。
"""

import hashlib
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_lastwar_team as base  # noqa: E402  复用同一套 maa stub / FakeContext / _patch

ROOT = base.ROOT
ROOT_PATH = Path(ROOT)
AGENT = base.AGENT
FIXTURES = base.FIXTURES
TEAM_PATH = os.path.join(AGENT, "lastwar_team.py")
PAGE_PATH = os.path.join(AGENT, "lastwar_page.py")

TEAM_FULL = os.path.join(FIXTURES, "formation_team_full.png")
TEAM_FULL_SHA256 = "2ada9dac90d4aac1f49cc4c480c566d20267ceb53c8e827324b1eea0db06e491"
CLEAN_FORMATION = os.path.join(FIXTURES, "formation_page2.png")

#: 与 agent/lastwar_team.py 常量同值；测试里只当映射键用，不改判据。
TEAM_COUNT_ROI = (0, 160, 260, 60)
TOAST_ROI = (0, 330, 1280, 90)

#: 真帧实测：grid_centers()[0] = 左上格心；grid_centers()[2] = 第一行第三列格心。
CENTER_LEFT_TOP = (268, 246)
CENTER_ROW1_COL3 = (578, 246)

#: 单格角色（characters.json 里 buffPattern 只有一个 2），用来验证选人不越界。
SINGLE_CELL_HITS = {"阿尔卑斯": 1, "昆仑·不朽": 7, "幽兰": 6}


def _load(path, name):
    base._install_maa_stub()
    if AGENT not in sys.path:
        sys.path.insert(0, AGENT)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_team():
    return _load(TEAM_PATH, "lastwar_team_cells_under_test")


def load_page():
    """page 模块要 maa.agent.agent_server；在 base 的 stub 上补这一层，不连设备。"""
    base._install_maa_stub()
    maa = sys.modules["maa"]
    if not hasattr(maa, "agent"):
        agent_mod = types.ModuleType("maa.agent")
        server_mod = types.ModuleType("maa.agent.agent_server")

        class AgentServer(object):
            actions = {}
            recognitions = {}

            @classmethod
            def custom_action(cls, name):
                return lambda fn: fn

            @classmethod
            def custom_recognition(cls, name):
                return lambda fn: fn

        server_mod.AgentServer = AgentServer
        agent_mod.agent_server = server_mod
        maa.agent = agent_mod
        sys.modules["maa.agent"] = agent_mod
        sys.modules["maa.agent.agent_server"] = server_mod
    return _load(PAGE_PATH, "lastwar_page_cells_under_test")


def _fake_diag():
    fails = []
    notifies = []
    stages = []
    diag = types.SimpleNamespace(
        fail=lambda *a, **k: fails.append((a, k)),
        notify=lambda *a, **k: notifies.append((a, k)),
        stage=lambda *a, **k: stages.append((a, k)),
        done=lambda *a, **k: None,
    )
    return diag, fails, notifies, stages


def _fake_snapshot(count=5, team_power=50000):
    """P-239：快照 = 上阵数 + 战力 + 候选名单，不再有逐格名字。"""

    return {
        "count": count,
        "team_power": team_power,
        "candidate_names": ["旧%d" % (index + 1) for index in range(count)],
        "task_run": 0,
        "created_at": "test",
    }


def _patch_all(mod, **kw):
    # P-237h：_apply_plan 现在先读队伍快照；测试里给确定替身，别的断言口径不变。
    kw.setdefault("_read_board_snapshot", lambda ctx: _fake_snapshot())
    kw.setdefault("_write_state", lambda ctx, snapshot: None)
    kw.setdefault("read_team_power", lambda ctx, image: 50000)
    return base._patch(mod, **kw)


# ------------------------------------------------------------------
# a/b/c：cells_from_param —— interface 的 1 基 -> 内部 0 基
# ------------------------------------------------------------------

class CellsFromParamTest(unittest.TestCase):
    """a/b/c：面板勾的格子号（1-9）必须落成内部 index（0-8）。"""

    def setUp(self):
        self.page = load_page()

    def test_a_pick_1_and_3_become_internal_0_and_2(self):
        """a：勾「格子1、格子3」-> 内部 [0, 2]，不是 [1, 3]。"""

        cells, bad = self.page.cells_from_param({"pick_1": True, "pick_3": True})

        self.assertEqual((cells, bad), ([0, 2], False))

    def test_b_pick_9_becomes_8_and_passes_validation(self):
        """b：勾「格子9」-> [8]；旧代码给 9，_validate_cells 直接判越界。"""

        cells, bad = self.page.cells_from_param({"pick_9": True})

        self.assertEqual((cells, bad), ([8], False))

        mod = load_team()
        self.assertEqual(mod._validate_cells(list(cells)), ([8], ""))

    def test_b2_pick_all_nine_covers_whole_board(self):
        """b2：九格全勾 -> 内部 0..8 全在（面板到内部是满射，不丢格）。"""

        param = {"pick_%d" % n: True for n in range(1, 10)}

        cells, bad = self.page.cells_from_param(param)

        self.assertEqual((cells, bad), (list(range(9)), False))

    def test_c_empty_param_is_bad(self):
        """c：什么都没勾 -> ([], True)，绝不替用户选默认格。"""

        self.assertEqual(self.page.cells_from_param({}), ([], True))

    def test_c2_cells_list_is_one_based_input(self):
        """c2：param["cells"] 也是 1 基输入 -> [2, 4] 落成内部 [1, 3]。"""

        self.assertEqual(self.page.cells_from_param({"cells": [2, 4]}), ([1, 3], False))

    def test_c3_zero_in_cells_list_is_rejected(self):
        """c3：0 是 1 基下不存在的格子 -> bad（旧代码会当成内部 0 放行）。"""

        self.assertEqual(self.page.cells_from_param({"cells": [0]}), ([], True))

    def test_c4_out_of_range_and_non_int_rejected(self):
        """c4：越界 / 非整数 / 重复 / 空列表一律 bad。"""

        for raw in ([10], [-1], ["x"], [1, 1], []):
            self.assertEqual(self.page.cells_from_param({"cells": raw}), ([], True), raw)

    def test_c5_pick_wins_over_cells_list(self):
        """c5：pick_* 优先于 cells 列表（与改前契约一致）。"""

        param = {"pick_2": True, "cells": [5]}

        self.assertEqual(self.page.cells_from_param(param), ([1], False))


# ------------------------------------------------------------------
# d：选人只从勾选格里取；格号 - 格心一一对应
# ------------------------------------------------------------------

class PickCandidatesCellMappingTest(unittest.TestCase):
    """d：chosen.cell 必须 ∈ 勾选格，且 index 与九宫格位置对得上。"""

    def test_d_chosen_cells_are_the_checked_internal_cells(self):
        mod = load_team()

        plan = mod.pick_candidates(
            mod.CHARACTERS, {}, dict(SINGLE_CELL_HITS), need=2, cells=[0, 2], faction="山脉"
        )

        self.assertTrue(plan["ok"], plan)
        self.assertEqual([item["cell"] for item in plan["chosen"]], [0, 2])
        self.assertEqual([item["name"] for item in plan["chosen"]], ["阿尔卑斯", "幽兰"])

    def test_d2_grid_centers_match_cell_index(self):
        """d2：index0 = 左上格心、index2 = 第一行第三列；cell_index_at 反推得回原 index。"""

        mod = load_team()
        centers = mod.grid_centers()

        self.assertEqual(centers[0], CENTER_LEFT_TOP)
        self.assertEqual(centers[2], CENTER_ROW1_COL3)
        self.assertEqual(centers[0][1], centers[2][1], "0 和 2 在同一行")
        self.assertLess(centers[0][0], centers[2][0])

        for cell in range(9):
            self.assertEqual(mod.cell_index_at(*centers[cell]), cell)

    def test_d3_never_outside_checked_cells(self):
        """d3：只勾 1/3 两格（面板号）时，选人不得落到 index1/index3（旧 bug 的落点）。"""

        mod = load_team()
        checked = [0, 2]

        plan = mod.pick_candidates(
            mod.CHARACTERS,
            {7: "02"},
            dict(SINGLE_CELL_HITS),
            need=2,
            cells=checked,
            faction="山脉",
        )

        self.assertTrue(plan["ok"], plan)
        for item in plan["chosen"]:
            self.assertIn(item["cell"], checked)
        self.assertNotIn(1, [item["cell"] for item in plan["chosen"]])
        self.assertNotIn(3, [item["cell"] for item in plan["chosen"]])


# ------------------------------------------------------------------
# e：日志/面板文案一律 1 基
# ------------------------------------------------------------------

class CellLabelTest(unittest.TestCase):
    """e：给人看的格号是面板号（0->格1、8->格9），日志里也一样。"""

    def test_e1_cell_label_is_one_based(self):
        mod = load_team()

        self.assertEqual(mod.cell_label(0), 1)
        self.assertEqual(mod.cell_label(2), 3)
        self.assertEqual(mod.cell_label(8), 9)

    def test_e2_plan_reason_prints_panel_numbers(self):
        """e2：换人计划文案里写「→格1」「→格3」，不是「→格0」「→格2」。"""

        mod = load_team()

        plan = mod.pick_candidates(
            mod.CHARACTERS, {}, dict(SINGLE_CELL_HITS), need=2, cells=[0, 2], faction="山脉"
        )

        self.assertTrue(plan["ok"], plan)
        self.assertIn("→格1", plan["reason"])
        self.assertIn("→格3", plan["reason"])
        self.assertNotIn("→格0", plan["reason"])

    def test_e3_handler_logs_and_diag_use_panel_numbers(self):
        """e3：handle_request 的 diag.stage / 计划日志都是面板号（内部 [0,2] -> 勾选格=[1, 3]）。"""

        mod = load_team()
        mod.take_request()
        mod.request_team("山脉", [0, 2], 2)

        diag, fails, _notifies, stages = _fake_diag()
        saved = _patch_all(
            mod,
            diag=diag,
            _screencap=lambda ctx: "frame.png",
            _enter_formation=lambda ctx, image: (True, image, ""),
            _apply_faction_filter=lambda ctx, faction: True,
            _read_candidates=lambda ctx, image: (
                {1: "阿尔卑斯", 6: "幽兰"},
                {},
            ),
            _faction_hits=lambda names, faction=None: dict(SINGLE_CELL_HITS),
            _apply_plan=lambda ctx, plan, faction=None: True,
            _leave_formation=lambda ctx: True,
        )

        try:
            with self.assertLogs("laa.lastwar_team", level="INFO") as captured:
                ok = mod.handle_request(base.FakeContext(), base._Argv({}))
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok, fails)
        text = "\n".join(captured.output)
        self.assertIn("→格1", text)
        self.assertIn("→格3", text)
        self.assertTrue(
            any("勾选格=[1, 3]" in str(kw.get("detail", "") if kw else a) for a, kw in stages)
            or any("勾选格=[1, 3]" in str(a) for a, _kw in stages),
            "diag.stage 里应是面板号：%r" % (stages,),
        )


# ------------------------------------------------------------------
# f/g：上阵计数 / 「无法放置」toast 的真帧读数
# ------------------------------------------------------------------

_OCR = None
_SWITCHED_TO_FRAMEWORK = False


def _load_ocr():
    """tools/ocr_screenshot.py：真 MaaFW 离线 OCR（不连设备）。"""

    global _OCR
    if _OCR is not None:
        return _OCR

    binary = os.environ.get("MAAFW_BINARY_PATH")
    if not binary:
        binary = str(ROOT_PATH / "dist" / "B" / "runtimes" / "win-x64" / "native")
    os.environ["MAAFW_BINARY_PATH"] = binary
    binary_path = Path(binary)
    if str(ROOT_PATH / "tools") not in sys.path:
        sys.path.insert(0, str(ROOT_PATH / "tools"))

    # base 的假 maa 包会占住 sys.modules["maa"]，真 OCR 必须拿到真 maa：
    # 临时摘掉假包、导入完再装回去（已加载的 lastwar_* 模块仍持有旧引用，不受影响）。
    saved = {
        name: mod
        for name, mod in list(sys.modules.items())
        if name == "maa" or name.startswith("maa.")
    }
    for name in saved:
        sys.modules.pop(name, None)

    try:
        import ocr_screenshot
        from maa.library import Library

        global _SWITCHED_TO_FRAMEWORK
        if Library.is_agent_server():
            Library._is_agent_server = False
            Library._api_properties_initialized = False
            Library.open(binary_path, agent_server=False)
            Library._set_api_properties()
            _SWITCHED_TO_FRAMEWORK = True
    finally:
        sys.modules.update(saved)

    _OCR = ocr_screenshot
    return _OCR


class _OcrItem(object):
    def __init__(self, text, box):
        self.text = text
        self.box = box


class _OcrResult(object):
    def __init__(self, items):
        self.best_result = items[0] if items else None
        self.all_results = items


class _RealOcrContext(object):
    """只实现 lastwar_team._ocr_words 用到的 run_recognition，喂真帧给真 MaaFW。"""

    def __init__(self, ocr, tasker, controller):
        self._ocr = ocr
        self._tasker = tasker
        self._controller = controller
        self._cache = {}

    def run_recognition(self, node, image, pipeline_override=None):
        override = (pipeline_override or {}).get(node) or {}
        roi = list(override.get("roi") or [0, 0, 1280, 720])
        threshold = float(override.get("threshold") or 0.0)
        key = (str(image), tuple(roi))
        if key not in self._cache:
            array = image if not isinstance(image, str) else self._ocr.read_png(Path(image))
            self._controller.set_image(array)
            rows = self._ocr.probe(self._tasker, array, roi)
            self._cache[key] = [r for r in rows if float(r.get("score") or 0.0) >= threshold]
        return _OcrResult(
            [_OcrItem(row["text"], tuple(row["box"])) for row in self._cache[key]]
        )


_HARNESS = None


def _real_ocr_context():
    """一次构建、多处复用（build_tasker 2-3s，每帧 OCR 2.5-4s）。"""

    global _HARNESS
    if _HARNESS is not None:
        return _HARNESS
    try:
        ocr = _load_ocr()
        tmp = ROOT_PATH / ".tmp" / "p237f"
        tmp.mkdir(parents=True, exist_ok=True)
        ocr.Tasker.set_log_dir(str(tmp / "maa-log"))
        image = ocr.read_png(Path(TEAM_FULL))
        tasker, controller = ocr.build_tasker(image)
    except (Exception, SystemExit) as exc:
        raise unittest.SkipTest("MaaFW 离线 OCR 不可用：%s: %s" % (exc.__class__.__name__, exc))

    _HARNESS = _RealOcrContext(ocr, tasker, controller)
    return _HARNESS


def tearDownModule():
    global _SWITCHED_TO_FRAMEWORK
    if not _SWITCHED_TO_FRAMEWORK:
        return
    from maa.library import Library

    Library._is_agent_server = True
    Library._api_properties_initialized = False
    Library.open(Path(os.environ["MAAFW_BINARY_PATH"]), agent_server=True)
    Library._set_api_properties()
    _SWITCHED_TO_FRAMEWORK = False


class RealFrameTest(unittest.TestCase):
    """f/g：失败帧上「上阵 5/5」与 toast「无法放置」都能读出来；干净帧读不到 toast。"""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_team()
        cls.context = _real_ocr_context()

    def test_f_failure_frame_team_count_is_5(self):
        with open(TEAM_FULL, "rb") as fp:
            digest = hashlib.sha256(fp.read()).hexdigest()
        self.assertEqual(digest, TEAM_FULL_SHA256, "夹具必须与真机失败帧逐字节一致")

        self.assertEqual(self.mod.read_team_count(self.context, TEAM_FULL), 5)

    def test_f2_clean_frame_also_reads_5(self):
        self.assertEqual(self.mod.read_team_count(self.context, CLEAN_FORMATION), 5)

    def test_g_failure_frame_place_blocked(self):
        self.assertTrue(self.mod.read_place_blocked(self.context, TEAM_FULL))

    def test_g2_clean_frame_not_place_blocked(self):
        self.assertFalse(self.mod.read_place_blocked(self.context, CLEAN_FORMATION))

    def test_g3_roi_constants_match_real_frame(self):
        """ROI 与真机量好的值一致（改了这里等于改了识别口径）。"""

        self.assertEqual(list(self.mod.TEAM_COUNT_ROI), list(TEAM_COUNT_ROI))
        self.assertEqual(list(self.mod.TOAST_ROI), list(TOAST_ROI))
        self.assertEqual(self.mod.TEAM_CAP, 5)
        self.assertEqual(self.mod.PLACE_BLOCK_WORD, "无法放置")


class TeamReadParseTest(unittest.TestCase):
    """f3：计数/兜底解析的纯逻辑（不起真 OCR）。"""

    def _count(self, texts):
        mod = load_team()
        rows = [{"text": t, "box": (0, 0, 10, 10)} for t in texts]
        saved = _patch_all(mod, _ocr_words=lambda ctx, image, roi: rows)
        try:
            return mod.read_team_count(base.FakeContext(), "x.png")
        finally:
            base._restore(mod, saved)

    def test_f3_parses_both_slashes(self):
        self.assertEqual(self._count(["上阵：4/5"]), 4)
        self.assertEqual(self._count(["上阵：3／5"]), 3)
        self.assertEqual(self._count(["上阵 2 / 5"]), 2)

    def test_f4_returns_none_when_unreadable_or_out_of_range(self):
        self.assertIsNone(self._count([]))
        self.assertIsNone(self._count(["自动设置"]))
        self.assertIsNone(self._count(["上阵：7/5"]))

    def test_g4_place_blocked_word_match(self):
        mod = load_team()
        rows = [{"text": "无法放置，上阵人数已满！", "box": (0, 0, 10, 10)}]
        saved = _patch_all(mod, _ocr_words=lambda ctx, image, roi: rows)
        try:
            self.assertTrue(mod.read_place_blocked(base.FakeContext(), "x.png"))
        finally:
            base._restore(mod, saved)

        saved = _patch_all(mod, _ocr_words=lambda ctx, image, roi: [])
        try:
            self.assertFalse(mod.read_place_blocked(base.FakeContext(), "x.png"))
        finally:
            base._restore(mod, saved)


# ------------------------------------------------------------------
# h/i：_apply_plan 容量守卫
# ------------------------------------------------------------------

def _plan(cell=2, name="阿尔卑斯"):
    return {"chosen": [{"name": name, "slot": 1, "cell": cell, "width": 1}]}


class ApplyPlanCapacityTest(unittest.TestCase):
    """h/i：上阵 5/5 时不许往空格拖第 6 人（可读 abort），撤人腾出位才放。"""

    def test_h_full_team_and_empty_cell_aborts_before_drag(self):
        mod = load_team()
        diag, fails, _notifies, _stages = _fake_diag()
        place = mock.Mock(return_value=True)
        clear = mock.Mock(return_value=(True, "旧3"))

        saved = _patch_all(
            mod,
            diag=diag,
            _screencap=lambda ctx: "frame.png",
            read_cell_state=lambda image, index, roi=None, context=None: "empty",
            read_team_count=lambda ctx, image: 5,
            # P-237g：换人前会先 board_states 看勾选格有没有队员；这里给假图一个确定的九格读数。
            board_states=lambda image, roi=None, context=None: ["occupied"] * 9,
            _clear_cell=clear,
            _place_candidate=place,
        )
        try:
            with mock.patch.object(mod.time, "sleep"):
                ok = mod._apply_plan(base.FakeContext(), _plan())
        finally:
            base._restore(mod, saved)

        self.assertFalse(ok, "上阵已满还要拖 = 必然被游戏拒绝")
        self.assertEqual(place.call_count, 0, "守卫命中时一次拖拽都不许发")
        self.assertEqual(clear.call_count, 0, "目标格本来就是空的，不该去撤人")
        self.assertEqual(len(fails), 1, fails)

        actual = str(fails[0][1].get("actual") or "")
        expect = str(fails[0][1].get("expect") or "")
        self.assertIn("上阵已满", actual)
        self.assertIn("5/5", actual)
        self.assertIn("格 3", actual, "文案里的格号是面板号（内部 2 -> 格 3）")
        self.assertIn("换人前该格应有队员", expect)

    def test_i_clear_then_place_when_slot_freed(self):
        mod = load_team()
        diag, fails, _notifies, _stages = _fake_diag()
        place = mock.Mock(return_value=True)
        clear = mock.Mock(return_value=True)
        order = []

        def _clear(ctx, cell, expected=None):
            order.append(("clear", cell))
            return True, "旧3"

        def _place(ctx, name, cell, placed=None):
            order.append(("place", cell))
            return True

        saved = _patch_all(
            mod,
            diag=diag,
            _screencap=lambda ctx: "frame.png",
            read_cell_state=lambda image, index, roi=None, context=None: "occupied",
            read_team_count=lambda ctx, image: 5,
            # P-237g：换人前会先 board_states 看勾选格有没有队员；这里给假图一个确定的九格读数。
            board_states=lambda image, roi=None, context=None: ["occupied"] * 9,
            _clear_cell=_clear,
            _place_candidate=_place,
        )
        try:
            with mock.patch.object(mod.time, "sleep"):
                ok = mod._apply_plan(base.FakeContext(), _plan())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok, fails)
        self.assertEqual(order, [("clear", 2), ("place", 2)], "先撤空腾位，再拖入")

    def test_i2_unreadable_count_still_places_with_warning(self):
        """读不到上阵数 -> 不做容量判断（不猜），但日志必须留下一句 warning。"""

        mod = load_team()
        diag, fails, _notifies, _stages = _fake_diag()
        place = mock.Mock(return_value=True)

        saved = _patch_all(
            mod,
            diag=diag,
            _screencap=lambda ctx: "frame.png",
            read_cell_state=lambda image, index, roi=None, context=None: "empty",
            read_team_count=lambda ctx, image: None,
            # P-237g：换人前会先 board_states 看勾选格有没有队员；这里给假图一个确定的九格读数。
            board_states=lambda image, roi=None, context=None: ["occupied"] * 9,
            _place_candidate=place,
        )
        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
                    ok = mod._apply_plan(base.FakeContext(), _plan())
        finally:
            base._restore(mod, saved)

        self.assertTrue(ok, fails)
        self.assertEqual(place.call_count, 1)
        self.assertIn("上阵", "\n".join(captured.output))


# ------------------------------------------------------------------
# j：拖入被拒时的 toast 归因
# ------------------------------------------------------------------

class PlaceCandidateBlockedTest(unittest.TestCase):
    """j：verify_cell_occupied 不过时先看 toast，是「无法放置」就据实写，不写「读不到占用」。"""

    def _run(self, blocked, count=5):
        mod = load_team()
        diag, fails, _notifies, _stages = _fake_diag()
        saved = _patch_all(
            mod,
            diag=diag,
            _screencap=lambda ctx: "frame.png",
            _locate_slot=lambda ctx, image, name, allow_filter=False: 0,
            _slot_name=lambda ctx, slot: "阿尔卑斯",
            _swipe=lambda ctx, sx, sy, tx, ty, duration=0: None,
            verify_cell_occupied=lambda image, cell, roi=None, context=None: False,
            read_place_blocked=lambda ctx, image: blocked,
            read_team_count=lambda ctx, image: count,
            # P-238：二档会回队伍页实名读一次；这里桩成「读不出」，保持旧用例的重拖语义。
            read_roster=lambda ctx: None,
            # P-240：落点兜底要能定位到本帧命中，否则会按「找不到这张卡」提前退出。
            _find_name_box=lambda ctx, image, name: None,
            _scroll_candidates_to_top=lambda ctx: True,
            _locate_slot_from_top=lambda ctx, name: 0,
        )
        try:
            with mock.patch.object(mod.time, "sleep"):
                with self.assertLogs("laa.lastwar_team", level="WARNING") as captured:
                    ok = mod._place_candidate(base.FakeContext(), "阿尔卑斯", 2)
        finally:
            base._restore(mod, saved)
        return mod, ok, fails, "\n".join(captured.output)

    def test_j_blocked_toast_is_reported_as_place_rejected(self):
        _mod, ok, fails, text = self._run(True)

        self.assertFalse(ok)
        self.assertEqual(len(fails), 1, fails)
        actual = str(fails[0][1].get("actual") or "")
        expect = str(fails[0][1].get("expect") or "")
        self.assertIn("无法放置", actual)
        self.assertIn("无法放置", text)

    def test_j2_without_toast_keeps_original_wording_with_panel_cell(self):
        _mod, ok, fails, text = self._run(False)

        self.assertFalse(ok)
        self.assertEqual(len(fails), 1, fails)
        actual = str(fails[0][1].get("actual") or "")
        self.assertIn("格 3", actual, "未命中 toast 时保留原文案，但格号必须是面板号")
        self.assertNotIn("无法放置", actual)
        self.assertIn("上阵", text, "未命中 toast 时补一句上阵计数，方便定位")


if __name__ == "__main__":
    unittest.main(verbosity=2)
