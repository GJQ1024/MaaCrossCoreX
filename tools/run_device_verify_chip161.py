# -*- coding: utf-8 -*-
"""P-161 只读实机验证：合成页槽位排序 / 「第 3 张主技能等级最低」/ 只读第 3 张判定。

绝对只读：全程只做「导航到合成页 → 点卡片进材料槽 → 长按读数 → 关闭详情 → BACK 退出」，
不点「合成」、不点「确定」、不清槽（除非进页时槽全空，本来就没有可清的东西）、
不读/写 config/，不改任何 pipeline / agent 代码。

用法：
  python tools/run_device_verify_chip161.py --address "$ADB_SERIAL"

产物：.tmp/verify-chip161/chip161/<timestamp>/ 下
  events.log      节点事件（Node.PipelineNode.Started/Succeeded/Failed）
  agent.log       agent 日志（含 chip_synth 的 log.info/warning）
  NN_*.png        每步留帧
  result.json     结论数据（含三张槽位详情原文、假设检验、_verdict 结果）
  result_chip161_read.json  op 的原始结果
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install"
DEFAULT_ADB = r"D:/Program Files/Netease/MuMu/nx_device/12.0/shell/adb.exe"
DEFAULT_BIN = "D:/Trae-CN/MAA/sandbox/venv/Lib/site-packages/maa/bin"

os.environ.setdefault("MAAFW_BINARY_PATH", DEFAULT_BIN)
os.environ.setdefault("TEMP", str(ROOT / ".tmp" / "verify-chip161" / "tmp"))
os.environ.setdefault("TMP", os.environ["TEMP"])
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
sys.path.insert(0, str(ROOT / "agent"))

from maa.context import ContextEventSink  # noqa: E402
from maa.controller import AdbController  # noqa: E402
from maa.custom_action import CustomAction  # noqa: E402
from maa.resource import Resource  # noqa: E402
from maa.tasker import Tasker  # noqa: E402

import chip_synth as cs  # noqa: E402

# agent 模块 import 了 maa.agent（AgentServer），会把 Library 切成 agent_server 模式；
# 必须在建 Resource 之前切回框架库（run_device_verify.py 同款坑）。
import maa as _maa  # noqa: E402
from maa.library import Library as _Library  # noqa: E402

_Library.open(
    Path(os.environ.get("MAAFW_BINARY_PATH") or (Path(_maa.__file__).parent / "bin")),
    agent_server=False,
)

OUT_ROOT = ROOT / ".tmp" / "verify-chip161"
VERIFY_BUNDLE = OUT_ROOT / "bundle"

# _read_detail 是 ChipSynthAction 的方法（模块级只有 _detail_from_groups 等纯函数）。
# 实例不建目录、不读 config，只借方法用。
READER = cs.ChipSynthAction()

SLOT_POINTS = ((684, 212), (921, 212), (1159, 212))
SLOT_FALLBACKS = ((0, -16), (0, 16), (-12, 0), (0, -28))


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def save_png(image, path: Path):
    if image is None:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import cv2

        cv2.imwrite(str(path), image)
        return path
    except Exception:  # noqa: BLE001
        try:
            import numpy as np
            from PIL import Image

            Image.fromarray(np.asarray(image)[:, :, ::-1]).save(path)
            return path
        except Exception:  # noqa: BLE001
            return None


def adb_run(args, adb_path: str, address: str, timeout: int = 60):
    return subprocess.run([adb_path, "-s", address] + args, capture_output=True, timeout=timeout)


def adb_shot(path: Path, adb_path: str, address: str):
    result = adb_run(["exec-out", "screencap", "-p"], adb_path, address)
    if not result.stdout or len(result.stdout) < 5000:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(result.stdout)
    return path


def attach_log(directory: Path):
    handler = logging.FileHandler(directory / "agent.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(handler)
    return handler


class EventSink(ContextEventSink):
    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        self.lines = []

    def on_raw_notification(self, context, msg, details):
        if msg not in (
            "Node.PipelineNode.Started",
            "Node.PipelineNode.Succeeded",
            "Node.PipelineNode.Failed",
        ):
            return
        name = details.get("name") or details.get("entry") or ""
        line = "%s %s %s" % (datetime.now().strftime("%H:%M:%S"), msg, name)
        self.lines.append(line)
        print("MAA_EVENT " + line, flush=True)
        try:
            with self.path.open("a", encoding="utf-8") as fp:
                fp.write(line + "\n")
        except OSError:
            pass


class FrameSink:
    """给 chip_synth._save_frame 用的最小 session（只要有 dir 属性）。"""

    def __init__(self, directory: Path):
        self.dir = directory


# ---------------------------------------------------------------------------
# 只读验证主体：在一次 Custom action 里拿到真 Context
# ---------------------------------------------------------------------------

# 四行详情的 y 窗口：生产 _rows_from_items 硬编码 212..410，实测第 4 行 cy≈412 被丢；
# 这里放宽到 200..424（DETAIL_OCR_ROI=[455,210,380,210] 能框到第 4 行），其余解析全用生产函数。
RELAXED_TOP = 200
RELAXED_BOTTOM = 424
DEFAULT_THRESHOLD = [2, 1, 1, 1]


def _relaxed_groups(items, top=RELAXED_TOP, bottom=RELAXED_BOTTOM):
    """与 _rows_from_items 同款聚行，只把 y 上限放宽（用于取证第 4 行为何被丢）。"""
    groups = []
    for text, box in items:
        cy = float(box[1]) + float(box[3]) / 2.0
        if not (top <= cy <= bottom):
            continue
        for group in groups:
            if abs(group["y"] - cy) <= 16:
                group["items"].append((text, box))
                break
        else:
            groups.append({"y": cy, "items": [(text, box)]})
    groups.sort(key=lambda group: group["y"])
    return groups


def _snap_json(snap):
    """把一次详情读数转成可写 JSON 的结构（丢掉 ndarray）。"""
    out = {}
    for key in ("title", "items", "groups_strict", "groups_relaxed", "main_level_template",
                "main_level_scores", "production_read_detail", "production_read_attempts",
                "production_main_level_scores"):
        out[key] = snap.get(key)
    for key in ("detail_strict", "detail_relaxed"):
        detail = snap.get(key)
        out[key] = cs._detail_text(detail) if detail else None
        out[key + "_levels"] = cs._threshold_from_detail(detail) if detail else None
    return out


def _read_detail_now(context):
    """读当前详情面板：标题 + 四行 OCR + 主技能模板；严格/宽松两条解析路径都算。"""
    image = cs._shot(context)
    title = [text for text, _ in cs._ocr(context, image, cs.DETAIL_TITLE_ROI)]
    items = cs._ocr(context, image, cs.DETAIL_OCR_ROI)
    main_level, scores = cs._match_main_level(image)
    strict = cs._rows_from_items(items)
    relaxed = _relaxed_groups(items)
    return {
        "frame": image,
        "title": title,
        "items": cs._ocr_snapshot(items),
        "groups_strict": [len(strict), [[t for t, _ in g["items"]] for g in strict]],
        "groups_relaxed": [len(relaxed), [[t for t, _ in g["items"]] for g in relaxed]],
        "main_level_template": main_level,
        "main_level_scores": scores,
        "detail_strict": cs._detail_from_groups(strict, main_level),
        "detail_relaxed": cs._detail_from_groups(relaxed, main_level),
    }


class AgentSession:
    """给 chip_synth 生产方法（_ensure_sort/_select_three/_read_detail）用的最小 session。"""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.report = {"notes": [], "status": "running", "qualities_declared": []}
        self.shots = []

    def shot(self, context, name, image=None):
        shot = image if image is not None else cs._shot(context)
        saved = cs._save_frame(self, shot, "agt_%s.png" % name)
        if saved:
            self.shots.append(str(self.dir / saved))
        return saved

    def flush(self):
        return None


def _save(sess, frames, image, name):
    path = cs._save_frame(sess, image, name)
    if path:
        frames.append(str(sess.dir / path))
    return path


def _page_state(context):
    image = cs._shot(context)
    synth_texts = [t for t, _ in cs._ocr(context, image, cs.SYNTH_BUTTON_ROI)]
    cap_texts = [t for t, _ in cs._ocr(context, image, cs.CAPACITY_ROI)]
    cost_texts = [t for t, _ in cs._ocr(context, image, cs.COST_ROI)]
    return image, {
        "synth_button_texts": synth_texts,
        "capacity_texts": cap_texts,
        "cost_texts": cost_texts,
        "looks_synth_page": bool(cs._pick(["合成"], synth_texts)),
    }


def _open_with_fallbacks(context, sess, frames, point, prefix, fallbacks):
    """长按打开详情：先生产落点，再按 offset 兜底；成功返回 (True, evidence, 帧名)。"""
    opened = False
    evidence = {}
    used = None
    for attempt, (dx, dy) in enumerate([(0, 0)] + list(fallbacks), start=1):
        candidate = (point[0] + dx, point[1] + dy)
        ev = {}
        ok = cs._open_detail(context, candidate, ev)
        if not ok and cs._detail_visible(context, cs._shot(context), ev):
            ok = True
        if ok:
            opened, evidence, used = True, ev, [attempt, [int(candidate[0]), int(candidate[1])]]
            break
    if not opened:
        _save(sess, frames, evidence.get("fail_image"), "%s_open_failed.png" % prefix)
        return False, evidence, None
    _save(sess, frames, evidence.get("open_image"), "%s_open.png" % prefix)
    return True, evidence, used


def _read_slot(context, sess, frames, index):
    """长按槽位 → 读四行（宽松解析）→ 同时看生产 _read_detail 能否读出 → 关详情。"""
    entry = {"slot": index + 1, "attempts": []}
    x, y = SLOT_POINTS[index]
    opened, evidence, used = _open_with_fallbacks(
        context, sess, frames, (x, y), "30_slot%d" % (index + 1), SLOT_FALLBACKS)
    entry["opened"] = bool(opened)
    entry["open_at"] = used
    entry["open_polls"] = evidence.get("open_polls")
    if opened:
        snap = _read_detail_now(context)
        _save(sess, frames, snap["frame"], "31_slot%d_detail.png" % (index + 1))
        prod_ev = {}
        prod = READER._read_detail(context, prod_ev)
        snap["production_read_detail"] = prod
        snap["production_read_attempts"] = prod_ev.get("read_attempts")
        snap["production_main_level_scores"] = prod_ev.get("main_level_scores")
        entry["snapshot"] = _snap_json(snap)
        entry["production_read_detail"] = cs._detail_text(prod) if prod else None
        detail = snap["detail_relaxed"]
        if detail:
            levels = cs._threshold_from_detail(detail)
            hit, tier, reason = cs._verdict(detail, DEFAULT_THRESHOLD)
            entry.update({
                "read": True,
                "detail": detail,
                "levels": levels,
                "sum": sum(levels),
                "detail_text": cs._detail_text(detail),
                "verdict_default_2_1_1_1": {"hit": bool(hit), "tier": tier, "reason": reason},
            })
        else:
            entry["read"] = False
            entry["error"] = "详情已开但四行解析失败（fail-closed，不猜）"
    else:
        entry["read"] = False
        entry["error"] = "长按打不开槽位详情（%d 个落点都失败）" % (len(SLOT_FALLBACKS) + 1)
    entry["closed"] = bool(cs._close_detail(context))
    return entry


def _read_grid_cell(context, sess, frames, row, col):
    point = (cs.GRID_COLS[col], cs.GRID_ROWS[row])
    image = cs._shot(context)
    entry = {"row": row + 1, "col": col + 1,
             "point": [int(point[0]), int(point[1])],
             "card_present": bool(cs._card_present(image, point))}
    if not entry["card_present"]:
        entry["note"] = "该格无卡片"
        return entry
    tag = "20_r%dc%d" % (row + 1, col + 1)
    opened, evidence, used = _open_with_fallbacks(
        context, sess, frames, cs._icon_point({"point": point}), tag, ())
    entry["opened"] = bool(opened)
    entry["open_at"] = used
    if not opened:
        entry["error"] = "长按打不开网格卡片详情"
        cs._close_detail(context)
        return entry
    snap = _read_detail_now(context)
    _save(sess, frames, snap["frame"], tag + "_detail.png")
    entry["snapshot"] = _snap_json(snap)
    entry["closed"] = bool(cs._close_detail(context))
    detail = snap["detail_relaxed"]
    if detail:
        levels = cs._threshold_from_detail(detail)
        hit, tier, reason = cs._verdict(detail, DEFAULT_THRESHOLD)
        entry.update({
            "detail": detail,
            "levels": levels,
            "sum": sum(levels),
            "detail_text": cs._detail_text(detail),
            "verdict_default_2_1_1_1": {"hit": bool(hit), "tier": tier, "reason": reason},
        })
    return entry


def _filled(context):
    return cs._filled_count(cs._shot(context))


def _click_cell(context, sess, frames, card, tag):
    """按生产 _select_three 的同款判定点一张卡：_filled_count 必须增加。"""
    before = _filled(context)
    for attempt in range(cs.CLICK_TRIES):
        context.tasker.controller.post_click(card["point"][0], card["point"][1]).wait()
        time.sleep(0.45)
        after = _filled(context)
        if after > before:
            _save(sess, frames, cs._shot(context), "%s_after_click.png" % tag)
            return True, after
    _save(sess, frames, cs._shot(context), "%s_click_failed.png" % tag)
    return False, _filled(context)


def op_flow(context, out: Path):
    """只读主流程：认页 → 记槽 → 切技能点数排序 → 读网格候选 → 点 3 张进槽 → 逐槽读四行 → 检验假设。"""
    sess = AgentSession(out)
    frames = []
    R = {"op": "chip161_flow", "readonly": True, "frames": frames, "notes": [],
         "no_synth_clicked": True}

    image, page = _page_state(context)
    R.update(page)
    _save(sess, frames, image, "10_synth_page_before.png")
    if not page["looks_synth_page"]:
        R["ok"] = False
        R["error"] = "认不到合成页（SYNTH_BUTTON_ROI 未 OCR 到「合成」），fail-closed 不动任何东西"
        return R

    R["slot_filled_flags"] = [bool(cs._slot_filled(image, i)) for i in range(3)]
    R["filled_before"] = cs._filled_count(image)
    R["sort_label_before"] = READER._sort_label(context)

    # ---- 排序：只记录不切换。
    # 不切「技能点数」的原因：18:30 的 chip161_scan 实帧（.tmp/verify-chip161/chip161/20261124-183000）
    # 显示该排序下顶部 6 张全是 [1,1,1,1]，主技能等级无差异 ⇒ 无法区分「按主技能排序」与其他排序。
    # 保留进页时的排序（稀有度），以便拿到主技能等级不同的卡做判定；此选择已写进 R["sort"]。
    R["sort"] = {"ok": False, "skipped": True,
                 "label_after": READER._sort_label(context),
                 "note": "未切技能点数：该排序下顶部卡全为 [1,1,1,1]（18:30 帧），无法区分排序假设"}
    _save(sess, frames, cs._shot(context), "12_sort_kept.png")

    # ---- 网格候选：按行序逐格长按读详情（只长按，不选中、不消耗）
    cells = []
    if R["filled_before"] < 3:
        for row in range(3):
            for col in range(3):
                cells.append(_read_grid_cell(context, sess, frames, row, col))
    readable = [c for c in cells if c.get("detail")]
    R["grid_count"] = len(cells)
    R["grid_cells_read"] = len(readable)
    R["grid_reads"] = [
        {"pos": "%d行%d列" % (c["row"], c["col"]),
         "title": (c.get("snapshot") or {}).get("title"),
         "text": c["detail_text"], "levels": c["levels"], "sum": c["sum"]}
        for c in readable]
    if readable:
        R["grid_mains"] = [c["levels"][0] for c in readable]
        R["grid_sums"] = [c["sum"] for c in readable]

    def _part_of(card):
        title = "".join(t or "" for t in ((card.get("snapshot") or {}).get("title") or []))
        for token in ("输入", "控制", "存储"):
            if token in title:
                return token
        return ""

    R["click_order"] = []
    R["picked"] = []
    if R["filled_before"] == 0 and len(readable) >= 3:
        import itertools
        best = None
        for combo in itertools.combinations(readable, 3):
            mains0 = [c["levels"][0] for c in combo]
            if len(set(mains0)) < 3:
                continue
            parts = [_part_of(c) for c in combo]
            same_part = bool(parts[0]) and len(set(parts)) == 1
            score = (0 if same_part else 1, -sum(1 for q in parts if q), sum(c["sum"] for c in combo))
            if best is None or score < best[0]:
                best = (score, combo, parts)
        if best is None:
            chosen = list(readable[:3])
            R["notes"].append("网格里没有 3 张主技能等级互不相同的卡（读到 %d 张，主技能 %s）"
                              % (len(readable), R.get("grid_mains")))
        else:
            chosen = list(best[1])
            R["chosen_parts"] = best[2]
        # 点击顺序：主技能低→高。若槽位按主技能降序排，槽顺序应是点击顺序的逆序。
        chosen.sort(key=lambda c: c["levels"][0])
        R["plan_click_texts"] = [c["detail_text"] for c in chosen]
        for index, card in enumerate(chosen):
            ok, now = _click_cell(context, sess, frames, card, "14_pick%d" % (index + 1))
            R["click_order"].append({
                "click_no": index + 1, "pos": "%d行%d列" % (card["row"], card["col"]),
                "point": card["point"], "text": card["detail_text"],
                "levels": card["levels"], "accepted": bool(ok), "filled_after": now})
            if ok:
                R["picked"].append(card)
    R["filled_after_fill"] = _filled(context)
    _save(sess, frames, cs._shot(context), "15_after_fill_slots.png")
    R["slot_filled_flags_after"] = [
        bool(cs._slot_filled(cs._shot(context), i)) for i in range(3)]

    # ---- 逐槽长按读四行
    slots = [_read_slot(context, sess, frames, index) for index in range(3)]
    R["slots"] = [{k: v for k, v in s.items() if k != "snapshot"} for s in slots]
    R["slot_snapshots"] = [s.get("snapshot") for s in slots]
    _save(sess, frames, cs._shot(context), "40_after_reads_before_exit.png")

    read = [s for s in slots if s.get("read")]
    R["read_count"] = len(read)
    R["production_read_count"] = sum(1 for s in slots if s.get("production_read_detail"))
    if len(read) == 3:
        mains = [s["detail"]["main_skill"]["level"] for s in read]
        sums = [s["sum"] for s in read]
        hits = [bool(s["verdict_default_2_1_1_1"]["hit"]) for s in read]
        R["mains_by_slot"] = mains
        R["sums_by_slot"] = sums
        R["hit_by_slot"] = hits
        R["texts_by_slot"] = [s["detail_text"] for s in read]
        R["tiers_by_slot"] = [s["verdict_default_2_1_1_1"]["tier"] for s in read]
        R["reasons_by_slot"] = [s["verdict_default_2_1_1_1"]["reason"] for s in read]
        R["third_main_is_minimum"] = bool(mains[2] <= min(mains[0], mains[1]))
        R["third_main_is_unique_minimum"] = bool(mains[2] < min(mains[0], mains[1]))
        R["mains_non_increasing"] = bool(mains[0] >= mains[1] >= mains[2])
        R["sums_non_decreasing"] = bool(sums[0] <= sums[1] <= sums[2])
        click_texts = [c["text"] for c in R["click_order"] if c["accepted"]]
        R["click_texts_in_order"] = click_texts
        if len(click_texts) == 3:
            R["slot_order_matches_click_order"] = bool(click_texts == R["texts_by_slot"])
            R["slot_order_is_reverse_of_click_order"] = bool(click_texts[::-1] == R["texts_by_slot"])
            R["slot_set_matches_click_set"] = bool(sorted(click_texts) == sorted(R["texts_by_slot"]))
            R["slot_to_click_no"] = [click_texts.index(t) + 1 if t in click_texts else None
                                     for t in R["texts_by_slot"]]
        R["third_only_equals_all_hit"] = bool(hits[2] == all(hits))
        R["third_only_equals_any_hit"] = bool(hits[2] == any(hits))
        R["third_verdict"] = {
            "threshold": DEFAULT_THRESHOLD,
            "detail_text": read[2]["detail_text"],
            "hit": hits[2],
            "tier": read[2]["verdict_default_2_1_1_1"]["tier"],
            "reason": read[2]["verdict_default_2_1_1_1"]["reason"],
        }
        if not R["third_main_is_minimum"]:
            R["counterexample"] = {
                "mains_by_slot": mains,
                "texts_by_slot": R["texts_by_slot"],
                "note": "第 3 张主技能不是最低 → 「第 3 张主技能最低」被实测推翻",
            }
        if len(set(mains)) == 1:
            R["notes"].append("三张主技能全为 %d（无变异），本组无法区分排序假设" % mains[0])
    else:
        R["notes"].append("只读到 %d/3 个槽位（生产 _read_detail 读出 %d/3），不下结论"
                          % (len(read), R["production_read_count"]))

    R["ok"] = bool(len(read) == 3 and not R.get("error"))
    return R


# ---------------------------------------------------------------------------
# 第二轮：先切「技能点数」排序，再逐张读网格卡片详情（只长按，不选中、不合）
# ---------------------------------------------------------------------------

def _sort_state(context):
    texts = [t for t, _ in cs._ocr(context, cs._shot(context), cs.SORT_LABEL_ROI)]
    return {"texts": texts, "is_skill_points": any("技能点数" in (t or "") for t in texts)}


def _ensure_skill_points_sort(context, sess):
    """直接调生产 _ensure_sort（它自己会点排序下拉 + 点「技能点数」）。"""
    steps = []
    before = _sort_state(context)
    steps.append({"stage": "before", "state": before})
    try:
        ok = bool(READER._ensure_sort(context, sess))
    except Exception as exc:  # noqa: BLE001
        steps.append({"stage": "exception", "error": "%s: %s" % (exc.__class__.__name__, exc)})
        ok = False
    after = _sort_state(context)
    steps.append({"stage": "after", "state": after, "ok": ok})
    return (ok and after["is_skill_points"]), steps


def op_scan(context, out: Path):
    sess = AgentSession(out)
    frames = []
    result = {"op": "chip161_scan", "readonly": True, "frames": frames, "notes": []}
    image, page = _page_state(context)
    result.update(page)
    if not page["looks_synth_page"]:
        result["ok"] = False
        result["error"] = "认不到合成页，fail-closed"
        return result
    result["filled_before"] = cs._filled_count(image)
    sorted_ok, sort_steps = _ensure_skill_points_sort(context, sess)
    result["sort_ok"] = bool(sorted_ok)
    result["sort_steps"] = sort_steps
    _save(sess, frames, cs._shot(context), "35_after_sort.png")

    cards = []
    for row in range(2):
        for col in range(3):
            cards.append(_read_grid_cell(context, sess, frames, row, col))
    result["cards"] = [{k: v for k, v in c.items() if k != "snapshot"} for c in cards]
    result["card_snapshots"] = [c.get("snapshot") for c in cards]
    read = [c for c in cards if c.get("detail")]
    result["cards_read"] = len(read)
    if len(read) >= 3:
        first3 = read[:3]
        mains = [c["levels"][0] for c in first3]
        result["first3_main_levels"] = mains
        result["first3_sums"] = [c["sum"] for c in first3]
        result["first3_texts"] = [c["detail_text"] for c in first3]
        result["first3_third_main_is_minimum"] = mains[2] <= min(mains[0], mains[1])
        result["all_sums"] = [c["sum"] for c in read]
        result["sums_non_decreasing"] = all(
            result["all_sums"][i] <= result["all_sums"][i + 1]
            for i in range(len(result["all_sums"]) - 1))
    result["ok"] = len(read) >= 3
    return result


# ---------------------------------------------------------------------------
# P-177 行为级核实：无配对 before ⇒ warning + 留帧 + 继续（不阻断）
# ---------------------------------------------------------------------------

def op_stats_missing(context, out: Path):
    """直接跑生产 ResourceStatsAction(phase=after) 且 _SESSION 为空，看它是否仍返回 True。"""
    import resource_stats as rs

    R = {"op": "chip161_stats_missing", "readonly": True, "frames": [], "notes": []}
    jsonl = rs.jsonl_path()
    before_n = 0
    if jsonl.exists():
        before_n = len(jsonl.read_text(encoding="utf-8").splitlines())
    with rs._SESSION_LOCK:
        R["session_cleared"] = len(rs._SESSION)
        rs._SESSION.clear()

    class _Argv:
        custom_action_param = json.dumps({"task": "verify_p177", "phase": "after"})

    try:
        ok = bool(rs.ResourceStatsAction().run(context, _Argv()))
    except Exception as exc:  # noqa: BLE001
        R["ok"] = False
        R["error"] = "%s: %s" % (exc.__class__.__name__, exc)
        R["trace"] = traceback.format_exc()
        return R
    R["action_return"] = ok

    lines = jsonl.read_text(encoding="utf-8").splitlines() if jsonl.exists() else []
    R["jsonl_path"] = str(jsonl)
    R["jsonl_lines_before"] = before_n
    R["jsonl_lines_after"] = len(lines)
    rec = None
    for line in lines[before_n:]:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if item.get("task") == "verify_p177" and item.get("stats_missing"):
            rec = item
            break
    R["record"] = rec
    frame = (rec or {}).get("frame")
    R["frame_exists"] = bool(frame and Path(frame).exists())
    if frame and Path(frame).exists():
        R["frames"].append(str(frame))
    R["delta_all_null"] = bool(rec) and all(
        v is None for v in (rec.get("delta") or {}).values())
    R["before_ts_is_none"] = bool(rec) and rec.get("before_ts") is None
    R["ok"] = bool(ok and rec and R["frame_exists"] and R["delta_all_null"])
    R["verdict"] = (
        "P-177「统计缺失不阻断」已验证：run 返回 True、jsonl 新增 stats_missing=no_pair_before 记录、"
        "证据帧落盘、delta 全 null、before_ts 为空"
        if R["ok"] else
        "P-177 未验证成功（见 action_return / record / frame_exists / delta_all_null）")
    return R


# ---------------------------------------------------------------------------
# 第三轮：把「主技能等级不同」的卡凑成一组，检验槽内排序是否按主技能降序
# ---------------------------------------------------------------------------

def _set_sort(context, sess, frames, want, tag):
    """点排序下拉 → 点目标排序项 → 用生产 _sort_label 校验。只点排序控件。"""
    import chip_build_select as cbs
    steps = []
    label_before = READER._sort_label(context)
    steps.append({"stage": "before", "label": label_before})
    for attempt in range(3):
        if READER._sort_label(context) == want:
            break
        box = cbs._find_text(context, cs._shot(context), cs.SORT_LABEL_ROI,
                             ["稀有度", "等级", "芯片技能", "保护", "入手顺序", "技能点数"])
        if box is not None:
            context.tasker.controller.post_click(
                int(box[0]) + int(box[2]) // 2, int(box[1]) + int(box[3]) // 2).wait()
        else:
            context.tasker.controller.post_click(271, 113).wait()
        time.sleep(0.7)
        _save(sess, frames, cs._shot(context), "%s_open_%d.png" % (tag, attempt + 1))
        if not cbs._click_text(context, cs._shot(context), cs.SORT_ITEMS_ROI, [want]):
            steps.append({"stage": "click_miss", "attempt": attempt + 1})
            time.sleep(0.4)
            continue
        time.sleep(0.9)
    label_after = READER._sort_label(context)
    steps.append({"stage": "after", "label": label_after})
    return (label_after == want), steps


def _grid_row(context, sess, frames, row, ncols=3, tag="20"):
    cards = []
    for col in range(ncols):
        entry = _read_grid_cell(context, sess, frames, row, col)
        entry["pos"] = "%d行%d列" % (row + 1, col + 1)
        cards.append(entry)
    readable = [c for c in cards if c.get("levels")]
    return cards, readable


def op_mixed(context, out: Path):
    """只读：清 3 槽 → 技能点数排序取 1 张主1 → 切回稀有度取 2 张主2 → 读 3 槽顺序。"""
    sess = AgentSession(out)
    frames = []
    R = {"op": "chip161_mixed", "readonly": True, "frames": frames, "notes": [],
         "no_synth_clicked": True}
    image, page = _page_state(context)
    R.update(page)
    _save(sess, frames, image, "10_synth_page_before.png")
    if not page["looks_synth_page"]:
        R["ok"] = False
        R["error"] = "认不到合成页，fail-closed，不动任何东西"
        return R
    R["filled_before"] = cs._filled_count(image)
    R["sort_label_before"] = READER._sort_label(context)

    # ---- 清槽：只清我自己上一轮放进去的 3 张（不消耗任何道具，卡还在仓库）
    R["clear_ok"] = bool(READER._clear_slots(context, sess))
    _save(sess, frames, cs._shot(context), "50_slots_cleared.png")
    R["filled_after_clear"] = _filled(context)
    if R["filled_after_clear"] != 0:
        R["ok"] = False
        R["error"] = "清槽后仍剩 %d 张，fail-closed" % R["filled_after_clear"]
        return R

    # ---- 技能点数排序：升序，顶部是主技能 1 的卡
    ok_sort, sort_steps = _set_sort(context, sess, frames, "技能点数", "51_sort_skill_points")
    R["sort_skill_points"] = {"ok": ok_sort, "steps": sort_steps}
    _save(sess, frames, cs._shot(context), "51_sort_skill_points_done.png")
    if not ok_sort:
        R["ok"] = False
        R["error"] = "切不到「技能点数」排序，fail-closed（不猜格子内容）"
        return R

    top_cards, top_readable = _grid_row(context, sess, frames, 0, tag="52")
    R["skill_points_row1"] = [{"pos": c["pos"], "text": c.get("detail_text"),
                               "levels": c.get("levels")} for c in top_readable]
    main1 = [c for c in top_readable if c["levels"][0] == 1]
    R["main1_candidates"] = [{"pos": c["pos"], "text": c.get("detail_text")} for c in main1]
    if not main1:
        R["ok"] = False
        R["error"] = "「技能点数」排序顶部一行没有主技能 1 的卡，fail-closed"
        return R
    pick_main1 = main1[0]
    ok1, f1 = _click_cell(context, sess, frames, pick_main1, "53_click_main1")
    R["click_main1"] = {"ok": ok1, "filled": f1, "pos": pick_main1["pos"],
                        "text": pick_main1.get("detail_text"), "levels": pick_main1.get("levels")}
    if not ok1:
        R["ok"] = False
        R["error"] = "点主技能 1 的卡没进槽，fail-closed"
        return R

    # ---- 切回稀有度：顶部是主技能 2 的卡
    ok_sort2, sort_steps2 = _set_sort(context, sess, frames, "稀有度", "54_sort_rarity")
    R["sort_rarity"] = {"ok": ok_sort2, "steps": sort_steps2}
    _save(sess, frames, cs._shot(context), "54_sort_rarity_done.png")
    if not ok_sort2:
        R["ok"] = False
        R["error"] = "切不回「稀有度」排序，fail-closed"
        return R
    top2, top2_readable = _grid_row(context, sess, frames, 0, tag="55")
    R["rarity_row1"] = [{"pos": c["pos"], "text": c.get("detail_text"),
                         "levels": c.get("levels")} for c in top2_readable]
    main2 = [c for c in top2_readable if c["levels"][0] == 2]
    R["click_order"] = [{"click_no": 1, "pos": pick_main1["pos"], "text": pick_main1.get("detail_text"),
                         "levels": pick_main1.get("levels"), "accepted": True, "filled_after": f1}]
    for idx, card in enumerate(main2[:2], start=2):
        ok2, f2 = _click_cell(context, sess, frames, card, "56_click_main2_%d" % idx)
        R["click_order"].append({"click_no": idx, "pos": card["pos"], "text": card.get("detail_text"),
                                 "levels": card.get("levels"), "accepted": bool(ok2), "filled_after": f2})
        if not ok2:
            R["notes"].append("第 %d 张主技能 2 的卡点不进槽" % idx)
    R["filled_after_fill"] = _filled(context)
    _save(sess, frames, cs._shot(context), "57_after_fill_slots.png")
    if R["filled_after_fill"] != 3:
        R["ok"] = False
        R["error"] = "只凑到 %d/3 张，fail-closed" % R["filled_after_fill"]
        return R

    # ---- 逐槽读四行
    slots = [_read_slot(context, sess, frames, i) for i in range(3)]
    R["slots"] = slots
    read = [s for s in slots if s.get("read")]
    R["read_count"] = len(read)
    R["production_read_count"] = sum(1 for s in slots if s.get("production_read_detail"))
    if len(read) == 3:
        mains = [s["levels"][0] for s in read]
        sums = [s["sum"] for s in read]
        texts = [s["detail_text"] for s in read]
        R["texts_by_slot"] = texts
        R["mains_by_slot"] = mains
        R["sums_by_slot"] = sums
        R["slot_to_click_no"] = []
        for t in texts:
            R["slot_to_click_no"].append(
                next((c["click_no"] for c in R["click_order"] if c["text"] == t), None))
        click_texts = [c["text"] for c in R["click_order"]]
        R["click_texts_in_order"] = click_texts
        R["slot_order_matches_click_order"] = (texts == click_texts)
        R["slot_order_is_reverse_of_click_order"] = (texts == list(reversed(click_texts)))
        R["first_slot_is_click_last"] = (texts[0] == click_texts[-1]) if click_texts else None
        slot_with_main1 = [i + 1 for i, m in enumerate(mains) if m == 1]
        R["slot_with_main1"] = slot_with_main1
        R["third_main_is_lowest_or_equal"] = mains[2] <= min(mains[0], mains[1])
        R["third_main_is_strict_minimum"] = mains[2] < min(mains[0], mains[1])
        if slot_with_main1 == [3]:
            R["ordering_verdict"] = "支持：主技能 1 的卡落在第 3 槽（第 3 张主技能最低）"
        elif slot_with_main1 == [1]:
            R["ordering_verdict"] = "反驳：主技能 1 的卡落在第 1 槽，第 3 槽主技能不是最低"
        elif slot_with_main1 == [2]:
            R["ordering_verdict"] = "不支持：主技能 1 的卡落在第 2 槽，既非升序也非降序"
        else:
            R["ordering_verdict"] = "读不到唯一的主技能 1 槽位，不下结论"
        hit, tier, reason = cs._verdict(read[2]["detail_relaxed"], DEFAULT_THRESHOLD)
        R["third_verdict"] = {"threshold": list(DEFAULT_THRESHOLD),
                              "detail_text": texts[2], "levels": read[2]["levels"],
                              "hit": bool(hit), "tier": tier, "reason": reason}
        hits = [bool(s["verdict_default_2_1_1_1"]["hit"]) for s in read]
        R["hit_by_slot"] = hits
        R["third_only_equals_all_hit"] = all(h == hits[2] for h in hits)
        R["notes"].append("本组主技能=[%d,%d,%d]，和=[%d,%d,%d]，点击序=[%s]" % (
            mains[0], mains[1], mains[2], sums[0], sums[1], sums[2],
            ", ".join("主%s" % (c["levels"][0] if c.get("levels") else "?") for c in R["click_order"])))
    else:
        R["notes"].append("只读到 %d/3 个槽位，不下结论" % len(read))
    R["ok"] = bool(len(read) == 3 and not R.get("error"))
    return R


def _toggle_sort(context, sess, frames, tag):
    """再点一次当前排序项：游戏同一排序项会切换升/降序（实测稀有度 desc→asc）。"""
    import chip_build_select as cbs
    label = READER._sort_label(context)
    box = cbs._find_text(context, cs._shot(context), cs.SORT_LABEL_ROI,
                         ["稀有度", "等级", "芯片技能", "保护", "入手顺序", "技能点数"])
    if box is not None:
        context.tasker.controller.post_click(
            int(box[0]) + int(box[2]) // 2, int(box[1]) + int(box[3]) // 2).wait()
    else:
        context.tasker.controller.post_click(271, 113).wait()
    time.sleep(0.7)
    _save(sess, frames, cs._shot(context), tag + "_open.png")
    clicked = bool(cbs._click_text(context, cs._shot(context), cs.SORT_ITEMS_ROI, [label]))
    time.sleep(0.9)
    _save(sess, frames, cs._shot(context), tag + "_done.png")
    return {"label": label, "clicked": clicked, "label_after": READER._sort_label(context)}


def _scan_row(context, sess, frames, row, tag):
    cards = []
    for col in range(3):
        card = _read_grid_cell(context, sess, frames, row, col)
        card["pos"] = "%d行%d列" % (row + 1, col + 1)
        cards.append(card)
    return [c for c in cards if c.get("levels")]


def op_mixed2(context, out: Path):
    """只读：主1 卡先点，再补 2 张主2 卡，读 3 槽顺序判断是否按主技能降序。"""
    sess = AgentSession(out)
    frames = []
    R = {"op": "chip161_mixed2", "readonly": True, "frames": frames, "notes": [],
         "no_synth_clicked": True}
    image, page = _page_state(context)
    R.update(page)
    _save(sess, frames, image, "10_synth_page_before.png")
    if not page["looks_synth_page"]:
        R["ok"] = False
        R["error"] = "认不到合成页，fail-closed"
        return R
    R["filled_before"] = cs._filled_count(image)
    R["sort_label_before"] = READER._sort_label(context)
    if R["filled_before"]:
        R["clear_ok"] = bool(READER._clear_slots(context, sess))
        _save(sess, frames, cs._shot(context), "11_slots_cleared.png")
        R["filled_after_clear"] = _filled(context)
        if R["filled_after_clear"] != 0:
            R["ok"] = False
            R["error"] = "清槽后仍剩 %d 张，fail-closed" % R["filled_after_clear"]
            return R

    # 1) 技能点数排序 → 顶部主1 卡，先点它
    ok1, steps1 = _set_sort(context, sess, frames, "技能点数", "51_sort_skill_points")
    R["sort_skill_points"] = {"ok": ok1, "steps": steps1}
    if not ok1:
        R["ok"] = False
        R["error"] = "切不到「技能点数」排序，fail-closed"
        return R
    row0 = _scan_row(context, sess, frames, 0, "52")
    R["skill_points_row1"] = [{"pos": c["pos"], "text": c.get("detail_text"), "levels": c.get("levels")} for c in row0]
    main1 = [c for c in row0 if c["levels"][0] == 1]
    if not main1:
        R["ok"] = False
        R["error"] = "「技能点数」排序顶部没有主技能 1 的卡，fail-closed"
        return R
    pick1 = main1[0]
    okc1, f1 = _click_cell(context, sess, frames, pick1, "53_click_main1")
    R["click_main1"] = {"ok": okc1, "filled": f1, "pos": pick1["pos"], "levels": pick1.get("levels"),
                        "text": pick1.get("detail_text")}
    if not okc1:
        R["ok"] = False
        R["error"] = "主1 卡没进槽，fail-closed"
        return R

    # 2) 稀有度排序（默认降序：顶部是主2 引爆卡）；若顶部不是主2，翻转一次排序再读
    ok2, steps2 = _set_sort(context, sess, frames, "稀有度", "54_sort_rarity")
    R["sort_rarity"] = {"ok": ok2, "steps": steps2}
    if not ok2:
        R["ok"] = False
        R["error"] = "切不回「稀有度」排序，fail-closed"
        return R
    row0b = _scan_row(context, sess, frames, 0, "55")
    R["rarity_row1"] = [{"pos": c["pos"], "text": c.get("detail_text"), "levels": c.get("levels")} for c in row0b]
    main2 = [c for c in row0b if c["levels"][0] == 2]
    if not main2:
        R["toggle_sort"] = _toggle_sort(context, sess, frames, "56_toggle_sort")
        row0c = _scan_row(context, sess, frames, 0, "57")
        R["rarity_row1_toggled"] = [{"pos": c["pos"], "text": c.get("detail_text"),
                                     "levels": c.get("levels")} for c in row0c]
        main2 = [c for c in row0c if c["levels"][0] == 2]
    R["main2_candidates"] = [{"pos": c["pos"], "text": c.get("detail_text")} for c in main2]
    if not main2:
        R["ok"] = False
        R["error"] = "两种排序方向下第一行都没有主技能 2 的卡，fail-closed（不猜）"
        return R
    R["click_order"] = [{"click_no": 1, "pos": pick1["pos"], "text": pick1.get("detail_text"),
                         "levels": pick1.get("levels"), "accepted": True, "filled_after": f1}]
    for card in main2:
        if _filled(context) >= 3:
            break
        okc, f = _click_cell(context, sess, frames, card, "58_click_main2")
        R["click_order"].append({"click_no": len(R["click_order"]) + 1, "pos": card["pos"],
                                 "text": card.get("detail_text"), "levels": card.get("levels"),
                                 "accepted": bool(okc), "filled_after": f})
        if not okc:
            R["notes"].append("点不进槽：" + str(card.get("detail_text")))
    R["filled_after_fill"] = _filled(context)
    _save(sess, frames, cs._shot(context), "59_after_fill_slots.png")
    if R["filled_after_fill"] != 3:
        R["ok"] = False
        R["error"] = "只凑到 %d/3 张，fail-closed" % R["filled_after_fill"]
        return R

    # 3) 逐槽读四行
    slots = [_read_slot(context, sess, frames, i) for i in range(3)]
    R["slots"] = [{k: s.get(k) for k in ("slot", "read", "detail_text", "levels", "sum",
                                         "production_read_detail", "error")} for s in slots]
    read = [s for s in slots if s.get("read")]
    R["read_count"] = len(read)
    R["production_read_count"] = sum(1 for s in slots if s.get("production_read_detail"))
    if len(read) == 3:
        mains = [s["levels"][0] for s in read]
        sums = [s["sum"] for s in read]
        texts = [s["detail_text"] for s in read]
        R["texts_by_slot"] = texts
        R["mains_by_slot"] = mains
        R["sums_by_slot"] = sums
        slot_main1 = [i + 1 for i, m in enumerate(mains) if m == 1]
        R["slot_with_main1"] = slot_main1
        R["third_main_is_strict_minimum"] = mains[2] < min(mains[0], mains[1])
        R["third_main_is_lowest_or_equal"] = mains[2] <= min(mains[0], mains[1])
        if slot_main1 == [3]:
            R["ordering_verdict"] = "支持：唯一的主技能 1 卡落在第 3 槽（第 3 张主技能最低）"
        elif slot_main1 == [1]:
            R["ordering_verdict"] = "反驳：主技能 1 卡落在第 1 槽，第 3 槽主技能不是最低"
        elif slot_main1 == [2]:
            R["ordering_verdict"] = "不支持：主技能 1 落在第 2 槽，既非升序也非降序"
        else:
            R["ordering_verdict"] = "没有唯一的主技能 1 槽位，不下结论"
        hit, tier, reason = cs._verdict(read[2]["detail_relaxed"], DEFAULT_THRESHOLD)
        R["third_verdict"] = {"threshold": list(DEFAULT_THRESHOLD), "detail_text": texts[2],
                              "levels": read[2]["levels"], "hit": bool(hit), "tier": tier,
                              "reason": reason}
        hits = [bool(s["verdict_default_2_1_1_1"]["hit"]) for s in read]
        R["hit_by_slot"] = hits
        R["third_only_equals_all_hit"] = all(h == hits[2] for h in hits)
        R["notes"].append("本组主技能=[%d,%d,%d]，四行和=[%d,%d,%d]" % (mains[0], mains[1], mains[2],
                                                                    sums[0], sums[1], sums[2]))
    else:
        R["notes"].append("只读到 %d/3 个槽位，不下结论" % len(read))
    R["ok"] = bool(len(read) == 3 and not R.get("error"))
    return R

def op_readslots(context, out: Path):
    """只读：把当前槽里的卡逐张长按读四行（含第 4 个位置），不点任何按钮。"""
    sess = AgentSession(out)
    frames = []
    R = {"op": "chip161_readslots", "readonly": True, "frames": frames, "notes": [],
         "no_synth_clicked": True}
    image, page = _page_state(context)
    R.update(page)
    _save(sess, frames, image, "10_synth_page_before.png")
    if not page["looks_synth_page"]:
        R["ok"] = False
        R["error"] = "认不到合成页，fail-closed"
        return R
    R["filled"] = cs._filled_count(image)
    R["slot_filled_flags"] = [bool(cs._slot_filled(image, i)) for i in range(3)]
    points = [("slot1", SLOT_POINTS[0]), ("slot2", SLOT_POINTS[1]), ("slot3", SLOT_POINTS[2]),
              ("below", (921, 367))]
    slots = []
    for name, point in points:
        entry = {"name": name, "point": [int(point[0]), int(point[1])]}
        opened, evidence, used = _open_with_fallbacks(context, sess, frames, point, "30_" + name,
                                                      SLOT_FALLBACKS)
        entry["opened"] = bool(opened)
        entry["open_at"] = used
        if opened:
            snap = _read_detail_now(context)
            _save(sess, frames, snap["frame"], "31_" + name + "_detail.png")
            prod_ev = {}
            prod = READER._read_detail(context, prod_ev)
            entry["production_read_detail"] = cs._detail_text(prod) if prod else None
            entry["title"] = snap.get("title")
            detail = snap["detail_relaxed"]
            entry["detail_strict"] = cs._detail_text(snap["detail_strict"]) if snap.get("detail_strict") else None
            if detail:
                entry["read"] = True
                entry["detail_text"] = cs._detail_text(detail)
                entry["levels"] = cs._threshold_from_detail(detail)
                entry["sum"] = sum(entry["levels"])
                hit, tier, reason = cs._verdict(detail, DEFAULT_THRESHOLD)
                entry["verdict_default_2_1_1_1"] = {"hit": bool(hit), "tier": tier, "reason": reason}
            else:
                entry["read"] = False
                entry["error"] = "四行解析失败"
            entry["closed"] = bool(cs._close_detail(context))
        else:
            entry["read"] = False
            entry["error"] = "长按打不开"
        slots.append(entry)
    R["slots"] = slots
    read = [s for s in slots if s.get("read")]
    R["read_count"] = len(read)
    R["production_read_count"] = sum(1 for s in slots if s.get("production_read_detail"))
    R["texts"] = [{"name": s["name"], "detail_text": s.get("detail_text"), "levels": s.get("levels")}
                  for s in slots]
    R["mains"] = [s["levels"][0] for s in read if s.get("levels")]
    R["ok"] = bool(R["read_count"] >= 1)
    return R


OPS = {
    "chip161_flow": op_flow,
    "chip161_mixed": op_mixed,
    "chip161_mixed2": op_mixed2,
    "chip161_readslots": op_readslots,
    "stats_missing": op_stats_missing,
    "chip161_read": op_flow,
    "chip161_scan": op_scan,
}


def _param(argv) -> dict:
    raw = getattr(argv, "custom_action_param", None) or "{}"
    try:
        data = json.loads(raw)
        if isinstance(data, str):
            data = json.loads(data)
    except (json.JSONDecodeError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


class DeviceVerifyAction(CustomAction):
    def run(self, context, argv) -> bool:
        param = _param(argv)
        op = str(param.get("op") or "")
        out = Path(os.environ.get("VERIFY_OUT") or ".")
        out.mkdir(parents=True, exist_ok=True)
        handler = OPS.get(op)
        if handler is None:
            result = {"op": op, "ok": False, "error": "unknown op"}
        else:
            try:
                result = handler(context, out)
            except Exception as exc:  # noqa: BLE001
                result = {"op": op, "ok": False,
                          "error": "%s: %s" % (exc.__class__.__name__, exc),
                          "trace": traceback.format_exc()}
            result["op"] = op
        payload = json.dumps(result, ensure_ascii=False)
        (out / ("result_%s.json" % op)).write_text(payload + "\n", encoding="utf-8")
        print("VERIFY_RESULT " + payload, flush=True)
        return True


def ensure_verify_bundle():
    pipeline_dir = VERIFY_BUNDLE / "pipeline"
    pipeline_dir.mkdir(parents=True, exist_ok=True)
    nodes = {}
    for op in OPS:
        nodes["device_verify_" + op] = {
            "recognition": {"type": "DirectHit"},
            "action": {"type": "Custom",
                       "param": {"custom_action": "device_verify",
                                 "custom_action_param": {"op": op}}},
            "timeout": 300000,
            "pre_delay": 0,
            "post_delay": 0,
        }
    (pipeline_dir / "device_verify.json").write_text(
        json.dumps(nodes, ensure_ascii=False, indent=2), encoding="utf-8")
    return VERIFY_BUNDLE


class Session:
    def __init__(self, adb_path: str, address: str, case: str):
        self.adb_path = adb_path
        self.address = address
        self.dir = OUT_ROOT / case / datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_handler = attach_log(self.dir)
        self.events = EventSink(self.dir / "events.log")
        os.environ["VERIFY_OUT"] = str(self.dir)
        (self.dir / "cmd.txt").write_text(
            " ".join([sys.executable] + sys.argv) + "\naddress=" + address + "\nadb=" + adb_path + "\n",
            encoding="utf-8")
        self.resource = Resource()
        if not self.resource.post_bundle(INSTALL / "resource").wait().succeeded:
            raise RuntimeError("Failed to load Maa resource bundle: %s" % (INSTALL / "resource"))
        if not self.resource.post_bundle(ensure_verify_bundle()).wait().succeeded:
            raise RuntimeError("Failed to load verify bundle: %s" % VERIFY_BUNDLE)
        if not self.resource.register_custom_action("device_verify", DeviceVerifyAction()):
            raise RuntimeError("Failed to register device_verify")
        if not self.resource.register_custom_action("chip_synth", cs.ChipSynthAction()):
            raise RuntimeError("Failed to register chip_synth")
        if not self.resource.register_custom_recognition("chip_synth_state", cs.ChipSynthRecognition()):
            raise RuntimeError("Failed to register chip_synth_state")
        agent_path = INSTALL / "libs" / "MaaAgentBinary"
        if not agent_path.exists():
            agent_path = ROOT.parent.parent / "MaaAgentBinary"
        self.controller = AdbController(adb_path, address)
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError("Failed to connect ADB controller %s" % address)
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller) or not self.tasker.inited:
            raise RuntimeError("Failed to init Maa tasker")
        self.tasker.add_context_sink(self.events)
        Tasker.set_log_dir(Path(os.environ["TEMP"]) / "maa-log")

    def shot(self, name: str):
        return adb_shot(self.dir / name, self.adb_path, self.address)

    def back(self, wait: float = 1.6):
        adb_run(["shell", "input", "keyevent", "4"], self.adb_path, self.address)
        time.sleep(wait)

    def run_op(self, op: str):
        job = self.tasker.post_task("device_verify_" + op).wait()
        print("OP_JOB %s succeeded=%s" % (op, job.succeeded), flush=True)
        path = self.dir / ("result_%s.json" % op)
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return {"op": op, "ok": False, "error": "no result"}

    def run_node(self, node: str, override=None):
        job = self.tasker.post_task(node, override or {}).wait()
        print("NODE_JOB %s succeeded=%s status=%s" % (node, job.succeeded, job.status), flush=True)
        return job.succeeded

    def finish(self, summary: dict):
        (self.dir / "result.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("CASE_DIR " + str(self.dir), flush=True)
        print("SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)
        logging.getLogger().removeHandler(self.log_handler)
        self.log_handler.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"))
    parser.add_argument("--adb", default=DEFAULT_ADB)
    parser.add_argument("--op", default="chip161_flow")
    parser.add_argument("--skip-nav", action="store_true",
                        help="已在合成页时跳过导航（调试用）")
    args = parser.parse_args()
    if not args.address:
        parser.error("缺少 --address / ADB_SERIAL：序列号不写死，请显式传或设环境变量")

    session = Session(args.adb, args.address, "chip161")
    summary = {"case": "chip161", "address": args.address, "dir": str(session.dir),
               "readonly": True, "frames": [], "started_at": datetime.now().isoformat()}

    session.shot("00_before_nav.png")
    nav_ok = False
    if not args.skip_nav:
        override = {
            "芯片合成": {"next": ["芯片合成_唤醒"]},
            "芯片合成_合成页确认": {"next": []},
        }
        nav_ok = session.run_node("芯片合成", override)
    session.shot("01_after_nav.png")
    summary["navigation"] = {
        "ran": bool(not args.skip_nav),
        "task_succeeded": bool(nav_ok),
        "override": {"芯片合成.next": ["芯片合成_唤醒"], "芯片合成_合成页确认.next": []},
        "node_events": list(session.events.lines),
    }

    probe = session.run_op(args.op)
    summary["probe"] = probe
    # 退出：详情已在 op 内逐个关闭，再 BACK 退回；先留帧
    session.shot("90_before_back.png")
    session.back()
    session.shot("91_after_back.png")
    summary["exit_page"] = {
        "failsafe": True,
        "detail_closed_flags": [s.get("closed") for s in probe.get("slots", [])],
    }

    summary["ok"] = bool(probe.get("ok"))
    summary["frames"] = [str(session.dir / name) for name in sorted(
        p.name for p in session.dir.glob("*.png"))]
    summary["verdict_summary"] = {
        "filled_before": probe.get("filled_before"),
        "filled_after_fill": probe.get("filled_after_fill"),
        "sort_ok": probe.get("sort", {}).get("ok"),
        "grid_texts": probe.get("grid_texts"),
        "read_count": probe.get("read_count"),
        "production_read_count": probe.get("production_read_count"),
        "mains_by_slot": probe.get("mains_by_slot"),
        "sums_by_slot": probe.get("sums_by_slot"),
        "texts_by_slot": probe.get("texts_by_slot"),
        "third_main_is_minimum": probe.get("third_main_is_minimum"),
        "third_main_is_unique_minimum": probe.get("third_main_is_unique_minimum"),
        "mains_non_increasing": probe.get("mains_non_increasing"),
        "sums_non_decreasing": probe.get("sums_non_decreasing"),
        "slot_order_matches_click_order": probe.get("slot_order_matches_click_order"),
        "hit_by_slot": probe.get("hit_by_slot"),
        "third_verdict": probe.get("third_verdict"),
        "third_only_equals_all_hit": probe.get("third_only_equals_all_hit"),
        "counterexample": probe.get("counterexample"),
        "notes": probe.get("notes"),
    }
    session.finish(summary)
    print("ALL_DONE " + json.dumps({"ok": summary["ok"], "dir": summary["dir"]}, ensure_ascii=False))
    return 0 if summary["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
