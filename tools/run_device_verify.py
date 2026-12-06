"""实机验收 runner：按 case 跑 Pipeline entry / 直调 agent 函数，落节点事件+日志+截图。

用法（Python 用 sandbox venv，见 docs）：
  python tools/run_device_verify.py --only c1 --address emulator-5556
  python tools/run_device_verify.py --only c2 --address emulator-5556
  python tools/run_device_verify.py --only c2neg --address emulator-5556
  python tools/run_device_verify.py --only c3 --address emulator-5556
  python tools/run_device_verify.py --only c4 --page 限时贸易所 --address emulator-5556

产物：<out>/<case>/<timestamp>/ 下
  events.log     节点事件序列（Node.PipelineNode.Started/Succeeded/Failed）
  agent.log      agent 模块日志（laa.* logger 全量）
  NN_*.png       每次动作前后截图
  result.json    case 结论（ok / detail）

纪律：本脚本不改任何阈值/延时/兜底；唯一覆盖是 post_task 的 runtime pipeline_override，
用于把「统计节点 / 主线页已到」的 next 清空，避免验收顺带消耗游戏资源。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install"
DEFAULT_ADB = r"D:/Program Files/Netease/MuMu/nx_device/12.0/shell/adb.exe"
DEFAULT_BIN = "D:/Trae-CN/MAA/sandbox/MaaFramework-5.14.3/bin"

# 库目录：默认用 maa 包内 bin（离线 OCR 已验证可用）；显式给了别的目录才覆盖。
# 注意 MAAFW_BINARY_PATH 必须在 import maa 之前定好（maa/__init__.py 只在导入时读一次）。
if os.environ.get("MAAFW_BINARY_PATH") == DEFAULT_BIN:
    os.environ.pop("MAAFW_BINARY_PATH", None)
os.environ.setdefault("TEMP", str(ROOT / ".tmp" / "verify-device105" / "tmp"))
os.environ.setdefault("TMP", os.environ["TEMP"])
os.environ.setdefault("MAA_INSTANCE_CONFIG", str(INSTALL / "config" / "instances" / "default.json"))
sys.path.insert(0, str(ROOT / "agent"))

from maa.context import ContextEventSink  # noqa: E402
from maa.controller import AdbController  # noqa: E402
from maa.custom_action import CustomAction  # noqa: E402
from maa.resource import Resource  # noqa: E402
from maa.tasker import Tasker  # noqa: E402

import chip_build_select  # noqa: E402
import kagawa_page  # noqa: E402
import ui_common  # noqa: E402
import ui_mask  # noqa: E402
from mainstory_pipeline import MainStoryAction, MainStoryRecognition  # noqa: E402
from shop_meta import ShopPageStatsAction  # noqa: E402

# agent 模块 import 了 maa.agent（AgentServer），它会把 Library 切成 agent_server 模式，
# 之后 Resource() 就会打到 MaaAgentServer.dll（报 MaaAgentServer Not implement this API）。
# 本脚本是进程内注册（同 tools/run_arena_test.py），必须在建 Resource 之前切回框架库。
import maa as _maa  # noqa: E402
from maa.library import Library as _Library  # noqa: E402

_Library.open(
    Path(os.environ.get("MAAFW_BINARY_PATH") or (Path(_maa.__file__).parent / "bin")),
    agent_server=False,
)

OUT_ROOT = ROOT / ".tmp" / "verify-device105"
VERIFY_BUNDLE = OUT_ROOT / "bundle"

# 统计节点：page -> pipeline 节点名（五商店）
STATS_NODES = {
    # 节点名逐一对照 assets/resource/pipeline/base/*.json 里的真实 key（别按页面名猜）
    "限时贸易所": "限时贸易_商店统计",   # 限时贸易.json:67
    "异星灰域": "异星灰域_商店统计",     # 异星灰域购买.json:190
    "罕见星尘区": "罕见星尘_商店统计",   # 罕见星尘购买.json:113
    "镜像竞技": "镜像竞技_商店统计",         # 镜像竞技商店购买.json:88
    "角斗场": "角斗场_商店统计",     # 角斗场商店购买.json:97
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def save_png(image, path: Path):
    """把 Maa 截图（BGR ndarray）存成 png；cv2 优先，PIL 兜底。"""
    if image is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import cv2

        cv2.imwrite(str(path), image)
        return path
    except Exception:  # noqa: BLE001
        try:
            import numpy as np
            from PIL import Image

            Image.fromarray(np.asarray(image)[:, :, ::-1]).save(path)
            return path
        except Exception:  # noqa: BLE001
            return None


def adb_run(args, adb_path: str, address: str, timeout: int = 60):
    return subprocess.run([adb_path, "-s", address] + args, capture_output=True, timeout=timeout)


def adb_shot(path: Path, adb_path: str, address: str):
    result = adb_run(["exec-out", "screencap", "-p"], adb_path, address)
    if not result.stdout or len(result.stdout) < 5000:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(result.stdout)
    return path


def attach_log(directory: Path):
    handler = logging.FileHandler(directory / "agent.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(handler)
    return handler


class EventSink(ContextEventSink):
    """节点事件落 events.log + 终端，带时间戳。"""

    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        self.lines = []

    def on_raw_notification(self, context, msg, details):
        if msg not in (
            "Node.PipelineNode.Started",
            "Node.PipelineNode.Succeeded",
            "Node.PipelineNode.Failed",
        ):
            return
        name = details.get("name") or details.get("entry") or ""
        line = "%s %s %s" % (datetime.now().strftime("%H:%M:%S"), msg, name)
        self.lines.append(line)
        print("MAA_EVENT " + line, flush=True)
        try:
            with self.path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 直调 agent 函数的 op（由 device_verify 自定义动作承载，拿到的就是真 Context）
# ---------------------------------------------------------------------------

def op_c1_probe(context, out: Path):
    """探「确认退出？」→ 解析点击点 → 走 _close_mask → 复核消失。"""
    image = ui_mask._shot(context)
    save_png(image, out / "c1a_frame_dialog.png")
    box, detail = ui_mask._probe_preset(context, image, "exit_confirm")
    result = {
        "hit": box is not None,
        "box": [int(v) for v in box] if box is not None else None,
        "detail": detail,
    }
    if box is None:
        result["ok"] = False
        return result
    spec = ui_common.MASK_SPECS["exit_confirm"]
    point = ui_mask._resolve_point(context, image, spec)
    result["point"] = [int(point[0]), int(point[1])] if point else None
    ok, why = ui_mask._close_mask(context, "exit_confirm", spec)
    result["close_ok"] = bool(ok)
    result["close_detail"] = why
    after = ui_mask._shot(context)
    save_png(after, out / "c1b_frame_after_close.png")
    box2, detail2 = ui_mask._probe_preset(context, after, "exit_confirm")
    result["after_hit"] = box2 is not None
    result["after_detail"] = detail2
    result["ok"] = bool(ok and box2 is None and point == (555, 404))
    return result


def op_c1_handler(context, out: Path):
    """kagawa 三态机实机复核：弹窗在 → CLOSED（不按 BACK）；再探 → CLEAR。"""
    image = ui_mask._shot(context)
    save_png(image, out / "c1c_frame_before_handler.png")
    box, detail = ui_mask._probe_preset(context, image, "exit_confirm")
    first = kagawa_page._handle_exit_confirm(context, "verify1")
    after1 = ui_mask._shot(context)
    save_png(after1, out / "c1d_frame_after_handler1.png")
    second = kagawa_page._handle_exit_confirm(context, "verify2")
    after2 = ui_mask._shot(context)
    save_png(after2, out / "c1e_frame_after_handler2.png")
    box2, _ = ui_mask._probe_preset(context, after2, "exit_confirm")
    return {
        "dialog_before": box is not None,
        "probe_detail": detail,
        "state_first": first,
        "state_second": second,
        "dialog_after": box2 is not None,
        "expect": {"first": "closed", "second": "clear", "dialog_after": False},
        "ok": bool(box is not None and first == "closed" and second == "clear" and box2 is None),
    }


def op_c2_panel(context, out: Path):
    """仓库页：_panel_open → _open_panel（OCR 认「筛选」才点）→ 再判 _panel_open。"""
    before = ui_mask._shot(context)
    save_png(before, out / "c2a_frame_before_open.png")
    open_before = chip_build_select._panel_open(context)
    started = time.monotonic()
    opened = chip_build_select._open_panel(context)
    elapsed = round(time.monotonic() - started, 2)
    after = ui_mask._shot(context)
    save_png(after, out / "c2b_frame_after_open.png")
    open_after = chip_build_select._panel_open(context)
    return {
        "panel_open_before": bool(open_before),
        "open_panel_result": bool(opened),
        "panel_open_after": bool(open_after),
        "elapsed_s": elapsed,
        "ok": bool(opened and open_after),
    }


def op_c2_negative(context, out: Path):
    """非仓库页（没有「筛选」入口）调 _open_panel：必须 fail-closed + 留帧 + 一次都不点。"""
    before = ui_mask._shot(context)
    save_png(before, out / "c2na_frame_before_negative.png")
    debug_frame = ROOT / "debug" / "chip_filter_entry_not_found.png"
    existed = debug_frame.exists()
    mtime_before = debug_frame.stat().st_mtime if existed else 0
    started = time.monotonic()
    opened = chip_build_select._open_panel(context)
    elapsed = round(time.monotonic() - started, 2)
    after = ui_mask._shot(context)
    save_png(after, out / "c2nb_frame_after_negative.png")
    new_frame = debug_frame.exists() and (debug_frame.stat().st_mtime > mtime_before or not existed)
    copied = None
    if new_frame:
        copied = out / "c2nc_chip_filter_entry_not_found.png"
        try:
            import shutil

            shutil.copy2(debug_frame, copied)
        except OSError:
            copied = None
    return {
        "open_panel_result": bool(opened),
        "elapsed_s": elapsed,
        "debug_frame_path": str(debug_frame),
        "debug_frame_fresh": bool(new_frame),
        "debug_frame_copy": str(copied) if copied else None,
        "ok": bool(opened is False and new_frame),
    }


OPS = {
    "c1_probe": op_c1_probe,
    "c1_handler": op_c1_handler,
    "c2_panel": op_c2_panel,
    "c2_negative": op_c2_negative,
}


def _param(argv) -> dict:
    raw = getattr(argv, "custom_action_param", None) or "{}"
    try:
        data = json.loads(raw)
        if isinstance(data, str):
            data = json.loads(data)
    except (json.JSONDecodeError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


class DeviceVerifyAction(CustomAction):
    """把「直调 agent 函数」挂进 Pipeline：run 里拿到的就是真 Context。"""

    def run(self, context, argv) -> bool:
        param = _param(argv)
        op = str(param.get("op") or "")
        out = Path(os.environ.get("VERIFY_OUT") or ".")
        out.mkdir(parents=True, exist_ok=True)
        handler = OPS.get(op)
        if handler is None:
            result = {"op": op, "ok": False, "error": "unknown op"}
        else:
            try:
                result = handler(context, out)
            except Exception as exc:  # noqa: BLE001
                result = {
                    "op": op,
                    "ok": False,
                    "error": "%s: %s" % (exc.__class__.__name__, exc),
                    "trace": traceback.format_exc(),
                }
            result["op"] = op
        payload = json.dumps(result, ensure_ascii=False)
        (out / ("result_%s.json" % op)).write_text(payload + "\n", encoding="utf-8")
        print("VERIFY_RESULT " + payload, flush=True)
        # 恒返回 True：验收结论写在 result.json / VERIFY_RESULT 里，
        # 不让「判据不成立」伪装成 Pipeline 崩溃。
        return True


def ensure_verify_bundle():
    """只放验证用的壳节点（DirectHit + Custom），参数烘死，out 走环境变量。"""
    pipeline_dir = VERIFY_BUNDLE / "pipeline"
    pipeline_dir.mkdir(parents=True, exist_ok=True)
    nodes = {}
    for op in OPS:
        nodes["device_verify_" + op] = {
            "recognition": {"type": "DirectHit"},
            "action": {
                "type": "Custom",
                "param": {"custom_action": "device_verify", "custom_action_param": {"op": op}},
            },
            "timeout": 120000,
            "pre_delay": 0,
            "post_delay": 0,
        }
    (pipeline_dir / "device_verify.json").write_text(
        json.dumps(nodes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return VERIFY_BUNDLE


# ---------------------------------------------------------------------------
# session
# ---------------------------------------------------------------------------

class Session:
    def __init__(self, adb_path: str, address: str, case: str):
        self.adb_path = adb_path
        self.address = address
        self.dir = OUT_ROOT / case / datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_handler = attach_log(self.dir)
        self.events = EventSink(self.dir / "events.log")
        os.environ["VERIFY_OUT"] = str(self.dir)
        (self.dir / "cmd.txt").write_text(
            " ".join([sys.executable] + sys.argv) + "\naddress=" + address + "\nadb=" + adb_path + "\n",
            encoding="utf-8",
        )
        self.resource = Resource()
        if not self.resource.post_bundle(INSTALL / "resource").wait().succeeded:
            raise RuntimeError("Failed to load Maa resource bundle: %s" % (INSTALL / "resource"))
        if not self.resource.post_bundle(ensure_verify_bundle()).wait().succeeded:
            raise RuntimeError("Failed to load verify bundle: %s" % VERIFY_BUNDLE)
        for name, action in (
            ("device_verify", DeviceVerifyAction()),
            ("mainstory", MainStoryAction()),
            ("shop_page_stats", ShopPageStatsAction()),
        ):
            if not self.resource.register_custom_action(name, action):
                raise RuntimeError("Failed to register custom action %s" % name)
        if not self.resource.register_custom_recognition("mainstory_state", MainStoryRecognition()):
            raise RuntimeError("Failed to register mainstory_state recognition")
        agent_path = INSTALL / "libs" / "MaaAgentBinary"
        if not agent_path.exists():
            agent_path = ROOT.parent.parent / "MaaAgentBinary"  # 兜底：不接 AgentServer
        self.controller = AdbController(adb_path, address)
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError("Failed to connect ADB controller %s" % address)
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller) or not self.tasker.inited:
            raise RuntimeError("Failed to init Maa tasker")
        self.tasker.add_context_sink(self.events)
        Tasker.set_log_dir(Path(os.environ["TEMP"]) / "maa-log")

    # --- 基础动作 ---
    def shot(self, name: str):
        return adb_shot(self.dir / name, self.adb_path, self.address)

    def back(self, wait: float = 1.4):
        adb_run(["shell", "input", "keyevent", "4"], self.adb_path, self.address)
        time.sleep(wait)

    def tap(self, x: int, y: int, wait: float = 1.2):
        adb_run(["shell", "input", "tap", str(x), str(y)], self.adb_path, self.address)
        time.sleep(wait)

    def run_op(self, op: str):
        job = self.tasker.post_task("device_verify_" + op).wait()
        print("OP_JOB %s succeeded=%s" % (op, job.succeeded), flush=True)
        result_path = self.dir / ("result_%s.json" % op)
        if result_path.exists():
            return json.loads(result_path.read_text(encoding="utf-8"))
        return {"op": op, "ok": False, "error": "no result"}

    def run_node(self, node: str, override=None):
        job = self.tasker.post_task(node, override or {}).wait()
        print("NODE_JOB %s succeeded=%s status=%s" % (node, job.succeeded, job.status), flush=True)
        return job.succeeded

    def finish(self, summary: dict):
        (self.dir / "result.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("CASE_DIR " + str(self.dir), flush=True)
        print("SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
        logging.getLogger().removeHandler(self.log_handler)
        self.log_handler.close()


# ---------------------------------------------------------------------------
# cases
# ---------------------------------------------------------------------------

def case_c1(session: Session, from_dialog: bool = False):
    """from_dialog=True：屏幕已有「确认退出？」（不重按 BACK，免得把弹窗按没）。"""
    if from_dialog:
        dialog = session.shot("00_dialog_existing.png")
    else:
        session.shot("00_hall_before_back.png")
        session.back()
        dialog = session.shot("01_dialog_after_back.png")
    probe = session.run_op("c1_probe")
    session.shot("02_after_close.png")
    session.back()
    session.shot("03_dialog_second.png")
    handler = session.run_op("c1_handler")
    session.shot("04_after_handler.png")
    summary = {
        "case": "c1",
        "dialog_frame": str(dialog) if dialog else None,
        "probe": probe,
        "handler": handler,
        "ok": bool(probe.get("ok") and handler.get("ok")),
    }
    session.finish(summary)
    return summary


def case_c2(session: Session):
    session.shot("00_warehouse_before.png")
    panel = session.run_op("c2_panel")
    session.shot("01_after_open.png")
    summary = {"case": "c2", "panel": panel, "ok": bool(panel.get("ok"))}
    session.finish(summary)
    return summary


def case_c2neg(session: Session):
    session.shot("00_page_before_negative.png")
    negative = session.run_op("c2_negative")
    session.shot("01_after_negative.png")
    summary = {"case": "c2neg", "negative": negative, "ok": bool(negative.get("ok"))}
    session.finish(summary)
    return summary


def case_c3(session: Session):
    session.shot("00_hall_before_entry_detect.png")
    override = {
        "主线刷取_主线页已到": {"next": []},
        "主线刷取_主线页_主脉链路": {"next": []},
        "主线刷取_主线页_世界树之巅": {"next": []},
        "主线刷取_主线页_困难可见": {"next": []},
    }
    ok = session.run_node("主线刷取_入口遮挡检测", override)
    session.shot("01_after_chain.png")
    chain = [line for line in session.events.lines]
    summary = {
        "case": "c3",
        "task_succeeded": bool(ok),
        "node_chain": chain,
        "stopped_after": "主线页已到（next 已 runtime 清空，不消耗资源）",
        "ok": bool(ok),
    }
    session.finish(summary)
    return summary


def _pipeline_has_node(node: str) -> bool:
    """节点名必须真在 pipeline json 里：否则 runtime override 会凭空造一个 DirectHit 节点，
    post_task 照样 Succeeded，但什么也没跑（2026-11-24 镜像竞技 第一次就栽在这）。"""
    root = ROOT / "assets" / "resource" / "pipeline"
    for path in root.rglob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and node in data:
            return True
    return False


def case_c4(session: Session, page: str):
    node = STATS_NODES.get(page)
    if not node:
        raise SystemExit("未知商店页：%s（可选：%s）" % (page, "/".join(STATS_NODES)))
    if not _pipeline_has_node(node):
        raise SystemExit(
            "节点 %s 不在 assets/resource/pipeline 的任何 json 里：名字写错了，"
            "override 会凭空造节点并假装成功，这里直接拒绝" % node
        )
    stats_dir = Path(os.environ.get("RESOURCE_STATS_DIR") or (ROOT / "config" / "resource_stats"))
    jsonl = stats_dir / ("shop_pages-%s.jsonl" % Path(os.environ["MAA_INSTANCE_CONFIG"]).stem)
    before = jsonl.read_text(encoding="utf-8").count("\n") if jsonl.exists() else 0
    session.shot("00_shop_before_%s.png" % page)
    ok = session.run_node(node, {node: {"next": []}})
    session.shot("01_shop_after_%s.png" % page)
    after = jsonl.read_text(encoding="utf-8").count("\n") if jsonl.exists() else 0
    records = []
    if jsonl.exists():
        for line in jsonl.read_text(encoding="utf-8").splitlines()[before:]:
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    summary = {
        "case": "c4",
        "page": page,
        "node": node,
        "task_succeeded": bool(ok),
        "jsonl": str(jsonl),
        "records_before": before,
        "records_after": after,
        "new_records": records,
        "ok": bool(ok and after > before),
    }
    session.finish(summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="c1",
                        help="c1 / c2 / c2neg / c3 / c4（逗号分隔可跑多个）")
    parser.add_argument(
        "--address",
        default=os.environ.get("ADB_SERIAL"),
        help="adb transport（模拟器序列号不写死：只从 --address 或环境变量 ADB_SERIAL 取）",
    )
    parser.add_argument("--adb", default=DEFAULT_ADB)
    parser.add_argument("--page", default="", help="c4 的商店页名（限时贸易所/异星灰域/罕见星尘区/镜像竞技/角斗场）")
    parser.add_argument("--from-dialog", action="store_true",
                        help="c1：屏幕已有「确认退出？」时跳过首次 BACK")
    parser.add_argument("--full-c3", action="store_true",
                        help="不覆盖 next（会继续进主线页，可能消耗资源）")
    args = parser.parse_args()
    if not args.address:
        parser.error(
            "缺少 --address / ADB_SERIAL：模拟器序列号不写死在脚本里，"
            "请显式传 --address emulator-5556 或设环境变量 ADB_SERIAL"
        )
    summary_all = {}
    for case in [c.strip() for c in args.only.split(",") if c.strip()]:
        session = Session(args.adb, args.address, case)
        if case == "c1":
            summary_all[case] = case_c1(session, args.from_dialog)
        elif case == "c2":
            summary_all[case] = case_c2(session)
        elif case == "c2neg":
            summary_all[case] = case_c2neg(session)
        elif case == "c3":
            summary_all[case] = case_c3(session)
        elif case == "c4":
            summary_all[case] = case_c4(session, args.page)
        else:
            raise SystemExit("未知 case：%s" % case)
    print("ALL_DONE " + json.dumps({k: v.get("ok") for k, v in summary_all.items()}, ensure_ascii=False))
    return 0 if all(v.get("ok") for v in summary_all.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
