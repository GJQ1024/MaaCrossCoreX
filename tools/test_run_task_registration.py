# -*- coding: utf-8 -*-
"""Offline guards for the MCCX smoke harness registrations.

The harness must register the same production UI recognitions/actions it
executes in-agent.  This test never imports maa, never touches ADB, and never
creates a Tasker; device-facing modules are replaced with inert stubs.
"""

from __future__ import annotations

import ast
import importlib.util
import sys
import types
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
CROSS_ROOT = ROOT.parent.parent
RUN_TASK_PATH = CROSS_ROOT / "tools" / "run_task.py"
AGENT_SERVER_CALLS = []


class _FakeBase:
    pass


class _FakeAgentServer:
    @staticmethod
    def custom_action(name):
        def decorator(handler):
            AGENT_SERVER_CALLS.append(("action", name))
            return handler

        return decorator

    @staticmethod
    def custom_recognition(name):
        def decorator(handler):
            AGENT_SERVER_CALLS.append(("recognition", name))
            return handler

        return decorator


def _fake_module(name, class_names):
    module = types.ModuleType(name)
    for class_name in class_names:
        setattr(module, class_name, type(class_name, (_FakeBase,), {}))
    return module


def _decorated_registrations(path, decorator_name):
    """Return (name, class_name) pairs declared by AgentServer decorators."""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    found = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            func = decorator.func
            if not isinstance(func, ast.Attribute) or func.attr != decorator_name:
                continue
            if not decorator.args or not isinstance(decorator.args[0], ast.Constant):
                continue
            found.append((decorator.args[0].value, node.name))
    return found


def _explicit_registrations(path, decorator_name):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Call):
            continue
        called = func.func
        if (
            isinstance(called, ast.Attribute)
            and called.attr == decorator_name
            and func.args
            and isinstance(func.args[0], ast.Constant)
        ):
            found.append(func.args[0].value)
    return found


def _fake_ui_mask(recognition_bindings, action_bindings):
    """Build a stand-in that fires the production decorators on first access.

    run_task imports these classes while its AgentServer decorators are inert,
    so this also verifies that importing the production ui_mask module cannot
    register with AgentServer before a server exists.
    """
    bindings = {}
    for name, class_name in recognition_bindings:
        bindings[class_name] = ("recognition", name)
    for name, class_name in action_bindings:
        bindings[class_name] = ("action", name)

    class _LazyUiMaskModule(types.ModuleType):
        def __getattr__(self, class_name):
            binding = bindings.get(class_name)
            if binding is None:
                raise AttributeError(class_name)
            kind, registration_name = binding
            decorator = getattr(_FakeAgentServer, f"custom_{kind}")(
                registration_name
            )
            handler = decorator(type(class_name, (_FakeBase,), {}))
            setattr(self, class_name, handler)
            return handler

    return _LazyUiMaskModule("ui_mask")


def _install_stubs():
    AGENT_SERVER_CALLS.clear()
    ui_bindings = _decorated_registrations(ROOT / "agent" / "ui_mask.py", "custom_recognition")
    ui_action_bindings = _decorated_registrations(ROOT / "agent" / "ui_mask.py", "custom_action")

    maa = types.ModuleType("maa")
    maa.__path__ = []
    custom_action = types.ModuleType("maa.custom_action")
    custom_action.CustomAction = _FakeBase
    maa.custom_action = custom_action

    maa_agent = types.ModuleType("maa.agent")
    maa_agent.__path__ = []
    agent_server = types.ModuleType("maa.agent.agent_server")
    agent_server.AgentServer = _FakeAgentServer
    maa_agent.agent_server = agent_server
    maa.agent = maa_agent

    device_common = types.ModuleType("device_common")
    device_common.ADB_PATH = "adb-not-used"
    device_common.SERIAL = "serial-not-used"
    device_common.bind_tasker = lambda *args, **kwargs: None
    device_common.fmt_best = lambda value: str(value)

    device_mode = types.ModuleType("device_mode")
    device_mode.preflight = lambda: {"ok": False, "reason": "offline test stub"}

    stubs = {
        "maa": maa,
        "maa.custom_action": custom_action,
        "maa.agent": maa_agent,
        "maa.agent.agent_server": agent_server,
        "device_common": device_common,
        "device_mode": device_mode,
        "device_judge": types.ModuleType("device_judge"),
        "resource_stats": _fake_module("resource_stats", ["ResourceStatsAction"]),
        "task_memory": _fake_module(
            "task_memory", ["TaskMemoryGateAction", "TaskMemoryCompleteAction"]
        ),
        "infra_shift": _fake_module(
            "infra_shift",
            [
                "InfraForcePresetAction",
                "InfraIdleProbeAction",
                "InfraManualSwapAction",
                "InfraShiftAction",
            ],
        ),
        "store_purchase": _fake_module("store_purchase", ["StorePurchaseAction"]),
        "mail_claim": _fake_module(
            "mail_claim", ["MailClaimAction", "MailClaimGateAction"]
        ),
        "chip_build_select": _fake_module(
            "chip_build_select", ["ChipFilterSelectAction", "ChipNoTargetAction"]
        ),
        "ui_mask": _fake_ui_mask(ui_bindings, ui_action_bindings),
    }
    return stubs, ui_bindings, ui_action_bindings


class _RecordingResource:
    def __init__(self):
        self.actions = []
        self.recognitions = []

    def register_custom_action(self, name, instance):
        self.actions.append(name)
        return True

    def register_custom_recognition(self, name, instance):
        self.recognitions.append(name)
        return True


def _load_run_task_with_stubs(resource):
    stubs, ui_bindings, ui_action_bindings = _install_stubs()
    saved = {name: sys.modules.get(name) for name in stubs}
    saved_run_task = sys.modules.get("_run_task_registration_under_test")
    try:
        sys.modules.update(stubs)
        spec = importlib.util.spec_from_file_location(
            "_run_task_registration_under_test", RUN_TASK_PATH
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        module._register_agent_actions(resource)
        return module, ui_bindings, ui_action_bindings
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
        if saved_run_task is None:
            sys.modules.pop("_run_task_registration_under_test", None)
        else:
            sys.modules["_run_task_registration_under_test"] = saved_run_task


def test_smoke_registration_matches_production_ui_and_keeps_core_actions():
    resource = _RecordingResource()
    module, ui_bindings, ui_action_bindings = _load_run_task_with_stubs(resource)

    expected_ui_recognitions = {name for name, _ in ui_bindings}
    expected_ui_actions = {name for name, _ in ui_action_bindings}
    assert "ui_mask_probe" in expected_ui_recognitions
    assert expected_ui_recognitions <= set(resource.recognitions), (
        expected_ui_recognitions - set(resource.recognitions)
    )
    assert expected_ui_actions <= set(resource.actions), (
        expected_ui_actions - set(resource.actions)
    )

    production_main = ROOT / "agent" / "main.py"
    key_actions = set(
        _explicit_registrations(production_main, "custom_action")
    ) & {
        "task_memory_gate",
        "task_memory_complete",
        "resource_stats",
        "store_purchase",
        "mail_claim",
        "mail_claim_gate",
        "infra_shift",
        "infra_manual_swap",
    }
    assert key_actions
    assert key_actions <= set(resource.actions), key_actions - set(resource.actions)
    assert "task_fail" in resource.actions
    assert "cost_guard" in resource.actions
    assert AGENT_SERVER_CALLS == [], AGENT_SERVER_CALLS


if __name__ == "__main__":
    test_smoke_registration_matches_production_ui_and_keeps_core_actions()
    print("RUN_TASK_REGISTRATION_OK")
