# -*- coding: utf-8 -*-
"""资源统计单元测试：验证失败不写0、跨账号隔离、多次任务归因。

用法：python tools/test_resource_stats.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

# 红测用：MCC_RESOURCE_STATS_AGENT_DIR 指向改前备份目录，测试老实现必须变红。
_AGENT_DIR = Path(os.environ.get("MCC_RESOURCE_STATS_AGENT_DIR")
                  or (Path(__file__).resolve().parent.parent / "agent"))
if str(_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_DIR))

# 用临时目录覆盖数据路径，避免污染真实数据
_TMP = tempfile.mkdtemp(prefix="resource_stats_test_")
os.environ["RESOURCE_STATS_DIR"] = _TMP

import resource_stats as rs  # noqa: E402
from resource_stats import (  # noqa: E402
    ResourceReading,
    record_after,
    record_before,
    parse_ap,
    parse_int,
)

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = ""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS: {name}")
    else:
        FAIL += 1
        print(f"  FAIL: {name} {detail}")


def test_parse_functions():
    print("\n[1] 数字解析函数")
    check("parse_int 纯数字", parse_int("1091740") == 1091740)
    check("parse_int 带逗号", parse_int("1,091,740") == 1091740)
    check("parse_int 空串返回None", parse_int("") is None)
    check("parse_int 非数字返回None", parse_int("abc") is None)
    check("parse_int None返回None", parse_int(None) is None)
    check("parse_ap 正常格式", parse_ap("201/240") == {"current": 201, "max": 240})
    check("parse_ap 全角斜杠", parse_ap("200／240") == {"current": 200, "max": 240})
    check("parse_ap 纯数字容错", parse_ap("200") == {"current": 200, "max": None})
    check("parse_ap 空格分隔", parse_ap("72 240") == {"current": 72, "max": 240})
    # P-136：240 只是切分锚点，不写进结果；上限未在文本中出现 → max None
    check("parse_ap OCR 噪声", parse_ap("5HZ1240") == {"current": 51, "max": None})
    check("parse_ap 缺斜杠", parse_ap("/3/240") == {"current": 3, "max": 240})
    check("parse_ap 无效返回None", parse_ap("abc") is None)


def test_failure_not_zero():
    """识别失败的资源不写 0，差值为 null。"""
    print("\n[2] 识别失败不写 0")
    account = "test_fail_account"

    # before: ap 成功，coin 失败，gem 成功
    before_readings = {
        "ap": ResourceReading("ap", "体力", {"current": 200, "max": 240}, "200/240", 0.99, success=True),
        "coin": ResourceReading("coin", "金币", None, "", 0.3, success=False),
        "gem": ResourceReading("gem", "粲晶", 5000, "5000", 0.99, success=True),
    }
    before = record_before(account, "DailyRewards", "run_fail_1", before_readings)

    # after: ap 成功，coin 成功，gem 成功
    after_readings = {
        "ap": ResourceReading("ap", "体力", {"current": 198, "max": 240}, "198/240", 0.99, success=True),
        "coin": ResourceReading("coin", "金币", 1092740, "1092740", 0.99, success=True),
        "gem": ResourceReading("gem", "粲晶", 5003, "5003", 0.99, success=True),
    }
    after = record_after(account, "DailyRewards", "run_fail_1", before, after_readings)

    delta = after["delta"]
    check("ap 差值正确", delta["ap"] == -2)
    check("coin 因 before 失败差值为 null", delta["coin"] is None)
    check("gem 差值正确", delta["gem"] == 3)

    # 验证 JSONL 中 coin 的 before 值确实是 null 而非 0
    path = rs.jsonl_path(account)
    lines = path.read_text(encoding="utf-8").strip().split("\n")
    before_line = json.loads(lines[0])
    check("before.coin.value 为 null", before_line["resources"]["coin"]["value"] is None)
    check("before.coin.success 为 false", before_line["resources"]["coin"]["success"] is False)


def test_account_isolation():
    """两个账号数据不混淆。"""
    print("\n[3] 跨账号数据隔离")
    acc_a = "test_account_A"
    acc_b = "test_account_B"

    readings_a = {
        "ap": ResourceReading("ap", "体力", {"current": 100, "max": 240}, "100/240", 0.99, success=True),
        "coin": ResourceReading("coin", "金币", 1000, "1000", 0.99, success=True),
        "gem": ResourceReading("gem", "粲晶", 100, "100", 0.99, success=True),
    }
    readings_b = {
        "ap": ResourceReading("ap", "体力", {"current": 200, "max": 240}, "200/240", 0.99, success=True),
        "coin": ResourceReading("coin", "金币", 2000, "2000", 0.99, success=True),
        "gem": ResourceReading("gem", "粲晶", 200, "200", 0.99, success=True),
    }

    before_a = record_before(acc_a, "DailyRewards", "run_a_1", readings_a)
    before_b = record_before(acc_b, "DailyRewards", "run_b_1", readings_b)

    after_a = readings_a
    after_a = {
        "ap": ResourceReading("ap", "体力", {"current": 90, "max": 240}, "90/240", 0.99, success=True),
        "coin": ResourceReading("coin", "金币", 1500, "1500", 0.99, success=True),
        "gem": ResourceReading("gem", "粲晶", 100, "100", 0.99, success=True),
    }
    after_b = {
        "ap": ResourceReading("ap", "体力", {"current": 190, "max": 240}, "190/240", 0.99, success=True),
        "coin": ResourceReading("coin", "金币", 2500, "2500", 0.99, success=True),
        "gem": ResourceReading("gem", "粲晶", 200, "200", 0.99, success=True),
    }

    rec_a = record_after(acc_a, "DailyRewards", "run_a_1", before_a, after_a)
    rec_b = record_after(acc_b, "DailyRewards", "run_b_1", before_b, after_b)

    check("账号A coin 差值", rec_a["delta"]["coin"] == 500)
    check("账号B coin 差值", rec_b["delta"]["coin"] == 500)
    check("账号A文件不含账号B数据",
          all(json.loads(l)["account"] == acc_a for l in rs.jsonl_path(acc_a).read_text(encoding="utf-8").strip().split("\n")))
    check("账号B文件不含账号A数据",
          all(json.loads(l)["account"] == acc_b for l in rs.jsonl_path(acc_b).read_text(encoding="utf-8").strip().split("\n")))


def test_multi_task_attribution():
    """同一天多次任务，差值各自归因，不复用上一任务余量。"""
    print("\n[4] 多次任务归因")
    account = "test_multi_task"

    # 任务1: coin 1000→1200 (+200)
    b1 = {"coin": ResourceReading("coin", "金币", 1000, "1000", 0.99, success=True),
          "ap": ResourceReading("ap", "体力", {"current": 200, "max": 240}, "200/240", 0.99, success=True),
          "gem": ResourceReading("gem", "粲晶", 500, "500", 0.99, success=True)}
    a1 = {"coin": ResourceReading("coin", "金币", 1200, "1200", 0.99, success=True),
          "ap": ResourceReading("ap", "体力", {"current": 190, "max": 240}, "190/240", 0.99, success=True),
          "gem": ResourceReading("gem", "粲晶", 500, "500", 0.99, success=True)}
    before1 = record_before(account, "DailyRewards", "run_m_1", b1)
    rec1 = record_after(account, "DailyRewards", "run_m_1", before1, a1)
    check("任务1 coin +200", rec1["delta"]["coin"] == 200)

    # 任务2: coin 1200→1250 (+50)，独立配对 run_m_2
    b2 = {"coin": ResourceReading("coin", "金币", 1200, "1200", 0.99, success=True),
          "ap": ResourceReading("ap", "体力", {"current": 190, "max": 240}, "190/240", 0.99, success=True),
          "gem": ResourceReading("gem", "粲晶", 500, "500", 0.99, success=True)}
    a2 = {"coin": ResourceReading("coin", "金币", 1250, "1250", 0.99, success=True),
          "ap": ResourceReading("ap", "体力", {"current": 185, "max": 240}, "185/240", 0.99, success=True),
          "gem": ResourceReading("gem", "粲晶", 510, "510", 0.99, success=True)}
    before2 = record_before(account, "FreeGift", "run_m_2", b2)
    rec2 = record_after(account, "FreeGift", "run_m_2", before2, a2)
    check("任务2 coin +50", rec2["delta"]["coin"] == 50)
    check("任务2 gem +10", rec2["delta"]["gem"] == 10)
    check("任务2 run_id 独立", rec2["run_id"] == "run_m_2")
    check("任务2 before_ts 指向自己的before", rec2["before_ts"] == before2["ts"])


def test_summary_format():
    """日志摘要格式正确。"""
    print("\n[5] 日志摘要格式")
    before = {"ap": {"value": {"current": 201, "max": 240}},
              "coin": {"value": 1091740},
              "gem": {"value": 5816}}
    after = {"ap": {"value": {"current": 200, "max": 240}},
             "coin": {"value": 1092980},
             "gem": {"value": 5819}}
    delta = {"ap": -1, "coin": 1240, "gem": 3}
    summary = rs.format_summary("DailyRewards", delta, before, after)
    check("摘要含金币+1240", "+1240" in summary)
    check("摘要含粲晶+3", "+3" in summary)
    check("摘要含体力201→200", "201→200" in summary)
    print(f"     摘要: {summary}")


class _FakeController:
    def __init__(self, image=None):
        self._image = image

    def post_screencap(self):
        return self

    def wait(self):
        return self

    def get(self):
        return self._image


def _fake_context():
    return SimpleNamespace(tasker=SimpleNamespace(controller=_FakeController()))


def _argv(task: str, phase: str, account: str):
    return SimpleNamespace(
        custom_action_param=json.dumps({"task": task, "phase": phase, "account": account})
    )


def _last_line(account: str) -> dict:
    lines = rs.jsonl_path(account).read_text(encoding="utf-8").strip().split("\n")
    return json.loads(lines[-1])


def _readings(coin: int, gem: int = 500, ap: int = 200):
    return {
        "ap": ResourceReading("ap", "体力", {"current": ap, "max": 240}, f"{ap}/240", 0.99, success=True),
        "coin": ResourceReading("coin", "金币", coin, str(coin), 0.99, success=True),
        "gem": ResourceReading("gem", "粲晶", gem, str(gem), 0.99, success=True),
    }


def test_no_pair_before_does_not_block():
    """P-177：无配对 before 只标注缺失，不阻断任务、不写假 0、三处可见。"""
    print("\n[6] 无配对 before 不阻断")
    account = "test_no_pair"
    old_read = rs.read_resources
    old_frame = rs._save_stats_frame
    old_steps = rs.diag._STEP_FILE
    frame_calls = []
    steps_dir = Path(tempfile.mkdtemp(prefix="resource_stats_steps_"))
    try:
        rs.read_resources = lambda context, image: _readings(1000)
        rs.diag._STEP_FILE = steps_dir / "task_steps.jsonl"

        def fake_frame(context, image=None):
            frame_calls.append(True)
            return "logs/mask_fail/fake_no_pair.png"

        rs._save_stats_frame = fake_frame
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = rs.ResourceStatsAction().run(_fake_context(), _argv("FreeGift", "after", account))
        rec = _last_line(account)
        panel = buf.getvalue()
        steps = [json.loads(line) for line in rs.diag._STEP_FILE.read_text(encoding="utf-8").splitlines()]
    finally:
        rs.read_resources = old_read
        rs._save_stats_frame = old_frame
        rs.diag._STEP_FILE = old_steps
        with rs._SESSION_LOCK:
            rs._SESSION.clear()

    check("无配对 before 不阻断任务", ok is True)
    check("report 标 stats_missing=no_pair_before", rec.get("stats_missing") == "no_pair_before")
    check("delta 全 null（不写假 0）", all(v is None for v in rec["delta"].values()))
    check("证据帧写进记录", rec.get("frame") == "logs/mask_fail/fake_no_pair.png")
    check("留帧被调用", len(frame_calls) == 1)
    check("面板 warn 含 stats_missing", "warn" in panel and "stats_missing=no_pair_before" in panel)
    check("task_steps 有 skip 通道", any(
        row.get("result") == "skip" and "SKIP_no_pair_before" in row.get("stage", "") for row in steps))


def test_paired_before_still_records_stats():
    """正常配对仍产出统计：delta 与 before_ts 都在，且不带 stats_missing。"""
    print("\n[7] 正常配对仍产出统计")
    account = "test_pair_ok"
    old_read = rs.read_resources
    old_steps = rs.diag._STEP_FILE
    steps_dir = Path(tempfile.mkdtemp(prefix="resource_stats_steps_"))
    try:
        rs.diag._STEP_FILE = steps_dir / "task_steps.jsonl"
        rs.read_resources = lambda context, image: _readings(1000)
        ok_before = rs.ResourceStatsAction().run(_fake_context(), _argv("DailyRewards", "before", account))
        rs.read_resources = lambda context, image: _readings(1200, gem=520)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok_after = rs.ResourceStatsAction().run(_fake_context(), _argv("DailyRewards", "after", account))
        rec = _last_line(account)
    finally:
        rs.read_resources = old_read
        rs.diag._STEP_FILE = old_steps
        with rs._SESSION_LOCK:
            rs._SESSION.clear()

    check("before 成功", ok_before is True)
    check("after 成功", ok_after is True)
    check("coin 差值 +200", rec["delta"]["coin"] == 200)
    check("gem 差值 +20", rec["delta"]["gem"] == 20)
    check("配对记录不带 stats_missing", "stats_missing" not in rec)
    check("before_ts 指向配对的 before", rec.get("before_ts"))


def test_uid_account_resolution_and_fallback():
    """同实例不同 UID 写不同文件且 record['account'] == stem；无 UID 回退实例名。"""
    print("\n[8] UID 账号解析与回退")
    tmp_dir = Path(tempfile.mkdtemp(prefix="resource_stats_uid_"))
    cache_file = tmp_dir / "account_current.json"
    old_env = {
        "ACCOUNT_CURRENT_PATH": os.environ.get("ACCOUNT_CURRENT_PATH"),
        "MAA_INSTANCE_CONFIG": os.environ.get("MAA_INSTANCE_CONFIG"),
        "MFA_INSTANCE_ID": os.environ.get("MFA_INSTANCE_ID"),
    }
    old_read = rs.read_resources
    try:
        os.environ["ACCOUNT_CURRENT_PATH"] = str(cache_file)
        os.environ["MAA_INSTANCE_CONFIG"] = "config/instances/inst_A.json"
        os.environ["MFA_INSTANCE_ID"] = "inst_A"
        rs.read_resources = lambda context, image: _readings(1000)

        # 1) 同实例下 UID 10001
        cache_file.write_text(json.dumps({"instance": "inst_A", "uid": "10001"}), encoding="utf-8")
        check("resolve_account_id 命中 UID 10001", rs.resolve_account_id() == "10001")
        rs.ResourceStatsAction().run(_fake_context(), SimpleNamespace(
            custom_action_param=json.dumps({"task": "DailyExplore", "phase": "before"})
        ))
        rs.ResourceStatsAction().run(_fake_context(), SimpleNamespace(
            custom_action_param=json.dumps({"task": "DailyExplore", "phase": "after"})
        ))
        p1 = rs.jsonl_path("10001")
        check("10001 jsonl 存在", p1.is_file())
        recs1 = [json.loads(l) for l in p1.read_text(encoding="utf-8").splitlines() if l.strip()]
        check("10001 record['account'] == stem", all(r["account"] == p1.stem == "10001" for r in recs1))

        # 2) 同实例切换 UID 20002
        cache_file.write_text(json.dumps({"instance": "inst_A", "uid": "20002"}), encoding="utf-8")
        check("resolve_account_id 命中 UID 20002", rs.resolve_account_id() == "20002")
        rs.ResourceStatsAction().run(_fake_context(), SimpleNamespace(
            custom_action_param=json.dumps({"task": "DailyExplore", "phase": "before"})
        ))
        p2 = rs.jsonl_path("20002")
        check("20002 与 10001 文件隔离", p2 != p1 and p2.is_file())
        recs2 = [json.loads(l) for l in p2.read_text(encoding="utf-8").splitlines() if l.strip()]
        check("20002 record['account'] == stem", all(r["account"] == p2.stem == "20002" for r in recs2))

        # 3) cache 属于其他实例或损坏或无 UID 时回退实例名
        cache_file.write_text(json.dumps({"instance": "inst_B", "uid": "99999"}), encoding="utf-8")
        check("实例不匹配时回退 inst_A", rs.resolve_account_id() == "inst_A")
        cache_file.write_text("{bad json", encoding="utf-8")
        check("cache 损坏时安全回退 inst_A", rs.resolve_account_id() == "inst_A")
        cache_file.unlink()
        check("cache 缺失时安全回退 inst_A", rs.resolve_account_id() == "inst_A")
        os.environ.pop("MAA_INSTANCE_CONFIG", None)
        os.environ.pop("MFA_INSTANCE_ID", None)
        check("无实例配置时回退 default", rs.resolve_account_id() == "default")
    finally:
        rs.read_resources = old_read
        with rs._SESSION_LOCK:
            rs._SESSION.clear()
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_daily_explore_pipeline_and_chip_overrides():
    """检查 DailyExplore before/after 配对与 8 个芯片方案 override 路由。"""
    print("\n[9] DailyExplore pipeline 与芯片方案路由")
    root = Path(__file__).resolve().parent.parent
    explore = json.loads((root / "assets/resource/pipeline/base/每日探索.json").read_text(encoding="utf-8"))
    potion = json.loads((root / "assets/resource/pipeline/base/每日探索-体力药.json").read_text(encoding="utf-8"))
    iface = json.loads((root / "assets/interface.json").read_text(encoding="utf-8-sig"))

    task = next(t for t in iface["task"] if t["name"] == "每日探索")
    check("每日探索 entry 为 每日探索_资源前", task["entry"] == "每日探索_资源前")
    check("每日探索_资源前 param", explore["每日探索_资源前"]["custom_action_param"] == {"task": "DailyExplore", "phase": "before"})
    check("每日探索_资源后 param", explore["每日探索_资源后"]["custom_action_param"] == {"task": "DailyExplore", "phase": "after"})
    check("每日探索_资源后 next", explore["每日探索_资源后"]["next"] == ["通用_回主界面并结束"])
    check("每日探索_燃料补给 next", explore["每日探索_燃料补给"]["next"] == ["每日探索_回主界面"])
    check("每日探索_计划结束收尾 next", potion["每日探索_计划结束收尾"]["next"] == ["每日探索_回主界面"])
    check("每日探索 task override 扫荡结束", task["pipeline_override"]["扫荡结束"]["next"] == ["每日探索_回主界面"])

    chip_cases = [c for c in iface["option"]["关卡选择"]["cases"] if "嵌合（" in c["name"]]
    check("8 个芯片方案存在", len(chip_cases) == 8)
    check("8 个芯片方案扫荡结束指向每日探索_回主界面",
          all(c["pipeline_override"]["扫荡结束"]["next"] == ["每日探索_回主界面"] for c in chip_cases))


def main():
    print(f"测试数据目录: {_TMP}")
    test_parse_functions()
    test_failure_not_zero()
    test_account_isolation()
    test_multi_task_attribution()
    test_summary_format()
    test_no_pair_before_does_not_block()
    test_paired_before_still_records_stats()
    test_uid_account_resolution_and_fallback()
    test_daily_explore_pipeline_and_chip_overrides()
    print(f"\n=== 结果: {PASS} passed, {FAIL} failed ===")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
