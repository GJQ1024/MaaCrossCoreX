"""芯片合成真合入口（不经过壳，直连 ADB）。

正式版已移除干跑模式；运行本脚本会连接设备并执行真合，消耗游戏货币与芯片。
必须显式传入 --real 确认，或设置 LAA_CHIP_SYNTH_REAL=1；未确认时立即退出，不连接设备。

用法：
  python tools/run_chip_synth.py --real --address 127.0.0.1:&lt;port&gt;
  LAA_CHIP_SYNTH_REAL=1 python tools/run_chip_synth.py --address ...

选项由环境变量传入：LAA_CHIP_SYNTH_SKILLS=连击,神力 / LAA_CHIP_SYNTH_THRESHOLD=2/1/1/1。
品质固定为 R5，不再由环境变量控制。
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install"
os.environ.setdefault("MAAFW_BINARY_PATH", str(INSTALL / "runtimes" / "win-x64" / "native"))
os.environ.setdefault("TEMP", str(ROOT / ".tmp" / "chip_synth"))
os.environ.setdefault("TMP", os.environ["TEMP"])
sys.path.insert(0, str(ROOT / "agent"))

from maa.controller import AdbController
from maa.context import ContextEventSink
from maa.resource import Resource
from maa.tasker import Tasker

from chip_synth import ChipSynthAction, ChipSynthRecognition


class DiagnosticSink(ContextEventSink):
    def on_raw_notification(self, context, msg, details):
        if msg == "Node.PipelineNode.Failed":
            name = details.get("name") or details.get("entry") or ""
            print(f"MAA_EVENT {msg} {name}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--adb", default=r"D:\Program Files\Netease\MuMu\nx_device\12.0\shell\adb.exe")
    parser.add_argument("--address", default=None)
    parser.add_argument("--real", action="store_true", help="确认执行真实芯片合成（会消耗资源）")
    args = parser.parse_args()
    if not args.real and os.environ.get("LAA_CHIP_SYNTH_REAL") != "1":
        parser.error("真实芯片合成会消耗资源；请显式传入 --real 或设置 LAA_CHIP_SYNTH_REAL=1")
    if not args.address:
        raise SystemExit("必须指定 --address 控制器地址")

    temp_dir = Path(os.environ["TEMP"])
    temp_dir.mkdir(parents=True, exist_ok=True)
    Tasker.set_log_dir(temp_dir / "maa-log")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )

    resource = Resource()
    if not resource.post_bundle(INSTALL / "resource").wait().succeeded:
        raise RuntimeError("Failed to load Maa resource bundle")
    if not resource.register_custom_action("chip_synth", ChipSynthAction()):
        raise RuntimeError("Failed to register chip_synth action")
    if not resource.register_custom_recognition("chip_synth_state", ChipSynthRecognition()):
        raise RuntimeError("Failed to register chip_synth_state recognition")

    controller = AdbController(
        args.adb,
        args.address,
        agent_path=INSTALL / "libs" / "MaaAgentBinary",
    )
    if not controller.post_connection().wait().succeeded:
        raise RuntimeError("Failed to connect MuMu ADB controller")

    tasker = Tasker()
    if not tasker.bind(resource, controller) or not tasker.inited:
        raise RuntimeError("Failed to initialize Maa tasker")
    tasker.add_context_sink(DiagnosticSink())
    job = tasker.post_task("芯片合成").wait()
    print(
        "CHIP_SYNTH_STATUS",
        f"succeeded={job.succeeded}",
        f"failed={job.status.failed}",
        f"raw={job.status._status.name}",
    )
    return 0 if job.succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
