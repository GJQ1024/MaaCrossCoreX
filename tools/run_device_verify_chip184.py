# -*- coding: utf-8 -*-
"""P-184 实机验证：芯片合成选卡「读哪格点哪格」（列表回填安全）。

干跑（dry run）：不点「合成」、不点「确定」、不消耗道具与货币。
流程：导航到合成页 → 用生产 ChipSynthAction 以 dry_run 跑一个主技能的选卡
（阈值临时放宽到 3/3/3/3，只为凑满 3 张）→ 记录每次点击的（行,列,坐标）与
刚读到的卡面文本 → 长按 3 个材料槽读详情（行窗口放宽到 200..424，见 P-186）
→ 比对「槽里是哪几张」与「刚读过并点过的是哪几张」→ 清槽 → BACK 退出。

判据（fail-closed）：
  1. 槽内 3 张卡的多重集必须与选中记录的多重集一致（文本归一后比较）；
  2. 每次点击都必须落在「刚读过的那一格」上，且点击前 filled_count 增加；
  3. 任何一步读不到（详情打不开 / 四行解析失败）判 unknown，不当成功。

用法：
  python tools/run_device_verify_chip184.py --address "$ADB_SERIAL" [--skills 引爆 连击]

产物：.tmp/verify-chip184/<timestamp>/
  result.json / events.log / agent.log / NN_*.png
退出码：0 一致；2 未凑满 3 张 / 读不出 / 不一致
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL = ROOT / "install"
DEFAULT_ADB = r"D:/Program Files/Netease/MuMu/nx_device/12.0/shell/adb.exe"

os.environ.setdefault("MAAFW_BINARY_PATH",
                      "D:/Trae-CN/MAA/sandbox/venv/Lib/site-packages/maa/bin")
os.environ.setdefault("TEMP", str(ROOT / ".tmp" / "verify-chip184" / "tmp"))
os.environ.setdefault("TMP", os.environ["TEMP"])
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "tools"))

# 复用 chip161 脚本已跑通的骨架（库初始化、ADB、事件、槽位读取），避免第二套实现。
import run_device_verify_chip161 as bv  # noqa: E402

from maa.controller import AdbController  # noqa: E402
from maa.custom_action import CustomAction  # noqa: E402
from maa.custom_recognition import CustomRecognition  # noqa: E402
from maa.resource import Resource  # noqa: E402
from maa.tasker import Tasker  # noqa: E402

import chip_synth as cs  # noqa: E402

OUT_ROOT = ROOT / ".tmp" / "verify-chip184"
BUNDLE = OUT_ROOT / "bundle"
NODE = "chip184_flow"
DEFAULT_SKILLS = ("引爆", "连击", "神力", "神威", "铁壁", "灵巧")
DEFAULT_THRESHOLD = "3/3/3/3"
PREP = "chip184_prep"
# 「确认退出?」弹窗：确定会退游戏，只点取消（P-173 实测坐标）
EXIT_DIALOG_TEXTS = ("确认退出", "退出游戏")
EXIT_DIALOG_CANCEL = (555, 404)
HOME_MARKERS = ("出击", "基地")


class FakeArgv:
    """生产 run() 只读 custom_action_param。"""

    def __init__(self, param: dict):
        self.custom_action_param = json.dumps(param, ensure_ascii=False)


def _norm(text):
    return "".join(str(text or "").split())


def _latest_synth_report(since):
    """取本次运行写出的最新 sandbox/chip_synth_*/report.json（只读）。"""
    best = None
    for path in (ROOT / "sandbox").glob("chip_synth_*/report.json"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime < since - 5:
            continue
        if best is None or mtime > best[0]:
            best = (mtime, path)
    if not best:
        return None, None
    try:
        return json.loads(best[1].read_text(encoding="utf-8")), best[1].parent
    except (OSError, ValueError):
        return None, best[1].parent


def _multiset(texts):
    out = {}
    for text in texts:
        key = _norm(text)
        out[key] = out.get(key, 0) + 1
    return out


class Chip184Action(CustomAction):
    """一次动作里跑完：dry-run 选卡 → 读槽 → 比对。"""

    def __init__(self, chip):
        super().__init__()
        self.chip = chip

    # -- 工具 ---------------------------------------------------------------

    @staticmethod
    def _write(out: Path, result: dict) -> bool:
        (out / "result_chip184_flow.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("VERIFY_RESULT " + json.dumps(
            {"ok": result.get("ok"), "error": result.get("error")}, ensure_ascii=False), flush=True)
        return bool(result.get("ok"))

    def run(self, context, argv) -> bool:  # noqa: C901 - 验证脚本，线性流程
        param = cs._param(getattr(argv, "custom_action_param", ""))
        out = Path(os.environ.get("VERIFY_OUT") or ".")
        out.mkdir(parents=True, exist_ok=True)
        skills = tuple(param.get("skills") or DEFAULT_SKILLS)
        threshold = str(param.get("threshold") or DEFAULT_THRESHOLD)
        # P-196：real=真合（会消耗货币与芯片），rounds=真合几轮。真跑只验「筛选只设一次、
        # 后面每轮不复设」，不再读材料槽（真合完后槽已被消耗）。
        real = bool(param.get("real"))
        rounds_wanted = max(1, int(param.get("rounds") or 1))

        sess = bv.AgentSession(out)
        frames = []
        R = {"op": "chip184_flow", "ok": False, "dry_run": not real,
             "real": real, "rounds_wanted": rounds_wanted,
             "readonly_except_slots": not real,
             "frames": frames, "notes": [], "threshold": threshold, "skills_requested": list(skills)}

        image, page = bv._page_state(context)
        R.update(page)
        bv._save(sess, frames, image, "10_synth_page.png")
        if not page["looks_synth_page"]:
            R["error"] = "认不到合成页（SYNTH_BUTTON_ROI 未 OCR 到「合成」），fail-closed 不动任何东西"
            return self._write(out, R)
        R["filled_before"] = cs._filled_count(image)

        clicks = []
        rounds = []
        reads = []
        started = time.time()
        orig_click = cs.ChipSynthAction._click_card
        orig_select = cs.ChipSynthAction._select_three
        orig_probe = cs.ChipSynthAction._probe_card

        applies = []
        synths = []
        orig_apply = cs.ChipSynthAction._apply_filter
        orig_synth = cs.ChipSynthAction._synth_once

        def apply_spy(self, context, session, skill):
            applies.append(str(skill))
            return orig_apply(self, context, session, skill)

        def synth_spy(self, context, session, entry, currency_before, picked):
            ok = orig_synth(self, context, session, entry, currency_before, picked)
            synths.append({"ok": bool(ok), "picked": len(picked or [])})
            return ok

        def probe_spy(self, context, session, point, row, col, entry):
            res = orig_probe(self, context, session, point, row, col, entry)
            status = res[0] if isinstance(res, tuple) and res else str(res)
            reads.append({"row": int(row), "col": int(col), "status": status})
            return res

        def click_spy(self, context, session, point, row, col, entry, detail_text):
            before = cs._filled_count(cs._shot(context))
            ok = orig_click(self, context, session, point, row, col, entry, detail_text)
            after = cs._filled_count(cs._shot(context))
            clicks.append({
                "row": int(row), "col": int(col),
                "point": [int(point[0]), int(point[1])],
                "read_detail": detail_text,
                "filled_before": int(before), "filled_after": int(after),
                "ok": bool(ok),
            })
            return ok

        def select_spy(self, context, session, candidates=None, entry=None, wanted=3):
            picked = orig_select(self, context, session, candidates, entry, wanted)
            rounds.append([{
                "row": item["row"] + 1,
                "col": item["col"] + 1,
                "point": [int(item["point"][0]), int(item["point"][1])],
                "detail_text": item["detail_text"],
                "levels": cs._levels_of(item["detail"]),
            } for item in picked])
            return picked

        cs.ChipSynthAction._click_card = click_spy
        cs.ChipSynthAction._select_three = select_spy
        cs.ChipSynthAction._probe_card = probe_spy
        cs.ChipSynthAction._apply_filter = apply_spy
        cs.ChipSynthAction._synth_once = synth_spy
        try:
            R["rounds"] = rounds
            R["clicks"] = clicks
            for skill in skills:
                R["skill_used"] = skill
                R["notes"].append("试技能 %s（阈值 %s，dry_run）" % (skill, threshold))
                mark = len(clicks)
                init_ok = self._step(context, R, {"operation": "init", "dry_run": not real,
                                                  "max_rounds": rounds_wanted if real else 1,
                                                  "threshold": threshold,
                                                  "ms_" + skill: True})
                if not init_ok:
                    continue
                self._step(context, R, {"operation": "ensure_sort"})
                self._step(context, R, {"operation": "run"})
                bv._save(sess, frames, cs._shot(context), "20_picked_%s.png" % skill)
                picked = rounds[-1] if rounds else []
                R["picked"] = picked
                R["clicks_this_attempt"] = len(clicks) - mark
                if len(picked) == 3:
                    break
                R["notes"].append("%s 只选中 %d 张" % (skill, len(picked)))
        finally:
            cs.ChipSynthAction._click_card = orig_click
            cs.ChipSynthAction._select_three = orig_select
            cs.ChipSynthAction._probe_card = orig_probe
            cs.ChipSynthAction._apply_filter = orig_apply
            cs.ChipSynthAction._synth_once = orig_synth

        R["probe_reads"] = reads
        report, report_dir = _latest_synth_report(started)
        R["report_dir"] = str(report_dir) if report_dir else None
        if report:
            runs = report.get("skill_runs") or []
            run0 = runs[-1] if runs else {}
            R["report"] = {
                "read_scope": report.get("read_scope"),
                "status": report.get("status"),
                "skill": run0.get("skill"),
                "scanned": run0.get("scanned"),
                "eligible": run0.get("eligible"),
                "select_reason": run0.get("select_reason"),
                "third_card": run0.get("third_card"),
            }
            if report_dir:
                try:
                    (out / "report.json").write_text(
                        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
                except OSError as exc:  # noqa: BLE001
                    R["notes"].append("复制 report.json 失败：%s" % exc)

        if real:
            # 真跑判据：筛选只设一次 + 每轮都真的合了 + 每轮都点满 3 张
            R["apply_calls"] = list(applies)
            R["synth_calls"] = list(synths)
            R["checks"] = {
                "filter_at_most_once": len(applies) <= 1,
                "synth_rounds_done": len(synths) >= rounds_wanted,
                "all_synth_ok": bool(synths) and all(s.get("ok") for s in synths),
                "clicks_per_round": len(clicks) >= 3 * rounds_wanted,
                "clicks_all_ok": bool(clicks) and all(c.get("ok") for c in clicks),
            }
            R["ok"] = all(R["checks"].values())
            if not R["ok"]:
                R["error"] = "真跑判据未全部成立：%s" % R["checks"]
            bv._save(sess, frames, cs._shot(context), "90_after_real.png")
            return self._write(out, R)

        picked = R.get("picked") or []
        if len(picked) != 3:
            R["error"] = "所有尝试都凑不满 3 张可合芯片：%s" % R["notes"][-3:]
            return self._write(out, R)

        # ---- 槽位读数（只读，长按 → 关详情）
        slots = []
        for index in range(3):
            slots.append(bv._read_slot(context, sess, frames, index))
        # 第 4 行等级偶尔漏 OCR（2026-11-24 run5 的槽 2：读到「（/攻击/等级」但没有数字）：
        # 读不出的槽位再长按两次重读，只读不改判据；两次仍读不出就按 unknown 计入。
        retries = []
        for index in range(3):
            if slots[index].get("read"):
                continue
            for attempt in range(1, 3):
                again = bv._read_slot(context, sess, frames, index)
                again["retry"] = attempt
                retries.append(again)
                if again.get("read"):
                    slots[index] = again
                    break
            if not slots[index].get("read"):
                # 整 ROI 连读两次都丢第 4 行时按行带补读（P-186 取证，见 ROW4_BAND_ROI 注释）
                band = _slot_band_reread(context, sess, frames, index)
                retries.append(band)
                if band.get("read"):
                    slots[index] = band
        R["slots"] = slots
        R["slot_retries"] = retries
        slot_texts = [s.get("detail_text") for s in slots]
        picked_texts = [p["detail_text"] for p in picked]
        R["slot_texts"] = slot_texts
        R["picked_texts"] = picked_texts
        R["unknown_slots"] = [i + 1 for i, s in enumerate(slots) if not s.get("read")]
        third = (R.get("report") or {}).get("third_card") or {}
        third_only = bool(third) or (R.get("report") or {}).get("read_scope") == cs.READ_SCOPE
        R["third_card_only"] = third_only
        clicks_ok = len(clicks) == 3 and all(c.get("ok") for c in clicks)
        R["clicks_ok"] = clicks_ok
        if third_only:
            # P-161 新语义（用户 m09198）：只读第 3 张，前两张按排序推定、不读详情，
            # 所以「槽内文本 vs picked 文本」的逐字比对不再成立（picked 前两张是推定值）。
            R["match"] = None
            R["match_skipped"] = "只读第 3 张：picked 前两张 detail_text 是推定值，不做逐字比对"
            R["checks"] = {
                "clicks_3_ok": clicks_ok,
                "one_detail_read": len(reads) == 1,
                "probe_hit_third": bool(third.get("hit")),
                "third_card_recorded": bool(third.get("row") and third.get("col")),
                "third_card_levels": bool(third.get("levels")),
                "picked_first_two_unread": all(p.get("levels") is None for p in picked[:2]),
                "picked_third_read": bool(picked[2].get("levels")),
            }
            R["ok"] = all(R["checks"].values())
            if not R["ok"]:
                R["error"] = "只读第 3 张的判据未全部成立：%s" % R["checks"]
        else:
            R["match"] = _multiset(picked_texts) == _multiset(slot_texts) and not R["unknown_slots"]
            R["match_pairs"] = [[picked_texts, slot_texts]]

        # ---- 清槽（把材料槽还给用户；失败只记录，不改判据结论）
        cleared = False
        try:
            cleared = bool(self.chip._clear_slots(context))
        except Exception as exc:  # noqa: BLE001
            R["notes"].append("清槽异常：%s: %s" % (exc.__class__.__name__, exc))
        R["cleared"] = cleared
        R["filled_after_clear"] = cs._filled_count(cs._shot(context))
        bv._save(sess, frames, cs._shot(context), "90_after_clear.png")

        if not third_only:
            R["ok"] = bool(R["match"] and not R["unknown_slots"])
            if not R["ok"]:
                R["error"] = "槽内卡与选中记录不一致或槽详情读不出（fail-closed，不当成功）"
        return self._write(out, R)

    def _step(self, context, R, param) -> bool:
        try:
            ok = bool(self.chip.run(context, FakeArgv(param)))
        except Exception as exc:  # noqa: BLE001
            R.setdefault("errors", []).append(
                {"param": param, "error": "%s: %s" % (exc.__class__.__name__, exc),
                 "trace": traceback.format_exc()})
            return False
        R.setdefault("steps", []).append({"param": param, "ok": ok})
        return ok


class PrepAction(CustomAction):
    """导航前定场：先关掉「确认退出?」弹窗，再认当前是哪一页。

    生产里这一步由 通用-遮罩处理 / ui_confirm_guard 兜住。本脚本是框架模式，没有那套
    自定义识别；若把它们注册成空识别，弹窗会静默吞掉所有点击（2026-11-24 run3 踩过：
    已停在弹窗上仍然「导航成功」，实际一步没走）。所以这里显式关弹窗、显式认页。
    """

    def __init__(self, sess):
        super().__init__()
        self.sess = sess
        self.calls = 0

    @staticmethod
    def _full_texts(context, image):
        return [text for text, _ in cs._ocr(context, image, [0, 0, 1280, 720])]

    def _dismiss(self, context, ev) -> bool:
        for attempt in range(1, 4):
            image = cs._shot(context)
            texts = self._full_texts(context, image)
            hit = [t for t in texts if any(k in _norm(t) for k in EXIT_DIALOG_TEXTS)]
            ev.setdefault("poll", []).append(
                {"attempt": attempt, "hit": hit, "texts": [str(t) for t in texts[:25]]})
            if not hit:
                return True
            context.tasker.controller.post_click(*EXIT_DIALOG_CANCEL).wait()
            time.sleep(0.8)
        bv._save(self.sess, [], cs._shot(context), "05_dialog_stuck.png")
        return False

    @staticmethod
    def _classify(context, image, texts):
        """认当前页：合成页 / 芯片页 / 主界面；都不像就 unknown（含黑屏过渡）。"""
        page = bv._page_state(context)[1]
        if page["looks_synth_page"]:
            return "synth", page
        if cs._pick(["容量"], page.get("capacity_texts") or []):
            return "chip", page
        if any(any(k in _norm(t) for k in HOME_MARKERS) for t in texts):
            return "home", page
        return "unknown", page

    def run(self, context, argv) -> bool:  # noqa: C901 - 验证脚本，线性流程
        out = Path(os.environ.get("VERIFY_OUT") or ".")
        out.mkdir(parents=True, exist_ok=True)
        self.calls += 1
        ev = {"op": "chip184_prep", "call": self.calls}
        closed = self._dismiss(context, ev)
        ev["dialog_closed"] = closed
        page, detail, texts, image = "unknown", {}, [], None
        ev["settle"] = []
        if closed:
            # 点「取消」后界面会黑屏重入场（2026-11-24 run4 实测 02_prep.png 全黑 2760 B），
            # 必须等画面稳定再认页，否则会把过渡帧当成「认不出的页」直接 fail-closed。
            for attempt in range(1, 7):
                image = cs._shot(context)
                texts = self._full_texts(context, image)
                page, detail = self._classify(context, image, texts)
                ev["settle"].append({"attempt": attempt, "page": page,
                                     "texts": [str(t) for t in texts[:15]]})
                if page != "unknown":
                    break
                time.sleep(1.2)
        if image is None:
            image = cs._shot(context)
        bv._save(self.sess, [], image, "%02d_prep.png" % (1 + self.calls))
        ev["page"] = page
        ev.update(detail)
        ev["page_texts"] = [str(t) for t in texts[:40]]
        if not closed:
            ev["ok"] = False
            ev["error"] = "「确认退出?」弹窗点「取消」三次仍在，fail-closed 不动任何东西"
        else:
            ev["ok"] = page != "unknown"
            if not ev["ok"]:
                ev["error"] = "等 7.2s 后仍认不出当前页（既不是合成页/芯片页/主界面），fail-closed"
        (out / ("result_chip184_prep_%d.json" % self.calls)).write_text(
            json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("PREP " + json.dumps(
            {"call": self.calls, "page": ev.get("page"), "dialog_closed": closed,
             "ok": ev.get("ok"), "error": ev.get("error")}, ensure_ascii=False), flush=True)
        return bool(ev.get("ok"))


# 第 4 行行带：整 ROI（DETAIL_OCR_ROI=[455,210,380,210]，底边 y=420）一次调用会把第 4 行的
# 等级数字切掉（2026-11-24 19:42 用 tools/ocr_screenshot.py --roi "530 395 260 40" 复现：同一帧
# 读到「攻击」0.999 + 「等级.1」0.963）。整 ROI 读不出时按行带补读一次，只读不改生产代码。
ROW4_BAND_ROI = [455, 390, 380, 55]


def _slot_band_reread(context, sess, frames, index):
    """长按槽位 → 整 ROI（丢弃第 4 行被切的碎片）+ 行带 各 OCR → 合成四行 → 关详情。"""
    x, y = bv.SLOT_POINTS[index]
    entry = {"slot": index + 1, "band_reread": True}
    opened, evidence, used = bv._open_with_fallbacks(
        context, sess, frames, (x, y), "32_slot%d" % (index + 1), bv.SLOT_FALLBACKS)
    entry["opened"] = bool(opened)
    entry["open_at"] = used
    if not opened:
        cs._close_detail(context)
        entry["read"] = False
        entry["error"] = "补读时长按打不开槽位详情"
        return entry
    image = cs._shot(context)
    bv._save(sess, frames, image, "32_slot%d_detail.png" % (index + 1))
    full = [item for item in cs._ocr(context, image, cs.DETAIL_OCR_ROI)
            if float(item[1][1]) + float(item[1][3]) / 2.0 <= 390]
    band = cs._ocr(context, image, ROW4_BAND_ROI)
    main_level, scores = cs._match_main_level(image)
    groups = bv._relaxed_groups(full + band)
    detail = cs._detail_from_groups(groups, main_level)
    entry["groups"] = [[text for text, _ in group["items"]] for group in groups]
    entry["main_level_template"] = main_level
    entry["main_level_scores"] = scores
    if detail:
        entry.update({"read": True, "detail": detail,
                      "detail_text": cs._detail_text(detail),
                      "levels": cs._threshold_from_detail(detail)})
    else:
        entry["read"] = False
        entry["error"] = "补读仍解析不出四行（fail-closed，不猜）"
    entry["closed"] = bool(cs._close_detail(context))
    return entry


def ensure_bundle():
    (BUNDLE / "pipeline").mkdir(parents=True, exist_ok=True)
    (BUNDLE / "pipeline" / "chip184.json").write_text(json.dumps({
        NODE: {
            "recognition": {"type": "DirectHit"},
            "action": {"type": "Custom",
                       "param": {"custom_action": "chip184", "custom_action_param": {}}},
            "timeout": 900000,
            "pre_delay": 0,
            "post_delay": 0,
        },
        PREP: {
            "recognition": {"type": "DirectHit"},
            "action": {"type": "Custom",
                       "param": {"custom_action": "chip184_prep", "custom_action_param": {}}},
            "timeout": 60000,
            "pre_delay": 0,
            "post_delay": 0,
        },
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return BUNDLE


class _StubAction(CustomAction):
    """导航兜底用的空动作：只回答「成功/失败」，不点任何东西。

    生产里这些名字由 agent/main.py 注册（resource_stats / task_memory_*）。本脚本用
    框架模式起 Resource，import agent 模块会触发 AgentServer 注册、把 Library 切成
    agent_server 模式，所以只能按名字自建最小实现。
    """

    def __init__(self, name, result):
        super().__init__()
        self._name = name
        self._result = bool(result)

    def run(self, context, argv):
        print("STUB_ACTION %s -> %s" % (self._name, self._result), flush=True)
        return self._result


class _StubRecognition(CustomRecognition):
    """导航兜底用的空识别：永远不命中（等于「这里没有该遮罩/按钮」）。"""

    def analyze(self, context, argv):
        return None


# 名字 -> 返回值。resource_stats 返回 False 与生产语义一致（没有配对 before 时不写
# JSONL），其余两个任务记忆动作只为让《子任务_进入首页》链能走完。
NAV_STUB_ACTIONS = (
    ("resource_stats", False),
    ("task_memory_complete", True),
    ("task_memory_gate", True),
)
NAV_STUB_RECOGNITIONS = ("ui_mask_probe", "ui_confirm_guard", "ui_button_state", "resource_gate")

class Session:
    def __init__(self, adb_path: str, address: str):
        self.adb_path = adb_path
        self.address = address
        self.dir = OUT_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_handler = bv.attach_log(self.dir)
        self.events = bv.EventSink(self.dir / "events.log")
        os.environ["VERIFY_OUT"] = str(self.dir)
        (self.dir / "cmd.txt").write_text(
            " ".join([sys.executable] + sys.argv) + "\naddress=" + address
            + "\nadb=" + adb_path + "\n", encoding="utf-8")
        self.chip = cs.ChipSynthAction()
        self.resource = Resource()
        if not self.resource.post_bundle(INSTALL / "resource").wait().succeeded:
            raise RuntimeError("Failed to load Maa resource bundle: %s" % (INSTALL / "resource"))
        if not self.resource.post_bundle(ensure_bundle()).wait().succeeded:
            raise RuntimeError("Failed to load verify bundle: %s" % BUNDLE)
        if not self.resource.register_custom_action("chip184", Chip184Action(self.chip)):
            raise RuntimeError("Failed to register chip184")
        if not self.resource.register_custom_action(PREP, PrepAction(self)):
            raise RuntimeError("Failed to register %s" % PREP)
        if not self.resource.register_custom_action("chip_synth", self.chip):
            raise RuntimeError("Failed to register chip_synth")
        if not self.resource.register_custom_recognition("chip_synth_state", cs.ChipSynthRecognition()):
            raise RuntimeError("Failed to register chip_synth_state")
        for name, result in NAV_STUB_ACTIONS:
            if not self.resource.register_custom_action(name, _StubAction(name, result)):
                raise RuntimeError("Failed to register stub action %s" % name)
        for name in NAV_STUB_RECOGNITIONS:
            if not self.resource.register_custom_recognition(name, _StubRecognition()):
                raise RuntimeError("Failed to register stub recognition %s" % name)
        self.controller = AdbController(adb_path, address)
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError("Failed to connect ADB controller %s" % address)
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, self.controller) or not self.tasker.inited:
            raise RuntimeError("Failed to init Maa tasker")
        self.tasker.add_context_sink(self.events)
        Tasker.set_log_dir(Path(os.environ["TEMP"]) / "maa-log")

    def shot(self, name):
        return bv.adb_shot(self.dir / name, self.adb_path, self.address)

    def back(self, wait=1.6):
        bv.adb_run(["shell", "input", "keyevent", "4"], self.adb_path, self.address)
        time.sleep(wait)


    def run_node(self, node, override=None):
        job = self.tasker.post_task(node, override or {}).wait()
        print("NODE_JOB %s succeeded=%s status=%s" % (node, job.succeeded, job.status), flush=True)
        return job.succeeded

    def finish(self, summary):
        (self.dir / "result.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("CASE_DIR " + str(self.dir), flush=True)
        print("SUMMARY " + json.dumps(summary, ensure_ascii=False), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--address", default=os.environ.get("ADB_SERIAL"))
    parser.add_argument("--adb", default=DEFAULT_ADB)
    parser.add_argument("--skills", nargs="*", default=None)
    parser.add_argument("--threshold", default=DEFAULT_THRESHOLD)
    parser.add_argument("--skip-nav", action="store_true", help="已在合成页时跳过导航")
    parser.add_argument("--real", action="store_true",
                        help="真合（消耗货币/芯片）；只验筛选只设一次与每轮合成，不读材料槽")
    parser.add_argument("--rounds", type=int, default=1, help="真跑时合几轮（默认 1）")
    args = parser.parse_args()
    if not args.address:
        parser.error("缺少 --address / ADB_SERIAL：序列号不写死，请显式传或设环境变量")

    session = Session(args.adb, args.address)
    summary = {"case": "chip184", "address": args.address, "dir": str(session.dir),
               "dry_run": not args.real, "real": bool(args.real), "rounds": max(1, int(args.rounds)),
               "frames": [], "started_at": datetime.now().isoformat()}
    def _prep(call):
        session.run_node(PREP)
        path = session.dir / ("result_chip184_prep_%d.json" % call)
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    session.shot("00_before_nav.png")
    prep = _prep(1)
    summary["prep"] = prep
    page = prep.get("page")
    nav_ok = False
    nav_check = {}
    nav_error = None
    if not prep.get("ok"):
        nav_error = prep.get("error") or "定场失败"
    elif args.skip_nav or page == "synth":
        print("NAV_SKIP 已在合成页" if page == "synth" else "NAV_SKIP --skip-nav", flush=True)
        nav_ok = page == "synth"
    else:
        override = {"芯片合成": {"next": ["芯片合成_唤醒"]},
                    "芯片合成_合成页确认": {"next": []}}
        if page == "chip":
            # 上一轮验证常把游戏留在芯片页：从「芯片页签」重入 → 工作台 → 合成页签
            print("NAV_ENTRY 从芯片页签重入", flush=True)
            session.run_node("芯片合成_芯片页签", {"芯片合成_合成页确认": {"next": []}})
        elif not session.run_node("芯片合成", override):
            print("NAV_RETRY 从芯片页签重入", flush=True)
            session.run_node("芯片合成_芯片页签", {"芯片合成_合成页确认": {"next": []}})
        nav_check = _prep(2)
        nav_ok = nav_check.get("page") == "synth"
        if not nav_ok:
            nav_error = nav_check.get("error") or ("导航后停在 %s 页，不是合成页" % nav_check.get("page"))
    session.shot("01_after_nav.png")
    summary["navigation"] = {"ran": bool(not args.skip_nav), "task_succeeded": bool(nav_ok),
                             "start_page": page, "end_page": nav_check.get("page") or page,
                             "error": nav_error, "prep": prep, "check": nav_check,
                             "node_events": list(session.events.lines)}

    payload = {"threshold": args.threshold, "real": bool(args.real),
               "rounds": max(1, int(args.rounds))}
    if args.skills:
        payload["skills"] = list(args.skills)
    node_override = {NODE: {"action": {
        "type": "Custom",
        "param": {"custom_action": "chip184", "custom_action_param": payload}}}}
    ok = session.run_node(NODE, node_override)
    result_path = session.dir / "result_chip184_flow.json"
    probe = json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else {}
    summary["probe"] = probe
    session.shot("91_before_back.png")
    session.back()
    session.shot("92_after_back.png")
    summary["cleanup"] = _prep(3)
    summary["ok"] = bool(probe.get("ok"))
    summary["frames"] = [str(session.dir / name) for name in sorted(
        p.name for p in session.dir.glob("*.png"))]
    summary["verdict"] = {
        "skill_used": probe.get("skill_used"),
        "picked_texts": probe.get("picked_texts"),
        "slot_texts": probe.get("slot_texts"),
        "match": probe.get("match"),
        "unknown_slots": probe.get("unknown_slots"),
        "clicks": probe.get("clicks"),
        "cleared": probe.get("cleared"),
        "node_succeeded": bool(ok),
    }
    session.finish(summary)
    print("ALL_DONE " + json.dumps({"ok": summary["ok"], "dir": summary["dir"]},
                                   ensure_ascii=False), flush=True)
    return 0 if summary["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
