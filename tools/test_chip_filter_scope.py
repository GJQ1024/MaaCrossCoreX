# -*- coding: utf-8 -*-
"""芯片整理的筛选范围契约（P-179）。

用户口径（P-179 台账）：把「芯片合成」那套筛选能力移植到「芯片整理」，让整理
不必逐张弹 575 次详情。落地口径：
- 三个勾选项（品质 / 主技能 / 主技能等级）不勾 ⇒ 老行为（按容量读全部），零回归；
- 勾了 ⇒ 先给仓库页设好筛选范围，再按「详情能不能点开」扫描（筛选后长度与容量无关）；
- 面板打不开 / 确定后按钮没变「筛选中」⇒ fail-closed，一张芯片都不读；
- 多选时面板每维只能选一个，所以按 (品质 × 主技能 × 等级) 组合逐组读，换组前回库存顶部。

老实现（MCC_CHIP_FILTER_AGENT_DIR 指向改动前的备份）在「勾了也没设筛选」与
「筛选后仍按容量算」两处变红。
"""

from pathlib import Path
from types import SimpleNamespace
import json
import os
import sys

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(os.environ.get("MCC_CHIP_FILTER_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

import chip_build_select  # noqa: E402
import chip_filter_flow  # noqa: E402
import chip_pipeline  # noqa: E402


class _Call:
    def __init__(self):
        self.items = []

    def __call__(self, *args, **kwargs):
        self.items.append((args, kwargs))


def _patched_panel(state=None, confirm_active=None, confirm_ok=True, ensure_ok=True,
                   reset_ok=True, click_ok=True, find_ok=True):
    """把 panel 机件换成记录器；返回 (记录 dict, restore 函数)。

    confirm_active 非 None 时，「确定」会把仓库页按钮状态改成它（模拟点完确定后
    按钮由「筛选」变金色「筛选中」，或重置后变回「筛选」）。
    """
    names = ["_ensure_panel", "_reset_panel", "_confirm_panel", "_click_point",
             "_find_and_click_panel_text"]
    saved = {name: getattr(chip_build_select, name) for name in names}
    calls = {name: _Call() for name in names}

    chip_build_select._ensure_panel = lambda context: (calls["_ensure_panel"](), ensure_ok)[1]
    chip_build_select._reset_panel = lambda context: (calls["_reset_panel"](), reset_ok)[1]
    def _confirm(context):
        calls["_confirm_panel"]()
        if state is not None and confirm_active is not None:
            state["active"] = bool(confirm_active)
        return confirm_ok

    chip_build_select._confirm_panel = _confirm
    chip_build_select._click_point = (
        lambda context, point, label, attempts=3: (calls["_click_point"](point, label), click_ok)[1]
    )
    chip_build_select._find_and_click_panel_text = (
        lambda context, name, max_steps=14: (calls["_find_and_click_panel_text"](name), find_ok)[1]
    )

    def restore():
        for name, fn in saved.items():
            setattr(chip_build_select, name, fn)

    return calls, restore


def _engine(fake_scope=True, active_after=True, scope_ok=True, capacity=449, cards=None, scrollable=False):
    flow = chip_filter_flow.ChipFilterFlow()
    state = {"active": False, "scope_calls": [], "top_resets": 0, "processed": []}

    def _apply_scope(self, context, quality="", skill="", level=""):
        state["scope_calls"].append((quality, skill, level))
        if not scope_ok:
            return False
        wanted = any(value for value in (quality, skill, level))
        state["active"] = wanted and active_after
        return True

    def _filter_button_active(self, context, image=None):
        return state["active"]

    def _read_capacity(context):
        return capacity

    def _reset_inventory_top(context):
        state["top_resets"] += 1
        return True

    def _scroll_next_row_to_first(context, row):
        return scrollable

    def _process_slot(context, slot, plan, results, summary, dry_run=False, presence=False):
        state["processed"].append(slot["index"])
        summary["attempted"] += 1
        if presence and cards is not None and slot["index"] > cards:
            summary["attempted"] -= 1
            return "empty"
        summary["read"] += 1
        return "ok"

    def _is_chip_selection_page(context, image):
        return True

    def _shot(context):
        return None

    def _save_results(results, capacity, summary):
        state["saved"] = {"capacity": capacity, "summary": dict(summary)}

    # 挂在实例上的函数不会自动绑定 self，所以签名里不带 self。
    # 只是 pipeline 状态机测试才替换 _apply_scope；面板级用例要用真实现。
    if fake_scope:
        flow._apply_scope = _apply_scope.__get__(flow)
    flow._filter_button_active = _filter_button_active.__get__(flow)
    flow._read_capacity = _read_capacity
    flow._reset_inventory_top = _reset_inventory_top
    flow._scroll_next_row_to_first = _scroll_next_row_to_first
    flow._process_slot = _process_slot
    flow._is_chip_selection_page = _is_chip_selection_page
    flow._shot = _shot
    flow._save_results = _save_results
    return flow, state


class _Ctx:
    def __init__(self):
        self.tasker = SimpleNamespace(stopping=False, running=True)


class _Argv:
    def __init__(self, param):
        self.custom_action_param = json.dumps(param, ensure_ascii=False)
        self.node_name = "chip_scope_test"


def _drive(flow, options, operations, capacity=449):
    """跑一段 chip_pipeline 操作序列，返回每步结果与最终 _SESSION。

    options 走引擎的 _saved_task_options 注入（init 会用它重建 _SESSION["options"]）。
    """
    flow._saved_task_options = lambda: dict(options)
    chip_pipeline.ChipFilterFlow = lambda: flow
    chip_pipeline._SESSION.clear()
    action = chip_pipeline.ChipPipelineAction()
    context = _Ctx()
    results = [action.run(context, _Argv({"operation": name})) for name in operations]
    return results, chip_pipeline._SESSION


SCOPE_EMPTY = {"qualities": [], "skills": [], "levels": []}


def test_parse_scope_options_reads_three_dimensions():
    options = {
        "芯片整理_芯片品质": {"selected_cases": ["R4", "R5", "R4"]},
        "芯片整理_主技能": {"selected_cases": ["引爆", "连击"]},
        "芯片整理_主技能等级": {"selected_cases": ["主技能等级2", "2", "9"]},
    }
    scope = chip_filter_flow.parse_scope_options(options)
    assert scope == {"qualities": ["R4", "R5"], "skills": ["引爆", "连击"], "levels": ["2"]}


def test_parse_scope_options_missing_keys_means_no_filter():
    assert chip_filter_flow.parse_scope_options({}) == {"qualities": [], "skills": [], "levels": []}
    assert chip_filter_flow.scope_is_active({}) is False


def test_scope_passes_enumerates_combinations():
    scope = {"qualities": ["R4", "R5"], "skills": ["引爆"], "levels": ["2"]}
    assert chip_filter_flow.scope_passes(scope) == [
        {"quality": "R4", "skill": "引爆", "level": "2"},
        {"quality": "R5", "skill": "引爆", "level": "2"},
    ]
    assert chip_filter_flow.scope_passes({}) == [{"quality": "", "skill": "", "level": ""}]


def test_apply_scope_without_scope_and_no_leftover_does_not_touch_panel():
    flow, state = _engine(fake_scope=False)
    calls, restore = _patched_panel(state=state)
    try:
        assert flow._apply_scope(_Ctx()) is True
        assert not calls["_ensure_panel"].items
        assert not calls["_confirm_panel"].items
    finally:
        restore()


def test_apply_scope_without_scope_clears_leftover_filter():
    flow, state = _engine(fake_scope=False)
    state["active"] = True
    calls, restore = _patched_panel(state=state, confirm_active=False)
    try:
        assert flow._apply_scope(_Ctx()) is True
        assert len(calls["_ensure_panel"].items) == 1
        assert len(calls["_reset_panel"].items) == 1
        assert len(calls["_confirm_panel"].items) == 1
        assert state["active"] is False
    finally:
        restore()


def test_apply_scope_sets_quality_skill_and_level_then_verifies():
    flow, state = _engine(fake_scope=False)
    calls, restore = _patched_panel(state=state, confirm_active=True)
    try:
        assert flow._apply_scope(_Ctx(), "R4", "引爆", "2") is True
        assert [args[0] for args, _ in calls["_click_point"].items] == [
            chip_build_select.QUALITY_POINTS["R4"]
        ]
        assert [args[0] for args, _ in calls["_find_and_click_panel_text"].items] == [
            "引爆", "主技能等级2"
        ]
        assert len(calls["_confirm_panel"].items) == 1
        assert state["active"] is True
    finally:
        restore()


def test_apply_scope_fails_closed_when_panel_will_not_open():
    flow, state = _engine(fake_scope=False)
    calls, restore = _patched_panel(state=state, confirm_active=True, ensure_ok=False)
    try:
        assert flow._apply_scope(_Ctx(), "R4", "引爆", "") is False
        assert not calls["_click_point"].items
        assert not calls["_confirm_panel"].items
        assert state["active"] is False
    finally:
        restore()


def test_apply_scope_fails_closed_when_button_stays_plain():
    flow, state = _engine(fake_scope=False)
    calls, restore = _patched_panel(state=state, confirm_active=False)
    try:
        assert flow._apply_scope(_Ctx(), "R4", "", "") is False
    finally:
        restore()


def test_filter_init_fails_closed_when_scope_cannot_be_applied():
    flow, state = _engine(scope_ok=False)
    results, session = _drive(
        flow,
        {"cleanup": False, "filter": True, "scope": {"qualities": ["R4"], "skills": [], "levels": []}},
        ["init", "filter_reset_started", "filter_init"],
    )
    assert results[-1] is False
    assert session["status"] == "filter_failed"
    assert state["processed"] == []


def test_unfiltered_run_still_uses_capacity():
    flow, state = _engine(capacity=5)
    results, session = _drive(
        flow, {"cleanup": False, "filter": True, "scope": SCOPE_EMPTY},
        ["init", "filter_reset_started", "filter_init"] + ["process_slot"] * 5 + ["filter_finish"],
        capacity=5,
    )
    assert all(results), results
    assert state["scope_calls"] == [("", "", "")]
    assert state["processed"] == [1, 2, 3, 4, 5]
    assert session["summary"]["attempted"] == 5
    assert session["summary"]["read"] == 5
    assert session["filter_done"] is True


def test_filtered_run_stops_at_empty_slot_and_ignores_capacity():
    flow, state = _engine(capacity=449, cards=3)
    results, session = _drive(
        flow,
        {"cleanup": False, "filter": True, "scope": {"qualities": ["R4"], "skills": [], "levels": []}},
        ["init", "filter_reset_started", "filter_init"] + ["process_slot"] * 4 + ["filter_finish"],
    )
    assert all(results), results
    assert state["scope_calls"] == [("R4", "", "")]
    assert state["processed"] == [1, 2, 3, 4]
    summary = session["summary"]
    assert summary["attempted"] == 3
    assert summary["read"] == 3
    assert summary["failed"] == 0
    assert session["filter_done"] is True


def test_filtered_run_advances_to_next_pass():
    flow, state = _engine(capacity=449, cards=2)
    results, session = _drive(
        flow,
        {"cleanup": False, "filter": True,
         "scope": {"qualities": ["R4", "R5"], "skills": [], "levels": []}},
        ["init", "filter_reset_started", "filter_init"] + ["process_slot"] * 5 + ["filter_finish"],
    )
    assert all(results), results
    assert state["scope_calls"] == [("R4", "", ""), ("R5", "", "")]
    assert state["top_resets"] == 1
    assert session["pass_index"] == 1
    assert session["summary"]["read"] == 4
    assert session["filter_done"] is True
