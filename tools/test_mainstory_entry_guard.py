"""P-129 契约测试：主线刷取入口位遮挡判定 + 任务私有「出击→主线剧情→虚拟场域」备用链。

背景（2026-11-20 起）：主界面右下「虚拟场域」入口位 [1060,445,220,90] 被右侧竖排活动
横幅「香川大典」压住，OCR 只读到「香大典」，主线刷取进图第一步必然 3 次识别失败后 abort。
修法（本文件把两半都钉住，防止回退）：

A. Pipeline（assets/resource/pipeline/base/主线刷取.json）
   - 三个入口点击节点的 expected 删掉两字「场域」这种过松模式（W7），保留截断变体；
   - 入口识别第 2/3 次失败后插入 主线刷取_入口遮挡检测，命中才转确定性导航；
   - 备用链 8 个任务私有节点，任一步认不到都由 主线刷取_转出击_失败 明确失败收尾。
B. Agent（agent/mainstory_pipeline.py）
   - 纯函数 entry_slot_state 只判「这个 ROI 里有没有一块够大的、但不是入口名的文字」，
     不看横幅文案（横幅会轮换）；小角标、低分一律不算遮挡。

跑法（entry_slot_state 依赖 maa 包，必须用带 maa 的 venv python）：

    cd D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework
    # PowerShell
    & D:/Trae-CN/MAA/sandbox/venv/Scripts/python.exe -m unittest tools.test_mainstory_entry_guard -v
    # bash
    D:/Trae-CN/MAA/sandbox/venv/Scripts/python.exe -m unittest tools.test_mainstory_entry_guard -v

Pipeline 部分不依赖 maa；entry_slot_state 部分在缺 maa 时 skip 并说明原因，不会假绿。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "主线刷取.json"

ENTRY_CLICK_NODES = [
    "主线刷取_点击虚拟场域_第一次",
    "主线刷取_点击虚拟场域_第二次",
    "主线刷取_点击虚拟场域_第三次",
]

ENTRY_SLOT_ROI = [1060, 445, 220, 90]

OCCLUSION_CHECK = "主线刷取_入口遮挡检测"
FALLBACK_FAIL = "主线刷取_转出击_失败"
FALLBACK_CLICKS = [
    "主线刷取_转出击_点出击",
    "主线刷取_转出击_点主线章节",
    "主线刷取_转出击_点虚拟场域",
]
FALLBACK_CHAIN = [
    OCCLUSION_CHECK,
    "主线刷取_转出击_确认主界面",
    "主线刷取_转出击_点出击",
    "主线刷取_转出击_出击菜单已到",
    "主线刷取_转出击_点主线章节",
    "主线刷取_转出击_章节页已到",
    "主线刷取_转出击_点虚拟场域",
    FALLBACK_FAIL,
]


def _pipeline():
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def _load_entry_slot_state():
    """import 纯函数；返回 (func, error)。"""
    agent_dir = str(ROOT / "agent")
    if agent_dir not in sys.path:
        sys.path.insert(0, agent_dir)
    try:
        import mainstory_pipeline  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return None, exc
    return mainstory_pipeline.entry_slot_state, None


entry_slot_state, ENTRY_SLOT_IMPORT_ERROR = _load_entry_slot_state()


class MainStoryEntryClickTests(unittest.TestCase):
    """入口点击节点：expected 不许留两字「场域」这种过松模式。"""

    def test_expected_keeps_full_name_and_has_no_bare_two_char_alias(self):
        data = _pipeline()
        for name in ENTRY_CLICK_NODES:
            with self.subTest(node=name):
                expected = data[name]["expected"]
                self.assertIsInstance(expected, list, f"{name} 的 expected 应是变体列表")
                self.assertIn("虚拟场域", expected, f"{name} 丢了完整入口名")
                # 两字「场域」能命中横幅里的「场域」字样，等于把遮挡当成入口，W7 要求删掉。
                # 必须按「列表元素」判等，不能按子串：正确的截断变体「拟场域」本身就含「场域」。
                self.assertNotIn("场域", expected, f"{name} 又出现了两字「场域」模式")
                self.assertEqual(data[name]["roi"], ENTRY_SLOT_ROI, f"{name} 的 ROI 被改动")


class MainStoryOcclusionRoutingTests(unittest.TestCase):
    """入口识别第 2/3 次失败后的分流顺序：先点、再判遮挡、最后才等待/失败。"""

    def test_second_and_third_recognition_route_into_occlusion_check(self):
        data = _pipeline()
        self.assertEqual(
            data["主线刷取_入口识别_第二次"]["next"],
            ["主线刷取_点击虚拟场域_第二次", OCCLUSION_CHECK, "主线刷取_入口等待_第三次"],
        )
        self.assertEqual(
            data["主线刷取_入口识别_第三次"]["next"],
            ["主线刷取_点击虚拟场域_第三次", OCCLUSION_CHECK, "主线刷取_未找到入口_失败"],
        )


class MainStoryFallbackChainTests(unittest.TestCase):
    """备用链：8 个任务私有节点齐全、单向确定性串联、失败必须显式收尾。"""

    def test_all_eight_nodes_exist(self):
        data = _pipeline()
        missing = [n for n in FALLBACK_CHAIN if n not in data]
        self.assertEqual(missing, [], f"备用链缺节点：{missing}")

    def test_occlusion_check_is_custom_recognition_on_entry_occluded(self):
        node = _pipeline()[OCCLUSION_CHECK]
        self.assertEqual(node["recognition"], "Custom")
        self.assertEqual(node["custom_recognition"], "mainstory_state")
        self.assertEqual(node["custom_recognition_param"], {"expected": "entry:occluded"})
        self.assertEqual(node["action"], "DoNothing", "遮挡检测只做判断，不许在这里点")

    def test_chain_is_single_line_and_ends_on_main_map_judges(self):
        data = _pipeline()
        for cur, nxt in zip(FALLBACK_CHAIN[:-2], FALLBACK_CHAIN[1:-1]):
            with self.subTest(node=cur):
                self.assertEqual(data[cur].get("next"), [nxt], f"{cur} 不是确定性单线后继")
        map_judges = data["主线刷取_转出击_点虚拟场域"]["next"]
        self.assertIn("主线刷取_主线页已到", map_judges, "点完虚拟场域必须回到主线地图页四判据")

    def test_every_click_step_points_at_the_explicit_failure(self):
        data = _pipeline()
        clicks = [n for n in FALLBACK_CHAIN if data[n].get("action") == "Click"]
        self.assertEqual(sorted(clicks), sorted(FALLBACK_CLICKS), "备用链的点击步骤被增删")
        for name in clicks:
            with self.subTest(node=name):
                self.assertEqual(data[name].get("on_error"), [FALLBACK_FAIL], f"{name} 点空/点错要明确失败")

    def test_every_intermediate_judge_also_fails_explicitly(self):
        data = _pipeline()
        for name in FALLBACK_CHAIN[1:-1]:
            with self.subTest(node=name):
                if data[name].get("action") == "Click":
                    continue
                self.assertEqual(data[name].get("on_error"), [FALLBACK_FAIL], f"{name} 认不到要明确失败")

    def test_failure_node_has_no_next_and_names_the_occlusion(self):
        fail = _pipeline()[FALLBACK_FAIL]
        self.assertIn(fail.get("next"), (None, []), "失败节点后面不许再挂兜底")
        self.assertEqual(fail["recognition"], "DirectHit")
        self.assertEqual(fail["action"], "Custom")
        self.assertEqual(fail["custom_action"], "mainstory")
        param = fail["custom_action_param"]
        self.assertEqual(param["operation"], "abort")
        self.assertIn("其它内容占据", param["reason"], "失败原因要点明入口位被其它内容占据")
        self.assertIn("非入口文字", param["reason"], "失败原因要写清遮挡判据")


NEW_DETECTION_NODES = [
    "主线刷取_转出击_确认主界面",
    "主线刷取_转出击_点出击",
    "主线刷取_转出击_出击菜单已到",
    "主线刷取_转出击_点主线章节",
    "主线刷取_转出击_章节页已到",
    "主线刷取_转出击_点虚拟场域",
]
UNFOUND_FAIL = "主线刷取_未找到入口_失败"


class MainStoryNodeTimingTests(unittest.TestCase):
    """§5 交付一致性：新增识别节点必须补齐 pre_wait_freezes 与 timeout。"""

    def test_new_nodes_have_freeze_and_timeout(self):
        data = _pipeline()
        for name in NEW_DETECTION_NODES:
            with self.subTest(node=name):
                self.assertEqual(
                    data[name].get("pre_wait_freezes"),
                    {"time": 400, "threshold": 0.95},
                    f"{name} 缺 pre_wait_freezes 或数值不对",
                )
                self.assertEqual(data[name].get("timeout"), 15000, f"{name} 的 timeout 应是 15000")
        occlusion = data[OCCLUSION_CHECK]
        self.assertNotIn("pre_wait_freezes", occlusion, "遮挡检测自己截帧做 ROI OCR，不需要 pre_wait_freezes")
        self.assertEqual(occlusion.get("timeout"), 8000, "遮挡检测的 timeout 应是 8000")


class MainStoryFailureReasonTests(unittest.TestCase):
    """失败文案：入口失败要写清 state=entry/empty；备用链失败不许把锅甩回活动横幅。"""

    def test_failure_reasons_describe_state_not_banner(self):
        data = _pipeline()
        unfound = data[UNFOUND_FAIL]["custom_action_param"]["reason"]
        self.assertIn("entry/empty", unfound, "未找到入口的失败原因要写清入口位判定状态")
        fallback = data[FALLBACK_FAIL]["custom_action_param"]["reason"]
        self.assertNotIn("活动横幅", fallback, "遮挡判定只看 ROI 文字大小，失败归因不能回潮到活动横幅")
        self.assertIn("其它内容占据", fallback, "失败原因要点明入口位被其它内容占据")


class EntrySlotStateTests(unittest.TestCase):
    """纯函数：只看「有没有一块够大的非入口文字」，不看横幅文案。"""

    def setUp(self):
        if entry_slot_state is None:
            self.skipTest(
                f"import agent/mainstory_pipeline 失败（需要带 maa 的 venv python）：{ENTRY_SLOT_IMPORT_ERROR!r}"
            )

    def _state(self, items, roi=None):
        result = entry_slot_state(items, roi)
        self.assertIsInstance(result, tuple, "entry_slot_state 必须返回 (state, texts)")
        state, texts = result
        self.assertIn(state, ("entry", "banner", "empty"))
        return state, texts

    def test_banner_wins_when_big_non_entry_text_sits_in_slot(self):
        # 2026-11-20 实机帧：右侧竖排横幅「香川大典」的「香大典」，box 全落在入口位内
        state, texts = self._state([("香大典", (1080, 451, 174, 71), 0.958)])
        self.assertEqual(state, "banner")
        self.assertEqual(texts, ["香大典"])

    def test_entry_still_recognised_as_entry(self):
        state, texts = self._state([("虚拟场域", (1080, 470, 90, 25), 0.97)])
        self.assertEqual(state, "entry")
        self.assertEqual(texts, ["虚拟场域"])

    def test_truncated_alias_is_still_entry(self):
        # 「拟场域」是入口名被截断，不是遮挡：仍然算入口还在
        state, _texts = self._state([("拟场域", (1080, 470, 70, 25), 0.93)])
        self.assertEqual(state, "entry")

    def test_nothing_read_is_empty(self):
        state, texts = self._state([])
        self.assertEqual(state, "empty")
        self.assertEqual(texts, [])

    def test_small_badge_is_not_occlusion(self):
        # 30x15=450 px²，小于 ENTRY_SLOT_MIN_AREA：小角标不能触发备用链
        state, _texts = self._state([("角标", (1080, 451, 30, 15), 0.9)])
        self.assertEqual(state, "empty")

    def test_low_score_is_not_occlusion(self):
        # 0.42 < ENTRY_SLOT_MIN_SCORE：低分噪声不能触发备用链
        state, _texts = self._state([("香大典", (1080, 451, 174, 71), 0.42)])
        self.assertEqual(state, "empty")

    def test_text_outside_slot_is_ignored(self):
        # 全屏 OCR 常带上别的 UI；只有落在入口位里的才算
        state, _texts = self._state([("每日探索", (100, 100, 200, 60), 0.95)])
        self.assertEqual(state, "empty")


if __name__ == "__main__":
    unittest.main()
