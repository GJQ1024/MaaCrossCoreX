# -*- coding: utf-8 -*-
"""Chip crafting fee gate regression tests."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
PIPELINE = ROOT / "assets/resource/pipeline/base/芯片制造.json"

def _invoke(texts):
    sys.path.insert(0, str(ROOT / "agent"))
    from my_action import CostGuardAction
    overrides = []
    items = [SimpleNamespace(text=text, box=None) for text in texts]
    context = SimpleNamespace(
        tasker=SimpleNamespace(controller=SimpleNamespace(post_screencap=lambda: SimpleNamespace(wait=lambda: SimpleNamespace(get=lambda: object())))),
        run_recognition=lambda *a, **kw: SimpleNamespace(best_result=items[0] if items else None, all_results=items[1:]),
        override_next=lambda node, nxt: overrides.append((node, nxt)),
    )
    params = {"roi": [340, 300, 600, 300], "deny": ["粲晶", "星贸凭证", "¥", "$"], "unknown": "allow", "on_deny": ["任务结束"]}
    argv = SimpleNamespace(custom_action_param=json.dumps(params), node_name="芯片_费用闸")
    return CostGuardAction().run(context, argv), overrides

def test_occupancy_ratios_do_not_deny():
    for text in ("挖掘矿场 口 挖掘矿场 $5/5", "挖掘矿场 $3/3"):
        result, overrides = _invoke([text])
        assert result is True and overrides == [], (text, result, overrides)

def test_paid_currency_and_names_route_to_deny():
    for text in ("$6", "$ 12.99", "¥30", "粲晶", "星贸凭证"):
        result, overrides = _invoke([text])
        assert result is True and overrides == [("芯片_费用闸", ["任务结束"])], (text, result, overrides)

def test_pipeline_confirms_build_page_then_gates_before_build_click():
    nodes = json.loads(PIPELINE.read_text(encoding="utf-8"))
    assert nodes["芯片构建"]["next"] == ["芯片_确认研发中心"]
    confirm = nodes["芯片_确认研发中心"]
    assert confirm["action"] == "DoNothing"
    assert confirm["recognition"]["type"] == "TemplateMatch"
    assert confirm["recognition"]["param"] == nodes["点击建造按钮"]["recognition"]["param"]
    assert confirm["next"] == ["芯片_费用闸"]
    assert confirm["on_error"] == ["芯片_错误收尾_失败"]
    assert nodes["芯片_费用闸"]["next"] == ["点击建造按钮"]
    assert nodes["芯片_费用闸"]["on_error"] == ["芯片_错误收尾_失败"]
    assert nodes["芯片构建"]["on_error"] == ["任务结束"]

if __name__ == "__main__":
    for test in (test_occupancy_ratios_do_not_deny, test_paid_currency_and_names_route_to_deny, test_pipeline_confirms_build_page_then_gates_before_build_click):
        test()
    print("CHIP_CRAFT_COST_GUARD_OK (3 tests)")
