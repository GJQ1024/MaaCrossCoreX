# -*- coding: utf-8 -*-
"""P-237c 契约测试：历战试炼「关卡详情页 → 队伍页 → 3x3 编队页」导航结构。

背景（总管 2026-11-28 23:23 真机，1280x720，帧 .tmp/p237d/）:

    关卡列表 →(点第 1 张卡 223,350)→ 关卡详情页（唯一能读「难度选择」锁的面）
        → 打开任务奖励 / 读取 / 关闭 → 决策（必须真在详情页上才读锁）
        → 换队分支：开始战斗(1130,614) → 队伍页 →(点角色卡 503,390)→ 3x3 编队页 → 换队
        → 队伍页 → 开始行动(1070,662) → 战斗

旧实现的问题（本文件钉住不许回潮）:
1. 关卡列表直接 next 打开任务奖励，根本没进「关卡详情页」——锁判据在错页上读，
   0.519 / 1.000 的假锁把 普通/困难 判死；
2. 层号：换队分支没有任何「关卡详情页 → 队伍页 → 编队页」导航节点，
   lastwar_team 一进来就 _anchor_visible，不在编队页就直接跳过；
3. 换队失败 on_error 是「队伍页返回关卡详情」（盲点左上返回），在错页上盲点把界面
   带偏到主页，决策又在主页空转 20s（reco_timeout 无 reason）。

本文件只做离线断言，不连设备：
- 四张真帧（detail_page / team_page / formation_page2 / stage_list）离线 OCR：三个页面
  锚点各自只在自己的面上命中；
- pipeline 结构：新节点存在、next/on_error 指向正确、每个 abort 出口 reason 非空且
  走 task_fail + cleanup、没有悬空引用。

跑法（不连设备）:

    cd D:/Trae-CN/MAA/apps/crosscore-auto/third_party/MCC_Framework
    dist/B/python/python.exe tools/test_lastwar_nav.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
PIPELINE = PIPELINE_DIR / "base" / "历战试炼.json"
FIXTURE_DIR = TOOLS_DIR / "fixtures" / "lastwar"

FRAME_STAGE_LIST = FIXTURE_DIR / "stage_list.png"
FRAME_DETAIL = FIXTURE_DIR / "detail_page.png"
FRAME_TEAM = FIXTURE_DIR / "team_page.png"
FRAME_FORMATION = FIXTURE_DIR / "formation_page2.png"
FRAME_SCREENSAVER = FIXTURE_DIR / "screensaver.png"

#: 节点名（P-237c 新增/改线）
STAGE = "历战试炼-关卡列表"
DETAIL = "历战试炼-关卡详情页"
REWARD = "历战试炼-打开任务奖励"
READ = "历战试炼-读取任务奖励"
CLOSE = "历战试炼-关闭任务奖励"
DECIDE = "历战试炼-决策"
BATTLE_ENTRY_TEAM = "历战试炼-开始战斗_换队"
TEAM_PAGE = "历战试炼-队伍页"
ENTER_FORMATION = "历战试炼-进入编队页"
RETRY_FORMATION = "历战试炼-进入编队页_重试"
FORMATION = "历战试炼-编队页"
REQUEST = "历战试炼-换队"
BACK_TO_DETAIL = "历战试炼-队伍页回详情"
PICK = "历战试炼-选难度"
BATTLE_ENTRY = "历战试炼-开始战斗"
COMBAT = "历战试炼_战斗中"

DETAIL_FAIL = "历战试炼-关卡详情页_未确认"
TEAM_FAIL = "历战试炼-队伍页_未确认"
FORMATION_FAIL = "历战试炼-编队页_未确认"
REQUEST_FAIL = "历战试炼-换队_未确认"
DECIDE_FAIL = "历战试炼-决策_未确认"
BACK_TO_DETAIL_FAIL = "历战试炼-回详情页_未确认"

CLEANUP = "通用_回主界面并结束"

#: 失败出口 → reason 里必须出现的可读关键词
FAIL_REASONS = {
    DETAIL_FAIL: "难度选择",
    TEAM_FAIL: "开始行动",
    FORMATION_FAIL: "清空队伍",
    REQUEST_FAIL: "换队",
    DECIDE_FAIL: "关卡详情页",
    BACK_TO_DETAIL_FAIL: "难度选择",
}

#: 真机实测坐标（1280x720 帧，见 .tmp/ledger/p237c.md）
CARD1_CENTER = (223, 350)          # 关卡列表第 1 张卡（卡面中心，不是标题 y≈156）
ROLE_CARD_CENTER = (503, 390)      # 队伍页第 3 张角色卡卡面
START_BATTLE_CENTER = (1130, 614)  # 关卡详情页「开始战斗」
START_ACTION_CENTER = (1070, 662)  # 队伍页「开始行动」

#: 三个页面锚点的 ROI（与 pipeline / agent 常量必须一致）
DETAIL_TITLE_ROI = [430, 510, 220, 80]
DETAIL_TITLE_WORDS = ("难度选择",)
DETAIL_TAB_ROI = [300, 600, 500, 60]
DETAIL_TAB_WORDS = ("普通", "困难", "地狱", "挑战")
TEAM_ANCHOR_ROI = [915, 614, 316, 85]
TEAM_ANCHOR_WORDS = ("开始行动",)
FORMATION_ANCHOR_ROI = [47, 544, 87, 80]
FORMATION_ANCHOR_WORDS = ("清空队伍",)
STAGE_ANCHOR_ROI = [20, 120, 400, 80]
STAGE_ANCHOR_WORDS = ("量产型防卫用机兵",)

#: 待机屏保唤醒（P-237c 2026-11-28，照抄 启动游戏.json 的 启动_唤醒待机页面）
WAKE = "历战试炼_唤醒屏幕"
GATE = "历战试炼_入口_闸"
WAKE_ROI = [0, 470, 760, 250]
WAKE_PATTERN = r"^[0-2]?\d\s*[:：.]\s*[0-5]\d"
STARTUP_PIPELINE = PIPELINE_DIR / "base" / "启动游戏.json"


# ---------------------------------------------------------------------------
# pipeline 读取助手（与 test_lastwar_entry.py 同源）
# ---------------------------------------------------------------------------

def _pipeline():
    return json.loads(PIPELINE.read_text(encoding="utf-8"))


def _node(name):
    data = _pipeline()
    if name not in data:
        raise AssertionError(
            "%s 里没有节点 %r —— P-237c 的导航节点被改名或删掉了"
            % (PIPELINE.relative_to(ROOT), name)
        )
    node = data[name]
    if not isinstance(node, dict):
        raise AssertionError("%r 不是对象" % name)
    return node


def _recognition(name):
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
    for key in ("roi", "expected", "threshold", "template", "target"):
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
    return out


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
    out = []
    for key in ("next", "on_error"):
        for item in _as_list(node.get(key)):
            out.append(_strip_jumpback(item))
    return out


def _all_nodes():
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


def _center(rect):
    x, y, w, h = (float(v) for v in rect[:4])
    return (x + w / 2.0, y + h / 2.0)


def _near(point, expect, tol=6.0):
    return abs(point[0] - expect[0]) <= tol and abs(point[1] - expect[1]) <= tol


# ---------------------------------------------------------------------------
# 离线真帧 OCR（不跳过：缺帧、OCR 起不来都是失败）
# ---------------------------------------------------------------------------

_SUPPORT = None
_OCR_ENV = {}
_OCR_CACHE = {}


def _load_support():
    bin_dir = ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native"
    if not (bin_dir / "MaaFramework.dll").is_file():
        raise AssertionError("离线 OCR 依赖缺失：%s（dist/B 运行时应随仓交付）" % bin_dir)
    os.environ["MAAFW_BINARY_PATH"] = str(bin_dir).replace("/", "\\")
    spec = importlib.util.spec_from_file_location(
        "_p237c_support", TOOLS_DIR / "test_exit_confirm_mask.py"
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
    if _SUPPORT is not None:
        _SUPPORT.tearDownModule()


def _rows(path, roi):
    path = Path(path)
    key = (str(path), tuple(roi))
    if key in _OCR_CACHE:
        return _OCR_CACHE[key]
    if not path.is_file():
        raise AssertionError("缺 fixture 帧：%s（P-237c 必须真跑，不允许 skip）" % path)
    ocr = _OCR_ENV.get("ocr") or _support()._load_ocr()
    if "tasker" not in _OCR_ENV:
        image = ocr.read_png(path)
        try:
            tasker, controller = ocr.build_tasker(image)
        except (SystemExit, Exception) as exc:  # noqa: BLE001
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


def _hits(rows, words):
    out = []
    for row in rows:
        text = str(row.get("text") or "").replace(" ", "")
        for word in words:
            if word in text:
                out.append((word, row))
                break
    return out


def _regex_hits(rows, pattern):
    out = []
    for row in rows:
        if re.search(pattern, str(row.get("text") or "")):
            out.append(row)
    return out


def _best(rows, text):
    hits = [row for word, row in _hits(rows, (text,))]
    return max(hits, key=lambda row: float(row.get("score") or 0.0)) if hits else None


def _covers(roi, box):
    x, y, w, h = (int(v) for v in roi)
    bx, by, bw, bh = (int(v) for v in box[:4])
    return x <= bx and y <= by and x + w >= bx + bw and y + h >= by + bh


FRAMES = {
    "stage_list": FRAME_STAGE_LIST,
    "detail": FRAME_DETAIL,
    "team": FRAME_TEAM,
    "formation": FRAME_FORMATION,
}


# ---------------------------------------------------------------------------
# 1. 真帧离线 OCR：页面锚点互斥
# ---------------------------------------------------------------------------

class AnchorExclusiveTests(unittest.TestCase):
    def test_detail_title_only_on_detail_frame(self):
        for key, path in FRAMES.items():
            hits = _hits(_rows(path, DETAIL_TITLE_ROI), DETAIL_TITLE_WORDS)
            if key == "detail":
                self.assertTrue(hits, "关卡详情页帧必须命中「难度选择」（否则决策无法断言页面）")
                score = float(hits[0][1].get("score") or 0.0)
                self.assertGreaterEqual(score, 0.7, "「难度选择」离线 OCR 分数 %r 低于阈值 0.7" % score)
            else:
                self.assertEqual(
                    hits, [], "「难度选择」在 %s 帧上不该命中（假锚点会把锁判据带到错页）" % key
                )

    def test_team_anchor_only_on_team_frame(self):
        for key, path in FRAMES.items():
            hits = _hits(_rows(path, TEAM_ANCHOR_ROI), TEAM_ANCHOR_WORDS)
            if key == "team":
                self.assertTrue(hits, "队伍页帧必须命中「开始行动」")
                score = float(hits[0][1].get("score") or 0.0)
                self.assertGreaterEqual(score, 0.7, "「开始行动」离线 OCR 分数 %r 低于阈值 0.7" % score)
            else:
                self.assertEqual(hits, [], "「开始行动」在 %s 帧上不该命中" % key)

    def test_formation_anchor_only_on_formation_frame(self):
        for key, path in FRAMES.items():
            hits = _hits(_rows(path, FORMATION_ANCHOR_ROI), FORMATION_ANCHOR_WORDS)
            if key == "formation":
                self.assertTrue(hits, "3x3 编队页帧必须命中「清空队伍」")
                score = float(hits[0][1].get("score") or 0.0)
                self.assertGreaterEqual(score, 0.7, "「清空队伍」离线 OCR 分数 %r 低于阈值 0.7" % score)
            else:
                self.assertEqual(hits, [], "「清空队伍」在 %s 帧上不该命中" % key)

    def test_stage_card_anchor_on_stage_list_frame(self):
        """卡名不是「页面互斥」锚点：关卡详情页左侧还留着同一张卡的缩略列表，会一起命中。

        所以它只用来判「是不是关卡列表」，不能用来排它；队伍页 / 编队页上没有这张卡。
        """
        hits = _hits(_rows(FRAME_STAGE_LIST, STAGE_ANCHOR_ROI), STAGE_ANCHOR_WORDS)
        self.assertTrue(hits, "关卡列表帧必须命中「量产型防卫用机兵」")
        for key in ("team", "formation"):
            self.assertEqual(
                _hits(_rows(FRAMES[key], STAGE_ANCHOR_ROI), STAGE_ANCHOR_WORDS),
                [],
                "关卡卡名在 %s 帧上不该命中（入口闸会误判页面）" % key,
            )

    def test_rois_cover_measured_boxes(self):
        """锚点 ROI 必须真的罩住实测文字框，削小一点就断。"""
        checks = [
            (FRAME_DETAIL, DETAIL_TITLE_ROI, DETAIL_TITLE_WORDS),
            (FRAME_TEAM, TEAM_ANCHOR_ROI, TEAM_ANCHOR_WORDS),
            (FRAME_FORMATION, FORMATION_ANCHOR_ROI, FORMATION_ANCHOR_WORDS),
            (FRAME_STAGE_LIST, STAGE_ANCHOR_ROI, STAGE_ANCHOR_WORDS),
        ]
        for path, roi, words in checks:
            rows = _rows(path, roi)
            hit = _best(rows, words[0])
            self.assertIsNotNone(hit, "%s 上「%s」没命中" % (Path(path).name, words[0]))
            self.assertTrue(
                _covers(roi, hit["box"]),
                "ROI %r 没罩住 %s 上的实测框 %r" % (roi, Path(path).name, hit["box"]),
            )

    def test_detail_tabs_are_a_second_signal(self):
        """「难度选择」被特效遮挡时，四档 tab 文字是兜底信号（agent 侧用它）。"""
        rows = _rows(FRAME_DETAIL, DETAIL_TAB_ROI)
        found = [w for w in DETAIL_TAB_WORDS if _hits(rows, (w,))]
        self.assertGreaterEqual(
            len(found), 2, "关卡详情页帧的难度 tab 文字至少命中 2 个，实测：%r" % (found,)
        )
        team_rows = _rows(FRAME_TEAM, DETAIL_TAB_ROI)
        team_found = [w for w in DETAIL_TAB_WORDS if _hits(team_rows, (w,))]
        self.assertEqual(team_found, [], "队伍页不该出现难度 tab 文字：%r" % (team_found,))


# ---------------------------------------------------------------------------
# 2. 关卡列表 → 关卡详情页（先断言再读奖励）
# ---------------------------------------------------------------------------

class DetailNavigationTests(unittest.TestCase):
    def test_stage_list_clicks_card_body_not_title(self):
        action = _action(STAGE)
        self.assertEqual(action.get("type"), "Click", "关卡列表必须点进关卡详情页")
        target = action.get("target")
        self.assertIsNotNone(target, "必须给显式 target：识别框是卡名文字（y≈156），点文字不一定进卡")
        center = _center(target)
        self.assertTrue(
            _near(center, CARD1_CENTER, 8),
            "关卡列表必须点第 1 张卡的卡面中心 %r，当前 target 中心 %r" % (CARD1_CENTER, center),
        )
        self.assertGreaterEqual(
            int(target[1]), 240, "target 的 y 必须落在卡面（y≥240），不能是卡名文字带 y≈156"
        )

    def test_stage_list_goes_to_detail_page(self):
        self.assertEqual(
            _as_list(_node(STAGE).get("next")),
            [DETAIL],
            "关卡列表必须先到「关卡详情页」——旧 next 直接到打开任务奖励，锁判据就在错页上读",
        )

    def test_detail_page_asserts_then_reads_reward(self):
        rec = _recognition(DETAIL)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(_as_list(rec.get("expected")), list(DETAIL_TITLE_WORDS))
        self.assertEqual([int(v) for v in rec.get("roi")], DETAIL_TITLE_ROI)
        self.assertEqual(rec.get("threshold"), 0.7)
        self.assertEqual(_action(DETAIL).get("type"), "DoNothing", "断言节点不许自己动手")
        self.assertEqual(_as_list(_node(DETAIL).get("next")), [REWARD])
        self.assertEqual(_as_list(_node(DETAIL).get("on_error")), [DETAIL_FAIL])
        self.assertEqual(_node(DETAIL).get("timeout"), 8000, "等页面稳定要有时限，不能无限等")

    def test_detail_precedes_decision(self):
        chain = [DETAIL, REWARD, READ, CLOSE, DECIDE]
        for src, dst in zip(chain, chain[1:]):
            self.assertEqual(
                _as_list(_node(src).get("next")),
                [dst],
                "链路必须是 %s → %s（决策只能在关卡详情页上读锁）" % (src, dst),
            )


# ---------------------------------------------------------------------------
# 3. 换队分支：详情页 → 队伍页 → 编队页 → 换队 → 开始行动
# ---------------------------------------------------------------------------

class TeamNavigationTests(unittest.TestCase):
    def test_team_branch_clicks_start_battle_from_detail_page(self):
        action = _action(BATTLE_ENTRY_TEAM)
        self.assertEqual(action.get("type"), "Click")
        rec = _recognition(BATTLE_ENTRY_TEAM)
        self.assertEqual(_as_list(rec.get("expected")), ["开始战斗"])
        self.assertEqual([int(v) for v in rec.get("roi")], [902, 581, 319, 81])
        rows = _rows(FRAME_DETAIL, [902, 581, 319, 81])
        best = _best(rows, "开始战斗")
        self.assertIsNotNone(best, "关卡详情页真帧在该 roi 内必须读到「开始战斗」")
        self.assertTrue(_covers([902, 581, 319, 81], best["box"]), "识别框必须罩住「开始战斗」文字框")
        self.assertTrue(
            _near(_center(best["box"]), START_BATTLE_CENTER, 12),
            "「开始战斗」文字框中心应≈%r，实测 %r" % (START_BATTLE_CENTER, _center(best["box"])),
        )
        self.assertEqual(_as_list(_node(BATTLE_ENTRY_TEAM).get("next")), [TEAM_PAGE])
        self.assertEqual(_as_list(_node(BATTLE_ENTRY_TEAM).get("on_error")), [TEAM_FAIL])

    def test_team_page_asserts_start_action(self):
        rec = _recognition(TEAM_PAGE)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(_as_list(rec.get("expected")), list(TEAM_ANCHOR_WORDS))
        self.assertEqual([int(v) for v in rec.get("roi")], TEAM_ANCHOR_ROI)
        self.assertEqual(rec.get("threshold"), 0.7)
        self.assertEqual(_action(TEAM_PAGE).get("type"), "DoNothing")
        self.assertEqual(_as_list(_node(TEAM_PAGE).get("next")), [ENTER_FORMATION])
        self.assertEqual(_as_list(_node(TEAM_PAGE).get("on_error")), [TEAM_FAIL])

    def test_enter_formation_clicks_role_card_not_auto_setting(self):
        rec = _recognition(ENTER_FORMATION)
        self.assertEqual(rec.get("type"), "DirectHit", "点角色卡不依赖识别（队伍页已在上一节点断言过）")
        action = _action(ENTER_FORMATION)
        self.assertEqual(action.get("type"), "Click")
        target = action.get("target")
        self.assertIsNotNone(target)
        center = _center(target)
        self.assertTrue(
            _near(center, ROLE_CARD_CENTER, 8),
            "队伍页→编队页的实测入口是点角色卡卡面 %r，当前 target 中心 %r" % (ROLE_CARD_CENTER, center),
        )
        self.assertGreater(
            abs(center[0] - 1101) + abs(center[1] - 393), 100,
            "不许点「自动设置」(1101,393)：那是旧注释里的推断，实测不成立",
        )
        self.assertEqual(_as_list(_node(ENTER_FORMATION).get("next")), [FORMATION])
        self.assertEqual(_as_list(_node(ENTER_FORMATION).get("on_error")), [FORMATION_FAIL])

    def test_formation_page_asserts_clear_team(self):
        rec = _recognition(FORMATION)
        self.assertEqual(rec.get("type"), "OCR")
        self.assertEqual(_as_list(rec.get("expected")), list(FORMATION_ANCHOR_WORDS))
        self.assertEqual([int(v) for v in rec.get("roi")], FORMATION_ANCHOR_ROI)
        self.assertEqual(_action(FORMATION).get("type"), "DoNothing")
        self.assertEqual(_as_list(_node(FORMATION).get("next")), [REQUEST])
        self.assertEqual(
            _as_list(_node(FORMATION).get("on_error")),
            [RETRY_FORMATION],
            "P-241：编队页锚点没出现时先重点一次角色卡，重试用尽才走 task_fail",
        )

    def test_formation_retry_node_has_fail_exit_and_click_target(self):
        node = _node(RETRY_FORMATION)
        self.assertEqual(_recognition(RETRY_FORMATION).get("type"), "DirectHit")
        center = _center(_action(RETRY_FORMATION).get("target"))
        self.assertTrue(_near(center, ROLE_CARD_CENTER, 8), center)
        self.assertEqual(_as_list(node.get("next")), [FORMATION])
        self.assertEqual(_as_list(node.get("on_error")), [FORMATION_FAIL])
        self.assertGreaterEqual(int(node.get("max_hit") or 0), 2, "重试节点必须限制次数，不能死循环")

    def test_team_request_goes_back_to_detail_before_battle(self):
        """P-242：换队完成必须回关卡详情页重新选难度，不能直接点队伍页「开始行动」。

        2026-11-29 11:48 真机：计划 山脉·普通，换队后直接开战，胜利页显示
        「量产型防卫用机兵-困难」，任务奖励里 普通 仍是 0/1——队伍页的「开始行动」
        用的是页面上残留的难度。链路改成 换队 → 回详情 → 选难度 → 开始战斗 → 开始行动。
        """
        node = _node(REQUEST)
        self.assertEqual(_as_list(node.get("next")), [BACK_TO_DETAIL], "换队完成先回关卡详情页")
        self.assertEqual(
            _as_list(node.get("on_error")),
            [REQUEST_FAIL],
            "换队失败必须落可读 task_fail，不许再盲点左上返回（那是把界面带偏到主页的根因）",
        )
        self.assertNotIn(
            "历战试炼-队伍页开始行动",
            _pipeline(),
            "绕过选难度的「队伍页开始行动」节点必须删除：点它会用残留难度开战",
        )
        back = _node(BACK_TO_DETAIL)
        self.assertEqual(_recognition(BACK_TO_DETAIL).get("type"), "DirectHit")
        self.assertEqual(_action(BACK_TO_DETAIL).get("custom_action"), "lastwar_back_to_detail")
        self.assertEqual(_as_list(back.get("next")), [PICK], "回详情页后必须走「选难度」")
        self.assertEqual(
            _as_list(_node(PICK).get("next")),
            [BATTLE_ENTRY],
            "选难度之后才是开始战斗（旧链路在换队分支上整段跳过了这里）",
        )
        self.assertEqual(_action(BATTLE_ENTRY).get("type"), "Click")

    def test_blind_back_node_removed(self):
        data = _pipeline()
        self.assertNotIn(
            "历战试炼-队伍页返回关卡详情",
            data,
            "盲点左上返回的节点必须删除：在错页上点返回会把界面带到主页，决策再空转",
        )
        for name, node in data.items():
            if not isinstance(node, dict):
                continue
            for edge in _exits(node):
                self.assertNotEqual(
                    edge, "历战试炼-队伍页返回关卡详情", "%s 仍引用已删除的盲点返回节点" % name
                )


# ---------------------------------------------------------------------------
# 4. 决策节点：静态出口必须是可读 task_fail（不许无线索超时）
# ---------------------------------------------------------------------------

class DecideExitTests(unittest.TestCase):
    def test_decide_has_task_fail_exit(self):
        node = _node(DECIDE)
        self.assertEqual(_as_list(node.get("on_error")), [DECIDE_FAIL], "决策失败必须有可读 reason 出口")
        for edge in _as_list(node.get("next")):
            self.assertEqual(
                edge, DECIDE_FAIL,
                "决策的静态 next 只能是失败出口：成功路径一律由 override_next 收成一条，"
                "静态落到 换队/选难度 会在错页上盲走（当前 %r）" % (edge,),
            )


# ---------------------------------------------------------------------------
# 5. 所有 abort 出口：task_fail 契约 + 可读 reason + cleanup
# ---------------------------------------------------------------------------

class FailExitTests(unittest.TestCase):
    def test_fail_nodes_follow_task_fail_contract(self):
        for name, keyword in FAIL_REASONS.items():
            with self.subTest(node=name):
                node = _node(name)
                self.assertEqual(_recognition(name).get("type"), "DirectHit", "%s 只做收尾判面" % name)
                self.assertEqual(_action(name).get("type"), "Custom")
                self.assertEqual(_action(name).get("custom_action"), "task_fail")
                param = _custom_param(name)
                reason = str(param.get("reason") or "").strip()
                self.assertTrue(reason, "%s 的 reason 不能为空（否则日志里只剩 reco_timeout）" % name)
                self.assertIn(keyword, reason, "%s 的 reason 必须写清哪一页没认到：%r" % (name, reason))
                self.assertEqual(param.get("cleanup_entry"), CLEANUP, "%s 必须回主界面收尾" % name)
                self.assertEqual(_as_list(node.get("next")), [], "task_fail 的 next 必须为空数组")
                self.assertEqual(_as_list(node.get("on_error")), [], "task_fail 的 on_error 必须为空数组")
                self.assertEqual(node.get("timeout"), 10000)

    def test_every_new_nav_node_has_fail_exit(self):
        for name, fail in (
            (DETAIL, DETAIL_FAIL),
            (BATTLE_ENTRY_TEAM, TEAM_FAIL),
            (TEAM_PAGE, TEAM_FAIL),
            (ENTER_FORMATION, FORMATION_FAIL),
            (FORMATION, RETRY_FORMATION),
            (RETRY_FORMATION, FORMATION_FAIL),
            (REQUEST, REQUEST_FAIL),
            (BACK_TO_DETAIL, BACK_TO_DETAIL_FAIL),
        ):
            self.assertEqual(_as_list(_node(name).get("on_error")), [fail], "%s 缺 on_error" % name)


# ---------------------------------------------------------------------------
# 6. 图完整性：无悬空引用 / 无重名 / 节点都有出口
# ---------------------------------------------------------------------------

class GraphIntegrityTests(unittest.TestCase):
    def test_no_dangling_references(self):
        data = _pipeline()
        index, _dups = _all_nodes()
        for name, node in data.items():
            if not isinstance(node, dict):
                continue
            for edge in _exits(node):
                self.assertIn(edge, index, "%s 的图边 %r 指向不存在的节点" % (name, edge))

    def test_no_duplicate_node_names(self):
        _index, duplicates = _all_nodes()
        self.assertEqual(duplicates, [], "节点重名会互相覆盖：%r" % (duplicates,))

    def test_new_nodes_are_reachable_from_entry(self):
        """静态边从任务入口走不到的新节点，必须有 Python override 引用它。"""
        data = _pipeline()
        seen = set()
        stack = ["历战试炼"]
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            node = data.get(name)
            if not isinstance(node, dict):
                continue
            for edge in _exits(node):
                if edge in data:
                    stack.append(edge)
        for name in (STAGE, DETAIL, REWARD, READ, CLOSE):
            self.assertIn(name, seen, "%s 不在静态链路上" % name)

    def test_pipeline_is_valid_json_object(self):
        data = _pipeline()
        self.assertIsInstance(data, dict)
        self.assertGreater(len(data), 30)


# ---------------------------------------------------------------------------
# 7. 待机屏保唤醒：节点语义照抄启动链 + 闸内顺序 + 离线 OCR 正反例
# ---------------------------------------------------------------------------

class ScreensaverWakeTests(unittest.TestCase):
    def test_wake_node_mirrors_startup_semantics(self):
        wake = _node(WAKE)
        startup_all = json.loads(STARTUP_PIPELINE.read_text(encoding="utf-8"))
        startup = startup_all["启动_唤醒待机页面"]
        for key in (
            "recognition",
            "expected",
            "roi",
            "threshold",
            "pre_wait_freezes",
            "timeout",
            "action",
            "post_delay",
            "max_hit",
        ):
            with self.subTest(key=key):
                self.assertEqual(
                    wake.get(key), startup.get(key),
                    "唤醒节点 %s 必须与 启动游戏.json 的 启动_唤醒待机页面 一致（regression）" % key,
                )
        # 与启动链的唯一差异：唤回入口闸重判面，而不是直接 进入首页
        self.assertEqual(_as_list(wake.get("next")), [GATE])
        self.assertEqual(_as_list(wake.get("on_error")), [], "唤醒失败交给入口闸的 on_error 收尾，本节点不另设出口")
        doc = str(wake.get("next_doc") or "")
        for keyword in ("屏保", "锁屏", "keyevent", "上滑"):
            self.assertIn(keyword, doc, "next_doc 必须写清「游戏屏保不是 Android 锁屏、禁止 keyevent/上滑」")

    def test_gate_order_puts_wake_after_real_anchors(self):
        gate = _node(GATE)
        nxt = _as_list(gate.get("next"))
        self.assertEqual(
            nxt,
            [
                STAGE,
                "历战试炼_开场页",
                "历战试炼_已在活动探索页",
                "历战试炼_首页出击",
                WAKE,
                "[JumpBack]子任务_进入首页",
                "历战试炼_入口_未确认",
            ],
            "唤醒节点必须排在四个真锚点之后、回首页导航之前（抢走正常页面 = 每轮多点一次）",
        )
        self.assertLess(nxt.index("历战试炼_首页出击"), nxt.index(WAKE))
        self.assertLess(nxt.index(WAKE), nxt.index("[JumpBack]子任务_进入首页"))
        self.assertEqual(nxt[-1], "历战试炼_入口_未确认")
        # 唤醒不是「当前是不是入口页」的判据：它不能进 any_of，否则闸会认为屏保就是入口页
        self.assertNotIn(WAKE, _as_list(gate.get("any_of")))
        self.assertEqual(_as_list(gate.get("on_error")), ["历战试炼_入口_未确认"])

    def test_wake_node_reachable_and_no_dangling(self):
        index, _dups = _all_nodes()
        self.assertIn(WAKE, index, "历战试炼_唤醒屏幕 不存在")
        for edge in _exits(_node(WAKE)):
            self.assertIn(edge, index, "唤醒节点的图边 %r 指向不存在的节点" % (edge,))
        data = _pipeline()
        seen = set()
        stack = ["历战试炼"]
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            node = data.get(name)
            if not isinstance(node, dict):
                continue
            for edge in _exits(node):
                if edge in data:
                    stack.append(edge)
        self.assertIn(WAKE, seen, "唤醒节点必须能从任务入口静态走到")

    def test_screensaver_frame_hits_clock_regex(self):
        rows = _rows(FRAME_SCREENSAVER, WAKE_ROI)
        hits = _regex_hits(rows, WAKE_PATTERN)
        self.assertTrue(
            hits,
            "屏保真帧（1280x720，2026-11-28 23:21）在 roi=%r 内必须能读到时钟，实际 rows=%r"
            % (WAKE_ROI, [row.get("text") for row in rows]),
        )
        self.assertGreaterEqual(
            max(float(row.get("score") or 0.0) for row in hits), 0.2,
            "命中分数必须过 pipeline threshold 0.2",
        )

    def test_stage_list_does_not_hit_clock_regex(self):
        rows = _rows(FRAME_STAGE_LIST, WAKE_ROI)
        hits = _regex_hits(rows, WAKE_PATTERN)
        self.assertEqual(
            [row.get("text") for row in hits], [],
            "关卡列表页同一 roi 不许命中时钟正则（否则正常页面会被误判成屏保）",
        )

    def test_fixture_present(self):
        self.assertTrue(FRAME_SCREENSAVER.is_file(), "缺少屏保真帧夹具：%s" % FRAME_SCREENSAVER)
        self.assertGreater(FRAME_SCREENSAVER.stat().st_size, 600_000, "屏保帧夹具疑似占位文件")


if __name__ == "__main__":
    unittest.main(verbosity=2)
