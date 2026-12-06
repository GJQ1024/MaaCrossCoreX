# -*- coding: utf-8 -*-
"""商店页元数据：统计本页货币读数 + 刷新倒计时（P-174 / P-175）。

口径（2026-11-24 lead 拍板）：
1. 货币按「当前商店页/tab 名 → 顶部右侧读数」取值，key 用页面名，不硬编码货币中文名；
   一页多个读数按 x 排序给 index；读不到记 stats_missing，只 warning + 留帧，不阻断任务。
2. 刷新时间优先读游戏内文本（「刷新剩余时间: 01:56:20」/「5天 10:53:09」），
   读到换算成下次刷新的绝对时刻；读不到依次退到本地已记录的下次刷新、已知周期推算，
   并在报告里标 source=game/cache/estimate，绝不把推算当读到。
3. P-175 只做手动触发：本模块不建定时器、不常驻；商店任务每次点击=立即购买一轮。

坐标基准 1280x720（见 docs/coords.md）：
- 刷新倒计时实测：限时贸易所 (257,669,228,23)、异星灰域 (260,664,284,26)；
  两者都落在 REFRESH_ROI。
- 顶部右侧货币实测：限时贸易所 503757 @(1174,35,68,21)，落在 CURRENCY_ROI。
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from maa.custom_action import CustomAction
from maa.context import Context

import diag

log = logging.getLogger("laa.shop_meta")

SCHEMA_VERSION = 1
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 1280x720。刷新文本在左下角，货币读数在右上角，两块互不重叠。
REFRESH_ROI = [140, 630, 780, 90]
CURRENCY_ROI = [1000, 10, 274, 70]

# 「01:56:20」「5天10:53:09」「5天 10：53：09」都吃；分/秒越界直接判失败，不猜。
REFRESH_RE = re.compile(
    r"(?:(\d+)\s*天)?\s*(\d{1,3})\s*[:：]\s*(\d{1,2})\s*[:：]\s*(\d{1,2})"
)
CURRENCY_NUM_RE = re.compile(r"\d[\d,，]*")

# 本地已知周期（只在读不到游戏文本时用，报告里 source=estimate）。
# - 限时贸易所：2026-11-24 16:03 帧倒计时 01:56:20 → 18:00 整点，按 6 小时轮换。
# - 异星灰域：2026-11-24 16:06 帧倒计时 5天10:53:09 → 11-30 周一 03:00，按周刷新。
KNOWN_CYCLES = {
    "限时贸易所": {"kind": "interval", "seconds": 6 * 3600},
    "异星灰域": {"kind": "weekly", "weekday": 0, "hour": 3},
}

# OCR 节点名每次都换：MaaFW 的 latest_node 按节点名缓存，固定名字会读到上一帧（P-154）。
_probe_seq = itertools.count(1)


@dataclass
class RefreshReading:
    raw: str = ""
    seconds: int | None = None
    next_at: datetime | None = None
    source: str = "unavailable"
    box: list | None = None


def _now() -> datetime:
    return datetime.now()


def _account_id(explicit: str | None = None) -> str:
    from resource_stats import resolve_account_id
    return resolve_account_id(explicit)


def data_dir() -> Path:
    override = os.environ.get("RESOURCE_STATS_DIR")
    return Path(override) if override else PROJECT_ROOT / "config" / "resource_stats"


def jsonl_path(account: str | None = None) -> Path:
    return data_dir() / ("shop_pages-%s.jsonl" % (account or _account_id()))


def _append(record: dict) -> None:
    path = jsonl_path(record.get("account"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _box_of(item):
    try:
        x, y, w, h = item.box
        return [int(x), int(y), int(w), int(h)]
    except (TypeError, ValueError, AttributeError, IndexError):
        return None


def _text_of(item) -> str:
    return str(getattr(item, "text", "") or "").strip()


def _ocr(context, image, roi):
    node = "ShopMetaOCR_%d" % next(_probe_seq)
    reco = context.run_recognition(
        node,
        image,
        pipeline_override={
            node: {
                "recognition": "OCR",
                "roi": list(roi)[:4],
                "expected": [],
                "threshold": 0.2,
            }
        },
    )
    if not reco or not reco.hit:
        return []
    return list(getattr(reco, "all_results", None) or [])


def parse_refresh_text(text: str) -> int | None:
    """把「刷新剩余时间: 01:56:20」「5天 10:53:09」解析成剩余秒数；失败返回 None。"""
    if not text:
        return None
    compact = re.sub(r"\s+", "", str(text))
    match = REFRESH_RE.search(compact)
    if not match:
        return None
    days = int(match.group(1) or 0)
    hours = int(match.group(2))
    minutes = int(match.group(3))
    seconds = int(match.group(4))
    if hours > 23 or minutes > 59 or seconds > 59:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _looks_like_countdown(text: str) -> bool:
    compact = re.sub(r"\s+", "", str(text or ""))
    return bool(REFRESH_RE.search(compact))


def parse_currency_results(results) -> list[dict]:
    """顶部右侧 OCR 结果 → 货币清单（按 x 排序给 index），丢弃折扣/倒计时等非货币文本。"""
    rows = []
    for item in results:
        text = _text_of(item)
        if not text:
            continue
        if any(mark in text for mark in ("%", "％", "：", ":")) or _looks_like_countdown(text):
            continue
        if any(mark in text for mark in ("刷新", "剩余", "天")):
            continue
        box = _box_of(item)
        score = getattr(item, "score", None)
        for match in CURRENCY_NUM_RE.finditer(text):
            digits = match.group(0).replace(",", "").replace("，", "")
            if not digits:
                continue
            rows.append({
                "value": int(digits),
                "raw": match.group(0),
                "confidence": score,
                "box": box,
            })
    rows.sort(key=lambda row: (
        (row["box"][0] + row["box"][2] / 2.0) if row.get("box") else 0,
        (row["box"][1] + row["box"][3] / 2.0) if row.get("box") else 0,
    ))
    for index, row in enumerate(rows):
        row["index"] = index
    return rows


def read_refresh(context, image) -> RefreshReading:
    results = _ocr(context, image, REFRESH_ROI)
    if not results:
        log.info("[商店统计] 刷新文本 OCR 无结果 roi=%r", REFRESH_ROI)
        return RefreshReading()
    ordered = sorted(
        results,
        key=lambda r: (
            (_box_of(r) or [0, 0, 0, 0])[1],
            (_box_of(r) or [0, 0, 0, 0])[0],
        ),
    )
    joined = " ".join(_text_of(r) for r in ordered)
    seconds = parse_refresh_text(joined)
    if seconds is None:
        for item in ordered:
            seconds = parse_refresh_text(_text_of(item))
            if seconds is not None:
                break
    if seconds is None:
        log.info("[商店统计] 刷新文本解析失败 raw=%r", joined)
        return RefreshReading(raw=joined)
    return RefreshReading(
        raw=joined,
        seconds=seconds,
        box=_box_of(ordered[0]),
    )


def estimate_next(page: str, now: datetime) -> datetime | None:
    """按本地已知周期推算下次刷新时刻；未知页面返回 None（不瞎猜）。"""
    spec = KNOWN_CYCLES.get(page)
    if not spec:
        return None
    if spec["kind"] == "interval":
        base = now.replace(hour=0, minute=0, second=0, microsecond=0)
        step = int(spec["seconds"])
        elapsed = int((now - base).total_seconds())
        periods = elapsed // step + 1
        return base + timedelta(seconds=periods * step)
    if spec["kind"] == "weekly":
        days = (int(spec["weekday"]) - now.weekday()) % 7
        candidate = (now + timedelta(days=days)).replace(
            hour=int(spec.get("hour", 3)), minute=0, second=0, microsecond=0
        )
        if candidate <= now:
            candidate += timedelta(days=7)
        return candidate
    return None


def _cached_next(page: str, account: str, now: datetime) -> datetime | None:
    """上次读到的下次刷新仍然在未来时沿用；没有就返回 None。"""
    path = jsonl_path(account)
    if not path.exists():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("page") != page:
            continue
        raw = (record.get("refresh") or {}).get("next_at")
        if not raw:
            continue
        try:
            moment = datetime.fromisoformat(str(raw))
        except ValueError:
            continue
        if moment > now:
            return moment
    return None


def resolve_refresh(context, image, page: str, account: str, now: datetime) -> RefreshReading:
    reading = read_refresh(context, image)
    if reading.seconds is not None:
        reading.source = "game"
        reading.next_at = now + timedelta(seconds=reading.seconds)
        return reading
    cached = _cached_next(page, account, now)
    if cached is not None:
        reading.source = "cache"
        reading.next_at = cached
        return reading
    estimated = estimate_next(page, now)
    if estimated is not None:
        reading.source = "estimate"
        reading.next_at = estimated
        return reading
    reading.source = "unavailable"
    reading.next_at = None
    return reading


def build_record(page: str, task: str, account: str, currencies: list[dict],
                 refresh: RefreshReading, now: datetime, frame=None) -> dict:
    missing = []
    if not currencies:
        missing.append("no_currency_text")
    if refresh.source == "unavailable":
        missing.append("refresh_unreadable")
    record = {
        "schema": SCHEMA_VERSION,
        "ts": now.isoformat(timespec="seconds"),
        "account": account,
        "task": task,
        "page": page,
        "currencies": currencies,
        "currency_missing": None if currencies else "no_currency_text",
        "refresh": {
            "raw": refresh.raw,
            "seconds": refresh.seconds,
            "next_at": refresh.next_at.isoformat(timespec="seconds") if refresh.next_at else None,
            "source": refresh.source,
            "box": refresh.box,
        },
    }
    if missing:
        record["stats_missing"] = missing
    if frame:
        record["frame"] = str(frame)
    return record


def format_report(record: dict) -> str:
    """一行用户可见摘要：本轮货币清单 + 下次刷新（标明来源）。"""
    page = record.get("page") or "unknown"
    currencies = record.get("currencies") or []
    if currencies:
        currency_text = "，".join(
            "#%d=%d" % (row.get("index", 0), row.get("value", 0)) for row in currencies
        )
    else:
        currency_text = "未读到（stats_missing=%s）" % record.get("currency_missing", "no_currency_text")
    refresh = record.get("refresh") or {}
    source = refresh.get("source")
    next_at = str(refresh.get("next_at") or "").replace("T", " ")
    if source == "game":
        refresh_text = "%s（来源=游戏倒计时，剩余=%s）" % (next_at, refresh.get("raw") or "?")
    elif source == "cache":
        refresh_text = "%s（来源=本地记录）" % next_at
    elif source == "estimate":
        refresh_text = "%s（来源=推算）" % next_at
    else:
        refresh_text = "未读到（已留帧）"
    return "[商店统计] %s：本轮货币 %s；下次刷新 %s" % (page, currency_text, refresh_text)


def _save_frame(context, label: str, image=None):
    """缺失留帧：复用 ui_mask 的 logs/mask_fail/ 约定；失败不影响主流程。"""
    try:
        from ui_mask import _save_frame as save

        return save(context, label, image)
    except Exception as exc:
        log.warning("[商店统计] 存帧失败（不影响主流程）：%s", exc)
        return None


class ShopPageStatsAction(CustomAction):
    """商店页元数据采集。param: {page, task?}；永远返回 True（统计是旁路，不阻断购买）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            raw = getattr(argv, "custom_action_param", None) or "{}"
            param = json.loads(raw)
            if isinstance(param, str):
                param = json.loads(param)
            page = str(param.get("page") or "").strip()
            task = str(param.get("task") or "ShopPurchase")
            account = _account_id(param.get("account"))
            if not page:
                log.warning("[商店统计] 缺少 page 参数，跳过（不阻断任务）")
                diag.notify("商店统计：pipeline 缺少 page 参数，已跳过", "warn")
                return True

            image = context.tasker.controller.post_screencap().wait().get()
            now = _now()
            currencies = parse_currency_results(_ocr(context, image, CURRENCY_ROI))
            if not currencies:
                log.info("[商店统计] %s 货币 OCR 无结果 roi=%r", page, CURRENCY_ROI)
            refresh = resolve_refresh(context, image, page, account, now)
            record = build_record(page, task, account, currencies, refresh, now)

            frame = None
            if record.get("stats_missing"):
                frame = _save_frame(context, "商店统计_%s" % page, image)
                if frame:
                    record["frame"] = str(frame)
            _append(record)

            detail = format_report(record)
            diag.stage("商店统计·%s" % page, detail, result="exit")
            if record.get("stats_missing"):
                diag.notify(detail, "warn")
            else:
                diag.notify(detail, "info")
            return True
        except Exception as exc:  # 统计失败绝不阻断商店任务
            log.warning("[商店统计] 采集失败（不阻断任务）：%s", exc)
            diag.notify("商店统计采集失败（不阻断任务）：%s" % exc, "warn")
            return True
