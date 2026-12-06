# -*- coding: utf-8 -*-
"""P-174/P-175 商店页元数据：货币读数 + 刷新倒计时 + pipeline 接线。

用法：python tools/test_shop_meta.py
红测：MCC_SHOP_META_AGENT_DIR 指向改前备份 agent 目录（新模块不存在时测试必须红）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

_TMP = tempfile.mkdtemp(prefix="shop_meta_test_")
os.environ["RESOURCE_STATS_DIR"] = _TMP

_AGENT_DIR = Path(os.environ.get("MCC_SHOP_META_AGENT_DIR")
                  or (Path(__file__).resolve().parent.parent / "agent"))
if str(_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_DIR))

import shop_meta as sm  # noqa: E402

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print("  PASS: %s" % name)
    else:
        FAIL += 1
        print("  FAIL: %s %s" % (name, detail))


class Result:
    def __init__(self, text, box=(100, 100, 40, 20), score=0.99):
        self.text = text
        self.box = box
        self.score = score


class FakeContext:
    """按 ROI 的 y 分派：y>=600 给刷新文本，其余给货币文本。"""

    def __init__(self, refresh=(), currencies=()):
        self.refresh = list(refresh)
        self.currencies = list(currencies)
        self.calls = []

    def run_recognition(self, name, image, pipeline_override=None):
        override = (pipeline_override or {}).get(name, {})
        roi = override.get("roi") or [0, 0, 0, 0]
        self.calls.append((name, list(roi)))
        source = self.refresh if roi[1] >= 600 else self.currencies
        results = [Result(text, box) for text, box in source]
        return SimpleNamespace(hit=bool(results), all_results=results,
                               best_result=results[0] if results else None)


class _Controller:
    def post_screencap(self):
        return self

    def wait(self):
        return self

    def get(self):
        return SimpleNamespace(shape=(720, 1280, 3))


def run_action(page, refresh=(), currencies=(), account="shop_meta_case"):
    os.environ["MFA_INSTANCE_ID"] = account
    ctx = FakeContext(refresh, currencies)
    ctx.tasker = SimpleNamespace(controller=_Controller())
    argv = SimpleNamespace(
        custom_action_param=json.dumps({"page": page}),
        image=SimpleNamespace(shape=(720, 1280, 3)),
    )
    return sm.ShopPageStatsAction().run(ctx, argv)


def read_records(account):
    path = sm.jsonl_path(account)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_parse_refresh():
    print("\n[1] 刷新倒计时文本解析")
    check("限时贸易 01:56:20", sm.parse_refresh_text("刷新剩余时间：01：56：20") == 6980)
    check("万物 5天10:53:09", sm.parse_refresh_text("刷新剩余时间: 5天 10:53:09") == 5 * 86400 + 10 * 3600 + 53 * 60 + 9)
    check("全角冒号+空格", sm.parse_refresh_text("刷新剩余时间：5天10：53：09") == 5 * 86400 + 10 * 3600 + 53 * 60 + 9)
    check("无冒号垃圾返回 None", sm.parse_refresh_text("刷新剩余时间：--") is None)
    check("分钟越界拒绝", sm.parse_refresh_text("10:99:00") is None)
    check("小时越界拒绝", sm.parse_refresh_text("25:00:00") is None)


def test_parse_currencies():
    print("\n[2] 顶部右侧货币读数")
    results = [
        Result("503757", (1174, 35, 68, 21)),
        Result("27", (1160, 30, 20, 20)),
        Result("7079", (1200, 30, 40, 20)),
        Result("-10%", (1050, 152, 82, 22)),
        Result("刷新剩余时间：01：56：20", (257, 669, 228, 23)),
    ]
    rows = sm.parse_currency_results(results)
    check("按 x 排序", [r["value"] for r in rows] == [27, 503757, 7079], rows)
    check("index 连续", [r["index"] for r in rows] == [0, 1, 2], rows)
    check("折扣文本不算货币", all("%" not in r["raw"] for r in rows))
    check("倒计时不算货币", all("刷新" not in r["raw"] for r in rows))
    check("保留原始框", rows[0]["box"] == [1160, 30, 20, 20], rows[0])


def test_read_game_refresh():
    print("\n[3] 读到游戏内倒计时 → 绝对时刻")
    sm._now = lambda: datetime(2026, 11, 24, 16, 3, 20)
    ok = run_action("限时贸易所",
                    refresh=[("刷新剩余时间：01：56：20", (257, 669, 228, 23))],
                    currencies=[("503757", (1174, 35, 68, 21))],
                    account="shop_meta_game")
    check("动作返回 True", ok is True)
    records = read_records("shop_meta_game")
    check("写入一条记录", len(records) == 1, records)
    rec = records[-1] if records else {}
    check("货币清单", [c["value"] for c in rec.get("currencies", [])] == [503757], rec)
    check("刷新来源=游戏倒计时", rec.get("refresh", {}).get("source") == "game", rec.get("refresh"))
    check("下次刷新绝对时刻", rec.get("refresh", {}).get("next_at") == "2026-11-24T17:59:40", rec.get("refresh"))
    check("剩余秒数", rec.get("refresh", {}).get("seconds") == 6980)
    check("无 stats_missing", not rec.get("stats_missing"), rec.get("stats_missing"))


def test_estimate_cycles():
    print("\n[4] 读不到时的本地周期推算")
    now = datetime(2026, 11, 24, 16, 3, 20)
    check("限时贸易 6h 轮换 → 18:00", sm.estimate_next("限时贸易所", now) == datetime(2026, 11, 24, 18, 0, 0))
    alien = sm.estimate_next("异星灰域", datetime(2026, 11, 24, 16, 6, 45))
    check("异星灰域 周刷新 → 下周一 03:00", alien == datetime(2026, 11, 30, 3, 0, 0), alien)
    check("未知页面不瞎猜", sm.estimate_next("罕见星尘区", now) is None)


def test_missing_does_not_block():
    print("\n[5] 读不到：留痕、标注、不阻断")
    sm._now = lambda: datetime(2026, 11, 24, 16, 6, 45)
    saved = []
    sm._save_frame = lambda context, label, image=None: saved.append(label) or "fake_frame.png"
    ok = run_action("罕见星尘区", refresh=[], currencies=[], account="shop_meta_missing")
    check("读不到仍返回 True（不阻断任务）", ok is True)
    rec = read_records("shop_meta_missing")[-1]
    check("currency_missing 标注", rec.get("currency_missing") == "no_currency_text", rec)
    check("refresh 来源=unavailable", rec.get("refresh", {}).get("source") == "unavailable", rec.get("refresh"))
    check("next_at 为 null", rec.get("refresh", {}).get("next_at") is None)
    check("stats_missing 列出两项", sorted(rec.get("stats_missing") or []) == ["no_currency_text", "refresh_unreadable"], rec.get("stats_missing"))
    check("留帧一次", len(saved) == 1, saved)
    report = sm.format_report(rec)
    check("报告含未读到", "未读到" in report, report)


def test_estimate_recorded_as_estimate():
    print("\n[6] 推算必须标来源=estimate")
    sm._now = lambda: datetime(2026, 11, 24, 16, 3, 20)
    sm._save_frame = lambda context, label, image=None: "fake_frame.png"
    ok = run_action("限时贸易所", refresh=[], currencies=[("503757", (1174, 35, 68, 21))],
                    account="shop_meta_estimate")
    check("动作返回 True", ok is True)
    rec = read_records("shop_meta_estimate")[-1]
    check("来源=estimate", rec.get("refresh", {}).get("source") == "estimate", rec.get("refresh"))
    check("推算时刻=18:00", rec.get("refresh", {}).get("next_at") == "2026-11-24T18:00:00", rec.get("refresh"))
    check("报告标注推算", "推算" in sm.format_report(rec), sm.format_report(rec))


def test_cache_fallback():
    print("\n[7] 读不到时优先用本地已记录的下次刷新")
    path = sm.jsonl_path("shop_meta_cache")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": 1, "page": "限时贸易所", "ts": "2026-11-24T16:00:00",
        "refresh": {"next_at": "2026-11-24T18:00:00", "source": "game"},
    }, ensure_ascii=False) + "\n", encoding="utf-8")
    sm._now = lambda: datetime(2026, 11, 24, 16, 30, 0)
    sm._save_frame = lambda context, label, image=None: "fake_frame.png"
    run_action("限时贸易所", refresh=[], currencies=[("1", (1100, 35, 10, 20))], account="shop_meta_cache")
    rec = read_records("shop_meta_cache")[-1]
    check("来源=cache", rec.get("refresh", {}).get("source") == "cache", rec.get("refresh"))
    check("沿用本地时刻", rec.get("refresh", {}).get("next_at") == "2026-11-24T18:00:00")


PIPELINES = {
    "限时贸易.json": ("LimitedStoreReady", "限时贸易_商店统计", "限时贸易所"),
    "异星灰域购买.json": ("异星灰域_页面就绪", "异星灰域_商店统计", "异星灰域"),
    "罕见星尘购买.json": ("罕见星尘_就绪", "罕见星尘_商店统计", "罕见星尘区"),
    "镜像竞技商店购买.json": ("镜像_就绪", "镜像竞技_商店统计", "镜像竞技"),
    "角斗场商店购买.json": ("角斗场商店_就绪", "角斗场_商店统计", "角斗场"),
}


def test_pipelines_wired():
    print("\n[8] 五个商店 pipeline 接线")
    base = Path(__file__).resolve().parent.parent / "assets" / "resource" / "pipeline" / "base"
    for filename, (ready, stats, page) in PIPELINES.items():
        data = json.loads((base / filename).read_text(encoding="utf-8"))
        check("%s 有统计节点" % filename, stats in data)
        node = data.get(stats, {})
        # 两套 pipeline 方言并存：限时贸易是扁平写法，其余是 {type,param} 嵌套写法
        action = node.get("action")
        nested = action.get("param") if isinstance(action, dict) else {}
        action_name = node.get("custom_action") or (nested or {}).get("custom_action")
        action_param = node.get("custom_action_param") or (nested or {}).get("custom_action_param") or {}
        check("%s 节点动作" % filename, action_name == "shop_page_stats", node)
        check("%s page 参数" % filename, (action_param or {}).get("page") == page, action_param)
        check("%s 就绪后先统计" % filename, data.get(ready, {}).get("next") == [stats], data.get(ready, {}).get("next"))


def test_manual_entry_only():
    print("\n[9] 手动入口：不做定时/后台")
    source = Path(__file__).resolve().parent.parent / "agent" / "shop_meta.py"
    text = source.read_text(encoding="utf-8")
    check("无定时器线程", "Timer(" not in text and "schedule" not in text.lower())
    main_py = (Path(__file__).resolve().parent.parent / "agent" / "main.py").read_text(encoding="utf-8")
    check("action 已注册", 'custom_action("shop_page_stats")' in main_py)


def main():
    test_parse_refresh()
    test_parse_currencies()
    test_read_game_refresh()
    test_estimate_cycles()
    test_missing_does_not_block()
    test_estimate_recorded_as_estimate()
    test_cache_fallback()
    test_pipelines_wired()
    test_manual_entry_only()
    print("\nSHOP_META_RESULT pass=%d fail=%d" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
