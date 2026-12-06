# -*- coding: utf-8 -*-
"""P-228 角斗场「滑满上限仍无可推关卡」离线回归（星数校核 + 通关章位置闸）。

不连设备：截图 / 星数 OCR / 取证落盘 / state 落盘 / 关卡扫描 / 点卡 全部打桩。

实机病灶（.tmp/verify-1126/cases/arena/20261126-214451）：任务从选角页起跑、
last_round 起点 0，先重打了已通关的回合1-6；21:55:13 那张「回合7」卡点击 x=1047，
章窗口被列表右界裁成 33x100 的纯灰背景条，灰像素 (165,170,165) 落在 CLEAR 判据里，
748 >= 710 ⇒ last_round 被误推成 7 ⇒ 回合7 的卡被 choose_stages 永久过滤 ⇒
21:55:34 / 21:56:52 / 21:58:06 三次「连续滑动 10 次仍找不到可推的关卡」⇒ 803s FAIL。
像素量测（film/0227_215512.png、0234_215531.png）：回合7 三张卡 223/309/111 < 710，
回合5/6 的真章 1267/992 >= 710，右带「>>」整窗 752~1232 >= 710。

本文件锁死的契约：
1. 章窗口量不准（被列表边界裁掉 / 伸进右侧暗角带）就不量（fail-closed），
   交给「点开看有没有详情面板」的取证路径；
2. 推关穷尽时用地图右下「累计获得 X/27」校核（两次读数一致才算）：
   已完成回合 < last_round ⇒ 回退进度后继续推（CORRECT），
   否则/读不到/读数不一致 ⇒ 维持 task_fail（PENDING / UNKNOWN），绝不默认成功；
3. 校核不点屏幕、不写 state（回退由 run() 调 clamp_last_round 做）；
4. run() 在「三张卡都打不开且 last_round 推不动」时必须收口，不许再滑同一列（死循环）；
5. 本轮出现过「点得进却打不开」的卡（stuck_on_clickable）时不做校核 —— 那是画面被遮挡，
   不是「没得推」，回退只会掩盖真异常。
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"
# 默认测工作树里的实现；JDC_PUSH_EXHAUST_MODULE 指向别的版本用来复现红证
# （例：git show HEAD:agent/jdc_route_push.py > .tmp/p228b/head_jdc_route_push.py）
MODULE_PATH = Path(
    os.environ.get("JDC_PUSH_EXHAUST_MODULE")
    or (AGENT_DIR / "jdc_route_push.py")
)
ARENA_PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "角斗场.json"

# 实机取证帧：优先用版本库里的固定帧（tools/fixtures/jdc_arena，可跨机器回归），
# 缺了再退回本机 .tmp 的原始 case 目录（2026-11-26 21:44 角斗场轮）。
# 两处都缺时像素回归整体 skip —— 但那条 skip 只应出现在没有 fixtures 的旧检出上。
FIXTURE_DIR = ROOT / "tools" / "fixtures" / "jdc_arena"
CASE_DIR = ROOT / ".tmp" / "verify-1126" / "cases" / "arena" / "20261126-214451"


def _frame(name):
    fixture = FIXTURE_DIR / name
    if fixture.exists():
        return fixture
    return CASE_DIR / "film" / name


FRAME_0234 = _frame("0234_215531.png")    # 21:55:31 回合7 三列在左（没通关）
FRAME_0227 = _frame("0227_215512.png")    # 21:55:12 回合5/6/7（5、6 已通关）

# 死循环看门狗：正常用例的 screencap 次数只有个位数~十几次
MAX_SCREENCAPS = 400


def _install_maa_stub():
    maa = types.ModuleType("maa")

    custom_action = types.ModuleType("maa.custom_action")

    class CustomAction:
        class RunArg:
            pass

    custom_action.CustomAction = CustomAction

    context_module = types.ModuleType("maa.context")

    class Context:
        pass

    context_module.Context = Context

    maa.custom_action = custom_action
    maa.context = context_module

    sys.modules["maa"] = maa
    sys.modules["maa.custom_action"] = custom_action
    sys.modules["maa.context"] = context_module


def _load_module():
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))

    spec = importlib.util.spec_from_file_location(
        "jdc_push_exhaust_under_test",
        MODULE_PATH
    )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Controller:
    def __init__(self, ctx):
        self.post_click = ctx._post_click
        self.post_swipe = ctx._post_swipe


class _Tasker:
    def __init__(self, ctx):
        self.controller = _Controller(ctx)


class FakeContext:
    """能跑 read_push_stars / cross_check_push_exhausted / run() 的最小 context 桩。"""

    def __init__(self, guard=None):
        self.guard = guard
        self.clicks = []
        self.swipes = []
        self.overrides = []
        self.recognition_calls = []
        self.recognition_result = None
        self.tasker = _Tasker(self)

    def _tick(self):
        if self.guard is not None:
            self.guard()

    def _post_click(self, x, y):
        self._tick()
        self.clicks.append((x, y))
        return types.SimpleNamespace(
            wait=lambda: types.SimpleNamespace(get=lambda *a, **k: "shot")
        )

    def _post_swipe(self, *args, **kwargs):
        self._tick()
        self.swipes.append(tuple(args))
        return types.SimpleNamespace(wait=lambda: types.SimpleNamespace(get=lambda *a, **k: None))

    def run_recognition(self, node, image, pipeline_override=None):
        self.recognition_calls.append(
            {
                "node": node,
                "override": pipeline_override
            }
        )
        return self.recognition_result

    def override_next(self, node_name, next_list):
        self.overrides.append(
            {
                "node": node_name,
                "next": list(next_list)
            }
        )


class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


class _TimeShim:
    def __init__(self):
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)


def _stage(round_number, tag="aoe", point=(210, 170)):
    return {
        "round": round_number,
        "tag": tag,
        "tag_text": {
            "aoe": "群体",
            "dot": "持续",
            "ret": "反击",
            "extra": "额外"
        }.get(tag, tag),
        "click_point": point
    }


class ExhaustTestBase(unittest.TestCase):
    """统一打桩：所有外部副作用（截图/OCR/点击/滑动/落盘/取证）都不外泄。"""

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.m = _load_module()

    def setUp(self):
        m = self.m

        self.saves = []
        self.seeds = []
        self.dumped = []
        self.advanced = []
        self.star_reads = []
        self.star_read_calls = 0
        self.notifications = []
        self.stages = []
        self.screencaps = 0
        self.guard_tripped = False
        self.seed_count_at_clamp = None
        self.time = _TimeShim()

        self.log_capture = _LogCapture()
        m.log.addHandler(self.log_capture)
        m.log.setLevel(logging.DEBUG)

        self.scan_fn = lambda context, image, roi: list(self.stages)
        self.enter_fn = lambda context, stage, param, node: m.ENTER_BATTLE
        self.advance_impl = None

        self.ctx = FakeContext(guard=self._guard)

        self._originals = []
        self._patch(m, "screencap", self._screencap)
        self._patch(m, "time", self.time)
        self._patch(m, "_dump_jdc_frame", self._dump)
        self._patch(m, "swipe_forward", self._swipe)
        self._patch(m, "get_route", lambda: ["extra", "aoe"])
        self._patch(m, "scan_stages", lambda context, image, roi: self.scan_fn(context, image, roi))
        self._patch(m, "enter_stage", lambda context, stage, param, node: self.enter_fn(context, stage, param, node))
        self._patch(m, "seed_last_round_from_stamps_stable", self._seed)
        self._patch(m, "advance_cleared_round", self._advance)
        self._patch(m, "_ocr_texts", self._ocr)
        self._patch(m.diag, "notify", lambda message, level="info": self.notifications.append(("notify", level, message)))
        self._patch(m.diag, "stage", lambda name, detail="", result="enter": self.notifications.append(("stage", result, detail)))
        self._patch(m.diag, "fail", lambda cond, actual, expect=None, frame=None, step=None: self.notifications.append(("fail", str(cond), str(actual), str(expect), str(frame))))

        self._patch(m.jdc, "save_jdc_state", lambda: self.saves.append(dict(jdc_state(m))))
        self._patch(m.jdc, "load_jdc_state", lambda: None)

        m.jdc.jdc_preliminary = [{"name": "测试角色"}]
        m.jdc.jdc_route_last_round = 0
        m.jdc.jdc_push_fail_streak = 0

    def tearDown(self):
        self.m.log.removeHandler(self.log_capture)

        for target, name, original in reversed(self._originals):
            setattr(target, name, original)

    # ---- 桩 ----------------------------------------------------------------

    def _patch(self, target, name, replacement):
        self._originals.append((target, name, getattr(target, name)))
        setattr(target, name, replacement)

    def _guard(self):
        if self.guard_tripped:
            return
        if (len(self.ctx.swipes) + len(self.ctx.clicks)) > MAX_SCREENCAPS:
            self.guard_tripped = True
            raise RuntimeError("看门狗：点击/滑动超过 %d 次，疑似死循环" % MAX_SCREENCAPS)

    def _screencap(self, context):
        self.screencaps += 1
        if self.screencaps > MAX_SCREENCAPS:
            self.guard_tripped = True
            raise RuntimeError("看门狗：screencap 超过 %d 次，疑似死循环" % MAX_SCREENCAPS)
        return "frame"

    def _dump(self, context, name):
        self.dumped.append(name)
        return "debug/" + name

    def _swipe(self, context):
        self.ctx._post_swipe("swipe")

    def _seed(self, context, stages, roi, reference_image=None):
        self.seeds.append(len(stages))
        return False

    def _ocr(self, context, image, node_name, expected, roi):
        self.star_read_calls += 1
        if self.star_reads:
            return list(self.star_reads.pop(0))
        return []

    def _advance(self, round_number, tried):
        self.advanced.append((round_number, tried))
        if self.advance_impl is not None:
            return self.advance_impl(round_number, tried)
        # 真机行为：raise_last_round 只向上，能推进就返回 True
        return self.m.raise_last_round(
            round_number,
            "测试桩：回合%d 三张卡均无面板" % round_number
        )

    # ---- 辅助 --------------------------------------------------------------

    def _logs(self, level=None):
        out = []
        for record in self.log_capture.records:
            if level is None or record.levelname == level:
                out.append(record.getMessage())
        return out

    def _run(self, node="模拟军演_角斗场_推关", param=None):
        argv = types.SimpleNamespace(
            node_name=node,
            custom_action_param=json.dumps(param or {}, ensure_ascii=False)
        )
        return self.m.JdcRoutePush().run(self.ctx, argv)

    def _abort_overrides(self, node="模拟军演_角斗场_推关"):
        return [
            item for item in self.ctx.overrides
            if item["node"] == node and item["next"] == [self.m.JDC_ABORT_NODE]
        ]


def jdc_state(module):
    return {
        "last_round": int(getattr(module, "jdc_route_last_round", 0) or 0),
        "streak": int(getattr(module, "jdc_push_fail_streak", 0) or 0)
    }


class ParseStarsTest(unittest.TestCase):
    """「累计获得 18/27」→ 18；任何可疑输入都返回 None。"""

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.m = _load_module()

    def test_parses_backend_stars(self):
        self.assertEqual(self.m.parse_push_stars(["累计获得 18/27"]), 18)
        self.assertEqual(self.m.parse_push_stars(["累计获得15/27"]), 15)

    def test_parses_fullwidth_digits_and_slash(self):
        self.assertEqual(self.m.parse_push_stars(["累计获得１８／２７"]), 18)

    def test_rejects_wrong_total(self):
        self.assertIsNone(self.m.parse_push_stars(["累计获得 18/30"]))

    def test_rejects_stars_larger_than_total(self):
        self.assertIsNone(self.m.parse_push_stars(["累计获得 30/27"]))

    def test_zero_stars_is_valid(self):
        self.assertEqual(self.m.parse_push_stars(["累计获得 0/27"]), 0)

    def test_returns_none_without_number(self):
        self.assertIsNone(self.m.parse_push_stars([]))
        self.assertIsNone(self.m.parse_push_stars(["回合7 群体"]))
        self.assertIsNone(self.m.parse_push_stars([None, ""]))


class StampRoiGateTest(unittest.TestCase):
    """章窗口的位置闸：量不准就不量（判据/阈值/窗口偏移都没动）。"""

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.m = _load_module()
        cls.roi = list(cls.m.JDC_STAGE_SEARCH_ROI)

    def test_accepts_normal_map_card(self):
        self.assertEqual(self.m.clear_stamp_roi((210, 170), self.roi), [360, 162, 100, 100])

    def test_window_size_never_shrinks(self):
        box = self.m.clear_stamp_roi((210, 170), self.roi)
        self.assertEqual(box[2:], [100, 100])

    def test_rejects_window_clipped_by_right_edge(self):
        # 实机误命中现场：点击 x=1047 → 窗口 1197..1297，被列表右界 1230 裁成 33x100
        self.assertIsNone(self.m.clear_stamp_roi((1047, 169), self.roi))

    def test_rejects_window_inside_right_band(self):
        # 整窗没被裁，但整个落进右侧「>>」暗角带（实测 752~1232 px ≥ 710）
        self.assertIsNone(self.m.clear_stamp_roi((900, 169), self.roi))

    def test_rejects_window_below_bottom_edge(self):
        # 底部那行卡：bottom 567 > 列表底 544
        self.assertIsNone(self.m.clear_stamp_roi((210, 475), self.roi))

    def test_rejects_window_left_of_roi(self):
        self.assertIsNone(self.m.clear_stamp_roi((0, 169), self.roi))


class CrossCheckTest(ExhaustTestBase):
    """校核三态；不点屏幕、不写 state、只留一张取证帧。"""

    def test_correct_when_state_ahead_of_stars(self):
        self.star_reads = [["累计获得 18/27"], ["累计获得 18/27"]]
        verdict, completed, frame = self.m.cross_check_push_exhausted(self.ctx, 7)
        self.assertEqual((verdict, completed), (self.m.PUSH_EXHAUST_CORRECT, 6))
        self.assertEqual(frame, "debug/jdc_push_exhaust_progress.png")
        self.assertEqual(self.ctx.clicks, [])
        self.assertEqual(self.saves, [])

    def test_pending_when_stars_ahead_of_state(self):
        self.star_reads = [["累计获得 18/27"], ["累计获得 18/27"]]
        verdict, completed, _ = self.m.cross_check_push_exhausted(self.ctx, 5)
        self.assertEqual((verdict, completed), (self.m.PUSH_EXHAUST_PENDING, 6))

    def test_unknown_when_stars_unreadable(self):
        self.star_reads = [[]]
        verdict, completed, frame = self.m.cross_check_push_exhausted(self.ctx, 7)
        self.assertEqual((verdict, completed), (self.m.PUSH_EXHAUST_UNKNOWN, None))
        self.assertEqual(frame, "debug/jdc_push_exhaust_progress.png")
        # 读不到就不再读第二次：省一次截图，也避免「第二次读到了就采信」
        self.assertEqual(self.star_read_calls, 1)

    def test_unknown_when_two_reads_disagree(self):
        self.star_reads = [["累计获得 18/27"], ["累计获得 21/27"]]
        verdict, completed, _ = self.m.cross_check_push_exhausted(self.ctx, 7)
        self.assertEqual((verdict, completed), (self.m.PUSH_EXHAUST_UNKNOWN, None))
        self.assertEqual(self.star_read_calls, 2)

    def test_unknown_when_total_is_not_27(self):
        self.star_reads = [["累计获得 18/30"], ["累计获得 18/30"]]
        verdict, completed, _ = self.m.cross_check_push_exhausted(self.ctx, 7)
        self.assertEqual((verdict, completed), (self.m.PUSH_EXHAUST_UNKNOWN, None))


class RunExhaustTest(ExhaustTestBase):
    """run() 的三条去向 + 两条死循环回归。"""

    def test_exhaust_with_state_ahead_corrects_then_pushes_next_round(self):
        self.m.jdc.jdc_route_last_round = 7
        self.star_reads = [["累计获得 18/27"], ["累计获得 18/27"]]

        real_clamp = self.m.clamp_last_round

        def clamp(value, source):
            self.seed_count_at_clamp = len(self.seeds)
            return real_clamp(value, source)

        self._patch(self.m, "clamp_last_round", clamp)

        # 前 10 次扫描没有候选（回合7 被 last_round=7 过滤掉）；回退到 6 之后回合7 可推
        def scan(context, image, roi):
            if self.m.jdc.jdc_route_last_round >= 7:
                return [_stage(7)]
            if self.advanced or self.seeds:
                return [_stage(7)]
            return []

        self.scan_fn = scan

        self.assertTrue(self._run())

        self.assertEqual(jdc_state(self.m.jdc)["last_round"], 6)
        self.assertEqual(self._abort_overrides(), [])
        self.assertEqual(self.ctx.clicks, [])
        self.assertEqual(len(self.ctx.swipes), self.m.JDC_MAX_SWIPE - 1)
        self.assertTrue(
            any("回退到 6 后继续推关" in text for text in self._logs()),
            self._logs()
        )
        # 回退之后本轮不再用通关章抬进度（否则「章抬一次→星数拉回一次」乒乓）
        self.assertIsNotNone(self.seed_count_at_clamp)
        self.assertEqual(len(self.seeds), self.seed_count_at_clamp)

    def test_exhaust_unknown_still_fails_without_blind_clicks(self):
        self.m.jdc.jdc_route_last_round = 7
        self.m.jdc.jdc_push_fail_streak = 2  # 这一轮就撞 3 连护栏
        self.star_reads = [[]]              # 读不到「累计获得」

        self.assertTrue(self._run())

        self.assertEqual(len(self._abort_overrides()), 1)
        # 不盲点固定坐标：整轮没有任何点击
        self.assertEqual(self.ctx.clicks, [])
        self.assertIn("jdc_push_exhaust_progress.png", self.dumped)
        self.assertIn("jdc_push_no_battle_3.png", self.dumped)
        self.assertTrue(
            any(
                "读不到" in text and "累计获得" in text
                for text in self._logs("WARNING") + self._logs("ERROR")
            ),
            self._logs()
        )

    def test_exhaust_pending_fails_with_reason(self):
        self.m.jdc.jdc_route_last_round = 7
        self.m.jdc.jdc_push_fail_streak = 2
        self.star_reads = [["累计获得 24/27"], ["累计获得 24/27"]]

        self.assertTrue(self._run())

        self.assertEqual(len(self._abort_overrides()), 1)
        self.assertEqual(self.ctx.clicks, [])
        reasons = [
            item[2] for item in self.notifications if item[0] == "fail"
        ]
        self.assertTrue(
            any("仍有未处理回合" in reason and "已完成 8 回合" in reason for reason in reasons),
            reasons
        )

    def test_exhaust_disagreeing_reads_fail(self):
        self.m.jdc.jdc_route_last_round = 7
        self.m.jdc.jdc_push_fail_streak = 2
        self.star_reads = [["累计获得 18/27"], ["累计获得 21/27"]]

        self.assertTrue(self._run())

        self.assertEqual(len(self._abort_overrides()), 1)
        self.assertEqual(self.ctx.clicks, [])
        self.assertTrue(
            any("两次读数不一致" in text for text in self._logs("WARNING")),
            self._logs()
        )

    def test_blocked_candidate_skips_cross_check(self):
        """三张卡都点不进去 ⇒ 不做星数校核（画面被遮挡 ≠ 没得推）。"""
        self.m.jdc.jdc_route_last_round = 6
        self.m.jdc.jdc_push_fail_streak = 2

        self.scan_fn = lambda context, image, roi: [
            _stage(7, "aoe", (210, 170)),
            _stage(7, "aoe", (210, 322)),
            _stage(7, "ret", (217, 475))
        ]
        self.enter_fn = lambda context, stage, param, node: self.m.ENTER_BLOCKED

        self.assertTrue(self._run())

        # advance 真的把 last_round 抬到 7（真机行为），同列卡随即被过滤 ⇒ 滑到上限收口
        self.assertEqual(self.advanced, [(7, 3)])
        self.assertEqual(jdc_state(self.m.jdc)["last_round"], 7)
        self.assertEqual(len(self._abort_overrides()), 1)
        self.assertEqual(self.ctx.clicks, [])
        self.assertNotIn("jdc_push_exhaust_progress.png", self.dumped)
        self.assertFalse(self.guard_tripped)

    def test_blocked_without_progress_stops_instead_of_looping(self):
        """三张卡都打不开、last_round 又推不动 ⇒ 收口，不许再滑同一列（挂死回归）。"""
        self.m.jdc.jdc_route_last_round = 6
        self.m.jdc.jdc_push_fail_streak = 2

        self.scan_fn = lambda context, image, roi: [
            _stage(7, "aoe", (210, 170)),
            _stage(7, "aoe", (210, 322)),
            _stage(7, "ret", (217, 475))
        ]
        self.enter_fn = lambda context, stage, param, node: self.m.ENTER_BLOCKED
        self.advance_impl = lambda round_number, tried: False  # 旧桩：推不动（曾经的挂死条件）

        self.assertTrue(self._run())

        self.assertFalse(self.guard_tripped)
        self.assertEqual(self.ctx.swipes, [])
        self.assertEqual(len(self._abort_overrides()), 1)
        self.assertEqual(jdc_state(self.m.jdc)["last_round"], 6)
        reasons = [item[2] for item in self.notifications if item[0] == "fail"]
        self.assertTrue(
            any("推不动也退不出这一列" in reason for reason in reasons),
            reasons
        )


@unittest.skipUnless(
    FRAME_0234.exists() and FRAME_0227.exists(),
    "缺少实机取证帧 .tmp/verify-1126/cases/arena/20261126-214451/film"
)
class RealFrameStampTest(unittest.TestCase):
    """实机帧像素回归：锁住「回合7 没通关」「右带整窗过判据」这两个事实。"""

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.m = _load_module()

        data = json.loads(ARENA_PIPELINE.read_text(encoding="utf-8"))
        params = data["角斗场_通关章识别"]["recognition"]["param"]

        cls.lower = list(params["lower"])
        cls.upper = list(params["upper"])
        cls.count = int(params["count"])

        from PIL import Image

        cls.frames = {
            "0227": Image.open(FRAME_0227).convert("RGB"),
            "0234": Image.open(FRAME_0234).convert("RGB")
        }

    def _count(self, frame, box):
        import numpy as np

        left, top, width, height = box
        crop = np.asarray(
            self.frames[frame].crop((left, top, left + width, top + height))
        ).astype(int)

        mask = np.ones(crop.shape[:2], dtype=bool)

        for channel, (low, high) in enumerate(zip(self.lower, self.upper)):
            mask &= (crop[:, :, channel] >= low) & (crop[:, :, channel] <= high)

        return int(mask.sum())

    def _window(self, point):
        dx, dy, width, height = self.m.JDC_CLEAR_STAMP_WINDOW
        return [point[0] + dx, point[1] + dy, width, height]

    def test_round7_cards_have_no_clear_stamp(self):
        # 21:55:31 三张回合7 卡：卡面 + 灰底，没有任何青色 CLEAR 圆环
        for point, expected in [((210, 170), 223), ((210, 322), 309), ((217, 475), 111)]:
            box = self._window(point)
            pixels = self._count("0234", box)
            self.assertLess(pixels, self.count, (point, box, pixels))
            self.assertEqual(pixels, expected, (point, box, pixels))

    def test_cleared_cards_still_hit(self):
        # 21:55:12 回合5/6 已经通关的卡：青色圆环 + CLEAR 白字
        for point, expected in [((307, 169), 1267), ((675, 322), 992)]:
            box = self._window(point)
            pixels = self._count("0227", box)
            self.assertGreaterEqual(pixels, self.count, (point, box, pixels))
            self.assertEqual(pixels, expected, (point, box, pixels))

    def test_clipped_gray_strip_would_have_false_hit(self):
        """锁定病灶：旧夹窗 (1197,161,33,100) 的纯灰背景 748 px ≥ 710。"""
        pixels = self._count("0234", [1197, 161, 33, 100])
        self.assertGreaterEqual(pixels, self.count, pixels)
        # 新代码对这一列直接不量
        self.assertIsNone(
            self.m.clear_stamp_roi((1047, 169), self.m.JDC_STAGE_SEARCH_ROI)
        )


class PipelineWiringTest(unittest.TestCase):
    """模块常量必须和 pipeline 里唯一那份真值对上。"""

    @classmethod
    def setUpClass(cls):
        _install_maa_stub()
        cls.m = _load_module()
        cls.data = json.loads(ARENA_PIPELINE.read_text(encoding="utf-8"))

    def test_push_node_param_matches_module(self):
        param = self.data["模拟军演_角斗场_推关"]["action"]["param"]["custom_action_param"]
        self.assertEqual(param["star_roi"], self.m.JDC_STAR_ROI)
        self.assertEqual(param["stage_search_roi"], self.m.JDC_STAGE_SEARCH_ROI)

    def test_clear_stamp_node_params(self):
        node = self.data["角斗场_通关章识别"]["recognition"]
        self.assertEqual(node["type"], "ColorMatch")
        self.assertEqual(node["param"]["lower"], [0, 151, 151])
        self.assertEqual(node["param"]["upper"], [170, 255, 255])
        self.assertEqual(node["param"]["count"], 710)
        self.assertEqual(node["param"]["method"], 4)

    def test_abort_node_exists(self):
        self.assertIn(self.m.JDC_ABORT_NODE, self.data)

    def test_no_fake_success_path(self):
        """早期「读入口页进度 ⇒ 改道 角斗场_收尾收工 判成功」已废：不许回来。"""
        self.assertFalse(hasattr(self.m, "JDC_PUSH_DONE_NODE"))
        self.assertFalse(hasattr(self.m, "read_entry_progress_from_map"))


if __name__ == "__main__":
    unittest.main()
