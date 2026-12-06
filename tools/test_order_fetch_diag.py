# -*- coding: utf-8 -*-
"""订单好友 agent 的「跳过（skip）」契约（P-135）单测。

不碰设备、不碰网络、不碰仓库里的真实状态文件：
- diag._STEP_FILE 指到 tempdir，只读我们自己写的那份 jsonl；
- CustomAction 的 context 用 _Ctx 记录 override_next；
- load_state / save_state / order_config 全部 mock 掉。

覆盖（对应 recon §5 的 7 条）：
1. 一次 skip 必须三处同时产出（jsonl stage / WARNING 日志 / stdout 的 warn: 行）；
2. 正常路径（命中 UID 分支）不得产出 skip；
3. 一个早退只产出一条 warn 行（一任务一条聚合）；
4. 源码里没有裸 print；
5. tip() 调用点冻结为 8（B 类零改动）；
6. 4 个 override_next 目标逐字符不变、分布不变；
7. 未登记的跳过码抛 ValueError，且不留任何副作用。
"""

from __future__ import annotations

import ast
import io
import json
import logging
import sys
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "agent"
if str(AGENT) not in sys.path:
    sys.path.insert(0, str(AGENT))

import diag  # noqa: E402
import order_fetch  # noqa: E402

SOURCE = io.open(AGENT / "order_fetch.py", encoding="utf-8").read()
TREE = ast.parse(SOURCE)

# B 类调用点：正常路径提示，本轮零改动。
EXPECTED_TIP_CALLS = 8
# A 类：10 处带改道 + 1 处（删除登记完成）只留痕。
EXPECTED_SKIP_CALLS = 11

# 改道的 4 个目标必须逐字符原样（改一个字就是改 pipeline 连线）。
APPROVED_TARGETS = {
    ("订单_加好友后衔接",),
    ("子任务_进入首页",),
    ("加好友完毕",),
    ("清理完毕退出",),
}
EXPECTED_TARGET_COUNTS = {
    ("订单_加好友后衔接",): 3,
    ("子任务_进入首页",): 1,
    ("加好友完毕",): 5,
    ("清理完毕退出",): 1,
}


def _calls(name):
    """源码里名为 name 的全部调用节点。"""
    for node in ast.walk(TREE):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == name:
                yield node


def _literal(node):
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None


class _Ctx:
    """最小 context：只记 override_next，够 skip() 用。"""

    def __init__(self):
        self.overrides = []

    def override_next(self, node_name, next_list):
        self.overrides.append((node_name, list(next_list)))


class SkipDiagTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.steps = self.tmp / "logs" / "task_steps.jsonl"
        self.steps.parent.mkdir(parents=True, exist_ok=True)
        self._old_step_file = diag._STEP_FILE
        diag._STEP_FILE = self.steps
        diag.reset_stage_budget()
        self.addCleanup(self._restore_step_file)
        self.ctx = _Ctx()
        self.argv = SimpleNamespace(node_name="节点A", custom_action_param="{}")

    def _restore_step_file(self):
        diag._STEP_FILE = self._old_step_file
        diag.reset_stage_budget()

    def _records(self):
        if not self.steps.is_file():
            return []
        return [
            json.loads(line)
            for line in self.steps.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _warn_lines(self, stdout):
        return [ln for ln in stdout.splitlines() if ln.startswith("warn:")]

    # 1. 三处同时产出 -------------------------------------------------------
    def test_skip_emits_stage_log_and_panel(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), self.assertLogs(
            "laa.order_fetch", level="WARNING"
        ) as cm:
            ret = order_fetch.skip(
                self.ctx,
                self.argv,
                "TAKE_NO_CONFIG",
                "原因X",
                detail="细节Y",
                go_next=["加好友完毕"],
            )

        self.assertIs(ret, True)
        self.assertEqual(self.ctx.overrides, [("节点A", ["加好友完毕"])])

        # ① jsonl：结构化 stage，result 必须是 skip（严格比对，P-147 靠它区分）
        recs = self._records()
        self.assertEqual(len(recs), 1, recs)
        rec = recs[0]
        self.assertEqual(rec["kind"], "stage")
        self.assertEqual(rec["stage"], "订单好友·SKIP_TAKE_NO_CONFIG")
        self.assertEqual(rec["result"], "skip")
        self.assertIn("原因X（细节Y）", rec["detail"])

        # ② WARNING 日志：一条，带 code 便于按原因聚合
        self.assertEqual(len(cm.records), 1, cm.output)
        msg = cm.records[0].getMessage()
        self.assertIn("TAKE_NO_CONFIG", msg)
        self.assertIn("原因X（细节Y）", msg)

        # ③ 面板：一行 warn:（壳只认行首前缀，且必须来自 stdout）
        warns = self._warn_lines(out.getvalue())
        self.assertEqual(len(warns), 1, out.getvalue())
        self.assertIn("订单好友 跳过（TAKE_NO_CONFIG）：原因X（细节Y）", warns[0])

    # 2. 正常路径无 skip ---------------------------------------------------
    def test_normal_path_produces_no_skip(self):
        out = io.StringIO()
        with mock.patch.object(
            order_fetch, "order_config", lambda param=None, **kw: ("uid", "123456789")
        ), mock.patch.object(
            order_fetch, "load_state", lambda: {"friends": []}
        ), mock.patch("sys.stdout", out):
            ret = order_fetch.OrderGroupCheckConfig().run(self.ctx, self.argv)

        self.assertIs(ret, True)
        self.assertEqual(self.ctx.overrides, [])
        self.assertEqual(self._records(), [])
        self.assertEqual(self._warn_lines(out.getvalue()), [])

    # 3. 一个早退一条 warn 行（端到端，走真实的 custom_action） -----------------
    def test_one_skip_one_warn_line_end_to_end(self):
        out = io.StringIO()
        with mock.patch.object(
            order_fetch, "load_state", lambda: {"friends": []}
        ), mock.patch("sys.stdout", out), self.assertLogs(
            "laa.order_fetch", level="WARNING"
        ) as cm:
            ret = order_fetch.OrderFriendBlacklistCheck().run(self.ctx, self.argv)

        self.assertIs(ret, True)
        self.assertEqual(self.ctx.overrides, [("节点A", ["子任务_进入首页"])])
        self.assertEqual(len(self._warn_lines(out.getvalue())), 1, out.getvalue())
        self.assertEqual(len(cm.records), 1, cm.output)
        recs = self._records()
        self.assertEqual(len(recs), 1, recs)
        self.assertEqual(recs[0]["stage"], "订单好友·SKIP_BLACKLIST_NO_PENDING")
        self.assertEqual(recs[0]["result"], "skip")

    # 4. 无裸 print -------------------------------------------------------
    def test_no_bare_print_in_source(self):
        prints = list(_calls("print"))
        self.assertEqual(prints, [], "order_fetch.py 里还有裸 print（面板/日志都不认）")

    # 5. tip 调用点冻结 ---------------------------------------------------
    def test_tip_call_sites_frozen(self):
        tips = list(_calls("tip"))
        self.assertEqual(
            len(tips),
            EXPECTED_TIP_CALLS,
            "B 类 tip 调用点应保持 %d 处（本轮零改动）" % EXPECTED_TIP_CALLS,
        )
        self.assertEqual(len(list(_calls("skip"))), EXPECTED_SKIP_CALLS)

    # 6. 改道目标逐字符不变 ------------------------------------------------
    def test_override_targets_unchanged(self):
        targets = []
        for node in ast.walk(TREE):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "override_next"):
                continue
            self.assertEqual(len(node.args), 2, "override_next 只应有 (node_name, next)")
            targets.append(tuple(_literal(node.args[1]) or ()))

        # 整份源码只有 skip() 里那一处 override_next（改道集中收口在 skip 内部），
        # 且它用的是 skip() 的 go_next 形参 —— 没有任何写死在动作里的改道目标。
        self.assertEqual(len(targets), 1, targets)
        solo = next(
            n
            for n in ast.walk(TREE)
            if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "override_next"
        )
        self.assertIsInstance(solo.args[1], ast.Name)
        self.assertEqual(solo.args[1].id, "go_next")

        # 真实改道目标要看 skip(...) 的关键字实参
        got = []
        for node in _calls("skip"):
            kw = {k.arg: k.value for k in node.keywords if k.arg}
            if "go_next" in kw:
                got.append(tuple(_literal(kw["go_next"]) or ()))
        self.assertEqual(len(got), 10, got)
        self.assertEqual(set(got), APPROVED_TARGETS)
        self.assertEqual(Counter(got), Counter(EXPECTED_TARGET_COUNTS))

    # 7. 未知 code 抛 ValueError 且无副作用 ---------------------------------
    def test_unknown_code_raises_without_side_effects(self):
        out = io.StringIO()
        records = []

        class _Spy(logging.Handler):
            def emit(self, record):
                records.append(record)

        handler = _Spy()
        logger = logging.getLogger("laa.order_fetch")
        logger.addHandler(handler)
        try:
            with mock.patch("sys.stdout", out):
                with self.assertRaises(ValueError) as raised:
                    order_fetch.skip(self.ctx, self.argv, "NOT_A_REAL_CODE", "原因")
        finally:
            logger.removeHandler(handler)

        self.assertIn("未登记的跳过码", str(raised.exception))
        self.assertEqual(self.ctx.overrides, [])
        self.assertEqual(self._records(), [])
        self.assertEqual(out.getvalue(), "")
        self.assertEqual([r.getMessage() for r in records], [])

    # 附加：所有 skip 调用点的 code 都在白名单里 -----------------------------
    def test_every_skip_code_is_whitelisted(self):
        codes = []
        for node in _calls("skip"):
            self.assertGreaterEqual(len(node.args), 3, "skip 至少要有 (ctx, argv, code)")
            code = _literal(node.args[2])
            self.assertIsInstance(code, str, "skip 的 code 必须是字面量，便于静态核对")
            codes.append(code)
        self.assertEqual(len(codes), EXPECTED_SKIP_CALLS)
        for code in codes:
            self.assertIn(code, order_fetch.SKIP_CODES)
        # 白名单里的每个码都真的有人用（没有僵尸码）
        self.assertEqual(set(codes), set(order_fetch.SKIP_CODES))

    # 附加：删除登记完成这条没有 go_next 的早退也三处可见 ---------------------
    def test_finish_delete_claim_without_go_next_still_visible(self):
        out = io.StringIO()
        with mock.patch.object(
            order_fetch, "load_state", lambda: {"friends": []}
        ), mock.patch.object(order_fetch, "save_state", lambda state: None), mock.patch(
            "sys.stdout", out
        ), self.assertLogs(
            "laa.order_fetch", level="WARNING"
        ) as cm:
            ret = order_fetch.FinishDeleteClaim().run(self.ctx, self.argv)

        self.assertIs(ret, True)
        self.assertEqual(self.ctx.overrides, [])
        self.assertEqual(len(self._warn_lines(out.getvalue())), 1, out.getvalue())
        self.assertEqual(len(cm.records), 1, cm.output)
        recs = self._records()
        self.assertEqual(len(recs), 1, recs)
        self.assertEqual(recs[0]["stage"], "订单好友·SKIP_FINISH_NO_HELD")


    # 附加：归档侧 —— result="skip" 原样进 task_runs.stages，且不冒充失败步骤 -----
    def test_archiver_keeps_skip_stage(self):
        import log_archive

        with mock.patch("sys.stdout", io.StringIO()), self.assertLogs(
            "laa.order_fetch", level="WARNING"
        ):
            order_fetch.skip(
                self.ctx,
                self.argv,
                "TAKE_NO_CONFIG",
                "原因X",
                go_next=["加好友完毕"],
            )

        arch = log_archive.Archiver(self.tmp)
        rec = log_archive._TaskRecord("下单", "t1", "2026-11-22 10:00:00.000000", "seg")
        rec.steps_pos = 0
        rec.result = "succeeded"
        arch._collect_steps(rec)

        self.assertEqual(len(rec.stages), 1, rec.stages)
        self.assertEqual(rec.stages[0]["stage"], "订单好友·SKIP_TAKE_NO_CONFIG")
        self.assertEqual(rec.stages[0]["result"], "skip")
        # succeeded 任务里的 skip 不得被当成失败步骤 / 未达条件
        self.assertIsNone(rec.failure_step)
        self.assertEqual(rec.unmet, [])
        self.assertEqual(rec.diagnosis_source, "diag")
        self.assertEqual(rec.to_dict()["stages"][0]["result"], "skip")


if __name__ == "__main__":
    unittest.main()
