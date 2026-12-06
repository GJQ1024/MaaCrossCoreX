# -*- coding: utf-8 -*-
"""芯片合成 pipeline 的静态契约：跳过节点必须存在，不能被「删掉」当成可见性修复。

P-134 的可见性靠 agent 侧 diag.notify（stdout 行首前缀），与 pipeline 无关；
有人为了让面板出现一行而删掉 ``芯片合成_跳过`` 或改状态门 on_error，会把
P-097「不靠 20s 超时兜底」打回去。这组断言把连线钉死。
"""

from pathlib import Path
import json
import importlib.util
import os
import sys

ROOT = Path(__file__).resolve().parent.parent
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "芯片合成.json"
INTERFACE = ROOT / "assets" / "interface.json"


def _nodes():
    return json.loads(PIPELINE.read_text(encoding="utf-8-sig"))


def _seq(value):
    """MaaFramework 的 next/on_error 允许字符串或列表，统一成列表比较。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return list(value)


def test_chip_synth_cli_no_longer_claims_dry_run():
    source = (ROOT / "tools" / "run_chip_synth.py").read_text(encoding="utf-8")
    doc = source.split("\"\"\"", 2)[1]
    assert "已移除干跑模式" in doc


def test_chip_synth_cli_requires_explicit_real_confirmation_before_device_init(monkeypatch=None):
    script = ROOT / "tools" / "run_chip_synth.py"
    spec = importlib.util.spec_from_file_location("run_chip_synth_under_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    old_argv = sys.argv
    old_env = os.environ.pop("LAA_CHIP_SYNTH_REAL", None)
    class UnexpectedDeviceInit:
        def __init__(self, *args, **kwargs):
            raise AssertionError("device/tasker initialization must not happen")
    module.AdbController = UnexpectedDeviceInit
    module.Tasker = UnexpectedDeviceInit
    sys.argv = [str(script), "--address", "127.0.0.1:1"]
    try:
        try:
            module.main()
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError("missing explicit real confirmation must exit")
    finally:
        sys.argv = old_argv
        if old_env is not None:
            os.environ["LAA_CHIP_SYNTH_REAL"] = old_env


def test_pipeline_skip_edges():
    nodes = _nodes()
    init = nodes["芯片合成_初始化"]
    gate = nodes["芯片合成_状态门"]
    skip = nodes["芯片合成_跳过"]
    assert _seq(init["next"]) == ["芯片合成_状态门"]
    assert _seq(init["on_error"]) == ["芯片合成_返回"]
    assert _seq(gate["next"]) == ["芯片合成_唤醒"]
    assert _seq(gate["on_error"]) == ["芯片合成_跳过"]
    assert _seq(skip["next"]) == ["芯片合成_返回"]


def test_pipeline_skip_node_is_noop_direct_hit():
    """跳过节点只做「直达 + 不动作」，一旦有人给它加识别/点击，就不再是纯分流。"""
    nodes = _nodes()
    gate = nodes["芯片合成_状态门"]
    skip = nodes["芯片合成_跳过"]
    assert gate["recognition"] == "Custom"
    assert gate["custom_recognition"] == "chip_synth_state"
    assert gate["custom_recognition_param"]["expected"] == "status:ready"
    assert skip["recognition"] == "DirectHit"
    assert skip["action"] == "DoNothing"
    assert "template" not in skip and "roi" not in skip


def test_interface_removes_synthesis_dry_run_option():
    interface = json.loads(INTERFACE.read_text(encoding="utf-8-sig"))
    task = next(item for item in interface["task"] if item.get("name") == "芯片合成")
    assert "芯片合成_执行模式" not in task.get("option", [])
    assert "芯片合成_执行模式" not in interface.get("option", {})
    assert "干跑" not in task.get("doc", "")


def test_pipeline_init_has_no_dry_run_parameter():
    init = _nodes()["芯片合成_初始化"]
    params = init["action"]["param"]["custom_action_param"]
    assert "dry_run" not in params


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("CHIP_SYNTH_PIPELINE_OK (%d tests)" % len(tests))
