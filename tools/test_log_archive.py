"""Offline regression tests for agent/log_archive.py (P-133).

覆盖三类结果语义：
- succeeded + 探测型 Node.PipelineNode.Failed：failure_reason 不再被顶成 node_failed，
  失败事件收进 probe_misses，跨进程重复按 (node_id, action_id) 去重；
- succeeded + 识别超时：failure_reason 保留 reco_timeout（P-122 线索）；
- failed：failure_reason 维持原判定，probe_misses 必须为空。

真实样本来自 E:/MAA-archive/work/shell_verify/logs/maafw_archive/，
样本目录不存在时整组跳过，合成用例仍会执行。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

import log_archive  # noqa: E402


ARCHIVE_LOG = (
    Path("E:/MAA-archive/work/shell_verify/logs/maafw_archive")
    / "maafw_20261112_105415_329893.log"
)


def parse_log(path: Path):
    """把一个 maafw.log 喂给归档器，返回落盘的 task_runs 记录（按文件名排序）。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "debug").mkdir(parents=True)
        shutil.copyfile(path, root / "debug" / "maafw.log")
        archiver = log_archive.Archiver(root)
        # run() 的启动序列；缺目录时 _finalize 的 OSError 会被静默吞掉。
        archiver._ensure_dirs()
        archiver.poll_once()
        return [
            json.loads(item.read_text(encoding="utf-8"))
            for item in sorted((root / "logs" / "task_runs").glob("*.json"))
        ]


def _event(ts, msg, details):
    return (
        "[%s][INF][Px1][Tx1][Utils/EventDispatcher.hpp][L65]"
        "[MaaNS::EventDispatcher::notify] !!!OnEventNotify!!! [handle=true] "
        "[msg=%s] [details=%s]"
        % (ts, msg, json.dumps(details, ensure_ascii=False))
    )


def _timeout(ts, node, duration_ms=20190):
    return (
        "[%s][WRN][Px1][Tx1][PipelineTask.cpp][L155]"
        "[MaaNS::TaskNS::PipelineTask::run_next] Task timeout [pretask.name=%s] "
        "[duration_since(start_clock)=%dms] [pretask.reco_timeout=20000ms]"
        % (ts, node, duration_ms)
    )


def parse_synthetic(lines):
    """把合成日志行写成临时 maafw.log 并解析。"""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "maafw.log"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return parse_log(path)


@unittest.skipUnless(ARCHIVE_LOG.is_file(), "真实归档样本不存在：%s" % ARCHIVE_LOG)
class RealArchiveTests(unittest.TestCase):
    """用 2026-11-12 shell_verify 归档复现 P-133 的三条记录。"""

    @classmethod
    def setUpClass(cls):
        cls.records = parse_log(ARCHIVE_LOG)

    def _pick(self, entry, result):
        hits = [
            record
            for record in self.records
            if record.get("entry") == entry and record.get("result") == result
        ]
        self.assertEqual(len(hits), 1, "entry=%s result=%s 命中 %d 条" % (entry, result, len(hits)))
        return hits[0]

    def test_s1_succeeded_with_probe_failures(self):
        record = self._pick("芯片制作任务开始", "succeeded")
        self.assertEqual(record["result"], "succeeded")
        self.assertIsNone(record["failure_reason"])
        self.assertEqual(record["schema_version"], 2)
        self.assertEqual(len(record["node_failures"]), 2)
        self.assertEqual(
            sorted(item["node_id"] for item in record["node_failures"]),
            [300000063, 300000101],
        )
        self.assertEqual(len(record["probe_misses"]), 2)
        self.assertEqual(
            sorted(item["node_id"] for item in record["probe_misses"]),
            [300000063, 300000101],
        )
        for miss in record["probe_misses"]:
            self.assertEqual(sorted(miss), sorted(
                ["ts", "node", "node_id", "hit_node", "action", "action_id", "action_success"]
            ))
            self.assertEqual(miss["node"], "首页标志1")
            self.assertEqual(miss["hit_node"], "启动_资源后")
            self.assertIs(miss["action_success"], False)

    def test_s2_clean_succeeded_control(self):
        record = self._pick("启动_资源前", "succeeded")
        self.assertIsNone(record["failure_reason"])
        self.assertEqual(record["node_failures"], [])
        self.assertEqual(record["probe_misses"], [])
        self.assertEqual(record["schema_version"], 2)

    def test_s3_real_failure_keeps_timeout_reason(self):
        record = self._pick("芯片制作任务开始", "failed")
        self.assertEqual(record["result"], "failed")
        self.assertEqual(record["failure_reason"], "reco_timeout:进入基建")
        self.assertEqual(record["probe_misses"], [])
        # 原始 4 条 PipelineNode.Failed（2 进程 x 2 节点）收敛到 2 条。
        self.assertEqual(len(record["node_failures"]), 2)


class SyntheticRecordTests(unittest.TestCase):
    def test_succeeded_with_timeout_keeps_reco_timeout(self):
        record = parse_synthetic(
            [
                _event("2026-11-22 12:00:00.000", "Tasker.Task.Starting",
                       {"entry": "合成任务", "task_id": 1}),
                _timeout("2026-11-22 12:00:01.000", "进入基建"),
                _event("2026-11-22 12:00:02.000", "Tasker.Task.Succeeded",
                       {"entry": "合成任务", "task_id": 1}),
            ]
        )[0]
        self.assertEqual(record["result"], "succeeded")
        self.assertEqual(record["failure_reason"], "reco_timeout:进入基建")
        self.assertEqual(record["probe_misses"], [])
        self.assertTrue(record["suspicious"])

    def test_duplicate_pipeline_failures_collapse_to_one(self):
        lines = [
            _event("2026-11-22 12:00:00.000", "Tasker.Task.Starting",
                   {"entry": "合成任务", "task_id": 1}),
        ]
        for index in range(4):
            lines.append(
                _event(
                    "2026-11-22 12:00:01.%03d" % index,
                    "Node.PipelineNode.Failed",
                    {
                        "name": "首页标志1",
                        "node_id": 300000001,
                        "node_details": {"name": "启动_资源后", "node_id": 300000001},
                        "action_details": {
                            "name": "启动_资源后",
                            "action_id": 500000001,
                            "success": False,
                        },
                        "task_id": 1,
                    },
                )
            )
        lines.append(
            _event("2026-11-22 12:00:02.000", "Tasker.Task.Succeeded",
                   {"entry": "合成任务", "task_id": 1})
        )
        record = parse_synthetic(lines)[0]
        self.assertEqual(record["result"], "succeeded")
        self.assertIsNone(record["failure_reason"])
        self.assertEqual(len(record["node_failures"]), 1)
        self.assertEqual(record["node_failures"][0]["node_id"], 300000001)
        self.assertEqual(record["node_failures"][0]["hit_node"], "启动_资源后")
        self.assertEqual(record["node_failures"][0]["action"]["action_id"], 500000001)
        self.assertEqual(len(record["probe_misses"]), 1)

    def _archive_with_steps(self, entry, task_id, steps, tail_msg, extra_lines=()):
        """把 steps 写进 task_steps.jsonl，再跑一遍「任务开始 → 结束」的归档。"""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "debug").mkdir(parents=True)
        archiver = log_archive.Archiver(root)
        archiver._ensure_dirs()
        log_path = root / "debug" / "maafw.log"
        steps_path = root / "logs" / "task_steps.jsonl"
        # 任务开始前 task_steps.jsonl 已存在，steps_pos 才落在文件末尾。
        steps_path.write_text("", encoding="utf-8")
        log_path.write_text(
            _event("2026-11-22 12:00:00.000", "Tasker.Task.Starting",
                   {"entry": entry, "task_id": task_id}) + "\n",
            encoding="utf-8",
        )
        archiver.poll_once()
        steps_path.write_text(
            "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in steps),
            encoding="utf-8",
        )
        with open(log_path, "a", encoding="utf-8") as fh:
            for line in list(extra_lines) + [
                _event("2026-11-22 12:00:01.000", tail_msg,
                       {"entry": entry, "task_id": task_id})
            ]:
                fh.write(line + "\n")
        archiver.poll_once()
        records = [
            json.loads(item.read_text(encoding="utf-8"))
            for item in sorted((root / "logs" / "task_runs").glob("*.json"))
        ]
        self.assertEqual(len(records), 1, records)
        return records[0]

    def test_skip_stage_archives_reason_and_stays_succeeded(self):
        """P-134/P-147：跳过原因写进 stages；pipeline 正常结束的任务仍是 succeeded、
        failure_reason 为 None（守住 P-133 语义：skip 不算失败），并由 skip stage
        派生 skipped / skip_code / skip_reason 三个恒定键。"""
        enter_detail = (
            "模式=REAL（面板:芯片合成_执行模式）主技能=[] 品质=['R5'] 阈值=2/1/1/1"
            "｜跳过=config_missing：实例配置不可用：p.json（config_missing）｜声明=未声明"
        )
        skip_detail = "实例配置不可用：p.json（config_missing）"
        record = self._archive_with_steps(
            "芯片合成任务开始",
            7,
            [
                {"kind": "stage", "stage": "芯片合成", "result": "enter",
                 "detail": enter_detail, "ts": "2026-11-22T12:00:00.100+08:00"},
                {"kind": "stage", "stage": "芯片合成·SKIP_config_missing", "result": "skip",
                 "detail": skip_detail, "ts": "2026-11-22T12:00:00.200+08:00"},
            ],
            "Tasker.Task.Succeeded",
        )
        self.assertTrue(record["stages"], record)
        self.assertIn("跳过=config_missing", record["stages"][0]["detail"])
        self.assertEqual(record["result"], "succeeded")
        self.assertIsNone(record["failure_reason"])
        self.assertEqual(record["schema_version"], 2)
        self.assertIs(record["skipped"], True)
        self.assertEqual(record["skip_code"], "config_missing")
        self.assertEqual(record["skip_reason"], skip_detail)
        self.assertIn("config_missing", record["skip_reason"])

    def test_no_skip_stage_keeps_skip_view_empty(self):
        """只有 enter/exit 的任务：派生键恒定存在，但都表示「没跳过」。"""
        record = self._archive_with_steps(
            "芯片合成任务开始",
            8,
            [
                {"kind": "stage", "stage": "芯片合成", "result": "enter",
                 "detail": "模式=REAL 主技能=['连击']", "ts": "2026-11-22T12:00:00.100+08:00"},
                {"kind": "stage", "stage": "芯片合成", "result": "exit",
                 "detail": "done", "ts": "2026-11-22T12:00:00.900+08:00"},
            ],
            "Tasker.Task.Succeeded",
        )
        self.assertEqual(record["result"], "succeeded")
        self.assertIs(record["skipped"], False)
        self.assertIsNone(record["skip_code"])
        self.assertIsNone(record["skip_reason"])

    def test_failed_with_skip_stage_keeps_failure_attribution(self):
        """失败任务带 skip stage：failure_reason 仍归到节点失败，skip 只进派生视图。"""
        record = self._archive_with_steps(
            "芯片合成任务开始",
            9,
            [
                {"kind": "stage", "stage": "芯片合成", "result": "enter",
                 "detail": "模式=REAL 主技能=[]", "ts": "2026-11-22T12:00:00.100+08:00"},
                {"kind": "stage", "stage": "芯片合成·SKIP_no_main_skill", "result": "skip",
                 "detail": "面板「芯片合成_主技能」未勾选任何技能（p.json）",
                 "ts": "2026-11-22T12:00:00.200+08:00"},
                {"kind": "fail", "stage": "芯片合成", "cond": "材料不足",
                 "expect": "3 张", "actual": "2 张", "frame": "f.png",
                 "ts": "2026-11-22T12:00:00.600+08:00"},
                {"kind": "judge", "cond": "槽位数量", "expect": 3, "actual": 2, "ok": False,
                 "ts": "2026-11-22T12:00:00.700+08:00"},
            ],
            "Tasker.Task.Failed",
            extra_lines=[
                _event("2026-11-22 12:00:00.500", "Node.PipelineNode.Failed",
                       {"name": "首页标志1", "node_id": 300000001,
                        "node_details": {"name": "启动_资源后", "node_id": 300000001},
                        "action_details": {"name": "启动_资源后", "action_id": 500000001,
                                           "success": False},
                        "task_id": 9}),
            ],
        )
        self.assertEqual(record["result"], "failed")
        self.assertEqual(record["failure_reason"], "node_failed:首页标志1")
        self.assertIs(record["skipped"], True)
        self.assertEqual(record["skip_code"], "no_main_skill")
        self.assertIn("no_main_skill", record["skip_reason"])

    def test_skip_view_tolerates_none_stages(self):
        """stages 被清空时不许抛：派生视图退回「没跳过」，整条记录照常归档。"""
        record = log_archive._TaskRecord(
            "芯片合成任务开始", 10, "2026-11-22 12:00:00.000", "")
        record.stages = None
        self.assertEqual(record._skip_view(), (False, None, None))
        self.assertIs(record.to_dict()["skipped"], False)
        self.assertIsNone(record.to_dict()["skip_code"])

    def test_skip_view_skips_non_dict_stages(self):
        """steps 混进非 dict 行时跳过它，后面的 skip stage 仍要认出来。"""
        record = log_archive._TaskRecord(
            "芯片合成任务开始", 11, "2026-11-22 12:00:00.000", "")
        record.stages = [
            "oops",
            {"kind": "stage", "result": "skip", "stage": "X·SKIP_abc", "detail": "d"},
        ]
        self.assertEqual(record._skip_view(), (True, "abc", "abc：d"))


if __name__ == "__main__":
    unittest.main()
