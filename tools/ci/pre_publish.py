#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""发布前只读聚合校验。

按固定顺序运行以下现有检查：

1. ``tools/ci/check_copies.py --json``
2. ``tools/ci/check_antipatterns.py --json``
3. ``tools/ci/check_docs_index.py --json``（索引登记、首行级别、台账行数、子目录自索引）
4. ``tools/gen_task_flow.py --check``（docs/流程图 与当前 pipeline 是否逐字一致）
5. ``tools/run_agent_tests.py``（Agent 测试总运行器；无参数即默认跑全量）
6. ``tools/resource_manifest.py --output <临时文件>``
7. ``tools/validate_resource.py``

manifest 只写入系统临时目录，并在汇总前删除。本工具不复制、删除、安装或
修复仓库内容。``tools/ci/pre_commit_scope.py --self-test`` 只适用于提交作用域
自检，不属于发布前检查，因此不会调用。

退出码：全部通过 0；任一子检查失败 1；参数错误 2。
"""

from __future__ import annotations

import argparse
import json
import locale
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence


DEFAULT_ROOT = Path(__file__).resolve().parents[2]
CHECK_COPIES = "tools/ci/check_copies.py"
CHECK_ANTIPATTERNS = "tools/ci/check_antipatterns.py"
CHECK_DOCS_INDEX = "tools/ci/check_docs_index.py"
CHECK_TASK_FLOW = "tools/gen_task_flow.py"
CHECK_AGENT_TESTS = "tools/run_agent_tests.py"
RESOURCE_MANIFEST = "tools/resource_manifest.py"
VALIDATE_RESOURCE = "tools/validate_resource.py"


def _python_executable(root: Path) -> str:
    """Prefer the repository's MaaFramework venv when it is available."""
    workspace = root.parents[3] if len(root.parents) > 3 else root
    candidate = workspace / "sandbox" / "venv" / "Scripts" / "python.exe"
    return str(candidate) if candidate.is_file() else sys.executable


def _existing_directory(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_dir():
        raise argparse.ArgumentTypeError(f"not a directory: {value}")
    return path.resolve()


def _decode_output(data: bytes) -> str:
    """Decode child output without treating a terminal code page as fatal."""
    if not data:
        return ""

    encodings = [
        "utf-8-sig",
        locale.getpreferredencoding(False),
        "gb18030",
        "utf-8",
    ]
    seen: set[str] = set()
    for encoding in encodings:
        if encoding.casefold() in seen:
            continue
        seen.add(encoding.casefold())
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _check_record(
    name: str,
    command: Sequence[str],
    *,
    exit_code: int,
    duration_seconds: float,
    stdout: str = "",
    stderr: str = "",
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "command": list(command),
        "duration_seconds": duration_seconds,
        "error": error,
        "exit_code": exit_code,
        "name": name,
        "stderr": stderr,
        "stdout": stdout,
    }


def _run_check(
    name: str,
    script_relative: str,
    root: Path,
    extra_args: Sequence[str] = (),
    *,
    display_args: Sequence[str] | None = None,
) -> dict[str, Any]:
    script = root / script_relative
    python_executable = _python_executable(root)
    actual_command = [python_executable, script_relative, *extra_args]
    shown_args = extra_args if display_args is None else display_args
    display_command = [python_executable, script_relative, *shown_args]
    started = time.perf_counter()

    if not script.is_file():
        return _check_record(
            name,
            display_command,
            exit_code=127,
            duration_seconds=round(time.perf_counter() - started, 6),
            error=f"missing script: {script_relative}",
        )

    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    try:
        completed = subprocess.run(
            actual_command,
            cwd=root,
            capture_output=True,
            check=False,
            env=environment,
        )
    except OSError as exc:
        return _check_record(
            name,
            display_command,
            exit_code=127,
            duration_seconds=round(time.perf_counter() - started, 6),
            error=f"cannot execute {script_relative}: {exc}",
        )

    return _check_record(
        name,
        display_command,
        exit_code=int(completed.returncode),
        duration_seconds=round(time.perf_counter() - started, 6),
        stdout=_decode_output(completed.stdout),
        stderr=_decode_output(completed.stderr),
    )


def _matching_manifest_error(checks: list[dict[str, Any]], error: str) -> None:
    for check in checks:
        if check["name"] == "resource_manifest":
            check["error"] = error
            check["exit_code"] = 2
            return


def collect_checks(root: Path) -> list[dict[str, Any]]:
    """Run the checks in stable order, without short-circuiting failures."""
    checks = [
        _run_check(
            "check_copies",
            CHECK_COPIES,
            root,
            ("--json", "--root", str(root)),
        ),
        _run_check(
            "check_antipatterns",
            CHECK_ANTIPATTERNS,
            root,
            ("--json", "--root", str(root)),
        ),
        # 文档索引与台账行数（docs/项目规范.md §25.3）：默认必跑，失败即 overall 失败。
        _run_check(
            "check_docs_index",
            CHECK_DOCS_INDEX,
            root,
            ("--json", "--root", str(root)),
        ),
        # 流程图文档与 pipeline 是否同步（§25.3）：文档落后于 pipeline 即失败，         # 提示重跑 tools/gen_task_flow.py，避免「改了流程不更新图」。
        _run_check(
            "check_task_flow",
            CHECK_TASK_FLOW,
            root,
            ("--root", str(root), "--check"),
            display_args=("--root", "<root>", "--check"),
        ),
        # Agent 测试是硬门槛：默认全量跑，失败即计入最终失败，没有跳过开关。
        _run_check("run_agent_tests", CHECK_AGENT_TESTS, root),
    ]
    fd = -1
    manifest_path: Path | None = None
    try:
        fd, path_name = tempfile.mkstemp(prefix="mccx-pre-publish-", suffix=".json")
        manifest_path = Path(path_name)
        os.close(fd)
        fd = -1
        checks.append(
            _run_check(
                "resource_manifest",
                RESOURCE_MANIFEST,
                root,
                ("--output", str(manifest_path)),
                display_args=("--output", "<temporary>/resource_manifest.json"),
            )
        )
    except OSError as exc:
        checks.append(
            _check_record(
                "resource_manifest",
                [_python_executable(root), RESOURCE_MANIFEST, "--output", "<temporary>"],
                exit_code=2,
                duration_seconds=0.0,
                error=f"cannot create temporary manifest: {exc}",
            )
        )
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass

    checks.append(_run_check("validate_resource", VALIDATE_RESOURCE, root))

    if manifest_path is not None:
        try:
            manifest_path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            _matching_manifest_error(checks, f"cannot remove temporary manifest: {exc}")

    return checks


def _build_payload(root: Path, checks: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "checks": checks,
        "generated_artifacts": [],
        "overall_ok": all(check["exit_code"] == 0 for check in checks),
        "root": str(root),
    }


def _print_human_result(payload: dict[str, Any]) -> None:
    print("== 发布前聚合校验（只读）==")
    print(f"仓库根: {payload['root']}")
    for index, check in enumerate(payload["checks"], 1):
        status = "PASS" if check["exit_code"] == 0 else "FAIL"
        print(
            f"\n[{index}/{len(payload['checks'])}] {check['name']}: {status} "
            f"(exit={check['exit_code']}, {check['duration_seconds']:.3f}s)"
        )
        print("命令: " + " ".join(check["command"]))
        if check["error"]:
            print(f"错误: {check['error']}")
        if check["stdout"]:
            print("[stdout]")
            print(check["stdout"].rstrip())
        if check["stderr"]:
            print("[stderr]")
            print(check["stderr"].rstrip())
    print(f"\n总体结论: {'通过' if payload['overall_ok'] else '失败'}")
    print("生成产物: 无（临时 manifest 已清理）")


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass
    parser = argparse.ArgumentParser(description="发布前只读聚合校验")
    parser.add_argument("--json", action="store_true", help="输出稳定排序的 JSON")
    parser.add_argument(
        "--root",
        type=_existing_directory,
        default=DEFAULT_ROOT,
        help="仓库根目录（默认按脚本位置推断）",
    )
    args = parser.parse_args(argv)

    checks = collect_checks(args.root)
    payload = _build_payload(args.root, checks)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        _print_human_result(payload)
    return 0 if payload["overall_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
