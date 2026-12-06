# -*- coding: utf-8 -*-
"""P-231 回归：星贸凭证 / DISCOUNT PACK 促销弹窗（首页促销礼包）遮罩。

现场：2026-11-28 00:30:32，「首页_出击」被该弹窗后的灰暗底栏拖到
reco_timeout(20040ms) ⇒ 任务直接失败（遮罩闸门从未被调用）。

覆盖四层，任何一层单独改坏都能红：
1. 账本层 agent/ui_common.py：MASK_SPECS["promo_xingmao"] 的双锚点取值、
   MASK_ANY_ORDER 位置（必须早于 announcement/promo，否则成死代码）、无购买/绝对点；
2. 管线层 assets/resource/pipeline/base/通用.json：新遮罩子节点挂进闸门 next 且排在
   公告/促销礼包之前、动作只关 X、失败走 留帧→报错、首页_出击 的 on_error 恢复链、
   无悬空引用、闸门仍是识别型（DirectHit 会 P-080 无限重入）；
3. 适配层 agent/ui_mask.py：真帧离线回灌，combo 必须同时要「标题 OCR + X 模板」，
   点击点必须落在右上 X(1112,144)，绝不是「点击购买」(774,579,108,33)；
4. 负样本层：干净首页不命中；标题被物品浮卡盖住时 combo 不命中（且旧模板仍能兜底）。

真帧已入库 tools/fixtures/mask/（1280x720），缺帧或 maa 不可用时 skip 并打印原因，
绝不静默通过。
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "agent"
TOOLS_DIR = ROOT / "tools"
GENERIC_PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "通用.json"
ARENA_PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "角斗场.json"
FIXTURE_DIR = ROOT / "tools" / "fixtures" / "mask"

# 入库真帧（1280x720）。来源见 .tmp/p231/evidence.md 与本文件末尾注释。
FRAME_POPUP = FIXTURE_DIR / "promo_xingmao_popup.png"
FRAME_TITLE_COVERED = FIXTURE_DIR / "promo_xingmao_title_covered.png"
FRAME_HOME = FIXTURE_DIR / "home_clean.png"

# 双锚点取值（与 ui_common.MASK_SPECS["promo_xingmao"] 必须一致）
TITLE_ROI = [430, 100, 440, 180]          # 只圈弹窗两行标题，避开右上入口标签 x1068 / 左下商店卡 x320
X_ROI = [900, 55, 362, 200]               # 与公告/周年/促销礼包同一块右上区域
TITLE_WORDS = ["星贸凭证", "DISCOUNTPACK"]
TITLE_MIN_SCORE = 0.90                    # 实测 0.9996 / 0.9917
TPL_MIN_SCORE = 0.95                      # 实测 0.999988
TPL_THRESHOLD = 0.80                      # ui_mask.TEMPLATE_THRESHOLD，旧模板在干净首页远低于它
X_CENTER = (1112, 144)                    # ClosePromo box [1094,126,36,36] 的中心
X_BOX = (1094, 126, 36, 36)
BUY_BOX = (774, 579, 108, 33)             # 「点击购买」，本单绝对不能点

GATE_NODE = "通用-遮罩处理"
PROMO_NODE = "通用-遮罩_促销礼包"
PROMO_XM_NODE = "通用-遮罩_促销礼包_星贸"
ANNOUNCE_NODE = "通用-遮罩_公告"
NO_MASK_NODE = "通用-遮罩_无遮罩"
FAIL_NODE = "通用-遮罩_留帧"
ABORT_NODE = "通用-遮罩_报错"
ATTACK_NODE = "首页_出击"
RECOVER_NODE = "通用-遮罩恢复_首页出击"
PIPELINE_PRESET = "promo_xingmao"

_SEQ = itertools.count(1)


# ---------------------------------------------------------------------------
# 复用既有测试的 stub-maa 装载器与离线 OCR 装载器（同一份，不抄第二遍）
# ---------------------------------------------------------------------------

def _load_support():
    # 离线识别要 Framework 模式的 DLL 目录：优先本仓 dist/B（随包发布、与 dist/B/python 的
    # maa 包同源），其次 sandbox，最后 install。既有测试的 setdefault 会尊重这里已设的值。
    for candidate in (
        ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native",
        Path("D:/Trae-CN/MAA/sandbox/venv/Lib/site-packages/maa/bin"),
        ROOT / "install" / "runtimes" / "win-x64" / "native",
    ):
        if candidate.is_dir() and any(candidate.glob("MaaTasker*")):
            os.environ.setdefault("MAAFW_BINARY_PATH", str(candidate))
            break
    spec = importlib.util.spec_from_file_location(
        "_p231_support", TOOLS_DIR / "test_exit_confirm_mask.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["_p231_support"] = module
    spec.loader.exec_module(module)
    return module


_SUPPORT = _load_support()
_LoadUI = _SUPPORT._load_ui_mask
_LoadOCR = _SUPPORT._load_ocr
_FakeController = _SUPPORT._FakeController
tearDownModule = _SUPPORT.tearDownModule


class _TplBest:
    def __init__(self, score, box):
        self.score = float(score)
        self.box = tuple(box)


class _TplResult:
    def __init__(self, best):
        self.best_result = best
        self.all_results = [best] if best is not None else []


class _OcrItem:
    """OCR 条目：必须带 score —— ui_mask._ocr_first_match 用 item.score 判阈值，
    缺这个属性时分数恒为 0.0，双锚点的标题分支永远放行不了（P-231 首次红/绿证即此坑）。"""

    def __init__(self, text, box, score=1.0):
        self.text = text
        self.box = box
        self.score = float(score)


class _OcrResult:
    def __init__(self, items):
        self.best_result = items[0] if items else None
        self.all_results = items


def _tpl_probe(ocr, tasker, controller, image, template, roi, threshold):
    """真 MaaFW 模板匹配；P-154 安全（每帧唯一节点名 + timeout:0 + 串结果校验）。

    返回 (score, box)；未命中 (0.0, None)。threshold 用调用方下发的那个（与 ui_mask._template 同权）。
    """
    name = "MaskTplProbe_%d" % next(_SEQ)
    controller.set_image(image)
    job = tasker.post_task(
        name,
        {
            name: {
                "recognition": "TemplateMatch",
                "template": [str(template)],
                "roi": [int(v) for v in roi],
                "threshold": float(threshold),
                "action": "DoNothing",
                "timeout": 0,
            }
        },
    )
    job.wait()
    try:
        node = tasker.get_latest_node(name)
    except Exception:  # noqa: BLE001 - 本帧无记录
        return 0.0, None
    if node is None:
        return 0.0, None
    if ocr._foreign_node_reason(node, name, job.get()):
        return 0.0, None
    best = getattr(getattr(node, "recognition", None), "best_result", None)
    if best is None:
        return 0.0, None
    box = getattr(best, "box", None)
    if box is None:
        return 0.0, None
    return float(getattr(best, "score", 0.0) or 0.0), tuple(int(v) for v in box[:4])


class _ComboContext:
    """ui_mask 眼里的 Context：OCR 与模板匹配都走真 MaaFW 离线识别。

    ui_mask 只按 pipeline_override 里的 recognition 类型区分两种模态，这里照做，
    保证测的是 agent/ui_mask.py 的真实分支，而不是测试里另写一份判据。
    """

    def __init__(self, ocr, tasker, ocr_controller, fake_controller):
        self._ocr = ocr
        self._tasker = tasker
        self._ocr_controller = ocr_controller
        self.controller = fake_controller

        class _Tasker:
            def __init__(self, controller):
                self.controller = controller

        self.tasker = _Tasker(fake_controller)

    def run_recognition(self, node, image, pipeline_override=None):
        override = (pipeline_override or {}).get(node, {}) or {}
        roi = override.get("roi") or [0, 0, 1280, 720]
        kind = str(override.get("recognition") or "")
        if kind == "TemplateMatch":
            template = override.get("template")
            if isinstance(template, (list, tuple)):
                template = template[0] if template else None
            threshold = float(override.get("threshold") or TPL_THRESHOLD)
            score, box = _tpl_probe(
                self._ocr, self._tasker, self._ocr_controller, image, template, roi, threshold
            )
            if box is None or score < threshold:
                return _TplResult(None)
            return _TplResult(_TplBest(score, box))
        self._ocr_controller.set_image(image)
        rows = self._ocr.probe(self._tasker, image, roi)
        return _OcrResult([
            _OcrItem(row["text"], tuple(row["box"]), row.get("score", 1.0)) for row in rows
        ])


class _Harness(_SUPPORT._Harness):
    def __init__(self):
        super().__init__()
        tmp = ROOT / ".tmp" / "p231_test"
        tmp.mkdir(parents=True, exist_ok=True)
        self.ui_mask.EVENT_PATH = tmp / "ui_mask_events.jsonl"
        self.ui_mask.MASK_FAIL_DIR = tmp / "mask_fail"

    def context(self):
        return _ComboContext(self.ocr, self._tasker, self._ocr_controller, self.controller)


_HARNESS = None


def _harness():
    global _HARNESS
    if _HARNESS is None:
        _HARNESS = _Harness()
    return _HARNESS


def _pipeline():
    return json.loads(GENERIC_PIPELINE.read_text(encoding="utf-8"))


def _center(box):
    x, y, w, h = (int(v) for v in box[:4])
    return x + w // 2, y + h // 2


def _inside(box, point):
    x, y, w, h = (int(v) for v in box[:4])
    return x <= point[0] <= x + w and y <= point[1] <= y + h


# ---------------------------------------------------------------------------
# 1. 账本层
# ---------------------------------------------------------------------------

class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.ui_common = _SUPPORT._ui_common()
        self.spec = self.ui_common.MASK_SPECS.get(PIPELINE_PRESET)

    def test_spec_registered(self):
        self.assertIsNotNone(self.spec, "ui_common.MASK_SPECS 缺少 %s" % PIPELINE_PRESET)

    def test_spec_is_combo_with_double_anchor(self):
        spec = self.spec
        self.assertEqual(spec.get("kind"), "combo", "必须是双锚点 combo，不能退回单模板/单 OCR")
        anchor = spec.get("anchor") or {}
        self.assertEqual(list(anchor.get("roi") or []), TITLE_ROI)
        self.assertEqual(list(anchor.get("expected") or []), TITLE_WORDS)
        self.assertGreaterEqual(float(anchor.get("threshold") or 0), TITLE_MIN_SCORE)
        self.assertEqual(list(spec.get("roi") or []), X_ROI)
        self.assertEqual(spec.get("template"), "StartUp/ClosePromo.png")

    def test_spec_cannot_click_purchase(self):
        spec = self.spec
        self.assertIsNone(spec.get("target"), "禁止写死绝对点击点（会飘到「点击购买」上）")
        self.assertIsNone(spec.get("confirm"), "禁止用 OCR 文本当点击目标")
        self.assertEqual(int(spec.get("retries") or 0), 0, "不许盲点第二次")
        text = json.dumps(spec, ensure_ascii=False)
        for word in ("购买", "充值", "立即购买", "点击购买"):
            self.assertNotIn(word, text)

    def test_spec_verify_title_disappears(self):
        spec = self.spec
        self.assertEqual(list(spec.get("verify_absent") or []), TITLE_WORDS)
        self.assertEqual(list(spec.get("verify_roi") or []), TITLE_ROI)

    def test_any_order_place(self):
        order = list(self.ui_common.MASK_ANY_ORDER)
        self.assertIn(PIPELINE_PRESET, order)
        self.assertLess(order.index(PIPELINE_PRESET), order.index("promo"),
                        "必须早于旧 promo，否则旧模板先命中、新节点成死代码")
        self.assertLess(order.index(PIPELINE_PRESET), order.index("announcement"),
                        "公告模板在本帧 0.8933 也会命中同一颗 X，新节点必须排在它前面")
        self.assertLess(order.index("exit_confirm"), order.index(PIPELINE_PRESET))

    def test_home_guard_blocks_on_it(self):
        blockers = list(self.ui_common.HOME_GUARD["blocker_presets"])
        self.assertIn(PIPELINE_PRESET, blockers)


# ---------------------------------------------------------------------------
# 2. 管线层
# ---------------------------------------------------------------------------

class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.pipe = _pipeline()

    def test_new_node_exists(self):
        self.assertIn(PROMO_XM_NODE, self.pipe)

    def test_gate_next_order(self):
        gate = self.pipe[GATE_NODE]
        nxt = list(gate.get("next") or [])
        self.assertIn("[JumpBack]" + PROMO_XM_NODE, nxt)
        self.assertLess(nxt.index("[JumpBack]" + PROMO_XM_NODE), nxt.index("[JumpBack]" + ANNOUNCE_NODE))
        self.assertLess(nxt.index("[JumpBack]" + PROMO_XM_NODE), nxt.index("[JumpBack]" + PROMO_NODE))
        self.assertEqual(nxt[-1], NO_MASK_NODE, "恒命中出口必须留到最后")

    def test_gate_still_recognition_not_directhit(self):
        gate = self.pipe[GATE_NODE]
        rec = gate.get("recognition") or {}
        self.assertEqual(rec.get("type"), "Custom", "闸门必须是识别型，DirectHit 会在回跳重扫时 P-080 无限重入")
        self.assertEqual(rec.get("param", {}).get("custom_recognition"), "ui_mask_probe")
        self.assertEqual(rec.get("param", {}).get("custom_recognition_param", {}).get("preset"), "any")
        self.assertGreaterEqual(int(gate.get("max_hit") or 0), 1)

    def test_new_node_uses_preset_and_only_closes(self):
        node = self.pipe[PROMO_XM_NODE]
        rec = node.get("recognition") or {}
        self.assertEqual(rec.get("type"), "Custom")
        self.assertEqual(rec.get("param", {}).get("custom_recognition_param", {}).get("preset"),
                         PIPELINE_PRESET)
        act = node.get("action") or {}
        self.assertEqual(act.get("type"), "Custom")
        self.assertEqual(act.get("param", {}).get("custom_action"), "ui_mask_close")
        self.assertEqual(act.get("param", {}).get("custom_action_param", {}).get("preset"),
                         PIPELINE_PRESET)
        self.assertNotIn("next", node, "子节点自身无 next（照 docs/tutorial.md「复用节点自身没有 next」）")
        # 只扫可执行载荷：next_doc 是给人看的说明（会写「绝不点点击购买」），
        # 断言的目标是「动作/识别里没有购买按钮、没有绝对 target」。
        payload = json.dumps(
            {"recognition": rec, "action": act, "on_error": node.get("on_error"), "next": node.get("next")},
            ensure_ascii=False,
        )
        for word in ("购买", "target"):
            self.assertNotIn(word, payload)

    def test_new_node_fail_closed_chain(self):
        node = self.pipe[PROMO_XM_NODE]
        self.assertEqual(list(node.get("on_error") or []), [FAIL_NODE])
        fail = self.pipe[FAIL_NODE]
        self.assertEqual(fail.get("recognition"), "DirectHit")
        self.assertEqual(list(fail.get("next") or []), [ABORT_NODE])
        abort = self.pipe[ABORT_NODE]
        act = (abort.get("action") or {}).get("param", {})
        self.assertEqual(act.get("custom_action"), "task_fail")
        self.assertTrue(act.get("custom_action_param", {}).get("cleanup_entry"))

    def test_home_attack_recovery(self):
        node = self.pipe[ATTACK_NODE]
        self.assertNotIn("next", node, "首页_出击 的 next 由 interface.json 各任务注入，基座别抢")
        self.assertEqual(list(node.get("on_error") or []), [RECOVER_NODE],
                         "识别失败必须能进遮罩恢复；裸 [JumpBack] 在错误处理路径不生效")
        recover = self.pipe[RECOVER_NODE]
        nxt = list(recover.get("next") or [])
        self.assertEqual(nxt[0], "[JumpBack]" + GATE_NODE)
        self.assertIn(ATTACK_NODE, nxt, "关完遮罩必须重新识别/点击出击，否则等于没点")
        self.assertEqual(int(recover.get("max_hit") or 0), 1, "只给一次恢复机会，避免 20s×N 的无效重试")
        self.assertNotIn(RECOVER_NODE, nxt, "恢复节点不能自环")

    def test_arena_entry_pre_guard(self):
        # 2026-11-28 现场链路：角斗场_进入配置(00:30:11 Succeeded) → 首页_出击(00:30:32 Failed)。
        # 弹窗压着首页时出击点击会被吞掉，再白等 20s 扫 next[模拟军演]，所以两条回首页边必须先过遮罩闸门。
        arena = json.loads(ARENA_PIPELINE.read_text(encoding="utf-8"))
        for name in ("角斗场_进入配置", "角斗场_再入场_回主页"):
            node = arena.get(name)
            self.assertIsNotNone(node, "角斗场.json 缺节点 %s" % name)
            nxt = list(node.get("next") or [])
            self.assertEqual(nxt[0], "[JumpBack]" + GATE_NODE,
                             "%s 必须先过遮罩闸门（P-231 现场边）" % name)
            self.assertEqual(nxt[-1], ATTACK_NODE, "%s 闸门之后仍是 首页_出击" % name)
            self.assertEqual(nxt.count(ATTACK_NODE), 1, "%s 不能重复挂 首页_出击" % name)

    def test_no_dangling_reference(self):
        # 全仓节点集合：通用.json 的 next 会引用别的 pipeline 文件里的节点（如 首页标志2），
        # 只看单个文件会把合法引用误判成悬空（validate_resource 也是扫全部 *.json）。
        names = set()
        for path in sorted((ROOT / "assets" / "resource" / "pipeline").rglob("*.json")):
            for key in json.loads(path.read_text(encoding="utf-8")):
                if not key.startswith("$__"):
                    names.add(key)
        touched = [GATE_NODE, PROMO_XM_NODE, FAIL_NODE, ABORT_NODE, ATTACK_NODE, RECOVER_NODE]
        for name in touched:
            node = self.pipe.get(name)
            self.assertIsNotNone(node, "缺节点 %s" % name)
            for key in ("next", "on_error"):
                for raw in node.get(key) or []:
                    target = raw.split("]", 1)[1] if raw.startswith("[") else raw
                    self.assertIn(target, names, "%s.%s 指向不存在的节点 %s" % (name, key, target))
        for node_name, node in self.pipe.items():
            for key in ("next", "on_error"):
                for raw in node.get(key) or []:
                    target = raw.split("]", 1)[1] if raw.startswith("[") else raw
                    self.assertIn(target, names, "%s.%s 悬空引用 %s" % (node_name, key, target))


# ---------------------------------------------------------------------------
# 3. 适配层（真帧）
# ---------------------------------------------------------------------------

class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.h = _harness()
        self.ui_mask = self.h.ui_mask
        self.spec = self.h.ui_common.MASK_SPECS.get(PIPELINE_PRESET)

    def test_popup_frame_hits_double_anchor(self):
        image = self.h.load(FRAME_POPUP)
        box, detail = self.ui_mask._probe_preset(self.h.context(), image, PIPELINE_PRESET)
        print("\n[popup] combo detail=%s" % detail)
        self.assertIsNotNone(box, "失败帧必须被 combo 命中")
        self.assertEqual(tuple(int(v) for v in box[:4]), X_BOX)
        self.assertGreaterEqual(float(detail["tpl_score"]), TPL_MIN_SCORE)
        self.assertGreaterEqual(float(detail["title_score"]), TITLE_MIN_SCORE)
        self.assertTrue(any(word in str(detail["title"]) for word in TITLE_WORDS))

    def test_popup_click_point_is_the_x(self):
        image = self.h.load(FRAME_POPUP)
        point = self.ui_mask._resolve_point(self.h.context(), image, self.spec)
        print("\n[popup] click point=%s" % (point,))
        self.assertEqual(point, X_CENTER)
        self.assertFalse(_inside(BUY_BOX, point), "点击点落进「点击购买」了")

    def test_popup_close_only_one_click(self):
        image = self.h.load(FRAME_POPUP)
        self.h.controller.set_image(image)
        self.h.controller.clicks = []
        # 点一次就换成干净首页帧：模拟弹窗真被关掉（离线复核走这一帧）
        self.h.controller.after_click_image = self.h.ocr.read_png(FRAME_HOME)
        ok, detail = self.ui_mask._close_mask(self.h.context(), PIPELINE_PRESET, self.spec)
        print("\n[popup] close ok=%s detail=%s clicks=%s" % (ok, detail, self.h.controller.clicks))
        self.assertTrue(ok)
        self.assertEqual(self.h.controller.clicks, [X_CENTER], "只许点一次、且必须是右上 X")


# ---------------------------------------------------------------------------
# 4. 负样本层
# ---------------------------------------------------------------------------

class NegativeTests(unittest.TestCase):
    def setUp(self):
        self.h = _harness()

    def test_clean_home_not_hit(self):
        image = self.h.load(FRAME_HOME)
        ctx = self.h.context()
        box, detail = self.h.ui_mask._probe_preset(ctx, image, PIPELINE_PRESET)
        print("\n[home] combo detail=%s" % detail)
        self.assertIsNone(box, "干净首页不得命中星贸 combo（右上入口标签在 roi 外）")
        # 旧模板同样不命中 —— 证明不是靠模板误判过关
        score, tpl_box = self.h.ui_mask._template(ctx, image, "StartUp/ClosePromo.png", X_ROI, 0.0)
        print("[home] ClosePromo raw score=%.6f box=%s" % (score, tpl_box))
        self.assertLess(score, TPL_THRESHOLD)

    def test_title_covered_needs_ocr_anchor(self):
        image = self.h.load(FRAME_TITLE_COVERED)
        ctx = self.h.context()
        box, detail = self.h.ui_mask._probe_preset(ctx, image, PIPELINE_PRESET)
        print("\n[title_covered] combo detail=%s" % detail)
        self.assertIsNone(box, "标题被浮卡盖住时 combo 必须不命中（否则锚点形同虚设）")
        self.assertGreaterEqual(float(detail["tpl_score"]), TPL_THRESHOLD,
                                "该帧 X 模板确实命中，只是标题没露出来 —— 证明是两个锚点都要求")
        # 兜底：旧单模板节点仍能定位同一颗 X
        score, tpl_box = self.h.ui_mask._template(ctx, image, "StartUp/ClosePromo.png", X_ROI, TPL_THRESHOLD)
        self.assertGreaterEqual(score, TPL_THRESHOLD)
        self.assertEqual(tuple(int(v) for v in tpl_box[:4]), X_BOX)


if __name__ == "__main__":
    unittest.main(verbosity=2)
