# -*- coding: utf-8 -*-
"""实机验收：领奖两段（P-122 通行证 / P-200 每日任务入口）。

--segment pass（默认）：进通行证 → 每日/每周/本期领奖 → 结束，不碰后续免费礼包段
  （「通行证_结束」的 next 用 runtime override 清空，避免验收顺带买礼包）。
--segment daily：领奖_确认主界面进每日 → task_open 点底栏「任务」+ 页面复核 → 日常页签
  → 一键领取 → 停在「领奖_每日完转通行证」（其 next 清空，不串到通行证段）。

判据（全部满足才算 ok）：
  1. 任务 job succeeded；
  2. 节点事件里没有 Failed（旧写法是超时后沿 on_error 逃逸，会留下 Failed）；
  3. agent.log 出现「[领奖] … 完成：领到 N 次」或「无可领」；
  4. 没有「[领奖] … 未领到」这种 unconfirmed 告警（有的话必须人工看帧）。
  5. --allow-failed-node <节点名> 可显式豁免「已知必然 Failed 且 on_error 已兜住」的节点
     （当前只有 P-201：常规任务奖励_周常一键领取 在周常无可领时靠 10s 自环超时 → Failed → 结束）；
     豁免条目会写进 summary.allowed_failed_events，不静默。

用法：
  python tools/run_device_verify_claim.py --plan
  python tools/run_device_verify_claim.py --address emulator-5556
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

import run_device_verify_daily as base  # noqa: E402  复用 Session/EventSink/prep/注册收集器

OUT_ROOT = ROOT / ".tmp" / "verify-claim"
ENTRY = "领奖_确认主界面进通行证"
DAILY_ENTRY = "领奖_确认主界面进每日"
DAILY_STOP_NODE = "领奖_每日完转通行证"
PREP = "claim_verify_prep"
STOP_NODE = "通行证_结束"
TASK_NAME = "领取奖励"

RE_CLAIM_DONE = re.compile(r"\[领奖\]\s*(?P<stage>\S+)\s*完成：领到\s*(?P<count>\d+)\s*次")
RE_CLAIM_SKIP = re.compile(r"\[领奖\]\s*(?P<stage>\S+)\s*无可领（(?P<reason>[^）]+)）")
RE_UNCONFIRMED = re.compile(r"\[领奖\]\s*(?P<stage>\S+)\s*第(\d+)轮：.*未领到")
# P-200：每日任务入口由 task_open 打开，日志里必须有页面复核成功那一行。
RE_TASK_OPEN = re.compile(r"任务入口\[(?P<label>[^\]]+)\]\s*第\d+轮：(?P<how>点后第\d+次轮询确认已在任务页|已在任务页)")


def _install_base_paths():
    base.OUT_ROOT = OUT_ROOT
    base.PREP = PREP
    base.TASK_NAME = TASK_NAME


def claim_evidence(agent_log: str) -> dict:
    lines = [line for line in agent_log.splitlines() if "[领奖]" in line]
    done = [m.groupdict() for m in RE_CLAIM_DONE.finditer(agent_log)]
    skipped = [m.groupdict() for m in RE_CLAIM_SKIP.finditer(agent_log)]
    unconfirmed = [m.groupdict() for m in RE_UNCONFIRMED.finditer(agent_log)]
    return {
        "claim_lines": lines[-20:],
        "claimed": done,
        "skipped": skipped,
        "unconfirmed": unconfirmed,
        "total_claimed": sum(int(row["count"]) for row in done),
    }


def failed_events(lines) -> list:
    return [line for line in lines if "Failed" in line]


def split_allowed_failed(failed, allowed):
    """把「已知必然 Failed、且 on_error 已兜住」的节点从判据里摘出来（只允许显式声明）。

    P-201：常规任务奖励_周常一键领取 在周常无可领时靠 10s 自环超时 → Failed → on_error 结束，
    这条 Failed 是既有设计的必然产物（任务本身仍 succeeded），不改判据就只能一直 red。
    显式参数 --allow-failed-node 才放行，且放行条目会写进 summary，不许静默。
    """
    names = {name.strip() for name in (allowed or []) if name and name.strip()}
    kept, excused = [], []
    for line in failed:
        node = line.split()[-1] if line.split() else ""
        (excused if node in names else kept).append(line)
    return kept, excused


def evaluate(agent_log: str, events, task_succeeded: bool, segment: str = "pass", allowed_failed=()) -> dict:
    evidence = claim_evidence(agent_log)
    failed, excused = split_allowed_failed(failed_events(events), allowed_failed)
    checks = {
        "task_succeeded": bool(task_succeeded),
        "zero_failed_nodes": not failed,
    }
    if segment == "daily":
        checks["entry_opened"] = bool(RE_TASK_OPEN.search(agent_log))
    else:
        checks["claim_reported"] = bool(evidence["claimed"] or evidence["skipped"])
        checks["no_unconfirmed"] = not evidence["unconfirmed"]
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "claim": evidence,
        "failed_events": failed[:20],
        "allowed_failed_events": excused[:20],
        "scan_of_log_lines": len(agent_log.splitlines()),
    }


GAME_PACKAGE = "com.megagame.crosscore.bilibili"
GAME_ACTIVITY = "com.mjsdk.app.MJUnityActivity"
RE_FOCUS = re.compile(
    r"mCurrentFocus=Window\{[^}]*?([A-Za-z0-9_.]+)/([A-Za-z0-9_.$]+)\}"
)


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
    """游戏被退到 MuMu 桌面时 OCR 只会读到时钟，先把它拉回前台。"""
    log = []
    for attempt in range(1, attempts + 1):
        pkg, act, note = current_focus(adb, address)
        row = {"attempt": attempt, "focus": ("%s/%s" % (pkg, act)) if pkg else "", "note": note}
        log.append(row)
        if pkg.startswith(GAME_PACKAGE):
            return {"ok": True, "focus": row["focus"], "log": log}
        code, out, err = _adb(
            ["shell", "am", "start", "-n", "%s/%s" % (GAME_PACKAGE, GAME_ACTIVITY)],
            adb,
            address,
        )
        row["start_code"] = code
        row["start_out"] = (out + err).strip()[:200]
        time.sleep(wait)
    pkg, act, note = current_focus(adb, address)
    return {
        "ok": pkg.startswith(GAME_PACKAGE),
        "focus": ("%s/%s" % (pkg, act)) if pkg else "",
        "note": note,
        "log": log,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"))
    parser.add_argument("--adb", default=base.DEFAULT_ADB)
    parser.add_argument("--segment", choices=["pass", "daily"], default="pass",
                        help="pass=通行证领奖（P-122）；daily=每日任务入口+一键领取（P-200）")
    parser.add_argument("--allow-failed-node", action="append", default=[],
                        help="允许出现的 Failed 节点名（仅限已知必然失败且 on_error 已兜住的，P-201）")
    parser.add_argument("--plan", action="store_true", help="只打印计划，不连设备")
    args = parser.parse_args()

    _install_base_paths()
    entry = DAILY_ENTRY if args.segment == "daily" else ENTRY
    stop = DAILY_STOP_NODE if args.segment == "daily" else STOP_NODE
    plan = {
        "task": TASK_NAME,
        "segment": args.segment,
        "entry": entry,
        "prep_node": PREP,
        "override": {stop: {"next": []}},
        "out": str(OUT_ROOT),
        "adb": args.adb,
        "address": args.address or "",
        "install_resource": str(ROOT / "install" / "resource"),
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

    session = base.Session(args.adb, args.address, "claim")
    summary = {"task": TASK_NAME, "segment": args.segment, "entry": entry}
    try:
        summary["foreground"] = ensure_game_foreground(args.adb, args.address)
        summary["prep_before"] = session.prep()
        session.shot("00_before.png")
        if summary["prep_before"].get("ok"):
            summary["task_succeeded"] = session.run_task(entry, {stop: {"next": []}})
            session.shot("01_after_claim.png")
        else:
            summary["task_succeeded"] = False
            summary["error"] = "prep 未回到主界面，跳过真跑（page=%s）" % summary["prep_before"].get("page")
        summary["prep_after"] = session.prep()
        session.shot("02_after_prep.png")
    except Exception as exc:  # noqa: BLE001
        summary["error"] = "%s: %s" % (exc.__class__.__name__, exc)
        summary["trace"] = traceback.format_exc()
    finally:
        log_path = session.dir / "agent.log"
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
        verdict = evaluate(log_text, session.events.lines, summary.get("task_succeeded"),
                           args.segment, args.allow_failed_node)
        summary.update(verdict)
        summary["allowed_failed_nodes"] = list(args.allow_failed_node)
        summary["events_tail"] = session.events.lines[-40:]
        session.finish(summary)
    return 0 if summary.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
