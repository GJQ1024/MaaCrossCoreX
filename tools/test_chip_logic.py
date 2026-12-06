# -*- coding: utf-8 -*-
"""Offline tests for chip-detail parsing and deterministic grid order."""

from pathlib import Path
import copy
import json
import os
import sys

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
# 红测入口：把 MCC_CHIP_LOGIC_AGENT_DIR 指向改前备份可复现失败
AGENT_DIR = Path(os.environ.get("MCC_CHIP_LOGIC_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

from chip_filter_flow import (  # noqa: E402
    ChipFilterFlow,
    CHIP_ROW_SCROLL_DURATION,
    CHIP_ROW_SCROLL_END_Y,
    CHIP_ROW_SCROLL_START_Y,
    DETAIL_LOCK_TOGGLE,
    MAIN_SKILLS,
    SUB_SKILLS,
    VISIBLE_SLOTS,
    parse_detail_level_cluster,
    parse_decompose_selected_count,
    quality_option_is_selected,
)
from chip_domain import (  # noqa: E402
    chip_detail_signature,
    has_stable_detail,
    parse_level,
    should_lock_chip,
    validate_filter_plan,
    validate_chip_detail,
)
from chip_recognition import classify_lock_scores  # noqa: E402
import chip_build_select  # noqa: E402


def test_decompose_selected_count_keeps_fraction_boundary():
    assert parse_decompose_selected_count("已选择0/500件") == 0
    assert parse_decompose_selected_count("已选择 12／500 件") == 12
    assert parse_decompose_selected_count("确认分解") is None


def test_quality_selected_frame_is_read_without_channel_order_dependency():
    for yellow in ((20, 190, 245), (245, 190, 20)):
        image = np.zeros((1080, 1920, 3), dtype=np.uint8)
        image[770:880, 1000:1020] = yellow
        assert quality_option_is_selected(image, (1064, 820)) is True
    assert quality_option_is_selected(
        np.zeros((1080, 1920, 3), dtype=np.uint8), (1064, 820)
    ) is False


def test_quality_dialog_does_not_depend_on_selected_star_labels():
    flow = ChipFilterFlow.__new__(ChipFilterFlow)
    flow._page_text = lambda _ctx, _image, _roi: "品质 2星 3星 4星 确定"
    assert flow._is_quality_dialog(object(), object()) is True
    flow._page_text = lambda _ctx, _image, _roi: "1星 2星 3星 4星"
    assert flow._is_quality_dialog(object(), object()) is False


def test_grid_is_six_columns_then_next_row():
    assert [item["index"] for item in VISIBLE_SLOTS] == list(range(1, 19))
    assert VISIBLE_SLOTS[0]["point"] == (169, 270)
    assert VISIBLE_SLOTS[5]["point"] == (1429, 270)
    assert VISIBLE_SLOTS[6]["point"] == (169, 520)


def test_recorded_skill_catalog_is_complete():
    assert len(MAIN_SKILLS) == 36
    assert len(set(MAIN_SKILLS)) == 36
    assert "压力" in MAIN_SKILLS
    assert len(SUB_SKILLS) == 8
    assert len(set(SUB_SKILLS)) == 8


def test_detail_classification():
    detail = validate_chip_detail([
        ("切割", 2), ("攻击", 1), ("命中", 2), ("防御", 2),
    ])
    assert detail["main_skill"] == {"name": "切割", "level": 2}
    assert detail["sub_skills"][2] == {"name": "防御", "level": 2}


def test_invalid_main_or_level_is_rejected():
    assert validate_chip_detail([
        ("攻击", 2), ("命中", 2), ("耐久", 1), ("防御", 2),
    ]) is None
    assert validate_chip_detail([
        ("切割", 4), ("命中", 2), ("耐久", 1), ("防御", 2),
    ]) is None


def test_level_parser_and_recorded_lock_point():
    assert parse_level("等级. 2") == 2
    assert parse_level("3") == 3
    assert parse_level("等级 15") is None
    assert DETAIL_LOCK_TOGGLE == (1207, 196)


def test_detail_level_cluster_handles_real_level_one_ocr_split():
    assert parse_detail_level_cluster(["等级.", "④"]) == 1
    assert parse_detail_level_cluster(["等级.", "+"]) == 1
    assert parse_detail_level_cluster(["等级。2", "④"]) == 2
    assert parse_detail_level_cluster(["等级."]) is None
    # P-215：真机 0015_120258.png 第三行 OCR 文本为「等级.1（」，括号粘在尾部
    assert parse_detail_level_cluster(["等级.1（", "④"]) == 1
    assert parse_detail_level_cluster(["等级.2（"]) == 2
    assert parse_detail_level_cluster(["等级.1）"]) == 1
    assert parse_detail_level_cluster(["等级.", "（"]) is None


def test_saved_plan_match_logic():
    detail = validate_chip_detail([
        ("切割", 2), ("攻击", 1), ("命中", 2), ("防御", 2),
    ])
    plan = {
        "levels": {
            "1": {"mode": "unlock", "conditions": {}},
            "2": {
                "mode": "conditional",
                "conditions": {
                    "切割": {
                        "effective_sub_skills": ["攻击", "命中"],
                        "minimum_total_level": 3,
                    }
                },
            },
            "3": {"mode": "lock", "conditions": {}},
        }
    }
    assert should_lock_chip(detail, plan) is True
    detail["sub_skills"][1]["level"] = 1
    assert should_lock_chip(detail, plan) is False
    detail["main_skill"]["level"] = 3
    assert should_lock_chip(detail, plan) is True


def test_effective_sub_skill_total_is_per_main_skill():
    detail = validate_chip_detail([
        ("切割", 2), ("攻击", 2), ("暴伤", 1), ("防御", 3),
    ])
    plan = {
        "levels": {
            "1": {"mode": "unlock", "conditions": {}},
            "2": {
                "mode": "conditional",
                "conditions": {
                    "切割": {
                        "minimum_total_level": 5,
                        "effective_sub_skills": ["暴伤", "攻击", "瞄准"],
                    },
                    "重击": {
                        "minimum_total_level": 2,
                        "effective_sub_skills": ["攻击", "速度"],
                    },
                },
            },
            "3": {"mode": "lock", "conditions": {}},
        }
    }
    # 防御未被“切割”选为有效词条，因此总和只有攻击2 + 暴伤1 = 3。
    assert should_lock_chip(detail, plan) is False
    detail["sub_skills"][1]["level"] = 3
    assert should_lock_chip(detail, plan) is True


def test_incomplete_cf3_condition_does_not_lock():
    detail = validate_chip_detail([
        ("切割", 2), ("攻击", 2), ("耐久", 1), ("防御", 2),
    ])
    plan = {
        "levels": {
            "1": {"mode": "unlock", "conditions": {}},
            "2": {"mode": "conditional", "conditions": {
                "切割": {"effective_sub_skills": ["攻击"]}
            }},
            "3": {"mode": "lock", "conditions": {}},
        }
    }
    assert should_lock_chip(detail, plan) is False


def test_remainder_slots_are_bottom_aligned_after_full_pages():
    first_page = ChipFilterFlow._remainder_slots(7)
    assert [slot["point"] for slot in first_page] == [item["point"] for item in VISIBLE_SLOTS[:7]]
    bottom_page = ChipFilterFlow._remainder_slots(475)
    assert [slot["index"] for slot in bottom_page] == list(range(469, 476))
    assert bottom_page[0]["point"] == (169, 545)
    assert bottom_page[-1]["point"] == (169, 795)


def test_row_scanner_reuses_fixed_first_row_coordinates():
    slots = ChipFilterFlow._row_slots(19, 6, 270)
    assert [slot["index"] for slot in slots] == list(range(19, 25))
    assert [slot["point"] for slot in slots] == [
        (x, 270) for x in (169, 421, 673, 925, 1177, 1429)
    ]


def test_row_scroll_uses_slow_fixed_distance_without_page_jump():
    assert CHIP_ROW_SCROLL_START_Y - CHIP_ROW_SCROLL_END_Y == 181
    assert CHIP_ROW_SCROLL_DURATION == 1000


def test_detail_signature_ignores_dynamic_toggle_position():
    first = {
        "main_skill": {"name": "切割", "level": 2},
        "sub_skills": [{"name": "攻击", "level": 3}],
        "_lock_toggle_point": (1207, 155),
    }
    second = dict(first, _lock_toggle_point=(1207, 158))
    assert chip_detail_signature(first) == chip_detail_signature(second)


def test_detail_requires_three_consecutive_identical_reads():
    detail = {
        "main_skill": {"name": "切割", "level": 2},
        "sub_skills": [
            {"name": "攻击", "level": 3},
            {"name": "命中", "level": 1},
            {"name": "暴伤", "level": 1},
        ],
    }
    wrong = copy.deepcopy(detail)
    wrong["sub_skills"][0]["level"] = 2
    assert has_stable_detail([detail, detail]) is False
    assert has_stable_detail([detail, detail, detail]) is True
    assert has_stable_detail([detail, wrong, wrong]) is False


def test_duplicate_ocr_skill_rows_are_rejected():
    assert validate_chip_detail([
        ("切割", 2), ("攻击", 3), ("攻击", 1), ("暴伤", 1)
    ]) is None


def test_cf3_custom_plan_is_validated_before_any_chip_action():
    plan = json.loads(
        (ROOT / "assets" / "default" / "chip_filter_plan.json").read_text(
            encoding="utf-8"
        )
    )
    validate_filter_plan(plan)
    assert plan["levels"]["1"]["mode"] == "unlock"
    assert plan["levels"]["2"]["conditions"]["压力"] == plan["levels"]["2"]["conditions"]["乘风"]
    assert plan["levels"]["3"]["mode"] == "lock"

    pressure_detail = validate_chip_detail([
        ("压力", 2), ("速度", 1), ("命中", 1), ("攻击", 1),
    ])
    assert pressure_detail is not None
    assert should_lock_chip(pressure_detail, plan) is False
    pressure_detail["main_skill"]["level"] = 1
    assert should_lock_chip(pressure_detail, plan) is False
    pressure_detail["main_skill"]["level"] = 3
    assert should_lock_chip(pressure_detail, plan) is True

    old_version = copy.deepcopy(plan)
    old_version["version"] = 2
    try:
        validate_filter_plan(old_version)
    except ValueError as exc:
        assert "CF3" in str(exc)
    else:
        raise AssertionError("CF2 plan must be rejected")

    incomplete = copy.deepcopy(plan)
    incomplete["levels"]["2"]["conditions"].pop("切割")
    try:
        validate_filter_plan(incomplete)
    except ValueError as exc:
        assert "切割" in str(exc)
    else:
        raise AssertionError("Incomplete custom plan must be rejected")


class _StableClickFlow(ChipFilterFlow):
    def __init__(self, transitions):
        self.state = "source"
        self.transitions = list(transitions)
        self.clicks = 0

    @staticmethod
    def _sleep(_context, _seconds):
        return None

    def _shot(self, _context):
        return self.state

    def _click(self, _context, _point, _label):
        self.clicks += 1
        if self.transitions:
            self.state = self.transitions.pop(0)

    def _wait_for(self, context, predicate, _timeout, _label, warn=True):
        return predicate(context, self.state)


def test_stable_click_retries_only_while_source_page_remains():
    flow = _StableClickFlow(["source", "target"])
    ok = flow._click_and_confirm(
        object(), (1, 1), "快捷选择",
        lambda _ctx, image: image == "target", "品质弹窗",
        source_predicate=lambda _ctx, image: image == "source",
    )
    assert ok is True
    assert flow.clicks == 2


def test_stable_click_stops_when_page_changes_to_unknown_state():
    flow = _StableClickFlow(["unknown", "target"])
    ok = flow._click_and_confirm(
        object(), (1, 1), "快捷选择",
        lambda _ctx, image: image == "target", "品质弹窗",
        source_predicate=lambda _ctx, image: image == "source",
    )
    assert ok is False
    assert flow.clicks == 1


def test_chip_selection_page_excludes_decompose_overlays():
    flow = ChipFilterFlow.__new__(ChipFilterFlow)
    flow._is_chip_page = lambda _ctx, _image: True
    flow._is_decompose_page = lambda _ctx, image: image == "decompose"
    flow._is_quality_dialog = lambda _ctx, image: image == "quality"
    flow._is_sell_dialog = lambda _ctx, image: image == "sell"
    flow._is_reward_popup = lambda _ctx, image: image == "reward"

    for page in ("decompose", "quality", "sell", "reward"):
        assert flow._is_chip_selection_page(object(), page) is False
    assert flow._is_chip_selection_page(object(), "inventory") is True


def test_decompose_selection_page_excludes_foreground_dialogs():
    flow = ChipFilterFlow.__new__(ChipFilterFlow)
    flow._is_decompose_page = lambda _ctx, _image: True
    flow._is_quality_dialog = lambda _ctx, image: image == "quality"
    flow._is_sell_dialog = lambda _ctx, image: image == "sell"
    flow._is_reward_popup = lambda _ctx, image: image == "reward"

    for page in ("quality", "sell", "reward"):
        assert flow._is_decompose_selection_page(object(), page) is False
    assert flow._is_decompose_selection_page(object(), "decompose") is True


class _SingleToggleFlow(ChipFilterFlow):
    def __init__(self):
        self.click_labels = []
        self.lock_visuals = iter((False, False))

    @staticmethod
    def _sleep(_context, _seconds):
        return None

    def _read_detail_lock_visual(self, _image, _point):
        return next(self.lock_visuals)

    def _click(self, _context, _point, label):
        self.click_labels.append(label)

    @staticmethod
    def _shot(_context):
        return object()

    @staticmethod
    def _is_detail_open(_context, _image):
        return True

    @staticmethod
    def _read_detail(_context):
        return {
            "main_skill": {"name": "切割", "level": 3},
            "sub_skills": [
                {"name": "攻击", "level": 1},
                {"name": "命中", "level": 1},
                {"name": "暴伤", "level": 1},
            ],
            "_lock_toggle_point": (1207, 158),
        }


def test_lock_toggle_is_never_clicked_twice_when_verification_stays_stale():
    flow = _SingleToggleFlow()
    summary = {
        "attempted": 0, "read": 0, "locked": 0, "unlocked": 0,
        "unchanged": 0, "planned": 0, "failed": 0,
        "lock_state_failed": 0, "verify_failed": 0,
    }
    plan = {"levels": {"3": {"mode": "lock", "conditions": {}}}}
    flow._process_slot(
        object(), {"index": 1, "point": (169, 270)}, plan, [], summary
    )
    assert flow.click_labels.count("上锁") == 1
    assert not any("重试" in label for label in flow.click_labels)
    assert summary["verify_failed"] == 1


class _UnlockGuardFlow(_SingleToggleFlow):
    def __init__(self):
        super().__init__()
        self.lock_visuals = iter((True,))
        self.details = iter((
            {
                "main_skill": {"name": "切割", "level": 2},
                "sub_skills": [
                    {"name": "攻击", "level": 2},
                    {"name": "耐久", "level": 1},
                    {"name": "坚韧", "level": 1},
                ],
                "_lock_toggle_point": (1207, 155),
            },
            {
                "main_skill": {"name": "切割", "level": 2},
                "sub_skills": [
                    {"name": "攻击", "level": 3},
                    {"name": "耐久", "level": 1},
                    {"name": "坚韧", "level": 1},
                ],
                "_lock_toggle_point": (1207, 155),
            },
        ))

    def _read_detail(self, _context):
        return next(self.details)

class _AlreadyLockedFlow(_SingleToggleFlow):
    def __init__(self):
        super().__init__()
        self.lock_visuals = iter((True,))


def test_already_locked_matching_chip_is_not_toggled():
    flow = _AlreadyLockedFlow()
    summary = {
        "attempted": 0, "read": 0, "locked": 0, "unlocked": 0,
        "unchanged": 0, "planned": 0, "failed": 0,
        "lock_state_failed": 0, "unlock_guard_failed": 0,
        "verify_failed": 0,
    }
    plan = {"levels": {"3": {"mode": "lock", "conditions": {}}}}
    flow._process_slot(
        object(), {"index": 1, "point": (169, 270)}, plan, [], summary
    )
    assert "上锁" not in flow.click_labels
    assert "取消上锁" not in flow.click_labels
    assert summary["unchanged"] == 1


def test_lock_click_uses_detail_aligned_toggle_point():
    flow = _SingleToggleFlow()
    clicked = []
    flow._read_detail = lambda _context: {
        "main_skill": {"name": "切割", "level": 3},
        "sub_skills": [
            {"name": "攻击", "level": 1},
            {"name": "命中", "level": 1},
            {"name": "暴伤", "level": 1},
        ],
        "_lock_toggle_point": (1207, 193),
    }
    flow._click = lambda _context, point, label: clicked.append((point, label))
    summary = {
        "attempted": 0, "read": 0, "locked": 0, "unlocked": 0,
        "unchanged": 0, "planned": 0, "failed": 0,
        "lock_state_failed": 0, "unlock_guard_failed": 0,
        "verify_failed": 0,
    }
    plan = {"levels": {"3": {"mode": "lock", "conditions": {}}}}
    flow._process_slot(
        object(), {"index": 1, "point": (169, 270)}, plan, [], summary
    )
    assert ((1207, 193), "上锁") in clicked


def test_unlock_requires_a_second_identical_negative_detail_read():
    flow = _UnlockGuardFlow()
    summary = {
        "attempted": 0, "read": 0, "locked": 0, "unlocked": 0,
        "unchanged": 0, "planned": 0, "failed": 0,
        "lock_state_failed": 0, "unlock_guard_failed": 0,
        "verify_failed": 0,
    }
    plan = {
        "levels": {
            "2": {
                "mode": "conditional",
                "conditions": {
                    "切割": {
                        "minimum_total_level": 3,
                        "effective_sub_skills": ["攻击", "瞄准", "暴伤", "命中"],
                    }
                },
            }
        }
    }
    flow._process_slot(
        object(), {"index": 1, "point": (169, 270)}, plan, [], summary
    )
    assert "取消上锁" not in flow.click_labels
    assert summary["unlock_guard_failed"] == 1


def test_lock_state_requires_consistent_frames_and_rejects_conflicts():
    assert classify_lock_scores([0.91, 0.92]) is True
    assert classify_lock_scores([0.60, 0.62]) is False
    assert classify_lock_scores([0.91, 0.60]) is None


def test_detail_lock_visual_distinguishes_closed_and_open_shackle():
    point = (1207, 196)
    closed = np.zeros((1080, 1920, 3), dtype=np.uint8)
    closed[195:211, 1193:1222] = 255
    closed[185:195, 1210:1217] = 255
    assert ChipFilterFlow._read_detail_lock_visual(closed, point) is True

    opened = np.zeros((1080, 1920, 3), dtype=np.uint8)
    opened[195:211, 1193:1222] = 255
    opened[185:195, 1210:1217] = 0
    assert ChipFilterFlow._read_detail_lock_visual(opened, point) is False



def _patch_path_click():
    """拦截获取途径的坐标点击，返回 (点击记录, 还原函数)。"""
    clicks = []
    original = chip_build_select._click_point

    def fake(context, point, label, attempts=3):
        clicks.append((label, tuple(point)))
        return True

    chip_build_select._click_point = fake
    return clicks, lambda: setattr(chip_build_select, "_click_point", original)


def test_chip_path_all_never_clicks():
    """获取途径=全部（默认/空串）不点坐标：重置态本身就是全部。"""
    assert chip_build_select.collect_path({}) == "全部"
    assert chip_build_select.collect_path({"path": ""}) == "全部"
    assert chip_build_select.collect_path({"path": "  "}) == "全部"
    clicks, restore = _patch_path_click()
    try:
        assert chip_build_select._apply_filters(None, "全部", "全部", "全部") is True
        assert chip_build_select._apply_filters(None, "全部", "全部", "全部", "全部") is True
        assert clicks == []
    finally:
        restore()


def test_chip_path_points_clicked():
    """芯片嵌合 / 其他途径 点各自分区内的实测坐标（1280x720）。"""
    clicks, restore = _patch_path_click()
    try:
        assert chip_build_select._apply_filters(None, "全部", "全部", "全部", "芯片嵌合") is True
        assert clicks == [("获取途径 芯片嵌合", (469, 507))]
        clicks.clear()
        assert chip_build_select._apply_filters(None, "全部", "全部", "全部", "其他途径") is True
        assert clicks == [("获取途径 其他途径", (640, 508))]
    finally:
        restore()


def test_chip_path_unknown_fails_closed():
    """未知获取途径：报错并返回 False，绝不猜坐标。"""
    clicks, restore = _patch_path_click()
    try:
        assert chip_build_select._apply_filters(None, "全部", "全部", "全部", "远古途径") is False
        assert clicks == []
        # 全部以外的值必须命中 PATH_POINTS，界面只认这两个
        assert set(chip_build_select.PATH_POINTS) == {"芯片嵌合", "其他途径"}
    finally:
        restore()

class _FakeClickOp:
    def wait(self):
        return None


class _FakeController:
    def __init__(self):
        self.clicks = []

    def post_click(self, x, y):
        self.clicks.append((int(x), int(y)))
        return _FakeClickOp()


def _fake_context():
    controller = _FakeController()
    tasker = type("Tasker", (), {"controller": controller})()
    return type("Ctx", (), {"tasker": tasker})(), controller


def _patch_panel_for_entry_test(states, dump_sink=None, ocr_items=None):
    """拦截截图/OCR/面板判据/延时；states 依序消费 False=未开 True=已开。"""
    saved = (
        chip_build_select._shot,
        chip_build_select._ocr,
        chip_build_select._panel_open,
        chip_build_select.time.sleep,
        chip_build_select._dump_frame,
    )
    chips = {"states": list(states)}
    ocr = list(ocr_items or [])

    def fake_panel_open(_context):
        if chips["states"]:
            return chips["states"].pop(0)
        return False

    def fake_ocr(_context, _image, roi):
        if list(roi) == list(chip_build_select.WAREHOUSE_FILTER_ROI):
            return [(text, list(box)) for text, box in ocr]
        return []

    def fake_dump(_image, name):
        if dump_sink is not None:
            dump_sink.append(name)
        return None

    chip_build_select._shot = lambda _context: object()
    chip_build_select._ocr = fake_ocr
    chip_build_select._panel_open = fake_panel_open
    chip_build_select.time.sleep = lambda _seconds: None
    chip_build_select._dump_frame = fake_dump

    def restore():
        (
            chip_build_select._shot,
            chip_build_select._ocr,
            chip_build_select._panel_open,
            chip_build_select.time.sleep,
            chip_build_select._dump_frame,
        ) = saved

    return restore


def test_warehouse_filter_entry_roi_covers_top_bar_button():
    """仓库页顶栏「筛选」入口用 ROI 认字后再点：ROI 必须覆盖 (533,35,48,25) 按钮框。"""
    roi = chip_build_select.WAREHOUSE_FILTER_ROI
    assert len(roi) == 4
    assert roi[0] <= 533 and roi[1] <= 35
    assert roi[0] + roi[2] >= 581 and roi[1] + roi[3] >= 60


def test_open_panel_clicks_recognized_entry_and_requires_title():
    """先 OCR 认到「筛选」，再点它的中心；点完必须认到「筛选范围」。"""
    context, controller = _fake_context()
    restore = _patch_panel_for_entry_test(
        [False, True], ocr_items=[("筛选", [533, 35, 48, 25])]
    )
    try:
        assert chip_build_select._open_panel(context) is True
    finally:
        restore()
    assert controller.clicks == [(557, 47)]


def test_open_panel_never_clicks_when_entry_unrecognized():
    """OCR 认不到「筛选」时一次都不点，留帧 + 返回 False（不许盲点）。"""
    context, controller = _fake_context()
    dumped = []
    restore = _patch_panel_for_entry_test([False], dumped, ocr_items=[])
    try:
        assert chip_build_select._open_panel(context) is False
    finally:
        restore()
    assert controller.clicks == []
    assert dumped == ["chip_filter_entry_not_found.png"]


def test_open_panel_fails_closed_when_title_never_appears():
    """认到「筛选」也点了，但始终认不到「筛选范围」：返回 False、留取证帧。"""
    context, controller = _fake_context()
    dumped = []
    restore = _patch_panel_for_entry_test(
        [False, False, False, False, False], dumped, ocr_items=[("筛选", [533, 35, 48, 25])]
    )
    try:
        assert chip_build_select._open_panel(context) is False
    finally:
        restore()
    assert controller.clicks == [(557, 47)] * 4
    assert dumped == ["chip_filter_entry_not_found.png"]


def test_click_point_fails_closed_when_state_unreadable():
    """拿不到选中态时返回 False 并留帧，不许把「点了」当「生效」。"""
    context, controller = _fake_context()
    dumped = []
    saved = (
        chip_build_select._stable_state,
        chip_build_select._shot,
        chip_build_select._dump_frame,
        chip_build_select.time.sleep,
    )
    chip_build_select._stable_state = lambda _context, _box, tries=8, interval=0.4: None
    chip_build_select._shot = lambda _context: object()
    chip_build_select._dump_frame = lambda _image, name: dumped.append(name)
    chip_build_select.time.sleep = lambda _seconds: None
    try:
        assert chip_build_select._click_point(context, (471, 206), "芯片品质 R1") is False
    finally:
        (
            chip_build_select._stable_state,
            chip_build_select._shot,
            chip_build_select._dump_frame,
            chip_build_select.time.sleep,
        ) = saved
    assert controller.clicks == [(471, 206)]
    assert dumped == ["chip_filter_state_unreadable.png"]


def test_ensure_panel_uses_warehouse_entry_when_closed():
    """面板没开时 _ensure_panel 走仓库页入口；已开则不再点。"""
    context, _controller = _fake_context()
    calls = []
    saved_open = chip_build_select._open_panel
    saved_panel = chip_build_select._panel_open
    chip_build_select._panel_open = lambda _context: False
    chip_build_select._open_panel = lambda _context: calls.append("open") or True
    try:
        assert chip_build_select._ensure_panel(context) is True
        assert calls == ["open"]
        chip_build_select._panel_open = lambda _context: True
        chip_build_select._open_panel = lambda _context: calls.append("open-again") or True
        assert chip_build_select._ensure_panel(context) is True
        assert calls == ["open"]
    finally:
        chip_build_select._open_panel = saved_open
        chip_build_select._panel_open = saved_panel


def test_chip_build_select_empty_targets_overrides_next_to_task_end():
    """targets=[] 时通过 override_next 直跳任务结束，不依赖 pipeline 静态双出口。"""
    overrides = []

    class _Ctx:
        def override_next(self, node_name, next_list):
            overrides.append((node_name, list(next_list)))

    argv = type(
        "Argv",
        (),
        {
            "node_name": "芯片_筛选选片",
            "custom_action_param": json.dumps({"targets": []}),
        },
    )()
    assert chip_build_select.ChipFilterSelectAction().run(_Ctx(), argv) is True
    assert overrides == [("芯片_筛选选片", ["任务结束"])]


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("CHIP_LOGIC_OK (%d tests)" % len(tests))
