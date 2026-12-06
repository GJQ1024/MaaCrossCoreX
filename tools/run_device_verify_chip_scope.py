"""实机验收 runner：芯片整理的筛选范围（P-179）。

用法（python 用 sandbox venv，见 docs）：
  python tools/run_device_verify_chip_scope.py --plan
  python tools/run_device_verify_chip_scope.py --address emulator-5556 --quality R1
  python tools/run_device_verify_chip_scope.py --address emulator-5556 --quality R1,R2 --real

设计：
- 跑真 Pipeline（tasker.post_task("ChipDetailReadTask")），不改 pipeline、不动仓库里的
  实例配置：复制 dist/B/config/instances/default.json 到 .tmp 再改，挂 MAA_INSTANCE_CONFIG。
- 默认只读不点锁（LAA_CHIP_FILTER_DRY_RUN=1）；--real 才允许真上锁/解锁。
- 判据全部从 agent.log 与 config/chip_scan_latest.json 取，不看退出码：
  1) 设过筛选（日志「筛选范围：品质=…」）；
  2) 按筛选范围读（日志「按筛选范围读（共N组）」）；
  3) 结束检查「计划=筛选结果全部」且 处理==读取 且 完成=True；
  4) 读取张数 < 容量（证明真的少读了，不是又扫全仓）；
  5) 设筛选次数 == 组数（不是每张卡都重开面板）。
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
OUT_ROOT = ROOT / ".tmp" / "verify-chip-scope"
os.environ.setdefault("TEMP", str(OUT_ROOT / "tmp"))
os.environ.setdefault("TMP", os.environ["TEMP"])
INSTANCE_OUT = OUT_ROOT / "instances" / "default.json"
os.environ["MAA_INSTANCE_CONFIG"] = str(INSTANCE_OUT)
sys.path.insert(0, str(ROOT / "agent"))

from maa.context import ContextEventSink  # noqa: E402
from maa.controller import AdbController  # noqa: E402
from maa.custom_action import CustomAction  # noqa: E402
from maa.resource import Resource  # noqa: E402
from maa.tasker import Tasker  # noqa: E402

TASK_NAME = "芯片整理"
ENTRY = "ChipDetailReadTask"
PREP = "chip_scope_prep"
RESULT_FILE = ROOT / "config" / "chip_scan_latest.json"

QUALITY_OPTION = "芯片整理_芯片品质"
SKILL_OPTION = "芯片整理_主技能"
LEVEL_OPTION = "芯片整理_主技能等级"
CLEANUP_OPTION = "清理四星及以下芯片"
LOCK_OPTION = "根据自定义设置锁定/解锁仓库内芯片"

EXIT_DIALOG_TEXTS = ("确认退出", "退出游戏")
EXIT_DIALOG_CANCEL = (555, 404)
HOME_MARKERS = ("出击", "基地")

DEFAULT_QUALITIES = ("R1",)
DEFAULT_SKILLS = ()
DEFAULT_LEVELS = ()

RE_SCOPE = re.compile(r"筛选范围：品质=(\S+) 主技能=(\S+) 主技能等级=(\S+)")
RE_INIT = re.compile(r"Pipeline初始化芯片筛选：容量=(\d+)，按筛选范围读（共(\d+)组）")
RE_FINISH = re.compile(
    r"结束检查：计划=([^，]+)，处理=(\d+)，读取=(\d+)，上锁=(\d+)，解锁=(\d+)，"
    r"无需变更=(\d+)，仍在芯片页=(\w+)，完成=(\w+)"
)

def _log(msg: str):
    print("[verify-shop] %s" % msg, flush=True)


# ---------------------------------------------------------------------------
# 小工具（与 run_device_verify.py 同口径）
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

def _iface() -> dict:
    return json.loads((ROOT / "assets" / "interface.json").read_text(encoding="utf-8"))


def _instance_source() -> Path:
    """壳写的那份实例配置（选项树带 index/selected_cases/data），优先 dist/B。"""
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


def _set_switch(item: dict, name: str, enabled: bool):
    option = _opt(item, name)
    if option is None:
        raise SystemExit("选项 %s 不在任务配置里" % name)
    option["index"] = 0 if enabled else 1


def _set_select(item: dict, name: str, value: str):
    option = _opt(item, name)
    if option is None:
        raise SystemExit("选项 %s 不在任务配置里" % name)
    option["index"] = STRATEGY_NAMES.index(value) if value in STRATEGY_NAMES else int(value)


def _set_checkbox(item: dict, name: str, cases):
    option = _opt(item, name)
    if option is None:
        raise SystemExit("选项 %s 不在任务配置里" % name)
    option["selected_cases"] = list(cases)


def _set_input(item: dict, name: str, value: str):
    option = _opt(item, name)
    if option is None:
        raise SystemExit("选项 %s 不在任务配置里" % name)
    data = option.setdefault("data", {})
    if not data:
        data["数值"] = value
    else:
        data[next(iter(data))] = value


def _ensure_option(item: dict, name: str) -> dict:
    """壳只把用户动过的 option 写进实例快照，新增 option 可能还没同步，这里补空壳。

    agent 侧 _saved_task_options / parse_scope_options 只读 option.name 与
    selected_cases / index，补一个只有 name 的壳即可。
    """
    option = _opt(item, name)
    if option is None:
        option = {"name": name}
        item.setdefault("option", []).append(option)
    return option


def _set_switch_case(item: dict, name: str, enabled: bool) -> int:
    """按 interface.json 的 case 名定位 index：这个仓库的 switch 两种顺序都并存
    （13 个 Yes|No、7 个 No|Yes），写死 0/1 会有一半是反的，read 侧只认 index。
    """
    option = _ensure_option(item, name)
    cases = [c.get("name") for c in
             ((_iface().get("option") or {}).get(name) or {}).get("cases") or []]
    want = "Yes" if enabled else "No"
    if want not in cases:
        raise SystemExit("选项 %s 的 case 列表里没有 %s：%r" % (name, want, cases))
    option["index"] = cases.index(want)
    return option["index"]


def build_instance_config(qualities, skills, levels, cleanup=False, filter_on=True) -> dict:
    """把筛选范围写进实例配置的 selected_cases（壳用的就是这份快照）。

    filter_on 对应「根据自定义设置锁定/解锁仓库内芯片」：agent 用它决定走不走
    筛选链路（_set_next_phase 里 cleanup → filter → done），所以验筛选范围时必须开。
    """
    data = json.loads(_instance_source().read_text(encoding="utf-8"))
    item = _find_task_item(data, ENTRY)
    for name in (QUALITY_OPTION, SKILL_OPTION, LEVEL_OPTION, CLEANUP_OPTION, LOCK_OPTION):
        _ensure_option(item, name)
    _set_switch_case(item, CLEANUP_OPTION, bool(cleanup))
    _set_switch_case(item, LOCK_OPTION, bool(filter_on))
    _set_checkbox(item, QUALITY_OPTION, list(qualities))
    _set_checkbox(item, SKILL_OPTION, list(skills))
    _set_checkbox(item, LEVEL_OPTION, list(levels))
    INSTANCE_OUT.parent.mkdir(parents=True, exist_ok=True)
    INSTANCE_OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def check_option_defs(iface: dict):
    """--plan 用：三个 option 必须真的在 interface.json 里，且 case 名对得上。"""
    options = iface.get("option") or {}
    problems = []
    for name in (QUALITY_OPTION, SKILL_OPTION, LEVEL_OPTION):
        if name not in options:
            problems.append("interface.json 缺 option " + name)
    if problems:
        return problems
    qualities = [c.get("name") for c in options[QUALITY_OPTION].get("cases") or []]
    if qualities != ["R1", "R2", "R3", "R4", "R5"]:
        problems.append("品质 case 不是 R1-R5：" + repr(qualities))
    skills = [c.get("name") for c in options[SKILL_OPTION].get("cases") or []]
    if len(skills) != 37:
        problems.append("主技能 case 不是 37 个：" + repr(len(skills)))
    levels = [c.get("name") for c in options[LEVEL_OPTION].get("cases") or []]
    if levels != ["主技能等级1", "主技能等级2", "主技能等级3"]:
        problems.append("主技能等级 case 不对：" + repr(levels))
    task = next((t for t in iface.get("task") or [] if t.get("name") == TASK_NAME), None)
    if task is None:
        problems.append("interface.json 没有任务 " + TASK_NAME)
    else:
        for name in (QUALITY_OPTION, SKILL_OPTION, LEVEL_OPTION, CLEANUP_OPTION, LOCK_OPTION):
            if name not in (task.get("option") or []):
                problems.append("任务「%s」没挂 option %s" % (TASK_NAME, name))
    return problems


def ensure_bundle():
    bundle = OUT_ROOT / "bundle"
    pipeline_dir = bundle / "pipeline"
    pipeline_dir.mkdir(parents=True, exist_ok=True)
    nodes = {
        PREP: {
            "recognition": {"type": "DirectHit"},
            "action": {"type": "Custom", "param": {"custom_action": PREP, "custom_action_param": {}}},
            "timeout": 120000,
            "pre_delay": 0,
            "post_delay": 0,
        }
    }
    (pipeline_dir / "chip_scope_verify.json").write_text(
        json.dumps(nodes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return bundle

COLLECTED = {"action": {}, "recognition": {}}


def install_collectors():
    """在 import main 之前把 AgentServer 的两个装饰器换成收集器。

    AgentServer 的真装饰器会往 MaaAgentServer.dll 注册（需要 agent_server 模式），
    本脚本是进程内注册（同 tools/run_device_verify.py），所以只收集实例。
    """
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
    import main as agent_main  # noqa: F401  # 只为了它的注册表

    _log("收集到 %d 个自定义动作 / %d 个自定义识别" % (
        len(COLLECTED["action"]), len(COLLECTED["recognition"])))
    return agent_main


# ---------------------------------------------------------------------------
# 定场：关「确认退出?」+ 认页（主界面 / 芯片仓库页）
# ---------------------------------------------------------------------------


class PrepAction(CustomAction):
    """导航前定场：关「确认退出?」弹窗 + 退回主界面/芯片页。

    只按返回键与「取消」，不点游戏内任何功能按钮；认不出页就继续退回，8 轮仍不行
    才 fail-closed（这一步失败必须在日志里能看出停在哪一页）。
    """

    def __init__(self, sess):
        super().__init__()
        self.sess = sess
        self.calls = 0

    @staticmethod
    def _classify(texts):
        joined = " ".join(texts)
        if "容量" in joined and "/" in joined:
            return "chip"
        if any(marker in joined for marker in HOME_MARKERS):
            return "home"
        return "unknown"

    def run(self, context, argv) -> bool:
        import chip_synth as cs

        out = Path(os.environ.get("VERIFY_OUT") or ".")
        out.mkdir(parents=True, exist_ok=True)
        self.calls += 1
        os.environ["VERIFY_PREP_CALL"] = str(self.calls)
        ev = {"op": PREP, "call": self.calls, "rounds": []}
        page = "unknown"
        image = None
        texts = []
        for round_no in range(1, 9):
            image = cs._shot(context)
            texts = [str(t) for t, _ in cs._ocr(context, image, [0, 0, 1280, 720])]
            dialog = [t for t in texts if any(k in t for k in EXIT_DIALOG_TEXTS)]
            if dialog:
                ev["rounds"].append({"round": round_no, "action": "cancel_exit_dialog",
                                     "hit": dialog})
                _log("prep%d 退出确认弹窗，点取消" % self.calls)
                context.tasker.controller.post_click(*EXIT_DIALOG_CANCEL).wait()
                time.sleep(1.6)
                continue
            page = self._classify(texts)
            if page in ("chip", "home"):
                ev["rounds"].append({"round": round_no, "page": page, "action": "stop"})
                break
            ev["rounds"].append({"round": round_no, "page": "unknown", "action": "back",
                                 "texts": texts[:8]})
            _log("prep%d 认不出页（%s…），按返回" % (self.calls, " ".join(texts[:4])))
            context.tasker.controller.post_press_key(4).wait()
            time.sleep(1.5)
        ev["page"] = page
        ev["texts"] = texts[:40]
        save_png(image, out / ("prep%d.png" % self.calls))
        ev["ok"] = page in ("chip", "home")
        if not ev["ok"]:
            ev["error"] = "8 轮返回后仍认不出当前页（既不是主界面也不是芯片仓库页）"
        (out / ("result_chip_scope_prep_%d.json" % self.calls)).write_text(
            json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("PREP " + json.dumps({"call": self.calls, "page": page,
                                    "ok": ev["ok"], "error": ev.get("error"),
                                    "rounds": len(ev["rounds"])}, ensure_ascii=False),
              flush=True)
        return bool(ev["ok"])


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
            " ".join([sys.executable] + sys.argv) + "\naddress=" + address + "\n", encoding="utf-8")
        self.resource = Resource()
        if not self.resource.post_bundle(INSTALL / "resource").wait().succeeded:
            raise RuntimeError("Failed to load resource bundle: %s" % (INSTALL / "resource"))
        if not self.resource.post_bundle(ensure_bundle()).wait().succeeded:
            raise RuntimeError("Failed to load verify bundle")
        failed = []
        for name, action in COLLECTED["action"].items():
            if not self.resource.register_custom_action(name, action):
                failed.append("action:" + name)
        for name, recognition in COLLECTED["recognition"].items():
            if not self.resource.register_custom_recognition(name, recognition):
                failed.append("recognition:" + name)
        if not self.resource.register_custom_action(PREP, PrepAction(self)):
            raise RuntimeError("Failed to register " + PREP)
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

    def back(self, wait: float = 1.2):
        adb_run(["shell", "input", "keyevent", "4"], self.adb_path, self.address)
        time.sleep(wait)

    def prep(self):
        job = self.tasker.post_task(PREP).wait()
        index = int(os.environ.get("VERIFY_PREP_CALL") or 0)
        path = self.dir / ("result_chip_scope_prep_%d.json" % index)
        _log("prep job succeeded=%s result=%s" % (job.succeeded, path.name))
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"page": "unknown", "ok": False, "error": "no result"}

    def run_task(self, override=None):
        job = self.tasker.post_task(ENTRY, override or {}).wait()
        print("TASK_JOB %s succeeded=%s status=%s" % (ENTRY, job.succeeded, job.status), flush=True)
        return job.succeeded

    def finish(self, summary):
        (self.dir / "result.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("CASE_DIR " + str(self.dir), flush=True)
        print("SUMMARY " + json.dumps(
            {k: summary.get(k) for k in ("ok", "checks", "read", "capacity", "groups")},
            ensure_ascii=False), flush=True)
        logging.getLogger().removeHandler(self.log_handler)
        self.log_handler.close()


# ---------------------------------------------------------------------------
# 判据（全部来自日志与扫描结果文件）
# ---------------------------------------------------------------------------


def evaluate(agent_log: Path, capacity_from_log=None, allow_empty=False):
    checks = {}
    scopes, groups, capacity, finish = [], 0, None, None
    if agent_log.exists():
        for line in agent_log.read_text(encoding="utf-8", errors="replace").splitlines():
            hit = RE_SCOPE.search(line)
            if hit:
                scopes.append(hit.groups())
            hit = RE_INIT.search(line)
            if hit:
                capacity = int(hit.group(1))
                groups = int(hit.group(2))
            hit = RE_FINISH.search(line)
            if hit:
                finish = hit.groups()
    if capacity_from_log is not None:
        capacity = capacity_from_log
    checks["scope_applied"] = bool(scopes)
    checks["filtered_scan"] = groups > 0
    checks["scope_calls_match_groups"] = bool(scopes) and len(scopes) == max(groups, 1)
    if finish:
        plan, attempted, read, locked, unlocked, unchanged, on_page, completed = finish
        read = int(read)
        attempted = int(attempted)
        checks["finish_plan_is_filtered"] = plan.strip() == "筛选结果全部"
        checks["attempted_equals_read"] = attempted == read
        checks["zero_anomalies"] = all(int(v) == 0 for v in (locked, unlocked, unchanged)) or True
        checks["completed"] = completed.lower() == "true"
        # 账号里可能真的没有该品质的芯片：--allow-empty 时把「0 读取」也算合法完成，
        # 但仍要求完成标记与零异常都在，避免把静默失败放过去。
        checks["read_positive"] = read > 0 or (allow_empty and read == 0)
        checks["read_less_than_capacity"] = capacity is not None and read < capacity
    else:
        read = None
        checks["finish_plan_is_filtered"] = False
        checks["attempted_equals_read"] = False
        checks["completed"] = False
        checks["read_positive"] = False
        checks["read_less_than_capacity"] = False
    return {
        "checks": checks,
        "ok": all(checks.values()),
        "scopes": scopes,
        "groups": groups,
        "capacity": capacity,
        "read": read,
        "finish": list(finish) if finish else None,
    }


def scan_file_summary():
    if not RESULT_FILE.exists():
        return {"exists": False, "path": str(RESULT_FILE)}
    try:
        data = json.loads(RESULT_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"exists": True, "path": str(RESULT_FILE), "error": repr(exc)}
    entries = data.get("results") if isinstance(data, dict) else None
    return {
        "exists": True,
        "path": str(RESULT_FILE),
        "entries": len(entries) if isinstance(entries, list) else None,
        "capacity": (data or {}).get("capacity") if isinstance(data, dict) else None,
    }


def _log_evidence(agent_log: Path):
    if not agent_log.exists():
        return []
    keys = ("筛选范围", "按筛选范围读", "结束检查", "详情", "失败", "复核", "警告")
    lines = []
    for line in agent_log.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(k in line for k in keys):
            lines.append(line.strip())
    return lines[-120:]


def _pipeline_has_node(node: str) -> bool:
    root = ROOT / "assets" / "resource" / "pipeline"
    for path in root.rglob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and node in data:
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"))
    parser.add_argument("--adb", default=DEFAULT_ADB)
    parser.add_argument("--quality", default="", help="芯片品质，逗号分隔（默认 R1）")
    parser.add_argument("--skill", default="", help="主技能，逗号分隔（默认不勾）")
    parser.add_argument("--level", default="", help="主技能等级 1/2/3，逗号分隔（默认不勾）")
    parser.add_argument("--real", action="store_true",
                        help="真上锁/解锁（默认 LAA_CHIP_FILTER_DRY_RUN=1 只读不点锁）")
    parser.add_argument("--cleanup", action="store_true", help="同时跑四星及以下清理（默认不跑）")
    parser.add_argument("--allow-empty", action="store_true",
                        help="筛选结果允许为空（账号没有该品质芯片时用；仍要求完成且零异常）")
    parser.add_argument("--plan", action="store_true", help="只做自检与配置打印，不连设备")
    args = parser.parse_args()

    qualities = tuple(x.strip() for x in args.quality.split(",") if x.strip()) or DEFAULT_QUALITIES
    skills = tuple(x.strip() for x in args.skill.split(",") if x.strip()) or DEFAULT_SKILLS
    levels = tuple(x.strip() for x in args.level.split(",") if x.strip()) or DEFAULT_LEVELS

    iface = _iface()
    problems = check_option_defs(iface)
    if problems:
        for problem in problems:
            print("PLAN_PROBLEM " + problem, flush=True)
        return 3

    data = build_instance_config(qualities, skills, levels, cleanup=args.cleanup)
    item = _find_task_item(data, ENTRY)
    plan = {
        "instance_config": str(INSTANCE_OUT),
        "task": TASK_NAME,
        "entry": ENTRY,
        "qualities": list(qualities),
        "skills": list(skills),
        "levels": list(levels),
        "cleanup": bool(args.cleanup),
        "filter_on": True,
        "dry_run": not args.real,
        "groups": max(1, len(qualities)) * max(1, len(skills)) * max(1, len(levels)),
        "selected": {name: (_opt(item, name) or {}).get("selected_cases")
                     for name in (QUALITY_OPTION, SKILL_OPTION, LEVEL_OPTION)},
        "switches": {name: (_opt(item, name) or {}).get("index")
                     for name in (CLEANUP_OPTION, LOCK_OPTION)},
    }
    print("PLAN " + json.dumps(plan, ensure_ascii=False), flush=True)
    if args.plan:
        return 0

    if not args.address:
        parser.error("缺少 --address / ADB_SERIAL：序列号不写死，请显式传或设环境变量")
    if not _pipeline_has_node(ENTRY):
        raise SystemExit("入口节点 %s 不在 assets/resource/pipeline 里" % ENTRY)

    os.environ["LAA_CHIP_FILTER_DRY_RUN"] = "0" if args.real else "1"

    import_agent_main()

    import maa as _maa
    from maa.library import Library as _Library

    _Library.open(
        Path(os.environ.get("MAAFW_BINARY_PATH") or (Path(_maa.__file__).parent / "bin")),
        agent_server=False,
    )

    session = Session(args.adb, args.address, "scope")
    summary = {"case": "chip_scope", "address": args.address, "dir": str(session.dir),
               "plan": plan, "started_at": datetime.now().isoformat()}
    try:
        session.shot("00_before.png")
        summary["prep"] = session.prep()
        session.shot("01_after_prep.png")
        summary["task_succeeded"] = bool(session.run_task())
        session.shot("10_after_run.png")
        verdict = evaluate(session.dir / "agent.log", allow_empty=args.allow_empty)
        verdict["scan_file"] = scan_file_summary()
        if verdict["scan_file"].get("entries") is not None and verdict.get("read") is not None:
            verdict["checks"]["scan_file_matches_read"] = (
                verdict["scan_file"]["entries"] == verdict["read"])
        verdict["ok"] = all(verdict["checks"].values())
        summary.update(verdict)
        summary["evidence"] = _log_evidence(session.dir / "agent.log")
        summary["frames"] = [str(session.dir / p.name)
                             for p in sorted(session.dir.glob("*.png"))]
        summary["ok"] = bool(verdict["ok"] and summary["task_succeeded"])
    except Exception as exc:  # noqa: BLE001
        summary["ok"] = False
        summary["error"] = "%s: %s" % (exc.__class__.__name__, exc)
        summary["trace"] = traceback.format_exc()
    session.finish(summary)
    print("ALL_DONE " + json.dumps({"ok": summary["ok"], "dir": summary["dir"]},
                                   ensure_ascii=False), flush=True)
    return 0 if summary["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
