#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MCCX 一键诊断包导出（只读原始日志，只写一个 zip）。

给测试群用：把定位问题真正需要的那几样收成一个小 zip，而不是整个 logs。

用法::

    python tools/export_diagnostics.py [--app-dir <MCCX 根>] [--out <zip>] [--frames N] [--max-mb N]

默认 --app-dir 是本脚本所在目录的上一级（即包根），默认输出
<app>/logs/diagnose/MCCX-diagnose-YYYYMMDD-HHMMSS.zip。

收集清单（缺什么记 missing，绝不因此报错退出）：
  a. logs/task_failures.log（整份）
  b. logs/agent-*.log 里 mtime 最新的一份（>8MB 只留末尾 8MB）
  c. logs/log-*.log 里 mtime 最新的一份（壳日志，同样 8MB 尾部截断）
  d. logs/task_runs/*.json 最新 8 个（优先 *_failed.json），单个 >2MB 截断
  e. debug/on_error/*.png 最新 N 张（默认 3）
  f. config/instances/*.json（全部；zip 内为脱敏副本）
  g. interface.json 只取 version 字段
  h. diagnose/meta.json（生成时间/版本/平台/计数/缺失/截断/丢弃/逐文件 bytes）

脱敏只作用于 meta 与 config 副本，原始文件一律不改：
  * 路径里的 Windows 用户名 -> <user>
  * AdbSerial / ADB地址 的 IPv4 中间两段打码（127.0.0.1 -> 127.0.*.*），端口保留
  * android_id 的 16 位十六进制 -> 前 4 位 + ****

退出码：成功 0 并打印 DIAGNOSE_EXPORT_OK <zip>；失败 1 并打印
DIAGNOSE_EXPORT_FAIL <原因>。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import io
import json
import platform
import re
import sys
import time
import zipfile
from pathlib import Path

SCRIPT_VERSION = "1.0.0"

AGENT_LOG_TAIL_BYTES = 8 * 1024 * 1024
SHELL_LOG_TAIL_BYTES = 8 * 1024 * 1024
TASK_RUN_TAIL_BYTES = 2 * 1024 * 1024
TASK_RUN_COUNT = 8
DEFAULT_FRAMES = 3
DEFAULT_MAX_MB = 40.0

# 整份读取的兜底：真出现畸形大文件时宁可截断也不把内存打爆（会写进 meta 的 truncated）。
WHOLE_FILE_READ_CAP = 64 * 1024 * 1024

# 给 zip 目录结构、meta 自身与压缩头留的余量。
_META_RESERVE_BYTES = 64 * 1024

_TASK_RUN_SHRINK_STEPS = (1024 * 1024, 512 * 1024, 256 * 1024, 128 * 1024, 64 * 1024)
_LOG_SHRINK_STEPS = (4 * 1024 * 1024, 2 * 1024 * 1024, 1024 * 1024, 512 * 1024, 256 * 1024)


class ExportError(RuntimeError):
    """导出无法完成（不是「缺文件」这种可跳过的情形）。"""


# --------------------------------------------------------------------------
# 脱敏
# --------------------------------------------------------------------------

# 同时兼容原生路径（C:\Users\alice\）与 JSON 里的转义路径（C:\\Users\\alice\\）。
_USER_PATH_RE = re.compile(
    r"(?i)((?:[A-Za-z]:)?(?:\\{1,2}|/)Users(?:\\{1,2}|/))([^\\/\s\"',;:<>|*?]+)"
)
_IPV4_RE = re.compile(r"\b(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\b")
_ADB_SERIAL_VALUE_RE = re.compile(
    r"(?i)(\"(?:AdbSerial|ADB地址|adb_serial|adb地址)\"\s*:\s*\")([^\"]*)(\")"
)
_ANDROID_ID_RE = re.compile(
    r"(?i)((?:android[_-]?id|androidid)\"?\s*[:=]\s*\"?)([0-9a-f]{16})(?![0-9a-f])"
)


def _mask_ipv4(match):
    """127.0.0.1 -> 127.0.*.*：保留前两段，末尾端口由外层正则原样保留。"""
    return "%s.%s.*.*" % (match.group(1), match.group(2))


def _mask_serial(value):
    return _IPV4_RE.sub(_mask_ipv4, value)


def sanitize_text(text):
    """对一段文本做脱敏：用户名路径 / AdbSerial / android_id。"""
    if not text:
        return text
    text = _USER_PATH_RE.sub(lambda m: m.group(1) + "<user>", text)
    text = _ADB_SERIAL_VALUE_RE.sub(
        lambda m: m.group(1) + _mask_serial(m.group(2)) + m.group(3), text
    )
    text = _ANDROID_ID_RE.sub(lambda m: m.group(1) + m.group(2)[:4] + "****", text)
    return text


# --------------------------------------------------------------------------
# 文件读取
# --------------------------------------------------------------------------


def _sanitize_bytes(data):
    """对文本载荷做脱敏副本；二进制（PNG）与非 UTF-8 内容原样返回。"""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    cleaned = sanitize_text(text)
    return cleaned.encode("utf-8") if cleaned != text else data


def _drop_partial_utf8(raw):
    """丢掉截断处的半个 UTF-8 字符（尾部截取必然可能从多字节字符中间开始）。"""
    try:
        return raw.decode("utf-8", errors="ignore").encode("utf-8")
    except Exception:  # 极端二进制混入：原样返回，不阻塞导出
        return raw


def read_tail(path, limit, marker=True):
    """读文件末尾最多 limit 字节；返回 (bytes, truncated, original_size)。"""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ExportError("读不到 %s：%s" % (path, exc))
    if size <= limit:
        data = path.read_bytes()
        return data, False, size
    with open(path, "rb") as fh:
        fh.seek(size - limit)
        raw = fh.read()
    data = _drop_partial_utf8(raw)
    if marker:
        head = (
            "[诊断包] 原文 %d 字节，此处仅保留末尾 %d 字节（截断）\n" % (size, limit)
        ).encode("utf-8")
        data = head + data
    return data, True, size


def read_whole(path):
    """整份读取（超过兜底上限才截断并标记）。返回 (bytes, truncated, original_size)。"""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ExportError("读不到 %s：%s" % (path, exc))
    if size <= WHOLE_FILE_READ_CAP:
        return path.read_bytes(), False, size
    limit = AGENT_LOG_TAIL_BYTES
    with open(path, "rb") as fh:
        fh.seek(size - limit)
        raw = fh.read()
    return _drop_partial_utf8(raw), True, size


def _stat_mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _newest(paths):
    """按 mtime 倒序（同一时刻按文件名倒序，保证可复现）。"""
    return sorted(paths, key=lambda p: (_stat_mtime(p), p.name), reverse=True)


# --------------------------------------------------------------------------
# 收集
# --------------------------------------------------------------------------


class Payload(object):
    """一个待写进 zip 的条目。"""

    __slots__ = (
        "kind", "name", "path", "data", "truncated", "original_size",
        "limit", "dropped", "note",
    )

    def __init__(self, kind, name, path, data, truncated=False, original_size=0,
                 limit=None, dropped=None, note=""):
        self.kind = kind
        self.name = name
        self.path = path
        self.data = data
        self.truncated = truncated
        self.original_size = original_size
        self.limit = limit
        self.dropped = dropped
        self.note = note

    @property
    def bytes(self):
        return len(self.data)

    def info(self):
        return {
            "path": self.name,
            "bytes": self.bytes,
            "truncated": bool(self.truncated),
        }


def _read_version(app, missing):
    interface = app / "interface.json"
    if not interface.is_file():
        missing.append({"kind": "interface", "path": "interface.json", "reason": "未找到"})
        return None
    try:
        data = json.loads(interface.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        missing.append(
            {"kind": "interface", "path": "interface.json", "reason": "解析失败：%s" % exc}
        )
        return None
    version = data.get("version")
    if version in (None, ""):
        missing.append(
            {"kind": "interface", "path": "interface.json", "reason": "没有 version 字段"}
        )
        return None
    return str(version)


def _collect(app, frames, missing, warnings):
    payloads = []
    counts = {}

    # a. task_failures.log —— 整份（小）；畸形大文件才截断
    failures = app / "logs" / "task_failures.log"
    if failures.is_file():
        data, truncated, size = read_whole(failures)
        payloads.append(
            Payload(
                "task_failures",
                "logs/task_failures.log",
                failures,
                _sanitize_bytes(data),
                truncated,
                size,
                note="已脱敏副本",
            )
        )
        counts["task_failures"] = 1
    else:
        missing.append(
            {"kind": "task_failures", "path": "logs/task_failures.log", "reason": "未找到"}
        )

    # b / c. 最新 agent 日志 + 壳日志
    logs_dir = app / "logs"
    for kind, pattern, limit in (
        ("agent_log", "agent-*.log", AGENT_LOG_TAIL_BYTES),
        ("shell_log", "log-*.log", SHELL_LOG_TAIL_BYTES),
    ):
        candidates = list(logs_dir.glob(pattern)) if logs_dir.is_dir() else []
        candidates = [p for p in candidates if p.is_file()]
        if not candidates:
            missing.append(
                {"kind": kind, "path": "logs/%s" % pattern, "reason": "未找到"}
            )
            continue
        latest = _newest(candidates)[0]
        rel = "logs/%s" % latest.name
        try:
            data, truncated, size = read_tail(latest, limit)
        except ExportError as exc:
            missing.append({"kind": kind, "path": rel, "reason": str(exc)})
            continue
        payloads.append(
            Payload(
                kind,
                rel,
                latest,
                _sanitize_bytes(data),
                truncated,
                size,
                limit=limit,
                note="已脱敏副本",
            )
        )
        counts[kind] = 1
        if truncated:
            warnings.append("%s 超过 %d 字节，只保留末尾 %d 字节" % (rel, limit, limit))

    # d. task_runs：优先 *_failed.json，不足 8 个再用其它
    runs_dir = logs_dir / "task_runs"
    run_files = [p for p in runs_dir.glob("*.json") if p.is_file()] if runs_dir.is_dir() else []
    failed = [p for p in run_files if p.name.endswith("_failed.json")]
    others = [p for p in run_files if not p.name.endswith("_failed.json")]
    picked = _newest(failed)[:TASK_RUN_COUNT]
    if len(picked) < TASK_RUN_COUNT:
        picked += _newest(others)[: TASK_RUN_COUNT - len(picked)]
    if not picked:
        missing.append(
            {"kind": "task_runs", "path": "logs/task_runs/*.json", "reason": "未找到"}
        )
    for path in picked:
        rel = "logs/task_runs/%s" % path.name
        try:
            data, truncated, size = read_tail(path, TASK_RUN_TAIL_BYTES, marker=False)
        except ExportError as exc:
            missing.append({"kind": "task_runs", "path": rel, "reason": str(exc)})
            continue
        payloads.append(
            Payload(
                "task_runs",
                rel,
                path,
                _sanitize_bytes(data),
                truncated,
                size,
                limit=TASK_RUN_TAIL_BYTES,
                note="已脱敏副本",
            )
        )
    if picked:
        counts["task_runs"] = len(picked)

    # e. debug/on_error 最新 N 张帧
    frames_dir = app / "debug" / "on_error"
    pngs = [p for p in frames_dir.glob("*.png") if p.is_file()] if frames_dir.is_dir() else []
    if not pngs:
        missing.append(
            {"kind": "frames", "path": "debug/on_error/*.png", "reason": "未找到"}
        )
    else:
        newest = _newest(pngs)
        for path in newest[:frames]:
            try:
                data = path.read_bytes()
            except OSError as exc:
                missing.append(
                    {"kind": "frames", "path": "debug/on_error/%s" % path.name, "reason": str(exc)}
                )
                continue
            payloads.append(Payload("frames", "debug/on_error/%s" % path.name, path, data))
        counts["frames"] = min(frames, len(newest))
        if len(newest) < frames:
            missing.append(
                {
                    "kind": "frames",
                    "path": "debug/on_error/*.png",
                    "reason": "只找到 %d 张，要求 %d 张" % (len(newest), frames),
                }
            )

    # f. config/instances/*.json —— 全部，zip 内为脱敏副本
    inst_dir = app / "config" / "instances"
    instances = (
        sorted((p for p in inst_dir.glob("*.json") if p.is_file()), key=lambda p: p.name)
        if inst_dir.is_dir()
        else []
    )
    if not instances:
        missing.append(
            {"kind": "config_instances", "path": "config/instances/*.json", "reason": "未找到"}
        )
    for path in instances:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            missing.append(
                {
                    "kind": "config_instances",
                    "path": "config/instances/%s" % path.name,
                    "reason": str(exc),
                }
            )
            continue
        text = raw.decode("utf-8-sig", errors="replace")
        data = sanitize_text(text).encode("utf-8")
        payloads.append(
            Payload(
                "config_instances",
                "config/instances/%s" % path.name,
                path,
                data,
                note="已脱敏副本",
            )
        )
    if instances:
        counts["config_instances"] = len(instances)

    # g. interface.json 只取 version
    version = _read_version(app, missing)
    if version is not None:
        data = (
            json.dumps({"version": version, "source": "interface.json"}, ensure_ascii=False, indent=2)
            + "\n"
        ).encode("utf-8")
        payloads.append(Payload("version", "diagnose/version.json", None, data))
        counts["interface"] = 1

    return payloads, counts, version


# --------------------------------------------------------------------------
# 大小上限：帧 -> 大日志
# --------------------------------------------------------------------------


def _fit_budget(payloads, budget, dropped, warnings):
    """超预算时按「帧 → 大日志」顺序减少；就地改 payload 的 data/limit/dropped。"""

    def total():
        return sum(p.bytes for p in payloads if p.dropped is None)

    # 帧按 mtime 升序：丢弃从最旧开始，尽量保住最新一张
    frames = sorted((p for p in payloads if p.kind == "frames"), key=lambda p: _stat_mtime(p.path) if p.path else 0.0)
    logs = [p for p in payloads if p.kind in ("agent_log", "shell_log")]
    # task_runs 同样按 mtime 升序：整份丢弃时从最旧开始
    runs = sorted(
        (p for p in payloads if p.kind == "task_runs"),
        key=lambda p: _stat_mtime(p.path) if p.path else 0.0,
    )

    # 1) 帧：从最旧的开始丢，尽量保住最新的帧
    if total() > budget:
        for item in frames:
            if total() <= budget:
                break
            item.dropped = "总大小超限：先丢弃帧（帧 → 大日志 顺序，从最旧开始）"
            dropped.append(
                {
                    "kind": item.kind,
                    "path": item.name,
                    "bytes": item.bytes,
                    "reason": item.dropped,
                }
            )

    # 2) 帧全丢完还不够：逐步收紧大日志尾部（壳日志先、agent 日志后、再 task_runs）
    if total() > budget:
        for limit in _LOG_SHRINK_STEPS:
            for item in logs:
                if total() <= budget:
                    break
                if item.limit is None or item.limit <= limit:
                    continue
                if item.original_size <= limit:
                    continue
                data, _truncated, _size = read_tail(item.path, limit)
                item.data = data
                item.truncated = True
                item.limit = limit
                warnings.append("%s 因总大小超限收紧到末尾 %d 字节" % (item.name, limit))
                dropped.append(
                    {
                        "kind": item.kind,
                        "path": item.name,
                        "bytes": item.bytes,
                        "reason": "总大小超限：大日志尾部收紧到 %d 字节" % limit,
                    }
                )
        for limit in _TASK_RUN_SHRINK_STEPS:
            for item in runs:
                if total() <= budget:
                    break
                if item.limit is None or item.limit <= limit:
                    continue
                if item.original_size <= limit:
                    continue
                data, _truncated, _size = read_tail(item.path, limit, marker=False)
                item.data = data
                item.truncated = True
                item.limit = limit
                dropped.append(
                    {
                        "kind": item.kind,
                        "path": item.name,
                        "bytes": item.bytes,
                        "reason": "总大小超限：task_runs 截断到 %d 字节" % limit,
                    }
                )

    # 3) 还不够：整份丢 task_runs（最旧先）→ 壳日志 → agent 日志
    if total() > budget:
        for item in runs:
            if total() <= budget:
                break
            item.dropped = "总大小超限：整份丢弃 task_runs"
            dropped.append(
                {
                    "kind": item.kind,
                    "path": item.name,
                    "bytes": item.bytes,
                    "reason": item.dropped,
                }
            )
    for kind in ("shell_log", "agent_log"):
        if total() > budget:
            for item in [p for p in logs if p.kind == kind]:
                item.dropped = "总大小超限：整份丢弃大日志"
                dropped.append(
                    {
                        "kind": item.kind,
                        "path": item.name,
                        "bytes": item.bytes,
                        "reason": item.dropped,
                    }
                )

    if total() > budget:
        warnings.append("已按顺序丢弃，仍超出 --max-mb 预算（其余为必需项，未再丢）")


# --------------------------------------------------------------------------
# zip
# --------------------------------------------------------------------------


def _zip_date_time(mtime):
    try:
        stamp = time.localtime(mtime)
        if stamp.tm_year < 1980:
            return (1980, 1, 1, 0, 0, 0)
        return (
            stamp.tm_year,
            stamp.tm_mon,
            stamp.tm_mday,
            stamp.tm_hour,
            stamp.tm_min,
            stamp.tm_sec,
        )
    except Exception:
        return (1980, 1, 1, 0, 0, 0)


def _write_zip(out_path, payloads, meta_name, meta_bytes):
    buf = io.BytesIO()
    text_suffixes = (".json", ".log", ".txt", ".jsonl", ".md")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for item in payloads:
            if item.dropped is not None:
                continue
            mtime = _stat_mtime(item.path) if item.path else 0.0
            info = zipfile.ZipInfo(item.name, date_time=_zip_date_time(mtime))
            info.external_attr = 0o600 << 16
            info.compress_type = (
                zipfile.ZIP_DEFLATED
                if item.name.lower().endswith(text_suffixes)
                else zipfile.ZIP_STORED
            )
            zf.writestr(info, item.data)
    data = buf.getvalue()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as fh:
        fh.write(data)
    return len(data)


def _resolve_out(app, out):
    if out:
        path = Path(out).expanduser()
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        return path
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = app / "logs" / "diagnose"
    candidate = base / ("MCCX-diagnose-%s.zip" % stamp)
    index = 2
    while candidate.exists():
        candidate = base / ("MCCX-diagnose-%s-%d.zip" % (stamp, index))
        index += 1
    return candidate


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------


def export(app_dir, out=None, frames=DEFAULT_FRAMES, max_mb=DEFAULT_MAX_MB):
    """收集并写出诊断包，返回结果字典（不打印、不退出）。

    缺文件只记 missing；真正的失败（目录不存在、写 zip 失败）抛 ExportError。
    """
    app = Path(app_dir).expanduser()
    try:
        app = app.resolve()
    except OSError:
        pass
    if not app.is_dir():
        raise ExportError("--app-dir 不是目录：%s" % app)

    try:
        frames = max(0, int(frames))
    except (TypeError, ValueError):
        raise ExportError("--frames 必须是整数：%r" % (frames,))
    try:
        max_mb = float(max_mb)
    except (TypeError, ValueError):
        raise ExportError("--max-mb 必须是数字：%r" % (max_mb,))
    if max_mb <= 0:
        raise ExportError("--max-mb 必须大于 0：%r" % (max_mb,))

    out_path = _resolve_out(app, out)
    if out_path.exists() and out_path.is_dir():
        raise ExportError("--out 指向了目录：%s" % out_path)

    missing = []
    warnings = []
    dropped = []
    payloads, counts, version = _collect(app, frames, missing, warnings)
    payloads = sorted(payloads, key=lambda p: p.name)

    budget = int(max_mb * 1024 * 1024) - _META_RESERVE_BYTES
    _fit_budget(payloads, budget, dropped, warnings)

    kept = [p for p in payloads if p.dropped is None]
    now = _dt.datetime.now().astimezone()
    local_now = now.replace(microsecond=0).isoformat()
    utc_now = (
        now.astimezone(_dt.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )

    meta = {
        "script_version": SCRIPT_VERSION,
        "generated_at_local": local_now,
        "generated_at_utc": utc_now,
        "timezone": "%s (%s)" % (now.tzname() or time.tzname[0], now.strftime("%z")),
        "resource_version": version,
        "interface_version": version,
        "app_dir": str(app),
        "python_version": platform.python_version(),
        "python_full": sys.version.replace("\n", " "),
        "platform": platform.platform(),
        "max_mb": max_mb,
        "frames_requested": frames,
        "sanitize_scope": "meta / config 副本 / 日志与 task_runs 文本副本（只替换 Windows 用户名路径、ADB 序列、android_id；原文不改）",
        "counts": counts,
        "missing": missing,
        "dropped": dropped,
        "truncated": [p.info() for p in kept if p.truncated],
        "files": [p.info() for p in kept],
        "bytes_total": sum(p.bytes for p in kept),
        "files_note": "files 未包含 diagnose/meta.json 自身",
        "warnings": warnings,
    }
    meta_text = sanitize_text(json.dumps(meta, ensure_ascii=False, indent=2)) + "\n"
    meta_bytes = meta_text.encode("utf-8")
    kept.append(Payload("meta", "diagnose/meta.json", None, meta_bytes, note="诊断包清单"))

    zip_bytes = _write_zip(out_path, kept, "diagnose/meta.json", meta_bytes)

    entries = sorted(
        (
            {
                "path": p.name,
                "bytes": p.bytes,
                "truncated": bool(p.truncated),
                "kind": p.kind,
                "source": str(p.path) if p.path else "",
            }
            for p in kept
        ),
        key=lambda e: e["path"],
    )
    return {
        "ok": True,
        "zip_path": str(out_path),
        "zip_bytes": zip_bytes,
        "zip_mb": round(zip_bytes / (1024.0 * 1024.0), 2),
        "app_dir": str(app),
        "script_version": SCRIPT_VERSION,
        "resource_version": version,
        "counts": counts,
        "missing": missing,
        "dropped": dropped,
        "warnings": warnings,
        "entries": entries,
        "over_cap": zip_bytes > int(max_mb * 1024 * 1024),
    }


def _print_summary(result):
    print("诊断包已生成：%s" % result["zip_path"])
    print(
        "总大小：%.2f MB（%d 字节），version=%s，脚本=%s"
        % (
            result["zip_mb"],
            result["zip_bytes"],
            result.get("resource_version"),
            result.get("script_version"),
        )
    )
    print("收集文件 %d 个：" % len(result["entries"]))
    for entry in result["entries"]:
        flag = "（截断）" if entry["truncated"] else ""
        print("  %-52s %10d 字节%s" % (entry["path"], entry["bytes"], flag))
    if result["missing"]:
        print("缺失 %d 项：" % len(result["missing"]))
        for item in result["missing"]:
            print("  %s：%s（%s）" % (item.get("path"), item.get("reason"), item.get("kind")))
    if result["dropped"]:
        print("按大小上限减少 %d 项：" % len(result["dropped"]))
        for item in result["dropped"]:
            print("  %s：%s" % (item.get("path"), item.get("reason")))
    for warning in result["warnings"]:
        print("提示：%s" % warning)


def _utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv=None):
    _utf8_stdio()
    parser = argparse.ArgumentParser(
        description="打包 MCCX 诊断包（logs/task_failures.log + 最新帧 + 最新 agent 日志等）"
    )
    parser.add_argument(
        "--app-dir",
        default=None,
        help="MCCX 包根目录（缺省：本脚本所在目录的上一级）",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="输出 zip 路径（缺省：<app>/logs/diagnose/MCCX-diagnose-<时间>.zip）",
    )
    parser.add_argument(
        "--frames", type=int, default=DEFAULT_FRAMES, help="收集 debug/on_error 最新几张帧（默认 3）"
    )
    parser.add_argument(
        "--max-mb", type=float, default=DEFAULT_MAX_MB, help="zip 总大小上限，单位 MB（默认 40）"
    )
    args = parser.parse_args(argv)

    app_dir = args.app_dir
    if not app_dir:
        app_dir = str(Path(__file__).resolve().parent.parent)
    try:
        result = export(app_dir, out=args.out, frames=args.frames, max_mb=args.max_mb)
    except ExportError as exc:
        print("DIAGNOSE_EXPORT_FAIL %s" % exc)
        return 1
    except Exception as exc:  # 兜底：任何异常都只报一行 FAIL，不抛栈给测试群
        print("DIAGNOSE_EXPORT_FAIL %s: %s" % (type(exc).__name__, exc))
        return 1
    _print_summary(result)
    print("DIAGNOSE_EXPORT_OK %s" % result["zip_path"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
