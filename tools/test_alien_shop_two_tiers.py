# -*- coding: utf-8 -*-
"""P-169 异星灰域「数据协议」两档（单价 10 / 单价 30）回归测试。

2026-11-24 取证帧（用户 m02407）：同屏两行都叫「数据协议」、都是「剩余20」，
唯一的区别是价格 =10 与 =30。所以：

  * 档位只由 case 名（数据协议（10）/（30））给出，缺档位 / 非 {10,30} 一律
    返回 None，调用方 fail-closed（绝不按 10 档猜）；
  * 扫一轮时两档各自绑自己那个价位的卡，不能都绑到同一张；
  * 本周完成标记按 (商品, 档位) 分键，买 10 档不能把 30 档一起标掉；
  * 旧存档（只按名字）迁移为 10 档，不能反过来把 30 档误标。

2026-11-24 P-191 之后，逐件判定搬进 agent/alien_shop_dispatch.py 的 scan_round，
pipeline 里不再有每档三个节点，interface 的 case 也不再需要 pipeline_override。

跑红方式：MCC_AGENT_DIR 指向改动前的 agent 目录（git show HEAD:agent/...），
本文件的价格表 / scan_round 用例会在旧实现上失败。
"""
from __future__ import annotations

import json
import os
import sys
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

assert Path(alien_shop.__file__).resolve().parent == AGENT_DIR.resolve()
assert Path(alien_shop_dispatch.__file__).resolve().parent == AGENT_DIR.resolve()

ASSETS_DIR = Path(os.environ.get("MCC_ASSETS_DIR") or (ROOT / "assets"))
PIPELINE_PATH = ASSETS_DIR / "resource" / "pipeline" / "base" / "异星灰域购买.json"
INTERFACE_PATH = ASSETS_DIR / "interface.json"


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


def cards_two_tiers():
    """左右两列同名商品：左=单价 10，右=单价 30。"""
    return [
        item("数据协议", (100, 300, 80, 25)),
        item("010", (105, 340, 60, 25)),
        item("剩余|20", (105, 270, 70, 20)),
        item("数据协议", (400, 300, 80, 25)),
        item("030", (405, 340, 60, 25)),
        item("剩余|20", (405, 270, 70, 20)),
    ]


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


def test_price_table_is_explicit_for_every_non_tiered_item():
    """每件商品都要有明确单价：价目表漏一件就等于那件永远不买（静默）。"""
    for name in alien_shop_marker.ALL_ITEMS:
        if name in alien_shop_marker.CASE_TIERS:
            assert alien_shop.price_of(name) is None, name
            continue
        assert isinstance(alien_shop.price_of(name), int), name


def test_missing_or_illegal_tier_is_fail_closed():
    assert alien_shop.price_of("数据协议") is None
    assert alien_shop.price_of("数据协议", 10) == 10
    assert alien_shop.price_of("数据协议", 30) == 30
    assert alien_shop.price_of("数据协议", 20) is None      # 非法档位不许落回任何一档
    assert alien_shop.price_of("数据协议", "abc") is None
    assert alien_shop.price_of("进化之息", 10) is None      # 非分档商品不许带档位
    assert alien_shop_dispatch.price_of_case("数据协议（10）") == 10
    assert alien_shop_dispatch.price_of_case("数据协议（30）") == 30
    assert alien_shop_dispatch.price_of_case("进化之息") == 40


def test_unknown_tier_case_is_skipped_not_guessed():
    """case 名带一个不存在的档位：不许猜成 10 档去点卡，只能跳过。"""
    scan = alien_shop_dispatch.scan_round(cards_two_tiers(), ["数据协议（20）"])
    assert scan["buyable"] == []
    assert scan["unknown_price"] == ["数据协议（20）"]
    assert scan["missing"] == [] and scan["soldout"] == []


def test_price_10_binds_only_the_price_10_column():
    scan = alien_shop_dispatch.scan_round(cards_two_tiers(), ["数据协议（10）"])
    assert len(scan["buyable"]) == 1
    row = scan["buyable"][0]
    assert tuple(row["box"]) == (100.0, 300.0, 80.0, 25.0)
    assert row["price"] == 10 and row["remain"] == 20


def test_price_30_binds_only_the_price_30_column():
    scan = alien_shop_dispatch.scan_round(cards_two_tiers(), ["数据协议（30）"])
    assert len(scan["buyable"]) == 1
    row = scan["buyable"][0]
    assert tuple(row["box"]) == (400.0, 300.0, 80.0, 25.0)
    assert row["price"] == 30 and row["remain"] == 20


def test_both_tiers_selected_binds_two_distinct_cards():
    scan = alien_shop_dispatch.scan_round(
        cards_two_tiers(), ["数据协议（10）", "数据协议（30）"])
    boxes = sorted(tuple(row["box"]) for row in scan["buyable"])
    assert boxes == [(100.0, 300.0, 80.0, 25.0), (400.0, 300.0, 80.0, 25.0)]
    assert sorted(row["price"] for row in scan["buyable"]) == [10, 30]


def test_week_marker_keeps_tiers_separate():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        cfg = root / "config" / "instances" / "default.json"
        _write_instance(cfg, ["数据协议（10）", "数据协议（30）"])
        with (
            patch.object(alien_shop_marker, "_ROOT", root),
            patch.object(alien_shop_marker, "LOG_FILE", root / "logs" / "alien.log"),
            patch.object(alien_shop_marker, "current_week", return_value="2026-W39"),
            patch.dict(os.environ, {"MAA_INSTANCE_CONFIG": str(cfg)}, clear=True),
        ):
            assert alien_shop_marker.mark_item("数据协议", 10)
            assert alien_shop_marker.actionable_missing(argv()) == ["数据协议（30）"]
            assert alien_shop_marker.load_marker()["done"] == ["数据协议@10"]
            assert alien_shop_marker.AlienShopWeekDone().analyze(None, argv()) is None

            assert alien_shop_marker.mark_item("数据协议", 30)
            assert alien_shop_marker.actionable_missing(argv()) == []
            result = alien_shop_marker.AlienShopWeekDone().analyze(None, argv())
            assert result is not None
            assert result.detail["items"] == ["数据协议（10）", "数据协议（30）"]


def test_marker_requires_price_for_tiered_item():
    """分档商品缺档位：mark_item / alien_shop_mark 都必须拒绝，且不许写盘。"""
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
            assert alien_shop_marker.mark_item("数据协议") is False
            assert alien_shop_marker.load_marker().get("done") in (None, [])
            assert alien_shop_marker.AlienShopMark().run(
                None, argv(param=json.dumps({"item": "数据协议"}, ensure_ascii=False))) is False
            assert alien_shop_marker.mark_item("数据协议", 10) is True
            assert alien_shop_marker.load_marker()["done"] == ["数据协议@10"]


def test_legacy_marker_migrates_name_only_entry_to_tier_10():
    """旧存档 done=["数据协议"] 视为 10 档；不能把 30 档一起标掉。"""
    with TemporaryDirectory() as directory:
        root = Path(directory)
        cfg = root / "config" / "instances" / "default.json"
        _write_instance(cfg, ["数据协议（10）", "数据协议（30）"])
        with (
            patch.object(alien_shop_marker, "_ROOT", root),
            patch.object(alien_shop_marker, "LOG_FILE", root / "logs" / "alien.log"),
            patch.object(alien_shop_marker, "current_week", return_value="2026-W39"),
            patch.dict(os.environ, {"MAA_INSTANCE_CONFIG": str(cfg)}, clear=True),
        ):
            marker_path = alien_shop_marker.marker_file()
            marker_path.parent.mkdir(parents=True, exist_ok=True)
            marker_path.write_text(json.dumps({"week": "2026-W39", "done": ["数据协议"]},
                                              ensure_ascii=False), encoding="utf-8")
            assert alien_shop_marker.load_marker()["done"] == ["数据协议@10"]
            assert alien_shop_marker.actionable_missing(argv()) == ["数据协议（30）"]


def test_pipeline_has_no_per_item_nodes_but_keeps_dispatch():
    pipeline = json.loads(PIPELINE_PATH.read_text(encoding="utf-8-sig"))
    assert not [name for name in pipeline if "数据协议" in name]
    dispatch = pipeline["异星灰域_购买分派"]
    action = dispatch["action"]
    # 兼容两种写法：字符串简写（custom_action 与 action 同级）与 {type,param} 嵌套
    if isinstance(action, dict):
        assert action.get("type") == "Custom"
        custom = (action.get("param") or {}).get("custom_action")
    else:
        assert action == "Custom"
        custom = dispatch.get("custom_action")
    assert custom == "alien_shop_dispatch"


def test_interface_splits_data_protocol_into_two_cases_without_overrides():
    interface = json.loads(INTERFACE_PATH.read_text(encoding="utf-8-sig"))
    option = interface["option"]["异星灰域_购买物品选择"]
    names = [case["name"] for case in option["cases"]]
    assert "数据协议（10）" in names and "数据协议（30）" in names
    assert "数据协议（10）" in option["default_case"]
    assert "数据协议（30）" not in option["default_case"]
    for case in option["cases"]:
        assert "pipeline_override" not in case, case


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("ALIEN_SHOP_TWO_TIERS_OK (%d tests)" % len(tests))
