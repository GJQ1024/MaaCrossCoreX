# -*- coding: utf-8 -*-
"""P-153 第三批：角斗场推关脚本（jdc_route_push.py）的裸 print 收口 —— §24 面板契约回归。

覆盖范围（只看这一个文件；jdc_select_character.py / jdc_build_team.py 明确不碰）：
- agent/jdc_route_push.py（36 处裸 print → 0，全部走 diag / log）

断言分两层：
1) AST 静态层：没有裸 print；notify 的 level 只在 {"info","warn","err"}；stage 的
   result 只在 {"enter","exit","skip"}；每个已知失败/跳过出口都按 §24 规则 2
   三处同时可见（面板 diag.notify + 结构化 diag.fail 或 stage(result="skip") + log）；
   模块级 logger 名为 laa.jdc_route_push；带截屏的失败出口必须把 _dump_jdc_frame
   的返回值接到 frame=，原本不截屏的出口不许新增截屏。
2) 行为层：真的把 enter_stage / JdcRoutePush.run 跑起来，用假 diag 记录调用，
   断言 ENTER_CLEARED / ENTER_BLOCKED（三个）/ ENTER_BATTLE / ENTER_REDIRECT
   六条语义没有被收口改坏，且点了必须可观测（controller.post_click 有记录）。

红/绿对照：环境变量 JDC_DIAG_BATCH3_SRC 可指向改前备份目录（默认工作树 agent/）。
改前跑 = 红（有裸 print、没有模块级 logger），改完跑 = 绿。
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
SRC_DIR = Path(os.environ.get("JDC_DIAG_BATCH3_SRC", str(AGENT_DIR)))

FILES = ("jdc_route_push.py",)
LOGGER_NAME = "laa.jdc_route_push"
NOTIFY_LEVELS = {"info", "warn", "err"}
STAGE_RESULTS = {"enter", "exit", "skip"}

SCOPE_ENTER_STAGE = "enter_stage"
SCOPE_RUN = "JdcRoutePush.run"
# P-225：推关失败的出口收口到护栏函数（run 里只剩「调用它」）
SCOPE_NO_BATTLE = "note_push_without_battle"
SCOPE_SEED = "JdcProgressSeed.run"

# 已知失败/跳过出口：(文件, 作用域, notify 级别, notify 关键词, fail 关键词,
#                     stage(result="skip") 关键词, 文件日志关键词)
# 每一项都要求「三处同时可见」里的对应通道真的出现在该作用域内。
# 注意：4 处 enter_stage 已有 diag（CLEAR info+skip、三个 ENTER_BLOCKED warn+fail）
# 本批只补了阶段可见性与 log 落盘，没有重复加 diag；
# 空编队 redirect 与 run 的两个 skip 是本批新增的 stage(result="skip")。
EXITS = (
    # 已通关（CLEAR 章命中）：跳过语义，面板留 info 行 + stage(skip) + log
    ("jdc_route_push.py", SCOPE_ENTER_STAGE, "info", "已通关（CLEAR 章命中）",
     None, "已通关（CLEAR 章命中）", "命中 CLEAR 通关章"),
    # 点卡片后既没详情面板也没 CLEAR 章：P-225 起只是「这张卡现在打不开」，
    # 降级为 warn（不再 diag.fail），由 run 继续试同回合其余卡
    ("jdc_route_push.py", SCOPE_ENTER_STAGE, "warn", "既没有详情面板、也没有 CLEAR 章",
     None, None, "既没有详情面板"),
    # 点确定后仍停在关卡列表（已重试一次）：明确失败
    ("jdc_route_push.py", SCOPE_ENTER_STAGE, "warn", "点确定后仍停在关卡列表",
     "没离开关卡列表", None, "没离开关卡列表"),
    # 已离开列表但没读到战斗 HUD：明确失败
    ("jdc_route_push.py", SCOPE_ENTER_STAGE, "warn", "没读到战斗 HUD",
     "没读到战斗 HUD", None, "没读到战斗 HUD"),
    # 详情页编队为空：跳过本关、改走编队入口（不点确定）
    ("jdc_route_push.py", SCOPE_ENTER_STAGE, None, None, None,
     "编队为空", "编队为空"),
    # run：已获得角色为空且当前在编队页 —— 跳过推关，交出边到编队入口
    ("jdc_route_push.py", SCOPE_RUN, None, None, None,
     "回编队入口补人", "回编队入口补人"),
    # 连续滑动仍找不到可推关卡/一回合三张都打不开 —— 收到护栏函数里：
    # warn 面板行 + diag.fail + warning 日志，三处同时可见
    ("jdc_route_push.py", SCOPE_NO_BATTLE, "warn", "推关未进战",
     "推关未进战", None, "本轮未进战"),
    # 连续 3 次未进战 ⇒ 改道去死循环中止节点：err 面板行 + diag.fail + error 日志
    ("jdc_route_push.py", SCOPE_NO_BATTLE, "err", "推关未进入战斗",
     "推关未进入战斗", None, "推关未进入战斗"),
    # 入口页读进度：命中就 info 播报（进度自愈必须看得见）
    ("jdc_route_push.py", SCOPE_SEED, "info", "按入口页进度修正",
     None, None, "入口页进度自愈完成"),
    # 入口页读不到进度：跳过语义，保持原值（不猜）
    ("jdc_route_push.py", SCOPE_SEED, None, None, None,
     "入口页未读到", None),
    # run：异常退出 —— err + fail + error 日志
    ("jdc_route_push.py", SCOPE_RUN, "err", "推关异常退出",
     "不抛异常", None, "jdc_route_push异常"),
    # run：custom_action_param 解析失败被悄悄忽略（改前是裸 except pass）⇒ 必须可见且仍继续
    ("jdc_route_push.py", SCOPE_RUN, "warn", "参数解析失败",
     None, None, "custom_action_param 解析失败"),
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
    """§24 硬规则 1：不许拿裸 print 当告警。"""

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
    """diag 调用的参数契约：级别/结果只许合法值，不许自造。"""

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

    def test_logging_imported(self):
        tree = parse(FILES[0])
        found = [
            alias.name
            for node in tree.body
            if isinstance(node, ast.Import)
            for alias in node.names
        ]
        self.assertIn("logging", found, "文件日志必须先 import logging")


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
                        "%s %s：失败/跳过出口缺面板行（diag.notify level=%r，含 %r）"
                        % (name, scope, level, notify_kw),
                    )
                if fail_kw is not None:
                    hit = [call for call in fails if fail_kw in literal_text(call)]
                    self.assertTrue(
                        hit,
                        "%s %s：失败出口缺 diag.fail（含 %r）" % (name, scope, fail_kw),
                    )
                if skip_kw is not None:
                    hit = [call for call in skips if skip_kw in literal_text(call)]
                    self.assertTrue(
                        hit,
                        "%s %s：跳过出口缺 stage(result=skip)（含 %r）"
                        % (name, scope, skip_kw),
                    )
                if log_kw is not None:
                    hit = [call for call in logs if log_kw in literal_text(call)]
                    self.assertTrue(
                        hit,
                        "%s %s：出口缺文件日志（含 %r）" % (name, scope, log_kw),
                    )


class TestExitTablePerScope(unittest.TestCase):
    """每个作用域的 diag 数量必须与「已知出口表」一致：防重复加、防漏加。"""

    def test_enter_stage_diag_counts(self):
        node = find_scope(parse(FILES[0]), SCOPE_ENTER_STAGE)
        notifies = calls_of(node, "diag.notify")
        fails = calls_of(node, "diag.fail")
        stages = calls_of(node, "diag.stage")
        levels = sorted(keyword_text(call, "level") for call in notifies)
        results = sorted(
            (keyword_text(call, "result") or "enter") for call in stages
        )
        self.assertEqual(levels, ["info", "warn", "warn", "warn"],
                         "已有 4 个面板出口：CLEAR info + 三个 ENTER_BLOCKED warn，"
                         "不许重复加（多一个就会刷屏）")
        self.assertEqual(
            len(fails), 2,
            "P-225 后只剩两个真正判死的 ENTER_BLOCKED（点确定没离开列表 / 没读到战斗 HUD）；"
            "「无详情面板且无 CLEAR 章」降级为单卡 warn，交给 run 逐张试",
        )
        self.assertEqual(results, ["enter", "skip", "skip"],
                         "stage：CLEAR 跳过 + 空编队跳过 + 进战取证通过")

    def test_run_diag_counts(self):
        node = find_scope(parse(FILES[0]), SCOPE_RUN)
        notifies = calls_of(node, "diag.notify")
        fails = calls_of(node, "diag.fail")
        stages = calls_of(node, "diag.stage")
        levels = sorted(keyword_text(call, "level") for call in notifies)
        self.assertEqual(
            levels, ["err", "warn"],
            "run：参数解析 warn + 异常 err；「找不到可推的关卡」「连续未进战」"
            "两条出口 P-225 起收到 note_push_without_battle 里",
        )
        self.assertEqual(len(fails), 1, "run：只剩异常一条 diag.fail")
        starts = [call for call in stages if keyword(call, "result") is None]
        self.assertEqual(len(starts), 1,
                         "run 开头 stage 不带 result（默认 enter），只有本批新增的这一处")
        self.assertEqual(len(stages), 2, "run：开始 + 空角色跳过")


class TestFailFrames(unittest.TestCase):
    """取证口径：有截屏的出口必须接 frame=，原本不截屏的出口不许新增截屏。"""

    def test_enter_stage_fails_have_frame_from_dump(self):
        node = find_scope(parse(FILES[0]), SCOPE_ENTER_STAGE)
        fails = calls_of(node, "diag.fail")
        self.assertEqual(len(fails), 2, "无面板分支已降级为 warn，不再 diag.fail")
        for call in fails:
            with self.subTest(line=call.lineno):
                frame = keyword(call, "frame")
                self.assertIsNotNone(
                    frame,
                    "%s:%d 该出口原本就 _dump_jdc_frame 取证，必须把返回值接到 frame="
                    % (FILES[0], call.lineno),
                )
                self.assertIsInstance(frame, ast.Name,
                                      "frame 必须是 _dump_jdc_frame 的返回值，不是新截屏")

    def test_every_fail_has_expect(self):
        tree = parse(FILES[0])
        for call in calls_of(tree, "diag.fail"):
            with self.subTest(line=call.lineno):
                self.assertIsNotNone(
                    keyword(call, "expect"),
                    "%s:%d diag.fail 必须写 expect（§24 规则 2）" % (FILES[0], call.lineno),
                )

    def test_run_fails_have_no_new_frame(self):
        node = find_scope(parse(FILES[0]), SCOPE_RUN)
        for call in calls_of(node, "diag.fail"):
            with self.subTest(line=call.lineno):
                self.assertIsNone(
                    keyword(call, "frame"),
                    "run 的失败路径原本不截屏；口径禁止为了过测试新增截屏（§22）",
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


def raiser(message):
    def _raise(*args, **kwargs):
        raise RuntimeError(message)

    return _raise


class OfflineController:
    """离线控制器：截图/点击都记账，绝不真连模拟器。"""

    def __init__(self):
        self.clicks = []
        self.screencaps = 0

    def post_screencap(self):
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
        self.overrides = []

    def override_next(self, node_name, next_list):
        self.overrides.append((node_name, list(next_list)))


STAGE = {"round": 3, "tag": "extra", "tag_text": "额外", "click_point": (100, 200)}
NODE_NAME = "模拟军演_角斗场_推关节点"


def stage_of(**overrides):
    selected = dict(STAGE)
    selected.update(overrides)
    return selected


def argv_of(payload="{}", node_name=NODE_NAME):
    return types.SimpleNamespace(custom_action_param=payload, node_name=node_name)


class DiagBehaviorBase(unittest.TestCase):
    def load(self):
        module = load_module("jdc_route_push.py", "jdc_route_push_diag_bt3")
        logger = self.logger_of(module)
        # 离线测试不真等（case 内会 stub 掉 wait_*，这里只兜住 swipe 的 sleep）。
        module.time = types.SimpleNamespace(sleep=lambda _seconds: None)
        return module, logger

    def fake_diag(self, module):
        fake = FakeDiag()
        module.diag = fake
        return fake

    def fake_jdc(self, module, names=("甲", "乙")):
        saved = []
        jdc = types.SimpleNamespace(
            jdc_route_last_round=None,
            jdc_route_last_tag=None,
            jdc_route_history=[],
            jdc_phase=None,
            jdc_route_current_stars=0,
            jdc_route_tags=["extra", "dot", "ret", "aoe"],
            jdc_preliminary=[{"name": name} for name in names],
            JDC_PHASE_BATTLE="battle",
            JDC_PHASE_SELECT="select",
            JDC_TAG_LABELS={"extra": "额外", "dot": "持续", "ret": "反击", "aoe": "群体"},
            load_calls=[],
            save_calls=saved,
        )

        def load_state():
            jdc.load_calls.append(1)
            return True

        def save_state():
            saved.append(1)
            return True

        jdc.load_jdc_state = load_state
        jdc.save_jdc_state = save_state
        module.jdc = jdc
        return jdc

    def logger_of(self, module):
        logger = getattr(module, "log", None)
        self.assertIsNotNone(
            logger,
            "%s 没有模块级 logger（§24 收口要求 log = logging.getLogger(%r)）"
            % (FILES[0], LOGGER_NAME),
        )
        return logger

    def warned(self, records, level=logging.WARNING):
        return [record for record in records if record.levelno >= level]

    def stub_frame(self, module):
        module.screencap = lambda context: object()
        module._dump_jdc_frame = lambda context, name: "debug/" + name


class TestEnterStageBehavior(DiagBehaviorBase):
    """enter_stage 的六个出口语义：收口只许改可见性，不许改判定。"""

    def test_cleared_stamp_is_skip_stage_and_writes_last_round(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        self.stub_frame(module)
        module.wait_confirm_point = lambda context, fallback: None
        module.clear_stamp_roi = lambda point, roi: [0, 0, 40, 40]
        module.clear_stamp_hit = lambda context, image, stage_box: True
        context = OfflineContext()
        with capture_logs(logger) as records:
            outcome = module.enter_stage(context, stage_of(), {}, NODE_NAME)
        self.assertEqual(outcome, module.ENTER_CLEARED)
        self.assertEqual(jdc.jdc_route_last_round, 3, "CLEAR 章命中才允许推进 last_round")
        self.assertEqual(len(jdc.save_calls), 1)
        self.assertEqual(jdc.jdc_route_history, [], "跳过不是入战，不许写 history")
        self.assertEqual(context.tasker.controller.clicks, [(100, 200)],
                         "只点卡片一次，没有确定可点")
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips, "已通关是跳过语义 ⇒ stage(result=\"skip\")")
        self.assertIn("已通关（CLEAR 章命中）", skips[0]["detail"])
        self.assertEqual(fake.notifies[-1]["level"], "info",
                         "已通关不是本轮失败 ⇒ 面板只留 info 行")
        self.assertIn("已通关", fake.notifies[-1]["message"])
        self.assertEqual(fake.fails, [], "跳过不许 diag.fail")
        self.assertTrue(any("CLEAR" in record.getMessage() for record in records))

    def test_blocked_without_panel_is_warn_not_fail(self):
        """P-225：单张卡打不开只说明这张卡现在打不了，不再判死整轮。"""
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        dumped = []
        module.screencap = lambda context: object()
        module._dump_jdc_frame = lambda context, name: (
            dumped.append(name) or ("debug/" + name)
        )
        module.wait_confirm_point = lambda context, fallback: None
        module.clear_stamp_roi = lambda point, roi: [0, 0, 40, 40]
        module.clear_stamp_hit = lambda context, image, stage_box: False
        module.reopen_detail = lambda context, point, fallback: None
        context = OfflineContext()
        with capture_logs(logger) as records:
            outcome = module.enter_stage(context, stage_of(), {}, NODE_NAME)
        self.assertEqual(outcome, module.ENTER_BLOCKED)
        self.assertIsNone(jdc.jdc_route_last_round, "打不开不许推进 last_round")
        self.assertEqual(jdc.save_calls, [], "打不开不许落盘")
        self.assertEqual(
            fake.fails, [],
            "P-225：单张卡打不开不再是本轮失败，交给 run 逐张试同回合其余卡",
        )
        self.assertEqual(fake.notifies[-1]["level"], "warn")
        self.assertIn("既没有详情面板、也没有 CLEAR 章", fake.notifies[-1]["message"])
        self.assertIn("继续试同回合其余卡", fake.notifies[-1]["message"])
        self.assertTrue(self.warned(records), "同一原因必须落 log.warning")
        self.assertEqual(
            dumped,
            ["jdc_no_panel_round3_extra.png"],
            "取证帧必须带 tag：逐张试卡时不许互相覆盖",
        )

    def test_blocked_when_confirm_did_not_leave_list(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        self.stub_frame(module)
        module.wait_confirm_point = lambda context, fallback: (7, 7)
        module.count_empty_team_slots = lambda context, image, roi: 0
        answers = iter([False, False])
        module.wait_list_left = lambda context: next(answers)
        module.reopen_detail = lambda context, point, fallback: (8, 8)
        context = OfflineContext()
        with capture_logs(logger) as records:
            outcome = module.enter_stage(context, stage_of(), {}, NODE_NAME)
        self.assertEqual(outcome, module.ENTER_BLOCKED)
        self.assertEqual(
            context.tasker.controller.clicks,
            [(100, 200), (7, 7), (8, 8)],
            "点了必须可观测：卡片 + 第一次确定 + 重试确定（重试次数未改）",
        )
        self.assertEqual(fake.fails[0]["frame"], "debug/jdc_click_miss_round3.png")
        self.assertIn("没离开关卡列表", fake.fails[0]["actual"])
        self.assertEqual(fake.notifies[-1]["level"], "warn")
        self.assertIn("点确定后仍停在关卡列表", fake.notifies[-1]["message"])
        self.assertIsNone(jdc.jdc_route_last_round)
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_blocked_when_battle_hud_never_shows(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        self.stub_frame(module)
        module.wait_confirm_point = lambda context, fallback: (7, 7)
        module.count_empty_team_slots = lambda context, image, roi: 0
        module.wait_list_left = lambda context: True
        module.wait_battle_started = lambda context: False
        context = OfflineContext()
        with capture_logs(logger) as records:
            outcome = module.enter_stage(context, stage_of(), {}, NODE_NAME)
        self.assertEqual(outcome, module.ENTER_BLOCKED)
        self.assertEqual(context.tasker.controller.clicks, [(100, 200), (7, 7)])
        self.assertEqual(fake.fails[0]["frame"], "debug/jdc_no_battle_round3.png")
        self.assertIn("没读到战斗 HUD", fake.fails[0]["actual"])
        self.assertEqual(fake.notifies[-1]["level"], "warn")
        self.assertIn("没读到战斗 HUD", fake.notifies[-1]["message"])
        self.assertIsNone(jdc.jdc_route_last_round, "没进战不许推进 last_round")
        self.assertEqual(jdc.save_calls, [])
        self.assertTrue(self.warned(records, logging.ERROR))

    def test_battle_evidence_writes_state_and_enter_stage(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        self.stub_frame(module)
        module.wait_confirm_point = lambda context, fallback: (7, 7)
        module.count_empty_team_slots = lambda context, image, roi: 0
        module.wait_list_left = lambda context: True
        module.wait_battle_started = lambda context: True
        context = OfflineContext()
        with capture_logs(logger) as records:
            outcome = module.enter_stage(context, stage_of(), {}, NODE_NAME)
        self.assertEqual(outcome, module.ENTER_BATTLE)
        self.assertEqual(jdc.jdc_route_last_round, 3)
        self.assertEqual(jdc.jdc_route_last_tag, "extra")
        self.assertEqual(
            jdc.jdc_route_history,
            [{"round": 3, "tag": "extra", "tag_name": "额外", "stars_before": 0}],
        )
        self.assertEqual(jdc.jdc_phase, jdc.JDC_PHASE_BATTLE)
        self.assertEqual(len(jdc.save_calls), 1)
        self.assertEqual(
            fake.stages[-1]["result"], "enter",
            "进战取证通过是正常推进 ⇒ stage(result=\"enter\")",
        )
        self.assertEqual(fake.notifies, [], "正常进战面板零噪音")
        self.assertEqual(fake.fails, [])
        self.assertTrue(any("进战取证通过" in record.getMessage() for record in records))

    def test_empty_team_redirects_without_clicking_confirm(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        self.stub_frame(module)
        module.wait_confirm_point = lambda context, fallback: (7, 7)
        module.count_empty_team_slots = lambda context, image, roi: 2
        context = OfflineContext()
        with capture_logs(logger) as records:
            outcome = module.enter_stage(context, stage_of(), {}, NODE_NAME)
        self.assertEqual(outcome, module.ENTER_REDIRECT)
        self.assertEqual(
            context.overrides,
            [(NODE_NAME, ["模拟军演_角斗场_编队入口"])],
            "空编队必须把出边改成编队入口（控制流未改）",
        )
        self.assertEqual(context.tasker.controller.clicks, [(100, 200)],
                         "空编队不点确定（点了只会空转到超时）")
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips)
        self.assertIn("编队为空", skips[0]["detail"])
        self.assertEqual(fake.notifies, [], "编队入口那边会播报，这里不重复上面板")
        self.assertEqual(fake.fails, [], "转编队不是失败")
        self.assertIsNone(jdc.jdc_route_last_round, "空编队不许写 last_round")
        self.assertTrue(any("编队为空" in record.getMessage() for record in records))


class TestRunBehavior(DiagBehaviorBase):
    """JdcRoutePush.run 的出口语义与可见性。"""

    def _run(self, module, logger, argv, **stubs):
        self.stub_frame(module)
        # P-225：run 里新增了通关章自愈与「同回合逐张试」两条通道。
        # 本类只测出口语义与可见性，把自愈按「什么都没命中」打桩；
        # 逐张试/护栏的行为由 test_jdc_route_progress_seed.py 与
        # test_jdc_route_unclickable.py 两份新测试覆盖。
        stubs.setdefault(
            "seed_last_round_from_stamps_stable",
            lambda *args, **kwargs: False,
        )
        if "choose_stage" in stubs:
            legacy = stubs.pop("choose_stage")
            stubs["choose_stages"] = lambda stages: (
                [] if legacy(stages) is None else [legacy(stages)]
            )
        stubs.setdefault("choose_stages", lambda stages: list(stages)[:1])
        for name, value in stubs.items():
            setattr(module, name, value)
        context = OfflineContext()
        with capture_logs(logger) as records:
            result = module.JdcRoutePush().run(context, argv)
        return result, context, records

    def test_start_stage_visible_and_out_edge_reset(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        selected = stage_of()
        result, context, records = self._run(
            module, logger, argv_of(),
            scan_stages=lambda context, image, roi: [selected],
            enter_stage=lambda context, stage, param, node_name=None: module.ENTER_BATTLE,
        )
        self.assertTrue(result)
        starts = [item for item in fake.stages if "jdc_route_push 开始" in item["detail"]]
        self.assertEqual(len(starts), 1, "run 开头必须有 stage（原来的裸 print 用户看不到）")
        self.assertEqual(starts[0]["result"], "enter", "开头 stage 省略 result ⇒ 默认 enter")
        self.assertEqual(context.overrides[0][0], NODE_NAME)
        self.assertEqual(context.overrides[0][1], list(module.JDC_ROUTE_DEFAULT_NEXT),
                         "每次进屋先把出边复位成战斗结果三选一")
        self.assertEqual(len(jdc.load_calls), 1)
        self.assertEqual(fake.notifies, [], "正常推进面板零噪音")
        self.assertEqual(fake.fails, [])
        self.assertTrue(any("推关出边已复位" in record.getMessage() for record in records))

    def test_empty_roster_on_team_page_is_skip_stage(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module, names=())
        scans = []
        result, context, records = self._run(
            module, logger, argv_of(),
            on_team_page=lambda context, image: True,
            scan_stages=lambda *args: scans.append(1) or [],
        )
        self.assertTrue(result, "回编队补人算正常落地，run 仍返回 True")
        self.assertEqual(scans, [], "已在编队页就不许再扫关（控制流未改）")
        skips = [item for item in fake.stages if item["result"] == "skip"]
        self.assertTrue(skips)
        self.assertIn("回编队入口补人", skips[0]["detail"])
        self.assertEqual(context.overrides[0][1], list(module.JDC_ROUTE_DEFAULT_NEXT),
                         "开头先把出边复位成战斗结果三选一（控制流未改）")
        self.assertEqual(context.overrides[-1], (NODE_NAME, ["模拟军演_角斗场_编队入口"]),
                         "空角色在编队页时再覆盖成编队入口")
        self.assertEqual(fake.notifies, [], "跳过不上面板")
        self.assertEqual(fake.fails, [])
        self.assertEqual(len(jdc.load_calls), 1)
        self.assertTrue(any("回编队入口补人" in record.getMessage() for record in records))

    def test_empty_roster_off_team_page_continues_with_info(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        # 必须显式给空角色：否则会读到真实 jdc_select_character 模块的 jdc_preliminary，
        # 被同进程先跑的其它测试文件污染（例如 test_jdc_clear_team 会把它填成 5 人）。
        self.fake_jdc(module, names=())
        selected = stage_of()
        result, context, records = self._run(
            module, logger, argv_of(),
            on_team_page=lambda context, image: False,
            scan_stages=lambda context, image, roi: [selected],
            enter_stage=lambda context, stage, param, node_name=None: module.ENTER_BATTLE,
        )
        self.assertTrue(result)
        self.assertEqual(fake.notifies, [])
        self.assertTrue(any("本帧已留证" in record.getMessage() for record in records),
                        "空角色但不在编队页：只落 log.info（改前是裸 print）")

    def test_max_swipe_fails_with_warn_and_frame(self):
        """P-225：这条路径现在由护栏统一取证留帧，不再是「无帧」。"""
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        result, context, records = self._run(
            module, logger, argv_of(),
            scan_stages=lambda context, image, roi: [],
            choose_stage=lambda stages: None,
            swipe_forward=lambda context: None,
            JDC_MAX_SWIPE=1,
        )
        self.assertFalse(result)
        self.assertEqual(len(fake.fails), 1)
        self.assertIn("找不到可推的关卡", fake.fails[0]["actual"])
        self.assertIn("至少识别到一个未处理的回合", fake.fails[0]["expect"])
        self.assertEqual(
            fake.fails[0]["frame"],
            "debug/jdc_push_no_battle_1.png",
            "P-225：失败必须带取证帧（护栏统一 _dump_jdc_frame）",
        )
        self.assertEqual(fake.notifies[-1]["level"], "warn")
        self.assertIn("找不到可推的关卡", fake.notifies[-1]["message"])
        self.assertTrue(self.warned(records, logging.ERROR))
        self.assertEqual(len(jdc.load_calls), 1)

    def test_invalid_param_is_visible_and_still_continues(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        result, context, records = self._run(
            module, logger, argv_of("{不是 JSON"),
            scan_stages=lambda context, image, roi: [],
            choose_stage=lambda stages: None,
            swipe_forward=lambda context: None,
            JDC_MAX_SWIPE=1,
        )
        self.assertFalse(result, "参数坏了不阻断推关，最终仍按找不到关卡失败（控制流未改）")
        self.assertEqual(fake.notifies[0]["level"], "warn",
                         "配置被悄悄忽略必须可见（改前是裸 except pass）")
        self.assertIn("参数解析失败", fake.notifies[0]["message"])
        self.assertTrue(any("custom_action_param 解析失败" in record.getMessage()
                            for record in records))
        starts = [item for item in fake.stages if "jdc_route_push 开始" in item["detail"]]
        self.assertEqual(len(starts), 1, "解析失败后仍要继续走推关流程")
        self.assertEqual(len(jdc.load_calls), 1)

    def test_exception_is_err_with_fail(self):
        module, logger = self.load()
        fake = self.fake_diag(module)
        jdc = self.fake_jdc(module)
        jdc.load_jdc_state = raiser("state 坏了")
        result, context, records = self._run(module, logger, argv_of())
        self.assertFalse(result, "抛异常必须收口成 False（run 不向框架抛）")
        self.assertEqual(fake.notifies[-1]["level"], "err")
        self.assertIn("推关异常退出", fake.notifies[-1]["message"])
        self.assertEqual(len(fake.fails), 1)
        self.assertIn("不抛异常", fake.fails[0]["expect"])
        self.assertIsNone(fake.fails[0]["frame"])
        self.assertTrue(self.warned(records, logging.ERROR))


if __name__ == "__main__":
    unittest.main()
