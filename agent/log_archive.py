"""maafw.log 归档器：让每个任务的失败证据不被后续任务覆盖。

背景（P-065 前置项）：MaaFramework 会在部分任务开始时重建 `debug/maafw.log`
（旧文件改名为 `maafw.bak.<时间>.log`，且旧 bak 可能被清理），导致前一个任务
的节点识别分数、动作结果、失败原因在跑完整队后查不到。壳层（MaaCrossCoreX）
不可控，因此改由 agent 侧启动一个守护线程：
1. 增量 tail `debug/maafw.log`，写入 `logs/maafw_archive/` 下**只追加不覆盖**的分段文件；
2. 扫描 `debug/maafw.bak.*.log`，把尚未归档的备份整份复制进归档目录；
3. 解析 Tasker.Task.* / Node.* 事件，按任务落盘 `logs/task_runs/*.json` 与
   `logs/task_index.jsonl`；任务失败时追加一行到 `logs/task_failures.log`。

只做观测，不改变任务行为。
"""

import json
import os
import re
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import diag

_POLL_INTERVAL = 0.5
_BAK_SCAN_INTERVAL = 10.0
_SOURCE_HEAD_BYTES = 256

_TS_RE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d+)\]")
_MSG_RE = re.compile(r"\[msg=([A-Za-z0-9_.]+)\]")
_TIMEOUT_RE = re.compile(r"Task timeout \[pretask\.name=([^\]]+)\].*?\[duration_since\(start_clock\)=(\d+)ms\]")
_ONERROR_RE = re.compile(r"save on error to (.+?\.png)\s*$")

_decoder = json.JSONDecoder()


def _root() -> Path:
    return Path(__file__).resolve().parent.parent


def _extract_details(line):
    """从一行日志里取出 `[details=...]` 的 JSON；失败返回 None。"""
    idx = line.find("[details=")
    if idx < 0:
        return None
    brace = line.find("{", idx)
    if brace < 0:
        return None
    try:
        obj, _ = _decoder.raw_decode(line, brace)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def _trim_reco(reco):
    """识别结果里 all/filtered 可能很长，只留前若干条，保留分数与文本。"""
    if not isinstance(reco, dict):
        return reco
    out = {
        "algorithm": reco.get("algorithm"),
        "box": reco.get("box"),
    }
    detail = reco.get("detail")
    if isinstance(detail, dict):
        trimmed = {}
        for key in ("all", "filtered", "best", "text", "score", "count"):
            if key not in detail:
                continue
            value = detail[key]
            if isinstance(value, list):
                trimmed[key] = value[:8]
            else:
                trimmed[key] = value
        out["detail"] = trimmed
    return out


# 跳过 stage 的名字形如「芯片合成·SKIP_<code>」，码由 chip_synth.SKIP_CODES 定义。
_SKIP_MARKER = "·SKIP_"


def _skip_code_from_stage(stage_name):
    """从 stage 名取跳过码；没有「·SKIP_」后缀就返回 None（不猜）。"""
    name = str(stage_name or "")
    pos = name.rfind(_SKIP_MARKER)
    if pos < 0:
        return None
    code = name[pos + len(_SKIP_MARKER):].strip()
    return code or None


class _TaskRecord:
    __slots__ = (
        "entry", "task_id", "start", "end", "result", "node_failures",
        "recognition_failures", "timeouts", "on_error", "segment",
        "steps_pos", "stages", "unmet", "evidence", "failure_step",
        "diagnosis_gap", "diagnosis_source",
    )

    def __init__(self, entry, task_id, ts, segment):
        self.entry = entry
        self.task_id = task_id
        self.start = ts
        self.end = None
        self.result = None
        self.node_failures = []
        self.recognition_failures = []
        self.timeouts = []
        self.on_error = None
        self.segment = segment
        self.steps_pos = None
        self.stages = []
        self.unmet = []
        self.evidence = []
        self.failure_step = None
        self.diagnosis_gap = []
        self.diagnosis_source = None

    def to_dict(self):
        start = self.start or ""
        duration = None
        try:
            if self.start and self.end:
                fmt = "%Y-%m-%d %H:%M:%S.%f"
                duration = round(
                    (datetime.strptime(self.end, fmt) - datetime.strptime(self.start, fmt)).total_seconds(), 3
                )
        except ValueError:
            pass
        succeeded = self.result == "succeeded"
        failure_reason = None
        if self.node_failures:
            failure_reason = "node_failed:" + self.node_failures[-1].get("node", "")
        if self.timeouts:
            failure_reason = "reco_timeout:" + self.timeouts[-1].get("node", "")
        if self.result == "failed" and self.diagnosis_gap:
            # 只有「字段缺失」才加前缀；缺了就不假装这条失败已经有结论。
            failure_reason = "undiagnosed:" + (failure_reason or "unknown")
        if succeeded and not self.timeouts:
            # P-133：探测型失败（试一下没命中、随后换路成功）不是失败原因；
            # 但带识别超时的成功任务要保留 reco_timeout，那是 P-122 的唯一线索。
            failure_reason = None
        complete = bool(self.failure_step and self.unmet and self.evidence)
        # 成功但期间有超时，或成功得太快（<3s）都值得复核。
        suspicious = bool(
            succeeded and (self.timeouts or (duration is not None and duration < 3))
        )
        skip_view = self._skip_view()
        return {
            "schema_version": 2,
            "entry": self.entry,
            "task_id": self.task_id,
            "result": self.result,
            "start": self.start,
            "end": self.end,
            "duration_s": duration,
            "failure_reason": failure_reason,
            "suspicious": suspicious,
            "failure_step": self.failure_step,
            "diagnosis_complete": complete,
            "diagnosis_source": self.diagnosis_source,
            "diagnosis_gap": self.diagnosis_gap,
            "stages": self.stages,
            "unmet": self.unmet,
            "evidence": self.evidence,
            "on_error_frame": self.on_error,
            "node_failures": self.node_failures,
            "recognition_failures": self.recognition_failures,
            "timeouts": self.timeouts,
            "probe_misses": self._probe_misses(),
            "raw_log": self.segment,
            # P-147：跳过视图恒定存在（没跳过就是 False/None/None），只派生不改既有键。
            "skipped": skip_view[0],
            "skip_code": skip_view[1],
            "skip_reason": skip_view[2],
        }

    def _skip_view(self):
        """P-147 跳过视图：只看 result=="skip" 的 stage，派生三个恒定键。

        只派生、不改既有语义 —— result / failure_reason / suspicious 一概不碰；
        skip_reason 取该 stage 的 detail，并按需补上码前缀，让归档里 grep 得到码。

        健壮性：stages 被清空/混进非 dict 行（历史脏数据）时跳过，整体再兜一层异常 ——
        归档宁可少一份派生视图，也不许因为解析异常丢掉整条 task_run 记录。
        """
        try:
            stage = None
            for item in self.stages or ():
                if not isinstance(item, dict):
                    continue
                if item.get("result") == "skip":
                    stage = item
            if stage is None:
                return False, None, None
            code = _skip_code_from_stage(stage.get("stage"))
            detail = stage.get("detail") or ""
            if code and detail and code not in detail:
                reason = "%s：%s" % (code, detail)
            else:
                reason = detail or code
            return True, code, reason
        except Exception as exc:  # noqa: BLE001 —— 归档入口只漏视图，不抛给调用方
            print("[log_archive] skip 视图派生失败: %r" % (exc,))
            return False, None, None

    def _probe_misses(self):
        """探测型失败视图（仅 succeeded）：节点失败只当探针未命中，供壳侧复盘。"""
        if self.result != "succeeded":
            return []
        misses = []
        for failure in self.node_failures:
            action = failure.get("action")
            if not isinstance(action, dict):
                action = {}
            misses.append(
                {
                    "ts": failure.get("ts"),
                    "node": failure.get("node"),
                    "node_id": failure.get("node_id"),
                    "hit_node": failure.get("hit_node"),
                    "action": action.get("name"),
                    "action_id": action.get("action_id"),
                    "action_success": action.get("success"),
                }
            )
        return misses


class Archiver:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.source = self.root / "debug" / "maafw.log"
        self.archive_dir = self.root / "logs" / "maafw_archive"
        self.imported_dir = self.archive_dir / "imported"
        self.task_runs_dir = self.root / "logs" / "task_runs"
        self.index_path = self.root / "logs" / "task_index.jsonl"
        self.failures_path = self.root / "logs" / "task_failures.log"
        self.state_path = self.archive_dir / "state.json"

        self._segment_path = None
        self._segment_name = None
        self._offset = 0
        self._first_line = ""
        self._pending = ""
        self._current = None
        self._seen_events = {}
        self._last_bak_scan = 0.0
        self._lock = threading.Lock()
        self._task_seq = 0
        # P-133：同一个 (node_id, action_id) 会被壳进程与 agent 进程各写一次，按任务去重。
        self._failure_keys = set()

    # ---- 路径与状态 -------------------------------------------------------
    def _ensure_dirs(self):
        for path in (self.archive_dir, self.imported_dir, self.task_runs_dir):
            path.mkdir(parents=True, exist_ok=True)

    def _load_state(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self._segment_name = data.get("segment")
        self._offset = int(data.get("offset") or 0)
        self._first_line = data.get("first_line") or ""
        if self._segment_name:
            candidate = self.archive_dir / self._segment_name
            if candidate.exists():
                self._segment_path = candidate
            else:
                self._segment_name = None
                self._offset = 0

    def _save_state(self):
        payload = {
            "source": str(self.source),
            "segment": self._segment_name,
            "offset": self._offset,
            "first_line": self._first_line,
        }
        tmp = self.state_path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def _drain_stale(self):
        """轮转前把旧文件尾部读完。

        2026-11-09 01:25 实机：MAA 在本任务结束时把 maafw.log 改名为
        `maafw.bak.<时间>.log` 并新建空文件，而归档线程还在轮询间隙里。
        旧实现只负责轮转、不读旧文件剩余部分，导致角斗场任务的
        `Tasker.Task.Failed` 落在间隙里丢失 —— task_runs 里整条任务消失。
        这里从旧偏移开始读最新 bak 的剩余部分，把结尾事件补齐。
        """
        try:
            backups = sorted(self.root.joinpath("debug").glob("maafw.bak.*.log"))
        except OSError:
            return
        for bak in reversed(backups):
            try:
                if bak.stat().st_size < self._offset:
                    continue
                with open(bak, "rb") as fh:
                    head = fh.read(_SOURCE_HEAD_BYTES).split(b"\n", 1)[0].decode(
                        "utf-8", "replace"
                    )
                    if head != self._first_line:
                        continue
                    fh.seek(self._offset)
                    chunk = fh.read()
            except OSError:
                continue
            text = self._pending + chunk.decode("utf-8", "replace")
            lines = text.split("\n")
            self._pending = lines.pop()
            self._append_segment("\n".join(lines) + ("\n" if lines else ""))
            for line in lines:
                if line:
                    self._handle_line(line)
            return

    def _rotate(self, first_line):
        if self._current is not None:
            # 兜底：旧文件尾部没能补齐结束事件时，也要留下一条记录，
            # 宁可标成 unknown 也不能让任务凭空消失。
            record = self._current
            record.end = record.end or datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
            record.result = record.result or "unknown"
            self._finalize(record)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self._segment_name = "maafw_%s.log" % stamp
        self._segment_path = self.archive_dir / self._segment_name
        self._offset = 0
        self._first_line = first_line
        self._pending = ""
        self._save_state()

    # ---- 归档写入 ---------------------------------------------------------
    def _append_segment(self, text):
        if not text:
            return
        try:
            with open(self._segment_path, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(text)
        except OSError:
            pass

    def _import_backups(self):
        try:
            backups = sorted(self.root.joinpath("debug").glob("maafw.bak.*.log"))
        except OSError:
            return
        for bak in backups:
            target = self.imported_dir / bak.name
            if target.exists():
                continue
            try:
                if bak.stat().st_size <= 0:
                    continue
                shutil.copy2(bak, target)
            except OSError:
                continue

    # ---- 事件解析 ---------------------------------------------------------
    def _task_output_path(self, record):
        start = record.start or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        stamp = start.replace("-", "").replace(":", "").replace(" ", "_")[:15]
        self._task_seq += 1
        safe_entry = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", record.entry or "task")[:40]
        name = "%s_%03d_%s_%s.json" % (stamp, self._task_seq, safe_entry, record.result or "running")
        return self.task_runs_dir / name

    def _steps_file_size(self):
        try:
            return (self.root / "logs" / "task_steps.jsonl").stat().st_size
        except OSError:
            return 0

    def _collect_steps(self, record):
        """把本任务窗口内 diag.py 写的 task_steps.jsonl 收进任务记录。"""
        if record.steps_pos is None:
            return
        path = self.root / "logs" / "task_steps.jsonl"
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                fh.seek(record.steps_pos)
                raw = fh.read()
        except (OSError, ValueError):
            return
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            kind = item.get("kind")
            if kind == "stage":
                record.stages.append(item)
                record.diagnosis_source = record.diagnosis_source or "diag"
            elif kind == "fail":
                record.unmet.append({
                    "cond": item.get("cond"),
                    "expect": item.get("expect"),
                    "actual": item.get("actual"),
                    "frame": item.get("frame"),
                })
                record.failure_step = item.get("stage") or item.get("cond")
                record.diagnosis_source = "diag"
            elif kind == "judge" and item.get("ok") is False:
                record.evidence.append({
                    "kind": "judge", "ts": item.get("ts"), "cond": item.get("cond"),
                    "expect": item.get("expect"), "actual": item.get("actual"),
                })
                record.diagnosis_source = "diag"
        if len(record.stages) > 80:
            record.stages = record.stages[-80:]

    def _enrich(self, record):
        """失败必须能回答三问；缺的用 maafw 归档原文补最低标准。"""
        self._collect_steps(record)
        if record.result != "failed":
            return
        snapshot = {
            "timeouts": record.timeouts,
            "node_failures": record.node_failures,
            "recognition_failures": record.recognition_failures,
            "on_error_frame": record.on_error,
        }
        segment = self.archive_dir / record.segment if record.segment else None
        filled = diag.backfill(snapshot, segment)
        if not record.unmet:
            record.unmet = filled["unmet"]
        if not record.evidence:
            record.evidence = filled["evidence"]
        if not record.failure_step:
            record.failure_step = filled["failure_step"]
        if not record.failure_step and record.stages:
            record.failure_step = record.stages[-1].get("stage")
        record.diagnosis_source = record.diagnosis_source or filled["diagnosis_source"]
        missing = []
        if not record.failure_step:
            missing.append("failure_step")
        if not record.unmet:
            missing.append("unmet")
        if not record.evidence:
            missing.append("evidence")
        record.diagnosis_gap = missing

    def _finalize(self, record):
        self._enrich(record)
        data = record.to_dict()
        try:
            path = self._task_output_path(record)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            with open(self.index_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(data, ensure_ascii=False) + "\n")
        except OSError:
            pass
        if record.result == "failed":
            lines = [
                "[%s] FAILED entry=%s task_id=%s node=%s reason=%s"
                % (
                    record.end or "",
                    record.entry,
                    record.task_id,
                    (data.get("failure_reason") or ""),
                    self._reason_text(record),
                )
            ]
            if record.on_error:
                lines.append("    frame=%s" % record.on_error)
            # 三问：卡在哪一步 / 读到什么 / 哪个条件没满足
            lines.append("    step=%s" % (data.get("failure_step") or "?"))
            lines.append("    read=%s" % self._evidence_text(data))
            lines.append("    unmet=%s" % self._unmet_text(data))
            if data.get("diagnosis_gap"):
                lines.append("    diagnosis_gap=%s（缺字段，已标 undiagnosed）"
                             % ",".join(data["diagnosis_gap"]))
            lines.append("    raw=%s" % record.segment)
            try:
                with open(self.failures_path, "a", encoding="utf-8") as fh:
                    fh.write("\n".join(lines) + "\n")
            except OSError:
                pass
        self._current = None

    @staticmethod
    def _evidence_text(data):
        items = []
        for ev in (data.get("evidence") or [])[:3]:
            if ev.get("kind") == "recognition":
                reco = ev.get("reco") or {}
                detail = reco.get("detail") or {}
                items.append("%s %s" % (ev.get("node"), json.dumps(detail, ensure_ascii=False)[:200]))
            elif ev.get("kind") == "judge":
                items.append("%s 期望(%s) 实际(%s)" % (ev.get("cond"), ev.get("expect"), ev.get("actual")))
            elif ev.get("kind") == "frame":
                items.append("frame=%s" % ev.get("path"))
        return " | ".join(items) if items else "无"

    @staticmethod
    def _unmet_text(data):
        items = []
        for item in (data.get("unmet") or [])[:3]:
            items.append("%s（期望 %s，实际 %s）"
                         % (item.get("cond"), item.get("expect"), item.get("actual")))
        return " | ".join(items) if items else "无"

    @staticmethod
    def _reason_text(record):
        if record.timeouts:
            last = record.timeouts[-1]
            return "%s 识别超时 %sms" % (last.get("node"), last.get("timeout_ms"))
        if record.node_failures:
            last = record.node_failures[-1]
            action = last.get("action") or {}
            return "动作 %s success=%s" % (action.get("name"), action.get("success"))
        return "未记录到节点级原因"

    def _handle_line(self, line):
        match = _TS_RE.match(line)
        if not match:
            return
        ts = match.group(1)

        # 这两类行没有 [msg=]（WRN / save_on_error），先单独收
        timeout = _TIMEOUT_RE.search(line)
        if timeout and self._current is not None:
            self._current.timeouts.append(
                {"ts": ts, "node": timeout.group(1), "timeout_ms": int(timeout.group(2))}
            )
            return
        on_error = _ONERROR_RE.search(line)
        if on_error and self._current is not None:
            self._current.on_error = on_error.group(1).strip()
            return

        msg_match = _MSG_RE.search(line)
        if not msg_match:
            return
        msg = msg_match.group(1)

        if msg.startswith("Tasker.Task."):
            key = (ts, msg, line[-80:])
            if key in self._seen_events:
                return
            self._seen_events[key] = True
            if len(self._seen_events) > 4000:
                self._seen_events.clear()
        else:
            key = (ts, msg)
            if key in self._seen_events:
                return
            self._seen_events[key] = True
            if len(self._seen_events) > 4000:
                self._seen_events.clear()

        details = _extract_details(line) or {}
        if msg == "Tasker.Task.Starting":
            self._current = _TaskRecord(
                details.get("entry"), details.get("task_id"), ts, self._segment_name
            )
            self._current.steps_pos = self._steps_file_size()
            self._failure_keys.clear()
            diag.reset_stage_budget()
        elif msg in ("Tasker.Task.Succeeded", "Tasker.Task.Failed"):
            record = self._current
            if record is None:
                return
            self._seen_events.pop(key, None)
            record.end = ts
            record.result = "failed" if msg.endswith("Failed") else "succeeded"
            self._finalize(record)
        elif self._current is None:
            return
        elif msg == "Node.PipelineNode.Failed":
            node_details = details.get("node_details")
            if not isinstance(node_details, dict):
                node_details = {}
            action = details.get("action_details")
            if not isinstance(action, dict):
                action = {}
            node_id = details.get("node_id")
            if node_details.get("node_id") is not None:
                node_id = node_details.get("node_id")
            failure_key = (node_id, action.get("action_id"))
            if failure_key != (None, None):
                if failure_key in self._failure_keys:
                    return
                self._failure_keys.add(failure_key)
            self._current.node_failures.append(
                {
                    "ts": ts,
                    "node": details.get("name"),
                    "node_id": node_id,
                    "hit_node": node_details.get("name"),
                    "action": action,
                }
            )
        elif msg == "Node.Recognition.Failed":
            self._current.recognition_failures.append(
                {
                    "ts": ts,
                    "node": details.get("name"),
                    "reco": _trim_reco(details.get("reco_details")),
                }
            )

    # ---- 主循环 -----------------------------------------------------------
    def poll_once(self):
        with self._lock:
            self._poll_source()

    def _poll_source(self):
        try:
            st = self.source.stat()
        except OSError:
            return

        if self._segment_path is None:
            self._rotate("")
            self._save_state()

        first_line = ""
        try:
            with open(self.source, "rb") as fh:
                first_line = fh.read(_SOURCE_HEAD_BYTES).split(b"\n", 1)[0].decode(
                    "utf-8", "replace"
                )
        except OSError:
            return

        if self._first_line and first_line and first_line != self._first_line:
            # 文件被重建（旧内容已改名为 bak），先把旧文件剩余部分读完，再另起分段
            self._drain_stale()
            self._rotate(first_line)
            self._import_backups()
        elif not self._first_line and first_line:
            self._first_line = first_line
            self._save_state()

        if st.st_size < self._offset:
            # 原地截断
            self._drain_stale()
            self._rotate(first_line)
            self._save_state()

        if st.st_size == self._offset:
            return

        try:
            with open(self.source, "rb") as fh:
                fh.seek(self._offset)
                chunk = fh.read()
        except OSError:
            return
        self._offset += len(chunk)
        text = self._pending + chunk.decode("utf-8", "replace")
        lines = text.split("\n")
        self._pending = lines.pop()
        self._append_segment("\n".join(lines) + ("\n" if lines else ""))
        for line in lines:
            if line:
                self._handle_line(line)
        self._save_state()

    def run(self):
        self._ensure_dirs()
        self._load_state()
        self._import_backups()
        self._last_bak_scan = time.time()
        while True:
            try:
                self.poll_once()
                if time.time() - self._last_bak_scan >= _BAK_SCAN_INTERVAL:
                    self._import_backups()
                    self._last_bak_scan = time.time()
            except Exception as exc:  # 归档失败不能影响任务
                print("[log_archive] poll error: %r" % (exc,))
            time.sleep(_POLL_INTERVAL)


def start(root=None):
    """启动归档守护线程；重复调用无副作用。"""
    if os.environ.get("MCC_LOG_ARCHIVE_DISABLED") == "1":
        return
    root = Path(root) if root else _root()
    archiver = Archiver(root)

    def _runner():
        try:
            archiver.run()
        except Exception as exc:
            print("[log_archive] stopped: %r" % (exc,))

    thread = threading.Thread(target=_runner, name="maafw-log-archive", daemon=True)
    thread.start()
    print("[log_archive] started, root=%s" % root)
