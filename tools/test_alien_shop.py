# -*- coding: utf-8 -*-
"""异星灰域购买：解析层 + 分派动作 + pipeline/界面接线（P-191 根治后）。

2026-11-24 P-191 之前，分派是 pipeline 里 13 件商品 x 3 个识别节点 + 2 个横滑节点
（43 项 next）：一轮 26 次整屏 OCR、实机 66 s，全部买不起时还要空滑 5 次（约 5 分钟）
才收工。现在这些判定搬进 agent/alien_shop_dispatch.py 一个自定义动作，本文件测的是
搬完之后的真实行为：

  * _find_card / _row_state / scan_round 的解析（同名两档、前导零价格、售罄不串列）；
  * 分派动作：先左后右各 2 次滑屏预算、售罄落周标记、单价 > 代币才暂缓、
    代币读不到就一件都不点；
  * pipeline 里不再有每商品三节点 / 左右滑节点，且不存在悬空引用；
  * interface 的 13 个 case 不再需要 pipeline_override。

跑红方式：MCC_AGENT_DIR 指向改造前的 agent 目录（git show HEAD:agent/...）时，
本文件的 _find_card / scan_round / 分派用例会因为旧实现没有这些入口而失败。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(os.environ.get("MCC_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

import alien_shop  # noqa: E402
import alien_shop_dispatch  # noqa: E402
import alien_shop_marker  # noqa: E402


PIPELINE_PATH = ROOT / "assets" / "resource" / "pipeline" / "base" / "异星灰域购买.json"
INTERFACE_PATH = ROOT / "assets" / "interface.json"


def item(text, box):
    return SimpleNamespace(text=text, box=box)


def argv(task_id=1, box=(100, 100, 80, 30), param="{}"):
    return SimpleNamespace(
        task_detail=SimpleNamespace(task_id=task_id),
        box=box,
        custom_action_param=param,
        custom_recognition_param=param,
        roi=(0, 0, 1280, 720),
        image=object(),
    )


def fake_context(clicks=None, swipes=None):
    """假 context：只提供 post_click / post_swipe，都返回值带 wait() 的句柄。"""
    clicks = clicks if clicks is not None else []
    swipes = swipes if swipes is not None else []
    controller = SimpleNamespace(
        post_click=lambda x, y: SimpleNamespace(wait=lambda: clicks.append((x, y))),
        post_swipe=lambda x1, y1, x2, y2, duration=500: SimpleNamespace(
            wait=lambda: swipes.append((x1, y1, x2, y2))),
    )
    return SimpleNamespace(tasker=SimpleNamespace(controller=controller))


def reset_dispatch_state():
    alien_shop_dispatch._SWIPE_STATE.clear()
    alien_shop_dispatch._OUTCOME.clear()
    alien_shop._DEFERRED_BY_TASK.clear()
    alien_shop_marker._PENDING_PURCHASES.clear()


def test_leading_zero_price_normalization():
    assert alien_shop._digits("010") == "10"
    assert alien_shop._digits("0300") == "300"
    assert alien_shop._digits("剩余|20") == "20"


def test_duplicate_data_protocol_binds_to_price_10_card():
    results = [
        item("数据协议", (100, 300, 80, 25)),
        item("030", (105, 340, 60, 25)),
        item("数据协议", (400, 300, 80, 25)),
        item("010", (405, 340, 60, 25)),
        item("剩余|20", (405, 270, 70, 20)),
    ]
    box, remain, price = alien_shop._find_card(results, "数据协议", "10")
    assert box == (400.0, 300.0, 80.0, 25.0)
    assert remain == 20 and price == 10


def test_neighbor_column_soldout_does_not_taint_current_item():
    results = [
        item("进化之息", (100, 300, 80, 25)),
        item("040", (105, 340, 60, 25)),
        item("售罄", (325, 340, 60, 25)),
    ]
    state, box = alien_shop._row_state(results, "进化之息", "40")
    assert state is False and box == (100.0, 300.0, 80.0, 25.0)


def test_soldout_marker_misread_as_xin_still_counts():
    """实机帧 OCR 把「售罄」认成「售馨」：必须仍判售罄，否则分派会空转到硬上限。"""
    results = [
        item("进化之息", (888, 537, 76, 23)),
        item("售馨", (903, 576, 48, 21)),
    ]
    assert alien_shop._is_soldout_text("售馨") is True
    assert alien_shop._is_soldout_text("已售馨") is True
    assert alien_shop._is_soldout_text("售罄") is True
    assert alien_shop._is_soldout_text("购买") is False
    state, box = alien_shop._row_state(results, "进化之息", "40")
    assert state is True, "「售馨」是「售罄」的 OCR 误读，不能当状态不明"
    assert box == (888.0, 537.0, 76.0, 23.0)
    scan = alien_shop_dispatch.scan_round(results, ["进化之息"])
    assert scan["buyable"] == []
    assert scan["soldout"] == [("进化之息", None)]
    assert scan["missing"] == []


def test_scan_round_reports_soldout_without_fabricating_a_box():
    """售罄只记 (商品, 档位)：没有名字框就别造框，避免上层盲点左上角。"""
    results = [item("进化之息", (100, 300, 80, 25)), item("售罄", (105, 340, 60, 25))]
    scan = alien_shop_dispatch.scan_round(results, ["进化之息"])
    assert scan["buyable"] == []
    assert scan["soldout"] == [("进化之息", None)]
    assert scan["missing"] == []


def test_scan_round_returns_name_anchor_box_and_remain():
    results = [
        item("进化之息", (100, 300, 80, 25)),
        item("040", (105, 340, 60, 25)),
        item("剩余|3", (105, 270, 70, 20)),
    ]
    scan = alien_shop_dispatch.scan_round(results, ["进化之息"])
    assert len(scan["buyable"]) == 1
    row = scan["buyable"][0]
    assert row["item"] == "进化之息" and row["tier"] is None
    assert row["price"] == 40 and row["remain"] == 3
    assert tuple(row["box"]) == (100.0, 300.0, 80.0, 25.0)


def test_scan_round_treats_remain_zero_as_soldout():
    results = [
        item("进化之息", (100, 300, 80, 25)),
        item("040", (105, 340, 60, 25)),
        item("剩余|0", (105, 270, 70, 20)),
    ]
    scan = alien_shop_dispatch.scan_round(results, ["进化之息"])
    assert scan["buyable"] == [] and scan["soldout"] == [("进化之息", None)]


def test_dispatch_ocr_uses_widened_product_roi():
    reset_dispatch_state()
    rois = []

    def fake_ocr(context, arg, roi):
        rois.append(list(roi))
        return []

    with (
        patch.object(alien_shop_marker, "actionable_missing", return_value=["进化之息"]),
        patch.object(alien_shop, "_ocr", side_effect=fake_ocr),
        patch.object(alien_shop_dispatch, "pick_direction", return_value=None),
    ):
        assert alien_shop_dispatch.AlienShopDispatch().run(fake_context(), argv(task_id=11)) is True
    assert alien_shop_dispatch._OUTCOME[11] == "done"
    assert rois and rois[0] == list(alien_shop.DEFAULT_ROI)
    # P-191：旧 ROI 右边界 1110 会把第 5 列整列切掉
    x, y, w, h = alien_shop.DEFAULT_ROI
    assert x + w >= 1250


def test_dispatch_marks_soldout_item_and_stops():
    reset_dispatch_state()
    results = [item("进化之息", (100, 300, 80, 25)), item("售罄", (105, 340, 60, 25))]
    with (
        patch.object(alien_shop_marker, "actionable_missing", return_value=["进化之息"]),
        patch.object(alien_shop, "_ocr", return_value=results),
        patch.object(alien_shop_marker, "mark_item", return_value=True) as marked,
        patch.object(alien_shop_dispatch, "pick_direction", return_value=None),
    ):
        assert alien_shop_dispatch.AlienShopDispatch().run(fake_context(), argv(task_id=12)) is True
    marked.assert_called_once_with("进化之息", None)
    assert alien_shop_dispatch._OUTCOME[12] == "done"


def test_dispatch_swipes_left_once_then_right_once_when_screen_never_changes():
    """滑了但画面没变 = 该方向到底：只滑一次就换方向，换完仍没变就收工。"""
    reset_dispatch_state()
    swipes = []
    with (
        patch.object(alien_shop_marker, "actionable_missing", return_value=["进化之息"]),
        patch.object(alien_shop, "_ocr", return_value=[]),
        patch.object(alien_shop, "read_tokens", return_value=1000),
        patch.object(alien_shop_dispatch.time, "sleep", return_value=None),
    ):
        assert alien_shop_dispatch.AlienShopDispatch().run(
            fake_context(swipes=swipes), argv(task_id=13)) is True
    assert swipes == [(1070, 290, 220, 290), (220, 290, 1070, 290)]
    assert alien_shop_dispatch._OUTCOME[13] == "done"


def test_dispatch_swipe_budget_is_two_per_direction():
    """画面确实在变（每次翻页都有新内容）时才允许把每方向 2 次的预算用完。"""
    reset_dispatch_state()
    swipes = []
    rounds = {"n": 0}

    def fake_ocr(context, arg, roi):
        rounds["n"] += 1
        return [item("翻页内容%d" % rounds["n"], (100, 300, 80, 25))]

    with (
        patch.object(alien_shop_marker, "actionable_missing", return_value=["进化之息"]),
        patch.object(alien_shop, "_ocr", side_effect=fake_ocr),
        patch.object(alien_shop, "read_tokens", return_value=1000),
        patch.object(alien_shop_dispatch.time, "sleep", return_value=None),
    ):
        assert alien_shop_dispatch.AlienShopDispatch().run(
            fake_context(swipes=swipes), argv(task_id=17)) is True
    assert swipes == [
        (1070, 290, 220, 290), (1070, 290, 220, 290),
        (220, 290, 1070, 290), (220, 290, 1070, 290),
    ]
    assert alien_shop_dispatch._OUTCOME[17] == "done"


def test_dispatch_buys_first_affordable_then_defers_the_rest():
    reset_dispatch_state()
    results = [
        item("构建蓝图", (100, 300, 80, 25)),
        item("150", (105, 340, 60, 25)),
        item("进化之息", (400, 300, 80, 25)),
        item("040", (405, 340, 60, 25)),
    ]
    clicks = []
    with (
        patch.object(alien_shop_marker, "actionable_missing", return_value=["构建蓝图", "进化之息"]),
        patch.object(alien_shop, "_ocr", return_value=results),
        patch.object(alien_shop, "read_tokens", return_value=100),
        patch.object(alien_shop_marker, "remember_pending_purchase") as pending,
        patch.object(alien_shop_dispatch.time, "sleep", return_value=None),
    ):
        assert alien_shop_dispatch.AlienShopDispatch().run(
            fake_context(clicks=clicks), argv(task_id=14)) is True
    # 单价 150 > 100 的先暂缓，接着买第一件买得起的（进化之息 40）
    assert clicks == [(440, 312)]
    pending.assert_called_once_with(14, "进化之息", None)
    assert alien_shop.deferred_items(14) == {"构建蓝图"}
    assert alien_shop_dispatch._OUTCOME[14] == "clicked"


def test_dispatch_never_clicks_when_tokens_unreadable():
    reset_dispatch_state()
    results = [
        item("进化之息", (400, 300, 80, 25)),
        item("040", (405, 340, 60, 25)),
    ]
    clicks = []
    with (
        patch.object(alien_shop_marker, "actionable_missing", return_value=["进化之息"]),
        patch.object(alien_shop, "_ocr", return_value=results),
        patch.object(alien_shop, "read_tokens", return_value=None),
    ):
        assert alien_shop_dispatch.AlienShopDispatch().run(
            fake_context(clicks=clicks), argv(task_id=15)) is True
    assert clicks == []
    assert alien_shop_dispatch._OUTCOME[15] == "error"
    # 出错时有阳性判据可分流，正常收工时判据不命中
    assert alien_shop_dispatch.AlienShopDispatchError().analyze(None, argv(task_id=15)) is not None
    assert alien_shop_dispatch.AlienShopDispatchError().analyze(None, argv(task_id=16)) is None


def test_action_argv_without_image_falls_back_to_screencap():
    """自定义动作的 argv 没有 image：必须自己截图，否则实机每轮 AttributeError。"""
    ctx = _ImageCtx("SCREENCAP")
    alien_shop._ocr(ctx, SimpleNamespace(task_detail=SimpleNamespace(task_id=9)),
                    alien_shop.DEFAULT_ROI)
    assert ctx.got == ["SCREENCAP"], "动作里必须自己截图再 OCR"


def test_recognition_argv_with_image_reuses_it():
    ctx = _ImageCtx("SCREENCAP")
    alien_shop._ocr(ctx, SimpleNamespace(image="GIVEN"), alien_shop.DEFAULT_ROI)
    assert ctx.got == ["GIVEN"], "识别已经带了画面就不该再截一次"


class _ImageCtx:
    def __init__(self, image):
        self.got = []
        self.tasker = SimpleNamespace(controller=SimpleNamespace(
            post_screencap=lambda: SimpleNamespace(
                wait=lambda: SimpleNamespace(get=lambda: image))))

    def run_recognition(self, name, image, pipeline_override=None):
        self.got.append(image)
        return SimpleNamespace(hit=False, all_results=[])


def _write_instance(path, selected, resource="官服", serial="127.0.0.1:<port>"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "Resource": resource,
        "AdbDevice": {"AdbSerial": serial},
        "TaskItems": [{
            "entry": "异星灰域购买",
            "default_check": True,
            "option": [{"name": "异星灰域_购买物品选择", "selected_cases": selected}],
        }],
    }, ensure_ascii=False), encoding="utf-8")


def test_marker_isolated_by_active_instance_resource_and_device():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        _write_instance(root / "config" / "instances" / "a.json", ["传说星尘券"])
        _write_instance(root / "config" / "instances" / "b.json", ["数据协议（10）"], serial="127.0.0.1:16418")
        with (
            patch.object(alien_shop_marker, "_ROOT", root),
            patch.object(alien_shop_marker, "LOG_FILE", root / "logs" / "alien.log"),
            patch.dict(os.environ, {"MFA_INSTANCE_ID": "a"}, clear=True),
        ):
            assert alien_shop_marker.selected_items() == ["传说星尘券"]
            path_a = alien_shop_marker.marker_file()
        with (
            patch.object(alien_shop_marker, "_ROOT", root),
            patch.object(alien_shop_marker, "LOG_FILE", root / "logs" / "alien.log"),
            patch.dict(os.environ, {"MFA_INSTANCE_ID": "b"}, clear=True),
        ):
            assert alien_shop_marker.selected_items() == ["数据协议（10）"]
            path_b = alien_shop_marker.marker_file()
        assert path_a != path_b


def test_week_rollover_clears_scoped_marker():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        cfg = root / "config" / "instances" / "default.json"
        _write_instance(cfg, ["传说星尘券"])
        with (
            patch.object(alien_shop_marker, "_ROOT", root),
            patch.object(alien_shop_marker, "LOG_FILE", root / "logs" / "alien.log"),
            patch.object(alien_shop_marker, "current_week", return_value="2026-W39"),
            patch.dict(os.environ, {"MAA_INSTANCE_CONFIG": str(cfg)}, clear=True),
        ):
            assert alien_shop_marker.save_marker({"week": "2026-W38", "done": ["传说星尘券"]})
            assert alien_shop_marker.AlienShopWeekDone().analyze(None, argv()) is None
            marker = alien_shop_marker.load_marker()
            assert marker["week"] == "2026-W39" and marker["done"] == []


def test_week_done_uses_only_current_selected_items():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        cfg = root / "config" / "instances" / "default.json"
        _write_instance(cfg, ["数据协议（10）"])
        with (
            patch.object(alien_shop_marker, "_ROOT", root),
            patch.object(alien_shop_marker, "LOG_FILE", root / "logs" / "alien.log"),
            patch.object(alien_shop_marker, "current_week", return_value="2026-W39"),
            patch.dict(os.environ, {"MAA_INSTANCE_CONFIG": str(cfg)}, clear=True),
        ):
            assert alien_shop_marker.save_marker({
                "week": "2026-W39", "done": ["数据协议@10"]
            })
            result = alien_shop_marker.AlienShopWeekDone().analyze(None, argv())
            assert result is not None and result.detail["items"] == ["数据协议（10）"]


def test_week_boundary_uses_monday_0300():
    """周一 03:00 为周界：02:59 仍算上周（2026-W48），03:00 起算本周（2026-W49）。"""
    before = datetime(2026, 11, 30, 2, 59)
    at_boundary = datetime(2026, 11, 30, 3, 0)
    assert alien_shop_marker.current_week(before) == "2026-W48"
    assert alien_shop_marker.this_monday(before) == date(2026, 11, 23)
    assert alien_shop_marker.current_week(at_boundary) == "2026-W49"
    assert alien_shop_marker.this_monday(at_boundary) == date(2026, 11, 30)


def test_purchase_confirmation_closes_popup_without_premature_mark():
    # 2026-12-06：部分购买不应提前标记本周完成，改由下一轮货架售罄判定落标记
    alien_shop_marker._PENDING_PURCHASES.clear()
    alien_shop_marker.remember_pending_purchase(91, "进化之息")
    clicks = []
    controller = SimpleNamespace(post_click=lambda x, y: SimpleNamespace(wait=lambda: clicks.append((x, y))))
    context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
    with patch.object(alien_shop_marker, "mark_item", return_value=True) as mocked:
        assert alien_shop_marker.AlienShopConfirmPurchase().run(context, argv(task_id=91)) is True
    mocked.assert_not_called()
    assert clicks == [(140, 115)]
    assert 91 not in alien_shop_marker._PENDING_PURCHASES


def test_partial_purchase_then_soldout_marks_only_on_soldout():
    """部分购买弹窗确认不落周标记；下一轮重扫货架见到「售罄」才落标记。"""
    reset_dispatch_state()
    alien_shop_marker._PENDING_PURCHASES.clear()
    alien_shop_marker.remember_pending_purchase(92, "进化之息")
    clicks = []
    controller = SimpleNamespace(post_click=lambda x, y: SimpleNamespace(wait=lambda: clicks.append((x, y))))
    confirm_ctx = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
    soldout_results = [item("进化之息", (100, 300, 80, 25)), item("售罄", (105, 340, 60, 25))]
    with (
        patch.object(alien_shop_marker, "mark_item", return_value=True) as marked,
        patch.object(alien_shop_marker, "actionable_missing", return_value=["进化之息"]),
        patch.object(alien_shop, "_ocr", return_value=soldout_results),
        patch.object(alien_shop_dispatch, "pick_direction", return_value=None),
    ):
        assert alien_shop_marker.AlienShopConfirmPurchase().run(confirm_ctx, argv(task_id=92)) is True
        assert marked.call_count == 0
        assert clicks == [(140, 115)]
        assert 92 not in alien_shop_marker._PENDING_PURCHASES

        assert alien_shop_dispatch.AlienShopDispatch().run(fake_context(), argv(task_id=92)) is True
        marked.assert_called_once_with("进化之息", None)
    assert alien_shop_dispatch._OUTCOME[92] == "done"


def test_state_markers_never_return_zero_box():
    """状态标记类识别不能回 (0,0,0,0)：MaaFW 会把它当有效框，误接 Click 就点左上角。"""
    reset_dispatch_state()
    with (
        patch.object(alien_shop_marker, "load_marker", return_value={"week": "2026-W39", "done": ["数据协议@10"]}),
        patch.object(alien_shop_marker, "current_week", return_value="2026-W39"),
        patch.object(alien_shop_marker, "selected_items", return_value=["数据协议（10）"]),
        patch.object(alien_shop_dispatch, "_OUTCOME", {202: "error"}),
    ):
        results = [
            alien_shop_marker.AlienShopWeekDone().analyze(None, argv(task_id=201)),
            alien_shop_dispatch.AlienShopDispatchError().analyze(None, argv(task_id=202)),
        ]
    for result in results:
        assert result is not None
        x, y, w, h = result.box
        assert (x, y) != (0, 0) and w > 0 and h > 0


def _load_pipeline():
    return json.loads(PIPELINE_PATH.read_text(encoding="utf-8-sig"))


def _param(node, field):
    """兼容 MaaFW 的两种写法：字符串简写与 {type,param} 嵌套。"""
    value = node.get(field)
    if isinstance(value, dict):
        return value.get("param") or {}
    return node


def _kind(node, field):
    value = node.get(field)
    if isinstance(value, dict):
        return value.get("type")
    return value


def test_dispatch_done_is_a_success_so_the_parent_chain_is_not_failed():
    """收工必须返回 True：返回 False 会被 MAAFW 记成节点 Failed 并沿父链传播。

    实机 2026-11-24 22:22 就是这样：破碎程式x50 买到了、周标记也写了，
    但整轮 task_succeeded=false（父节点 异星灰域_商店统计 被连带判失败）。
    """
    reset_dispatch_state()
    with patch.object(alien_shop_marker, "actionable_missing", return_value=[]):
        assert alien_shop_dispatch.AlienShopDispatch().run(
            fake_context(), argv(task_id=21)) is True
    assert alien_shop_dispatch._OUTCOME[21] == "done"


def test_dispatch_state_recognition_routes_only_the_recorded_outcome():
    reset_dispatch_state()
    alien_shop_dispatch._OUTCOME[22] = "clicked"
    alien_shop_dispatch._OUTCOME[23] = "done"

    def hit(expected, task_id):
        return alien_shop_dispatch.AlienShopDispatchState().analyze(
            None, argv(task_id=task_id, param=json.dumps({"expected": expected})))

    assert hit("clicked", 22) is not None
    assert hit("done", 22) is None
    assert hit("", 22) is None            # 没写 expected 不算命中（不许盲命中）
    assert hit("done", 23) is not None
    assert hit("clicked", 23) is None
    assert hit("done", 24) is None        # 没有记录的任务不命中
    result = hit("clicked", 22)
    x, y, w, h = result.box
    assert (x, y) != (0, 0) and w > 0 and h > 0


def test_dispatch_does_not_swipe_for_items_it_cannot_afford():
    """待买项单价 > 代币时不再为它翻页（旧行为滑满 2+2 次、约 10 s 空转）。"""
    reset_dispatch_state()
    swipes = []
    with (
        patch.object(alien_shop_marker, "actionable_missing", return_value=["构建蓝图"]),
        patch.object(alien_shop, "_ocr", return_value=[]),
        patch.object(alien_shop, "read_tokens", return_value=100),
        patch.object(alien_shop_dispatch.time, "sleep", return_value=None),
    ):
        assert alien_shop_dispatch.AlienShopDispatch().run(
            fake_context(swipes=swipes), argv(task_id=24)) is True
    assert swipes == []
    assert alien_shop.deferred_items(24) == {"构建蓝图"}
    assert alien_shop_dispatch._OUTCOME[24] == "done"


def test_pipeline_wiring_for_dispatch():
    pipeline = _load_pipeline()
    for prefix in ("异星灰域_售罄跳过_", "异星灰域_购买_", "异星灰域_买不起_", "异星灰域_标记完成_"):
        leftovers = [name for name in pipeline if name.startswith(prefix)]
        assert leftovers == [], leftovers
    assert "异星灰域_左滑看更多" not in pipeline
    assert "异星灰域_右滑回上页" not in pipeline

    dispatch = pipeline["异星灰域_购买分派"]
    assert _kind(dispatch, "action") == "Custom"
    assert _param(dispatch, "action")["custom_action"] == "alien_shop_dispatch"
    assert dispatch["next"] == ["异星灰域_分派结果闸"]
    gate = pipeline["异星灰域_分派结果闸"]
    assert _kind(gate, "recognition") == "Or"
    assert gate["any_of"] == [
        "异星灰域_分派已点击",
        "异星灰域_分派完成",
        "异星灰域_分派出错",
    ]
    assert gate["next"] == [
        "异星灰域_分派已点击",
        "异星灰域_分派完成",
        "异星灰域_分派出错",
    ]
    assert dispatch["on_error"] == ["异星灰域_分派出错"]
    assert isinstance(dispatch.get("max_hit"), int) and dispatch["max_hit"] >= 4

    # 动作恒返回 True，本轮做到哪一步由 _OUTCOME 记、由两个阳性判据节点分流
    clicked = pipeline["异星灰域_分派已点击"]
    assert _kind(clicked, "recognition") == "Custom"
    clicked_param = _param(clicked, "recognition")
    assert clicked_param["custom_recognition"] == "alien_shop_dispatch_state"
    assert clicked_param["custom_recognition_param"] == {"expected": "clicked"}
    assert clicked["next"] == ["异星灰域_数量最大", "异星灰域_点购买"]

    done = pipeline["异星灰域_分派完成"]
    done_param = _param(done, "recognition")
    assert done_param["custom_recognition"] == "alien_shop_dispatch_state"
    assert done_param["custom_recognition_param"] == {"expected": "done"}
    assert done["next"] == ["异星灰域_本周已完成", "异星灰域购买_完成"]

    error_node = pipeline["异星灰域_分派出错"]
    assert _kind(error_node, "recognition") == "Custom"
    assert _param(error_node, "recognition")["custom_recognition"] == "alien_shop_dispatch_error"
    assert error_node["next"] == ["异星灰域_购买失败"]
    assert error_node["on_error"] == ["异星灰域购买_完成"]

    fail_node = pipeline["异星灰域_购买失败"]
    fail_action = _param(fail_node, "action")
    assert fail_action["custom_action"] == "task_fail"
    reason = fail_action["custom_action_param"]["reason"]
    assert "异星灰域" in reason and "失败" in reason
    assert fail_action["custom_action_param"]["cleanup_entry"] == "通用_回主界面并结束"

    # 点购买链路保留：点卡之后的 最大/购买/获得物品 是原有链路，不许被这次改造删掉
    assert pipeline["异星灰域_数量最大"]["next"] == ["异星灰域_点购买"]
    assert pipeline["异星灰域_数量最大"]["on_error"] == ["异星灰域_点购买"]
    assert pipeline["异星灰域_点购买"]["next"][0] == "异星灰域_购买成功确认"
    confirm = pipeline["异星灰域_购买成功确认"]
    assert _param(confirm, "action")["custom_action"] == "alien_shop_confirm_purchase"
    assert _param(confirm, "recognition")["expected"] == ["获得物品"]


def test_pipeline_roi_covers_fifth_column_and_short_timeouts():
    pipeline = _load_pipeline()
    for name in ("异星灰域_页面就绪", "异星灰域_商店统计"):
        roi = _param(pipeline[name], "recognition")["roi"]
        assert roi[0] + roi[2] >= 1250, (name, roi)
    # 点卡之后的两个 OCR 一旦空白按默认 20 s 等，滑屏回来一次要空等 40 s
    assert pipeline["异星灰域_数量最大"]["timeout"] <= 5000
    assert pipeline["异星灰域_点购买"]["timeout"] <= 5000


def test_pipeline_has_no_dangling_node_reference():
    """本文件所有 next / on_error 目标都要能在 pipeline 全集的节点名里找到。"""
    known = set()
    for path in (ROOT / "assets" / "resource" / "pipeline").rglob("*.json"):
        try:
            known.update(json.loads(path.read_text(encoding="utf-8-sig")))
        except Exception:
            continue
    pipeline = _load_pipeline()
    for name, node in pipeline.items():
        for field in ("next", "on_error"):
            for target in node.get(field) or []:
                target = target.replace("[JumpBack]", "")
                assert target in known, "%s.%s -> 悬空节点 %s" % (name, field, target)


def test_interface_cases_need_no_pipeline_override():
    interface = json.loads(INTERFACE_PATH.read_text(encoding="utf-8-sig"))
    option = interface["option"]["异星灰域_购买物品选择"]
    assert [case["name"] for case in option["cases"]] == list(alien_shop_marker.ALL_ITEMS)
    for case in option["cases"]:
        assert "pipeline_override" not in case, case
    assert option["default_case"] == ["传说星尘券", "构建蓝图", "数据协议（10）"]


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("ALIEN_SHOP_OK (%d tests)" % len(tests))
