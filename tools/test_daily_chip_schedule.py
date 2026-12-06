from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
INTERFACE = ROOT / "assets" / "interface.json"
DAILY_EXPLORE_PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "每日探索.json"


def test_all_chip_stages_return_to_home():
    interface = json.loads(INTERFACE.read_text(encoding="utf-8-sig"))
    cases = interface["option"]["关卡选择"]["cases"]
    chip_cases = [item for item in cases if "嵌合（" in item["name"]]
    assert len(chip_cases) == 8
    assert all(
        item["pipeline_override"]["扫荡结束"]["next"] == ["每日探索_回主界面"]
        for item in chip_cases
    )

    pipeline = json.loads(DAILY_EXPLORE_PIPELINE.read_text(encoding="utf-8-sig"))
    assert "每日探索_确认主界面读资源" in pipeline["每日探索_回主界面"]["next"]
    assert "[JumpBack]子任务_进入首页" in pipeline["每日探索_回主界面"]["next"]
    assert pipeline["每日探索_确认主界面读资源"]["next"] == ["每日探索_资源后"]
    assert pipeline["每日探索_资源后"]["next"] == ["通用_回主界面并结束"]


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print(f"DAILY_CHIP_SCHEDULE_OK ({len(tests)} tests)")
