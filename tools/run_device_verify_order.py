# -*- coding: utf-8 -*-
"""实机验收 runner：订单任务（P-176 / P-194）。

用法（python 用 sandbox venv，见 docs）：
  python tools/run_device_verify_order.py --plan
  python tools/run_device_verify_order.py --address emulator-5556

设计（复用 tools/run_device_verify_shop.py 的会话骨架，不重复造轮子）：
- 跑真 Pipeline：tasker.post_task("订单_任务")，不走 dry_run —— 交付就是真交付。
- 实例配置：复制 dist/B/config/instances/default.json 到 .tmp/verify-order/instances/，
  挂到 MAA_INSTANCE_CONFIG，不改仓库与壳的配置文件。
- 证据：每个阶段 adb 截图 + maafw 节点链 events.log + agent.log 关键行，
  收尾写 result.json（task_succeeded / node_chain / evidence）。
- 订单任务会真的点「交付」消耗制作素材，这是任务本身的功能，不是副作用；
  脚本不做任何额外的点击。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import run_device_verify_shop as sv  # noqa: E402

OUT_ROOT = ROOT / ".tmp" / "verify-order"
sv.OUT_ROOT = OUT_ROOT
ENTRY = "订单_任务"
EVIDENCE_KEYS = (
    "订单", "交付", "好友", "收尾", "拉黑", "拜访", "素材", "售罄",
    "跳过", "失败", "abort", "task_fail",
)


def _log(msg: str):
    print("[verify-order] %s" % msg, flush=True)


def prepare_instance_config() -> Path:
    """把壳的实例配置复制一份到 .tmp，订单选项沿用壳里的现值。"""
    src = ROOT / "dist" / "B" / "config" / "instances" / "default.json"
    dst = OUT_ROOT / "instances" / "default.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_file():
        shutil.copyfile(src, dst)
        _log("实例配置来自 %s" % src)
    elif not dst.is_file():
        dst.write_text("{}\n", encoding="utf-8")
        _log("没有 dist/B 实例配置，用空配置")
    return dst


def evidence(session) -> list:
    path = session.dir / "agent.log"
    if not path.is_file():
        return []
    lines = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(key in line for key in EVIDENCE_KEYS):
            lines.append(line.strip())
    return lines[-120:]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"),
                        help="adb transport（不写死序列号：--address 或 ADB_SERIAL）")
    parser.add_argument("--adb", default=sv.DEFAULT_ADB)
    parser.add_argument("--plan", action="store_true", help="只打印计划，不连设备")
    args = parser.parse_args()

    instance = prepare_instance_config()
    os.environ["MAA_INSTANCE_CONFIG"] = str(instance)
    plan = {
        "entry": ENTRY,
        "instance_config": str(instance),
        "entry_in_pipeline": sv._pipeline_has_node(ENTRY),
        "out": str(OUT_ROOT),
    }
    print("PLAN " + json.dumps(plan, ensure_ascii=False), flush=True)
    if args.plan:
        return 0
    if not plan["entry_in_pipeline"]:
        raise SystemExit("入口节点 %s 不在 assets/resource/pipeline 里" % ENTRY)
    if not args.address:
        parser.error("缺少 --address / ADB_SERIAL：模拟器序列号不写死，请显式传")

    sv.import_agent_main()

    import maa as _maa
    from maa.library import Library as _Library

    _Library.open(
        Path(os.environ.get("MAAFW_BINARY_PATH") or (Path(_maa.__file__).parent / "lib" / "bin")),
        agent_server=False,
    )

    session = sv.Session(args.adb, args.address, "order")
    summary = {"entry": ENTRY, "address": args.address}
    try:
        session.shot("00_before_order.png")
        summary["prep_before"] = session.prep()
        session.shot("01_prep_order.png")
        started = datetime.now()
        ok = session.run_node(ENTRY)
        summary["seconds"] = int((datetime.now() - started).total_seconds())
        session.shot("02_after_order.png")
        summary["prep_after"] = session.prep()
        session.shot("03_after_prep_order.png")
        summary["task_succeeded"] = bool(ok)
        summary["node_count"] = len(list(session.events.lines))
        summary["node_chain"] = list(session.events.lines)
        summary["evidence"] = evidence(session)
        summary["ok"] = bool(ok)
    except Exception as exc:  # noqa: BLE001
        summary.update({
            "ok": False,
            "error": "%s: %s" % (exc.__class__.__name__, exc),
            "trace": traceback.format_exc(),
        })
        try:
            session.shot("99_error.png")
        except Exception:  # noqa: BLE001
            pass
    session.finish(summary)
    print("SUMMARY_ALL " + json.dumps({"order": bool(summary.get("ok"))}), flush=True)
    return 0 if summary.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
