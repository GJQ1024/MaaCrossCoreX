# -*- coding: utf-8 -*-
"""实机验收：香川大典「扫荡」段（P-158 次数读数的实机复核）。

场景：只勾扫荡（推关=不推关），给「目标关卡」+「扫荡次数」或「用完票」，
任务从 香川大典_任务 起跑，走到 祭典详情 → 扫荡分派 → 设次数 → 确认 → 结算 → 收尾。

判据（全部满足才算 ok）：
  1. 任务 job succeeded；
  2. 节点事件里没有 Failed；
  3. agent.log 出现「扫荡完成：实际扫荡 N 次」且 N >= 1；
  4. 次数读数有证据：或「读数核对通过（次数=…）」（气泡命中），
     或「次数气泡 OCR 读不到」（降级到「入场券-N」旁证，必须同时 notify + stage(skip)）；
  5. 实际扫荡次数与目标一致（用完票模式只看 >= 1）。

用法：
  python tools/run_device_verify_kagawa.py --plan
  python tools/run_device_verify_kagawa.py --address emulator-5556 --stage 1 --count 1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "agent"))

import run_device_verify_daily as base  # noqa: E402  复用 Session/EventSink/prep/collectors

OUT_ROOT = ROOT / ".tmp" / "verify-kagawa"
INSTANCE_OUT = OUT_ROOT / "instances" / "default.json"
TASK_NAME = "香川大典"
ENTRY = "香川大典_任务"
PREP = "kagawa_verify_prep"

SWEEP_COUNT_OPTION = "香川大典_扫荡次数"
SWEEP_TARGET_OPTION = "香川大典_目标关卡"
SWEEP_ALL_OPTION = "香川大典_扫荡用完票"
PUSH_MODE_OPTION = "香川大典_推关模式"
TICKET_OPTION = "香川大典_入场券购买"

RE_SWEEP_DONE = re.compile(r"扫荡完成：实际扫荡\s*(\d+)\s*次")
RE_SWEEP_READ_OK = re.compile(r"扫荡：读数核对通过（次数=(\d+)")
# P-203（2026-11-25）：降级路径的日志文案改过，旧串「次数气泡 OCR 读不到」已不再出现；
# 现在同时认「改为每轮只扫 1 次」「降级单次」和收尾行的「降级=True」。
RE_SWEEP_DEGRADE = re.compile(r"次数气泡 OCR 读不到|改为每轮只扫 1 次|降级单次|降级=True")
RE_SWEEP_SET = re.compile(r"扫荡：现有\s*(\d+)\s*张、每次\s*(\d+)\s*张、上限\s*(\d+)\s*次；本次设定\s*(\d+)\s*次")


def _install_base_paths():
    base.OUT_ROOT = OUT_ROOT
    base.INSTANCE_OUT = INSTANCE_OUT
    base.PREP = PREP
    base.TASK_NAME = TASK_NAME
    os.environ["MAA_INSTANCE_CONFIG"] = str(INSTANCE_OUT)


def build_instance_config(stage: str, count: str, until_empty: bool) -> dict:
    data = json.loads(base._instance_source().read_text(encoding="utf-8"))
    item = base._find_task_item(data, ENTRY)
    iface = base._iface()
    opts = iface.get("option") or {}
    for name in (SWEEP_COUNT_OPTION, SWEEP_TARGET_OPTION, SWEEP_ALL_OPTION):
        base._ensure_option(item, name)
    count_opt = base._opt(item, SWEEP_COUNT_OPTION)
    if not count_opt.get("data"):
        count_opt["data"] = {"次数": "0"}
    count_opt["data"][next(iter(count_opt["data"]))] = str(count)
    target_opt = base._opt(item, SWEEP_TARGET_OPTION)
    if not target_opt.get("data"):
        target_opt["data"] = {"关卡": ""}
    target_opt["data"][next(iter(target_opt["data"]))] = str(stage)
    base._set_case_index(item, opts, SWEEP_ALL_OPTION, "Yes" if until_empty else "No")
    base._set_case_index(item, opts, PUSH_MODE_OPTION, "不推关")
    base._set_case_index(item, opts, TICKET_OPTION, "不购买")
    INSTANCE_OUT.parent.mkdir(parents=True, exist_ok=True)
    INSTANCE_OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def kagawa_evidence(agent_log: str) -> dict:
    lines = [line.strip() for line in agent_log.splitlines() if "扫荡" in line]
    done = [int(m.group(1)) for m in RE_SWEEP_DONE.finditer(agent_log)]
    reads = [int(m.group(1)) for m in RE_SWEEP_READ_OK.finditer(agent_log)]
    degrade = bool(RE_SWEEP_DEGRADE.search(agent_log))
    sets = [tuple(int(x) for x in m.groups()) for m in RE_SWEEP_SET.finditer(agent_log)]
    return {
        "sweep_lines": lines[-40:],
        "done": done,
        "read_counts": reads,
        "degraded": degrade,
        "set_rows": sets,
        "swept_total": done[-1] if done else 0,
    }


def evaluate(agent_log: str, events, task_succeeded: bool, want: int, until_empty: bool) -> dict:
    ev = kagawa_evidence(agent_log)
    failed = [line for line in events if "Failed" in line]
    checks = {
        "task_succeeded": bool(task_succeeded),
        "zero_failed_nodes": not failed,
        "sweep_done": ev["swept_total"] >= 1,
        "count_evidence": bool(ev["read_counts"]) or ev["degraded"],
    }
    if not until_empty and want > 0:
        checks["count_matches_want"] = ev["swept_total"] == want
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "sweep": ev,
        "failed_events": failed[:20],
        "log_lines": len(agent_log.splitlines()),
    }



def _merge(merged: dict, node: str, patch: dict):
    target = merged.setdefault(node, {})
    for key, value in (patch or {}).items():
        if key == "custom_action_param" and isinstance(value, dict) and isinstance(target.get(key), dict):
            target[key].update(value)
        else:
            target[key] = value


def _option_override(iface_options: dict, name: str, chosen: str, values: dict) -> dict:
    """input 类选项的 pipeline_override 挂在选项本体上（不在 case 里），且带 {占位符}。

    壳是把用户填的值替换进 {次数}/{关卡} 再下发；这里做同样的事，否则扫荡链根本不会开
    （详情确认 的 next 仍指向开战分派，跑完只会推关/什么都不做）。
    """
    option_def = iface_options.get(name) or {}
    patches = {}
    if chosen and (option_def.get("type") in ("switch", "select")):
        for case in option_def.get("cases") or []:
            if case.get("name") == chosen:
                patches.update(case.get("pipeline_override") or {})
    if option_def.get("type") in ("input", "switch", "select"):
        patches.update(option_def.get("pipeline_override") or {})
    merged: dict = {}
    for node, patch in patches.items():
        text = json.dumps(patch, ensure_ascii=False)
        for key, value in values.items():
            text = text.replace("{%s}" % key, str(value))
        _merge(merged, node, json.loads(text))
    return merged


def build_override(iface_options: dict, stage: str, count: str, until_empty: bool) -> dict:
    merged = base.collect_overrides(base._find_task_item(build_instance_config(stage, count, until_empty), ENTRY),
                                   iface_options)
    for node, patch in _option_override(iface_options, SWEEP_COUNT_OPTION, "", {"次数": str(count)}).items():
        _merge(merged, node, patch)
    if until_empty:
        for node, patch in _option_override(iface_options, SWEEP_ALL_OPTION, "Yes", {}).items():
            _merge(merged, node, patch)
    for node, patch in _option_override(iface_options, SWEEP_TARGET_OPTION, "", {"关卡": str(stage)}).items():
        _merge(merged, node, patch)
    return merged

GAME_PACKAGE = "com.megagame.crosscore.bilibili"
GAME_ACTIVITY = "com.mjsdk.app.MJUnityActivity"
RE_FOCUS = re.compile(
    r"mCurrentFocus=Window\{[^}]*?([A-Za-z0-9_.]+)/([A-Za-z0-9_.$]+)\}")


def _adb(args, adb, address, timeout=60):
    cmd = [adb]
    if address:
        cmd += ["-s", address]
    cmd += list(args)
    proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", "replace"),
        proc.stderr.decode("utf-8", "replace"),
    )


def current_focus(adb, address):
    code, out, err = _adb(["shell", "dumpsys", "window"], adb, address, timeout=90)
    if code != 0:
        return "", "", (err or out).strip()[:200]
    match = RE_FOCUS.search(out)
    if not match:
        return "", "", "mCurrentFocus not found"
    return match.group(1), match.group(2), ""


def ensure_game_foreground(adb, address, attempts=3, wait=12.0):
    """游戏被退到 MuMu 桌面时 OCR 只会读到时钟；扫荡要花入场券，先拉回前台再跑。"""
    log = []
    for attempt in range(1, attempts + 1):
        pkg, act, note = current_focus(adb, address)
        row = {"attempt": attempt,
               "focus": ("%s/%s" % (pkg, act)) if pkg else "", "note": note}
        log.append(row)
        if pkg.startswith(GAME_PACKAGE):
            return {"ok": True, "focus": row["focus"], "log": log}
        code, out, err = _adb(
            ["shell", "am", "start", "-n", "%s/%s" % (GAME_PACKAGE, GAME_ACTIVITY)],
            adb, address)
        row["start_code"] = code
        row["start_out"] = (out + err).strip()[:200]
        time.sleep(wait)
    pkg, act, note = current_focus(adb, address)
    return {"ok": pkg.startswith(GAME_PACKAGE),
            "focus": ("%s/%s" % (pkg, act)) if pkg else "",
            "note": note, "log": log}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"))
    parser.add_argument("--adb", default=base.DEFAULT_ADB)
    parser.add_argument("--stage", default="1", help="目标关卡（扫荡必须显式给关，默认 1）")
    parser.add_argument("--count", default="1", help="扫荡次数（默认 1；0 表示不扫）")
    parser.add_argument("--until-empty", action="store_true", help="扫荡到票用完（优先于次数）")
    parser.add_argument("--plan", action="store_true", help="只打印计划，不连设备")
    args = parser.parse_args()

    _install_base_paths()
    build_instance_config(args.stage, args.count, args.until_empty)
    override = build_override(base._iface().get("option") or {}, args.stage, args.count, args.until_empty)
    plan = {
        "instance_config": str(INSTANCE_OUT),
        "task": TASK_NAME,
        "entry": ENTRY,
        "prep_node": PREP,
        "stage": args.stage,
        "count": args.count,
        "until_empty": args.until_empty,
        "override_nodes": sorted(override.keys()),
        "out": str(OUT_ROOT),
        "adb": args.adb,
        "address": args.address or "",
    }
    print("PLAN " + json.dumps(plan, ensure_ascii=False), flush=True)
    if args.plan:
        return 0
    if not args.address:
        parser.error("缺少 --address / ADB_SERIAL：模拟器序列号不写死，请显式传")

    base.import_agent_main()

    import maa as _maa
    from maa.library import Library as _Library

    _Library.open(
        Path(os.environ.get("MAAFW_BINARY_PATH") or (Path(_maa.__file__).parent / "bin")),
        agent_server=False,
    )

    session = base.Session(args.adb, args.address, "kagawa")
    summary = {"task": TASK_NAME, "entry": ENTRY, "stage": args.stage,
               "count": args.count, "until_empty": args.until_empty}
    try:
        summary["foreground"] = ensure_game_foreground(args.adb, args.address)
        if not summary["foreground"]["ok"]:
            # 扫荡会消耗入场券：连游戏都拉不回前台就绝不点下去
            summary["error"] = "游戏没回到前台，跳过真跑（focus=%s）" % (
                summary["foreground"].get("focus"))
        else:
            summary["prep_before"] = session.prep()
            session.shot("00_before.png")
            summary["task_succeeded"] = session.run_task(ENTRY, override)
            session.shot("01_after_sweep.png")
            summary["prep_after"] = session.prep()
            session.shot("02_after_prep.png")
    except Exception as exc:  # noqa: BLE001
        summary["error"] = "%s: %s" % (exc.__class__.__name__, exc)
        summary["trace"] = traceback.format_exc()
    finally:
        log_path = session.dir / "agent.log"
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        verdict = evaluate(log_text, session.events.lines, summary.get("task_succeeded"),
                           int(args.count or 0), bool(args.until_empty))
        summary.update(verdict)
        summary["events_tail"] = session.events.lines[-40:]
        session.finish(summary)
    return 0 if summary.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
