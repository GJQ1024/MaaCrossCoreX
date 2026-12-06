# -*- coding: utf-8 -*-
"""P-237b 契约测试：历战试炼入口链路（任意面都能进关卡列表，认不到就停手）。

背景（真机 2026-11-28 22:33，任务记录 22:33:43）:

    主页出击 → 出击选择页 → 活动探索（横向卡片轮播）→ 点「历战试炼」卡名
        → 特遣挑战 / SPECIAL MISSION 开场大卡页 → 任意点一下 → 关卡列表

旧实现把入口交给通用节点「活动选择」（interface 里的 pipeline_override
{"expected": "历战试炼", "next": "历战试炼-关卡列表"}）：轮播页停在左端时
「历战试炼」卡在视口外，overridden 的 OCR 在开场页上死等 20s
（reco_timeout:活动选择），两次真机都没进到关卡列表。

本文件钉住 P-237b 交付的入口形状（任何一条被改回旧写法都红）：

1. 任务入口 历战试炼 只走 历战试炼_入口_闸，max_hit 5，on_error → 未确认；
2. 闸是 Or，any_of 同时引用 关卡列表 / 开场页 / 活动探索卡片页 / 主页出击
   四个既有真识别节点（只借 recognition，不借动作）；
3. 开场大卡页任意点一下 → 关卡列表；卡片页认卡名 → 开场页，认不到 → 左滑一屏；
4. 活动关了 → task_skip 留痕；四类锚点全缺失 → task_fail + cleanup_entry；
5. interface 里任务「历战试炼」不再带 pipeline_override；
6. 三帧真帧离线 OCR：轮播帧命中「历战试炼」卡名、开场页命中「特遣挑战」、
   关卡列表帧命中「量产型防卫用机兵」（无跳过逻辑：缺帧/OCR 起不来都算失败）。

跑法（不连设备）:

    cd D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework
    ./dist/B/python/python.exe tools/test_lastwar_entry.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
PIPELINE = PIPELINE_DIR / "base" / "历战试炼.json"
INTERFACE = ROOT / "assets" / "interface.json"
IMAGE_DIR = ROOT / "assets" / "resource" / "image"
FIXTURE_DIR = TOOLS_DIR / "fixtures" / "lastwar"

FRAME_CAROUSEL = FIXTURE_DIR / "entry_carousel.png"
FRAME_CAROUSEL_LEFT = FIXTURE_DIR / "entry_carousel_left.png"   # 轮播停在左端，历战试炼卡在视口外
FRAME_OPENING = FIXTURE_DIR / "entry_opening.png"
FRAME_STAGES = FIXTURE_DIR / "entry_stages.png"

# 节点名（P-237b 新增 11 个 + 既有 关卡列表）
ENTRY = "历战试炼"
GATE = "历战试炼_入口_闸"
OPENING = "历战试炼_开场页"
ON_ACT = "历战试炼_已在活动探索页"
PAGE_TITLE_TEMPLATE = "活动/活动探索_标题.png"  # P-274：Or 内 OCR 不通，标题改模板判据
CARD = "历战试炼_活动卡"
SWIPE = "历战试炼_活动卡左滑"
SWIPE_GATE = "历战试炼_活动卡左滑_闸"
NOT_FOUND = "历战试炼_活动卡未找到"
HOME_ATTACK = "历战试炼_首页出击"
ACT_ENTRY = "历战试炼_出击页活动探索入口"
FAIL = "历战试炼_入口_未确认"
STAGE = "历战试炼-关卡列表"
STAGE_NEXT = "历战试炼-打开任务奖励"
WAKE = "历战试炼_唤醒屏幕"   # P-237c：待机屏保唤醒（游戏屏保时钟，不是 Android 锁屏）
HOME_TASK = "[JumpBack]子任务_进入首页"
CLEANUP = "通用_回主界面并结束"

NEW_NODES = [ENTRY, GATE, OPENING, ON_ACT, CARD, SWIPE, SWIPE_GATE, NOT_FOUND, HOME_ATTACK, ACT_ENTRY, FAIL]

# 真机实测坐标（离线 OCR，见 next_doc 与 .tmp/ledger/p237b.md）
ACT_TITLE_ROI = [560, 70, 240, 50]
CARD_BAND_ROI = [0, 470, 1280, 64]
CARD_NAME_BOX = (781, 478, 111, 34)          # entry_carousel.png ROI[0,470,1280,64] 实测
OPENING_ROI = [390, 370, 340, 120]
OPENING_TITLE_BOX = (412, 406, 194, 51)      # 「特遣挑战」
OPENING_MISSION_BOX = (800, 238, 61, 17)     # 「MISSION」（SPECIAL 被装饰线切掉）
#: 2026-11-28 收紧 ROI 的负例：活动卡片页那张卡自带「特遣挑战 开放中」标签，y 从 220 起的旧 ROI 会框住它
CAROUSEL_CARD_TAG_BOX = (787, 233, 111, 17)
CAROUSEL_CARD_TAG_ROI = [390, 220, 510, 256]   # 旧 ROI（会误命中）
STAGE_BOX = (165, 144, 172, 22)              # 「量产型防卫用机兵」在 entry_stages.png 上
STAGE_OLD_ROI = [20, 150, 240, 70]
STAGE_NEW_ROI = [20, 120, 400, 80]
CARD_NAME_ROW_Y = (470, 534)                 # 卡名整行 y≈470–534


def _pipeline():
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def _node(name):
    data = _pipeline()
    if name not in data:
        raise AssertionError(
            "%s 里没有节点 %r —— P-237b 的入口节点被改名或删掉了"
            % (PIPELINE.relative_to(ROOT), name)
        )
    node = data[name]
    if not isinstance(node, dict):
        raise AssertionError("%r 不是对象" % name)
    return node


def _recognition(name):
    """兼容嵌套 recognition.type/param 与平铺 roi/expected 两种写法。"""
    node = _node(name)
    rec = node.get("recognition")
    out = {}
    if isinstance(rec, dict):
        out.update(rec.get("param") or {})
        if rec.get("type") is not None:
            out["type"] = rec.get("type")
        return out
    if rec is not None:
        out["type"] = rec
    for key in ("roi", "expected", "threshold", "template"):
        if key in node:
            out[key] = node[key]
    return out


def _action(name):
    node = _node(name)
    act = node.get("action")
    out = {}
    if isinstance(act, dict):
        out.update(act.get("param") or {})
        if act.get("type") is not None:
            out["type"] = act.get("type")
    elif act is not None:
        out["type"] = act
    for key in ("custom_action", "custom_action_param", "target", "post_delay"):
        if key in node:
            out[key] = node[key]
    if "post_delay" in out and "post_delay" in node:
        out["post_delay"] = node["post_delay"]
    return out


def _custom(name):
    node = _node(name)
    act = node.get("action")
    if isinstance(act, dict):
        return (
            act.get("param", {}).get("custom_action") or act.get("custom_action")
        )
    return node.get("custom_action")


def _custom_param(name):
    node = _node(name)
    act = node.get("action")
    if isinstance(act, dict):
        return act.get("param", {}).get("custom_action_param") or {}
    return node.get("custom_action_param") or {}


def _as_list(value):
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _strip_jumpback(name):
    text = str(name)
    prefix = "[JumpBack]"
    return text[len(prefix):] if text.startswith(prefix) else text


def _exits(node):
    """节点的全部图边：next + on_error；[JumpBack] 前缀去掉后再解析。"""
    out = []
    for key in ("next", "on_error"):
        for item in _as_list(node.get(key)):
            out.append(_strip_jumpback(item))
    return out


def _all_nodes():
    """全仓 pipeline 节点索引，并顺手查重名（同名节点在 MaaFW 里会互相覆盖）。"""
    index = {}
    duplicates = []
    for path in sorted(PIPELINE_DIR.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for name, node in data.items():
            if name.startswith("$__"):
                continue
            if name in index:
                duplicates.append((name, index[name][0].name, path.name))
            index.setdefault(name, (path, node))
    return index, duplicates


def _interface():
    return json.loads(INTERFACE.read_text(encoding="utf-8"))


def _task(name):
    for task in _interface().get("task", []):
        if task.get("name") == name:
            return task
    raise AssertionError("interface.json 里没有任务 %r" % name)


# ---------------------------------------------------------------------------
# 离线真帧 OCR（不跳过：缺帧、OCR 起不来都是失败）
# ---------------------------------------------------------------------------

_SUPPORT = None
_OCR_ENV = {}
_OCR_CACHE = {}


def _load_support():
    """借 tools/test_exit_confirm_mask.py 的离线 OCR 装载与 Library 模式还原。"""
    bin_dir = ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native"
    if not (bin_dir / "MaaFramework.dll").is_file():
        raise AssertionError("离线 OCR 依赖缺失：%s（dist/B 运行时应随仓交付）" % bin_dir)
    # 需求规定：必须用 dist/B 的 native，且是 Windows 风格绝对路径
    os.environ["MAAFW_BINARY_PATH"] = str(bin_dir).replace("/", "\\")
    spec = importlib.util.spec_from_file_location(
        "_p237b_support", TOOLS_DIR / "test_exit_confirm_mask.py"
    )
    if spec is None or spec.loader is None:
        raise AssertionError("无法装载 tools/test_exit_confirm_mask.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _support():
    global _SUPPORT
    if _SUPPORT is None:
        _SUPPORT = _load_support()
    return _SUPPORT


def tearDownModule():
    """把 Library 切回 AgentServer（同 test_exit_confirm_mask 的约定）。"""
    if _SUPPORT is not None:
        _SUPPORT.tearDownModule()


def _rows(path, roi):
    """对一帧跑一次离线 OCR，返回 [{text, box, score}]；任何异常都升级成失败。"""
    path = Path(path)
    key = (str(path), tuple(roi))
    if key in _OCR_CACHE:
        return _OCR_CACHE[key]
    if not path.is_file():
        raise AssertionError("缺 fixture 帧：%s（P-237b 必须真跑，不允许 skip）" % path)
    ocr = _OCR_ENV.get("ocr") or _support()._load_ocr()
    if "tasker" not in _OCR_ENV:
        image = ocr.read_png(path)
        try:
            tasker, controller = ocr.build_tasker(image)
        except (SystemExit, Exception) as exc:  # noqa: BLE001 - 环境问题也算失败
            raise AssertionError(
                "离线 OCR 起不来（%s: %s）；MAAFW_BINARY_PATH=%s"
                % (exc.__class__.__name__, exc, os.environ.get("MAAFW_BINARY_PATH"))
            )
        _OCR_ENV.update(ocr=ocr, tasker=tasker, controller=controller)
    image = _OCR_ENV["ocr"].read_png(path)
    _OCR_ENV["controller"].set_image(image)
    rows = list(_OCR_ENV["ocr"].probe(_OCR_ENV["tasker"], image, list(roi)) or [])
    _OCR_CACHE[key] = rows
    return rows


def _hits(rows, text):
    return [row for row in rows if text in str(row.get("text") or "")]


def _best(rows, text):
    hits = _hits(rows, text)
    return max(hits, key=lambda row: float(row.get("score") or 0.0)) if hits else None


def _covers(roi, box):
    x, y, w, h = (int(v) for v in roi)
    bx, by, bw, bh = (int(v) for v in box)
    return x <= bx and y <= by and x + w >= bx + bw and y + h >= by + bh


# ---------------------------------------------------------------------------
# 1. 入口与闸
# ---------------------------------------------------------------------------


class EntryGateTests(unittest.TestCase):
    def test_entry_node_only_goes_through_gate(self):
        node = _node(ENTRY)
        self.assertEqual(_recognition(ENTRY).get("type"), "DirectHit", "任务入口必须不依赖识别（否则入口面一换就整条不动）")
        self.assertEqual(_action(ENTRY).get("type"), "DoNothing", "入口只做判面，不许自带点击")
        self.assertEqual(_as_list(node.get("next")), [GATE], "入口必须只走 历战试炼_入口_闸；旧 next（活动探索-首页-出击/关卡列表/[JumpBack]通用-返回主页）已搬进闸")
        self.assertEqual(node.get("max_hit"), 5, "入口 max_hit 5 是入口循环（含 [JumpBack] 回跳）的预算")
        self.assertEqual(_as_list(node.get("on_error")), [FAIL], "入口认不到必须落到 未确认，不许静默结束")
        doc = str(node.get("next_doc") or "")
        for word in ("入口自足", "task_fail", "盲点"):
            self.assertIn(word, doc, "next_doc 必须写清入口自足/认不到就 task_fail/绝不盲点：缺 %r" % word)

    def test_gate_or_reuses_four_real_recognitions(self):
        node = _node(GATE)
        self.assertEqual(_recognition(GATE).get("type"), "Or", "闸必须用 Or 判面，不能顺序盲点")
        self.assertEqual(
            _as_list(node.get("any_of")),
            [STAGE, OPENING, ON_ACT, HOME_ATTACK],
            "any_of 必须同时引用 关卡列表/开场页/活动探索页/主页出击 四个既有识别节点",
        )
        index, _dups = _all_nodes()
        for ref in _as_list(node.get("any_of")):
            self.assertIn(ref, index, "any_of 引用了不存在的节点 %r" % ref)
            rec = index[ref][1].get("recognition")
            rec_type = rec.get("type") if isinstance(rec, dict) else rec
            self.assertIn(
                rec_type,
                ("OCR", "TemplateMatch", "Custom"),
                "%r 的 recognition 不是真识别（%r），闸会变成 DirectHit 恒真" % (ref, rec_type),
            )
            self.assertNotEqual(rec_type, "DirectHit", "%r 是 DirectHit，引它会让闸恒真" % ref)
        self.assertEqual(_action(GATE).get("type"), "DoNothing", "闸自己不许有动作（动作归各面节点）")
        self.assertTrue(str(node.get("focus") or "").strip(), "闸必须有 focus 写清判据")

    def test_gate_routes_and_waits(self):
        node = _node(GATE)
        self.assertEqual(
            _as_list(node.get("next")),
            [STAGE, OPENING, ON_ACT, HOME_ATTACK, WAKE, HOME_TASK, FAIL],
            "闸的 next 顺序必须与 spec 一致（四个真识别面 + 屏保唤醒 + 回主页 + 未确认兜底）",
        )
        self.assertEqual(node.get("timeout"), 8000, "闸要按 8s 识别预算等页面稳定，不能无限等")
        self.assertEqual(
            node.get("pre_wait_freezes"),
            {"time": 800, "threshold": 0.95},
            "闸必须等画面冻结 800ms/0.95 再判，避免开场动画期误判",
        )
        self.assertEqual(_as_list(node.get("on_error")), [FAIL], "闸的 on_error 也必须是 未确认")
        self.assertNotIn(WAKE, _as_list(node.get("any_of")), "屏保唤醒只做兜底动作，不能成为「当前是不是入口页」的判据")


# ---------------------------------------------------------------------------
# 2. 开场页 / 活动探索页 / 活动卡 / 左滑
# ---------------------------------------------------------------------------


class EntryPageTests(unittest.TestCase):
    def test_opening_page_clicks_anywhere_and_goes_to_stage_list(self):
        rec = _recognition(OPENING)
        self.assertEqual(rec.get("type"), "OCR")
        expected = _as_list(rec.get("expected"))
        self.assertIn("特遣挑战", expected, "开场大卡页的生效锚点是「特遣挑战」（OCR 实测 f0.919）")
        self.assertIn("SPECIAL MISSION", expected, "开场页英文副标题必须留在 expected 里约束形态")
        roi = rec.get("roi")
        self.assertIsNotNone(roi, "开场页必须给 roi（全屏 OCR 会被弹窗/背景字干扰）")
        self.assertTrue(_covers(roi, OPENING_TITLE_BOX), "roi 必须覆盖实测「特遣挑战」框 %r，当前 %r" % (OPENING_TITLE_BOX, roi))
        self.assertGreaterEqual(int(roi[1]), 300, "开场页 roi 的 y 必须 ≥300：卡片页上那张卡自带的「特遣挑战 开放中」标签在 y≈233，框住就会在轮播页误命中")
        self.assertLessEqual(int(roi[1]) + int(roi[3]), 720)
        self.assertEqual([int(v) for v in roi], OPENING_ROI)
        self.assertEqual(rec.get("threshold"), 0.2, "开场页阈值 0.2（实测 特遣挑战 0.919，留足余量）")
        self.assertEqual(_action(OPENING).get("type"), "Click", "开场页任意点一下进关卡列表")
        self.assertEqual(int(_action(OPENING).get("post_delay") or 0), 1500)
        self.assertEqual(_as_list(_node(OPENING).get("next")), [STAGE], "开场页点完必须去关卡列表")
        doc = str(_node(OPENING).get("next_doc") or "")
        for word in ("任意", "作废"):
            self.assertIn(word, doc, "next_doc 必须写清「任意点」与「点中心会退主页的旧观察作废」：缺 %r" % word)

    def test_already_on_activity_page_then_card(self):
        # P-274：本节点被 历战试炼_入口_闸 的 Or 引用；Or 里的 OCR 子节点恒返回空
        # （实测 OCR 单跑 0.9967、包进两成员 Or 后整节点 0.0000），人在活动探索页时入口闸会全灭。
        # 所以标题判据从 OCR 改成同框标题模板 TemplateMatch。
        rec = _recognition(ON_ACT)
        self.assertEqual(rec.get("type"), "TemplateMatch", "Or 成员不许是 OCR（P-274）")
        self.assertEqual(_as_list(rec.get("template")), [PAGE_TITLE_TEMPLATE], "活动探索页标题模板与 香川大典/末日战线 同一张图")
        self.assertNotIn("expected", rec, "TemplateMatch 不带 expected")
        roi = [int(v) for v in rec.get("roi")]
        self.assertEqual(len(roi), 4)
        self.assertLessEqual(roi[0], ACT_TITLE_ROI[0], "roi 必须覆盖原标题框 (560,70,240,50)")
        self.assertLessEqual(roi[1], ACT_TITLE_ROI[1])
        self.assertGreaterEqual(roi[0] + roi[2], ACT_TITLE_ROI[0] + ACT_TITLE_ROI[2])
        self.assertGreaterEqual(roi[1] + roi[3], ACT_TITLE_ROI[1] + ACT_TITLE_ROI[3])
        self.assertEqual(rec.get("threshold"), 0.9, "标题模板同帧复算 1.0000、主界面负例 0.0000，0.9 留足余量")
        self.assertEqual(_action(ON_ACT).get("type"), "DoNothing", "没有动作就是纯判面节点")
        self.assertEqual(_as_list(_node(ON_ACT).get("next")), [CARD], "在活动探索页就要去找卡")
        self.assertEqual(
            _as_list(_node(ON_ACT).get("on_error")),
            [SWIPE],
            "MaaFW 实测：节点 next 全不中会走 on_error；卡片页首屏找不到卡（轮播停在左端）必须左滑，否则入口在原地断链",
        )

    def test_activity_card_anchor(self):
        rec = _recognition(CARD)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(
            _as_list(rec.get("expected")),
            ["历战试炼"],
            "只留整词「历战试炼」：轮播帧实测整词 f0.990 命中，掉字别名不需要（少一个别名少一处误命中面）",
        )
        roi = [int(v) for v in rec.get("roi")]
        self.assertEqual(roi, CARD_BAND_ROI)
        lo, hi = CARD_NAME_ROW_Y
        self.assertLessEqual(roi[1], lo, "roi 必须覆盖卡名行上沿 y=%d" % lo)
        self.assertGreaterEqual(roi[1] + roi[3], hi, "roi 必须覆盖卡名行下沿 y=%d" % hi)
        self.assertTrue(_covers(roi, CARD_NAME_BOX), "roi 必须覆盖实测卡名框 %r" % (CARD_NAME_BOX,))
        self.assertEqual(rec.get("threshold"), 0.2)
        self.assertEqual(_action(CARD).get("type"), "Click", "点卡名文字框中心")
        self.assertEqual(int(_action(CARD).get("post_delay") or 0), 2500)
        self.assertEqual(_as_list(_node(CARD).get("next")), [OPENING, SWIPE], "点卡后先认开场页，认不到才左滑（同 香川大典_活动卡）")

    def test_swipe_chain(self):
        node = _node(SWIPE)
        self.assertEqual(_recognition(SWIPE).get("type"), "DirectHit", "滑动本身不依赖识别")
        self.assertEqual(_action(SWIPE).get("type"), "Custom")
        self.assertEqual(_custom(SWIPE), "ui_swipe")
        self.assertEqual(_custom_param(SWIPE).get("preset"), "slow_left", "必须用既有 slow_left 预设（快速滑动/「▷」无效）")
        self.assertEqual(int(_action(SWIPE).get("post_delay") or 0), 800)
        self.assertEqual(node.get("max_hit"), 2, "最多滑两屏")
        self.assertEqual(_as_list(node.get("next")), [SWIPE_GATE], "滑完先过闸再找卡")
        self.assertEqual(_as_list(node.get("on_error")), [FAIL], "滑不动也要停手，不许盲点")

        gate = _node(SWIPE_GATE)
        rec = _recognition(SWIPE_GATE)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(_as_list(rec.get("expected")), ["活动探索"], "滑完先认活动探索页标题，防滑到别的页面继续找卡")
        self.assertEqual([int(v) for v in rec.get("roi")], ACT_TITLE_ROI, "闸的 roi 与 已在活动探索页 完全一致")
        self.assertEqual(rec.get("threshold"), 0.2)
        self.assertEqual(gate.get("timeout"), 8000)
        self.assertEqual(gate.get("pre_wait_freezes"), {"time": 800, "threshold": 0.95})
        self.assertEqual(_as_list(gate.get("next")), [CARD, NOT_FOUND], "标题在 → 回活动卡再认；不在 → 未找到")
        self.assertEqual(_as_list(gate.get("on_error")), [FAIL])
        self.assertTrue(str(gate.get("focus") or "").strip())


# ---------------------------------------------------------------------------
# 3. 失败/跳过契约 + 主页 → 活动探索 → 卡片页
# ---------------------------------------------------------------------------


class EntryExitTests(unittest.TestCase):
    def test_unconfirmed_is_task_fail_with_cleanup(self):
        node = _node(FAIL)
        index, _dups = _all_nodes()
        self.assertEqual(_recognition(FAIL).get("type"), "DirectHit")
        self.assertEqual(_action(FAIL).get("type"), "Custom")
        self.assertEqual(_custom(FAIL), "task_fail")
        param = _custom_param(FAIL)
        reason = str(param.get("reason") or "")
        self.assertTrue(reason, "task_fail 必须带可读 reason")
        for word in ("历战试炼", "关卡列表", "特遣挑战", "活动探索", "出击", "盲点"):
            self.assertIn(word, reason, "reason 要点名四类锚点与「不盲点」：缺 %r（%r）" % (word, reason))
        self.assertEqual(param.get("cleanup_entry"), CLEANUP, "task_fail 必须带 cleanup_entry 先回主界面")
        self.assertIn(param.get("cleanup_entry"), index, "cleanup_entry 必须在全仓节点索引里存在")
        self.assertEqual(node.get("timeout"), 10000, "task_fail 的 timeout 与 R7 批次约定一致")
        self.assertEqual(node.get("next"), [], "task_fail 契约：next 必须是空数组，否则会被判成功")
        self.assertEqual(node.get("on_error"), [], "task_fail 契约：on_error 必须是空数组")
        self.assertNotIn("target", _action(FAIL), "失败节点不许点击")
        self.assertTrue(str(node.get("focus") or "").strip())

    def test_card_not_found_is_task_skip(self):
        node = _node(NOT_FOUND)
        self.assertEqual(_recognition(NOT_FOUND).get("type"), "DirectHit")
        self.assertEqual(_action(NOT_FOUND).get("type"), "Custom")
        self.assertEqual(_custom(NOT_FOUND), "task_skip", "活动关了是正常状态，不是失败（同 角斗场_免费次数用完留痕）")
        param = _custom_param(NOT_FOUND)
        reason = str(param.get("reason") or "")
        self.assertTrue(reason, "task_skip 必须带可读 reason")
        for word in ("历战试炼", "活动", "跳过"):
            self.assertIn(word, reason, "reason 要写清为什么跳过：缺 %r（%r）" % (word, reason))
        self.assertNotIn("cleanup_entry", param, "task_skip 不该带失败清理入口")
        self.assertEqual(node.get("next"), [], "未找到是终端节点")
        self.assertNotEqual(_custom(NOT_FOUND), "task_fail")

    def test_home_to_activity_chain(self):
        home = _node(HOME_ATTACK)
        self.assertEqual(_recognition(HOME_ATTACK).get("type"), "TemplateMatch")
        self.assertEqual(_recognition(HOME_ATTACK).get("template"), "StartUp/chuji_core.png")
        self.assertEqual([int(v) for v in _recognition(HOME_ATTACK).get("roi")], [1094, 539, 176, 175], "与 首页_出击 / 香川大典_首页出击 同模板同 ROI")
        self.assertTrue((IMAGE_DIR / "StartUp" / "chuji_core.png").is_file(), "出击核心模板必须随资源交付")
        self.assertEqual(_action(HOME_ATTACK).get("type"), "Click")
        self.assertEqual(int(_action(HOME_ATTACK).get("post_delay") or 0), 2000)
        self.assertEqual(_as_list(home.get("next")), [ACT_ENTRY])

        entry = _node(ACT_ENTRY)
        rec = _recognition(ACT_ENTRY)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(_as_list(rec.get("expected")), ["活动探索"])
        self.assertEqual([int(v) for v in rec.get("roi")], [540, 98, 215, 95], "出击选择页入口沿用 末日战线_活动探索入口 的框（y≈154，与卡片页标题 y≈84 靠 roi 区分）")
        self.assertEqual(rec.get("threshold"), 0.2)
        self.assertEqual(_action(ACT_ENTRY).get("type"), "Click")
        self.assertEqual(int(_action(ACT_ENTRY).get("post_delay") or 0), 2500)
        self.assertEqual(_as_list(entry.get("next")), [ON_ACT], "进卡片页后先认标题，再找卡")

    def test_gate_no_entry_fails_gracefully_without_blind_click(self):
        """P-104：历战试炼_入口_闸 无入口时走 task_fail + cleanup_entry，且所有入口相关节点都不悬空。"""
        gate = _node(GATE)
        self.assertEqual(_as_list(gate.get("on_error")), [FAIL])
        self.assertEqual(_as_list(gate.get("next"))[-1], FAIL, "闸的 next 末尾必须兜底到 历战试炼_入口_未确认")
        self.assertEqual(gate.get("timeout"), 8000)

        common_path = PIPELINE_DIR / "base" / "通用.json"
        common_data = json.loads(common_path.read_text(encoding="utf-8"))
        for node_name in ("活动选择", "进入活动探索界面"):
            self.assertIn(node_name, common_data, "通用.json 缺少节点 %r" % node_name)
            node = common_data[node_name]
            self.assertEqual(
                _as_list(node.get("on_error")),
                ["活动选择_未确认"],
                "%r 必须配置 on_error -> 活动选择_未确认，避免无入口时静默超时" % node_name,
            )
            self.assertIsInstance(node.get("timeout"), int, "%r 必须有界 timeout" % node_name)
            self.assertLessEqual(node.get("timeout"), 15000)

        fail_node = common_data.get("活动选择_未确认")
        self.assertIsInstance(fail_node, dict, "通用.json 缺少 活动选择_未确认 归因节点")
        self.assertEqual(fail_node.get("recognition"), "DirectHit")
        act = fail_node.get("action") or {}
        self.assertEqual(act.get("type"), "Custom")
        param = act.get("param") or {}
        self.assertEqual(param.get("custom_action"), "task_fail")
        cap = param.get("custom_action_param") or {}
        self.assertIn("未检测到活动入口", str(cap.get("reason") or ""))
        self.assertEqual(cap.get("cleanup_entry"), CLEANUP)
        self.assertEqual(fail_node.get("next"), [])
        self.assertEqual(fail_node.get("on_error"), [])


# ---------------------------------------------------------------------------
# 4. 既有 关卡列表 只允许锚点修正（战斗/编队/换队逻辑不动）
# ---------------------------------------------------------------------------


class StageListAnchorTests(unittest.TestCase):
    def test_stage_list_anchor_only(self):
        node = _node(STAGE)
        rec = _recognition(STAGE)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(_as_list(rec.get("expected")), ["量产型防卫用机兵"])
        self.assertEqual(rec.get("threshold"), 0.7, "阈值不动")
        roi = [int(v) for v in rec.get("roi")]
        self.assertTrue(_covers(roi, STAGE_BOX), "关卡列表 ROI 必须覆盖实测卡名框 %r；旧 ROI %r 把卡名上半裁掉、右边界也切了字" % (STAGE_BOX, STAGE_OLD_ROI))
        self.assertEqual(roi, STAGE_NEW_ROI)
        self.assertEqual(_action(STAGE).get("type"), "Click", "关卡列表动作不动")
        self.assertEqual(int(_action(STAGE).get("post_delay") or 0), 1500, "关卡列表 post_delay 不动")
        # P-237c：识别框只是卡名文字（真帧 box [166,144,172,22]），点它会点在标题带上；
        # 补显式 target = 第 1 张卡的卡面中心 (223,350)，下一跳改先认关卡详情页。
        self.assertEqual(
            _as_list(node.get("next")),
            ["历战试炼-关卡详情页"],
            "P-237c：点卡后先进关卡详情页（难度锁只在那页成立），不再直接打开任务奖励",
        )
        self.assertNotIn("on_error", node, "关卡列表本身不点不认失败，交给详情页断言兜底")
        target = _action(STAGE).get("target")
        self.assertIsNotNone(target, "点卡名文字会点在标题带上，必须给显式 target")
        target = [int(v) for v in target]
        center = (target[0] + target[2] // 2, target[1] + target[3] // 2)
        self.assertLessEqual(abs(center[0] - 223), 8, "卡面中心 x 应为 223：%r" % (center,))
        self.assertLessEqual(abs(center[1] - 350), 8, "卡面中心 y 应为 350：%r" % (center,))
        extra = set(node) - {
            "recognition", "expected", "roi", "threshold", "action",
            "post_delay", "next", "next_doc", "target",
        }
        self.assertFalse(extra, "本次只允许改 roi / target / next，其余字段不许动；多出 %r" % sorted(extra))


# ---------------------------------------------------------------------------
# 5. 图完整性 + interface
# ---------------------------------------------------------------------------


class GraphIntegrityTests(unittest.TestCase):
    def test_node_names_unique_and_new_nodes_present(self):
        index, duplicates = _all_nodes()
        self.assertFalse(duplicates, "节点重名（MaaFW 里会互相覆盖）：%r" % (duplicates,))
        missing = [name for name in NEW_NODES if name not in index]
        self.assertFalse(missing, "P-237b 节点没有落进 assets/resource/pipeline：%r" % (missing,))

    def test_no_dangling_references(self):
        index, _dups = _all_nodes()
        data = _pipeline()
        for name in NEW_NODES:
            node = data[name]
            for target in _exits(node):
                self.assertTrue(target in index, "%r 的 next/on_error 指向不存在的节点 %r" % (name, target))
            for ref in _as_list(node.get("any_of")):
                self.assertTrue(ref in index, "%r 的 any_of 指向不存在的节点 %r" % (name, ref))

    def test_entry_chain_cannot_reach_old_generic_node(self):
        data = _pipeline()
        reachable = set()
        stack = [ENTRY]
        while stack:
            name = stack.pop()
            if name in reachable or name not in data:
                continue
            reachable.add(name)
            stack.extend(_exits(data[name]))
        self.assertNotIn("活动选择", reachable, "入口链路不许再经过通用节点 活动选择（旧 override 死等 20s 的根源）")
        self.assertIn(STAGE, reachable, "入口链路必须能到达关卡列表")
        self.assertIn(FAIL, reachable, "入口链路必须能到达 task_fail 出口")


class InterfaceTests(unittest.TestCase):
    def test_task_has_no_pipeline_override(self):
        task = _task("历战试炼")
        self.assertEqual(task.get("entry"), ENTRY)
        self.assertFalse(
            task.get("pipeline_override"),
            "任务「历战试炼」的 pipeline_override 必须整段删除（活动选择 那条已无用）",
        )
        doc = str(task.get("doc") or "")
        self.assertIn("历战试炼_入口_闸", doc, "doc 要补一句入口链路见 入口_闸")
        self.assertIn("活动选择", doc, "doc 要写清不再依赖通用 活动选择 节点")

    def test_options_untouched(self):
        names = [
            "历战试炼_阵营任务",
            "历战试炼_可换人格子",
            "历战试炼_难度上限",
            "历战试炼_单轮阵营上限",
            "历战试炼_结束还原队伍",  # P-251：收尾还原开关（默认 Yes）
        ]
        self.assertEqual(_as_list(_task("历战试炼").get("option")), names, "选项列表不许动")
        options = _interface().get("option", {})
        for name in names:
            self.assertIn(name, options, "选项定义 %r 丢了" % name)

    def test_no_other_task_overrides_lastwar(self):
        for task in _interface().get("task", []):
            override = task.get("pipeline_override") or {}
            if not override:
                continue
            text = json.dumps(override, ensure_ascii=False)
            self.assertNotIn("历战试炼", text, "任务 %r 的 override 还在改历战试炼节点：%s" % (task.get("name"), text))


# ---------------------------------------------------------------------------
# 6. 三帧真帧离线 OCR（必须真跑）
# ---------------------------------------------------------------------------


class FixtureFrameTests(unittest.TestCase):
    def test_carousel_frame_shows_card_name(self):
        rows = _rows(FRAME_CAROUSEL, CARD_BAND_ROI)
        hit = _best(rows, "历战试炼")
        self.assertIsNotNone(hit, "轮播帧没读出「历战试炼」卡名；实际读到：%r" % ([r.get("text") for r in rows],))
        self.assertGreaterEqual(float(hit.get("score") or 0.0), 0.8, "卡名实测 f0.990，阈值 0.2 之上必须有充足余量")
        box = hit.get("box")
        self.assertTrue(_covers(CARD_BAND_ROI, box), "卡名框 %r 必须落在 ROI %r 里" % (box, CARD_BAND_ROI))
        self.assertGreaterEqual(int(box[1]), CARD_NAME_ROW_Y[0], "卡名在卡名行内（y≥470）")
        self.assertLessEqual(int(box[1]) + int(box[3]), CARD_NAME_ROW_Y[1], "卡名在卡名行内（y≤534）")

    def test_opening_frame_shows_special_mission_anchor(self):
        rows = _rows(FRAME_OPENING, OPENING_ROI)
        hit = _best(rows, "特遣挑战")
        self.assertIsNotNone(hit, "开场页 ROI 没读出「特遣挑战」；实际读到：%r" % ([r.get("text") for r in rows],))
        self.assertGreaterEqual(float(hit.get("score") or 0.0), 0.8)
        self.assertTrue(_covers(OPENING_ROI, hit.get("box")), "实测「特遣挑战」框 %r 必须落在 ROI %r 里" % (hit.get("box"), OPENING_ROI))
        self.assertFalse(
            _hits(_rows(FRAME_OPENING, ACT_TITLE_ROI), "活动探索"),
            "开场页上不该读出「活动探索」标题（否则判面会串）",
        )

    def test_opening_roi_rejects_carousel_card_tag(self):
        """开场页锚点不许在活动卡片页上命中：卡片自带「特遣挑战 开放中」标签（y≈233）。"""
        old_rows = _rows(FRAME_CAROUSEL, CAROUSEL_CARD_TAG_ROI)
        self.assertIsNotNone(
            _best(old_rows, "特遣挑战"),
            "旧 ROI 在卡片页上读不到标签了？那这条收紧的理由失效，需重新评估（读到：%r）"
            % ([r.get("text") for r in old_rows],),
        )
        self.assertTrue(
            _covers(CAROUSEL_CARD_TAG_ROI, CAROUSEL_CARD_TAG_BOX),
            "标签框 %r 必须落在旧 ROI %r 里（负例前提）" % (CAROUSEL_CARD_TAG_BOX, CAROUSEL_CARD_TAG_ROI),
        )
        for frame, name in ((FRAME_CAROUSEL, "轮播帧（卡在视口内）"), (FRAME_CAROUSEL_LEFT, "轮播帧（停在左端）")):
            rows = _rows(frame, OPENING_ROI)
            self.assertFalse(
                _hits(rows, "特遣挑战"),
                "%s 上不该读出「特遣挑战」；收紧后的 ROI %r 实际读到：%r"
                % (name, OPENING_ROI, [r.get("text") for r in rows]),
            )

    def test_card_anchor_misses_when_carousel_at_left_end(self):
        """轮播停在左端时历战试炼卡在视口外 —— 必须 miss，交给左滑。"""
        rows = _rows(FRAME_CAROUSEL_LEFT, CARD_BAND_ROI)
        self.assertFalse(
            _hits(rows, "历战试炼"),
            "左端帧不该读到「历战试炼」卡名；实际：%r" % ([r.get("text") for r in rows],),
        )

    def test_stage_frame_shows_first_stage(self):
        rows = _rows(FRAME_STAGES, STAGE_NEW_ROI)
        hit = _best(rows, "量产型防卫用机兵")
        self.assertIsNotNone(hit, "关卡列表帧没读出「量产型防卫用机兵」；实际读到：%r" % ([r.get("text") for r in rows],))
        self.assertGreaterEqual(float(hit.get("score") or 0.0), 0.8)
        self.assertTrue(_covers(STAGE_NEW_ROI, hit.get("box")), "实测卡名框 %r 必须落在 ROI %r 里" % (hit.get("box"), STAGE_NEW_ROI))
        self.assertFalse(_hits(rows, "活动探索"), "关卡列表帧不该有活动探索标题字")

    def test_stage_old_roi_cannot_read_card_name(self):
        """旧 ROI [20,150,240,70] 把卡名上半与右半裁掉 —— 这是 P-237b 顺手修锚点的证据。"""
        rows = _rows(FRAME_STAGES, STAGE_OLD_ROI)
        self.assertFalse(
            _hits(rows, "量产型防卫用机兵"),
            "旧 ROI 现在能读到卡名了？那这条修复理由失效，需重新评估（读到的：%r）"
            % ([r.get("text") for r in rows],),
        )

    def test_carousel_title_roi_is_page_specific(self):
        rows = _rows(FRAME_CAROUSEL, ACT_TITLE_ROI)
        self.assertIsNotNone(_best(rows, "活动探索"), "轮播帧必须能读出「活动探索」标题；实际：%r" % ([r.get("text") for r in rows],))
        self.assertFalse(
            _hits(_rows(FRAME_STAGES, ACT_TITLE_ROI), "活动探索"),
            "关卡列表帧上不该读出「活动探索」标题（roi 才能当判面用）",
        )


if __name__ == "__main__":
    unittest.main()
