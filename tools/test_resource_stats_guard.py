# -*- coding: utf-8 -*-
"""P-212 回归测试：资源统计的方向/量级守卫 + 双帧读数一致性。

全部用例离线：注入假 OCR 读数（read_once/grab）或猴补 read_resources，
不需要设备、不需要 OCR 引擎。

用法：python tools/test_resource_stats_guard.py
红测：MCC_RESOURCE_STATS_AGENT_DIR 指向改前 agent 副本（旧实现），本文件必须变红。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

# 红测用：MCC_RESOURCE_STATS_AGENT_DIR 指向改前 agent 目录，旧实现必须让本文件变红。
_AGENT_DIR = Path(os.environ.get("MCC_RESOURCE_STATS_AGENT_DIR")
                  or (Path(__file__).resolve().parent.parent / "agent"))
if str(_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(_AGENT_DIR))
# 红测时 _AGENT_DIR 只有旧版 resource_stats.py，diag/ui_mask 仍从仓库 agent 目录借（追加在末尾）
_REPO_AGENT_DIR = Path(__file__).resolve().parent.parent / "agent"
if _AGENT_DIR != _REPO_AGENT_DIR and str(_REPO_AGENT_DIR) not in sys.path:
    sys.path.append(str(_REPO_AGENT_DIR))

# 用临时目录覆盖数据路径，避免污染真实账本
os.environ["RESOURCE_STATS_DIR"] = tempfile.mkdtemp(prefix="resource_stats_guard_")

import resource_stats as rs  # noqa: E402

PIPELINE_DIR = Path(__file__).resolve().parent.parent / "assets" / "resource" / "pipeline"
LOGGER = "laa.resource_stats"


# ---------- 构造假读数 ----------

def _full(coin, gem, ap_current, ap_max=240):
    """三项齐全的一次读数（成功）。"""
    return {
        "ap": rs.ResourceReading("ap", "体力", {"current": ap_current, "max": ap_max},
                                 "%s/%s" % (ap_current, ap_max), 0.99, success=True),
        "coin": rs.ResourceReading("coin", "金币", coin, str(coin), 0.99, success=True),
        "gem": rs.ResourceReading("gem", "粲晶", gem, str(gem), 0.99, success=True),
    }


def _coin(coin):
    return rs.ResourceReading("coin", "金币", coin, str(coin), 0.99, success=True)


def _gem(gem):
    return rs.ResourceReading("gem", "粲晶", gem, str(gem), 0.99, success=True)


def _ap(current, maximum=240):
    return rs.ResourceReading("ap", "体力", {"current": current, "max": maximum},
                              "%s/%s" % (current, maximum), 0.99, success=True)


class _FakeController:
    def __init__(self, image):
        self._image = image

    def post_screencap(self):
        return self

    def wait(self):
        return self

    def get(self):
        return self._image


def _fake_context(image=None):
    return SimpleNamespace(tasker=SimpleNamespace(controller=_FakeController(image)))


def _argv(task, phase, account):
    return SimpleNamespace(
        custom_action_param=json.dumps({"task": task, "phase": phase, "account": account})
    )


def _last_line(account):
    lines = rs.jsonl_path(account).read_text(encoding="utf-8").strip().split("\n")
    return json.loads(lines[-1])


def _record_pair(task, account, before, after):
    run_id = "run_" + account
    rec_before = rs.record_before(account, task, run_id, before)
    rec_after = rs.record_after(account, task, run_id, rec_before, after)
    return rec_before, rec_after


def _declared_pipeline_tasks():
    """扫描 assets/resource/pipeline：resource_stats 节点实际声明的 task。"""
    tasks = {}
    for path in sorted(PIPELINE_DIR.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for node_name, node in data.items():
            if not isinstance(node, dict) or node.get("custom_action") != "resource_stats":
                continue
            param = node.get("custom_action_param") or {}
            if isinstance(param, str):
                try:
                    param = json.loads(param)
                except ValueError:
                    continue
            if not isinstance(param, dict):
                continue
            task = param.get("task")
            tasks.setdefault(task, []).append((path.name, node_name, param.get("phase")))
    return tasks


# ---------- 1. 正常路径不受影响 ----------

class NormalPathTests(unittest.TestCase):
    def test_normal_run_records_plain_delta(self):
        rec_before, rec_after = _record_pair(
            "DailyRewards", "guard_normal",
            _full(1000, 500, 200),
            _full(1200, 520, 190),
        )
        self.assertEqual(rec_after["delta"], {"ap": -10, "coin": 200, "gem": 20})
        self.assertNotIn("rejected", rec_after)
        self.assertEqual(rec_after["before_ts"], rec_before["ts"])

    def test_normal_record_keeps_legacy_fields(self):
        _, rec_after = _record_pair(
            "MailAttachments", "guard_legacy_fields",
            _full(1000, 500, 200),
            _full(1003, 500, 200),
        )
        self.assertEqual(
            set(rec_after),
            {"schema", "ts", "account", "task", "run_id", "phase",
             "resources", "delta", "before_ts"},
        )
        # 正常读数不带 P-212 新增字段
        self.assertNotIn("unstable", rec_after["resources"]["coin"])
        self.assertNotIn("alt_raw", rec_after["resources"]["coin"])

    def test_summary_format_unchanged(self):
        rec_before, rec_after = _record_pair(
            "DailyRewards", "guard_summary",
            _full(1000, 500, 200),
            _full(1200, 520, 190),
        )
        summary = rs.format_summary("DailyRewards", rec_after["delta"],
                                    rec_before["resources"], rec_after["resources"])
        self.assertEqual(summary, "本次 DailyRewards：体力 200→190，金币 +200，粲晶 +20")


# ---------- 2. 方向守卫 ----------

class DirectionGuardTests(unittest.TestCase):
    def test_icon_prefix_smear_rejected(self):
        """P-212 现场 1 的同一形态：0 花费却出现巨额正账（图标"2"被 OCR 吞进数字）。

        台账原始现场是 379957→2304957（+1925000）；这里用 P-212 第二次 run 的真值
        304957 被读成 2304957（+2000000）复现，方向与量级都该拒收。
        """
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            _, rec_after = _record_pair(
                "ShopPurchase", "guard_smear",
                _full(304957, 8316, 200),
                _full(2304957, 8316, 200),
            )
        rejected = rec_after["rejected"]["coin"]
        self.assertIsNone(rec_after["delta"]["coin"])
        self.assertEqual(rejected["reason"], "direction")
        self.assertEqual(rejected["before"], 304957)
        self.assertEqual(rejected["after"], 2304957)
        self.assertEqual(rejected["delta"], 2000000)
        text = "\n".join(logs.output)
        for piece in ("run_guard_smear", "金币", "304957", "2304957", "2000000", "原因="):
            self.assertIn(piece, text)

    def test_truncated_gem_rejected_by_magnitude(self):
        """P-212 现场 2：before 粲晶被截断成 83，1 万变 83 的假扣账。"""
        with self.assertLogs(LOGGER, level="WARNING"):
            _, rec_after = _record_pair(
                "ShopPurchase", "guard_truncated",
                _full(304957, 8316, 200),
                _full(304957, 83, 200),
            )
        rejected = rec_after["rejected"]["gem"]
        self.assertIsNone(rec_after["delta"]["gem"])
        # 方向是 down（真扣也合法），能挡住它的是量级
        self.assertEqual(rejected["reason"], "magnitude")
        self.assertEqual(rejected["delta"], -8233)

    def test_coin_overshoot_rejected_by_magnitude(self):
        """假账 2：-2000000 的方向是 down，但量级是余额的 87%。"""
        with self.assertLogs(LOGGER, level="WARNING"):
            _, rec_after = _record_pair(
                "ShopPurchase", "guard_overshoot",
                _full(2304957, 8316, 200),
                _full(304957, 8316, 200),
            )
        self.assertEqual(rec_after["rejected"]["coin"]["reason"], "magnitude")
        self.assertEqual(rec_after["rejected"]["coin"]["delta"], -2000000)

    def test_shop_purchase_real_spend_accepted(self):
        """真实花费 75000（24.6%）必须放行，且余量充足。"""
        with self.assertNoLogs(LOGGER, level="WARNING"):
            _, rec_after = _record_pair(
                "ShopPurchase", "guard_real_spend",
                _full(304957, 8316, 200),
                _full(229957, 8315, 200),
            )
        self.assertEqual(rec_after["delta"]["coin"], -75000)
        self.assertEqual(rec_after["delta"]["gem"], -1)
        self.assertNotIn("rejected", rec_after)

    def test_startup_flat_rejected(self):
        """StartUp 不该改金币：哪怕只多 10000（量级只有 3.3%）也要拒收。"""
        with self.assertLogs(LOGGER, level="WARNING"):
            _, rec_after = _record_pair(
                "StartUp", "guard_startup_flat",
                _full(304957, 8316, 200),
                _full(314957, 8316, 200),
            )
        self.assertIsNone(rec_after["delta"]["coin"])
        self.assertEqual(rec_after["rejected"]["coin"]["reason"], "direction")

    def test_startup_unchanged_accepted(self):
        with self.assertNoLogs(LOGGER, level="WARNING"):
            _, rec_after = _record_pair(
                "StartUp", "guard_startup_same",
                _full(304957, 8316, 200),
                _full(304957, 8316, 200),
            )
        self.assertEqual(rec_after["delta"], {"ap": 0, "coin": 0, "gem": 0})
        self.assertNotIn("rejected", rec_after)

    def test_infra_shift_increase_allowed(self):
        """基建换班交付星币订单：金币只增，增加不能拒收。"""
        self.assertIsNone(rs.guard_delta("InfraShift", "coin", 100000, 150000, 50000))
        self.assertEqual(rs.guard_delta("InfraShift", "gem", 8316, 8000, -316), "direction")

    def test_chip_craft_spend_allowed(self):
        self.assertIsNone(rs.guard_delta("ChipCraft", "gem", 8316, 8000, -316))
        self.assertEqual(rs.guard_delta("ChipCraft", "gem", 8000, 8316, 316), "direction")

    def test_direction_table_covers_all_seven_tasks(self):
        self.assertEqual(
            set(rs.TASK_DIRECTIONS),
            {"ShopPurchase", "StartUp", "DailyRewards", "MailAttachments",
             "InfraShift", "ChipCraft", "DailyExplore"},
        )

    def test_daily_explore_coin_gem_up_and_ap_unrestricted(self):
        self.assertIsNone(rs.guard_delta("DailyExplore", "coin", 100000, 110000, 10000))
        self.assertIsNone(rs.guard_delta("DailyExplore", "gem", 1000, 1050, 50))
        self.assertEqual(rs.guard_delta("DailyExplore", "coin", 100000, 90000, -10000), "direction")
        self.assertEqual(rs.guard_delta("DailyExplore", "gem", 1000, 950, -50), "direction")
        self.assertIsNone(rs.guard_delta("DailyExplore", "ap", 240, 65, -175, ap_limit=240))
        self.assertIsNone(rs.guard_delta("DailyExplore", "ap", 40, 160, 120, ap_limit=240))

    def test_direction_table_matches_pipeline_declarations(self):
        """守卫表必须和 pipeline 里实际出现的 task 名一致，防止漏挂新任务。"""
        declared = _declared_pipeline_tasks()
        self.assertTrue(declared, "pipeline 里没扫到 resource_stats 节点")
        self.assertEqual(set(declared), set(rs.TASK_DIRECTIONS))
        for task, nodes in declared.items():
            phases = sorted({phase for _, _, phase in nodes})
            self.assertEqual(phases, ["after", "before"], "%s 的节点 phases=%s" % (task, phases))


# ---------- 3. 量级边界 ----------

class MagnitudeTests(unittest.TestCase):
    def test_magnitude_boundary_is_inclusive(self):
        # 用方向允许增加的任务验边界：正好 50%（1000→2000）放行，超一分钱（1001）拒收
        self.assertIsNone(rs.guard_delta("InfraShift", "coin", 1000, 2000, 1000))
        self.assertEqual(rs.guard_delta("InfraShift", "coin", 1000, 2001, 1001), "magnitude")

    def test_ap_uses_one_bar_limit_not_ratio(self):
        # 体力满管扫荡（240→0）是正常，不走比例
        self.assertIsNone(rs.guard_delta("DailyRewards", "ap", 240, 0, -240, ap_limit=240))
        # 超过一管体力才拒收
        self.assertEqual(rs.guard_delta("DailyRewards", "ap", 240, 540, 300, ap_limit=240),
                         "magnitude")

    def test_ap_current_over_max_marked_failed(self):
        """OCR 把相邻数字拼进体力（1240/240）时按识别失败处理，不写进账本。

        P-136 把「图标未命中 → fixed_roi 兜底」降级为证据（不再产成功读数），
        所以本用例改走图标锚定路径：OCR ROI = 图标框 + 各资源 ocr_offset。
        """
        icon_box = (468, 28, 52, 52)
        fake_text = {}
        for key, spec in rs.RESOURCES.items():
            dx, dy, ow, oh = spec["ocr_offset"]
            fake_text[(icon_box[0] + dx, icon_box[1] + dy, ow, oh)] = {
                "ap": "1240/240", "coin": "304957", "gem": "8316"}[key]
        old_icon, old_ocr = rs._match_icon, rs._ocr_number
        try:
            rs._match_icon = lambda context, image, template: icon_box
            rs._ocr_number = lambda context, image, roi: (fake_text.get(tuple(roi)), 0.99, None)
            readings = rs.read_frame(_fake_context(), "frame")
        finally:
            rs._match_icon, rs._ocr_number = old_icon, old_ocr
        self.assertFalse(readings["ap"].success)
        self.assertIsNone(readings["ap"].value)
        self.assertTrue(readings["coin"].success)
        self.assertTrue(readings["gem"].success)


# ---------- 4. 双帧读数一致性 ----------

class TwoFrameTests(unittest.TestCase):
    def test_two_frames_agree_trusted(self):
        frames = {"frame1": _full(1000, 500, 200), "frame2": _full(1000, 500, 200)}
        images = iter(["frame1", "frame2"])
        readings = rs.read_resources(
            _fake_context(),
            read_once=lambda context, image: frames[image],
            grab=lambda context: next(images),
        )
        self.assertTrue(readings["coin"].success)
        self.assertEqual(readings["coin"].value, 1000)
        self.assertFalse(readings["coin"].unstable)

    def test_two_frames_disagree_unstable(self):
        frames = {"frame1": _full(304957, 8316, 200), "frame2": _full(2304957, 8316, 200)}
        images = iter(["frame1", "frame2"])
        with self.assertLogs(LOGGER, level="WARNING"):
            readings = rs.read_resources(
                _fake_context(),
                read_once=lambda context, image: frames[image],
                grab=lambda context: next(images),
            )
        coin = readings["coin"]
        self.assertFalse(coin.success)
        self.assertIsNone(coin.value)
        self.assertTrue(coin.unstable)
        self.assertEqual(coin.raw, "304957")
        self.assertEqual(coin.alt_raw, "2304957")
        self.assertEqual(coin.alt_value, 2304957)
        # 一致的两项仍然采信
        self.assertTrue(readings["gem"].success)
        self.assertEqual(readings["gem"].value, 8316)

    def test_second_frame_error_falls_back_to_single_frame(self):
        """第二帧抓帧失败退回单帧（不改旧行为），但守卫照旧生效。"""
        calls = {"n": 0}
        frames = {"frame1": _full(1000, 500, 200)}

        def grab(context):
            calls["n"] += 1
            if calls["n"] > 1:
                raise RuntimeError("screencap failed")
            return "frame1"

        with self.assertLogs(LOGGER, level="WARNING"):
            readings = rs.read_resources(
                _fake_context(),
                read_once=lambda context, image: frames[image],
                grab=grab,
            )
        self.assertTrue(readings["coin"].success)
        self.assertEqual(readings["coin"].value, 1000)

    def test_two_frames_same_wrong_value_still_guarded(self):
        """两次读成同一个错值也能挡住：双帧不是唯一防线，量级守卫兜底。

        这里用方向允许增加的 InfraShift，让 issue 只能是量级（+2000000 = 余额 87%）。
        """
        frames = {"frame1": _full(2304957, 8316, 200), "frame2": _full(2304957, 8316, 200)}
        images = iter(["frame1", "frame2"])
        readings = rs.read_resources(
            _fake_context(),
            read_once=lambda context, image: frames[image],
            grab=lambda context: next(images),
        )
        _, rec_after = _record_pair("InfraShift", "guard_same_wrong",
                                    _full(304957, 8316, 200), readings)
        self.assertEqual(rec_after["rejected"]["coin"]["reason"], "magnitude")
        self.assertEqual(rec_after["rejected"]["coin"]["delta"], 2000000)


# ---------- 5. Action 集成：记录与证据帧 ----------

class ActionIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._old_read = rs.read_resources
        self._old_frame = rs._save_evidence_frame
        self._old_images = rs._LAST_READ_IMAGES
        self.labels = []
        with rs._SESSION_LOCK:
            rs._SESSION.clear()
            rs._SESSION_FRAMES.clear()

    def tearDown(self):
        rs.read_resources = self._old_read
        rs._save_evidence_frame = self._old_frame
        rs._LAST_READ_IMAGES = self._old_images
        with rs._SESSION_LOCK:
            rs._SESSION.clear()
            rs._SESSION_FRAMES.clear()

    def _fake_frame(self, context, label, image=None):
        self.labels.append((label, image))
        return Path("logs/mask_fail/%s.png" % label)

    def test_action_writes_rejected_and_evidence_frames(self):
        account = "guard_action_reject"
        rs._save_evidence_frame = self._fake_frame
        frames = iter([_full(304957, 8316, 200), _full(2304957, 8316, 200)])
        rs.read_resources = lambda context, image: next(frames)
        ok_before = rs.ResourceStatsAction().run(
            _fake_context("before-img"), _argv("ShopPurchase", "before", account))
        with self.assertLogs(LOGGER, level="WARNING"):
            ok_after = rs.ResourceStatsAction().run(
                _fake_context("after-img"), _argv("ShopPurchase", "after", account))
        rec = _last_line(account)
        self.assertTrue(ok_before)
        self.assertTrue(ok_after)
        self.assertIsNone(rec["delta"]["coin"])
        self.assertEqual(rec["rejected"]["coin"]["reason"], "direction")
        frames_rec = rec["evidence_frames"]["coin"]
        self.assertIn("before", frames_rec)
        self.assertIn("after", frames_rec)
        saved = {(label, image) for label, image in self.labels}
        self.assertIn(("资源统计_拒收_金币_%s_before" % rec["run_id"], "before-img"), saved)
        self.assertIn(("资源统计_拒收_金币_%s_after" % rec["run_id"], "after-img"), saved)
        self.assertNotIn("stats_missing", rec)

    def test_action_marks_unstable_reading(self):
        account = "guard_action_unstable"
        rs._save_evidence_frame = self._fake_frame
        stable_before = _full(1000, 500, 200)
        unstable_after = _full(1200, 500, 200)
        unstable_after["gem"] = rs.ResourceReading(
            resource="gem", label="粲晶", value=None, raw="8316", confidence=0.99,
            success=False, unstable=True, alt_raw="83", alt_value=83)
        frames = iter([stable_before, unstable_after])
        rs.read_resources = lambda context, image: next(frames)
        rs._LAST_READ_IMAGES = ("first-img", "second-img")
        ok_before = rs.ResourceStatsAction().run(
            _fake_context("before-img"), _argv("DailyRewards", "before", account))
        with self.assertLogs(LOGGER, level="WARNING") as logs:
            ok_after = rs.ResourceStatsAction().run(
                _fake_context("after-img"), _argv("DailyRewards", "after", account))
        rec = _last_line(account)
        self.assertTrue(ok_before)
        self.assertTrue(ok_after)
        self.assertIsNone(rec["delta"]["gem"])
        self.assertTrue(rec["resources"]["gem"].get("unstable"))
        self.assertIn("first", rec["unstable_frames"])
        self.assertIn("second", rec["unstable_frames"])
        self.assertIn("两次不一致", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ---------- 7. P-214 预期支出放行 ----------

class ExpectedSpendTests(unittest.TestCase):
    """P-214：限时贸易连买多件造成的合法大额扣款，按「预期支出」放行，其余仍按比例守卫。"""

    def setUp(self):
        rs.set_expected_spend("ShopPurchase", 0)

    def tearDown(self):
        rs.set_expected_spend("ShopPurchase", 0)

    def test_registry_set_get_pop(self):
        self.assertIsNone(rs.get_expected_spend("ShopPurchase"))
        rs.set_expected_spend("ShopPurchase", 228000)
        self.assertEqual(rs.get_expected_spend("ShopPurchase"), 228000)
        rs.pop_expected_spend("ShopPurchase")
        self.assertIsNone(rs.get_expected_spend("ShopPurchase"))

    def test_zero_or_invalid_clears(self):
        rs.set_expected_spend("ShopPurchase", 228000)
        rs.set_expected_spend("ShopPurchase", 0)
        self.assertIsNone(rs.get_expected_spend("ShopPurchase"))
        rs.set_expected_spend("ShopPurchase", 228000)
        rs.set_expected_spend("ShopPurchase", None)
        self.assertIsNone(rs.get_expected_spend("ShopPurchase"))
        rs.set_expected_spend("ShopPurchase", "abc")
        self.assertIsNone(rs.get_expected_spend("ShopPurchase"))

    def test_live_case_without_registration_still_rejected(self):
        """12:02 真机读数（420957→192957，54%）在没登记预期支出时仍须拒收。"""
        delta, rejected = rs.evaluate_deltas(
            "ShopPurchase", {"coin": {"value": 420957}, "gem": {"value": 8316}},
            {"coin": _coin(192957), "gem": _gem(8316)},
        )
        self.assertIsNone(delta["coin"])
        self.assertEqual(rejected["coin"]["reason"], "magnitude")

    def test_live_case_with_registration_allowed(self):
        rs.set_expected_spend("ShopPurchase", 228000)
        delta, rejected = rs.evaluate_deltas(
            "ShopPurchase", {"coin": {"value": 420957}, "gem": {"value": 8316}},
            {"coin": _coin(192957), "gem": _gem(8316)},
        )
        self.assertEqual(delta["coin"], -228000)
        self.assertNotIn("coin", rejected)

    def test_upper_bound_with_margin(self):
        rs.set_expected_spend("ShopPurchase", 200000)
        # 上限 = 200000 * 1.05 + 1000 = 211000，边界含等号
        self.assertIsNone(rs.guard_delta("ShopPurchase", "coin", 400000, 189000, -211000,
                                         expected_spend=200000))
        self.assertEqual(
            rs.guard_delta("ShopPurchase", "coin", 400000, 188999, -211001,
                           expected_spend=200000),
            "magnitude",
        )

    def test_spend_less_than_expected_allowed(self):
        """「购买所有本商品」中途停手，实扣少于预期也要放行。"""
        self.assertIsNone(rs.guard_delta("ShopPurchase", "coin", 420957, 312957, -108000,
                                         expected_spend=228000))

    def test_increase_still_direction_rejected(self):
        rs.set_expected_spend("ShopPurchase", 228000)
        self.assertEqual(
            rs.guard_delta("ShopPurchase", "coin", 379957, 2304957, 1925000,
                           expected_spend=228000),
            "direction",
        )

    def test_gem_not_covered(self):
        """预期支出只登记金币；粲晶大额异常仍按比例拒收。"""
        rs.set_expected_spend("ShopPurchase", 228000)
        self.assertEqual(
            rs.guard_delta("ShopPurchase", "gem", 8316, 83, -8233,
                           expected_spend=228000),
            "magnitude",
        )

    def test_expectation_is_per_task(self):
        rs.set_expected_spend("ShopPurchase", 228000)
        self.assertEqual(
            rs.guard_delta("ChipCraft", "coin", 420957, 192957, -228000),
            "magnitude",
        )
