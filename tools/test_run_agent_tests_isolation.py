# -*- coding: utf-8 -*-
"""runner 的跨文件 sys.modules 隔离回归（P-161 复核时在 HEAD 上复现的既有缺陷）。

背景：多个测试文件在模块级把假 maa 塞进 sys.modules 且不还原；run_agent_tests.py
在同一进程里按文件名顺序跑完全部文件，于是前一个文件的假 maa 会漏给后面的文件，
表现为 `AttributeError: type object 'AgentServer' has no attribute 'custom_action'`
或 `ModuleNotFoundError: No module named 'maa.agent'`（test_kagawa_sweep_read /
test_order_fetch_diag / test_tutorial_account）。

这里不依赖任何真实测试文件：临时造「注入假 maa 且不还原」与「真 import maa」两个
文件，按顺序交给 runner.run_file，断言第二个文件仍拿到真 maa。把
MCC_RUNNER_TESTS_PATH 指向改前的 runner 即变红，用于证明本条测试有效。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER_PATH = Path(
    os.environ.get("MCC_RUNNER_TESTS_PATH")
    or (ROOT / "tools" / "run_agent_tests.py")
)

POLLUTER_SOURCE = '''import sys
import types

fake = types.ModuleType("maa")
sys.modules["maa"] = fake


def test_fake_maa_is_installed():
    import maa
    assert not hasattr(maa, "__path__"), "假 maa 应当没有 __path__"
'''

CONSUMER_SOURCE = '''import maa


def test_real_maa_is_a_package():
    assert hasattr(maa, "__path__"), "拿到的是上一个文件泄漏的假 maa"
'''

ENV_CONSUMER_SOURCE = '''import os


def test_environment_is_restored():
    assert os.environ.get("RUNNER_ISOLATION_SENTINEL") == "original", "上一个文件的环境变量污染了当前文件"
'''

ENV_POLLUTER_SOURCE = '''import os

os.environ.clear()
os.environ["RUNNER_ISOLATION_SENTINEL"] = "polluted"

def test_environment_can_be_cleared():
    assert os.environ["RUNNER_ISOLATION_SENTINEL"] == "polluted"
'''


def _load_runner():
    """按路径加载被测 runner，避免和正在运行的 run_agent_tests 模块混用。"""
    spec = importlib.util.spec_from_file_location(
        "runner_under_test_isolation", str(RUNNER_PATH)
    )
    if spec is None or spec.loader is None:
        raise ImportError("无法加载 runner: " + str(RUNNER_PATH))
    module = importlib.util.module_from_spec(spec)
    # dataclass 在 exec 期会从 sys.modules[cls.__module__] 取命名空间，必须先登记。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_runner_restores_maa_modules_between_files():
    runner = _load_runner()

    with tempfile.TemporaryDirectory(prefix="runner_isolation_") as tmp:
        tmp_path = Path(tmp)
        polluter = tmp_path / "test_aaa_polluter.py"
        consumer = tmp_path / "test_bbb_consumer.py"
        polluter.write_text(POLLUTER_SOURCE, encoding="utf-8")
        consumer.write_text(CONSUMER_SOURCE, encoding="utf-8")

        first = runner.run_file(polluter, "test_aaa_polluter.py")
        second = runner.run_file(consumer, "test_bbb_consumer.py")

    assert first.status == "PASS", (
        "注入假 maa 的文件本身应当通过: " + first.status + " / " + repr(first.failures)
    )
    assert second.status == "PASS", (
        "后一个文件被前一个文件的假 maa 污染了: "
        + second.status
        + " / "
        + repr([f.message for f in second.failures])
    )
    assert second.passed == 1 and second.failed == 0


def test_runner_restores_environment_between_files():
    runner = _load_runner()
    key = "RUNNER_ISOLATION_SENTINEL"
    previous = os.environ.get(key)
    os.environ[key] = "original"

    try:
        with tempfile.TemporaryDirectory(prefix="runner_env_isolation_") as tmp:
            tmp_path = Path(tmp)
            polluter = tmp_path / "test_aaa_env_polluter.py"
            consumer = tmp_path / "test_bbb_env_consumer.py"
            polluter.write_text(ENV_POLLUTER_SOURCE, encoding="utf-8")
            consumer.write_text(ENV_CONSUMER_SOURCE, encoding="utf-8")

            first = runner.run_file(polluter, "test_aaa_env_polluter.py")
            second = runner.run_file(consumer, "test_bbb_env_consumer.py")

        assert first.status == "PASS", repr([f.message for f in first.failures])
        assert second.status == "PASS", (
            "环境变量未恢复: " + repr([f.message for f in second.failures])
        )
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


MY_ACTION_IMPORT_SOURCE = '''import sys
sys.path.insert(0, r"{agent_dir}")
import my_action


def test_my_action_imported():
    assert hasattr(my_action, "__file__")
'''


def test_runner_allows_repeated_my_action_imports():
    runner = _load_runner()
    with tempfile.TemporaryDirectory(prefix="runner_action_isolation_") as tmp:
        tmp_path = Path(tmp)
        first_path = tmp_path / "test_aaa_action_import.py"
        second_path = tmp_path / "test_bbb_action_import.py"
        source = MY_ACTION_IMPORT_SOURCE.format(
            agent_dir=(ROOT / "agent").as_posix()
        )
        first_path.write_text(source, encoding="utf-8")
        second_path.write_text(source, encoding="utf-8")

        first = runner.run_file(first_path, first_path.name)
        second = runner.run_file(second_path, second_path.name)

    assert first.status == "PASS", repr([f.message for f in first.failures])
    assert second.status == "PASS", (
        "AgentServer 注册表未恢复: " + repr([f.message for f in second.failures])
    )
    assert second.passed == 1 and second.failed == 0
