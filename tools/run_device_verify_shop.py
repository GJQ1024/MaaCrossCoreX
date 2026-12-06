"""实机验收 runner：商店购买线（P-168 限时贸易 / P-169 异星灰域 / P-171 镜像竞技）。

用法（python 用 sandbox venv，见 docs）：
  python tools/run_device_verify_shop.py --plan
  python tools/run_device_verify_shop.py --address emulator-5556 --store all
  python tools/run_device_verify_shop.py --address emulator-5556 --store alien
  python tools/run_device_verify_shop.py --address emulator-5556 --store mirror --mirror 星币x500

设计：
- 跑真 Pipeline（tasker.post_task(entry, override)），不走 dry_run；买到的就是页面上读到的。
- 购买项全部由命令行显式给出，默认最省：限时贸易=素材 1 件（下限 200000），
  异星灰域=数据协议（10），镜像竞技=星币x500（100 演习积分）。
- 选项 → 实例配置：agent 侧读 config/instances/*.json 的 selected_cases/index/data，
  这里复制 dist/B/config/instances/default.json 到 .tmp/verify-shop/instances/ 再按命令行改，
  并把它挂到 MAA_INSTANCE_CONFIG（不改仓库里的原文件）。
- 选项 → pipeline_override：异星灰域靠 option case 的 pipeline_override 打开
  购买/售罄跳过/买不起 节点；这里按壳的口径自己算（壳平时算，脱离壳必须自己算）。
"""

from __future__ import annotations

import argparse
import copy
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

if os.environ.get("MAAFW_BINARY_PATH") == DEFAULT_BIN:
    os.environ.pop("MAAFW_BINARY_PATH", None)
OUT_ROOT = ROOT / ".tmp" / "verify-shop"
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

# 三个入口节点必须真在 pipeline 里：名字写错时 runtime override 会凭空造节点、
# post_task 照样 Succeeded，等于假绿（2026-11-24 上一次就这么栽的）。
SHOP_ENTRIES = {
    "limited": "限时贸易所购买",
    "alien": "异星灰域购买",
    "mirror": "镜像竞技商店购买",
}
SHOP_LABELS = {"limited": "限时贸易所", "alien": "异星灰域", "mirror": "镜像竞技"}

DEFAULT_LIMITED_CATS = ("materials",)
DEFAULT_ALIEN_CASES = ("数据协议（10）",)
DEFAULT_MIRROR_CASES = ("星币x500",)
STRATEGY_NAMES = (
    "购买所有本商品",
    "仅购买一个本商品",
    "当没有其他满足要求商品时购买本商品",
    "只购买特价商品",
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
# ---------------------------------------------------------------------------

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


def build_instance_config(limited_cats, limited_floor, alien_cases, mirror_cases) -> dict:
    data = json.loads(_instance_source().read_text(encoding="utf-8"))

    limited = _find_task_item(data, "限时贸易所购买")
    _set_input(limited, "限时贸易_星币保留阈值", str(limited_floor))
    for key, option_name, strategy_name in (
        ("materials", "限时贸易_购买素材", "限时贸易_素材购买策略"),
        ("training", "限时贸易_购买武装技能训练", "限时贸易_技能书购买策略"),
        ("modules", "限时贸易_购买模块", "限时贸易_模块购买策略"),
        ("chip_boxes", "限时贸易_购买芯片箱", "限时贸易_芯片箱购买策略"),
    ):
        _set_switch(limited, option_name, key in limited_cats)
        if key in limited_cats:
            _set_select(limited, strategy_name, "仅购买一个本商品")

    alien = _find_task_item(data, "异星灰域购买")
    _set_checkbox(alien, "异星灰域_购买物品选择", alien_cases)

    mirror = _find_task_item(data, "镜像竞技商店购买")
    _set_checkbox(mirror, "镜像竞技兑换_物品选择", mirror_cases)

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
    """递归合并被选中 case 的 pipeline_override（异星灰域靠它打开购买节点）。"""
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
# 定场动作（认页面 / 关确认退出弹窗）
# ---------------------------------------------------------------------------

def _param(argv) -> dict:
    raw = getattr(argv, "custom_action_param", None) or "{}"
    try:
        data = json.loads(raw)
        if isinstance(data, str):
            data = json.loads(data)
    except (json.JSONDecodeError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


EXIT_DIALOG_TEXTS = ("确认退出", "退出游戏")
EXIT_DIALOG_CANCEL = (555, 404)
HOME_MARKERS = ("出击", "基地")


class ShopPrepAction(CustomAction):
    """认当前页面 + 关掉「确认退出？」；不点任何商店里的东西。"""

    def run(self, context, argv) -> bool:
        out = Path(os.environ.get("VERIFY_OUT") or ".")
        out.mkdir(parents=True, exist_ok=True)
        call = int(os.environ.get("VERIFY_PREP_CALL") or 0) + 1
        os.environ["VERIFY_PREP_CALL"] = str(call)
        import chip_synth as cs

        record = {"call": call, "attempts": [], "page": "unknown", "texts": []}
        image = cs._shot(context)
        save_png(image, out / ("prep%d_frame.png" % call))
        for attempt in range(1, 4):
            texts = [str(t) for t, _ in cs._ocr(context, image, [0, 0, 1280, 720])]
            record["attempts"].append(texts)
            record["texts"] = texts
            hit = [t for t in texts if any(m in t for m in EXIT_DIALOG_TEXTS)]
            if not hit:
                break
            _log("prep%d 发现退出确认弹窗（%s），点取消" % (call, hit))
            context.tasker.controller.post_click(*EXIT_DIALOG_CANCEL).wait()
            time.sleep(1.5)
            image = cs._shot(context)
            save_png(image, out / ("prep%d_after_cancel_%d.png" % (call, attempt)))

        for settle in range(6):
            joined = " ".join(record["texts"])
            if "限时贸易所" in joined:
                record["page"] = "limited"
                break
            if "异星灰域" in joined:
                record["page"] = "alien"
                break
            if "商店兑换" in joined or "演习" in joined:
                record["page"] = "mirror"
                break
            if any(marker in joined for marker in HOME_MARKERS):
                record["page"] = "home"
                break
            time.sleep(1.2)
            image = cs._shot(context)
            record["texts"] = [str(t) for t, _ in cs._ocr(context, image, [0, 0, 1280, 720])]
            record["settle"] = settle + 1
            save_png(image, out / ("prep%d_settle_%d.png" % (call, settle + 1)))

        record["ok"] = record["page"] != "unknown"
        (out / ("result_prep_%d.json" % call)).write_text(
            json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print("PREP " + json.dumps(record, ensure_ascii=False), flush=True)
        return True


def ensure_bundle():
    bundle = OUT_ROOT / "bundle"
    pipeline_dir = bundle / "pipeline"
    pipeline_dir.mkdir(parents=True, exist_ok=True)
    nodes = {
        "shop_verify_prep": {
            "recognition": {"type": "DirectHit"},
            "action": {
                "type": "Custom",
                "param": {"custom_action": "shop_verify_prep", "custom_action_param": {}},
            },
            "timeout": 120000,
            "pre_delay": 0,
            "post_delay": 0,
        }
    }
    (pipeline_dir / "shop_verify.json").write_text(
        json.dumps(nodes, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return bundle


# ---------------------------------------------------------------------------
# 注册：把 agent/main.py 的真实注册表搬到自建 Resource
# ---------------------------------------------------------------------------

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
# session
# ---------------------------------------------------------------------------


class _ProbeRecognition(CustomRecognition):
    """包装一个自定义识别：把每次调用与结果写进 rec_probe.log（只用于实机取证）。"""

    def __init__(self, name, inner, path, shot_fn=None):
        super().__init__()
        self._name = name
        self._inner = inner
        self._path = path
        self._shot_fn = shot_fn
        self._shots = 0

    def analyze(self, context, argv):
        param = getattr(argv, "custom_recognition_param", None)
        if self._name == "limited_trade_state":
            _session_probe(self._path)
            if (self._shot_fn is not None and self._shots < 2
                    and param and "item" in str(param)):
                self._shots += 1
                try:
                    saved = self._shot_fn("rec_item_%d.png" % self._shots)
                    _probe_write(self._path, "SHOT", saved, "-")
                except Exception as exc:  # noqa: BLE001
                    _probe_write(self._path, "SHOT", repr(exc), "-")
        try:
            result = self._inner.analyze(context, argv)
        except BaseException as exc:  # noqa: BLE001 取证用
            _probe_write(self._path, self._name, param, "EXC:%r" % (exc,))
            raise
        _probe_write(self._path, self._name, param,
                     "HIT" if result is not None else "None")
        return result


def _probe_write(path, name, param, verdict):
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s %s param=%r -> %s\n" % (
                datetime.now().strftime("%H:%M:%S.%f")[:-3], name, param, verdict))
    except OSError:
        pass


def _session_probe(path):
    try:
        import limited_trade as lt
        snap = {k: lt._SESSION.get(k) for k in (
            "initialized", "coin_balance", "coin_below_floor", "stage",
            "selected_total", "locate_failed")}
        snap["pending"] = list(lt._SESSION.get("pending") or [])
        snap["module_file"] = getattr(lt, "__file__", None)
        _probe_write(path, "SESSION", snap, "-")
    except Exception as exc:  # noqa: BLE001
        _probe_write(path, "SESSION", repr(exc), "-")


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
            wrapped = _ProbeRecognition(
                name, recognition, self.probe_path, shot_fn=self.shot)
            if not self.resource.register_custom_recognition(name, wrapped):
                failed.append("recognition:" + name)
        if not self.resource.register_custom_action("shop_verify_prep", ShopPrepAction()):
            raise RuntimeError("Failed to register shop_verify_prep")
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

    def back(self, wait: float = 1.4):
        adb_run(["shell", "input", "keyevent", "4"], self.adb_path, self.address)
        time.sleep(wait)

    def prep(self):
        job = self.tasker.post_task("shop_verify_prep").wait()
        index = int(os.environ.get("VERIFY_PREP_CALL") or 0)
        path = self.dir / ("result_prep_%d.json" % index)
        _log("prep job succeeded=%s result=%s" % (job.succeeded, path.name))
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"page": "unknown", "ok": False, "error": "no result"}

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

def _log_evidence(session: Session):
    """从 agent.log 里摘购买相关行，作为「买对/没重复买」的文字证据。"""
    path = session.dir / "agent.log"
    if not path.exists():
        return []
    keys = ("买", "售罄", "余额", "扫到", "价格", "特价", "跳过", "策略", "已购买", "标记")
    lines = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(k in line for k in keys):
            lines.append(line.strip())
    return lines[-80:]


def case_store(session: Session, key: str, entry: str, override: dict):
    session.shot("00_before_%s.png" % key)
    prep1 = session.prep()
    session.shot("01_prep_%s.png" % key)
    ok = session.run_node(entry, override)
    session.shot("02_after_%s.png" % key)
    prep2 = session.prep()
    session.shot("03_after_prep_%s.png" % key)
    nodes = list(session.events.lines)
    summary = {
        "store": key,
        "label": SHOP_LABELS[key],
        "entry": entry,
        "task_succeeded": bool(ok),
        "prep_before": prep1,
        "prep_after": prep2,
        "node_count": len(nodes),
        "node_chain": nodes,
        "evidence": _log_evidence(session),
        "ok": bool(ok),
    }
    session.finish(summary)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", default="all",
                        help="all / limited / alien / mirror（逗号分隔）")
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"),
                        help="adb transport（不写死序列号：--address 或 ADB_SERIAL）")
    parser.add_argument("--adb", default=DEFAULT_ADB)
    parser.add_argument("--limited", default="", help="限时贸易所买哪些类：materials,training,modules,chip_boxes")
    parser.add_argument("--floor", default="200000", help="限时贸易星币下限（默认 200000）")
    parser.add_argument("--alien", default="", help="异星灰域勾选项，逗号分隔（默认 数据协议（10））")
    parser.add_argument("--mirror", default="", help="镜像竞技勾选项，逗号分隔（默认 星币x500）")
    parser.add_argument("--plan", action="store_true", help="只打印实例配置与 override，不连设备")
    args = parser.parse_args()

    limited_cats = tuple(x.strip() for x in args.limited.split(",") if x.strip()) or DEFAULT_LIMITED_CATS
    alien_cases = tuple(x.strip() for x in args.alien.split(",") if x.strip()) or DEFAULT_ALIEN_CASES
    mirror_cases = tuple(x.strip() for x in args.mirror.split(",") if x.strip()) or DEFAULT_MIRROR_CASES

    iface = _iface()
    iface_options = iface.get("option") or {}
    data = build_instance_config(limited_cats, args.floor, alien_cases, mirror_cases)
    overrides = {
        "alien": collect_overrides(_find_task_item(data, "异星灰域购买"), iface_options),
        "limited": collect_overrides(_find_task_item(data, "限时贸易所购买"), iface_options),
        "mirror": collect_overrides(_find_task_item(data, "镜像竞技商店购买"), iface_options),
    }
    plan = {
        "instance_config": str(INSTANCE_OUT),
        "limited": {"cats": limited_cats, "floor": args.floor, "override_nodes": len(overrides["limited"])},
        "alien": {"cases": list(alien_cases), "override_nodes": len(overrides["alien"])},
        "mirror": {"cases": list(mirror_cases), "override_nodes": len(overrides["mirror"])},
        "override_enabled": {k: sorted(v.keys()) for k, v in overrides.items()},
    }
    print("PLAN " + json.dumps(plan, ensure_ascii=False), flush=True)
    if args.plan:
        return 0

    if not args.address:
        parser.error("缺少 --address / ADB_SERIAL：模拟器序列号不写死，请显式传")

    for key, entry in SHOP_ENTRIES.items():
        if not _pipeline_has_node(entry):
            raise SystemExit("入口节点 %s 不在 assets/resource/pipeline 里" % entry)

    import_agent_main()

    import maa as _maa
    from maa.library import Library as _Library

    _Library.open(
        Path(os.environ.get("MAAFW_BINARY_PATH") or (Path(_maa.__file__).parent / "bin")),
        agent_server=False,
    )

    wanted = [x.strip() for x in args.store.split(",") if x.strip()]
    if "all" in wanted:
        wanted = list(SHOP_ENTRIES)

    summary_all = {}
    for key in wanted:
        session = Session(args.adb, args.address, key)
        try:
            summary_all[key] = case_store(session, key, SHOP_ENTRIES[key], overrides[key])
        except Exception as exc:  # noqa: BLE001
            summary_all[key] = {
                "store": key,
                "ok": False,
                "error": "%s: %s" % (exc.__class__.__name__, exc),
                "trace": traceback.format_exc(),
            }
            try:
                session.finish(summary_all[key])
            except Exception:  # noqa: BLE001
                pass
    summary_path = OUT_ROOT / ("summary-%s.json" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    summary_path.write_text(json.dumps(summary_all, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SUMMARY_ALL " + json.dumps({k: bool(v.get("ok")) for k, v in summary_all.items()}), flush=True)
    print("SUMMARY_PATH " + str(summary_path), flush=True)
    return 0 if all(v.get("ok") for v in summary_all.values()) else 2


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


if __name__ == "__main__":
    sys.exit(main())
