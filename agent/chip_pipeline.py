# -*- coding: utf-8 -*-
"""Atomic Agent capabilities used by the warehouse chip Pipeline."""

from __future__ import annotations

import json
import logging
import os

from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import diag
from chip_plan_service import load_filter_plan
from chip_filter_flow import (
    CHIP_COLUMNS,
    CHIP_ROWS,
    DECOMPOSE_ACTION_ROI,
    QUALITY_BUTTONS,
    QUALITY_DIALOG_ROI,
    REWARD_ROI,
    SCROLLED_CHIP_ROWS,
    SELL_DIALOG_ROI,
    WAREHOUSE_ROI,
    ChipFilterFlow,
    scope_is_active,
    scope_passes,
)
from stop_guard import ActionStopped, ensure_running
from viewport import scale_roi


log = logging.getLogger("laa.chip_pipeline")
_SESSION = {}


def _param(raw):
    try:
        return json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


def _hit(detail=None):
    return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail=detail or {})


def _hit_box(box, detail=None):
    """命中元素的真实识别框；box 为 None 表示“不命中”，禁止回退 (0,0,1,1)。"""
    if box is None:
        return None
    return CustomRecognition.AnalyzeResult(box=tuple(box), detail=detail or {})


def _new_summary():
    return {
        "attempted": 0, "read": 0, "locked": 0, "unlocked": 0,
        "unchanged": 0, "planned": 0, "failed": 0,
        "lock_state_failed": 0, "unlock_guard_failed": 0,
        "verify_failed": 0, "page_failed": 0,
    }


def _set_next_phase():
    if _SESSION.get("options", {}).get("cleanup") and not _SESSION.get("cleanup_done"):
        _SESSION["phase"] = "cleanup"
    elif _SESSION.get("options", {}).get("filter") and not _SESSION.get("filter_done"):
        _SESSION["phase"] = "filter"
    elif _SESSION.get("return_to") == "daily_capacity":
        _SESSION["phase"] = "daily_return"
    else:
        _SESSION["phase"] = "done"


def _pass_label(scope_pass):
    if not any(scope_pass.get(key) for key in ("quality", "skill", "level")):
        return "（不设筛选，按容量读全部）"
    return "（品质=%s 主技能=%s 等级=%s）" % (
        scope_pass.get("quality") or "全部",
        scope_pass.get("skill") or "全部",
        scope_pass.get("level") or "全部",
    )


def _advance_scope_pass(context, engine):
    """一组筛选读完：回到库存顶部、设下一组筛选，或收工。"""
    passes = _SESSION.get("passes") or []
    index = _SESSION.get("pass_index", 0) + 1
    while index < len(passes):
        current = passes[index]
        if not engine._reset_inventory_top(context):
            log.error("切换筛选范围前回不到芯片库存顶部，停止以避免漏读")
            _SESSION["summary"]["page_failed"] += 1
            _SESSION["status"] = "filter_failed"
            return
        if not engine._apply_scope(
            context, current["quality"], current["skill"], current["level"]
        ):
            log.error("下一组筛选范围没能设到仓库页，停止（已读到的结果保留）")
            _SESSION["summary"]["page_failed"] += 1
            _SESSION["status"] = "filter_failed"
            return
        _SESSION.update({
            "pass_index": index,
            "pass": current,
            "row": 0,
            "tail_mode": False,
            "slots": engine._row_slots(1, len(CHIP_COLUMNS), CHIP_ROWS[0]),
            "status": "filter_process",
        })
        log.info("筛选范围切到第 %d/%d 组%s", index + 1, len(passes), _pass_label(current))
        return
    _SESSION["status"] = "filter_done"


class ChipPipelineAction(CustomAction):
    """Perform one bounded chip operation selected by ``custom_action_param``."""

    def run(self, context, argv) -> bool:
        operation = str(_param(argv.custom_action_param).get("operation", ""))
        try:
            ensure_running(context)
            if operation == "init":
                engine = ChipFilterFlow()
                _SESSION.clear()
                _SESSION.update({
                    "engine": engine,
                    "options": engine._saved_task_options(),
                    "cleanup_done": False,
                    "filter_done": False,
                    "status": "ready",
                })
                _set_next_phase()
                log.info(
                    "Pipeline读取芯片任务选项：清理=%s，按方案筛选=%s",
                    _SESSION["options"]["cleanup"], _SESSION["options"]["filter"],
                )
                # P-105：以前 ChipDetailReadTask 在极短时间判成功却零输出，面板/日志都看不出
                # 它到底做了什么选择。init/finish 各打一条 stage，至少留下「读到的选项」与
                # 「实际处理了多少张」两个事实。
                diag.stage(
                    "芯片整理",
                    "phase=init 清理=%s 按方案筛选=%s 下一步=%s"
                    % (_SESSION["options"]["cleanup"], _SESSION["options"]["filter"],
                       _SESSION.get("phase")),
                )
                return True

            if operation == "init_capacity_cleanup":
                diag.stage("芯片整理", "phase=init_capacity_cleanup 每日探索仓满容错，强制执行四星及以下清理")
                engine = ChipFilterFlow()
                _SESSION.clear()
                _SESSION.update({
                    "engine": engine,
                    "options": {"cleanup": True, "filter": False},
                    "cleanup_done": False,
                    "filter_done": False,
                    "return_to": "daily_capacity",
                    "status": "ready",
                })
                _set_next_phase()
                log.info("每日探索仓满容错：强制执行一次四星及以下芯片清理")
                return True

            engine = _SESSION.get("engine")
            if engine is None:
                log.error("芯片Pipeline会话尚未初始化")
                return False

            if operation == "configure_quality":
                return all(
                    engine._set_quality_option(context, level, point, desired)
                    for level, point, desired in QUALITY_BUTTONS
                )

            if operation == "cleanup_done":
                _SESSION["cleanup_done"] = True
                log.info("Pipeline子流程完成：清理四星及以下芯片")
                _set_next_phase()
                return True

            if operation == "filter_reset_started":
                _SESSION["phase"] = "filter_initialize"
                log.info("Pipeline开始复位芯片库存滚动位置")
                return True

            if operation == "filter_init":
                capacity = engine._read_capacity(context)
                if capacity is None:
                    log.error("无法可靠读取芯片容量，筛选子流程不修改任何芯片")
                    return False
                plan = load_filter_plan()
                dry_run = os.environ.get("LAA_CHIP_FILTER_DRY_RUN") == "1"
                scope = (_SESSION.get("options") or {}).get("scope") or {}
                passes = scope_passes(scope)
                presence = scope_is_active(scope)
                first_pass = passes[0]
                if not engine._apply_scope(
                    context, first_pass["quality"], first_pass["skill"], first_pass["level"]
                ):
                    log.error("筛选范围没能设到仓库页，本轮不读取任何芯片")
                    _SESSION["status"] = "filter_failed"
                    return False
                if presence:
                    # 设了筛选范围后列表长度与容量无关，只能按「详情能不能点开」
                    # 判断读到哪，所以不再按容量算排数。
                    scan_capacity = None
                    total_rows = None
                    count = len(CHIP_COLUMNS)
                else:
                    scan_capacity = capacity
                    if os.environ.get("LAA_CHIP_FILTER_SCAN_LIMIT"):
                        scan_capacity = max(
                            0, min(capacity, int(os.environ["LAA_CHIP_FILTER_SCAN_LIMIT"]))
                        )
                    total_rows = (scan_capacity + len(CHIP_COLUMNS) - 1) // len(CHIP_COLUMNS)
                    count = min(len(CHIP_COLUMNS), scan_capacity)
                _SESSION.update({
                    "capacity": capacity,
                    "scan_capacity": scan_capacity,
                    "plan": plan,
                    "dry_run": dry_run,
                    "results": [],
                    "summary": _new_summary(),
                    "total_rows": total_rows,
                    "row": 0,
                    "slots": engine._row_slots(1, count, CHIP_ROWS[0]),
                    "tail_mode": False,
                    "presence": presence,
                    "passes": passes,
                    "pass_index": 0,
                    "pass": first_pass,
                    "status": "filter_process" if (presence or scan_capacity) else "filter_done",
                })
                if presence:
                    log.info(
                        "Pipeline初始化芯片筛选：容量=%d，按筛选范围读（共%d组），第1组%s",
                        capacity, len(passes), _pass_label(first_pass),
                    )
                else:
                    log.info(
                        "Pipeline初始化芯片筛选：容量=%d，处理=%d，共%d排",
                        capacity, scan_capacity, total_rows,
                    )
                return True

            if operation == "process_slot":
                slots = _SESSION.get("slots") or []
                if not slots:
                    log.error("Pipeline请求处理芯片时没有待处理栏位")
                    return False
                slot = slots.pop(0)
                outcome = engine._process_slot(
                    context, slot, _SESSION["plan"], _SESSION["results"],
                    _SESSION["summary"], _SESSION["dry_run"],
                    presence=bool(_SESSION.get("presence")),
                )
                if _SESSION.get("presence"):
                    if outcome != "ok":
                        _advance_scope_pass(context, engine)
                    elif slots:
                        _SESSION["status"] = "filter_process"
                    else:
                        _SESSION["status"] = "filter_scroll"
                    return True
                if slots:
                    _SESSION["status"] = "filter_process"
                elif _SESSION.get("tail_mode") or _SESSION["row"] >= _SESSION["total_rows"] - 1:
                    _SESSION["status"] = "filter_done"
                else:
                    _SESSION["status"] = "filter_scroll"
                return True

            if operation == "scroll_row":
                row = _SESSION["row"]
                if engine._scroll_next_row_to_first(context, row + 1):
                    row += 1
                    _SESSION["row"] = row
                    start = row * len(CHIP_COLUMNS) + 1
                    if _SESSION.get("presence"):
                        count = len(CHIP_COLUMNS)
                    else:
                        count = min(len(CHIP_COLUMNS), _SESSION["scan_capacity"] - start + 1)
                    _SESSION["slots"] = engine._row_slots(start, count, CHIP_ROWS[0])
                    _SESSION["status"] = "filter_process"
                    return True

                if _SESSION.get("presence"):
                    log.info("上一排已满且滑不动，本组筛选结果已读完")
                    _advance_scope_pass(context, engine)
                    return True

                remaining_rows = _SESSION["total_rows"] - row - 1
                if remaining_rows > 2:
                    _SESSION["summary"]["page_failed"] += 1
                    _SESSION["status"] = "filter_failed"
                    log.error("尚余%d排但固定上滑未生效，停止以避免漏行", remaining_rows)
                    return True

                tail_slots = []
                for tail_offset in range(1, remaining_rows + 1):
                    tail_row = row + tail_offset
                    start = tail_row * len(CHIP_COLUMNS) + 1
                    count = min(len(CHIP_COLUMNS), _SESSION["scan_capacity"] - start + 1)
                    tail_slots.extend(
                        engine._row_slots(start, count, SCROLLED_CHIP_ROWS[tail_offset])
                    )
                _SESSION["slots"] = tail_slots
                _SESSION["tail_mode"] = True
                _SESSION["status"] = "filter_process" if tail_slots else "filter_done"
                return True

            if operation == "filter_finish":
                summary = _SESSION["summary"]
                capacity = _SESSION["capacity"]
                scan_capacity = _SESSION["scan_capacity"]
                presence = bool(_SESSION.get("presence"))
                passes = _SESSION.get("passes") or []
                on_chip_page = engine._is_chip_selection_page(context, engine._shot(context))
                engine._save_results(_SESSION["results"], capacity, summary)
                clean = all(summary[key] == 0 for key in (
                    "failed", "lock_state_failed", "unlock_guard_failed",
                    "verify_failed", "page_failed",
                ))
                if presence:
                    # 设了筛选后长度未知，判据是「点开的都读到了」而不是「读满容量」。
                    plan_label = "筛选结果全部"
                    completed = (
                        on_chip_page
                        and summary["attempted"] == summary["read"]
                        and clean
                    )
                else:
                    plan_label = scan_capacity
                    completed = (
                        summary["attempted"] == scan_capacity
                        and on_chip_page
                        and clean
                    )
                log.info(
                    "Pipeline芯片筛选结束检查：计划=%s，处理=%d，读取=%d，"
                    "上锁=%d，解锁=%d，无需变更=%d，仍在芯片页=%s，完成=%s",
                    plan_label, summary["attempted"], summary["read"],
                    summary["locked"], summary["unlocked"], summary["unchanged"],
                    on_chip_page, completed,
                )
                if presence and summary["read"] == 0:
                    log.warning("筛选范围下没读到任何芯片（筛选可能没有匹配项）")
                diag.judge(
                    "芯片整理·结束检查", "计划全部处理且无异常",
                    "计划=%s 处理=%d 读取=%d 仍在芯片页=%s 筛选组=%d 异常(失败/锁定/守卫/复核/翻页)=%s"
                    % (plan_label, summary["attempted"], summary["read"], on_chip_page,
                       len(passes),
                       [summary[key] for key in (
                           "failed", "lock_state_failed", "unlock_guard_failed",
                           "verify_failed", "page_failed")]),
                    ok=completed,
                )
                if not completed:
                    diag.fail(
                        "芯片整理·结束检查",
                        actual="计划=%s 处理=%d 读取=%d 仍在芯片页=%s"
                               % (plan_label, summary["attempted"], summary["read"],
                                  on_chip_page),
                        expect="计划全部处理、无失败/锁定/守卫/复核/翻页异常",
                    )
                    return False
                _SESSION["filter_done"] = True
                _set_next_phase()
                return True

            if operation == "finish":
                summary = _SESSION.get("summary") or _new_summary()
                log.info("芯片整理Pipeline全部完成")
                diag.done(
                    "芯片整理",
                    "完成 处理=%d 读取=%d 上锁=%d 解锁=%d 无需变更=%d 计划=%d 失败=%d"
                    % (summary["attempted"], summary["read"], summary["locked"],
                       summary["unlocked"], summary["unchanged"], summary["planned"],
                       summary["failed"]),
                )
                return True

            log.error("未知芯片原子操作：%s", operation)
            return False
        except ActionStopped:
            log.info("用户停止任务，芯片原子操作立即停止")
            return False
        except Exception:
            log.exception("芯片原子操作失败：%s", operation)
            return False


class ChipPipelineRecognition(CustomRecognition):
    """Expose chip session/page facts to Pipeline branching without clicking."""

    def analyze(self, context, argv):
        expected = str(_param(argv.custom_recognition_param).get("expected", ""))
        engine = _SESSION.get("engine")
        if expected.startswith("phase:"):
            return _hit({"phase": _SESSION.get("phase")}) if _SESSION.get("phase") == expected[6:] else None
        if expected.startswith("status:"):
            return _hit({"status": _SESSION.get("status")}) if _SESSION.get("status") == expected[7:] else None
        if engine is None:
            return None
        image = argv.image
        if expected == "page:chip":
            if not engine._is_chip_selection_page(context, image):
                return None
            return _hit_box(engine._capacity_box(context, image), {"page": "chip"})
        if expected == "page:decompose":
            if not engine._is_decompose_selection_page(context, image):
                return None
            return _hit_box(
                engine._text_box(
                    context, image, "ChipPageText", DECOMPOSE_ACTION_ROI, ("快捷选择",)
                ),
                {"page": "decompose"},
            )
        if expected == "page:quality":
            if not engine._is_quality_dialog(context, image):
                return None
            return _hit_box(
                engine._text_box(
                    context, image, "ChipPageText", QUALITY_DIALOG_ROI, ("确定",)
                ),
                {"page": "quality"},
            )
        if expected == "page:sell":
            if not engine._is_sell_dialog(context, image):
                return None
            return _hit_box(
                engine._text_box(
                    context, image, "ChipPageText", SELL_DIALOG_ROI, ("确定",)
                ),
                {"page": "sell"},
            )
        if expected == "page:reward":
            if not engine._is_reward_popup(context, image):
                return None
            box = engine._text_box(
                context, image, "ChipPageText", REWARD_ROI, ("点击空白处继续",)
            )
            if box is None:
                box = engine._text_box(
                    context, image, "ChipPageText", REWARD_ROI, ("获得物品",)
                )
            if box is None:
                box = tuple(scale_roi(image, REWARD_ROI))
            return _hit_box(box, {"page": "reward"})
        if expected == "page:warehouse":
            if not engine._is_warehouse(context, image):
                return None
            return _hit_box(
                engine._text_box(
                    context, image, "ChipPageText", WAREHOUSE_ROI, ("芯片",)
                ),
                {"page": "warehouse"},
            )
        if expected == "selected:zero":
            count = engine._decompose_selected_count(context, image)
            return _hit({"count": count}) if count == 0 else None
        if expected == "selected:nonzero":
            count = engine._decompose_selected_count(context, image)
            if count is None or count <= 0:
                return None
            return _hit_box(
                engine._text_box(
                    context, image, "ChipPageText", DECOMPOSE_ACTION_ROI, ("确认分解",)
                ),
                {"count": count},
            )
        return None
