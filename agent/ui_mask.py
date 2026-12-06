# -*- coding: utf-8 -*-
"""通用遮罩与六类 UI 能力的 Maa 自定义识别/动作注册。

参数、判据、阈值只在 `ui_common.py` 存一份；本文件只做 Maa 适配：
取帧、点击/滑动、复核、留帧、事件日志。

注册清单：
  ui_mask_probe / ui_button_state / ui_confirm_guard / resource_gate（识别）
  ui_mask_close / ui_mask_snapshot / smart_back / ui_swipe /
  ui_confirm_cancel / task_skip / pass_claim / pass_open / task_open（动作）

日志统一 `laa.action`，事件流水 `logs/ui_mask_events.jsonl`。
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import ui_common

import diag

log = logging.getLogger("laa.action")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"
MASK_FAIL_DIR = LOG_DIR / "mask_fail"
EVENT_PATH = LOG_DIR / "ui_mask_events.jsonl"

FULL_ROI = [0, 0, 1280, 720]
CONFIRM_ROI = [320, 280, 640, 220]
BACK_TEMPLATE = "StartUp/BackButton.png"

OCR_NODE = "UiMaskOCR"
TPL_NODE = "UiMaskTemplate"
OCR_THRESHOLD = 0.3
TEMPLATE_THRESHOLD = 0.8
# 与 mainstory_pipeline.SWEEP_ENABLED_BRIGHT 同口径，不下调。
SWEEP_ENABLED_BRIGHT = 140
# 与 my_action.VerifiedClickAction.change_threshold 默认值一致。
BACK_CHANGE_THRESHOLD = 5.0
# mainstory _frame_diff 注释口径：diff 明显 >4 视为发生位移。
# P-144 起判据（稳定阈值 / 位移阈值 / 取样 ROI）统一在 ui_common 单一来源，这里只是旧引用的别名。
SWIPE_STABLE_THRESHOLD = ui_common.SWIPE_STABLE_THRESHOLD

CANCEL_WORDS = ("取消", "否")
OK_WORDS = ("确定", "确认", "是")


def _param(argv) -> dict:
    """解析节点参数；兼容 override 双重编码（同 my_action.cost_guard 写法）。"""
    raw = getattr(argv, "custom_action_param", None)
    if raw is None:
        raw = getattr(argv, "custom_recognition_param", None)
    if isinstance(raw, dict):
        return raw
    raw = raw or "{}"
    try:
        data = json.loads(raw)
        if isinstance(data, str):
            data = json.loads(data)
    except (json.JSONDecodeError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


def _shot(context: Context):
    return context.tasker.controller.post_screencap().wait().get()


def _event(category: str, preset: str = "", action: str = "", attempt=None,
           count=None, result: str = "", detail: str = "") -> None:
    """追加一行事件流水；写失败不影响主流程。"""
    entry = {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "category": category,
        "preset": preset,
        "action": action,
        "attempt": attempt,
        "count": count,
        "result": result,
        "detail": detail,
    }
    try:
        EVENT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with EVENT_PATH.open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        log.warning("UI 事件写入失败（不影响主流程）：%s", exc)


def _save_frame(context: Context, label: str, image=None):
    """失败留帧到 logs/mask_fail/；cv2 优先（同 store_purchase），PIL 兜底。

    image 给了就直接存这一帧（判据用的正是这一帧，避免重新截屏再存一张对不上的图）。
    """
    try:
        MASK_FAIL_DIR.mkdir(parents=True, exist_ok=True)
        if image is None:
            image = _shot(context)
        safe = re.sub(r"[^\w\u4e00-\u9fff-]", "_", str(label or "frame"))
        path = MASK_FAIL_DIR / f"{safe}_{time.strftime('%Y%m%d_%H%M%S')}.png"
        try:
            import cv2

            cv2.imwrite(str(path), image)
        except Exception:
            from PIL import Image

            Image.fromarray(image[:, :, ::-1]).save(path)
        return path
    except Exception as exc:  # 存帧失败不影响主流程
        log.warning("存帧失败 %s: %s", label, exc)
        return None


def _box_xywh(box):
    """把 MaaFramework box 统一成 (x, y, w, h)。"""
    if box is None:
        return None
    try:
        x = getattr(box, "x", None)
        y = getattr(box, "y", None)
        w = getattr(box, "width", None)
        h = getattr(box, "height", None)
        if None not in (x, y, w, h):
            return int(x), int(y), int(w), int(h)
        return int(box[0]), int(box[1]), int(box[2]), int(box[3])
    except (TypeError, IndexError, ValueError, AttributeError):
        return None


def _ocr_items(context: Context, image, roi) -> list[tuple[str, tuple]]:
    """ROI 内 OCR，返回 [(text, (x,y,w,h))]；异常按空结果处理。"""
    try:
        result = context.run_recognition(
            OCR_NODE,
            image,
            pipeline_override={
                OCR_NODE: {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": [],
                    "threshold": OCR_THRESHOLD,
                }
            },
        )
    except Exception as exc:
        log.warning("OCR 调用异常：%s", exc)
        return []
    items = []
    if not result:
        return items
    candidates = [getattr(result, "best_result", None)]
    candidates.extend(getattr(result, "all_results", None) or [])
    seen = set()
    for item in candidates:
        text = getattr(item, "text", None)
        box = _box_xywh(getattr(item, "box", None))
        if text is None or box is None:
            continue
        key = (str(text), box)
        if key in seen:
            continue
        seen.add(key)
        items.append((str(text), box))
    return items


def _ocr_first_match(context: Context, image, roi, words, threshold=OCR_THRESHOLD):
    """ROI 内 OCR（阈值由调用方给），返回首个包含 words 的 (text, box, score)。

    与 `_ocr_items` 的区别：这里必须用调用方的阈值（主界面门禁的「补给站」用
    `HOME_GUARD.anchor.ocr_threshold`=0.6，而不是全局 `OCR_THRESHOLD`=0.3），
    并把分数带回日志，便于区分「0.6 命中」与「0.3 命中」。
    """
    try:
        result = context.run_recognition(
            OCR_NODE,
            image,
            pipeline_override={
                OCR_NODE: {
                    "recognition": "OCR",
                    "roi": list(roi),
                    "expected": [],
                    "threshold": float(threshold),
                }
            },
        )
    except Exception as exc:
        log.warning("OCR 调用异常：%s", exc)
        return "", None, 0.0
    if not result:
        return "", None, 0.0
    candidates = [getattr(result, "best_result", None)]
    candidates.extend(getattr(result, "all_results", None) or [])
    for item in candidates:
        text = getattr(item, "text", None)
        box = _box_xywh(getattr(item, "box", None))
        if text is None or box is None:
            continue
        flat = str(text).replace(" ", "")
        if any(str(word) in flat for word in words):
            score = float(getattr(item, "score", 0.0) or 0.0)
            # 阈值在识别调用里已下发；这里再挡一次，避免 all_results 带出低于阈值的候选，
            # 保证 HOME_GUARD.anchor.ocr_threshold 的取值不被静默绕过。
            if score < float(threshold):
                continue
            return str(text), box, score
    return "", None, 0.0


def _template(context: Context, image, template: str, roi, threshold=TEMPLATE_THRESHOLD):
    """模板匹配，返回 (score, box)；无命中 score=0.0。"""
    try:
        result = context.run_recognition(
            TPL_NODE,
            image,
            pipeline_override={
                TPL_NODE: {
                    "recognition": "TemplateMatch",
                    "template": [str(template)],
                    "roi": list(roi),
                    "threshold": float(threshold),
                }
            },
        )
    except Exception as exc:
        log.warning("模板匹配异常：%s", exc)
        return 0.0, None
    best = getattr(result, "best_result", None) if result else None
    if best is None:
        return 0.0, None
    score = float(getattr(best, "score", 0.0) or 0.0)
    return score, _box_xywh(getattr(best, "box", None))


def _find_text_box(items, words, exclude=()):
    """在 OCR 结果里找首个包含 words 且不含 exclude 的框。"""
    for text, box in items:
        flat = text.replace(" ", "")
        if any(token in flat for token in exclude):
            continue
        if any(word in flat for word in words):
            return box, text
    return None, ""


def _dialog_text(context: Context, image, roi) -> str:
    return " ".join(text for text, _ in _ocr_items(context, image, roi))


def _confirm_hit(text: str) -> tuple[bool, str]:
    """二次确认命中：取消/否 + 确定/确认/是 同时出现，且不含白名单任一词。"""
    cancel = any(word in text for word in CANCEL_WORDS)
    confirm = any(word in text for word in OK_WORDS)
    white = next((word for word in ui_common.CONFIRM_WHITELIST if word in text), None)
    if white:
        return False, f"白名单：{white}"
    if cancel and confirm:
        return True, "非白名单二次确认"
    return False, "缺少取消/确定配对"


def _normalize_mask_spec(spec: dict) -> dict:
    """模板类 preset 没写 verify_template 时，用同 roi/模板/0.8 复核消失。"""
    out = dict(spec)
    if out.get("kind") == "template" and not out.get("verify_template"):
        out["verify_template"] = {
            "roi": list(out.get("roi") or FULL_ROI),
            "template": out["template"],
            "threshold": TEMPLATE_THRESHOLD,
        }
    if out.get("verify_absent") and not out.get("verify_roi"):
        out["verify_roi"] = list(out.get("roi") or FULL_ROI)
    return out


def _mask_spec(param: dict, argv) -> tuple[str, dict | None]:
    """preset 优先查 MASK_SPECS；否则按内联写法（spec §1.4 展开稿）组装。"""
    preset = str(param.get("preset") or "").strip()
    if preset:
        spec = ui_common.MASK_SPECS.get(preset)
        if spec is None:
            log.error("遮罩关闭：未登记的 preset %s", preset)
            return preset, None
        return preset, _normalize_mask_spec(spec)

    name = str(param.get("mask") or getattr(argv, "node_name", "") or "mask")
    verify_ocr = param.get("verify_ocr") or {}
    verify_tpl = param.get("verify_template") or {}
    if not isinstance(verify_ocr, dict):
        verify_ocr = {}
    if not isinstance(verify_tpl, dict):
        verify_tpl = {}
    spec = {
        "kind": "template" if (param.get("template") or verify_tpl.get("template")) else "ocr",
        "roi": list(param.get("roi") or getattr(argv, "roi", None) or FULL_ROI),
        "template": param.get("template") or verify_tpl.get("template"),
        "target": param.get("target"),
        "target_offset": param.get("target_offset"),
        "confirm": param.get("confirm"),
        "verify_roi": verify_ocr.get("roi") or param.get("roi") or FULL_ROI,
        "verify_absent": verify_ocr.get("absent") or param.get("verify_absent"),
        "verify_template": verify_tpl or None,
        "retries": int(param.get("retries") or 0),
        "delay": float(param.get("delay") or 1.0),
    }
    return name, _normalize_mask_spec(spec)


def _probe_box(context: Context, image, spec: dict, threshold=TEMPLATE_THRESHOLD):
    """按遮罩配置定位识别框：OCR 命中项或模板命中框。

    模板分支必须同时校验 `score >= threshold`：引擎可能返回低于阈值的
    相似模板框（实测子页 0.5 分），只看「框非空」会把无遮罩的页面当成有遮罩，
    后续 `_resolve_point` 又取不到可点坐标，白耗一轮。存在性判定统一走
    `_probe_preset`，本函数只负责「已确认存在后取框」。
    """
    roi = list(spec.get("roi") or FULL_ROI)
    if spec.get("kind") == "template":
        score, box = _template(context, image, spec.get("template"), roi, float(threshold))
        if box is None or score < float(threshold):
            return None
        return box
    items = _ocr_items(context, image, roi)
    expected = [str(value) for value in (spec.get("expected") or [])]
    for text, box in items:
        if any(token in text for token in expected):
            return box
    return None


def _resolve_point(context: Context, image, spec: dict):
    """确定点击点：confirm 文本框中心 > target 绝对点 > target_offset > 识别框中心。"""
    confirm = spec.get("confirm")
    if confirm:
        roi = list(confirm.get("roi") or FULL_ROI)
        words = [str(value) for value in (confirm.get("expected") or ["确定"])]
        items = _ocr_items(context, image, roi)
        box, text = _find_text_box(items, words, exclude=("上限", "仓库", "是否"))
        if box is None:
            log.error("遮罩[%s] confirm 区未找到按钮（OCR=%r）", spec.get("mask") or "confirm",
                      " ".join(t for t, _ in items)[:60])
            return None
        return int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)
    target = spec.get("target")
    if target:
        return int(target[0]), int(target[1])
    offset = spec.get("target_offset")
    if offset:
        box = _probe_box(context, image, spec)
        if box is None:
            return None
        return int(box[0] + offset[0]), int(box[1] + offset[1])
    if spec.get("kind") in ("template", "combo"):
        # combo 与 template 一样只点识别框中心：combo 的框是右上 X 模板框（P-231：
        # 绝不点「点击购买」——它在 ROI 下方 [774,579]，离 X 框 [1094,126] 很远）。
        score, box = _template(context, image, spec.get("template"), list(spec.get("roi") or FULL_ROI))
        if box is None or score < TEMPLATE_THRESHOLD:
            return None
        return int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)
    box = _probe_box(context, image, spec)
    if box is None:
        return None
    return int(box[0] + box[2] // 2), int(box[1] + box[3] // 2)


def _verify_closed(context: Context, spec: dict) -> tuple[bool, str]:
    """复核遮罩是否消失：verify_absent 全部不在 / 模板分数低于阈值。"""
    absent = [str(value) for value in (spec.get("verify_absent") or [])]
    if absent:
        joined = _dialog_text(context, _shot(context), spec.get("verify_roi") or spec.get("roi") or FULL_ROI)
        remain = [token for token in absent if token in joined]
        if remain:
            return False, f"仍含 {'/'.join(remain)}（OCR={joined[:60]}）"
        return True, "标题已消失"
    vtpl = spec.get("verify_template")
    if vtpl:
        threshold = float(vtpl.get("threshold") or TEMPLATE_THRESHOLD)
        score, box = _template(
            context, _shot(context), vtpl.get("template"),
            list(vtpl.get("roi") or spec.get("roi") or FULL_ROI), threshold,
        )
        if box is not None and score >= threshold:
            return False, f"模板仍命中 score={score:.3f}（阈值 {threshold}）"
        return True, f"模板已消失 score={score:.3f}"
    return True, "未配置复核（纯空白点击）"


def _probe_preset(context: Context, image, preset: str):
    """单种遮罩探测：命中返回 (box, detail)，未命中 box 为 None。"""
    spec = ui_common.MASK_SPECS.get(preset)
    if spec is None:
        log.error("ui_mask_probe：未登记的遮罩 preset %r", preset)
        return None, {"preset": preset, "error": "unregistered"}
    if spec.get("kind") == "combo":
        # P-231 双锚点：标题 OCR 与右上 X 模板必须同时命中才认。
        # 只有模板会把「物品详情浮卡」误判成促销弹窗（同一颗 X，0.986）。
        anchor = spec.get("anchor") or {}
        title, title_box, title_score = _ocr_first_match(
            context, image, anchor.get("roi") or FULL_ROI,
            [str(value) for value in (anchor.get("expected") or [])],
            float(anchor.get("threshold") or OCR_THRESHOLD),
        )
        tpl_threshold = float(spec.get("template_threshold") or TEMPLATE_THRESHOLD)
        tpl_score, tpl_box = _template(
            context, image, spec.get("template"), spec.get("roi") or FULL_ROI, tpl_threshold
        )
        detail = {
            "preset": preset, "kind": "combo",
            "title": title, "title_score": round(title_score, 3),
            "title_box": list(title_box) if title_box else None,
            "tpl_score": round(tpl_score, 3),
            "tpl_box": list(tpl_box) if tpl_box else None,
            "tpl_threshold": tpl_threshold,
        }
        if not title or tpl_box is None or tpl_score < tpl_threshold:
            return None, detail
        # 返回 X 模板框：点击点由 _resolve_point 取框中心 = 右上 X，绝不落在「点击购买」。
        return tpl_box, detail
    if spec.get("kind") == "template":
        score, box = _template(
            context, image, spec.get("template"), spec.get("roi") or FULL_ROI, TEMPLATE_THRESHOLD
        )
        detail = {"preset": preset, "kind": "template", "score": round(score, 3)}
        if box is None or score < TEMPLATE_THRESHOLD:
            return None, detail
        return box, detail
    items = _ocr_items(context, image, spec.get("roi") or FULL_ROI)
    expected = [str(value) for value in (spec.get("expected") or [])]
    for text, box in items:
        if any(token in text for token in expected):
            return box, {"preset": preset, "kind": "ocr", "text": text}
    return None, {"preset": preset, "kind": "ocr"}


def _residual_after_close(context: Context) -> str:
    """关掉一个遮罩后复核：新截一帧按 any 再探，返回仍命中的 preset 名；一屏干净返回 "none"。

    这是「点完之后怎么确认真的没了」的判定：关掉当前遮罩不等于这一屏干净，
    还要看有没有第二种遮罩（剩下的交给调用方那一圈 [JumpBack]通用-遮罩处理 继续关）。
    """
    try:
        image = _shot(context)
    except Exception as exc:  # noqa: BLE001
        return "shot_error:%s" % exc.__class__.__name__
    for item in ui_common.MASK_ANY_ORDER:
        box, _detail = _probe_preset(context, image, item)
        if box is not None:
            return item
    return "none"


@AgentServer.custom_recognition("ui_mask_probe")
class UiMaskProbeRecognition(CustomRecognition):
    """按 preset 识别遮罩是否存在：OCR 文本命中或模板命中即返回识别框。

    preset="any" 时按 ui_common.MASK_ANY_ORDER 逐个探测，命中即返回，
    供 通用-遮罩处理 做识别闸门（DirectHit 恒命中会在 JumpBack 链里死循环）。
    """

    def analyze(self, context, argv):
        param = _param(argv)
        preset = str(param.get("mask") or param.get("preset") or "").strip()
        image = getattr(argv, "image", None)
        if image is None:
            image = _shot(context)
        if preset == "any":
            order = ui_common.MASK_ANY_ORDER
        else:
            order = [preset]
        for item in order:
            box, detail = _probe_preset(context, image, item)
            if box is None:
                continue
            log.info("遮罩探测[%s] 命中 %s", item, detail)
            _event("mask", item, "probe", None, None, "hit", str(detail)[:120])
            return CustomRecognition.AnalyzeResult(box=box, detail=detail)
        return None


def _close_mask(context: Context, preset: str, spec: dict) -> tuple[bool, str]:
    """按遮罩配置点击并复核消失；ui_mask_close 与 ensure_main 共用这一份实现。

    返回 (是否关掉, 最后一次复核读数说明)；不在这里留帧，由调用方决定证据口径。
    """
    retries = max(0, int(spec.get("retries") or 0))
    delay = float(spec.get("delay") or 1.0)
    attempts = 1 + retries
    detail = "未执行点击"
    for attempt in range(1, attempts + 1):
        image = _shot(context)
        point = _resolve_point(context, image, spec)
        if point is None:
            log.error("遮罩[%s] 第%d次无可用点击坐标", preset, attempt)
            _event("mask", preset, "click", attempt, None, "failed", "无点击坐标")
            return False, "无点击坐标"
        context.tasker.controller.post_click(point[0], point[1]).wait()
        log.info("遮罩[%s] 第%d次点击 @(%d,%d)", preset, attempt, point[0], point[1])
        time.sleep(delay)
        ok, detail = _verify_closed(context, spec)
        if ok:
            residual = _residual_after_close(context)
            log.info("遮罩[%s] 已关闭（第%d次）：%s；残余 %s", preset, attempt, detail, residual)
            _event(
                "mask", preset, "click", attempt, None, "closed",
                f"point={point} {detail} residual={residual}",
            )
            return True, detail
        log.warning("遮罩[%s] 第%d次未关闭：%s", preset, attempt, detail)
        _event("mask", preset, "click", attempt, None, "retry", f"point={point} {detail}")
    return False, detail


@AgentServer.custom_action("ui_mask_close")
class UiMaskCloseAction(CustomAction):
    """关闭遮罩并复核消失；全部失败留帧 + log.error，返回 False。

    custom_action_param: {"preset": "item_popup"} 或内联
    {"mask": "...", "target": [...], "verify_ocr": {...}, "verify_template": {...}}。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        preset, spec = _mask_spec(param, argv)
        if spec is None:
            return False
        if spec.get("action") == "wait_login":
            log.error("遮罩[%s] 属登录恢复（禁止点取消），不在 ui_mask_close 内点击", preset)
            return False

        attempts = 1 + max(0, int(spec.get("retries") or 0))
        ok, detail = _close_mask(context, preset, spec)
        if ok:
            return True

        path = _save_frame(context, preset)
        log.error("遮罩[%s] 关闭失败，已留帧 %s", preset, path)
        _event("mask", preset, "click", attempts, None, "failed", f"留帧 {path}")
        diag.fail("遮罩关闭", actual="第 %d 次点击后复核仍未关闭；最后读数 %s" % (attempts, detail),
                  expect="关闭后复核读数低于阈值", frame=str(path), step="遮罩[%s]" % preset)
        return False


@AgentServer.custom_action("ui_mask_snapshot")
class UiMaskSnapshotAction(CustomAction):
    """只留证据：抓帧存 logs/mask_fail/，写事件，返回 True（不改变任务结果）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        label = str(param.get("label") or "mask_fail")
        reason = str(param.get("reason") or "")
        path = _save_frame(context, label)
        log.warning("遮罩留帧[%s]：%s -> %s", label, reason, path)
        _event("mask", label, "snapshot", None, None, "saved" if path else "failed", reason)
        return True


@AgentServer.custom_action("smart_back")
class SmartBackAction(CustomAction):
    """按 BACK_TABLE 查表返回；个人面板只点空白，禁止 BACK（会退出游戏）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        page = str(param.get("page") or "").strip()
        image = _shot(context)
        joined = _dialog_text(context, image, FULL_ROI)

        if page:
            entry = next((item for item in ui_common.BACK_TABLE if item["id"] == page), None)
            if entry is None:
                log.error("smart_back：未登记的页面 %r", page)
                return False
            return self._execute(context, entry)

        for entry in ui_common.BACK_TABLE:
            anchors = entry.get("anchor") or []
            if not anchors:
                continue
            # 任一锚点命中即按该页处理：漏检会走到 BACK，对个人面板是禁止动作。
            if any(token in joined for token in anchors):
                log.info("返回查表命中页面：%s", entry["id"])
                return self._execute(context, entry)
        return self._back_key(context)

    def _execute(self, context: Context, entry: dict) -> bool:
        page_id = entry["id"]
        action = entry["action"]
        if action == "click_blank":
            point = entry["point"]
            context.tasker.controller.post_click(int(point[0]), int(point[1])).wait()
            log.info("返回[%s] 点空白 @(%d,%d)，禁止 BACK", page_id, point[0], point[1])
            time.sleep(0.8)
            after = _dialog_text(context, _shot(context), FULL_ROI)
            if not any(token in after for token in entry.get("anchor") or []):
                _event("back", page_id, action, None, None, "closed", "面板已关闭")
                return True
            log.error("返回[%s] 点空白后面板仍在，不改用 BACK", page_id)
            _event("back", page_id, action, None, None, "failed", "面板未关闭且不改用 BACK")
            return False

        if action == "click_text":
            items = _ocr_items(context, _shot(context), FULL_ROI)
            box, text = _find_text_box(items, [entry["text"]])
            if box is None:
                log.error("返回[%s] 未找到文本「%s」", page_id, entry["text"])
                _event("back", page_id, action, None, None, "failed", f"未找到{entry['text']}")
                return False
            x = box[0] + box[2] // 2
            y = box[1] + box[3] // 2
            context.tasker.controller.post_click(x, y).wait()
            log.info("返回[%s] 点击「%s」@(%d,%d)", page_id, text, x, y)
            time.sleep(0.8)
            after = _dialog_text(context, _shot(context), FULL_ROI)
            gone = not any(token in after for token in entry.get("anchor") or [])
            _event("back", page_id, action, None, None, "closed" if gone else "failed",
                   f"点击「{text}」")
            return gone

        if action == "click_back_template":
            image = _shot(context)
            score, box = _template(context, image, BACK_TEMPLATE, FULL_ROI)
            if box is None or score < TEMPLATE_THRESHOLD:
                log.error("返回[%s] 未命中返回模板 %s（score=%.3f）", page_id, BACK_TEMPLATE, score)
                _event("back", page_id, action, None, None, "failed", f"模板 score={score:.3f}")
                return False
            x = box[0] + box[2] // 2
            y = box[1] + box[3] // 2
            context.tasker.controller.post_click(x, y).wait()
            log.info("返回[%s] 点击返回模板 @(%d,%d)", page_id, x, y)
            time.sleep(1.0)
            after_score, _after_box = _template(context, _shot(context), BACK_TEMPLATE, FULL_ROI)
            ok = after_score < TEMPLATE_THRESHOLD
            _event("back", page_id, action, None, None, "closed" if ok else "failed",
                   f"点击后 score={after_score:.3f}")
            return ok

        if action == "keyevent_back":
            return self._back_key(context)

        log.error("smart_back：未实现的动作 %r（page=%s）", action, page_id)
        return False

    def _back_key(self, context: Context) -> bool:
        """无锚点兜底 KEYCODE_BACK；点后必须复核画面变化，不变判失败。"""
        before = _shot(context)
        context.tasker.controller.post_press_key(4).wait()
        time.sleep(0.8)
        diff = ui_common.frame_diff(before, _shot(context))
        ok = diff >= BACK_CHANGE_THRESHOLD
        log.warning("返回[sub_panel] BACK 后画面差 %.2f（阈值 %.1f）", diff, BACK_CHANGE_THRESHOLD)
        _event("back", "sub_panel", "keyevent_back", None, None,
               "closed" if ok else "failed", f"画面差 {diff:.2f}")
        return ok


@AgentServer.custom_action("ui_swipe")
class UiSwipeAction(CustomAction):
    """按 SWIPE_PRESETS 执行滑动，并把「滑了但没有位移」判成失败（P-144）。

    判据：滑动前后在 spec["diff_roi"]（缺省整帧）上比 frame_diff，结果交给 ui_common.swipe_verdict。
    - require_move 的预设（slow_left_verified）：位移 < SWIPE_MOVE_THRESHOLD ⇒ diag.fail + 留帧 +
      return False，pipeline 走本节点 on_error（深塔：→左滑2→活动卡未找到 abort），不再
      「动作返回成功但画面零变化」；
    - 其余预设（slow_left / scroll_top）：只记录判据结果，控制流不变（共用节点要单独评估爆炸半径）；
    - stop_on_stable 的预设：连续两帧稳定即停。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        preset = str(param.get("preset") or "slow_left")
        spec = ui_common.SWIPE_PRESETS.get(preset)
        if spec is None:
            log.error("ui_swipe：未登记的 preset %r", preset)
            return False

        begin = spec["begin"]
        end = spec["end"]
        duration = int(spec["duration"])
        repeat = max(1, int(spec.get("repeat") or 1))
        stable_stop = bool(spec.get("stop_on_stable"))
        require_move = bool(spec.get("require_move"))
        roi = spec.get("diff_roi")
        stable_hits = 0
        count = 0
        for index in range(repeat):
            before = _shot(context)
            context.tasker.controller.post_swipe(
                int(begin[0]), int(begin[1]), int(end[0]), int(end[1]), duration
            ).wait()
            time.sleep(0.8)
            after = _shot(context)
            diff = ui_common.frame_diff_roi(before, after, roi)
            ok, label = ui_common.swipe_verdict(spec, diff)
            count += 1
            log.info(
                "滑动[%s] 第%d次 画面差 %.2f（取样=%s）判据=%s",
                preset, count, diff, roi or "整帧", label,
            )
            _event("swipe", preset, "swipe", index + 1, count, label,
                   f"diff={diff:.2f} roi={roi or 'full'} begin={begin}")
            if not ok:
                # 「动作成功但无状态变化」= 不可判定，必须转成明确失败走 on_error（项目约定：先 diag.fail）
                frame = _save_frame(context, f"swipe_{preset}_ineffective", image=after)
                diag.fail(
                    True,
                    f"滑动[{preset}] 无可观测位移：{roi or '整帧'} 画面差 {diff:.2f}"
                    f" < 阈值 {ui_common.SWIPE_MOVE_THRESHOLD}",
                    expect=(
                        f"滑动前后 {roi or '整帧'} 应有位移（实机真位移 13.17 / 无效 0.00）；"
                        f"起点 {begin} 落在卡行留白或手势被吞即为此现场"
                    ),
                    frame=frame,
                    step="ui_swipe",
                )
                return False
            if stable_stop:
                stable_hits = stable_hits + 1 if diff < ui_common.SWIPE_STABLE_THRESHOLD else 0
                if stable_hits >= 2:
                    log.info("滑动[%s] 连续两帧稳定，提前停止（共%d次）", preset, count)
                    break
        log.info("滑动[%s] 结束，共%d次（require_move=%s）", preset, count, require_move)
        return True


@AgentServer.custom_recognition("ui_button_state")
class UiButtonStateRecognition(CustomRecognition):
    """按钮可点/灰态：bright 模式按亮度阈值，color 模式按选项通道差。"""

    def analyze(self, context, argv):
        param = _param(argv)
        preset = str(param.get("preset") or "")
        mode = str(param.get("mode") or "bright").lower()
        want = str(param.get("want") or "enabled").lower()
        image = getattr(argv, "image", None)
        if image is None:
            image = _shot(context)

        point = param.get("point")
        roi = param.get("roi")
        if roi is None and point is not None:
            x, y = int(point[0]), int(point[1])
            roi = [x - 35, y - 13, 70, 26]
        if roi is None:
            log.error("ui_button_state：缺少 roi/point（preset=%s），无法判态", preset)
            return None
        roi = [int(value) for value in roi]

        brightness = ui_common.mean_brightness(image, roi)
        threshold = None
        if mode == "color":
            sample = list(point) if point is not None else [
                roi[0] + roi[2] // 2, roi[1] + roi[3] // 2,
            ]
            state = ui_common.read_option_state(image, sample)
            if want == "disabled":
                hit = state == "gray"
            else:
                hit = state == "gold"
        else:
            threshold = float(param.get("threshold") or SWEEP_ENABLED_BRIGHT)
            state = "bright" if brightness >= threshold else "gray"
            if want == "disabled":
                hit = state == "gray"
            else:
                hit = state == "bright"

        detail = {
            "preset": preset,
            "mode": mode,
            "state": state,
            "brightness": round(brightness, 1),
            "threshold": threshold,
            "want": want,
        }
        log.info(
            "按钮判态[%s] mode=%s state=%s brightness=%.1f threshold=%s want=%s",
            preset, mode, state, brightness, threshold, want,
        )
        _event("state", preset, "probe", None, None, str(state),
               f"brightness={brightness:.1f} threshold={threshold}")
        if not hit:
            return None
        return CustomRecognition.AnalyzeResult(box=tuple(roi), detail=detail)


@AgentServer.custom_recognition("ui_confirm_guard")
class UiConfirmGuardRecognition(CustomRecognition):
    """二次确认框守卫：取消/否 + 确定/确认/是 同时出现，且不含白名单词。"""

    def analyze(self, context, argv):
        image = getattr(argv, "image", None)
        if image is None:
            image = _shot(context)
        text = _dialog_text(context, image, CONFIRM_ROI)
        hit, reason = _confirm_hit(text)
        if not hit:
            return None
        log.warning("二次确认框命中（%s）：%s", reason, text[:80])
        _event("confirm", "dialog", "guard", None, None, "hit", text[:160])
        return CustomRecognition.AnalyzeResult(
            box=tuple(CONFIRM_ROI),
            detail={"dialog_text": text, "reason": reason},
        )


@AgentServer.custom_action("ui_confirm_cancel")
class UiConfirmCancelAction(CustomAction):
    """白名单外的二次确认一律点「取消」，点后复核对话框消失。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        box = _box_xywh(getattr(argv, "box", None))
        roi = list(box) if box else list(CONFIRM_ROI)
        items = _ocr_items(context, _shot(context), roi)
        target = None
        for text, item_box in items:
            flat = text.replace(" ", "")
            # 跳过「是否…」这类对话框正文，避免点到描述文字。
            if "是否" in flat:
                continue
            if "取消" in flat or flat in ("否", "不要"):
                target = item_box
                break
        if target is None:
            path = _save_frame(context, "confirm_no_cancel")
            log.error("二次确认取消：识别框内未找到「取消/否」，已留帧 %s", path)
            _event("confirm", "dialog", "cancel", None, None, "failed", f"未找到取消按钮，留帧 {path}")
            return False

        x = target[0] + target[2] // 2
        y = target[1] + target[3] // 2
        context.tasker.controller.post_click(x, y).wait()
        log.warning("二次确认默认取消：点击「取消」@(%d,%d)", x, y)
        time.sleep(0.8)

        after = _dialog_text(context, _shot(context), roi)
        still_hit, reason = _confirm_hit(after)
        if still_hit:
            path = _save_frame(context, "confirm_failed")
            log.error("二次确认取消后对话框仍在（%s），已留帧 %s", reason, path)
            _event("confirm", "dialog", "cancel", None, None, "failed", f"{reason}，留帧 {path}")
            return False
        _event("confirm", "dialog", "cancel", None, None, "closed", reason)
        return True


@AgentServer.custom_recognition("resource_gate")
class ResourceGateRecognition(CustomRecognition):
    """体力/次数闸：OCR RESOURCE_ROIS，cur >= need 命中，否则未命中。"""

    def analyze(self, context, argv):
        param = _param(argv)
        preset = str(param.get("preset") or "")
        roi = ui_common.RESOURCE_ROIS.get(preset)
        if roi is None:
            log.error("resource_gate：未登记的资源 preset %r", preset)
            return None
        try:
            need = int(param.get("need") or 1)
        except (TypeError, ValueError):
            need = 1

        image = getattr(argv, "image", None)
        if image is None:
            image = _shot(context)
        joined = _dialog_text(context, image, roi)
        parsed = ui_common.parse_count(joined)
        if parsed is None:
            log.error("资源[%s] 读不到 cur/max（OCR=%r）", preset, joined[:60])
            _event("resource", preset, "gate", None, None, "unreadable", joined[:120])
            return None

        cur, maximum = parsed
        enough = cur >= need
        log.info("资源[%s] %d/%d need=%d 足够=%s", preset, cur, maximum, need, enough)
        _event("resource", preset, "gate", None, cur,
               "pass" if enough else "skip", f"{cur}/{maximum} need={need}")
        if not enough:
            return None
        return CustomRecognition.AnalyzeResult(
            box=tuple(roi),
            detail={"preset": preset, "cur": cur, "max": maximum, "need": need},
        )


@AgentServer.custom_action("task_skip")
class TaskSkipAction(CustomAction):
    """资源不足时终端跳过：只写 WARNING + 事件，不购买、不兑换。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        reason = str(param.get("reason") or "体力/次数不足，跳过并记录；不购买、不兑换")
        log.warning("任务跳过（不购买、不兑换）：%s", reason)
        _event("resource", str(param.get("preset") or ""), "skip", None, None, "skip", reason)
        return True


def _guard_overlay(context: Context, image):
    """顶层遮罩判据：按 blocker_presets 逐个探测，命中即返回 (preset, detail)。

    主界面的 anchor（右下「补给站」）与顶栏资源图标都在底栏/顶栏，付费/公告类模态弹窗
    只盖中央，两者同帧可见并不等于无弹窗。这里复用通用遮罩判据做一次同帧探测：
    命中任一遮罩就说明页面顶层还有东西，判 not_main，由恢复阶梯关闭后重判。
    """
    spec = ui_common.HOME_GUARD
    for preset in spec.get("blocker_presets") or ui_common.MASK_ANY_ORDER:
        if preset not in ui_common.MASK_SPECS:
            continue
        box, detail = _probe_preset(context, image, preset)
        if box is not None:
            return preset, detail
    return "", {}


def _guard_main_state(context: Context, image):
    """主界面判据：右下「补给站」OCR 命中 且 顶栏至少一个资源图标命中 且 无顶层遮罩。

    单看 anchor/图标都可能误判（订单库/基地会保留部分顶栏元素；模态弹窗也只盖中央），
    故三者取与；返回值第二项是给日志/事件用的读数明细，失败时直接进 diag.fail。
    """
    spec = ui_common.HOME_GUARD
    anchor = spec["anchor"]
    threshold = float(anchor.get("ocr_threshold") or OCR_THRESHOLD)
    anchor_text, _box, anchor_score = _ocr_first_match(
        context, image, anchor["roi"], anchor["expected"], threshold
    )
    icons = {}
    for template in spec["resource_templates"]:
        score, _box = _template(context, image, template, spec["resource_roi"],
                                spec["resource_threshold"])
        icons[template] = round(score, 3)
    icon_ok = any(score >= spec["resource_threshold"] for score in icons.values())
    detail = {
        "anchor": anchor_text,
        "anchor_ok": bool(anchor_text),
        "anchor_score": round(anchor_score, 3),
        "anchor_threshold": threshold,
        "icons": icons,
        "icon_ok": icon_ok,
    }
    if not (anchor_text and icon_ok):
        return False, detail

    overlay, overlay_detail = _guard_overlay(context, image)
    detail["overlay"] = overlay
    if overlay:
        detail["overlay_detail"] = overlay_detail
    return not overlay, detail


def _guard_clock_box(context: Context, image):
    """待机页时钟：与 通用-待机唤醒 同 roi/正则/阈值，命中返回识别框。"""
    spec = ui_common.HOME_GUARD["standby"]
    try:
        result = context.run_recognition(
            OCR_NODE,
            image,
            pipeline_override={
                OCR_NODE: {
                    "recognition": "OCR",
                    "roi": list(spec["roi"]),
                    "expected": [spec["pattern"]],
                    "threshold": float(spec["threshold"]),
                }
            },
        )
    except Exception as exc:
        log.warning("主界面门禁：待机时钟 OCR 异常 %s", exc)
        return None
    best = getattr(result, "best_result", None) if result else None
    return _box_xywh(getattr(best, "box", None)) if best is not None else None


PASS_CLAIM_STATE = {"claimed": 0, "stages": []}


def _pass_claim_pending(items):
    """行内是否还有「领取」可点（排除「已领取」「全部领取」这类常驻/已完成文案）。"""
    box, text = _find_text_box(
        items, ["领取"], exclude=("已领取", "全部领取", "领取奖励", "已全部领取")
    )
    return box, text


PASS_CLAIM_PAGE_TABS = ("每日任务", "每周任务", "本期任务")
_PASS_CLAIM_ROW_EXCLUDE = ("已领取", "已全部领取", "全部领取")


def _pass_claim_row(items):
    """行内可点的「领取/领取奖励」（排除常驻的「全部领取」与已完成的「已领取」）。"""
    return _find_text_box(items, ["领取"], exclude=_PASS_CLAIM_ROW_EXCLUDE)


def _pass_claim_page_visible(items):
    """任务面板还在吗：三个阶段页签任一可见即算在（被关掉时只剩勘探指南等背景）。"""
    text = "".join(t.replace(" ", "") for t, _ in items)
    return any(tab in text for tab in PASS_CLAIM_PAGE_TABS)


# 任务抽屉（阶段页签所在面板）的右边界实测值，来源：2026-11-26 17:34:03 事故帧
# dist/B/screenshots/2026-11-26/领取奖励/173403-218.png —— 抽屉占 x≈168–1122，抽屉内
# 可读元素最右是行按钮右缘 1032；抽屉外等级页右栏的常驻「全部领取」box=(1130,304,91,28)
# 整个落在 1122 之外。点击点的 x 超过这个边界，就说明点到抽屉外的等级页上去了
# （17:34 事故：点它既没领到奖，又把抽屉点关，随后 通行证_切每周 找不到页签 20s 超时）。
PASS_CLAIM_PANEL_RIGHT = 1122


def _pass_claim_panel_right(items, fallback=PASS_CLAIM_PANEL_RIGHT):
    """任务抽屉右边界：用抽屉内部才有的可读元素推导，读不到时退回实测常量。

    锚点 = 阶段页签 + 任何「领取/已领取/领取奖励」类文案（都是抽屉内的行内元素），
    但常驻「全部领取」自己不算锚点——否则它会给自己的穿透命中放行。
    推导值再与实测常量取小：宁可把边界判窄（多拦），也不许点穿到抽屉外。
    """
    anchors = []
    for text, box in items:
        if box is None:
            continue
        norm = str(text).replace(" ", "")
        if "全部领取" in norm:
            continue
        if "领取" in norm or any(tab in norm for tab in PASS_CLAIM_PAGE_TABS):
            anchors.append(box)
    if not anchors:
        return fallback
    try:
        right = max(int(box[0]) + int(box[2]) for box in anchors)
    except (TypeError, IndexError, ValueError):
        return fallback
    if right <= 0:
        return fallback
    return min(right, fallback)


def _pass_claim_choice(items):
    """选本轮要点的目标 → (box, text, reason)，reason ∈ row/batch/batch_outside/none。

    行内优先（P-221）：抽屉打开时，行内的「领取奖励」才是真正的领奖入口；等级页右栏那个
    常驻「全部领取」在抽屉外，点它会穿透过去把抽屉关掉。旧代码无条件优先 batch
    （2026-11-26 17:32 run 因此 20s 超时失败）。
    行内没有可点目标时才退回常驻按钮，且抽屉可见时还要过右边界护栏。
    """
    row_box, row_text = _pass_claim_row(items)
    if row_box is not None:
        return row_box, row_text, "row"
    batch_box, batch_text = _find_text_box(items, ["全部领取"])
    if batch_box is None:
        return None, "", "none"
    if _pass_claim_page_visible(items):
        point_x = int(batch_box[0]) + int(batch_box[2]) // 2
        if point_x > _pass_claim_panel_right(items):
            return None, "", "batch_outside"
    return batch_box, batch_text, "batch"


@AgentServer.custom_action("pass_claim")
class PassClaimAction(CustomAction):
    """通行证领奖：整屏找「全部领取/领取奖励」→ 点 → 用「获得物品」弹窗做阳性复核。

    为什么不用 OCR 节点自己点（P-122）：
      1. 2026-11-20 14:25 事故帧离线 OCR 实测「全部领取」box=(1130,304,91,28)，
         而节点 roi=[760,190,280,330] 只覆盖 x 760–1040，按钮整个在 ROI 外 ⇒ 恒不命中，
         10s 超时后沿 on_error 被吞、任务仍判 succeeded。改 ROI 只是把坑推到下次改版，
         故整屏按文字找，不写死位置。
      2. 「全部领取」是常驻元素（任务行全是「已领取」时仍在），存在性不能证明还有可领；
         唯一的阳性证据是点完弹「获得物品」。
    返回值恒 True：无论领到还是没得领都让链路继续，避免半路中断导致 task_memory 不写完成、
    resource_stats 前后配对失败（那会变成统计里的「中断」）。没领到时写
    skipped/unconfirmed 事件 + diag.judge，不再静默成功。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        stage = str(param.get("stage") or "通行证领奖")
        labels = [str(v) for v in (param.get("labels") or ["全部领取", "领取奖励"])]
        rounds = max(1, int(param.get("max_rounds") or 6))
        settle = max(0.2, float(param.get("settle") or 1.2))
        if param.get("first"):
            PASS_CLAIM_STATE["claimed"] = 0
            PASS_CLAIM_STATE["stages"] = []
        already = PASS_CLAIM_STATE["claimed"] > 0
        claimed = 0
        clicks = 0
        last = "nothing"
        pending_seen = False
        for round_no in range(1, rounds + 1):
            image = _shot(context)
            items = _ocr_items(context, image, FULL_ROI)
            box, text, reason = _pass_claim_choice(items)
            pending_box, pending_text = _pass_claim_pending(items)
            if pending_box is not None:
                pending_seen = True
            if reason == "none":
                last = "nothing"
                log.info("[领奖] %s 第%d轮：整屏未见 %s，视为无可领", stage, round_no,
                         "/".join(labels))
                _event("claim", "pass_claim", "probe", round_no, claimed, last,
                       f"labels={labels} reason={reason} clicks={clicks}")
                break
            if reason != "row":
                # 行内没有可点的「领取」时，常驻的「全部领取」也不能点：没有可领内容时
                # 点它会直接关掉任务面板，后续 通行证_切本/每周 就认不出页签而判 Failed
                # （2026-11-25 19:06 实机复现）；抽屉开着时它更可能落在抽屉外被穿透。
                batch_box, _ = _find_text_box(items, ["全部领取"])
                last = "stop_after_claim" if claimed else "no_claimable"
                log.info("[领奖] %s 第%d轮：行内无「领取」可点（reason=%s, batch=%s）"
                         "⇒ 不点常驻「全部领取」", stage, round_no, reason, batch_box)
                _event("claim", "pass_claim", "probe", round_no, claimed, last,
                       f"reason={reason} batch={batch_box} clicks={clicks}")
                break
            x, y, w, h = box
            point = (x + w // 2, y + h // 2)
            context.tasker.controller.post_click(point[0], point[1]).wait()
            clicks += 1
            log.info("[领奖] %s 第%d轮：点「%s」@(%d,%d) box=%s", stage, round_no, text,
                     point[0], point[1], box)
            _event("claim", "pass_claim", "click", round_no, claimed, "clicked",
                   f"text={text} point={point} box={box}")
            time.sleep(settle)
            after = _shot(context)
            popup_box, popup_detail = _probe_preset(context, after, "item_popup")
            if popup_box is None:
                last = "unconfirmed" if pending_seen else "no_claimable"
                if already or not pending_seen:
                    log.info("[领奖] %s 第%d轮：点后无弹窗（%s），继续后续阶段", stage, round_no, last)
                else:
                    log.warning("[领奖] %s 第%d轮：行内仍有「%s」可点，但点「%s」后无弹窗 ⇒ 未领到，"
                                "不判失败（避免打断后续阶段与统计配对）", stage, round_no,
                                pending_text, text)
                _event("claim", "pass_claim", "verify", round_no, claimed, last,
                       f"text={text} pending={pending_text} {popup_detail}")
                diag.judge("领奖[%s] 点击后有奖励入包" % stage, "出现「获得物品」弹窗", last,
                           ok=not pending_seen, detail=f"point={point} box={box}")
                break
            ok, detail = _close_mask(context, "item_popup", ui_common.MASK_SPECS["item_popup"])
            claimed += 1
            PASS_CLAIM_STATE["claimed"] += 1
            if stage not in PASS_CLAIM_STATE["stages"]:
                PASS_CLAIM_STATE["stages"].append(stage)
            log.info("[领奖] %s 第%d轮：领到第%d次（弹窗关闭=%s）", stage, round_no, claimed, ok)
            _event("claim", "pass_claim", "claimed", round_no, claimed, "claimed",
                   f"text={text} popup_closed={ok} {detail}")
            diag.judge("领奖[%s] 点击后有奖励入包" % stage, "出现「获得物品」弹窗",
                       str(popup_detail), ok=True, detail=f"point={point} box={box}")
            last = "claimed"
        if claimed:
            diag.done("领奖[%s]" % stage, "领到 %d 次，点击 %d 次" % (claimed, clicks))
            log.info("[领奖] %s 完成：领到 %d 次，点击 %d 次", stage, claimed, clicks)
            return True
        diag.judge("领奖[%s] 有可领" % stage, "存在可领内容并点出弹窗",
                   last, ok=(last == "nothing"),
                   detail=f"clicks={clicks} pending_seen={pending_seen} stage={stage}")
        _event("claim", "pass_claim", "skip", None, 0, last, f"stage={stage} clicks={clicks}")
        log.info("[领奖] %s 无可领（%s），点击 %d 次", stage, last, clicks)
        return True


PASS_OPEN_ENTRY = ("勘探指南",)
PASS_OPEN_PAGE_MARKERS = ("基础勘探", "高级勘探")
PASS_OPEN_MAIN_MARKERS = ("出击", "基地")
# 入口只在左栏找：主界面横幅/活动图标里也可能出现「勘探指南」字样。
PASS_OPEN_LEFT_ROI = (0, 40, 320, 430)
PASS_OPEN_SWIPE = (120, 560, 120, 240, 400)


def _pass_open_texts(items) -> str:
    return "".join(str(t).replace(" ", "") for t, _ in items)


def _pass_open_page(items) -> bool:
    """页面判据：勘探指南页的「基础勘探/高级勘探」任一出现。"""
    text = _pass_open_texts(items)
    return any(marker in text for marker in PASS_OPEN_PAGE_MARKERS)


def _pass_open_entry(items, entry=PASS_OPEN_ENTRY):
    """左栏里的通行证入口框（按 y 取最靠上一处）；找不到返回 (None, "")。"""
    x0, y0, w0, h0 = PASS_OPEN_LEFT_ROI
    hits = []
    for text, box in items:
        raw = str(text)
        if not any(word in raw for word in entry):
            continue
        x, y, w, h = box
        if not (x0 <= x <= x0 + w0):
            continue
        if not (y0 <= y <= y0 + h0):
            continue
        hits.append((y, (x, y, w, h), raw))
    if not hits:
        return None, ""
    _, box, raw = min(hits, key=lambda item: item[0])
    return box, raw


@AgentServer.custom_action("pass_open")
class PassOpenAction(CustomAction):
    """打开通行证（勘探指南）并用页面文案复核，替代「OCR 点入口 + JumpBack 兜底」。

    2026-11-25 实机两条证据（P-122 追查）：
      1. 冷启动后主界面左栏顶部多出「公告」项，把「勘探指南」挤出老 ROI [0,80,160,80]
         ⇒ 老节点只读到「·公告」，入口恒不命中；
      2. 老节点 on_error=[JumpBack]子任务_进入首页 在失败时回跳启动链、再回入口，
         形成 10 分钟无进展死循环（每轮 ~15s，任务既不成功也不结束）。
    本动作：整屏 OCR 后在左栏宽 ROI 找入口（不写死 y）→ 点 → 用「基础勘探/高级勘探」
    确认页面到位；找不到入口先滑左栏（max_swipes 次），非主界面时才按一次返回。
    仍失败：留帧 + diag.fail + 返回 False —— 配套节点不写 on_error，让任务明确判失败，
    不再静默死循环。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        label = str(param.get("label") or getattr(argv, "node_name", "") or "pass_open")
        entry = [str(v) for v in (param.get("entry") or list(PASS_OPEN_ENTRY))]
        attempts = max(1, int(param.get("max_attempts") or 3))
        swipes = max(0, int(param.get("max_swipes") or 2))
        settle = max(0.2, float(param.get("settle") or 1.8))
        polls = max(1, int(param.get("polls") or 4))
        poll_wait = max(0.2, float(param.get("poll_wait") or 1.2))
        clicks = 0
        log.info("通行证入口[%s] 开始：最多 %d 轮", label, attempts)
        for attempt in range(1, attempts + 1):
            image = _shot(context)
            items = _ocr_items(context, image, FULL_ROI)
            if _pass_open_page(items):
                log.info("通行证入口[%s] 第%d轮：已在勘探指南页（点击 %d 次）", label, attempt, clicks)
                _event("pass_open", label, "probe", attempt, clicks, "page", "基础勘探/高级勘探命中")
                diag.done("通行证入口[%s]" % label, "已在勘探指南页（点击 %d 次）" % clicks)
                return True
            box, text = _pass_open_entry(items, entry)
            if box is not None:
                x, y, w, h = box
                point = (x + w // 2, y + h // 2)
                context.tasker.controller.post_click(point[0], point[1]).wait()
                clicks += 1
                log.info("通行证入口[%s] 第%d轮：点「%s」@(%d,%d) box=%s", label, attempt,
                         text, point[0], point[1], box)
                _event("pass_open", label, "click", attempt, clicks, "clicked",
                       f"text={text} point={point} box={box}")
                time.sleep(settle)
                # 勘探指南页有 2~4s 的入场动画：点完单拍一张常扑空（2026-11-25 19:41 实测
                # 3 轮里最后一拍还是过渡帧，收尾留帧时才看到页面），故按 polls 次轮询。
                for poll in range(1, polls + 1):
                    after = _shot(context)
                    if _pass_open_page(_ocr_items(context, after, FULL_ROI)):
                        log.info("通行证入口[%s] 第%d轮：点后第%d次轮询确认已在勘探指南页",
                                 label, attempt, poll)
                        _event("pass_open", label, "probe", attempt, clicks, "page",
                               f"poll={poll}")
                        diag.done("通行证入口[%s]" % label,
                                  "点击 %d 次后进入勘探指南页（轮询 %d 次）" % (clicks, poll))
                        return True
                    time.sleep(poll_wait)
                continue
            text_all = _pass_open_texts(items)
            on_main = all(marker in text_all for marker in PASS_OPEN_MAIN_MARKERS)
            if on_main and swipes > 0:
                swipes -= 1
                bx, by, ex, ey, dur = PASS_OPEN_SWIPE
                log.info("通行证入口[%s] 第%d轮：主界面左栏未见入口 ⇒ 滑左栏（剩 %d 次）",
                         label, attempt, swipes)
                _event("pass_open", label, "swipe", attempt, clicks, "swipe",
                       f"begin=({bx},{by}) end=({ex},{ey})")
                context.tasker.controller.post_swipe(bx, by, ex, ey, dur).wait()
                time.sleep(0.8)
                continue
            if not on_main:
                log.info("通行证入口[%s] 第%d轮：既不在通行证页也不在主界面 ⇒ 按一次返回",
                         label, attempt)
                _event("pass_open", label, "back", attempt, clicks, "back", "非主界面")
                context.tasker.controller.post_press_key(4).wait()
                time.sleep(1.4)
                continue
            log.info("通行证入口[%s] 第%d轮：主界面左栏未见「%s」，重试（剩 %d 轮）",
                     label, attempt, "/".join(entry), attempts - attempt)
            _event("pass_open", label, "probe", attempt, clicks, "no_entry", str(items)[:160])
            if attempt >= attempts:
                break
        frame = _save_frame(context, "pass_open_%s" % label)
        diag.fail(True,
                  "通行证入口[%s] 打不开：%d 轮内未见「%s」或页面未到位（点击 %d 次）"
                  % (label, attempts, "/".join(entry), clicks),
                  expect="主界面左栏出现「勘探指南」，点击后出现「基础勘探/高级勘探」",
                  frame=frame, step="pass_open")
        _event("pass_open", label, "result", attempts, clicks, "failed",
               f"entry={entry} frame={frame}")
        log.warning("通行证入口[%s] 失败：%d 轮、点击 %d 次（留帧 %s）", label, attempts, clicks, frame)
        return False


TASK_OPEN_ENTRY = ("任务",)
TASK_OPEN_PAGE_MARKERS = ("日常", "周常")
TASK_OPEN_MAIN_MARKERS = ("出击", "基地")
# 底部功能栏整条（基地/任务/编队/队员/构建/补给站）：老 ROI [640,600,120,100] 只罩住
# 「基地」与「任务」两格，底栏被左侧活动栏或弹窗遮住时入口就恒不命中（P-200）。
TASK_OPEN_BOTTOM_ROI = (520, 600, 360, 110)
# 左侧活动栏展开会遮挡底栏：点屏幕中部空白处收起（同 启动游戏.json 首页标志2 的落点）。
TASK_OPEN_COLLAPSE_POINT = (637, 407)
TASK_OPEN_EXIT_TEXTS = ("确认退出", "退出游戏")
TASK_OPEN_EXIT_CANCEL = (555, 404)


def _task_open_texts(items) -> str:
    return "".join(str(t).replace(" ", "") for t, _ in items)


def _task_open_page(items) -> bool:
    """页面判据：任务页左栏「日常/周常」页签任一出现。"""
    text = _task_open_texts(items)
    return any(marker in text for marker in TASK_OPEN_PAGE_MARKERS)


def _task_open_entry(items, entry=TASK_OPEN_ENTRY, roi=TASK_OPEN_BOTTOM_ROI):
    """底部功能栏里的入口框；多处命中时优先文字精确等于入口词的那一处。

    主界面横幅/提示里也会出现「任务」二字（如「完成任务可退还大量培养素材」），
    精确匹配优先可避免点到横幅；仍无精确命中时按 y 取最靠下的一处（底栏在最下）。
    """
    x0, y0, w0, h0 = roi
    hits = []
    for text, box in items:
        raw = str(text)
        flat = raw.replace(" ", "")
        if not any(word in flat for word in entry):
            continue
        x, y, w, h = box
        if not (x0 <= x <= x0 + w0 and y0 <= y <= y0 + h0):
            continue
        exact = 0 if flat in entry else 1
        hits.append((exact, -int(y), (x, y, w, h), raw))
    if not hits:
        return None, ""
    hits.sort()
    _, _, box, raw = hits[0]
    return box, raw


@AgentServer.custom_action("task_open")
class TaskOpenAction(CustomAction):
    """打开每日任务页并用「日常/周常」页签复核，替代「OCR 点入口 + JumpBack 兜底」。

    P-200（2026-11-25）：老节点 领奖_进每日任务 = OCR expected ["任务"] roi
    [640,600,120,100] + on_error=[JumpBack]子任务_进入首页。底栏被左侧活动栏/弹窗
    遮住时入口恒不命中，超时后回跳启动链再回入口，与 P-122 的 领奖_进通行证 同型的
    无进展死循环（任务既不成功也不结束）。
    本动作：整屏 OCR 在底栏宽 ROI 找入口 → 点 → 轮询「日常/周常」确认页面到位；
    入口被遮时先点中部空白收起左侧活动栏；出现「确认退出?」先点取消；只有确认不在
    主界面时才按一次返回。仍失败：留帧 + diag.fail + 返回 False —— 配套节点不写
    on_error，让任务明确判失败，不再静默死循环。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _param(argv)
        label = str(param.get("label") or getattr(argv, "node_name", "") or "task_open")
        entry = [str(v) for v in (param.get("entry") or list(TASK_OPEN_ENTRY))]
        try:
            roi = [int(v) for v in (param.get("entry_roi") or list(TASK_OPEN_BOTTOM_ROI))]
        except (TypeError, ValueError):
            roi = list(TASK_OPEN_BOTTOM_ROI)
        attempts = max(1, int(param.get("max_attempts") or 3))
        settle = max(0.2, float(param.get("settle") or 1.6))
        polls = max(1, int(param.get("polls") or 4))
        poll_wait = max(0.2, float(param.get("poll_wait") or 1.0))
        collapses = max(0, int(param.get("max_collapses") or 1))
        clicks = 0
        backs = 0
        image = None
        log.info("任务入口[%s] 开始：最多 %d 轮", label, attempts)
        for attempt in range(1, attempts + 1):
            image = _shot(context)
            items = _ocr_items(context, image, FULL_ROI)
            text_all = _task_open_texts(items)
            if _task_open_page(items):
                log.info("任务入口[%s] 第%d轮：已在任务页（点击 %d 次）", label, attempt, clicks)
                _event("task_open", label, "probe", attempt, clicks, "page", "日常/周常命中")
                diag.done("任务入口[%s]" % label, "已在任务页（点击 %d 次）" % clicks)
                return True
            if any(token in text_all for token in TASK_OPEN_EXIT_TEXTS):
                cx, cy = TASK_OPEN_EXIT_CANCEL
                context.tasker.controller.post_click(cx, cy).wait()
                log.info("任务入口[%s] 第%d轮：先关「确认退出?」（点取消 @(%d,%d)）",
                         label, attempt, cx, cy)
                _event("task_open", label, "cancel_exit", attempt, clicks, "cancel",
                       "点(%d,%d)" % (cx, cy))
                time.sleep(1.2)
                continue
            box, text = _task_open_entry(items, entry, roi)
            if box is not None:
                x, y, w, h = box
                point = (x + w // 2, y + h // 2)
                context.tasker.controller.post_click(point[0], point[1]).wait()
                clicks += 1
                log.info("任务入口[%s] 第%d轮：点「%s」@(%d,%d) box=%s", label, attempt,
                         text, point[0], point[1], box)
                _event("task_open", label, "click", attempt, clicks, "clicked",
                       "text=%s point=%s box=%s" % (text, point, box))
                time.sleep(settle)
                for poll in range(1, polls + 1):
                    after = _shot(context)
                    if _task_open_page(_ocr_items(context, after, FULL_ROI)):
                        log.info("任务入口[%s] 第%d轮：点后第%d次轮询确认已在任务页",
                                 label, attempt, poll)
                        _event("task_open", label, "probe", attempt, clicks, "page",
                               "poll=%d" % poll)
                        diag.done("任务入口[%s]" % label,
                                  "点击 %d 次后进入任务页（轮询 %d 次）" % (clicks, poll))
                        return True
                    time.sleep(poll_wait)
                continue
            on_main = all(marker in text_all for marker in TASK_OPEN_MAIN_MARKERS)
            if on_main and collapses > 0:
                collapses -= 1
                cx, cy = TASK_OPEN_COLLAPSE_POINT
                context.tasker.controller.post_click(cx, cy).wait()
                log.info("任务入口[%s] 第%d轮：底栏未见入口 ⇒ 点中部空白收起活动栏 @(%d,%d)",
                         label, attempt, cx, cy)
                _event("task_open", label, "collapse", attempt, clicks, "collapse",
                       "point=(%d,%d)" % (cx, cy))
                time.sleep(0.8)
                continue
            if not on_main:
                backs += 1
                context.tasker.controller.post_press_key(4).wait()
                log.info("任务入口[%s] 第%d轮：既不在任务页也不在主界面 ⇒ 按一次返回",
                         label, attempt)
                _event("task_open", label, "back", attempt, clicks, "back", "非主界面")
                time.sleep(1.4)
                continue
            log.info("任务入口[%s] 第%d轮：主界面底栏未见「%s」，重试（剩 %d 轮）", label,
                     attempt, "/".join(entry), attempts - attempt)
            _event("task_open", label, "probe", attempt, clicks, "no_entry", text_all[:160])
        frame = _save_frame(context, "task_open_%s" % label, image)
        diag.fail(True,
                  "任务入口[%s] 打不开：%d 轮内未见「%s」或页面未到位（点击 %d 次、返回 %d 次）"
                  % (label, attempts, "/".join(entry), clicks, backs),
                  expect="主界面底栏出现「任务」，点击后出现「日常/周常」页签",
                  frame=frame, step="task_open")
        _event("task_open", label, "result", attempts, clicks, "failed",
               "entry=%s frame=%s" % (entry, frame))
        log.warning("任务入口[%s] 失败：%d 轮、点击 %d 次（留帧 %s）", label, attempts, clicks, frame)
        return False


@AgentServer.custom_action("ensure_main")
class EnsureMainAction(CustomAction):
    """任务入口主界面门禁：一次性确认 + 有界自救，替代 JumpBack 前置的 next 重评。

    背景（2026-11-17）：芯片_资源前/基建_资源前 是 DirectHit 必中节点，父节点末尾
    [JumpBack]子任务_进入首页 永远走不到；上次把 JumpBack 前置后回跳会重评父节点
    next，首页标志命中即死循环（701 次空转 10 分钟）。改为本动作内闭环：
      每轮先判主界面；否则按 待机点时钟 → 关遮罩 → 取消二次确认 → 点首页按钮
      → 点左上返回箭头 自救一轮；最多 max_rounds 轮。
    绝不盲按 BACK（主界面按 BACK 会退到 B 站游戏中心）；仍失败则留帧 + diag.fail
    + 跑收尾任务后返回 False，外层 error_handling 保持到任务结束（判失败）。
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        spec = ui_common.HOME_GUARD
        param = _param(argv)
        label = str(param.get("label") or getattr(argv, "node_name", "") or "ensure_main")
        cleanup = str(param.get("cleanup_entry") or "").strip()
        try:
            max_rounds = max(1, int(param.get("max_rounds") or spec["max_rounds"]))
        except (TypeError, ValueError):
            max_rounds = int(spec["max_rounds"])
        step_wait = float(spec["step_wait"])
        threshold = float(spec["template_threshold"])

        log.info("主界面门禁[%s] 开始：最多 %d 轮", label, max_rounds)
        detail = {}
        for round_no in range(1, max_rounds + 1):
            image = _shot(context)
            ok, detail = _guard_main_state(context, image)
            log.info("主界面门禁[%s] 第%d轮判据：%s", label, round_no, detail)
            _event("guard", label, "probe", round_no, None,
                   "main" if ok else "not_main", str(detail)[:180])
            if ok:
                log.info("主界面门禁[%s] 已确认在主界面（第%d轮）", label, round_no)
                return True

            clock = _guard_clock_box(context, image)
            if clock is not None:
                x, y = clock[0] + clock[2] // 2, clock[1] + clock[3] // 2
                context.tasker.controller.post_click(x, y).wait()
                log.info("主界面门禁[%s] 待机页命中，点时钟 @(%d,%d)", label, x, y)
                _event("guard", label, "standby_clock", round_no, None, "click", f"@({x},{y})")
                time.sleep(step_wait)
                continue

            mask = None
            for preset_name in ui_common.MASK_ANY_ORDER:
                if preset_name not in ui_common.MASK_SPECS:
                    continue
                # 与 _guard_overlay 同一口径：存在性只看 _probe_preset（内部校验
                # score >= TEMPLATE_THRESHOLD），不再用只取框的 _probe_box。
                box, _probe_detail = _probe_preset(context, image, preset_name)
                if box is not None:
                    mask = (preset_name, _normalize_mask_spec(ui_common.MASK_SPECS[preset_name]))
                    break
            if mask is not None:
                closed, mask_detail = _close_mask(context, mask[0], mask[1])
                log.info("主界面门禁[%s] 遮罩[%s] 关闭=%s（%s）",
                         label, mask[0], closed, mask_detail)
                _event("guard", label, "mask", round_no, None,
                       "closed" if closed else "failed", f"{mask[0]} {mask_detail}"[:160])
                time.sleep(step_wait)
                continue

            dialog = _dialog_text(context, image, CONFIRM_ROI)
            hit, reason = _confirm_hit(dialog)
            if hit:
                items = _ocr_items(context, image, CONFIRM_ROI)
                cancel_box = None
                for text, box in items:
                    flat = text.replace(" ", "")
                    if "是否" in flat:
                        continue
                    if "取消" in flat or flat in ("否", "不要"):
                        cancel_box = box
                        break
                if cancel_box is not None:
                    x = cancel_box[0] + cancel_box[2] // 2
                    y = cancel_box[1] + cancel_box[3] // 2
                    context.tasker.controller.post_click(x, y).wait()
                    log.warning("主界面门禁[%s] 二次确认默认取消 @(%d,%d)（%s）",
                                label, x, y, reason)
                    _event("guard", label, "confirm_cancel", round_no, None, "click",
                           f"@({x},{y}) {reason}")
                    time.sleep(step_wait)
                    continue

            navigated = False
            for template in spec["home_templates"]:
                score, box = _template(context, image, template, spec["home_roi"], threshold)
                if box is None or score < threshold:
                    continue
                x, y = box[0] + box[2] // 2, box[1] + box[3] // 2
                context.tasker.controller.post_click(x, y).wait()
                log.info("主界面门禁[%s] 点首页按钮[%s] score=%.3f @(%d,%d)",
                         label, template, score, x, y)
                _event("guard", label, "home_button", round_no, None, "click",
                       f"{template} score={score:.3f} @({x},{y})")
                time.sleep(step_wait)
                navigated = True
                break
            if navigated:
                continue

            score, box = _template(context, image, spec["back_template"],
                                   spec["back_roi"], threshold)
            if box is not None and score >= threshold:
                x, y = box[0] + box[2] // 2, box[1] + box[3] // 2
                context.tasker.controller.post_click(x, y).wait()
                log.info("主界面门禁[%s] 点左上返回箭头 score=%.3f @(%d,%d)",
                         label, score, x, y)
                _event("guard", label, "back_arrow", round_no, None, "click",
                       f"score={score:.3f} @({x},{y})")
                time.sleep(step_wait)
                continue

            # 无任何可用锚点：不盲按 BACK，只等一帧再看（可能是转场/加载中）
            log.warning("主界面门禁[%s] 第%d轮无可点锚点，等待 %.1fs 后复看",
                        label, round_no, step_wait)
            _event("guard", label, "wait", round_no, None, "no_anchor", "不盲按 BACK")
            time.sleep(step_wait)

        path = _save_frame(context, label + "_未回主界面")
        try:
            log.error("主界面门禁[%s] %d 轮后仍未回到主界面，留帧 %s", label, max_rounds, path)
            _event("guard", label, "probe", max_rounds, None, "failed", f"留帧 {path}")
            diag.fail("进入任务前未回到主界面", actual=str(detail),
                      expect="补给站 OCR（≥HOME_GUARD.anchor.ocr_threshold）+ 顶栏资源图标 + 无顶层遮罩同帧命中",
                      frame=str(path), step=label)
        except Exception as exc:  # noqa: BLE001 诊断写入异常不得吞掉失败
            log.error("主界面门禁[%s] 失败路径记录异常（仍判失败）：%s", label, exc)
        finally:
            if cleanup:
                try:
                    context.run_task(cleanup)
                except Exception as exc:  # noqa: BLE001
                    log.error("主界面门禁[%s] 收尾「%s」异常：%s", label, cleanup, exc)
        return False
