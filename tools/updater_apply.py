#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MaaCrossCoreX 跨进程原地升级替换器（零第三方依赖，仅用 Python 3.12 标准库）。

由主程序写好 pending-update.json 后拉起：
    python.exe tools/updater_apply.py --plan <path/to/pending-update.json> [--no-restart]

核心保证：
1. 等待主程序 wait_pid 退出，超时则写 temp/update-failed.json 并退出，不碰安装目录；
2. 路径安全校验，拒绝绝对路径、盘符、.. 穿越；
3. 三层配置保护策略（Tier 1 绝不触碰 / Tier 2 仅缺省补齐 / Tier 3 官方白名单哈希合并）；
4. 全量事务备份 + 原子替换（含 Windows 短暂句柄重试）+ 任意异常全量回滚。
"""
from __future__ import annotations

import argparse
import ctypes
import datetime
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

SCHEMA_VERSION = 1

TIER1_NEVER_TOUCH = "TIER1_NEVER_TOUCH"
TIER2_ADD_IF_MISSING = "TIER2_ADD_IF_MISSING"
TIER3_OFFICIAL_MERGE = "TIER3_OFFICIAL_MERGE"
REGULAR_REPLACE = "REGULAR_REPLACE"

WHITELIST_REL = "config/purchase_whitelist.json"
APPSETTINGS_REL = "appsettings.json"
PATCH_META_REL = "patch-meta.json"

_TIER1_EXACT = frozenset(
    {
        "config/config.json",
        "config/device_identity.json",
        "config/maa_option.json",
        "task_memory.json",
        "jdc_state.json",
    }
)

_TIER1_PREFIXES = (
    "config/instances/",
    "config/resource_stats/",
    "config/task_memory/",
    "config/job_next/",
    "logs/",
    "debug/",
    "backup/",
    "temp/",
    "screenshots/",
    "sandbox/",
)

_TIER1_GLOBS = (
    "config/alien_shop_week_*.json",
    "config/chip_synth_filter_*.json",
    "config/limited_trade_*.json",
)

_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200


class UpdaterError(Exception):
    """可诊断的升级执行错误。"""

    def __init__(self, stage: str, message: str) -> None:
        super().__init__(message)
        self.stage = stage
        self.message = message


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_rel_posix(raw_path: str) -> str:
    """校验并归一化相对路径为 POSIX 形式；拒绝空路径、绝对路径、盘符与 '..' 段。"""
    if not isinstance(raw_path, str):
        raise UpdaterError("validate_path", f"路径必须为字符串: {raw_path!r}")
    normalized = raw_path.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized:
        raise UpdaterError("validate_path", "路径不能为空")
    if normalized.startswith("/") or normalized.startswith("~"):
        raise UpdaterError("validate_path", f"禁止绝对路径: {raw_path!r}")
    if ":" in normalized.split("/", 1)[0]:
        raise UpdaterError("validate_path", f"禁止带盘符路径: {raw_path!r}")
    parts = [p for p in normalized.split("/") if p != ""]
    if not parts or any(p in (".", "..") for p in parts):
        raise UpdaterError("validate_path", f"禁止路径穿越或非法段: {raw_path!r}")
    return "/".join(parts)


def resolve_under(root: Path, rel_posix: str) -> Path:
    """将已校验的相对路径解析到 root 下，并二次确认不逃逸 root。"""
    root_resolved = root.resolve()
    target = (root_resolved / Path(*rel_posix.split("/"))).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise UpdaterError("validate_path", f"目标路径逃逸根目录: {rel_posix!r}") from exc
    return target


def classify_config_path(rel_posix: str, target_exists: bool | None = None) -> str:
    """按三层配置保护策略对 POSIX 相对路径分类。

    appsettings.json 若 target_exists 为 True 则视为 TIER1_NEVER_TOUCH，
    若为 False 则允许写入（TIER2_ADD_IF_MISSING）；不传 target_exists 时默认返回 TIER2_ADD_IF_MISSING。
    """
    rel = normalize_rel_posix(rel_posix)
    rel_lower = rel.lower()

    if rel_lower in _TIER1_EXACT:
        return TIER1_NEVER_TOUCH
    for prefix in _TIER1_PREFIXES:
        if rel_lower.startswith(prefix):
            return TIER1_NEVER_TOUCH
    for pattern in _TIER1_GLOBS:
        if fnmatch.fnmatch(rel_lower, pattern):
            return TIER1_NEVER_TOUCH

    if rel_lower == APPSETTINGS_REL:
        if target_exists is True:
            return TIER1_NEVER_TOUCH
        return TIER2_ADD_IF_MISSING

    if rel_lower == WHITELIST_REL:
        return TIER3_OFFICIAL_MERGE

    if rel_lower.startswith("config/"):
        return TIER2_ADD_IF_MISSING

    return REGULAR_REPLACE


def compute_dual_sha256(data: bytes) -> tuple[str, str]:
    """返回 (raw_sha256_lower, normalized_sha256_lower)。

    归一化规则：去掉开头 UTF-8 BOM (0xEF 0xBB 0xBF)，将 CRLF 转为 LF 后计算 SHA-256 小写 hex。
    """
    raw_hash = hashlib.sha256(data).hexdigest().lower()
    normalized = data[3:] if data.startswith(b"\xef\xbb\xbf") else data
    normalized = normalized.replace(b"\r\n", b"\n")
    norm_hash = hashlib.sha256(normalized).hexdigest().lower()
    return raw_hash, norm_hash


def _is_pid_running_fallback(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_SYNCHRONIZE, False, int(pid))
        if not handle:
            return False
        try:
            wait_res = kernel32.WaitForSingleObject(handle, 0)
            return wait_res == _WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_for_pid_exit(pid: int, timeout_sec: float = 45.0) -> bool:
    """等待指定 PID 退出。返回 True 表示已退出，False 表示超时。"""
    if pid <= 0:
        return True
    timeout_sec = max(0.0, float(timeout_sec))

    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(_SYNCHRONIZE, False, int(pid))
        if not handle:
            # 进程已不存在或无法打开同步句柄（兜底再查一次）
            return True
        try:
            timeout_ms = int(timeout_sec * 1000)
            wait_res = kernel32.WaitForSingleObject(handle, timeout_ms)
            if wait_res == _WAIT_OBJECT_0:
                return True
            if wait_res == _WAIT_TIMEOUT:
                return False
        finally:
            kernel32.CloseHandle(handle)

    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not _is_pid_running_fallback(pid):
            return True
        time.sleep(0.1)
    return not _is_pid_running_fallback(pid)


def _atomic_replace_file(
    src: Path,
    dst: Path,
    *,
    retries: int = 8,
    retry_delay_sec: float = 0.35,
) -> None:
    """将 src 原子替换到 dst（同目录临时文件 + os.replace），对 Windows 短暂句柄占用做重试。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst.parent / f".{dst.name}.mccx-tmp"
    shutil.copy2(src, tmp_path)
    last_exc: Exception | None = None
    try:
        for attempt in range(max(1, retries)):
            try:
                os.replace(tmp_path, dst)
                return
            except PermissionError as exc:
                last_exc = exc
                if attempt + 1 < retries:
                    time.sleep(retry_delay_sec)
        if last_exc is not None:
            raise last_exc
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _write_json_file(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.mccx-tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _launch_restart_exe(restart_exe: str | None, restart_args: list[str], install_root: Path) -> None:
    if not restart_exe:
        return
    exe_path = Path(restart_exe)
    if not exe_path.is_file():
        return
    creationflags = 0
    if os.name == "nt":
        creationflags = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [str(exe_path), *[str(a) for a in restart_args]],
        cwd=str(install_root),
        creationflags=creationflags,
        close_fds=True,
    )


def _collect_stage_files(stage_dir: Path) -> list[tuple[str, Path]]:
    items: list[tuple[str, Path]] = []
    if not stage_dir.is_dir():
        raise UpdaterError("validate_stage", f"stage_dir 不存在: {stage_dir}")
    for root_str, _dirs, files in os.walk(stage_dir):
        root_p = Path(root_str)
        for fname in files:
            full = root_p / fname
            rel_raw = full.relative_to(stage_dir).as_posix()
            rel = normalize_rel_posix(rel_raw)
            items.append((rel, full))
    items.sort(key=lambda pair: pair[0])
    return items


def _rollback_transaction(
    install_root: Path,
    backup_overwritten_dir: Path,
    backup_deleted_dir: Path,
    created_rels: list[str],
) -> None:
    # 1) 逆序删除本次新建的文件
    for rel in reversed(created_rels):
        try:
            target = resolve_under(install_root, rel)
            if target.is_file() or target.is_symlink():
                target.unlink()
        except Exception:
            pass

    # 2) 还原被覆盖的文件
    if backup_overwritten_dir.is_dir():
        for root_str, _dirs, files in os.walk(backup_overwritten_dir):
            root_p = Path(root_str)
            for fname in files:
                src = root_p / fname
                rel = normalize_rel_posix(src.relative_to(backup_overwritten_dir).as_posix())
                dst = resolve_under(install_root, rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)

    # 3) 还原被删除的文件
    if backup_deleted_dir.is_dir():
        for root_str, _dirs, files in os.walk(backup_deleted_dir):
            root_p = Path(root_str)
            for fname in files:
                src = root_p / fname
                rel = normalize_rel_posix(src.relative_to(backup_deleted_dir).as_posix())
                dst = resolve_under(install_root, rel)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)


def apply_plan(plan_path: Path, *, no_restart: bool = False) -> dict:
    plan_path = plan_path.resolve()
    if not plan_path.is_file():
        raise UpdaterError("load_plan", f"pending-update.json 不存在: {plan_path}")

    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    if plan.get("schema_version") != SCHEMA_VERSION:
        raise UpdaterError("load_plan", f"不支持的 schema_version: {plan.get('schema_version')!r}")

    install_root = Path(plan["install_root"]).resolve()
    stage_dir = Path(plan["stage_dir"]).resolve()
    backup_dir = Path(plan["backup_dir"]).resolve()
    target_version = str(plan.get("target_version") or "")
    wait_pid = int(plan.get("wait_pid") or 0)
    wait_timeout_sec = float(plan.get("wait_timeout_sec") if plan.get("wait_timeout_sec") is not None else 45.0)
    restart_exe = plan.get("restart_exe")
    restart_args = list(plan.get("restart_args") or [])
    raw_deleted_paths = list(plan.get("deleted_paths") or [])
    official_hashes = {str(h).strip().lower() for h in (plan.get("official_whitelist_hashes") or []) if str(h).strip()}

    failed_receipt_path = install_root / "temp" / "update-failed.json"
    completed_receipt_path = install_root / "temp" / "update-completed.json"

    # 1) 等待旧主进程退出
    if wait_pid > 0:
        exited = wait_for_pid_exit(wait_pid, timeout_sec=wait_timeout_sec)
        if not exited:
            err_msg = f"等待主进程 PID={wait_pid} 退出超时（{wait_timeout_sec}s），已中止更新且未修改任何文件"
            _write_json_file(
                failed_receipt_path,
                {
                    "schema_version": SCHEMA_VERSION,
                    "stage": "wait_pid",
                    "target_version": target_version,
                    "failed_at": utc_now_iso(),
                    "error": err_msg,
                },
            )
            raise UpdaterError("wait_pid", err_msg)

    # 2) 校验 stage_dir 与 deleted_paths
    try:
        stage_files = _collect_stage_files(stage_dir)
        deleted_rels = [normalize_rel_posix(p) for p in raw_deleted_paths]
    except UpdaterError as exc:
        _write_json_file(
            failed_receipt_path,
            {
                "schema_version": SCHEMA_VERSION,
                "stage": exc.stage,
                "target_version": target_version,
                "failed_at": utc_now_iso(),
                "error": exc.message,
            },
        )
        raise

    # 3) 规划写操作与删除操作
    # 每个写项: (src_path, target_rel, target_path)
    planned_writes: list[tuple[Path, str, Path]] = []
    whitelist_saved_as_new = False

    for rel, src in stage_files:
        if rel.lower() == PATCH_META_REL:
            continue
        dst = resolve_under(install_root, rel)
        exists = dst.exists()
        tier = classify_config_path(rel, target_exists=exists)

        if tier == TIER1_NEVER_TOUCH:
            continue

        if tier == TIER2_ADD_IF_MISSING:
            if exists:
                continue
            planned_writes.append((src, rel, dst))
            continue

        if tier == TIER3_OFFICIAL_MERGE:
            if not exists:
                planned_writes.append((src, rel, dst))
            else:
                local_raw, local_norm = compute_dual_sha256(dst.read_bytes())
                if local_raw in official_hashes or local_norm in official_hashes:
                    planned_writes.append((src, rel, dst))
                else:
                    new_rel = f"{rel}.new"
                    new_dst = resolve_under(install_root, new_rel)
                    planned_writes.append((src, new_rel, new_dst))
                    whitelist_saved_as_new = True
            continue

        planned_writes.append((src, rel, dst))

    planned_deletes: list[tuple[str, Path]] = []
    for rel in deleted_rels:
        # 绝不删除任何 config/** 或 Tier 1 运行态路径
        if rel.lower().startswith("config/") or classify_config_path(rel, target_exists=True) != REGULAR_REPLACE:
            continue
        dst = resolve_under(install_root, rel)
        if dst.is_file():
            planned_deletes.append((rel, dst))

    # 4) 执行事务：先备份再替换与删除；任何异常立即全量回滚
    backup_overwritten_dir = backup_dir / "overwritten"
    backup_deleted_dir = backup_dir / "deleted"
    if backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)
    backup_overwritten_dir.mkdir(parents=True, exist_ok=True)
    backup_deleted_dir.mkdir(parents=True, exist_ok=True)

    created_rels: list[str] = []
    updated_count = 0
    deleted_count = 0

    try:
        for src, rel, dst in planned_writes:
            if dst.exists():
                bkp = resolve_under(backup_overwritten_dir, rel)
                bkp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bkp)
            else:
                created_rels.append(rel)
            _atomic_replace_file(src, dst)
            updated_count += 1

        for rel, dst in planned_deletes:
            if dst.exists():
                bkp = resolve_under(backup_deleted_dir, rel)
                bkp.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(bkp))
                deleted_count += 1
    except Exception as exc:
        _rollback_transaction(install_root, backup_overwritten_dir, backup_deleted_dir, created_rels)
        err_text = f"{type(exc).__name__}: {exc}"
        _write_json_file(
            failed_receipt_path,
            {
                "schema_version": SCHEMA_VERSION,
                "stage": "apply",
                "target_version": target_version,
                "failed_at": utc_now_iso(),
                "error": err_text,
                "traceback": traceback.format_exc(),
            },
        )
        if not no_restart:
            _launch_restart_exe(restart_exe, restart_args, install_root)
        raise UpdaterError("apply", err_text) from exc

    # 5) 成功收尾：清理 stage_dir、backup_dir、pending-update.json、旧 update-failed.json
    shutil.rmtree(stage_dir, ignore_errors=True)
    shutil.rmtree(backup_dir, ignore_errors=True)
    for stale in (plan_path, failed_receipt_path):
        if stale.exists():
            try:
                stale.unlink()
            except OSError:
                pass

    receipt = {
        "schema_version": SCHEMA_VERSION,
        "target_version": target_version,
        "completed_at": utc_now_iso(),
        "updated_count": updated_count,
        "deleted_count": deleted_count,
        "whitelist_saved_as_new": whitelist_saved_as_new,
    }
    _write_json_file(completed_receipt_path, receipt)

    if not no_restart:
        _launch_restart_exe(restart_exe, restart_args, install_root)

    return receipt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="MaaCrossCoreX 跨进程原地升级替换器")
    parser.add_argument("--plan", type=Path, required=True, help="pending-update.json 路径")
    parser.add_argument("--no-restart", action="store_true", help="完成后不拉起 restart_exe（离线单测用）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        receipt = apply_plan(args.plan, no_restart=args.no_restart)
    except UpdaterError as exc:
        print(f"UPDATER_APPLY_FAIL stage={exc.stage} error={exc.message}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"UPDATER_APPLY_FAIL stage=unexpected error={exc}", file=sys.stderr)
        return 1

    print(
        "UPDATER_APPLY_PASS version={} updated={} deleted={} whitelist_new={}".format(
            receipt["target_version"],
            receipt["updated_count"],
            receipt["deleted_count"],
            receipt["whitelist_saved_as_new"],
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
