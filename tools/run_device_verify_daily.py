"""实机验收 runner：每日探索「消耗完体力」不再点次数（P-198）。

用法（python 用 sandbox venv，见 docs）：
  python tools/run_device_verify_daily.py --plan
  python tools/run_device_verify_daily.py --address emulator-5556
  python tools/run_device_verify_daily.py --address emulator-5556 --floor 5 --stage 荒墟拾遗（遗余之谱）

设计：
- 跑真 Pipeline（tasker.post_task("出击任务列表", override)），不做 dry-run：
  只有真跑才会开局、才会打开扫荡弹窗、才读得到「现在/扫荡后」。
- 选项 → 实例配置：agent 侧读 config/instances/*.json 的 selected_cases/index/data，
  这里复制 dist/B/config/instances/default.json 到 .tmp/verify-daily/instances/ 再按命令行改，
  并挂到 MAA_INSTANCE_CONFIG（不改仓库里的原文件）。
- 选项 → pipeline_override：壳平时算，脱离壳必须自己算（同 run_device_verify_shop.py）。
- 定场：自愈到主界面（关「确认退出?」、必要时按返回），再交给任务自己的导航。
- 判据（P-198）：agent.log 出现「扫荡次数沿用弹窗默认」且带「（未点增减键）」，
  次数 × 单次消耗 == 本次消耗体力；任务成功、零失败节点。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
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

if os.environ.get("MAAFW_BINARY_PATH") == DEFAULT_BIN:
    os.environ.pop("MAAFW_BINARY_PATH", None)
OUT_ROOT = ROOT / ".tmp" / "verify-daily"
os.environ.setdefault("TEMP", str(OUT_ROOT / "tmp"))
os.environ.setdefault("TMP", os.environ["TEMP"])
INSTANCE_OUT = OUT_ROOT / "instances" / "default.json"
os.environ["MAA_INSTANCE_CONFIG"] = str(INSTANCE_OUT)
sys.path.insert(0, str(ROOT / "agent"))

from maa.context import ContextEventSink  # noqa: E402
from maa.controller import AdbController  # noqa: E402
from maa.custom_action import CustomAction  # noqa: E402
from maa.custom_recognition import CustomRecognition  # noqa: E402
from maa.resource import Resource  # noqa: E402
from maa.tasker import Tasker  # noqa: E402

TASK_NAME = "每日探索"
ENTRY = "出击任务列表"
PREP = "daily_verify_prep"

DEFAULT_STAGE = "荒墟拾遗（遗余之谱）"
DEFAULT_FLOOR = "5"
DEFAULT_MODE = "消耗完体力"

FLOOR_OPTION = "第几层（1-5）"
STAGE_OPTION = "关卡选择"
MODE_OPTION = "体力消耗方式"
BONUS_OPTION = "每日探索掉落加成"
POTION_OPTION = "每日探索_使用体力药-消耗完"

RE_DEFAULT_COUNT = re.compile(
    r"扫荡次数沿用弹窗默认：现在=(\d+)，扫荡后=(\d+)，单次消耗=(\d+)，次数=(\d+)，本次消耗体力=(\d+)（未点增减键）"
)
RE_CLICK_KEYS = re.compile(r"(点减号|点加号|扫荡次数归位|补点到)")


def _log(msg: str):
    print("[verify-daily] %s" % msg, flush=True)


# ---------------------------------------------------------------------------
# 小工具（与 run_device_verify_shop.py 同口径）
# ---------------------------------------------------------------------------

def save_png(image, path: Path):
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
# 选项 → 实例配置 / pipeline_override
# ---------------------------------------------------------------------------

def _iface() -> dict:
    return json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8"))


def _instance_source() -> Path:
    for candidate in (
        ROOT / "dist" / "B" / "config" / "instances" / "default.json",
        ROOT / "config" / "instances" / "default.json",
        INSTALL / "config" / "instances" / "default.json",
    ):
        if candidate.is_file():
            return candidate
    raise SystemExit("找不到实例配置（dist/B/config/instances/default.json 等都没了）")


def _find_task_item(data: dict, entry: str) -> dict:
    for item in data.get("TaskItems", []):
        if item.get("entry") == entry or item.get("name") == entry:
            return item
    raise SystemExit("实例配置里没有任务 %s" % entry)


def _opt(item: dict, name: str):
    for option in item.get("option", []):
        if option.get("name") == name:
            return option
        found = _find_sub(option, name)
        if found is not None:
            return found
    return None


def _find_sub(option: dict, name: str):
    for sub in option.get("sub_options") or []:
        if sub.get("name") == name:
            return sub
        found = _find_sub(sub, name)
        if found is not None:
            return found
    return None


def _ensure_option(item: dict, name: str) -> dict:
    """实例快照可能落后于 interface.json（壳下次启动才补），缺就补一个空壳。"""
    option = _opt(item, name)
    if option is None:
        option = {"name": name}
        item.setdefault("option", []).append(option)
    return option


def _option_cases(iface_options: dict, name: str):
    return [c.get("name") for c in (iface_options.get(name) or {}).get("cases") or []]


def _set_case_index(item: dict, iface_options: dict, name: str, case: str, default: str = ""):
    option = _ensure_option(item, name)
    names = _option_cases(iface_options, name)
    if not names:
        if default:
            return
        raise SystemExit("选项 %s 在 interface.json 里没有 cases" % name)
    if case not in names:
        if default and case == "":
            case = default
        else:
            raise SystemExit("选项 %s 没有 case %s（可选：%s）" % (name, case, " / ".join(names)))
    option["index"] = names.index(case)
    return case


def build_instance_config(stage: str, floor: str, mode: str, potion: str = "不使用"):
    data = json.loads(_instance_source().read_text(encoding="utf-8"))
    iface_options = _iface().get("option") or {}
    item = _find_task_item(data, ENTRY)

    _set_case_index(item, iface_options, STAGE_OPTION, stage)
    _set_case_index(item, iface_options, FLOOR_OPTION, "第%s层" % floor if floor else "不选择-默认打最高")
    _set_case_index(item, iface_options, MODE_OPTION, mode)
    _set_case_index(item, iface_options, BONUS_OPTION, "Yes")
    if mode == "消耗完体力":
        _set_case_index(item, iface_options, POTION_OPTION, potion)

    INSTANCE_OUT.parent.mkdir(parents=True, exist_ok=True)
    INSTANCE_OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def _selected_case_names(option_def: dict, value: dict):
    """按壳的口径算「这个选项选中了哪几个 case 名」。"""
    kind = option_def.get("type")
    cases = option_def.get("cases") or []
    names = [c.get("name") for c in cases]
    if kind == "checkbox":
        selected = value.get("selected_cases")
        if isinstance(selected, list):
            return [str(x) for x in selected]
        indices = value.get("index")
        if isinstance(indices, list):
            return [names[i] for i in indices if isinstance(i, int) and 0 <= i < len(names)]
        default = option_def.get("default_case") or []
        return [str(x) for x in default] if isinstance(default, list) else []
    if kind in ("switch", "select"):
        selected = value.get("selected_case")
        if isinstance(selected, str) and selected in names:
            return [selected]
        try:
            index = int(value.get("index"))
        except (TypeError, ValueError):
            index = None
        if index is not None and 0 <= index < len(names):
            return [names[index]]
        default = option_def.get("default_case")
        return [str(default)] if isinstance(default, str) else []
    return []


def collect_overrides(task_item: dict, iface_options: dict) -> dict:
    """递归合并被选中 case 的 pipeline_override（关卡/体力方式靠它锁死节点开关）。"""
    merged: dict = {}

    def walk(items):
        for item in items or []:
            name = item.get("name")
            option_def = iface_options.get(name) or {}
            chosen = _selected_case_names(option_def, item)
            for case in option_def.get("cases") or []:
                if case.get("name") not in chosen:
                    continue
                for node, patch in (case.get("pipeline_override") or {}).items():
                    target = merged.setdefault(node, {})
                    if isinstance(patch, dict):
                        target.update(patch)
                walk_sub(case.get("option"))
            for sub in item.get("sub_options") or []:
                walk([sub])

    def walk_sub(refs):
        for sub in refs or []:
            if isinstance(sub, str):
                sub = {"name": sub}
            walk([sub])

    walk(task_item.get("option"))
    return merged


# ---------------------------------------------------------------------------
# 定场动作：自愈到主界面
# ---------------------------------------------------------------------------

EXIT_DIALOG_TEXTS = ("确认退出", "退出游戏")
EXIT_DIALOG_CANCEL = (555, 404)
STANDBY_WEEKDAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
HOME_MARKERS = ("出击", "基地")
# 任务页（日常/周常）底栏与主界面同名同位置，「出击」「基地」都在，单靠 HOME_MARKERS 会把它判成主界面，
# 于是 领奖_确认主界面进每日（OCR 补给站 + anchor 主界面）必然失败（2026-11-25 20:27 实机）。
TASK_PAGE_MARKERS = ("日常", "周常")


class DailyPrepAction(CustomAction):
    """把界面弄回主界面；只按返回/点取消，不动任何奖励。"""

    def run(self, context, argv) -> bool:
        out = Path(os.environ.get("VERIFY_OUT") or ".")
        out.mkdir(parents=True, exist_ok=True)
        call = int(os.environ.get("VERIFY_PREP_CALL") or 0) + 1
        os.environ["VERIFY_PREP_CALL"] = str(call)
        import chip_synth as cs

        record = {"call": call, "rounds": [], "page": "unknown", "texts": []}

        def classify(texts):
            joined = " ".join(texts)
            if all(m in joined for m in TASK_PAGE_MARKERS):
                return "task"
            if any(m in joined for m in HOME_MARKERS):
                return "home"
            if "每日探索" in joined and "资源采集" in joined:
                return "daily"
            if "扫荡" in joined and "现在" in joined:
                return "sweep"
            if any(day in joined.upper() for day in STANDBY_WEEKDAYS):
                return "standby"
            return "unknown"

        for round_no in range(1, 9):
            image = cs._shot(context)
            texts = [str(t) for t, _ in cs._ocr(context, image, [0, 0, 1280, 720])]
            page = classify(texts)
            hit = [t for t in texts if any(m in t for m in EXIT_DIALOG_TEXTS)]
            record["rounds"].append({"round": round_no, "page": page, "dialog": hit})
            record["texts"] = texts
            save_png(image, out / ("prep%d_round%d_%s.png" % (call, round_no, page)))
            if hit:
                _log("prep%d 发现「确认退出?」，点取消 %s" % (call, EXIT_DIALOG_CANCEL))
                context.tasker.controller.post_click(*EXIT_DIALOG_CANCEL).wait()
                time.sleep(1.6)
                continue
            if page == "standby":
                _log("prep%d round%d 设备在待机画面，点屏幕唤醒" % (call, round_no))
                context.tasker.controller.post_click(640, 360).wait()
                time.sleep(2.0)
                continue
            if page == "home":
                record["page"] = "home"
                break
            _log("prep%d round%d page=%s，按返回" % (call, round_no, page))
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(1.5)

        record["ok"] = record["page"] == "home"
        (out / ("result_prep_%d.json" % call)).write_text(
            json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print("PREP " + json.dumps({"call": call, "page": record["page"], "ok": record["ok"]},
                                   ensure_ascii=False), flush=True)
        return True


def ensure_bundle():
    bundle = OUT_ROOT / "bundle"
    pipeline_dir = bundle / "pipeline"
    pipeline_dir.mkdir(parents=True, exist_ok=True)
    nodes = {
        PREP: {
            "recognition": {"type": "DirectHit"},
            "action": {
                "type": "Custom",
                "param": {"custom_action": PREP, "custom_action_param": {}},
            },
            "timeout": 120000,
            "pre_delay": 0,
            "post_delay": 0,
        }
    }
    (pipeline_dir / "daily_verify.json").write_text(
        json.dumps(nodes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return bundle


# ---------------------------------------------------------------------------
# 注册：把 agent/main.py 的真实注册表搬到自建 Resource
# ---------------------------------------------------------------------------

COLLECTED = {"action": {}, "recognition": {}}


def install_collectors():
    from maa.agent.agent_server import AgentServer

    def collect_action(name):
        def wrapper(cls):
            try:
                COLLECTED["action"][name] = cls()
            except Exception as exc:  # noqa: BLE001
                _log("构造动作 %s 失败（跳过）：%s" % (name, exc))
            return cls

        return wrapper

    def collect_recognition(name):
        def wrapper(cls):
            try:
                COLLECTED["recognition"][name] = cls()
            except Exception as exc:  # noqa: BLE001
                _log("构造识别器 %s 失败（跳过）：%s" % (name, exc))
            return cls

        return wrapper

    AgentServer.custom_action = staticmethod(collect_action)
    AgentServer.custom_recognition = staticmethod(collect_recognition)


def import_agent_main():
    import bootstrap

    bootstrap.prepare_runtime = lambda *a, **k: None
    bootstrap.ensure_dependencies = lambda *a, **k: None
    install_collectors()
    import main as agent_main  # noqa: F401

    _log("收集到 %d 个自定义动作 / %d 个自定义识别" % (
        len(COLLECTED["action"]), len(COLLECTED["recognition"])))
    return agent_main


class _ProbeRecognition(CustomRecognition):
    """只记录调用与结果，不改行为。"""

    def __init__(self, name, inner, path):
        super().__init__()
        self._name = name
        self._inner = inner
        self._path = path

    def analyze(self, context, argv):
        param = getattr(argv, "custom_recognition_param", None)
        try:
            result = self._inner.analyze(context, argv)
        except BaseException as exc:  # noqa: BLE001
            _probe_write(self._path, self._name, param, "EXC:%r" % (exc,))
            raise
        _probe_write(self._path, self._name, param, "HIT" if result is not None else "None")
        return result


def _probe_write(path, name, param, verdict):
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s %s param=%r -> %s\n" % (
                datetime.now().strftime("%H:%M:%S.%f")[:-3], name, param, verdict))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# session
# ---------------------------------------------------------------------------

class Session:
    def __init__(self, adb_path: str, address: str, case: str):
        self.adb_path = adb_path
        self.address = address
        self.dir = OUT_ROOT / "cases" / case / datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_handler = attach_log(self.dir)
        self.events = EventSink(self.dir / "events.log")
        os.environ["VERIFY_OUT"] = str(self.dir)
        os.environ["VERIFY_PREP_CALL"] = "0"
        (self.dir / "cmd.txt").write_text(
            " ".join([sys.executable] + sys.argv) + "\naddress=" + address + "\n",
            encoding="utf-8",
        )
        self.resource = Resource()
        if not self.resource.post_bundle(INSTALL / "resource").wait().succeeded:
            raise RuntimeError("Failed to load resource bundle: %s" % (INSTALL / "resource"))
        if not self.resource.post_bundle(ensure_bundle()).wait().succeeded:
            raise RuntimeError("Failed to load verify bundle")
        failed = []
        for name, action in COLLECTED["action"].items():
            if not self.resource.register_custom_action(name, action):
                failed.append("action:" + name)
        self.probe_path = str(self.dir / "rec_probe.log")
        for name, recognition in COLLECTED["recognition"].items():
            wrapped = _ProbeRecognition(name, recognition, self.probe_path)
            if not self.resource.register_custom_recognition(name, wrapped):
                failed.append("recognition:" + name)
        if not self.resource.register_custom_action(PREP, DailyPrepAction()):
            raise RuntimeError("Failed to register %s" % PREP)
        if failed:
            _log("注册失败（%d）：%s" % (len(failed), ", ".join(failed[:10])))
        self.controller = AdbController(adb_path, address)
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError("Failed to connect ADB controller %s" % address)
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller) or not self.tasker.inited:
            raise RuntimeError("Failed to init Maa tasker")
        self.tasker.add_context_sink(self.events)
        Tasker.set_log_dir(Path(os.environ["TEMP"]) / "maa-log")

    def shot(self, name: str):
        return adb_shot(self.dir / name, self.adb_path, self.address)

    def prep(self):
        job = self.tasker.post_task(PREP).wait()
        index = int(os.environ.get("VERIFY_PREP_CALL") or 0)
        path = self.dir / ("result_prep_%d.json" % index)
        _log("prep job succeeded=%s result=%s" % (job.succeeded, path.name))
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"page": "unknown", "ok": False, "error": "no result"}

    def run_task(self, entry: str, override=None):
        job = self.tasker.post_task(entry, override or {}).wait()
        print("TASK_JOB %s succeeded=%s status=%s" % (entry, job.succeeded, job.status), flush=True)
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
# 证据与判据
# ---------------------------------------------------------------------------

def daily_evidence(session: Session):
    path = session.dir / "agent.log"
    if not path.exists():
        return []
    keys = ("扫荡次数", "未点增减键", "体力", "扫荡", "次数")
    lines = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(k in line for k in keys):
            lines.append(line.strip())
    return lines[-120:]


def evaluate(agent_log: str, events, task_succeeded: bool) -> dict:
    text = agent_log or ""
    hits = [m for m in RE_DEFAULT_COUNT.finditer(text)]
    logs = {}
    if hits:
        now, after, cost, count, spent = (int(x) for x in hits[-1].groups())
        logs = {"now": now, "after": after, "cost": cost, "count": count, "spent": spent}
    failed_nodes = [ln for ln in events if "Failed" in ln]
    checks = {
        "task_succeeded": bool(task_succeeded),
        "log_default_count": bool(hits),
        "log_says_no_keys": "（未点增减键）" in text,
        "no_key_click_logs": not RE_CLICK_KEYS.search(text),
        "count_matches_spent": bool(logs) and logs["spent"] == logs["count"] * logs["cost"],
        "zero_failed_nodes": not failed_nodes,
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "sweep": logs,
        "failed_nodes": failed_nodes[-10:],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"),
                        help="adb transport（不写死序列号：--address 或 ADB_SERIAL）")
    parser.add_argument("--adb", default=DEFAULT_ADB)
    parser.add_argument("--stage", default=DEFAULT_STAGE, help="关卡选择 case（默认 %s）" % DEFAULT_STAGE)
    parser.add_argument("--floor", default=DEFAULT_FLOOR, help="第几层（默认 5）")
    parser.add_argument("--mode", default=DEFAULT_MODE, help="体力消耗方式（默认 消耗完体力）")
    parser.add_argument("--potion", default="不使用", help="体力药（默认 不使用）")
    parser.add_argument("--plan", action="store_true", help="只打印实例配置与 override，不连设备")
    args = parser.parse_args()

    iface = _iface()
    iface_options = iface.get("option") or {}
    data = build_instance_config(args.stage, args.floor, args.mode, args.potion)
    item = _find_task_item(data, ENTRY)
    override = collect_overrides(item, iface_options)
    plan = {
        "instance_config": str(INSTANCE_OUT),
        "task": TASK_NAME,
        "entry": ENTRY,
        "stage": args.stage,
        "floor": args.floor,
        "mode": args.mode,
        "potion": args.potion,
        "override_nodes": sorted(override.keys()),
        "selected": {
            name: _selected_case_names(iface_options.get(name) or {}, _opt(item, name) or {})
            for name in (STAGE_OPTION, FLOOR_OPTION, MODE_OPTION, BONUS_OPTION, POTION_OPTION)
        },
    }
    print("PLAN " + json.dumps(plan, ensure_ascii=False), flush=True)
    if args.plan:
        return 0

    if not args.address:
        parser.error("缺少 --address / ADB_SERIAL：模拟器序列号不写死，请显式传")

    import_agent_main()

    import maa as _maa
    from maa.library import Library as _Library

    _Library.open(
        Path(os.environ.get("MAAFW_BINARY_PATH") or (Path(_maa.__file__).parent / "bin")),
        agent_server=False,
    )

    session = Session(args.adb, args.address, "daily")
    summary = {"task": TASK_NAME, "entry": ENTRY, "stage": args.stage, "floor": args.floor,
               "mode": args.mode}
    try:
        summary["prep_before"] = session.prep()
        session.shot("00_before.png")
        summary["task_succeeded"] = session.run_task(ENTRY, override)
        session.shot("01_after.png")
        summary["prep_after"] = session.prep()
    except Exception as exc:  # noqa: BLE001
        summary["error"] = "%s: %s" % (exc.__class__.__name__, exc)
        summary["trace"] = traceback.format_exc()
    finally:
        log_text = ""
        log_path = session.dir / "agent.log"
        if log_path.exists():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
        verdict = evaluate(log_text, session.events.lines, summary.get("task_succeeded"))
        summary.update(verdict)
        summary["evidence"] = daily_evidence(session)
        summary["events_tail"] = session.events.lines[-40:]
        session.finish(summary)
    return 0 if summary.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
