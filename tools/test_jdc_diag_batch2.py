# -*- coding: utf-8 -*-
"""P-153 第二批：角斗场三选一脚本（jdc_select_character.py）的裸 print 收口 —— §24 面板契约回归。

覆盖范围（只看这一个文件；jdc_build_team.py / jdc_route_push.py 明确不碰）：
- agent/jdc_select_character.py（35 处裸 print → 0，全部走 diag / log）

断言分两层：
1) AST 静态层：没有裸 print（显式 __main__ 调试块除外）；notify 的 level 只在
   {"info","warn","err"}；stage 的 result 只在 {"enter","exit","skip"}；每个已知
   失败/跳过出口都按 §24 规则 2 三处同时可见（面板 diag.notify + 结构化 diag.fail
   或 stage(result="skip") + log 文件日志）；模块级 logger 名为 laa.jdc_select_character。
2) 行为层：真的把函数跑起来，用假 diag 记录调用，断言「哪个出口真的说了什么话」，
   并确认点了可观测（controller.post_click 有记录）。

红/绿对照：环境变量 JDC_DIAG_BATCH2_SRC 可指向改前备份目录（里面放 .py 与
characters.json —— 模块 import 时会从同目录读角色表），默认指向工作树 agent/。
改前跑 = 红，改完跑 = 绿。
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import json
import logging
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent
AGENT_DIR = REPO_ROOT / "agent"
SRC_DIR = Path(os.environ.get("JDC_DIAG_BATCH2_SRC", str(AGENT_DIR)))

FILES = ("jdc_select_character.py",)
LOGGER_NAME = "laa.jdc_select_character"
NOTIFY_LEVELS = {"info", "warn", "err"}
STAGE_RESULTS = {"enter", "exit", "skip"}

# 已知失败/跳过出口：(文件, 作用域, notify 级别, notify 关键词, fail 关键词,
#                     stage(result="skip") 关键词, 文件日志关键词)
# 每一项都要求「三处同时可见」里的对应通道真的出现在该作用域内。
EXITS = (
    # 首次运行：没有历史 state 文件 —— 跳过语义，面板不出行
    ("jdc_select_character.py", "load_jdc_state", None, None, None,
     "无历史状态", "无历史状态"),
    # state 文件坏了：降级继续，不是本轮失败 ⇒ warn + fail + error 日志
    ("jdc_select_character.py", "load_jdc_state", "warn", "状态恢复失败",
     "角斗场·恢复状态", None, "状态恢复失败"),
    # 原来静默吞异常的出口 1：非法入场次数被悄悄当成 0
    ("jdc_select_character.py", "set_entry_config", "warn", "入场次数解析失败",
     None, None, "入场次数解析失败"),
    # 原来静默吞异常的出口 2：候选框坐标不可用时候选被悄悄丢掉槽位归属
    ("jdc_select_character.py", "ocr_text_candidates", None, None, None,
     None, "槽位归属置空"),
    # 免费次数到上限：跳过，不再入场
    ("jdc_select_character.py", "need_next_entry", None, None, None,
     "免费次数上限", "免费次数上限"),
    # 满编页命中锚点：本页不是三选一，放行给下游
    ("jdc_select_character.py", "JdcSelectCharacter.run", None, None, None,
     "跳过选角", "跳过选角"),
    # 三张卡名字连续 3 次对不上角色表 ⇒ 明确失败
    ("jdc_select_character.py", "JdcSelectCharacter.run", "err", "选角失败",
     "连续 3 次未全部匹配", None, "未全部匹配"),
    # 三张候选卡都选不出 ⇒ 明确失败
    ("jdc_select_character.py", "JdcSelectCharacter.run", "err", "没有有效角色可选",
     "三张候选卡都选不出", None, "没有有效角色可选"),
    # run 抛异常 ⇒ 明确失败
    ("jdc_select_character.py", "JdcSelectCharacter.run", "err", "选角异常",
     "不抛异常", None, "jdc_select_character异常"),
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

    def test_done_does_not_fake_skip(self):
        """diag.done 是 stage(result="exit") 的糖；不许拿它冒充 skip/err。"""
        for name in FILES:
            tree = parse(name)
            for call in calls_of(tree, "diag.done"):
                with self.subTest(file=name, line=call.lineno):
                    self.assertIsNone(
                        keyword(call, "result"),
                        "%s:%d diag.done 不接受 result（它固定 exit）" % (name, call.lineno),
                    )


class TestModuleWiring(unittest.TestCase):
    """收口口径：模块级 logger + import diag，缺一个都不算收口。"""

    def test_module_logger_declared(self):
        tree = parse(FILES[0])
        found = []
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            value = node.value
            if isinstance(value, ast.Call) and dotted(value.func) == "logging.getLogger":
                found.append(literal_text(value))
        self.assertIn(
            LOGGER_NAME,
            found,
            "缺少 log = logging.getLogger(%r)" % (LOGGER_NAME,),
        )

    def test_diag_imported(self):
        tree = parse(FILES[0])
        found = [
            alias.name
            for node in tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        ]
        self.assertIn("diag", found, "面板告警必须走 agent/diag.py，先 import diag")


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
            with self.subTest(file=name, scope=scope,
                              keyword=notify_kw or fail_kw or skip_kw or log_kw):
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


def _install_maa_stub():
    """jdc 模块顶部 import maa；离线测试用魔法属性桩顶替。"""
    if "maa" in sys.modules:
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


def load_module(name, alias):
    _install_maa_stub()
    if str(AGENT_DIR) not in sys.path:
        sys.path.insert(0, str(AGENT_DIR))
    spec = importlib.util.spec_from_file_location(alias, str(SRC_DIR / name))
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


class OfflineController:
    """离线控制器：截图/点击都记账，绝不真连模拟器。"""

    def __init__(self, fail_screencap=False):
        self.clicks = []
        self.screencaps = 0
        self.fail_screencap = fail_screencap

    def post_screencap(self):
        if self.fail_screencap:
            raise RuntimeError("screencap 掉线（离线桩）")
        self.screencaps += 1
        return self

    def get(self):
        return object()

    def wait(self):
        return self

    def post_click(self, x, y):
        self.clicks.append((x, y))
        return self


class OfflineContext:
    def __init__(self, controller=None):
        self.tasker = types.SimpleNamespace(controller=controller or OfflineController())


class RecognitionContext:
    """把 run_recognition 直接答成给定 detail 的假 context。"""

    def __init__(self, detail):
        self._detail = detail

    def run_recognition(self, name, image, pipeline_override=None):
        return self._detail


def detail_of(texts, boxes=None):
    boxes = boxes if boxes is not None else [None] * len(texts)
    return types.SimpleNamespace(
        all_results=[
            types.SimpleNamespace(text=text, box=box)
            for text, box in zip(texts, boxes)
        ],
        best_result=None,
    )


def raiser(message):
    def _raise(*args, **kwargs):
        raise RuntimeError(message)

    return _raise


PARAM = {
    "left_confirm": [0, 0, 100, 100],
    "middle_confirm": [200, 0, 100, 100],
    "right_confirm": [400, 0, 100, 100],
}


def argv_of(param=None):
    payload = PARAM if param is None else param
    return types.SimpleNamespace(custom_action_param=json.dumps(payload))


class DiagBehaviorBase(unittest.TestCase):
    def load(self):
        module = load_module("jdc_select_character.py", "jdc_select_character_diag_bt2")
        logger = self.logger_of(module, "jdc_select_character.py")
        tmpdir = tempfile.mkdtemp(prefix="jdc_diag_bt2_")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        # 状态文件必须指到临时目录：绝不许碰工作树里的 agent/jdc_state.json。
        module.JDC_STATE_FILE = os.path.join(tmpdir, "jdc_state.json")
        # 重识别之间的 time.sleep(1.2) 在本批语义之外，离线测试不真等。
        module.time = types.SimpleNamespace(sleep=lambda _seconds: None)
        return module, logger, tmpdir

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


class TestMatchBehavior(DiagBehaviorBase):
    def test_exact_name_is_silent(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        real = module.characters[0]["name"]
        with capture_logs(logger):
            self.assertEqual(module.match_character_name(real), real)
        self.assertEqual(fake.notifies, [], "匹配成功是正常路径，不许上面板")
        self.assertEqual(fake.stages, [])

    def test_standardized_hit_logs_info_only(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        real = module.characters[0]["name"]
        with capture_logs(logger) as records:
            matched = module.match_character_name(real + " 等级3")
        self.assertEqual(matched, real, "标准化后必须仍能命中角色表")
        self.assertEqual(fake.notifies, [])
        self.assertTrue(
            any("标准化" in record.getMessage() for record in records),
            "标准化命中必须落一行 log.info（原来这里是裸 print）",
        )

    def test_unmatched_logs_warning_but_stays_off_panel(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            self.assertIsNone(module.match_character_name("zzzz"))
        self.assertEqual(fake.notifies, [], "单个名字对不上由 run() 聚合告警，不单独上面板")
        self.assertTrue(self.warned(records), "对不上的原因必须进文件日志（§24 规则 2）")
        self.assertTrue(any("无法匹配" in record.getMessage() for record in records))


class TestStateBehavior(DiagBehaviorBase):
    def test_missing_state_is_skip_stage_without_panel_row(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            self.assertFalse(module.load_jdc_state())
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips, "无历史状态是跳过语义 ⇒ stage(result=\"skip\")")
        self.assertIn("无历史状态", skips[0]["detail"])
        self.assertEqual(fake.notifies, [], "首次运行不是失败，面板不出行（规则 3）")
        self.assertEqual(fake.fails, [])
        self.assertTrue(any("无历史状态" in record.getMessage() for record in records))

    def test_corrupt_state_warns_fails_and_logs_error(self):
        module, logger, _ = self.load()
        with open(module.JDC_STATE_FILE, "w", encoding="utf-8") as handle:
            handle.write("{不是合法 JSON")
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            self.assertFalse(module.load_jdc_state())
        self.assertEqual(len(fake.fails), 1, "降级前必须 diag.fail 留结构化链路")
        self.assertIn("角斗场·恢复状态", fake.fails[0]["cond"])
        self.assertEqual(fake.notifies[-1]["level"], "warn", "降级继续不是本轮失败 ⇒ warn")
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_save_state_logs_info_only(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            module.save_jdc_state()
        self.assertTrue(os.path.exists(module.JDC_STATE_FILE))
        self.assertEqual(fake.notifies, [])
        self.assertTrue(any("状态已保存" in record.getMessage() for record in records))


class TestEntryBehavior(DiagBehaviorBase):
    def test_bad_entry_count_is_visible_and_still_zero(self):
        """改前 set_entry_config 静默吞掉非法入场次数（用户配错无任何可见信息）。"""
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            module.set_entry_config("不是数字", False)
        self.assertEqual(module.jdc_entry_count, 0, "解析失败仍按 0 处理（控制流不许改）")
        self.assertEqual(fake.notifies[-1]["level"], "warn", "降级不是失败 ⇒ warn")
        self.assertIn("入场次数解析失败", fake.notifies[-1]["message"])
        self.assertTrue(self.warned(records), "同一原因必须落 log.warning（§24 规则 2）")

    def test_valid_entry_count_is_log_only(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        with capture_logs(logger) as records:
            module.set_entry_config(2, False)
        self.assertEqual(module.jdc_entry_count, 2)
        self.assertEqual(fake.notifies, [], "正常配置不许上面板（MaxLogCount=150）")
        self.assertTrue(any("入场配置" in record.getMessage() for record in records))

    def test_need_next_entry_cap_is_skip_stage(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        module.jdc_entry_done = module.JDC_MAX_FREE_ENTRIES
        with capture_logs(logger) as records:
            self.assertFalse(module.need_next_entry())
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips)
        self.assertIn("免费次数上限", skips[0]["detail"])
        self.assertEqual(fake.notifies, [], "面板那一行由 jdc_entries 聚合（§24 规则 3）")
        self.assertTrue(any("免费次数上限" in record.getMessage() for record in records))


class TestOcrHelperBehavior(DiagBehaviorBase):
    def test_title_count_hit_logs_info(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        context = RecognitionContext(detail_of(["已选择角色（3/6）"]))
        with capture_logs(logger) as records:
            self.assertEqual(module.read_selected_count(context, object()), (3, 6))
        self.assertEqual(fake.notifies, [])
        self.assertTrue(any("标题读数" in record.getMessage() for record in records))

    def test_title_count_miss_logs_warning(self):
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        context = RecognitionContext(detail_of(["角斗场"]))
        with capture_logs(logger) as records:
            self.assertIsNone(module.read_selected_count(context, object()))
        self.assertEqual(fake.notifies, [])
        self.assertTrue(self.warned(records))
        self.assertTrue(any("未读到" in record.getMessage() for record in records))

    def test_bad_box_keeps_candidate_and_logs(self):
        """改前这处 except 把候选的槽位归属静默丢掉，面板与日志都没有痕迹。"""
        module, logger, _ = self.load()
        fake = self.fake_diag(module)
        context = RecognitionContext(detail_of(["拉"], boxes=[object()]))
        with capture_logs(logger) as records:
            candidates = module.ocr_text_candidates(context, object(), [0, 0, 10, 10])
        self.assertEqual(candidates, [("拉", None)], "坐标不可用时仍保留候选（控制流不变）")
        self.assertTrue(
            any("槽位归属置空" in record.getMessage() for record in records),
            "原来静默吞异常的出口必须补可见性",
        )
        self.assertEqual(fake.notifies, [], "候选坐标问题不上面板（noise 预算）")


class TestRunBehavior(DiagBehaviorBase):
    def _prepare(self):
        module, logger, _ = self.load()
        return module, logger, self.fake_diag(module)

    def test_full_team_returns_true_with_skip_stage(self):
        module, logger, fake = self._prepare()
        module.read_selected_count = lambda context, image: (8, 8)
        context = OfflineContext()
        with capture_logs(logger) as records:
            self.assertTrue(module.JdcSelectCharacter().run(context, argv_of()))
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips, "满编页不是三选一 ⇒ stage(result=\"skip\")")
        self.assertIn("跳过选角", skips[0]["detail"])
        self.assertEqual(fake.fails, [], "跳过不是失败")
        self.assertEqual(fake.notifies, [], "跳过不上面板，放行给下游")
        self.assertEqual(context.tasker.controller.clicks, [], "跳过分支不许点任何坐标")
        self.assertTrue(any("跳过选角" in record.getMessage() for record in records))

    def test_unmatched_three_attempts_fails_with_err_panel(self):
        module, logger, fake = self._prepare()
        module.read_selected_count = lambda context, image: None
        module.resolve_character_names = lambda context, image, param: ["zzzz"]
        context = OfflineContext()
        with capture_logs(logger) as records:
            self.assertFalse(module.JdcSelectCharacter().run(context, argv_of()))
        self.assertEqual(fake.notifies[-1]["level"], "err", "本轮失败需人工看 ⇒ err")
        self.assertIn("选角失败", fake.notifies[-1]["message"])
        self.assertEqual(len(fake.fails), 1)
        self.assertIn("连续 3 次未全部匹配", fake.fails[0]["actual"])
        self.assertEqual(
            context.tasker.controller.screencaps,
            4,
            "首帧 1 次 + 3 次重识别后重截图 = 4（重试次数与等待未改）",
        )
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_no_playable_character_fails_with_err_panel(self):
        module, logger, fake = self._prepare()
        real = module.characters[0]["name"]
        module.read_selected_count = lambda context, image: (2, 6)
        module.resolve_character_names = lambda context, image, param: [real, real, real]
        module.select_current_round = lambda names: None
        context = OfflineContext()
        with capture_logs(logger) as records:
            self.assertFalse(module.JdcSelectCharacter().run(context, argv_of()))
        self.assertEqual(fake.notifies[-1]["level"], "err")
        self.assertIn("没有有效角色可选", fake.notifies[-1]["message"])
        self.assertEqual(len(fake.fails), 1)
        self.assertIn("三张候选卡都选不出", fake.fails[0]["actual"])
        self.assertEqual(context.tasker.controller.clicks, [], "选不出就不许点")
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_success_path_clicks_and_leaves_trace(self):
        module, logger, fake = self._prepare()
        names = [item["name"] for item in module.characters[:3]]
        module.read_selected_count = lambda context, image: (2, 6)
        module.resolve_character_names = lambda context, image, param: list(names)
        module.select_current_round = lambda pool: {
            "index": 1,
            "selectedName": pool[1],
            "score": 12.5,
            "reason": "离线用例",
            "character": {"name": pool[1]},
        }
        context = OfflineContext()
        with capture_logs(logger) as records:
            self.assertTrue(module.JdcSelectCharacter().run(context, argv_of()))
        self.assertEqual(
            context.tasker.controller.clicks,
            [(250, 50)],
            "点了必须可观测：中卡确认区 [200,0,100,100] 的中心是 (250,50)",
        )
        self.assertEqual(module.jdc_round, 1)
        self.assertEqual(module.jdc_phase, module.JDC_PHASE_SELECT)
        exits = [item for item in fake.stages if item["result"] == "exit"]
        self.assertTrue(exits, "选角完成必须 diag.done 与开头 stage 配对")
        self.assertEqual(fake.notifies, [], "成功路径面板零噪音")
        self.assertEqual(fake.fails, [])
        self.assertTrue(any("当前累计角色" in record.getMessage() for record in records))
        self.assertTrue(
            os.path.exists(module.JDC_STATE_FILE), "选角后必须落盘（下次可恢复）"
        )

    def test_invalid_param_json_fails_closed(self):
        module, logger, fake = self._prepare()
        argv = types.SimpleNamespace(custom_action_param="{不是 JSON")
        with capture_logs(logger) as records:
            self.assertFalse(module.JdcSelectCharacter().run(OfflineContext(), argv))
        self.assertEqual(fake.notifies[-1]["level"], "err")
        self.assertEqual(len(fake.fails), 1)
        self.assertIn("不抛异常", fake.fails[0]["expect"])
        self.assertTrue(self.warned(records, logging.ERROR))


if __name__ == "__main__":
    unittest.main()
