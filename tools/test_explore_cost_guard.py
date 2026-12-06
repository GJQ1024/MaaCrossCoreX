# -*- coding: utf-8 -*-
"""每日探索付费弹窗 cost_guard 的离线回归测试。"""
import json
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent


def _pipeline():
    return json.loads((ROOT / "assets/resource/pipeline/base/每日探索.json").read_text(encoding="utf-8"))


def test_pipeline_unknown_is_deny_and_failure_saves_frame_first():
    nodes = _pipeline()
    guard = nodes["每日探索_燃料补给"]
    params = guard["action"]["param"]["custom_action_param"]
    assert params["unknown"] == "deny"
    assert params["deny_first"] is True
    target = params["on_deny"][0]
    snapshot = nodes[target]
    assert snapshot["action"] == "Custom"
    assert snapshot["custom_action"] == "ui_mask_snapshot"
    assert snapshot["custom_action_param"]["label"] == "explore_supply_cost_guard"
    fail_name = snapshot["next"][0]
    assert nodes[fail_name]["action"] == "Custom"
    assert nodes[fail_name]["custom_action"] == "task_fail"
    assert snapshot.get("on_error") == [fail_name]


def _load_action():
    import sys
    sys.path.insert(0, str(ROOT / "agent"))
    import my_action
    return my_action.CostGuardAction


def _invoke(texts, unknown="deny", deny_first=False, boxes=None, with_on_deny=False):
    Action = _load_action()
    clicks, overrides = [], []
    if boxes is None:
        boxes = [(10, 20, 30, 40)] * len(texts)
    items = [SimpleNamespace(text=text, box=box) for text, box in zip(texts, boxes)]
    controller = SimpleNamespace(
        post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())),
        post_click=lambda x, y: (clicks.append((x, y)) or SimpleNamespace(wait=lambda: None)),
    )
    context = SimpleNamespace(
        tasker=SimpleNamespace(controller=controller),
        run_recognition=lambda *a, **kw: SimpleNamespace(
            best_result=(items[0] if items else None),
            all_results=items[1:],
        ),
        override_next=lambda node, nxt: overrides.append((node, nxt)),
    )
    argv = SimpleNamespace(custom_action_param=json.dumps({
        "allow": ["取消", "关闭"], "deny": ["粲晶", "星贸凭证", "¥", "$", "购买"],
        **({"unknown": "deny"} if unknown is None else {"unknown": unknown}),
        "click_allow": True, "deny_first": deny_first,
        **({"on_deny": ["每日探索_购买弹窗留帧"]} if with_on_deny else {}),
    }), node_name="guard")
    result = Action().run(context, argv)
    return result, clicks, overrides


def test_known_cancel_or_close_passes_and_clicks():
    for text in ("取消", "关闭"):
        result, clicks, overrides = _invoke([text])
        assert result is True and clicks == [(25, 40)] and not overrides


def test_paid_currency_and_purchase_texts_are_denied():
    for text in ("粲晶", "星贸凭证", "¥", "$", "购买"):
        result, clicks, overrides = _invoke([text])
        assert result is False and not clicks and not overrides


def test_empty_or_unknown_ocr_fails_closed():
    for texts in ([], ["确定"], ["未知弹窗按钮"]):
        result, clicks, overrides = _invoke(texts)
        assert result is False and not clicks and not overrides


def test_default_unknown_fails_closed():
    result, clicks, overrides = _invoke(["未知弹窗按钮"], unknown=None)
    assert result is False and not clicks and not overrides


def test_deny_first_blocks_mixed_allow_and_paid_text_and_routes_to_snapshot():
    result, clicks, overrides = _invoke(["取消", "粲晶"], deny_first=True, with_on_deny=True)
    assert result is True and not clicks
    assert overrides == [("guard", ["每日探索_购买弹窗留帧"])]


def test_click_allow_with_missing_box_fails_closed():
    result, clicks, overrides = _invoke(["取消"], boxes=[None], with_on_deny=True)
    assert result is True and not clicks
    assert overrides == [("guard", ["每日探索_购买弹窗留帧"])]


def test_deny_first_false_preserves_allow_priority():
    result, clicks, overrides = _invoke(["取消", "粲晶"], deny_first=False)
    assert result is True and clicks == [(25, 40)] and not overrides


def test_zero_sized_allow_box_does_not_pass():
    result, clicks, overrides = _invoke(["关闭"], boxes=[(10, 20, 0, 40)], with_on_deny=True)
    assert result is True and not clicks
    assert overrides == [("guard", ["每日探索_购买弹窗留帧"])]


if __name__ == "__main__":
    for test in (
        test_known_cancel_or_close_passes_and_clicks,
        test_paid_currency_and_purchase_texts_are_denied,
        test_empty_or_unknown_ocr_fails_closed,
        test_default_unknown_fails_closed,
        test_deny_first_blocks_mixed_allow_and_paid_text_and_routes_to_snapshot,
        test_click_allow_with_missing_box_fails_closed,
        test_deny_first_false_preserves_allow_priority,
        test_zero_sized_allow_box_does_not_pass,
        test_pipeline_unknown_is_deny_and_failure_saves_frame_first,
    ):
        test()
    print("EXPLORE_COST_GUARD_OK (9 tests)")
