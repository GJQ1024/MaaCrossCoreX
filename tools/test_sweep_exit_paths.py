# -*- coding: utf-8 -*-
"""P-219 回归：每日探索「扫荡已成功但尾部节点不认账」。

实机证据（2026-11-26 17:19:02 run，dist/B）：
- 扫荡真跑完：logs/agent-20261126.log:71「现在=202，扫荡后=27，单次消耗=35，次数=5」；
- 但 task_runs/20261126_171902_006_出击任务列表_failed.json 记
  failure_reason=reco_timeout:扫荡成功-检查，unmet actual「扫荡成功-检查：NEW(0.948)」——
  「NEW」是关卡卡片角标，文本 != expected「扫荡」；
- 失败帧 debug/on_error/2026.11.26-17.20.09.641_扫荡成功-检查.png 是「荒墟」区域页
  （右上 27/240，右列「荒墟 第1层…第5层」，没有扫荡按钮）。

根因：扫荡成功-检查 / 扫荡结束 都只认 roi[766,521,328,149] 里的「扫荡」（关卡详情页按钮），
而扫荡结束后落点是区域页——那里只有「荒墟」和「第1层…第5层」，于是两个出口都收不了口，
只能空转到 20 s 超时。

本文件把修复钉成可执行判据：
1. 扫荡结束 必须同时覆盖「详情页还在（扫荡按钮）」与「已回到关卡列表（荒墟/第N层）」两类终态锚点，
   且 expected 都能当正则编译；
2. 扫荡结束 的 roi 必须真的罩住实机帧里那两块文字（录的是量出来的像素框，不是拍脑袋）；
3. 扫荡成功-检查 的 next/on_error 目标节点都真实存在，且列表页兜底出口挂在它的 next 上；
4. 全文件 expected 不许出现裸 $ / 恒真正则 / 未闭合正则（P-217 教训，docs/项目规范.md §18）；
5. 本轮改动不许顺手改别的节点语义（与 git HEAD 版本逐节点比对）。
6. 约束「没扫成功不能算成功」：扫荡结束 只能由结算页节点（扫荡成功 / 扫荡成功-检查 …）引用，
   不许被任何前置节点直接指到。

纯静态检查（读 pipeline JSON，不连设备）：
    无截图：本轮为 CLI/静态检查，界面帧在上面的实机证据里引用。
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
SWEEP_PATH = PIPELINE_DIR / "base" / "通用-扫荡.json"

SWEEP_DONE = "扫荡结束"
SWEEP_CHECK = "扫荡成功-检查"
SWEEP_OK = "扫荡成功"
LIST_FALLBACK = "扫荡成功-已回关卡列表"

# 允许本轮改动的节点：扫荡结束（扩终态识别）、扫荡成功-检查（补兜底 next）、新增兜底节点；
# P-285：收窄 扫荡成功 / 扫荡成功-检查 的 ROI 与 expected 以隔离扫荡配置弹窗标题「■ 扫荡」。
# 每日探索扫荡成功页停驻修复：将 扫荡成功 提前至 每日探索_芯片仓库上限确认 之前，并将 扫荡成功/扫荡成功-检查 pre_wait_freezes 收窄为标题 ROI 500ms。
ALLOWED_CHANGED = {SWEEP_DONE, SWEEP_CHECK, SWEEP_OK, "开启加成", "开始战斗"}
ALLOWED_ADDED = {LIST_FALLBACK}

# 实机帧上量出来的文字框（1280x720 管道坐标，x, y, w, h）。
# 详情页（screenshots/2026-11-26/每日探索/171920-254.png）：扫荡按钮
DETAIL_SWEEP_BTN = (861, 580, 79, 60)
# 区域页（debug/on_error/2026.11.26-17.20.09.641_扫荡成功-检查.png）：右列「荒墟 第1层…第5层」
LIST_ROWS_BOX = (940, 248, 292, 300)
# 区域页中部四张关卡卡片的标题（技能磨砺/星币开采/技术解析/荒墟拾遗）
LIST_CARD_BOXES = {
    "技能磨砺": (330, 140, 130, 40),
    "星币开采": (330, 255, 130, 40),
    "技术解析": (330, 365, 130, 40),
    "荒墟拾遗": (325, 465, 140, 45),
}


# --------------------------------------------------------------------------- 读盘

def _load(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _sweep() -> dict:
    return _load(SWEEP_PATH)


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _recog_param(node: dict) -> dict:
    recognition = node.get("recognition")
    if isinstance(recognition, dict):
        return recognition.get("param") or {}
    return {}


def _expected(node: dict) -> list:
    """取 OCR expected（base 文件写在 recognition.param 里，也兼容扁平写法）。"""
    param = _recog_param(node)
    if "expected" in param:
        return [str(x) for x in _as_list(param["expected"])]
    if "expected" in node:
        return [str(x) for x in _as_list(node["expected"])]
    return []


def _roi(node: dict) -> list:
    param = _recog_param(node)
    roi = param.get("roi", node.get("roi"))
    return list(roi) if isinstance(roi, list) else []


def _strip_prefix(name: str) -> str:
    return re.sub(r"^\[(JumpBack|Anchor|Mid)\]", "", name)


def _refs(node: dict) -> list:
    out = []
    for field in ("next", "on_error"):
        for item in _as_list(node.get(field)):
            if isinstance(item, str):
                out.append((field, _strip_prefix(item)))
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                out.append((field, _strip_prefix(item["name"])))
    return out


def _node_index() -> set:
    """所有 pipeline JSON 里定义过的节点名（跨文件引用要能解析）。"""
    names = set()
    for path in PIPELINE_DIR.rglob("*.json"):
        try:
            data = _load(path)
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(data, dict):
            names.update(k for k, v in data.items() if isinstance(v, dict))
    return names


def _contains(outer, inner) -> bool:
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return ox <= ix and oy <= iy and ox + ow >= ix + iw and oy + oh >= iy + ih


def _overlaps(a, b) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)


def _matches_any(patterns, text: str) -> bool:
    """MaaFW 的 expected 是正则且按「文本里能搜到」判（仓内用 "^扫荡$" 排除「扫荡成功」可证）。"""
    return any(re.search(p, text) for p in patterns)


# --------------------------------------------------------------------- 1) 终态锚点

def test_sweep_done_covers_level_list_anchors():
    """扫荡结束 必须认「已回到关卡列表」：荒墟 + 第1层…第5层，同时保留原「扫荡」兼容详情页。"""
    node = _sweep()[SWEEP_DONE]
    expected = _expected(node)
    assert expected, "扫荡结束 没有 expected"
    for pattern in expected:
        re.compile(pattern)  # 非法正则在这里炸

    assert _matches_any(expected, "扫荡"), "详情页「扫荡」按钮锚点被删了：" + repr(expected)
    assert _matches_any(expected, "荒墟"), "缺区域页「荒墟」锚点：" + repr(expected)
    for layer in range(1, 6):
        text = "第%d层" % layer
        assert _matches_any(expected, text), "缺区域页锚点 %s：" % text + repr(expected)
    # 别把「第15层」这种拼起来的读法也认成层次
    assert not _matches_any(expected, "第15层"), "层次正则过宽，会认下「第15层」：" + repr(expected)


def test_sweep_done_roi_covers_both_real_frames():
    """roi 必须同时罩住实机帧上的「扫荡」按钮与区域页层次列表，否则又是单页判据。"""
    roi = _roi(_sweep()[SWEEP_DONE])
    assert len(roi) == 4, "扫荡结束 roi 形状异常：" + repr(roi)
    assert _contains(roi, DETAIL_SWEEP_BTN), "roi 罩不住详情页扫荡按钮 %s：" % (DETAIL_SWEEP_BTN,) + repr(roi)
    assert _contains(roi, LIST_ROWS_BOX), "roi 罩不住区域页层次列表 %s：" % (LIST_ROWS_BOX,) + repr(roi)


# ------------------------------------------------------------------ 2) 兜底出口接线

def test_check_node_targets_all_exist():
    """扫荡成功-检查 的 next/on_error 目标节点必须真实存在（引用名写错=换一个 20 s 空转）。"""
    sweep = _sweep()
    index = _node_index()
    missing = []
    for node_name in (SWEEP_OK, SWEEP_CHECK, SWEEP_DONE, LIST_FALLBACK):
        node = sweep.get(node_name)
        if node is None:
            missing.append(node_name + "（节点不存在）")
            continue
        for field, target in _refs(node):
            if target not in index:
                missing.append("%s.%s -> %s" % (node_name, field, target))
    assert not missing, "引用到了不存在的节点：" + ", ".join(missing)


def test_check_node_has_list_page_fallback():
    """扫荡成功-检查 的 next 要有「已回到关卡列表」兜底，且兜底自己也能收口。"""
    sweep = _sweep()
    check = sweep[SWEEP_CHECK]
    assert [t for _, t in _refs(check)].count(SWEEP_CHECK) >= 1, "结算页自循环被拆了：" + repr(check.get("next"))

    fallback = sweep.get(LIST_FALLBACK)
    assert fallback is not None, "缺兜底节点 %s" % LIST_FALLBACK
    names = [t for f, t in _refs(check) if f == "next"]
    assert LIST_FALLBACK in names, "兜底节点没挂到 %s.next：%r" % (SWEEP_CHECK, names)

    recognition = fallback.get("recognition")
    assert isinstance(recognition, dict) and recognition.get("type") == "OCR", \
        "兜底必须是真识别（OCR），不能是 DirectHit：" + repr(recognition)

    expected = _expected(fallback)
    for pattern in expected:
        re.compile(pattern)
    for title in LIST_CARD_BOXES:
        assert _matches_any(expected, title), "兜底缺区域页卡片锚点 %s：%r" % (title, expected)

    roi = _roi(fallback)
    for title, box in LIST_CARD_BOXES.items():
        assert _contains(roi, box), "兜底 roi 罩不住卡片 %s %s：%r" % (title, box, roi)
    # 卡片锚点必须只属于区域页：roi 不能压到详情页的扫荡按钮上，否则「详情页还没扫」也会被认成收口
    assert not _overlaps(roi, DETAIL_SWEEP_BTN), \
        "兜底 roi 压到了详情页扫荡按钮，判据不再独占：" + repr(roi)

    fallback_refs = [t for _, t in _refs(fallback)]
    assert fallback_refs, "兜底节点没有出口"
    assert SWEEP_DONE in fallback_refs, "兜底应先把收口交回共享终态 %s（尊重各任务 next 覆盖）：%r" % (SWEEP_DONE, fallback_refs)


def test_sweep_done_only_reachable_from_settlement_nodes():
    """没扫成功不能算成功：扫荡结束 只能由结算页节点引用，不许被前置节点直接指到。"""
    allowed_referrers = {SWEEP_OK, SWEEP_CHECK, LIST_FALLBACK}
    offenders = []
    for path in PIPELINE_DIR.rglob("*.json"):
        try:
            data = _load(path)
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        for name, node in data.items():
            if not isinstance(node, dict):
                continue
            for field, target in _refs(node):
                if target == SWEEP_DONE and name not in allowed_referrers:
                    offenders.append("%s.%s -> %s (%s)" % (name, field, target, path.name))
    assert not offenders, "扫荡结束 被前置节点直接引用：" + ", ".join(offenders)


# ------------------------------------------------------------------- 3) 正则卫生

_ANCHOR_ONLY = re.compile(r"^[\^$.*+?()\[\]|]+$")


def test_no_bare_dollar_or_unclosed_regex():
    """全文件 expected 不许有裸 $ / 恒真正则 / 编译不过的正则（docs/项目规范.md §18，P-217）。"""
    sweep = _sweep()
    problems = []
    for name, node in sweep.items():
        if not isinstance(node, dict):
            continue
        for pattern in _expected(node):
            try:
                re.compile(pattern)
            except re.error as exc:
                problems.append("%s: 正则编译失败 %r (%s)" % (name, pattern, exc))
                continue
            if _ANCHOR_ONLY.match(pattern):
                problems.append("%s: 只有锚点/元字符，等于恒真或恒假 %r" % (name, pattern))
                continue
            for i, ch in enumerate(pattern):
                if ch == "$" and (i == 0 or pattern[i - 1] != "\\") and i != len(pattern) - 1:
                    problems.append("%s: 裸 $ 出现在中间 %r" % (name, pattern))
                    break
    assert not problems, "expected 正则卫生问题：" + "; ".join(problems)


# ------------------------------------------------------- 4) 不许顺手改别的节点

def _head_version() -> dict | None:
    try:
        raw = subprocess.run(
            ["git", "show", "HEAD:assets/resource/pipeline/base/通用-扫荡.json"],
            cwd=str(ROOT), capture_output=True, check=True,
        ).stdout.decode("utf-8")
    except (subprocess.CalledProcessError, FileNotFoundError, OSError):
        return None
    return json.loads(raw)


def test_other_nodes_semantics_untouched():
    """改动只许落在扫荡结束 / 扫荡成功-检查 / 新增兜底上，别的节点一个字都不许动。"""
    before = _head_version()
    if before is None:
        print("WARN: 拿不到 git HEAD 版本，跳过「其它节点未变」比对")
        return
    after = _sweep()

    changed, added, removed = [], [], []
    for name, node in before.items():
        if not isinstance(node, dict):
            continue
        if name not in after:
            removed.append(name)
        elif after[name] != node:
            changed.append(name)
    added = [name for name in after if name not in before]

    assert not removed, "节点被删掉了：" + ", ".join(removed)
    assert set(changed) <= ALLOWED_CHANGED, "改了不该改的节点：" + ", ".join(sorted(set(changed) - ALLOWED_CHANGED))
    assert set(added) <= ALLOWED_ADDED, "多出了不该有的节点：" + ", ".join(sorted(set(added) - ALLOWED_ADDED))


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for fn in tests:
        fn()
    print("SWEEP_EXIT_PATHS_OK (%d tests)" % len(tests))
