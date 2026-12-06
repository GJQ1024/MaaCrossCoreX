#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一运行 tools/test_*.py，并把「假绿」判成失败。

背景：本机 venv 里没装 pytest 时，pytest 风格（模块级 def test_xxx() 裸函数）的用例
在 python -m unittest tools.test_xxx 下会输出 Ran 0 tests + OK + 退出码 0，看起来全绿，
实际一条都没跑。上一轮就是被这种假绿骗过，把三条没有覆盖的问题当成了「有测试覆盖」。

本脚本对每个测试文件同时做两件事，结果合并计数：

1. 用 unittest.defaultTestLoader.loadTestsFromModule 收集并运行 unittest 风格用例；
2. 收集模块级 test / test_* 裸函数（无参数，或参数全部有默认值），逐个调用并捕获异常。

假绿判定：若某文件最终收集到的可执行用例数为 0，一律判为 NO_TESTS_COLLECTED 并计入
失败 —— 不管它是空文件、只有辅助代码，还是「名字像测试但一条都没跑起来」。

不依赖 pytest，也不依赖任何第三方库；只读被测试代码，不改动它们。

输出格式：
    每个文件一行  path  passed=N failed=M skipped=0 style=unittest|pytest|mixed
    （一条可执行用例都没收集到的文件，style 记为 none 并打上 [NO_TESTS_COLLECTED]）
    汇总行  文件 K / 通过 X / 失败 Y / 假绿 Z  与  结论: 通过|失败

退出码：
    0  全部通过且没有假绿
    1  任一用例失败、任一文件导入失败，或任一文件判为假绿
    2  命令行参数错误（由 argparse 返回）
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import importlib.util
import inspect
import io
import os
import sys
import time
import traceback
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
SELF_NAME = Path(__file__).resolve().name
TEST_GLOB = "test_*.py"

STATUS_PASS = "PASS"
STATUS_FAIL = "FAIL"
STATUS_IMPORT_ERROR = "IMPORT_ERROR"
STATUS_FAKE_GREEN = "NO_TESTS_COLLECTED"

# 明确排除的「名字像测试、其实是辅助脚本」：文件名 -> 原因。
# 目前没有需要排除的文件；留着这个表是为了下次发现时改一处即可。
EXCLUDED_TESTS: dict[str, str] = {}

# 单个文件被捕获输出时最多回显多少行。
OUTPUT_LIMIT = 40

# 测试文件常有模块级 `sys.modules["maa"] = 假包` 且不还原；本运行器是同一进程按
# 文件名顺序跑完全部文件，前一个文件的假 maa 会漏给后一个文件，制造与真实代码无关
# 的 AttributeError / ModuleNotFoundError。这里在跑每个文件前快照 maa*，跑完（含
# 异常）原样还原：只隔离污染，不改任何测试文件。
MAA_ROOT = "maa"


def snapshot_maa_modules() -> dict:
    """记下当前 sys.modules 里所有 maa 顶层/子模块（含不确定的假包）。"""
    return {
        name: module
        for name, module in sys.modules.items()
        if name == MAA_ROOT or name.startswith(MAA_ROOT + ".")
    }


def restore_maa_modules(snapshot: dict) -> None:
    """把 maa* 恢复成快照状态：快照里没有的删掉，有换回原对象。"""
    for name in list(sys.modules):
        if name == MAA_ROOT or name.startswith(MAA_ROOT + "."):
            if name not in snapshot:
                del sys.modules[name]
    sys.modules.update(snapshot)


@dataclass
class CaseFailure:
    """一条失败记录：用例名、类别、一行摘要和完整 traceback。"""

    name: str
    kind: str
    message: str
    traceback_text: str = ""


@dataclass
class FileResult:
    """一个测试文件的运行结果。"""

    display: str
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    unittest_cases: int = 0
    pytest_cases: int = 0
    style: str = "none"
    status: str = STATUS_PASS
    failures: list[CaseFailure] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    output: str = ""

    @property
    def collected(self) -> int:
        """真正执行过的用例数（通过 + 失败 + 跳过）。"""
        return self.passed + self.failed + self.skipped


def configure_stdout() -> None:
    """在 Windows 终端里稳定输出中文。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            pass


def is_test_name(name: str) -> bool:
    """判断一个函数名是否算用例名。

    与 pytest 默认的 python_functions = test* 对齐，但只放宽到「test」本身，
    免得把 testify / tests_helper 这类辅助函数当成用例。
    """
    return name == "test" or name.startswith("test_")


def wrap_names(names: Sequence[str], indent: str = "    ", width: int = 100) -> list[str]:
    """把一串文件名折成若干行，避免一行过长。"""
    lines: list[str] = []
    current = indent
    for index, name in enumerate(names):
        token = name if index == 0 else "、" + name
        if current.strip() and len(current) + len(token) > width:
            lines.append(current)
            current = indent + name
        else:
            current += token
    if current.strip():
        lines.append(current)
    return lines


def indent_lines(text: str, prefix: str = " " * 8) -> list[str]:
    """给多行文本统一加缩进。"""
    return [prefix + line for line in text.splitlines()]


def describe_exception(exc: BaseException) -> str:
    """把异常压成一行：类型、消息，以及最后一个栈帧的文件:行号 与源码行。"""
    head = type(exc).__name__
    message = str(exc).strip()
    if message:
        head += ": " + first_line(message)
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        frame = frames[-1]
        head += " @ " + Path(frame.filename).name + ":" + str(frame.lineno)
        source = (frame.line or "").strip()
        if source:
            head += ": " + source
    return head


def last_line(text: str) -> str:
    """取最后一个非空行，用于把 traceback 压成一行摘要。"""
    for line in reversed(text.splitlines()):
        if line.strip():
            return line.strip()
    return "（无异常信息）"


def first_line(text: str) -> str:
    """取第一个非空行，用于把多行异常压成一行摘要。"""
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return "（无异常信息）"


def discover(
    only: Sequence[str],
) -> tuple[list[Path], list[tuple[str, str]], list[str], int]:
    """返回（待运行文件、被跳过的文件及原因、文件名不匹配的脚本、被 --only 过滤掉的数量）。"""
    runnable: list[Path] = []
    skipped: list[tuple[str, str]] = []
    others: list[str] = []
    filtered_out = 0

    for path in sorted(TOOLS_DIR.glob("*.py")):
        name = path.name
        if name == SELF_NAME:
            skipped.append((name, "运行器自身，不参与测试发现"))
            continue
        if not path.match(TEST_GLOB):
            others.append(name)
            continue
        reason = EXCLUDED_TESTS.get(name)
        if reason:
            skipped.append((name, reason))
            continue
        runnable.append(path)

    if only:
        keys = list(only)
        selected = [path for path in runnable if any(key in path.name for key in keys)]
        filtered_out = len(runnable) - len(selected)
        runnable = selected

    return runnable, skipped, others, filtered_out


def looks_like_test_names(path: Path) -> list[str]:
    """用 AST 找出「看起来像测试」的名字：任意作用域里 test_ 前缀的函数/方法。"""
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, UnicodeError, SyntaxError):
        return []
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if is_test_name(node.name):
                names.append(node.name)
    return names


def load_test_module(path: Path) -> types.ModuleType:
    """按文件路径导入测试模块，模块名唯一，避免同名文件互相覆盖。"""
    module_name = "mcc_agent_test_" + path.stem
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError("无法为 " + str(path) + " 建立模块说明符")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def case_label(case: unittest.TestCase) -> str:
    """给 unittest 用例一个短名字：类名.方法名。"""
    method = getattr(case, "_testMethodName", None)
    if method:
        return type(case).__name__ + "." + method
    return str(case)


def run_unittest_cases(module: types.ModuleType) -> tuple[int, int, int, int, list[CaseFailure]]:
    """收集并运行 unittest 风格用例，返回（通过、失败、跳过、执行数、失败明细）。"""
    suite = unittest.defaultTestLoader.loadTestsFromModule(module)
    result = unittest.TestResult()
    suite.run(result)

    failures: list[CaseFailure] = []
    for case, text in result.failures:
        failures.append(CaseFailure(case_label(case), "失败", last_line(text), text))
    for case, text in result.errors:
        failures.append(CaseFailure(case_label(case), "错误", last_line(text), text))
    for case in result.unexpectedSuccesses:
        failures.append(
            CaseFailure(
                case_label(case),
                "意外通过",
                "标记为 expectedFailure 的用例实际通过了（unittest 视为失败）",
                "",
            )
        )

    executed = result.testsRun
    failed = len(failures)
    skipped = len(result.skipped)
    passed = max(executed - failed - skipped, 0)
    return passed, failed, skipped, executed, failures


def collect_pytest_functions(
    module: types.ModuleType,
) -> tuple[list[Callable[[], object]], list[str]]:
    """收集模块级 test_* 裸函数，返回（可执行用例、被拒绝的原因）。"""
    runnable: list[Callable[[], object]] = []
    rejected: list[str] = []

    for name, obj in sorted(vars(module).items()):
        if not is_test_name(name) or not inspect.isfunction(obj):
            continue
        if getattr(obj, "__module__", None) != module.__name__:
            # 从别的模块导入进来的同名函数，不计入本文件（避免重复计数）。
            continue
        if inspect.isgeneratorfunction(obj):
            rejected.append(name + "（生成器函数，本运行器不支持 yield 用例）")
            continue
        signature = inspect.signature(obj)
        required = [
            parameter.name
            for parameter in signature.parameters.values()
            if parameter.default is inspect.Parameter.empty
            and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
        ]
        if required:
            rejected.append(name + "（需要参数: " + "、".join(required) + "）")
            continue
        runnable.append(obj)

    return runnable, rejected


def call_case(function: Callable[[], object]) -> None:
    """调用一个裸函数用例；协程函数用事件循环跑完。"""
    if inspect.iscoroutinefunction(function):
        asyncio.run(function())
    else:
        function()


def run_pytest_cases(
    functions: Sequence[Callable[[], object]],
) -> tuple[int, int, list[CaseFailure]]:
    """逐个调用模块级用例，捕获异常，返回（通过、失败、失败明细）。"""
    passed = 0
    failures: list[CaseFailure] = []

    for function in functions:
        try:
            call_case(function)
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - 用例可能抛 SystemExit 等
            failures.append(
                CaseFailure(
                    function.__name__,
                    "失败",
                    describe_exception(exc),
                    traceback.format_exc(),
                )
            )
        else:
            passed += 1

    return passed, len(failures), failures


def run_file(path: Path, display: str) -> FileResult:
    """运行一个测试文件，返回合并后的结果。"""
    result = FileResult(display=display)
    looks_like_tests = looks_like_test_names(path)
    buffer = io.StringIO()
    saved_path = list(sys.path)
    saved_cwd = os.getcwd()
    saved_env = dict(os.environ)
    saved_maa = snapshot_maa_modules()
    saved_agent = {
        name: module
        for name, module in sys.modules.items()
        if name == "agent" or name.startswith("agent.") or name == "my_action"
    }

    try:
        with redirect_stdout(buffer), redirect_stderr(buffer):
            module = load_test_module(path)
            (
                uni_passed,
                uni_failed,
                uni_skipped,
                uni_executed,
                uni_failures,
            ) = run_unittest_cases(module)
            functions, rejected = collect_pytest_functions(module)
            py_passed, py_failed, py_failures = run_pytest_cases(functions)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # noqa: BLE001 - 导入期任何异常都算失败
        result.status = STATUS_IMPORT_ERROR
        result.failed = 1
        result.output = buffer.getvalue()
        result.failures.append(
            CaseFailure(
                "<导入>",
                "导入失败",
                describe_exception(exc),
                traceback.format_exc(),
            )
        )
        result.notes.append("文件导入失败，一条用例都没跑起来")
        return result
    finally:
        sys.path[:] = saved_path
        try:
            os.chdir(saved_cwd)
        except OSError:
            pass
        test_maa = sys.modules.get("maa")
        if test_maa is not None and not hasattr(test_maa, "__path__"):
            # 假 maa 会让 agent 绑定错误实现；真 MaaAgentServer 的动作注册是进程级的，不能清理。
            for name in list(sys.modules):
                if name == "agent" or name.startswith("agent.") or name == "my_action":
                    if name not in saved_agent:
                        del sys.modules[name]
        restore_maa_modules(saved_maa)
        os.environ.clear()
        os.environ.update(saved_env)

    result.output = buffer.getvalue()
    result.unittest_cases = uni_executed
    result.pytest_cases = py_passed + py_failed
    result.passed = uni_passed + py_passed
    result.failed = uni_failed + py_failed
    result.skipped = uni_skipped
    result.failures = uni_failures + py_failures

    has_unittest = result.unittest_cases > 0
    has_pytest = result.pytest_cases > 0
    if has_unittest and has_pytest:
        result.style = "mixed"
    elif has_unittest:
        result.style = "unittest"
    elif has_pytest:
        result.style = "pytest"
    else:
        result.style = "none"

    if rejected:
        result.notes.append(
            "有 "
            + str(len(rejected))
            + " 个 test_ 命名函数不是可执行用例: "
            + "；".join(rejected)
        )

    if result.collected == 0:
        result.status = STATUS_FAKE_GREEN
        if looks_like_tests:
            result.notes.insert(
                0,
                "发现 "
                + str(len(looks_like_tests))
                + " 个 test_ 命名的函数/方法，但一条可执行用例都没有收集到"
                + "（unittest 收集 0 条，模块级可调用 test 函数 0 条）",
            )
        else:
            result.notes.insert(
                0, "文件里没有任何 test_ 命名的用例（空文件或只有辅助代码）"
            )
        result.notes.append(
            "这种文件在 python -m unittest 下会显示 Ran 0 tests + OK + exit 0，属于假绿"
        )
        return result

    result.status = STATUS_PASS if result.failed == 0 else STATUS_FAIL
    return result


def print_file_result(result: FileResult, verbose: bool) -> None:
    """打印一个文件的结果行与失败明细。"""
    line = (
        result.display
        + "  passed="
        + str(result.passed)
        + " failed="
        + str(result.failed)
        + " skipped="
        + str(result.skipped)
        + " style="
        + result.style
    )
    if result.status == STATUS_FAKE_GREEN:
        line += "  [" + STATUS_FAKE_GREEN + "]"
    print(line)

    for note in result.notes:
        print("    [注意] " + note)

    for failure in result.failures:
        print("    [" + failure.kind + "] " + failure.name + " -> " + failure.message)
        if verbose and failure.traceback_text:
            for line in indent_lines(failure.traceback_text):
                print(line)

    captured = result.output.strip()
    if captured and (result.status != STATUS_PASS or verbose):
        lines = captured.splitlines()
        print("    [被测文件输出]")
        for line in lines[:OUTPUT_LIMIT]:
            print("      " + line)
        if len(lines) > OUTPUT_LIMIT:
            print("      ...（已截断 " + str(len(lines) - OUTPUT_LIMIT) + " 行）")


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="运行 tools/test_*.py 并拦截假绿（不依赖 pytest）"
    )
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="子串",
        help="只运行文件名包含该子串的测试文件，可重复",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="打印完整 traceback 与被测文件的全部输出",
    )
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    configure_stdout()
    args = parse_args(argv)
    started = time.perf_counter()

    runnable, skipped, others, filtered_out = discover(args.only)

    print("== Agent 测试总运行器（tools/test_*.py，不依赖 pytest）==")
    print("仓库根: " + str(REPO_ROOT))
    print("扫描目录: " + str(TOOLS_DIR))
    if args.only:
        print("过滤条件: --only " + " / ".join(args.only))
    print("待运行 " + str(len(runnable)) + " 个文件")
    for name, reason in skipped:
        print("  [跳过] " + name + " —— " + reason)
    if filtered_out:
        print(
            "  [过滤] "
            + str(filtered_out)
            + " 个文件不匹配 --only 条件: "
            + " / ".join(args.only)
        )
    if others:
        print("  [不参与] " + str(len(others)) + " 个脚本文件名不匹配 test_*.py，按约定视为辅助脚本:")
        for line in wrap_names(others):
            print(line)
    print("")

    if not runnable:
        print("[错误] 没有匹配到任何测试文件")
        print("结论: 失败")
        return 1

    results: list[FileResult] = []
    for path in runnable:
        display = path.relative_to(REPO_ROOT).as_posix()
        result = run_file(path, display)
        results.append(result)
        print_file_result(result, args.verbose)

    elapsed = time.perf_counter() - started
    total_files = len(results)
    total_passed = sum(item.passed for item in results)
    total_failed = sum(item.failed for item in results)
    fake_green = [item for item in results if item.status == STATUS_FAKE_GREEN]
    broken = [item for item in results if item.status != STATUS_PASS]

    print("")
    print(
        "汇总: 文件 %d / 通过 %d / 失败 %d / 假绿 %d"
        % (total_files, total_passed, total_failed, len(fake_green))
    )
    print("      （通过/失败按用例计，假绿按文件计）")
    if broken:
        print("问题文件:")
        for item in broken:
            print("  - " + item.display + " [" + item.status + "]")
    print("结论: " + ("通过" if not broken else "失败"))
    print("用时: %.2fs" % elapsed)
    return 0 if not broken else 1


if __name__ == "__main__":
    raise SystemExit(main())
