# -*- coding: utf-8 -*-
"""扫荡弹窗「按体力算次数」的离线测试。

覆盖 Custom 动作 `set_sweep_count_by_stamina`：次数必须完全由
「当前体力（含体力药恢复量）÷ 单次消耗」得出，且任何读不准的情况都要
报错停止，不允许猜测性点击。OCR 与点击都在这里打桩，不连模拟器。
"""

from pathlib import Path
from types import SimpleNamespace
import ast
import json
import logging
import shutil
import sys
import tempfile


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

import daily_stamina_pipeline as pipeline  # noqa: E402
from daily_stamina import plan_consume_all  # noqa: E402


def test_stale_planned_count_is_clamped_to_live_dialog_stamina():
    assert pipeline._fit_sweep_target(10, 72, 35) == 2
    assert pipeline._fit_sweep_target(2, 72, 35) == 2
    assert pipeline._fit_sweep_target(10, 30, 35) == 0


def test_real_click_posts_the_click_instead_of_only_checking_the_stop_flag():
    """P-125 回归：_click 必须真的 post_click，不能退化成只剩 ensure_running。

    本用例**不打桩 pipeline._click**（上一轮的坑就是所有用例都把它替换成录点函数，
    真实实现一次都没跑）；这里直接调真实函数，只把 ensure_running 换成计数替身。
    """
    posted = []

    class Controller:
        def post_click(self, x, y):
            posted.append((x, y))
            return SimpleNamespace(wait=lambda: None)

    context = SimpleNamespace(tasker=SimpleNamespace(controller=Controller()))
    guarded = []
    original_guard = pipeline.ensure_running
    try:
        pipeline.ensure_running = lambda _context: guarded.append(1)
        pipeline._click(context, 100, 200)
        # 坐标统一 int()：与本仓其它 post_click 写法一致（infra_shift.py:89 等同形）
        pipeline._click(context, 100.9, "200")
    finally:
        pipeline.ensure_running = original_guard

    assert posted == [(100, 200), (100, 200)], posted
    assert guarded == [1, 1], "每次点击前必须过一次 ensure_running"


def test_real_swipe_posts_the_swipe_after_checking_the_stop_flag():
    """真实 _swipe 测试（不打桩 pipeline._swipe）：校验 ensure_running 与 post_swipe(int...) 调用。"""
    posted = []

    class Controller:
        def post_swipe(self, x1, y1, x2, y2, duration):
            posted.append((x1, y1, x2, y2, duration))
            return SimpleNamespace(wait=lambda: None)

    context = SimpleNamespace(tasker=SimpleNamespace(controller=Controller()))
    guarded = []
    original_guard = pipeline.ensure_running
    try:
        pipeline.ensure_running = lambda _context: guarded.append(1)
        pipeline._swipe(context, 500, 560, 285, 560)
        pipeline._swipe(context, 500.9, "560", 285.1, "560", "700")
    finally:
        pipeline.ensure_running = original_guard

    assert posted == [(500, 560, 285, 560, 650), (500, 560, 285, 560, 700)], posted
    assert all(all(type(v) is int for v in item) for item in posted), posted
    assert guarded == [1, 1], "每次滑动前必须过一次 ensure_running"


def _dead_code_after_return(source):
    """返回 [(所属函数名, 行号)]：同一代码块里 return/raise 之后还有语句。

    只查「同一 block 内 return 后面还跟着语句」这一种形态 —— 上一版回归正是
    点击语句被挤到 _fit_sweep_target 的 return 之后，普通测试看不到、import 也不报错。
    """
    tree = ast.parse(source)
    findings = []
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list) or not block:
                continue
            if not isinstance(block[0], ast.stmt):
                continue
            for index, stmt in enumerate(block):
                if isinstance(stmt, (ast.Return, ast.Raise)) and index + 1 < len(block):
                    findings.append((getattr(node, "name", "<module>"), stmt.lineno))
                    break
    return findings


def test_no_statement_survives_a_return_in_the_pipeline_source():
    """静态防呆：agent/daily_stamina_pipeline.py 里不许有 return 之后的死代码。

    同时断言这条检查对本次回归的形状确实会报红 —— 否则它就是个永远绿的摆设。
    """
    source = (ROOT / "agent" / "daily_stamina_pipeline.py").read_text(encoding="utf-8")
    assert _dead_code_after_return(source) == []

    buggy = (
        "def _click(context, x, y):\n"
        "    ensure_running(context)\n"
        "\n"
        "\n"
        "def _fit_sweep_target(target, stamina, cost):\n"
        "    if target < 1:\n"
        "        return 0\n"
        "    return min(target, stamina // cost)\n"
        "    context.tasker.controller.post_click(int(x), int(y)).wait()\n"
        "    ensure_running(context)\n"
    )
    assert [name for name, _line in _dead_code_after_return(buggy)] == ["_fit_sweep_target"]

def test_noisy_stamina_ocr_uses_current_value():
    assert pipeline._parse_stamina_ocr(["2724"]) == 72
    assert pipeline._parse_stamina_ocr(["5HZ1240"]) == 51
    assert pipeline._parse_stamina_ocr(["/3/240"]) == 3


class Recorder:
    """记录点击、滑动与动态改写的后继节点，替代真实任务上下文。"""

    def __init__(self):
        self.clicks = []
        self.swipes = []
        self.overrides = []


def _ocr_script(values):
    """按调用顺序返回读数，用完后一直返回最后一个。"""

    def reader(_context, _node, _image, _roi):
        if not values:
            return None
        return values.pop(0) if len(values) > 1 else values[0]

    return reader


def _make_context(recorder):
    def post_click(x, y):
        recorder.clicks.append((x, y))
        return SimpleNamespace(wait=lambda: None)

    def post_swipe(x1, y1, x2, y2, duration):
        recorder.swipes.append((x1, y1, x2, y2, duration))
        return SimpleNamespace(wait=lambda: None)

    class ScreenshotRequest:
        def wait(self):
            return self

        def get(self):
            return object()

    def override_next(node, next_nodes):
        recorder.overrides.append((node, list(next_nodes)))

    return SimpleNamespace(
        override_next=override_next,
        tasker=SimpleNamespace(
            controller=SimpleNamespace(
                post_click=post_click,
                post_swipe=post_swipe,
                post_screencap=lambda: ScreenshotRequest(),
            )
        )
    )


_MISSING = object()


def _fuel_script(fuel_cost):
    """按帧顺序或固定值返回 _read_sweep_fuel_cost 的打桩消耗值。"""
    if isinstance(fuel_cost, list):
        items = list(fuel_cost)

        def reader(_context, _image):
            if not items:
                return None
            return items.pop(0) if len(items) > 1 else items[0]

        return reader
    return lambda _context, _image: fuel_cost


def _run(operation, session, ocr_values, param=None, panel=(None, None), fuel_cost=None):
    """跑一次动作，返回 (结果, 记录器, 动作跑完时的 _SESSION 快照)。

    `panel` 是双行联合框兜底的返回值 (before, after)；默认读不到，
    需要的用例显式传 (240, 0) 这类形状（见 _ocr_sweep_panel_fallback 的实机证据）。
    `fuel_cost` 是右侧确认按钮「燃料 -X」兜底返回值（默认 None 读不到）。
    """
    recorder = Recorder()
    original_ocr = pipeline._ocr_digits
    original_click = pipeline._click
    original_swipe = getattr(pipeline, "_swipe", _MISSING)
    original_panel = pipeline._ocr_sweep_panel_fallback
    original_fuel = getattr(pipeline, "_read_sweep_fuel_cost", _MISSING)
    original_guard = pipeline.ensure_running
    original_sleep = pipeline.time.sleep
    try:
        pipeline.ensure_running = lambda _context: None
        pipeline._click = lambda _context, x, y: recorder.clicks.append((x, y))
        pipeline._swipe = (
            lambda _context, x1, y1, x2, y2, duration=650:
            recorder.swipes.append((x1, y1, x2, y2, duration))
        )
        pipeline._ocr_sweep_panel_fallback = lambda _c, _i: tuple(panel)
        if original_fuel is not _MISSING or fuel_cost is not None:
            pipeline._read_sweep_fuel_cost = _fuel_script(fuel_cost)
        pipeline._ocr_digits = _ocr_script(list(ocr_values))
        # 离线测试不需要等待真实页面动画；保留重试次数，只跳过实际睡眠。
        pipeline.time.sleep = lambda _seconds: None
        pipeline._SESSION.clear()
        pipeline._SESSION.update(session)
        argv = SimpleNamespace(
            node_name={
                "set_sweep_count_by_stamina": "每日探索_按体力计算次数",
                "set_sweep_count": "每日探索_按次数扫荡",
            }.get(operation, operation),
            custom_action_param=json.dumps(
                {"operation": operation} if param is None else param
            )
        )
        result = pipeline.DailyStaminaAction().run(_make_context(recorder), argv)
        # 必须拷贝：finally 里会 clear 掉真正的 _SESSION（同一本字典）
        return result, recorder, dict(pipeline._SESSION)
    finally:
        pipeline._ocr_digits = original_ocr
        pipeline._click = original_click
        if original_swipe is _MISSING:
            if hasattr(pipeline, "_swipe"):
                delattr(pipeline, "_swipe")
        else:
            pipeline._swipe = original_swipe
        pipeline._ocr_sweep_panel_fallback = original_panel
        if original_fuel is _MISSING:
            if hasattr(pipeline, "_read_sweep_fuel_cost"):
                delattr(pipeline, "_read_sweep_fuel_cost")
        else:
            pipeline._read_sweep_fuel_cost = original_fuel
        pipeline.ensure_running = original_guard
        pipeline.time.sleep = original_sleep
        pipeline._SESSION.clear()


# 荒墟拾遗第5层：35 燃料/次；小药 10 燃料/瓶
BASE = {"mode": "消耗完体力", "cost": 35, "final_stamina": 105, "use_potion": True}
# 弹窗里「现在」与「扫荡后」两个读数，按顺序喂给 OCR
# （次数游戏不显示，判据是 扫荡后 == 现在 - 次数 × 单次消耗）


def test_runs_are_stamina_divided_by_cost():
    # 体力 105、单次 35 -> 3 次。P-198：游戏打开弹窗就把次数设成可行最大，
    # 这里只读「现在=105 / 扫荡后=0」反推，一下都不点、也不滑动。
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=105), [105, 0]
    )
    assert ok is True
    assert session["sweep_runs"] == 3
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_target_at_ten_uses_the_dialog_maximum():
    # 体力 350、单次 35 -> 算出 10 次（BATCH_LIMIT 上限），弹窗默认也是 10：仍然零点击零滑动
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=350), [350, 0]
    )
    assert ok is True
    assert session["sweep_runs"] == 10
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_dialog_default_count_is_kept_without_touching_the_keys():
    # 弹窗只给了 1 次（现在=105、扫荡后=70），体力上限是 3 次。
    # P-198：按需求不点增减键，按弹窗的读数扫 1 次，并把差异写进日志。
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=105), [105, 70]
    )
    assert ok is True
    assert recorder.clicks == []
    assert recorder.swipes == []
    assert session["sweep_runs"] == 1


def test_dialog_stamina_lower_than_plan_uses_the_dialog_count():
    # 计划体力 105（3 次），弹窗只读到 70（2 次）：P-198 的判据以弹窗为准，
    # 反推 2 次、不改计划文档、也不点增减键。P-125 的「以弹窗读数为准」在这里生效。
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=105), [70, 0]
    )
    assert ok is True
    assert recorder.clicks == []
    assert recorder.swipes == []
    assert session["sweep_runs"] == 2


def test_potion_recovery_is_included_in_the_stamina():
    # 体力 105 + 3 瓶小药 30 = 135：收尾体力就是 135，公式按它算次数
    _, summary = plan_consume_all(3, 35, 105)
    assert summary["potions"] == 3
    assert summary["final_stamina"] == 135
    expected = 135 // 35
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina",
        dict(BASE, final_stamina=summary["final_stamina"]),
        [135, 135 - expected * 35],
    )
    assert ok is True
    assert session["sweep_runs"] == expected
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_potion_recovery_raises_the_count_when_it_matters():
    # 体力 100、单次 15：不用药收尾体力 100 -> 6 次；
    # 用 2 瓶小药收尾体力 120 -> 8 次。药量必须算进去，否则少 2 次。
    _, summary = plan_consume_all(2, 15, 100)
    assert summary["potions"] == 2
    assert summary["final_stamina"] == 120

    without = _run(
        "set_sweep_count_by_stamina",
        dict(BASE, cost=15, final_stamina=100),
        [100, 100 - 6 * 15],
    )
    with_potion = _run(
        "set_sweep_count_by_stamina",
        dict(BASE, cost=15, final_stamina=summary["final_stamina"]),
        [120, 120 - 8 * 15],
    )
    assert without[0] is True
    assert without[2]["sweep_runs"] == 6       # 100 // 15
    assert without[1].clicks == []
    assert without[1].swipes == []
    assert with_potion[0] is True
    assert with_potion[2]["sweep_runs"] == 8   # 120 // 15，药量确实算进去了
    assert with_potion[1].clicks == []
    assert with_potion[1].swipes == []


def test_target_above_ten_is_capped_at_ten_for_the_dialog():
    # 体力 5000、单次 35：算出 142 次，弹窗一次只能 10 -> 按 10 核对，仍然零点击零滑动
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=5000), [5000, 5000 - 10 * 35]
    )
    assert ok is True
    assert session["sweep_runs"] == 10
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_spent_stamina_that_is_not_a_multiple_of_cost_stops():
    # 现在=105、扫荡后=100：差值 5 不是单次消耗 35 的整数倍 -> 读数不可信，
    # 直接停（打红任务），绝不猜一个次数去点界面。
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=105), [105, 100]
    )
    assert ok is False
    assert recorder.clicks == []
    assert recorder.swipes == []
    assert "sweep_runs" not in session or session["sweep_runs"] != 1


def test_plan_runs_are_overwritten_by_the_stamina_formula():
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, sweep_runs=9), [105, 0]
    )
    assert ok is True
    assert session["sweep_runs"] == 3
    assert recorder.clicks == []
    assert recorder.swipes == []


def _expected_reset_swipe(start=None):
    """滑轨归 1 的期望滑动（默认中段先试，见 _reset_sweep_to_one 步骤 b）。

    坐标来自实机帧 04a/04b（2026-12-05）逐像素实测：滑轨有效区间 x=[299..495]，
    减号右缘 287 与滑轨左缘 299 之间是 12px 死区，所以左端点击必须是 306 而不是 295。
    """
    assert pipeline.SWEEP_SLIDER_LEFT == (306, 560)
    assert pipeline.SWEEP_SLIDER_MID == (365, 560)
    assert pipeline.SWEEP_SLIDER_RIGHT == (485, 560)
    assert pipeline.SWEEP_SLIDER_DRAG_END == (285, 560)
    assert pipeline.SWEEP_SLIDER_SWIPE_MS == 650
    assert pipeline.SWEEP_SLIDER_SETTLE_DELAY == 0.6
    assert pipeline.SWEEP_RESET_MINUS_FALLBACK == 5
    start = start or pipeline.SWEEP_SLIDER_MID
    return (
        start[0],
        start[1],
        pipeline.SWEEP_SLIDER_DRAG_END[0],
        pipeline.SWEEP_SLIDER_DRAG_END[1],
        pipeline.SWEEP_SLIDER_SWIPE_MS,
    )


def _expected_reset_mid_swipe():
    return _expected_reset_swipe(pipeline.SWEEP_SLIDER_MID)


def _expected_reset_right_swipe():
    return _expected_reset_swipe(pipeline.SWEEP_SLIDER_RIGHT)


def test_slider_coordinates_sit_inside_the_real_track_pixels():
    """实机帧回归：所有起手点都必须落在滑轨 x=[299..495] 内，避开 287..299 死区。

    旧值 LEFT=(295,560) 落在死区、RIGHT=(500,560) 落在滑轨右界 495 之外，
    Unity Slider 对这两种按下都不触发拖拽 —— 这正是 00:49 那次滑动+点击全空放的根因。
    """
    for name in ("SWEEP_SLIDER_LEFT", "SWEEP_SLIDER_MID", "SWEEP_SLIDER_RIGHT"):
        x, y = getattr(pipeline, name)
        assert 299 <= x <= 495, (name, x)
        assert y == 560, (name, y)
    # 左拉终点必须越过滑轨左缘，才能真正拖到底
    assert pipeline.SWEEP_SLIDER_DRAG_END[0] < 299
    # 减号点仍是实测中心 (250, 560)，与滑轨左端 306 分属不同控件
    assert pipeline.SWEEP_MINUS_POINT == (250, 560)
    assert pipeline.SWEEP_MINUS_POINT[0] < pipeline.SWEEP_SLIDER_LEFT[0]


def test_reader_helpers_accept_list_or_object_boxes():
    """双行联合框兜底要能吃两种 box 形状：列表 [x,y,w,h] 与对象属性 x/y/w/h。"""
    assert pipeline._box_origin(SimpleNamespace(box=[770, 561, 9, 10])) == (770, 561)
    assert pipeline._box_origin(SimpleNamespace(box=(12, 34, 5, 6))) == (12, 34)
    assert pipeline._box_origin(
        SimpleNamespace(box=SimpleNamespace(x=770, y=561, w=9, h=10))
    ) == (770, 561)
    assert pipeline._box_origin(SimpleNamespace(box=None)) is None
    assert pipeline._box_origin(SimpleNamespace()) is None
    assert pipeline._box_origin(SimpleNamespace(box=[1])) is None


def test_custom_runs_mode_defers_to_the_batch_plan():
    # 「指定次数」下这个操作必须让位给 batches，不能用体力覆盖用户指定的次数；
    # 点击滑轨左端确认 280 - 35 = 245 后，点 7 次 SWEEP_PLUS_POINT，复核 0 通过
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 9999,
        "batches": [8, 2],
        "batch_index": 0,
    }
    # 快路(280) -> 点左端后归 1(245) -> 加 7 次后复核(0)
    ok, recorder, out = _run(
        "set_sweep_count_by_stamina", session, [280, 280, 245, 0]
    )
    assert ok is True
    assert out["sweep_runs"] == 8          # 8 次，不是 9999 // 35
    assert recorder.swipes == []
    assert recorder.clicks == [pipeline.SWEEP_SLIDER_LEFT] + [pipeline.SWEEP_PLUS_POINT] * 7
    assert out["batch_index"] == 0         # 没动批次指针


def test_set_sweep_count_target_eight_resets_via_slider_and_clicks_plus_seven():
    # set_sweep_count 操作（指定次数主路径）：点击左端 / 中段左拉确认 280 - 35 = 245，
    # 点 7 次加号，复核 0 通过
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 280,
        "batches": [8],
        "batch_index": 0,
    }
    # 快路(280) -> 点左端后仍 8 次(280) -> 中段左拉后归 1(245) -> 加 7 次后复核(0)
    ok, recorder, _ = _run("set_sweep_count", session, [280, 280, 280, 245, 0])
    assert ok is True
    assert recorder.swipes == [_expected_reset_mid_swipe()]
    assert recorder.clicks == [pipeline.SWEEP_SLIDER_LEFT] + [pipeline.SWEEP_PLUS_POINT] * 7


def test_set_sweep_count_target_one_returns_immediately_after_slider_reset():
    # 指定次数 target=1：中段左拉一次到位确认 before - cost 后直接返回 True，
    # 0 次加号点击、1 次 swipe，且不再多等一轮截图（尾随哨兵读数若被多读会导致失败）
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 280,
        "batches": [1],
        "batch_index": 0,
    }
    # 快路(280) -> 点左端(280) -> 中段左拉(245 命中)
    ok, recorder, _ = _run("set_sweep_count", session, [280, 280, 280, 245, 999])
    assert ok is True
    assert recorder.swipes == [_expected_reset_mid_swipe()]
    assert recorder.clicks == [pipeline.SWEEP_SLIDER_LEFT]


def test_zero_click_fast_path_when_the_dialog_already_shows_one_run():
    # 零操作快路：弹窗打开就是 1 次（现在=280、扫荡后=245），一下都不滑动、不点击
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 280,
        "batches": [1],
        "batch_index": 0,
    }
    ok, recorder, _ = _run("set_sweep_count", session, [280, 245])
    assert ok is True
    assert recorder.swipes == []
    assert recorder.clicks == []


def test_slider_miss_falls_back_to_left_endpoint_click_then_reaches_target():
    # 快路/左端点都没归 1（仍停在高次数 8 次 -> 扫荡后=0）
    # -> 中段左拉未中(0) -> 右端左拉仍中(0) -> 减号一次归 1（扫荡后=245）
    # -> 再加 3 次到 target=4（扫荡后=140）
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 280,
        "batches": [4],
        "batch_index": 0,
    }
    ok, recorder, _ = _run("set_sweep_count", session, [280, 0, 0, 0, 0, 245, 140])
    assert ok is True
    assert recorder.swipes == [_expected_reset_mid_swipe(), _expected_reset_right_swipe()]
    assert recorder.clicks == (
        [pipeline.SWEEP_SLIDER_LEFT]
        + [pipeline.SWEEP_MINUS_POINT]
        + [pipeline.SWEEP_PLUS_POINT] * 3
    )


def test_slider_right_start_swipe_handles_a_high_count_handle():
    # 香川大典那种高次数：手柄停在最右端 x=[427..495]，中段 365 抓不到，
    # 右端 485 左拉才归 1（扫荡后=245），随后加 1 次到 target=2（扫荡后=210）
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 280,
        "batches": [2],
        "batch_index": 0,
    }
    # 快路(280) -> 点左端(280) -> 中段左拉(280 未动) -> 右端左拉(245 命中) -> 加 1 次(210)
    ok, recorder, _ = _run("set_sweep_count", session, [280, 280, 280, 280, 245, 210])
    assert ok is True
    assert recorder.swipes == [_expected_reset_mid_swipe(), _expected_reset_right_swipe()]
    assert recorder.clicks == [pipeline.SWEEP_SLIDER_LEFT, pipeline.SWEEP_PLUS_POINT]


def test_slider_and_left_click_stuck_at_two_uses_minus_fallback_then_reaches_target():
    # 快路 + 点左端 + 两段左拉后停在 2 次（扫荡后=210）
    # -> 减号微调最多 5 次归 1（扫荡后=245）-> 再加到 target=3（扫荡后=175）
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 280,
        "batches": [3],
        "batch_index": 0,
    }
    # 2 次减号才从 210 调到 245（模拟第一次减号抖动未动、第二次到位）
    ok, recorder, _ = _run(
        "set_sweep_count", session, [280, 210, 210, 210, 210, 210, 245, 175]
    )
    assert ok is True
    assert recorder.swipes == [_expected_reset_mid_swipe(), _expected_reset_right_swipe()]
    assert recorder.clicks == (
        [pipeline.SWEEP_SLIDER_LEFT]
        + [pipeline.SWEEP_MINUS_POINT] * 2
        + [pipeline.SWEEP_PLUS_POINT] * 2
    )


def test_unconfirmed_reset_to_one_fails_closed_without_blind_plus_clicks():
    # 快路 + 点左端 + 两段左拉 + 5 次减号后仍未复核到 1（恒异常值与恒 None 两种场景）
    # -> fail-closed 返回 False，绝不在基准未知时盲点 SWEEP_PLUS_POINT
    session = {
        "mode": "指定次数",
        "cost": 35,
        "final_stamina": 280,
        "batches": [5],
        "batch_index": 0,
    }
    for tail in ([140] * 30, [None] * 30):
        ok, recorder, _ = _run("set_sweep_count", dict(session), [280] + tail)
        assert ok is False, tail
        assert pipeline.SWEEP_PLUS_POINT not in recorder.clicks, tail
        assert recorder.swipes == [
            _expected_reset_mid_swipe(), _expected_reset_right_swipe()
        ], tail
        assert recorder.clicks == (
            [pipeline.SWEEP_SLIDER_LEFT]
            + [pipeline.SWEEP_MINUS_POINT] * pipeline.SWEEP_RESET_MINUS_FALLBACK
        ), tail


# ---------- 「扫荡后 = 0」单数字：双行联合框兜底 ----------

class _PanelResult:
    """模拟 run_recognition 的返回：best_result + all_results。"""

    def __init__(self, items):
        self.all_results = [SimpleNamespace(**item) for item in items]
        self.best_result = self.all_results[0] if self.all_results else None


# 实机帧 04b（2026-12-05 00:49:34）联合框 [590,500,225,95] 的真实 OCR 结果
# （真 MaaFW 引擎重放）：左侧标签两行 + 右侧两个多位数。
_REAL_PANEL_ITEMS = [
    # 左侧文字标签，坐标在 x<700 的标签区，必须被跳过
    {"text": "现在：", "box": [600, 511, 48, 22], "score": 0.993},
    {"text": "241", "box": [744, 513, 36, 19], "score": 0.999},
    {"text": "扫荡后：", "box": [600, 556, 60, 22], "score": 0.989},
    {"text": "121", "box": [745, 557, 34, 19], "score": 0.999},
]


def _run_panel_fallback(items, best_none=False):
    """直接调 _ocr_sweep_panel_fallback，记录传给 run_recognition 的参数。"""
    seen = []

    class Context:
        def run_recognition(self, node, image, pipeline_override=None):
            seen.append((node, image, pipeline_override))
            if best_none:
                return SimpleNamespace(all_results=[], best_result=None)
            return _PanelResult(items)

    value = pipeline._ocr_sweep_panel_fallback(Context(), object())
    return value, seen


def test_panel_fallback_reads_before_and_after_from_the_combined_roi():
    """实机帧形状：双行联合框 [590,500,225,95] 一次 OCR 就读到 before=241、after=121。"""
    (before, after), seen = _run_panel_fallback(_REAL_PANEL_ITEMS)
    assert (before, after) == (241, 121)
    # 必须用联合框、清空 expected（否则 0 会被期望文本过滤掉）
    node, _image, override = seen[0]
    assert node == "每日探索_读取扫荡面板"
    assert override["每日探索_读取扫荡面板"]["recognition"] == "OCR"
    assert override["每日探索_读取扫荡面板"]["roi"] == pipeline.ROI_SWEEP_PANEL_COMBINED
    assert pipeline.ROI_SWEEP_PANEL_COMBINED == [590, 500, 225, 95]
    assert override["每日探索_读取扫荡面板"]["expected"] == []


def test_panel_fallback_skips_labels_without_numbers_and_left_side_text():
    # 标签「现在：」「扫荡后：」不含数字 -> 跳过；x<700 的含数字条目也不归到任何一行
    items = [
        {"text": "现在：", "box": [600, 511, 62, 18], "score": 0.9},
        {"text": "999", "box": [660, 530, 20, 12], "score": 0.9},   # 左侧，必须跳过
        {"text": "扫荡后：", "box": [600, 556, 78, 18], "score": 0.9},
        {"text": "0", "box": [770, 561, 9, 10], "score": 0.9},
    ]
    assert _run_panel_fallback(items)[0] == (None, 0)


def test_panel_fallback_skips_items_without_coordinates():
    # 无 box 的条目不能靠猜归属，必须跳过
    items = [
        {"text": "240", "box": None, "score": 0.9},
        {"text": "0", "box": [770, 561, 9, 10], "score": 0.9},
    ]
    assert _run_panel_fallback(items)[0] == (None, 0)


def test_panel_fallback_falls_back_to_best_result_when_all_results_is_empty():
    seen = []

    class Context:
        def run_recognition(self, node, image, pipeline_override=None):
            seen.append(node)
            return SimpleNamespace(
                all_results=[],
                best_result=SimpleNamespace(text="0", box=[770, 561, 9, 10]),
            )

    assert pipeline._ocr_sweep_panel_fallback(Context(), object()) == (None, 0)
    assert seen == ["每日探索_读取扫荡面板"]


def test_panel_fallback_returns_none_none_when_nothing_is_recognized():
    assert _run_panel_fallback([], best_none=True)[0] == (None, None)

    class Context:
        def run_recognition(self, node, image, pipeline_override=None):
            return None

    assert pipeline._ocr_sweep_panel_fallback(Context(), object()) == (None, None)


def test_sweep_after_roi_height_keeps_single_digit_readable():
    """实机证据：ROI_SWEEP_AFTER 高度 45 会把单数字整行判废，高度 40 才读到。

    真 MaaFW 引擎重放（2026-12-05）：
      04a（扫荡后=1，单数字）    h=45 -> []           h=40 -> [('1', 0.972)]
      02a（扫荡后=7，单数字）    h=45 -> [('7',.967)] h=40 -> [('7',0.995)]
      04b（扫荡后=121，多位数）  h=45 -> [('121',.999)] h=40 -> [('121',.999)]
    """
    x, y, w, h = pipeline.ROI_SWEEP_AFTER
    assert (x, y, w) == (730, 545, 80), (x, y, w)
    assert h == 40, "高度必须收到 40：45 时单数字整行读空（04a 实测）"
    assert pipeline.ROI_SWEEP_BEFORE == [730, 500, 80, 45]


def test_panel_fallback_drops_the_single_char_non_digit_result():
    """实机事实：联合框对单字符给的是非数字（04a 返回 '、', score=0.168）。

    本兜底必须把它当「没读到」，绝不能把 '、' 猜成 0 —— 猜错会直接把次数算错。
    """
    rows = [
        {"text": "现在：", "box": [600, 511, 48, 22], "score": 0.993},
        {"text": "241", "box": [744, 513, 36, 19], "score": 0.999},
        {"text": "扫荡后：", "box": [600, 556, 60, 22], "score": 0.989},
        {"text": "、", "box": [768, 561, 9, 9], "score": 0.168},
    ]
    assert _run_panel_fallback(rows)[0] == (241, None)


def _run_sweep_dialog(ocr_values, panel_items, best_none=False):
    """跑一次 _read_sweep_dialog：窄 ROI 走 ocr_values，联合框走 panel_items。"""
    recorder = Recorder()
    calls = []
    original_ocr = pipeline._ocr_digits
    original_panel = pipeline._ocr_sweep_panel_fallback
    original_sleep = pipeline.time.sleep
    try:
        pipeline._ocr_digits = _ocr_script(list(ocr_values))
        pipeline._ocr_sweep_panel_fallback = (
            lambda _context, _image: calls.append("panel") or panel_items
        )
        pipeline.time.sleep = lambda _seconds: None
        context = _make_context(recorder)
        value = pipeline.DailyStaminaAction._read_sweep_dialog(context)
        return value, calls
    finally:
        pipeline._ocr_digits = original_ocr
        pipeline._ocr_sweep_panel_fallback = original_panel
        pipeline.time.sleep = original_sleep


def test_read_sweep_dialog_uses_panel_fallback_when_the_narrow_roi_reads_nothing():
    """窄 ROI 整行读空（点击动画/抖动）时，联合框补出缺失的一方。"""
    (before, after), calls = _run_sweep_dialog([240, None], (240, 121))
    assert (before, after) == (240, 121)
    assert calls == ["panel"]


def test_read_sweep_dialog_fills_each_side_independently():
    # 只有 before 漏检时，用联合框的 before；after 仍用原窄 ROI 的读数
    assert _run_sweep_dialog([None, 0], (240, 999))[0] == (240, 0)
    # 只有 after 漏检时，用联合框的 after
    assert _run_sweep_dialog([240, None], (999, 0))[0] == (240, 0)
    # 两边都漏检时，两边都靠联合框补
    assert _run_sweep_dialog([None, None], (240, 0))[0] == (240, 0)


def test_read_sweep_dialog_takes_the_raw_path_without_calling_the_fallback():
    (before, after), calls = _run_sweep_dialog([240, 0], (1, 2))
    assert (before, after) == (240, 0)
    assert calls == []


def test_read_sweep_dialog_still_fails_when_both_paths_read_nothing():
    assert _run_sweep_dialog([None, None], (None, None))[0] == (None, None)


def _run_after_digits(raw_values, panel_items):
    original_ocr = pipeline._ocr_digits
    original_panel = pipeline._ocr_sweep_panel_fallback
    try:
        pipeline._ocr_digits = _ocr_script(list(raw_values))
        pipeline._ocr_sweep_panel_fallback = lambda _c, _i: panel_items
        return pipeline._read_sweep_after_digits(SimpleNamespace(), object())
    finally:
        pipeline._ocr_digits = original_ocr
        pipeline._ocr_sweep_panel_fallback = original_panel


def test_read_sweep_after_digits_prefers_the_narrow_roi_then_falls_back():
    assert _run_after_digits([0], (240, 999)) == 0        # 窄 ROI 读到 0 就不兜底
    assert _run_after_digits([None], (240, 0)) == 0       # 漏检时用联合框的 after
    assert _run_after_digits([None], (240, None)) is None


def test_consume_all_mode_accepts_after_zero_without_erroring_out():
    """before == cost 的边界：「扫荡后 = 0」是合法读数，必须反推 1 次而不是报错。

    只够扫 1 次时弹窗打开就是 1 次；这里钉住「扫荡后读到 0 也要照常反推」这条口径
    （单数字能否被 OCR 读到由 ROI 高度保证，见 test_sweep_after_roi_height_*）。
    """
    session = dict(BASE, cost=40, final_stamina=40)
    ok, recorder, out = _run(
        "set_sweep_count_by_stamina", session, [40, None], panel=(40, 0)
    )
    assert ok is True
    assert out["sweep_runs"] == 1
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_reset_to_one_confirms_immediately_when_one_after_is_zero():
    """before == cost 时 one_after == 0：归 1 校验必须认 0，且零滑动零点击直接确认。

    直接调 _reset_sweep_to_one —— 窄 ROI 的「扫荡后」漏检（None），
    联合框给出 0，命中后必须立刻返回，不再滑动/点击。
    """
    recorder = Recorder()
    original_ocr = pipeline._ocr_digits
    original_panel = pipeline._ocr_sweep_panel_fallback
    original_click = pipeline._click
    original_swipe = pipeline._swipe
    original_sleep = pipeline.time.sleep
    try:
        pipeline._ocr_digits = lambda *_a, **_kw: None       # 窄 ROI 永远读不到
        pipeline._ocr_sweep_panel_fallback = lambda _c, _i: (40, 0)
        pipeline._click = lambda _c, x, y: recorder.clicks.append((x, y))
        pipeline._swipe = (
            lambda _c, x1, y1, x2, y2, duration=650:
            recorder.swipes.append((x1, y1, x2, y2, duration))
        )
        pipeline.time.sleep = lambda _s: None
        confirmed, actual = pipeline.DailyStaminaAction._reset_sweep_to_one(
            _make_context(recorder), 40, 40
        )
    finally:
        pipeline._ocr_digits = original_ocr
        pipeline._ocr_sweep_panel_fallback = original_panel
        pipeline._click = original_click
        pipeline._swipe = original_swipe
        pipeline.time.sleep = original_sleep
    assert confirmed is True
    assert actual == 0
    assert recorder.clicks == []
    assert recorder.swipes == []


# ---------- P-283：按钮「燃料 -X」反推「扫荡后」（窄 ROI + 联合框均漏检单字 0） ----------

def test_read_sweep_fuel_cost_parses_button_text_and_rejects_noise():
    """实机证据（2026-12-05 12:31:22）：ROI_SWEEP_FUEL_COST [800, 515, 300, 70] 读「燃料 -X」。

    兼容 all_results / best_result / raw_detail / text 等识别返回形状，
    仅认「燃料」或相邻框减号后的正整数，绝不把「开始战斗」或无关噪声误判成消耗。
    """
    assert pipeline.ROI_SWEEP_FUEL_COST == [800, 515, 300, 70]
    seen = []

    def run_fuel_ocr(reco_result):
        class Context:
            def run_recognition(self, node, image, pipeline_override=None):
                seen.append((node, pipeline_override))
                return reco_result

        return pipeline._read_sweep_fuel_cost(Context(), object())

    # 1) 标准 all_results：同框「燃料-280」「燃料 -40」
    assert run_fuel_ocr(_PanelResult([
        {"text": "燃料-280", "box": [858, 540, 82, 22], "score": 0.998},
        {"text": "开始战斗", "box": [962, 536, 98, 28], "score": 0.999},
    ])) == 280
    node, override = seen[0]
    assert override[node]["recognition"] == "OCR"
    assert override[node]["roi"] == [800, 515, 300, 70]
    assert override[node]["expected"] == []

    # 2) 全角/数学减号与空格变体 + FakeReco 只有 best_result
    assert run_fuel_ocr(SimpleNamespace(
        all_results=[],
        best_result=SimpleNamespace(text="燃料 − 40"),
    )) == 40
    assert run_fuel_ocr(SimpleNamespace(
        best_result=SimpleNamespace(text="燃料－240"),
    )) == 240

    # 3) 分框返回：「燃料」与右侧「-280」拆成两个相邻框
    assert run_fuel_ocr(_PanelResult([
        {"text": "燃料", "box": [858, 540, 38, 22], "score": 0.995},
        {"text": "-280", "box": [900, 540, 42, 22], "score": 0.996},
        {"text": "开始战斗", "box": [962, 536, 98, 28], "score": 0.999},
    ])) == 280

    # 4) 兼容 raw_detail JSON/dict、直接带 text 的桩对象，以及「燃料」漏检时显式减号「- 280」
    assert run_fuel_ocr(SimpleNamespace(
        raw_detail=json.dumps({"all": [{"text": "燃料 -80"}]}),
    )) == 80
    assert run_fuel_ocr(SimpleNamespace(text="燃料-120")) == 120
    assert run_fuel_ocr(SimpleNamespace(best_result=SimpleNamespace(text="- 280"))) == 280

    # 5) 拒绝噪声：只有「开始战斗」、0、纯无关数字、「燃料」在「-280」右侧（顺序颠倒）
    assert run_fuel_ocr(_PanelResult([
        {"text": "开始战斗", "box": [962, 536, 98, 28], "score": 0.999},
    ])) is None
    assert run_fuel_ocr(_PanelResult([
        {"text": "开始战斗 2", "box": [962, 536, 98, 28], "score": 0.85},
    ])) is None
    assert run_fuel_ocr(_PanelResult([
        {"text": "燃料-0", "box": [858, 540, 60, 22], "score": 0.9},
    ])) is None
    assert run_fuel_ocr(_PanelResult([
        {"text": "-280", "box": [810, 540, 42, 22], "score": 0.9},
        {"text": "燃料", "box": [900, 540, 38, 22], "score": 0.9},
    ])) is None
    assert run_fuel_ocr(None) is None


def test_p283_consume_all_infers_after_zero_from_fuel_button_with_zero_clicks():
    """复现 2026-12-05 12:31:22 星币第7层实机故障：
    现在=280，单次=40（7次），ROI_SWEEP_AFTER 与 ROI_SWEEP_PANEL_COMBINED 均读不到单字 '0'，
    但右侧按钮 ROI_SWEEP_FUEL_COST 读到「燃料-280」 -> 反推 扫荡后=0，零点击直接通过！
    """
    handler = _LogCapture()
    logger = logging.getLogger("laa.daily_stamina")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    original_ocr = pipeline._ocr_digits
    original_panel = pipeline._ocr_sweep_panel_fallback
    original_sleep = pipeline.time.sleep
    recorder = Recorder()
    try:
        # 窄 ROI：before=280，after=None（PP-OCR 把 '0' 读成 '+' 丢弃）
        pipeline._ocr_digits = _ocr_script([280, None])
        # 双行联合框：before=280，after=None（PP-OCR 把 '0' 读成 'C' 丢弃）
        pipeline._ocr_sweep_panel_fallback = lambda _c, _i: (280, None)
        pipeline.time.sleep = lambda _s: None
        pipeline._SESSION.clear()
        pipeline._SESSION.update({
            "mode": "消耗完体力",
            "cost": 40,
            "final_stamina": 280,
            "use_potion": False,
        })

        context = _make_context(recorder)
        # 让真实 _read_sweep_fuel_cost 走 context.run_recognition 返回实机形状 '燃料-280'
        context.run_recognition = lambda node, image, pipeline_override=None: _PanelResult([
            {"text": "燃料-280", "box": [858, 540, 82, 22], "score": 0.998},
            {"text": "开始战斗", "box": [962, 536, 98, 28], "score": 0.999},
        ])

        ok = pipeline.DailyStaminaAction._confirm_sweep_count_from_dialog(context)
        out = dict(pipeline._SESSION)
    finally:
        pipeline._ocr_digits = original_ocr
        pipeline._ocr_sweep_panel_fallback = original_panel
        pipeline.time.sleep = original_sleep
        pipeline._SESSION.clear()
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    assert ok is True
    assert out["sweep_runs"] == 7
    assert recorder.clicks == []
    assert recorder.swipes == []
    assert any(
        "扫荡弹窗‘扫荡后’单字漏检，由按钮‘燃料-280’反推：现在=280 -> 扫荡后=0" in m
        for m in handler.messages
    ), handler.messages


def test_p283_custom_runs_infers_after_zero_in_reset_and_verify_loops():
    """「指定次数」两条路径遇到 after=0 漏检时，均由按钮「燃料-40」/「燃料-80」反推成功：
    1) before=40, cost=40, target=1：_reset_sweep_to_one 经 _shot_after_value(context, before, cost)
       由「燃料-40」反推 after=0，零点击零滑动确认归 1；
    2) before=80, cost=40, target=2：归 1 读到 40，点 1 次加号后末段复核 after=0 漏检，
       由「燃料-80」反推 actual=0 复核通过！
    """
    # 场景 1：归 1 时 before=40, cost=40 -> one_after=0 漏检，按钮「燃料-40」反推 0
    ok1, rec1, out1 = _run(
        "set_sweep_count",
        {"mode": "指定次数", "cost": 40, "final_stamina": 40, "batches": [1], "batch_index": 0},
        [40, None],          # _read_sweep_before=40，_shot_after_value 窄 ROI=None
        panel=(40, None),    # 联合框 after 也漏检
        fuel_cost=40,        # 按钮「燃料-40」
    )
    assert ok1 is True
    assert rec1.clicks == []
    assert rec1.swipes == []

    # 场景 2：校到 target=2 时 before=80, cost=40 -> 归 1 读到 40，点 1 次加号后 after=0 漏检，
    # 按钮「燃料-80」反推 actual=0 命中 expected_after=0
    ok2, rec2, _ = _run(
        "set_sweep_count",
        {"mode": "指定次数", "cost": 40, "final_stamina": 80, "batches": [2], "batch_index": 0},
        [80, 40, None],      # before=80 -> 归 1 快路读到 40 -> 加 1 次后窄 ROI 漏检 None
        panel=(80, None),    # 联合框 after 也漏检
        fuel_cost=80,        # 按钮「燃料-80」
    )
    assert ok2 is True
    assert rec2.swipes == []
    assert rec2.clicks == [pipeline.SWEEP_PLUS_POINT]


def test_p283_invalid_fuel_cost_is_rejected_and_stays_fail_closed():
    """按钮文本异常（fuel_cost > before、fuel_cost <= 0、不能被 cost 整除、before 为 None）
    一律拒绝反推，保持 fail-closed 不盲点！
    """
    # 1) fuel_cost=320 > before=280 -> 拒绝反推，「消耗完体力」报错停止且零点击
    ok_over, rec_over, _ = _run(
        "set_sweep_count_by_stamina",
        {"mode": "消耗完体力", "cost": 40, "final_stamina": 280, "use_potion": False},
        [280, None, 280, None, 280, None],
        panel=(280, None),
        fuel_cost=320,
    )
    assert ok_over is False
    assert rec_over.clicks == []
    assert rec_over.swipes == []

    # 2) fuel_cost=250 不能被 cost=40 整除 -> 拒绝反推，「消耗完体力」报错停止且零点击
    ok_mod, rec_mod, _ = _run(
        "set_sweep_count_by_stamina",
        {"mode": "消耗完体力", "cost": 40, "final_stamina": 280, "use_potion": False},
        [280, None, 280, None, 280, None],
        panel=(280, None),
        fuel_cost=250,
    )
    assert ok_mod is False
    assert rec_mod.clicks == []
    assert rec_mod.swipes == []

    # 3) 「指定次数」末段复核时 fuel_cost=95（> before=80 或不整除）-> 拒绝反推，3 次复核失败停止
    ok_verify, rec_verify, _ = _run(
        "set_sweep_count",
        {"mode": "指定次数", "cost": 40, "final_stamina": 80, "batches": [2], "batch_index": 0},
        [80, 40, None, None, None],
        panel=(80, None),
        fuel_cost=95,
    )
    assert ok_verify is False
    assert rec_verify.clicks == [pipeline.SWEEP_PLUS_POINT]  # 归1确认后点了1次加号，复核读不到不再乱点


def test_custom_runs_mode_without_a_pending_batch_stops():
    ok, recorder, _ = _run(
        "set_sweep_count_by_stamina",
        {"mode": "指定次数", "cost": 35, "final_stamina": 350, "batches": [], "batch_index": 0},
        [350, 0],
    )
    assert ok is False
    assert recorder.clicks == []
    assert recorder.swipes == []


# ---------- prepare：读设置 → 读体力 → 算计划 → 判断用多少药 ----------

def _run_prepare(session):
    """跑 prepare，只打桩掉读设置/算计划（这两件要读界面与存档）。

    `_read_stamina` 用 OCR 读数校验稳定性，给 OCR 一个固定值即可；
    `_next_potion_use` **不打桩** —— 判断「用多少药」正是被测的逻辑。
    """
    original = {name: getattr(pipeline.DailyStaminaAction, name) for name in (
        "_load_settings", "_build_plan")}
    try:
        pipeline.DailyStaminaAction._load_settings = staticmethod(lambda: True)
        pipeline.DailyStaminaAction._build_plan = staticmethod(lambda: True)
        return _run("prepare", session, [200], None)
    finally:
        for name, value in original.items():
            setattr(pipeline.DailyStaminaAction, name, value)


def test_prepare_skips_the_potion_chain_when_no_potion_is_selected():
    session = {"mode": "消耗完体力", "use_potion": False, "cost": 35, "stamina": 200}
    ok, _, out = _run_prepare(session)
    assert ok is True                  # 正常：进入分派节点，由识别决定去扫荡
    assert not out.get("potion_per_use")   # 但没认领药量 -> 不会进体力药链


def test_prepare_skips_the_potion_chain_when_the_plan_needs_no_potion():
    session = {"mode": "消耗完体力", "use_potion": True, "potion_steps": [],
               "cost": 35, "stamina": 200}
    ok, _, out = _run_prepare(session)
    assert ok is True
    assert not out.get("potion_per_use")


def test_prepare_enters_the_potion_chain_with_the_planned_amount():
    # 体力 2、单次 35、指定 10 次 -> 差 348，小药 10/瓶 -> 35 瓶
    session = {"mode": "指定次数", "use_potion": True, "potion_steps": [35], "potion_index": 0,
               "cost": 35, "stamina": 2, "potion_type": "小药"}
    ok, _, out = _run_prepare(session)
    assert ok is True
    assert out["potion_per_use"] == 35
    assert out["potion_index"] == 1     # 这一轮已经认领了


def test_prepare_stops_when_the_plan_exceeds_one_submission():
    # 计划 60 瓶 > 单次上限 50：不许硬点，报错停止
    session = {"mode": "指定次数", "use_potion": True, "potion_steps": [60], "potion_index": 0,
               "cost": 35, "stamina": 2, "potion_type": "小药"}
    ok, _, _ = _run_prepare(session)
    assert ok is False


def test_prepare_does_not_resubmit_potions_on_the_next_batch():
    # 第二批：plan 里没有补药步骤了，不能再认领药量
    session = {"mode": "指定次数", "use_potion": True, "potion_steps": [35], "potion_index": 1,
               "cost": 35, "stamina": 2, "potion_type": "小药"}
    ok, _, out = _run_prepare(session)
    assert ok is True
    assert not out.get("potion_per_use")


def test_prepare_keeps_feeding_potions_in_consume_all_mode():
    # 消耗完体力：计划里的药分多轮用完，用掉一段之后还要继续留在链里
    session = {"mode": "消耗完体力", "use_potion": True, "potion_steps": [50, 30],
               "potion_index": 1, "potion_count": 80, "cost": 35, "stamina": 2,
               "potion_type": "小药"}
    ok, _, out = _run_prepare(session)
    assert ok is True
    assert out["potion_per_use"] == 30   # 续用的是计划里的下一段
    assert out["potion_index"] == 2


def test_potion_fallback_is_submitted_exactly_once():
    # 计划里没有补药步骤（体力已够但用户仍选用药）：兜底按用户设定提交一次
    session = {"mode": "消耗完体力", "use_potion": True, "potion_steps": [], "potion_index": 0,
               "potion_count": 5, "cost": 35, "stamina": 999, "potion_type": "小药"}
    ok, _, out = _run_prepare(session)
    assert ok is True
    assert out["potion_per_use"] == 5
    assert out["potion_fallback_used"] is True

    # 兜底标记已置位后，再取一次不再重复给药量
    assert pipeline.DailyStaminaAction._next_potion_use() == 0


# ---------- 指定次数 + 不使用体力药：体力不足就一次都不扫（正常结束） ----------

class _LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        # getMessage() 已经把 %s 参数填好了，不要再做一次格式化
        self.messages.append(record.getMessage())


def _run_build_plan(session):
    """只跑 _build_plan，并把 laa.daily_stamina 的日志抓下来。"""
    handler = _LogCapture()
    logger = logging.getLogger("laa.daily_stamina")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)          # 默认继承 WARNING，info 级看不到
    try:
        pipeline._SESSION.clear()
        pipeline._SESSION.update(session)
        result = pipeline.DailyStaminaAction._build_plan()
        return result, handler.messages, dict(pipeline._SESSION)
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        pipeline._SESSION.clear()


def test_custom_runs_without_potion_finishes_when_stamina_is_short():
    # 自选 10 次、单次 35、体力 100 -> 只够 2 次；不使用体力药 -> 一次都不扫
    session = {"mode": "指定次数", "use_potion": False, "custom_runs": 10,
               "cost": 35, "stamina": 100, "potion_type": "小药"}
    ok, messages, out = _run_build_plan(session)
    assert ok is False
    assert out["plan_finished"] == "insufficient_stamina"
    assert out["batches"] == []                    # 计划里没有可扫批次
    hit = [m for m in messages if "当前自选次数10次，体力不足，未执行刷取操作" in m]
    assert hit, messages
    assert "最多只能扫2次" in hit[0]


def test_custom_runs_without_potion_proceeds_when_stamina_is_enough():
    # 自选 2 次、单次 35、体力 100 -> 够（70 <= 100），正常扫
    session = {"mode": "指定次数", "use_potion": False, "custom_runs": 2,
               "cost": 35, "stamina": 100, "potion_type": "小药"}
    ok, _, out = _run_build_plan(session)
    assert ok is True
    assert not out.get("plan_finished")
    assert out["batches"] == [2]


def test_custom_runs_with_potion_is_not_finished_when_stamina_is_short():
    # 同样体力不足，但选用了体力药 -> 由计划去补药，照常执行
    session = {"mode": "指定次数", "use_potion": True, "custom_runs": 10,
               "cost": 35, "stamina": 100, "potion_type": "小药"}
    ok, _, out = _run_build_plan(session)
    assert ok is True
    assert not out.get("plan_finished")
    assert out["potion_steps"]                      # 计划里有补药步骤
    assert sum(out["batches"]) == 10                # 药补够，次数照做


def test_finished_plan_redirects_stamina_mode_and_stops_batch_mode():
    session = {
        "mode": "指定次数", "plan_finished": "insufficient_stamina",
        "plan_aborted": "insufficient_stamina", "cost": 35,
        "final_stamina": 100, "batches": [], "batch_index": 0,
    }

    # 按体力计算节点在运行中才发现不足时，应动态改走正常收尾，不能把任务打红。
    ok, recorder, _ = _run(
        "set_sweep_count_by_stamina", dict(session), [100, 0]
    )
    assert ok is True
    assert recorder.clicks == []
    assert recorder.overrides == [
        ("每日探索_按体力计算次数", ["每日探索_计划结束收尾"])
    ]

    # 指定次数的批次节点不需要动态改线，保持停止且不点击。
    ok, recorder, _ = _run("set_sweep_count", dict(session), [100, 0])
    assert ok is False
    assert recorder.clicks == []
    assert recorder.overrides == []


def test_plan_finished_recognition_and_finish_operation():
    # 收尾节点依赖的两件东西：识别 `plan:finished` 与 `finish` 动作
    argv = SimpleNamespace(custom_recognition_param=json.dumps({"expected": "plan:finished"}))
    pipeline._SESSION.clear()
    try:
        assert pipeline.DailyStaminaRecognition().analyze(None, argv) is None
        pipeline._SESSION["plan_finished"] = "insufficient_stamina"
        hit = pipeline.DailyStaminaRecognition().analyze(None, argv)
        assert hit is not None, "置位后 plan:finished 必须命中"

        handlers = _LogCapture()
        logger = logging.getLogger("laa.daily_stamina")
        logger.addHandler(handlers)
        try:
            pipeline._SESSION.update({"custom_runs": 10, "stamina": 100, "cost": 35})
            action_argv = SimpleNamespace(
                custom_action_param=json.dumps({"operation": "finish"}))
            ok, recorder, _ = _run("finish", {"custom_runs": 10, "stamina": 100,
                                              "cost": 35, "plan_summary": {"planned": 2}},
                                   [])
            assert ok is True                        # finish 是正常结束，返回 True
            assert recorder.clicks == []             # 不点任何界面
        finally:
            logger.removeHandler(handlers)
    finally:
        pipeline._SESSION.clear()


# ---------- 选项 / 输入框 读取（MFA 存在 data 里，不是 input 数组） ----------

class _TempDir:
    """本项目测试是手写运行器，没有 pytest fixture，自己管临时目录。"""

    def __enter__(self):
        self.path = Path(tempfile.mkdtemp(prefix="dsh-stamina-"))
        return self.path

    def __exit__(self, *_exc):
        shutil.rmtree(self.path, ignore_errors=True)
        return False


def _fake_config(root, option):
    """造一个 MFA 形状的实例配置。"""
    path = Path(root) / "instance.json"
    path.write_text(json.dumps({
        "TaskItems": [{"name": "每日探索", "entry": "出击任务列表", "option": [option]}]
    }, ensure_ascii=False), encoding="utf-8")
    return path


def test_input_int_reads_mfa_data_dict():
    # 真机形状：{"data": {"使用数量": "1", "体力药数量": "7"}}
    with _TempDir() as root:
        path = _fake_config(root, {"name": "每日探索_体力药数量", "index": 0,
                                   "data": {"使用数量": "1", "体力药数量": "7"}})
        original = pipeline.instance_config_path
        try:
            pipeline.instance_config_path = lambda: path
            assert pipeline._input_int("每日探索_体力药数量", 1) == 7
        finally:
            pipeline.instance_config_path = original


def test_input_int_accepts_zero_when_asked():
    with _TempDir() as root:
        path = _fake_config(root, {"name": "每日探索_自定次数", "index": 0,
                                   "data": {"扫荡次数": "3"}})
        original = pipeline.instance_config_path
        try:
            pipeline.instance_config_path = lambda: path
            assert pipeline._input_int("每日探索_自定次数", 0, minimum=0) == 3
            # 0 值必须能读出来（自选 0 次是合法输入，不能被 max(1, …) 抬成 1）
            _fake_config(root, {"name": "每日探索_自定次数", "index": 0,
                                "data": {"扫荡次数": "0"}})
            assert pipeline._input_int("每日探索_自定次数", 0, minimum=0) == 0
        finally:
            pipeline.instance_config_path = original


def test_input_int_falls_back_to_input_array_and_default():
    # 老写法（input 数组）仍要能用；两者都没有时返回默认值
    with _TempDir() as root:
        path = _fake_config(root, {"name": "每日探索_体力药数量", "index": 0,
                                   "input": [{"name": "体力药数量", "value": "4"}]})
        original = pipeline.instance_config_path
        try:
            pipeline.instance_config_path = lambda: path
            assert pipeline._input_int("每日探索_体力药数量", 1) == 4
            assert pipeline._input_int("不存在的选项", 9) == 9
        finally:
            pipeline.instance_config_path = original


def test_layer_selection_prefers_the_selected_stages_suboption():
    interface = json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig"))
    for case in interface["option"]["关卡选择"]["cases"]:
        if case["name"] == "技能磨砺（技能书）":
            case["option"] = ["第几层（1-5）"]
    selected = {"关卡选择": "技能磨砺（技能书）", "第几层": "第7层", "第几层（1-5）": "第5层"}
    original_interface = pipeline._interface_data
    original_selected = pipeline._selected_cases
    try:
        pipeline._interface_data = lambda: interface
        pipeline._selected_cases = lambda: selected
        assert pipeline._selected_layer(selected) == "第5层"
        selected["第几层（1-5）"] = ""
        assert pipeline._selected_layer(selected) == ""
        interface["option"]["关卡选择"]["cases"][0]["option"] = []
        assert pipeline._selected_layer(selected) == "第7层"
    finally:
        pipeline._interface_data = original_interface
        pipeline._selected_cases = original_selected


def test_load_settings_picks_up_input_values():
    """回归：读不到输入值会让计划变空 —— 既不进体力药链也不配次数。"""
    options = [
        {"name": "关卡选择", "index": 3},
        {"name": "第几层（1-5）", "index": 0},
        {"name": "体力消耗方式", "index": 1},
        {"name": "每日探索_使用体力药-自定", "index": 1},
        {"name": "每日探索_体力药类型", "index": 0},
        {"name": "每日探索_自定次数", "index": 0, "data": {"扫荡次数": "2"}},
        {"name": "每日探索_体力药数量", "index": 0, "data": {"体力药数量": "1"}},
    ]
    with _TempDir() as root:
        path = Path(root) / "instance.json"
        path.write_text(json.dumps({
            "TaskItems": [{"name": "每日探索", "entry": "出击任务列表", "option": options}]
        }, ensure_ascii=False), encoding="utf-8")

        original_path = pipeline.instance_config_path
        original_interface = pipeline._interface_data
        interface = json.loads(
            (ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig")
        )
        try:
            pipeline.instance_config_path = lambda: path
            pipeline._interface_data = lambda: interface
            pipeline._SESSION.clear()
            assert pipeline.DailyStaminaAction._load_settings() is True
            assert pipeline._SESSION["mode"] == "指定次数"
            assert pipeline._SESSION["use_potion"] is True
            assert pipeline._SESSION["custom_runs"] == 2     # 关键：不是 0
            assert pipeline._SESSION["potion_count"] == 1
            assert pipeline._SESSION["cost"] == 35           # 荒墟拾遗第5层
        finally:
            pipeline.instance_config_path = original_path
            pipeline._interface_data = original_interface
            pipeline._SESSION.clear()


def test_plan_uses_the_battery_count_to_fill_the_gap():
    """回归：自选 2 次、单次 35、体力 29 -> 补 5 瓶小药再扫 2 次。"""
    from daily_stamina import plan_actions
    steps, summary = plan_actions(2, 35, 29, "小药", use_potion=True)
    assert [(s["action"], s["count"]) for s in steps] == [("use_potion", 5), ("sweep", 2)]
    assert summary["planned"] == 2 and summary["shortfall"] == 0


def test_pipeline_wires_the_finish_node():
    potion = _load_pipeline("每日探索-体力药.json")
    prepare = potion["每日探索_体力药准备"]
    # 成功路径单出口进真 OCR 识别页闸，再分流：先看是否已判定结束，再看要不要补药，最后才是去扫荡
    assert prepare["next"] == ["每日探索_体力药准备_页闸"]
    # 只有真错误（读不到设置/体力）才走 on_error
    assert prepare["on_error"] == ["通用-返回主页"]
    prepare_gate = potion["每日探索_体力药准备_页闸"]
    assert prepare_gate["recognition"] == "OCR"
    assert prepare_gate["next"] == ["每日探索_计划结束收尾", "每日探索_待使用体力药", "扫荡"]
    assert prepare_gate["on_error"] == ["每日探索_体力药_页闸未确认"]

    finish = potion["每日探索_计划结束收尾"]
    assert finish["recognition"] == "Custom"
    assert finish["custom_recognition_param"] == {"expected": "plan:finished"}
    assert finish["custom_action_param"] == {"operation": "finish"}
    # 命中收尾 -> 统一回主页并正常结束，不再重新进入每日探索入口
    assert finish["next"] == ["每日探索_回主界面"]

    pending = potion["每日探索_待使用体力药"]
    assert pending["custom_recognition_param"] == {"expected": "potion:pending"}
    assert pending["next"] == ["每日探索_打开体力药"]


def test_missing_stamina_or_cost_redirects_home_without_clicking():
    for session in (
        dict(BASE, final_stamina=0),
        dict(BASE, final_stamina=None),
        dict(BASE, cost=0),
        {"mode": "消耗完体力"},
    ):
        ok, recorder, _ = _run("set_sweep_count_by_stamina", session, [105, 0])
        assert ok is True, session
        assert recorder.clicks == [], session
        assert recorder.swipes == [], session
        assert recorder.overrides == [
            ("每日探索_按体力计算次数", ["每日探索_计划结束收尾"])
        ], session


def test_not_enough_stamina_for_one_run_redirects_home():
    # 体力 30、单次 35：0 次，必须正常收尾而不是硬选 1 次或把任务打红
    ok, recorder, _ = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=30), [30, 0]
    )
    assert ok is True
    assert recorder.clicks == []
    assert recorder.swipes == []
    assert recorder.overrides == [
        ("每日探索_按体力计算次数", ["每日探索_计划结束收尾"])
    ]


def test_dialog_stamina_short_of_one_run_takes_the_same_finish_path():
    # 计划体重力 105（够 3 次），弹窗里的「现在」只有 30 -> 一次都扫不了。
    # 必须与计划期判定无可扫荡复用同一个收尾函数：返回 True、改线回收尾节点、不点击。
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE, final_stamina=105), [30, 0]
    )
    assert ok is True
    assert recorder.clicks == []
    assert recorder.swipes == []
    assert recorder.overrides == [
        ("每日探索_按体力计算次数", ["每日探索_计划结束收尾"])
    ]
    assert session["plan_finished"] == "insufficient_stamina"


def test_unreadable_dialog_value_stops_without_blind_clicks():
    ok, recorder, _ = _run(
        "set_sweep_count_by_stamina", dict(BASE), [None, None, None, None]
    )
    assert ok is False
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_before_read_unreadable_stops_without_clicking():
    # 只看得到「现在」读不出时，一下都不能点
    ok, recorder, _ = _run(
        "set_sweep_count_by_stamina", dict(BASE), [None, None, None]
    )
    assert ok is False
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_after_not_lower_than_before_is_rejected():
    # 「扫荡后」>= 「现在」不可能，说明读到别的数字，立刻停
    ok, recorder, _ = _run(
        "set_sweep_count_by_stamina", dict(BASE), [105, 200, 200, 200]
    )
    assert ok is False
    assert recorder.clicks == []
    assert recorder.swipes == []


def test_zero_selected_count_takes_the_finish_path():
    # 现在=105、扫荡后=105：次数是 0（一次都扫不了），走同一个收尾，不点击
    ok, recorder, session = _run(
        "set_sweep_count_by_stamina", dict(BASE), [105, 105]
    )
    assert ok is True
    assert recorder.clicks == []
    assert recorder.swipes == []
    assert recorder.overrides == [
        ("每日探索_按体力计算次数", ["每日探索_计划结束收尾"])
    ]
    assert session["plan_finished"] == "insufficient_stamina"


def test_potion_operation_still_works():
    ok, _, _ = _run(
        "set_potion_use_count", {"potion_per_use": 3}, [3], {"operation": "set_potion_use_count"}
    )
    assert ok is True


def test_unknown_operation_still_fails_loudly():
    ok, recorder, _ = _run("set_sweep_count_by_stamina_v2", dict(BASE), [3])
    assert ok is False
    assert recorder.clicks == []


# ---------- 双倍确认链不许被绕开 ----------

def _load_pipeline(name):
    return json.loads(
        (ROOT / "assets" / "resource" / "pipeline" / "base" / name).read_text(
            encoding="utf-8-sig"
        )
    )


def test_sweep_count_step_still_goes_through_double_reward():
    """按体力算次数只是换了「次数怎么来」，不能把双倍确认绕过去。

    弹窗打开后（`每日探索_扫荡弹窗已打开` 命中标题「扫荡」）才分派：
    消耗完体力走 `每日探索_按体力计算次数`，指定次数走 `每日探索_按次数扫荡`；
    两条都落在 `开始战斗` 上，而 `开始战斗` 仍把 `开启加成`（双倍/OFF 的确认）
    放在 next 里。
    """
    sweep = _load_pipeline("通用-扫荡.json")
    potion = _load_pipeline("每日探索-体力药.json")

    # 次数弹窗必须先确认固定标题「扫荡」，才允许去点加减键
    assert sweep["扫荡次数选择"]["next"][0] == "每日探索_扫荡弹窗已打开"
    dialog = potion["每日探索_扫荡弹窗已打开"]
    assert dialog["next"] == ["每日探索_按体力计算次数", "每日探索_按次数扫荡"]
    assert dialog["recognition"] == "OCR"
    assert dialog["expected"] in (["^扫荡$"], ["^.{0,2}扫荡$"])
    # 实测命中框 [188,117,75,32] 左边界与 ROI 齐平（零余量），字符渲染偏移会裁掉「扫」，
    # 故四周各留 12px；标题是固定 UI，扩大后仍只覆盖关卡页的空地图区域，不会误命中
    assert dialog["roi"] == [176, 106, 154, 66]

    # 两个模式各自落到哪个算次数的节点
    assert potion["每日探索_按体力计算次数"]["next"] == ["开始战斗"]
    assert potion["每日探索_按次数扫荡"]["next"] == ["开始战斗"]

    assert "开启加成" in sweep["开始战斗"]["next"]
    # 双倍确认本身：识别「使用」再去点。点完之后的去向各分支不同
    # （芯片相关节点不是每个分支都有），这里只钉「确认框还挂在开始战斗后面」。
    assert sweep["开启加成"]["recognition"]["param"]["expected"] == ["使用"]

    # 体力药用完回到关卡页只接 `扫荡`，不能直接接 `开始战斗` 跳过次数弹窗
    assert potion["每日探索_已回到关卡页"]["next"] == ["扫荡"]


def test_entry_runs_prepare_in_both_modes():
    """两种模式都必须在入口跑一次 prepare（读设置/读体力/算计划）。

    少了这一步，「指定次数」就拿不到 batches，`set_sweep_count` 直接判死；
    这也正是 22:01 那次失败（误触到敌方信息）的根因。
    """
    interface = json.loads(
        (ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig")
    )
    option = interface["option"]
    for key in ("每日探索_使用体力药-消耗完", "每日探索_使用体力药-自定"):
        cases = option[key]["cases"]
        assert [c["name"] for c in cases] == ["不使用", "使用"]
        for case in cases:
            assert case["pipeline_override"]["每日探索_体力药准备"] == {"enabled": True}, (key, case["name"])

    potion = _load_pipeline("每日探索-体力药.json")
    prepare = potion["每日探索_体力药准备"]
    assert prepare["custom_action_param"] == {"operation": "prepare"}
    # 成功路径单出口过真 OCR 页闸，再分派（收尾 / 补药 / 扫荡）；on_error 只留给「读设置或体力失败」
    assert prepare["on_error"] == ["通用-返回主页"]
    assert prepare["next"] == ["每日探索_体力药准备_页闸"]
    prepare_gate = potion["每日探索_体力药准备_页闸"]
    assert prepare_gate["recognition"] == "OCR"
    assert prepare_gate["next"] == ["每日探索_计划结束收尾", "每日探索_待使用体力药", "扫荡"]


def test_double_reward_option_still_wired():
    interface = json.loads(
        (ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig")
    )
    task = next(t for t in interface["task"] if t["name"] == "每日探索")
    assert "每日探索掉落加成" in task["option"]

    cases = interface["option"]["每日探索掉落加成"]["cases"]
    overrides = {c["name"]: c["pipeline_override"]["开启加成"] for c in cases}
    assert overrides["Yes"]["expected"] == "使用"
    assert overrides["No"]["expected"] == "不使用"
    assert overrides["No"]["roi"] != overrides["Yes"]["roi"]


def test_stamina_mode_option_is_reachable_in_the_ui():
    """「体力消耗方式」必须挂在每日探索任务上，否则 UI 里根本选不到。

    这段定义曾经从 interface.json 里丢过一次（只剩旧的「是否手动选择次数」），
    agent 侧读不到就永远吃默认值、「指定次数」整条路变死。这里钉住它。
    """
    interface = json.loads(
        (ROOT / "assets" / "interface.json").read_text(encoding="utf-8-sig")
    )
    option = interface["option"]
    task = next(t for t in interface["task"] if t["name"] == "每日探索")
    assert "体力消耗方式" in task["option"], "任务里没挂「体力消耗方式」"
    assert "是否手动选择次数(开启燃料使用)" not in task["option"]

    mode = option["体力消耗方式"]
    assert mode["type"] == "select"
    assert mode["default_case"] == "消耗完体力"
    assert [c["name"] for c in mode["cases"]] == ["消耗完体力", "指定次数"]

    # 两个 case 的 override 都要指向真实存在的 pipeline 节点
    merged = {}
    for name in ("通用-扫荡.json", "每日探索.json", "每日探索-体力药.json"):
        merged.update(_load_pipeline(name))
    for case in mode["cases"]:
        for node_name, override in case["pipeline_override"].items():
            assert node_name in merged, (case["name"], node_name)
            assert set(override) <= {"enabled", "next", "roi", "expected"}, case["name"]

    # 「消耗完体力」必须开着算次数的节点；「指定次数」必须关掉旧的次数弹窗链
    consume = next(c for c in mode["cases"] if c["name"] == "消耗完体力")
    assert consume["pipeline_override"]["每日探索_按体力计算次数"] == {"enabled": True}
    assert consume["pipeline_override"]["扫荡次数选择"] == {"enabled": True}
    assert consume["option"] == ["每日探索_使用体力药-消耗完"]

    custom = next(c for c in mode["cases"] if c["name"] == "指定次数")
    assert custom["pipeline_override"]["扫荡次数选择"] == {"enabled": False}
    assert custom["pipeline_override"]["每日探索_按次数扫荡"] == {"enabled": True}
    assert custom["option"] == ["每日探索_自定次数", "每日探索_使用体力药-自定"]

    # 被引用的子选项都要有定义（否则 UI 报错或静默消失）
    for key in ("每日探索_自定次数", "每日探索_使用体力药-消耗完",
                "每日探索_使用体力药-自定", "每日探索_体力药类型",
                "每日探索_体力药数量"):
        assert key in option, key


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("DAILY_STAMINA_DIALOG_OK (%d tests)" % len(tests))
