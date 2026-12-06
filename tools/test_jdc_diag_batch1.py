# -*- coding: utf-8 -*-
"""P-153 第一批：角斗场（jdc）三个模块的裸 print 收口 —— §24 面板契约回归。

覆盖范围（只看这三个文件，jdc_select_character.py / jdc_route_push.py 明确不碰）：
- agent/jdc_build_team.py
- agent/jdc_entries.py
- agent/jdc_reset_state.py

断言分两层：
1) AST 静态层：没有裸 print（显式 __main__ 调试块除外）；每个已知失败/跳过出口都按
   §24 规则 2 三处同时可见（面板 diag.notify + 结构化 diag.fail 或 stage(result="skip")
   + log.warning/error 文件日志）；notify 的 level 只在 {"info","warn","err"}；
   stage 的 result 只在 {"enter","exit","skip"}。
2) 行为层：真的把函数跑起来，用假 diag 记录调用，断言「哪个出口真的说了什么话」。

红/绿对照：环境变量 JDC_DIAG_BATCH1_SRC 可指向改前备份目录（里面放三个 .py），
默认指向工作树 agent/。改前跑 = 红，改完跑 = 绿。
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import logging
import os
import sys
import types
import unittest
from pathlib import Path


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
AGENT_DIR = REPO_ROOT / "agent"
SRC_DIR = Path(os.environ.get("JDC_DIAG_BATCH1_SRC", str(AGENT_DIR)))

FILES = (
    "jdc_build_team.py",
    "jdc_entries.py",
    "jdc_reset_state.py",
)
NOTIFY_LEVELS = {"info", "warn", "err"}
STAGE_RESULTS = {"enter", "exit", "skip"}

# 已知失败/跳过出口：(文件, 作用域, notify 级别, notify 关键词, fail 关键词,
#                     stage(result="skip") 关键词, 文件日志关键词)
# 每一项都要求「三处同时可见」里的对应通道真的出现在该作用域内。
EXITS = (
    ("jdc_build_team.py", "build_final_team", None, None, None,
     "可用角色不足", "可用角色不足"),
    ("jdc_build_team.py", "build_final_team", None, None, None,
     "无法合法摆位", "无法合法摆位"),
    ("jdc_build_team.py", "clear_team", None, None, "清空队伍",
     None, "清空不可判定"),
    ("jdc_build_team.py", "clear_team", None, None, "清空队伍",
     None, "清空未完成"),
    ("jdc_build_team.py", "JdcBuildTeam._run_action", "warn", "编队前清空队伍失败",
     "编队前清空队伍", None, "编队前清空失败"),
    ("jdc_build_team.py", "JdcBuildTeam._run_action", "warn", "可见角色不足5人",
     "可见角色数", None, "可见角色不足"),
    ("jdc_build_team.py", "JdcBuildTeam._run_action", "warn", "没有找到可合法摆位",
     "5人组合摆位", None, "没有找到可合法摆位"),
    ("jdc_build_team.py", "JdcBuildTeam._run_action", "err", "内部异常",
     "5人组合摆位", None, "再次计算摆位失败"),
    ("jdc_build_team.py", "JdcBuildTeam._run_action", "warn", "编队重试已达上限",
     "编队重试", None, "编队重试已达上限"),
    ("jdc_build_team.py", "JdcBuildTeam._run_action", "err", "编队异常中断",
     "jdc_build_team 异常", None, "jdc_build_team异常"),
    ("jdc_build_team.py", "JdcBuildTeam._run_action", None, None, "上阵容量读数",
     None, "上阵容量读不到"),
    ("jdc_entries.py", "JdcEntryConfig.run", "err", "写入入场配置失败",
     "角斗场·入场配置", None, "写入入场配置失败"),
    ("jdc_entries.py", "JdcEntryDone.run", "err", "记录入场次数失败",
     "角斗场·记录入场次数", None, "记录入场次数失败"),
    ("jdc_entries.py", "JdcTeamBack.run", "warn", "读屏失败",
     None, "读屏失败", "读屏失败"),
    ("jdc_entries.py", "JdcTeamBack.run", "err", "返回点击失败",
     "角斗场·编队返回", None, "返回点击失败"),
    ("jdc_entries.py", "JdcNeedNextEntry.analyze", "err", "判断是否需要再入场失败",
     "角斗场·入场次数", None, "判断入场次数失败"),
    ("jdc_reset_state.py", "JdcResetState.run", "err", "清空状态失败",
     "角斗场·清空状态", None, "清空状态失败"),
)


# ---------------------------------------------------------------- AST 工具

def read_source(name):
    return (SRC_DIR / name).read_text(encoding="utf-8")


def parse(name):
    return ast.parse(read_source(name))


def dotted(node):
    """把调用目标还原成 "diag.notify" / "log.warning" / "print" 这种点号名。"""
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return node.attr if base is None else base + "." + node.attr
    if isinstance(node, ast.Name):
        return node.id
    return None


def literal_text(node):
    """把一段表达式里的字符串常量拼起来，用来认「这是哪个出口的那句话」。"""
    parts = []
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            parts.append(sub.value)
    return "".join(parts)


def calls_of(node, kind=None):
    out = []
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        if kind is not None and dotted(sub.func) != kind:
            continue
        out.append(sub)
    return out


def keyword(call, name):
    for item in call.keywords:
        if item.arg == name:
            return item.value
    return None


def keyword_text(call, name):
    value = keyword(call, name)
    return None if value is None else literal_text(value)


def find_scope(tree, qualname):
    node = tree
    for part in qualname.split("."):
        found = None
        for child in ast.walk(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if child.name == part:
                    found = child
                    break
        if found is None:
            raise AssertionError("在源码里找不到作用域 %r" % (qualname,))
        node = found
    return node


def main_block_spans(tree):
    """显式 __main__ 调试块的源码行范围；块内的 print 允许保留。"""
    spans = []
    for node in tree.body:
        if not isinstance(node, ast.If):
            continue
        test = node.test
        if isinstance(test, ast.Compare) and isinstance(test.left, ast.Name):
            if test.left.id == "__name__":
                spans.append((node.lineno, node.end_lineno or node.lineno))
    return spans


def in_spans(lineno, spans):
    return any(begin <= lineno <= end for begin, end in spans)


# ---------------------------------------------------------------- 静态层

class TestNoBarePrint(unittest.TestCase):
    """§24 硬规则 1：不许拿裸 print 当告警（也不许 print("warn: ...") 冒充面板行）。"""

    def test_no_bare_print(self):
        for name in FILES:
            tree = parse(name)
            spans = main_block_spans(tree)
            offenders = [
                call.lineno
                for call in calls_of(tree, "print")
                if not in_spans(call.lineno, spans)
            ]
            with self.subTest(file=name):
                self.assertEqual(
                    offenders,
                    [],
                    "%s 还有 %d 处裸 print（行号 %s）；改走 diag.notify / log.*"
                    % (name, len(offenders), offenders),
                )


class TestDiagContract(unittest.TestCase):
    """diag 调用的参数契约：级别只许合法值，不许自造。"""

    def test_notify_levels_are_legal(self):
        for name in FILES:
            tree = parse(name)
            for call in calls_of(tree, "diag.notify"):
                value = keyword_text(call, "level")
                with self.subTest(file=name, line=call.lineno):
                    self.assertIsNotNone(
                        value,
                        "%s:%d diag.notify 必须显式给 level（面板按级别着色）"
                        % (name, call.lineno),
                    )
                    self.assertIn(value, NOTIFY_LEVELS)

    def test_stage_results_are_legal(self):
        for name in FILES:
            tree = parse(name)
            for call in calls_of(tree, "diag.stage"):
                value = keyword_text(call, "result")
                with self.subTest(file=name, line=call.lineno):
                    if value is None:
                        continue  # 省略即默认 "enter"，合法
                    self.assertIn(value, STAGE_RESULTS)

    def test_no_print_disguised_as_panel_prefix(self):
        """禁止 print("warn: ...") 这种绕过 diag 的写法。"""
        for name in FILES:
            tree = parse(name)
            for call in calls_of(tree, "print"):
                text = literal_text(call)
                with self.subTest(file=name, line=call.lineno):
                    for prefix in ("warn:", "err:", "info:", "error:", "warning:"):
                        self.assertFalse(
                            text.strip().startswith(prefix),
                            "%s:%d 用 print 冒充面板前缀 %r" % (name, call.lineno, prefix),
                        )


class TestExitsWired(unittest.TestCase):
    """§24 规则 2：同一条早退原因三处同时可见。"""

    def test_exit_channels(self):
        trees = {name: parse(name) for name in FILES}
        for (name, scope, level, notify_kw, fail_kw, skip_kw, log_kw) in EXITS:
            tree = trees[name]
            node = find_scope(tree, scope)
            notifies = calls_of(node, "diag.notify")
            fails = calls_of(node, "diag.fail")
            skips = [
                call
                for call in calls_of(node, "diag.stage")
                if keyword_text(call, "result") == "skip"
            ]
            logs = [
                call
                for call in calls_of(node)
                if (dotted(call.func) or "").startswith("log.")
            ]
            with self.subTest(file=name, scope=scope, keyword=notify_kw or fail_kw or skip_kw or log_kw):
                if level is not None:
                    hit = [
                        call
                        for call in notifies
                        if keyword_text(call, "level") == level
                        and notify_kw in literal_text(call)
                    ]
                    self.assertTrue(
                        hit,
                        "%s %s：失败出口缺面板行（diag.notify level=%r，含 %r）"
                        % (name, scope, level, notify_kw),
                    )
                if fail_kw is not None:
                    hit = [call for call in fails if fail_kw in literal_text(call)]
                    self.assertTrue(
                        hit,
                        "%s %s：失败出口缺 diag.fail（含 %r）"
                        % (name, scope, fail_kw),
                    )
                if skip_kw is not None:
                    hit = [call for call in skips if skip_kw in literal_text(call)]
                    self.assertTrue(
                        hit,
                        "%s %s：跳过出口缺 diag.stage(result=\"skip\")（含 %r）"
                        % (name, scope, skip_kw),
                    )
                if log_kw is not None:
                    hit = [call for call in logs if log_kw in literal_text(call)]
                    self.assertTrue(
                        hit,
                        "%s %s：出口缺文件日志（log.warning/error，含 %r）"
                        % (name, scope, log_kw),
                    )


# ---------------------------------------------------------------- 行为层

class FakeDiag:
    """记录 diag 调用的假对象（不写 task_steps.jsonl，不刷面板）。"""

    def __init__(self):
        self.notifies = []
        self.stages = []
        self.fails = []
        self.judges = []

    def notify(self, message, level="warn"):
        self.notifies.append({"message": message, "level": level})

    def stage(self, name, detail="", result="enter"):
        self.stages.append({"name": name, "detail": detail, "result": result})

    def done(self, name, detail=""):
        self.stage(name, detail, "exit")

    def fail(self, cond, actual, expect=None, frame=None, step=None):
        self.fails.append({
            "cond": cond,
            "actual": actual,
            "expect": expect,
            "frame": frame,
            "step": step,
        })

    def judge(self, cond, expect, actual, ok=True, detail=""):
        self.judges.append({"cond": cond, "expect": expect, "actual": actual, "ok": ok})


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


@contextlib.contextmanager
def capture_logs(logger):
    handler = LogCapture()
    old_level = logger.level
    old_propagate = logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    try:
        yield handler.records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        logger.propagate = old_propagate


class AnalyzeResult:
    """MaaFramework 的 CustomRecognition.AnalyzeResult：只用来承接 box/detail。"""

    def __init__(self, box=None, detail=None, **kwargs):
        self.box = box
        self.detail = detail
        for key, value in kwargs.items():
            setattr(self, key, value)


def _ensure_analyze_result():
    """别的测试文件可能先装了 maa 桩（它们没有 AnalyzeResult），这里补上。

    只改桩类，不碰真实模块；多次调用无副作用。
    """
    module = sys.modules.get("maa.custom_recognition")
    if module is None:
        return
    recognition = getattr(module, "CustomRecognition", None)
    if recognition is None:
        return
    try:
        setattr(recognition, "AnalyzeResult", AnalyzeResult)
    except (AttributeError, TypeError):
        pass


def _install_maa_stub():
    """jdc 模块顶部 import maa；离线测试用魔法属性桩顶替。"""
    if "maa" in sys.modules:
        _ensure_analyze_result()
        return

    class _Meta(type):
        def __getattr__(cls, name):
            if name.startswith("__"):
                raise AttributeError(name)
            stub = type(name, (), {})
            setattr(cls, name, stub)
            return stub

    def make(name):
        return _Meta(name, (), {})

    maa = types.ModuleType("maa")
    sys.modules["maa"] = maa
    for full, attr in (
        ("maa.custom_recognition", "CustomRecognition"),
        ("maa.custom_action", "CustomAction"),
        ("maa.context", "Context"),
        ("maa.tasker", "Tasker"),
        ("maa.resource", "Resource"),
        ("maa.event", "Event"),
    ):
        module = types.ModuleType(full)
        stub = make(attr)
        setattr(module, attr, stub)
        sys.modules[full] = module
        setattr(maa, full.split(".")[1], module)

    _ensure_analyze_result()


def load_module(name, alias):
    _install_maa_stub()
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    spec = importlib.util.spec_from_file_location(alias, str(SRC_DIR / name))
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


class FakeController:
    def __init__(self):
        self.clicks = []

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return self

    def post_screencap(self):
        raise RuntimeError("screencap 掉线（离线桩）")

    def wait(self):
        return self


class FakeContext:
    def __init__(self):
        self.tasker = types.SimpleNamespace(controller=FakeController())


def raiser(message):
    def _raise(*args, **kwargs):
        raise RuntimeError(message)

    return _raise


class DiagBehaviorBase(unittest.TestCase):
    def fake_diag(self, module):
        fake = FakeDiag()
        module.diag = fake
        return fake

    def logger_of(self, module, name):
        logger = getattr(module, "log", None)
        self.assertIsNotNone(
            logger, "%s 没有模块级 logger（§24 收口要求 log = logging.getLogger(...)）" % (name,)
        )
        return logger

    def warned(self, records, level=logging.WARNING):
        return [record for record in records if record.levelno >= level]


class TestBuildTeamBehavior(DiagBehaviorBase):
    def _module(self):
        module = load_module("jdc_build_team.py", "jdc_build_team_diag_bt1")
        logger = self.logger_of(module, "jdc_build_team.py")
        return module, logger

    def test_short_of_five_writes_skip_stage(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            result = module.build_final_team([], 5)
        self.assertIsNone(result)
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips, "可用角色不足5人 是跳过语义，必须 stage(result=\"skip\")")
        self.assertIn("可用角色不足", skips[0]["detail"])
        self.assertTrue(self.warned(records), "跳过原因必须落 log.warning（§24 规则 2）")

    def test_clear_team_unreadable_count_fails_closed(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module.rect_center = lambda roi: (0, 0)
        module.build_character_slots = lambda list_roi: [0, 1, 2, 3, 4, 5]
        module.scan_candidate_slots = lambda context, image, roi: []
        module.screencap = lambda context: object()
        module.read_team_count = lambda context: (None, None)
        module.save_frame = lambda context, tag: "debug/jdc/fake_clear_unreadable.png"
        with capture_logs(logger) as records:
            ok = module.clear_team(FakeContext(), [0, 0, 10, 10], [0, 0, 10, 10])
        self.assertFalse(ok)
        self.assertEqual(len(fake.fails), 1, "返回 False 之前必须 diag.fail（项目约定）")
        self.assertIn("清空队伍", fake.fails[0]["cond"])
        self.assertEqual(fake.fails[0]["frame"], "debug/jdc/fake_clear_unreadable.png")
        self.assertTrue(self.warned(records))

    def test_clear_team_timeout_fails_closed(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module.rect_center = lambda roi: (0, 0)
        module.build_character_slots = lambda list_roi: [0, 1, 2]
        module.scan_candidate_slots = lambda context, image, roi: []
        module.screencap = lambda context: object()
        module.read_team_count = lambda context: (3, 5)
        module.save_frame = lambda context, tag: None
        with capture_logs(logger) as records:
            ok = module.clear_team(FakeContext(), [0, 0, 10, 10], [0, 0, 10, 10], timeout=0.0)
        self.assertFalse(ok)
        self.assertTrue(any("清空队伍" in item["cond"] for item in fake.fails))
        self.assertTrue(self.warned(records))


class TestEntriesBehavior(DiagBehaviorBase):
    def _module(self):
        module = load_module("jdc_entries.py", "jdc_entries_diag_bt1")
        logger = self.logger_of(module, "jdc_entries.py")
        return module, logger

    def test_entry_config_failure_goes_to_panel_as_err(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module._param = raiser("自定义参数不是合法 JSON")
        with capture_logs(logger) as records:
            ok = module.JdcEntryConfig().run(None, None)
        self.assertFalse(ok)
        self.assertEqual(fake.notifies[-1]["level"], "err", "本轮失败需人工看 ⇒ err:")
        self.assertIn("入场配置", fake.notifies[-1]["message"])
        self.assertTrue(fake.fails)
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_entry_done_failure_goes_to_panel_as_err(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module.jdc = types.SimpleNamespace(record_entry_done=raiser("state 写盘失败"))
        with capture_logs(logger) as records:
            ok = module.JdcEntryDone().run(None, None)
        self.assertFalse(ok)
        self.assertEqual(fake.notifies[-1]["level"], "err")
        self.assertTrue(fake.fails)
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_invalid_param_json_is_visible_not_swallowed(self):
        """改前 _param 静默吞掉非法 custom_action_param（用户配的入场次数被悄悄忽略）。

        §24 规则 3 要求这种「原来根本没有任何可见信息」的出口补上，且不得改控制流：
        解析失败仍返回 {}（下游按默认值走），但要 log.warning 一行 + 面板 warn 一行。
        """
        module, logger = self._module()
        fake = self.fake_diag(module)
        argv = types.SimpleNamespace(custom_action_param="{不是合法 JSON")
        with capture_logs(logger) as records:
            params = module._param(argv)
        self.assertEqual(params, {}, "解析失败必须仍返回空字典（控制流不许改）")
        self.assertEqual(fake.notifies[-1]["level"], "warn", "参数被忽略是降级不是失败 ⇒ warn")
        self.assertIn("入场参数解析失败", fake.notifies[-1]["message"])
        self.assertTrue(self.warned(records), "同一原因必须落 log.warning（§24 规则 2）")

    def test_team_back_read_failure_is_skip_not_silent(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            ok = module.JdcTeamBack().run(FakeContext(), None)
        self.assertTrue(ok, "读屏失败按「面板已关」放行，控制流不许改")
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips)
        self.assertIn("读屏失败", skips[0]["detail"])
        self.assertEqual(fake.notifies[-1]["level"], "warn")
        self.assertTrue(self.warned(records))

    def test_team_back_click_failure_goes_to_panel_as_err(self):
        module, logger = self._module()

        class _BrokenController:
            def post_screencap(self):
                return self

            def wait(self):
                return self

            def get(self):
                return None

        fake = self.fake_diag(module)
        module.jdc = types.SimpleNamespace(
            ocr_text_candidates=lambda context, image, roi: [("清空队伍", 100)]
        )
        context = types.SimpleNamespace(
            tasker=types.SimpleNamespace(controller=_BrokenController())
        )

        def _boom(x, y):
            raise RuntimeError("点击通道掉了")

        context.tasker.controller.post_click = _boom
        with capture_logs(logger) as records:
            ok = module.JdcTeamBack().run(context, None)
        self.assertFalse(ok)
        self.assertEqual(fake.notifies[-1]["level"], "err")
        self.assertTrue(fake.fails)
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_need_next_entry_failure_goes_to_panel_as_err(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module.jdc = types.SimpleNamespace(
            need_next_entry=raiser("入场计数读不到"),
            jdc_entry_done=0,
        )
        with capture_logs(logger) as records:
            result = module.JdcNeedNextEntry().analyze(None, None)
        self.assertIsNone(result, "异常时返回 None（不改控制流）")
        self.assertEqual(fake.notifies[-1]["level"], "err")
        self.assertTrue(fake.fails)
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_need_next_entry_success_is_log_only(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module.jdc = types.SimpleNamespace(
            need_next_entry=lambda: True,
            jdc_entry_done=2,
        )
        with capture_logs(logger) as records:
            result = module.JdcNeedNextEntry().analyze(None, None)
        self.assertIsNotNone(result)
        self.assertEqual(fake.notifies, [], "正常路径不许上面板（MaxLogCount=150）")
        self.assertTrue(any(record.levelno == logging.INFO for record in records))


class TestResetStateBehavior(DiagBehaviorBase):
    def _module(self):
        module = load_module("jdc_reset_state.py", "jdc_reset_state_diag_bt1")
        logger = self.logger_of(module, "jdc_reset_state.py")
        return module, logger

    def test_reset_success_is_structured_done(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module.jdc = types.SimpleNamespace(reset_jdc_state=lambda: None)
        with capture_logs(logger) as records:
            ok = module.JdcResetState().run(None, None)
        self.assertTrue(ok)
        self.assertTrue(any(item["result"] == "exit" for item in fake.stages))
        self.assertEqual(fake.fails, [])
        self.assertTrue(self.warned(records, logging.INFO))

    def test_reset_failure_goes_to_panel_as_err(self):
        module, logger = self._module()
        fake = self.fake_diag(module)
        module.jdc = types.SimpleNamespace(reset_jdc_state=raiser("state 文件被占用"))
        with capture_logs(logger) as records:
            ok = module.JdcResetState().run(None, None)
        self.assertFalse(ok)
        self.assertEqual(fake.notifies[-1]["level"], "err")
        self.assertTrue(fake.fails)
        self.assertTrue(self.warned(records, logging.ERROR))


if __name__ == "__main__":
    unittest.main()