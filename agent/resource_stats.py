# -*- coding: utf-8 -*-
"""资源统计 MVP：主界面顶栏三项资源（体力/金币/粲晶）的 OCR 采集与差值记录。

核心原则：
1. 图标锚定 ROI：先 TemplateMatch 定位资源图标，再以图标边界 + 固定偏移计算 OCR 区域，
   避免不同界面资源条位置漂移导致的固定坐标失效。
2. 识别失败不写 0：OCR 无结果、置信度低于阈值、或数字解析失败时，该资源记 null，
   差值也为 null，绝不把失败当成 0 拉低曲线。
3. 差值口径：after - before，每次任务 run_id 独立配对，不复用上一任务的余量。
4. 存储：JSON Lines，按账号分文件，位于 config/resource_stats/<account>.jsonl。
5. 读数一致才采信（P-212）：同一位置连读两帧，两次都成功且值相同才记账；不一致记 no（待定），
   避免「货币图标被读成数字」或「数字被截断」的半截值混进账本。
6. 方向/量级守卫（P-212）：每类任务对货币的期望方向（只减/只增/不变）与 delta 量级都过守卫，
   不合理就拒收（delta 记 null + rejected 字段 + warning + 落帧），绝不写巨额假账。
7. 预期支出放行（P-214）：一次任务里连买多件会让合法扣款超过余额的 50%，被比例守卫误杀。
   业务侧（目前只有限时贸易）在确认购买后登记本轮预期金币支出，量级守卫只在 |delta| 不超过
   预期支出（+5% 且 +1000 的容差）时放行，方向守卫与其它货币照旧。

注册说明：本模块不自行注册到 AgentServer；待 main.py 合并窗口打开后，由调用方执行：
    from resource_stats import ResourceStatsAction
    AgentServer.custom_action("resource_stats")(ResourceStatsAction)
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from maa.custom_action import CustomAction
from maa.context import Context

import diag

log = logging.getLogger("laa.resource_stats")

SCHEMA_VERSION = 1
CONFIDENCE_THRESHOLD = 0.85  # 低于此置信度的 OCR 结果视为识别失败

# 坐标基准：与全项目一致，统一使用 1280x720 归一化画布（见 docs/coords.md §1）。
# MaaFramework 的 run_recognition 在 pipeline_override 中收到的 roi 按 1280x720 解释，
# 运行时自动映射到实际截图分辨率，因此此处不调用 viewport.scale_roi（那是 1920 基准的遗留换算）。
CANVAS_W, CANVAS_H = 1280, 720

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 顶栏资源定义（1280x720 画布坐标）
# template: 图标模板路径（相对 assets/resource/image）
# ocr_offset: 从图标左上角 (x, y) 到 OCR 区域左上角的偏移 (dx, dy, w, h)，1280x720 画布
# parser: 文本解析函数名
RESOURCES = {
    "ap": {
        "label": "体力",
        "template": "HomeResourceAp.png",
        # 图标右侧紧邻 current/max 文本，如 "340/240"；ROI 需完整覆盖到末位数字，
        # 也不能把图标本体和右上角「+」徽标圈进来（旧值 35/120 会裁掉末位 0 导致 OCR 失败）
        "ocr_offset": (58, -6, 120, 40),
        "fixed_roi": (534, 32, 110, 28),
        # 体力是 "当前/上限" 复合串，命中该格式即基本可确认；描边字在部分帧置信度会降到 0.8 附近
        "min_confidence": 0.6,
        "parser": "parse_ap",
    },
    "coin": {
        "label": "金币",
        "template": "HomeResourceCoin.png",
        # 六位数（如 420957）必须整串读全：旧值 (37,-4,133,33)/fixed (700,32,95,28) 从 690 起框，
        # 只读到 "2095"/"42095"（丢前段与末位），量级守卫按 50% 判成假账整笔拒收（P-213 真机 105946）。
        # 现框从图标左侧 67px 起、宽 140：三帧实测（420957×2 / 304957）全部整串命中，置信 ≥0.99。
        "ocr_offset": (67, 2, 140, 28),
        "fixed_roi": (720, 30, 140, 28),
        "parser": "parse_int",
    },
    "gem": {
        "label": "粲晶",
        "template": "HomeResourceGem.png",
        "ocr_offset": (35, -6, 120, 40),
        "fixed_roi": (882, 32, 70, 28),
        "parser": "parse_int",
    },
}

# 单次任务会话：phase=before 时存读数，phase=after 时取差值
_SESSION: dict[str, Any] = {}
# P-212：before 时刻的原始帧，仅在被拒收/读数不稳定时落盘作证据（正常路径不用）
_SESSION_FRAMES: dict[str, Any] = {}
_SESSION_LOCK = threading.Lock()

# 动作实例强引用（与 task_memory 同理）
_INSTANCES: list = []


# ---------- 账号与路径 ----------

def _current_instance_id() -> str:
    """当前实例名：MAA_INSTANCE_CONFIG stem → MFA_INSTANCE_ID → 空串。"""
    configured = os.environ.get("MAA_INSTANCE_CONFIG", "").strip()
    if configured:
        return Path(configured).stem
    return os.environ.get("MFA_INSTANCE_ID", "").strip()


def _sanitize_account_id(raw: str) -> str:
    """只保留安全文件名字符（字母/数字/下划线/短横线/点），防止路径穿越或非法字符。"""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw or "").strip()).strip("._")
    return cleaned


def _account_cache_path() -> Path:
    override = os.environ.get("ACCOUNT_CURRENT_PATH", "").strip()
    return Path(override) if override else PROJECT_ROOT / "config" / "account_current.json"


def resolve_account_id(explicit: str | None = None) -> str:
    """统一账号解析：param['account'] → account_current.json uid → 实例名 → default。

    保证返回安全文件名 stem，供 record['account'] 与 <account>.jsonl 文件名严格一致。
    """
    if explicit is not None:
        safe = _sanitize_account_id(str(explicit))
        if safe:
            return safe

    inst = _current_instance_id()
    cache_path = _account_cache_path()
    try:
        if cache_path.is_file():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                uid = str(data.get("uid") or "").strip()
                cached_inst = str(data.get("instance") or "").strip()
                if uid and (not cached_inst or not inst or cached_inst == inst):
                    safe_uid = _sanitize_account_id(uid)
                    if safe_uid:
                        return safe_uid
    except (OSError, ValueError, TypeError):
        pass

    return _sanitize_account_id(inst) or "default"


def _account_id() -> str:
    """与 task_memory 同款实例来源；优先使用当前登录 UID，缺省回退实例名或 default。"""
    return resolve_account_id()


def data_dir() -> Path:
    """数据目录：默认 <克隆根>/config/resource_stats，可用 RESOURCE_STATS_DIR 覆盖。"""
    override = os.environ.get("RESOURCE_STATS_DIR")
    return Path(override) if override else PROJECT_ROOT / "config" / "resource_stats"


def jsonl_path(account: str | None = None) -> Path:
    return data_dir() / f"{account or _account_id()}.jsonl"


# ---------- 数字解析 ----------

def parse_int(text: str) -> int | None:
    """解析纯数字串，去除逗号/空格。失败返回 None。"""
    if text is None:
        return None
    normalized = re.sub(r"[\s,，]", "", str(text))
    if not normalized:
        return None
    match = re.fullmatch(r"\d+", normalized)
    return int(match.group(0)) if match else None


# OCR 丢斜杠时（5HZ1240 -> 51/240、/3/240 -> 3/240）需要一个切分锚点。
# 240 只是本机账号观测到的顶栏上限，没有文档/帧背书是全局固定值，所以它**只**用来
# 定位数字边界，结果里的 max 仍记 None；换 300 上限的账号读到 "5HZ1300" 不会命中
# 该分支，会走下面的显式分隔分支拿到文本给出的 max=300。
AP_MAX_HINT = 240


def parse_ap(text: str) -> dict | None:
    """解析 OCR 读到的体力 current/max。

    OCR 可能丢斜杠、插入字母或把空格当分隔。只有能从原始文本中
    保留明确的 current/max 结构时才返回 max，避免把噪声当成 0；
    上限一律取文本里明确出现的数字，读不到就是 None，不硬编码。
    实例配置侧（config/instances/*.json、load_settings）目前没有体力上限字段，
    因此这里不做第 ② 级来源；将来补了字段应在调用方合并，而不是回填常量。
    """
    if text is None:
        return None
    raw = str(text)
    compact = re.sub(r"\D", "", raw)
    if not compact:
        return None

    numbers = [int(value) for value in re.findall(r"\d+", raw)]
    # 文本自带分隔符（斜杠/空白/竖线等）时，两段数字就是读到的 current/max
    if len(numbers) >= 2 and re.search(r"[\s/／|,，.。·]", raw):
        return {"current": numbers[0], "max": numbers[1]}

    # 丢了分隔符但尾部是已知上限：数字边界仍可确定，救回 current，
    # max 保持 None（该上限不在这段文本里，不能当读数写出去）。
    hint = str(AP_MAX_HINT)
    if len(compact) > len(hint) and compact.endswith(hint):
        current = compact[: -len(hint)]
        if not current:
            return None
        log.debug("体力文本 %r 丢了分隔符，按上限提示 %s 切分：current=%s，max 未知",
                  raw, hint, current)
        return {"current": int(current), "max": None}

    if len(numbers) >= 2:
        return {"current": numbers[0], "max": numbers[1]}

    return {"current": int(compact), "max": None}


_PARSERS = {
    "parse_int": parse_int,
    "parse_ap": parse_ap,
}


# ---------- OCR 读数 ----------

@dataclass
class ResourceReading:
    """单次资源读数。失败时 value 为 None，debug 保留原始 OCR 信息。"""
    resource: str
    label: str
    value: int | dict | None
    raw: str | None = None
    confidence: float | None = None
    icon_box: list | None = None
    ocr_box: list | None = None
    success: bool = False
    # P-212 双帧复读：两次读数不一致时 success=False/value=None，
    # unstable=True 并保留第二帧原始信息；两个字段默认 False/None，既有位置参数构造不受影响。
    unstable: bool = False
    alt_raw: str | None = None
    alt_value: int | dict | None = None
    # P-136 固定 ROI 兜底证据：图标未命中时用 fixed_roi 读到的文本只作排障证据，
    # 不构成成功读数。fallback_roi 记录实际用的固定 ROI，fallback_value 记录
    # 「若采信会解析成什么」；两字段默认 None，既有位置参数构造不受影响。
    fallback_roi: list | None = None
    fallback_value: int | dict | None = None

    def to_dict(self) -> dict:
        d = {
            "resource": self.resource,
            "label": self.label,
            "value": self.value,
            "raw": self.raw,
            "confidence": self.confidence,
            "success": self.success,
        }
        if self.icon_box is not None:
            d["icon_box"] = list(self.icon_box)
        if self.ocr_box is not None:
            d["ocr_box"] = list(self.ocr_box)
        # 新增字段只在出现异常读数时输出，保持正常记录与原格式一致
        if self.unstable:
            d["unstable"] = True
        if self.alt_raw is not None:
            d["alt_raw"] = self.alt_raw
            d["alt_value"] = self.alt_value
        if self.fallback_roi is not None:
            d["fallback_roi"] = list(self.fallback_roi)
            d["fallback_value"] = self.fallback_value
        return d


def _box_to_xywh(box) -> tuple[int, int, int, int] | None:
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
    except (TypeError, IndexError, ValueError):
        return None


def _match_icon(context: Context, image, template_name: str) -> tuple[int, int, int, int] | None:
    """TemplateMatch 定位图标，返回 (x, y, w, h) 或 None。"""
    node = f"ResourceIcon_{template_name}"
    override = {
        node: {
            "recognition": "TemplateMatch",
            "template": template_name,
            "roi": [0, 0, CANVAS_W, 120],  # 顶栏区域（1280x720 画布）
            "threshold": 0.6,
        }
    }
    detail = context.run_recognition(node, image, pipeline_override=override)
    result = getattr(detail, "best_result", None) if detail else None
    return _box_to_xywh(getattr(result, "box", None)) if result else None


def _ocr_number(context: Context, image, roi: list[int]) -> tuple[str | None, float | None, list | None]:
    """对指定 ROI 跑 OCR，返回 (text, score, box)。"""
    node = "ResourceOCR"
    override = {
        node: {
            "recognition": "OCR",
            "roi": roi,
            "threshold": 0.2,
        }
    }
    detail = context.run_recognition(node, image, pipeline_override=override)
    items = getattr(detail, "all_results", None) if detail else None
    if not items:
        return None, None, None
    # 取置信度最高的一条
    best = max(items, key=lambda it: float(getattr(it, "score", 0)))
    box = _box_to_xywh(getattr(best, "box", None))
    return str(getattr(best, "text", "")), float(getattr(best, "score", 0)), box


def _ap_value_sane(value) -> bool:
    """体力读数合理性：current 非负，且给了 max 时 current 不得超过 max。"""
    if not isinstance(value, dict):
        return False
    current = value.get("current")
    if not isinstance(current, int) or current < 0:
        return False
    max_value = value.get("max")
    if isinstance(max_value, int) and max_value > 0 and current > max_value:
        return False
    return True


def read_frame(context: Context, image) -> dict[str, ResourceReading]:
    """读一帧截图的三项资源，每项独立判定成功/失败（纯读数，不抓帧、不落盘）。"""
    readings: dict[str, ResourceReading] = {}
    for key, spec in RESOURCES.items():
        reading = ResourceReading(resource=key, label=spec["label"], value=None)
        min_score = spec.get("min_confidence", CONFIDENCE_THRESHOLD)
        icon_box = _match_icon(context, image, spec["template"])
        if icon_box is None:
            # 图标模板带动态背景，偶发匹配失败；主界面顶栏位置固定，用固定 ROI 兜底。
            # P-136 契约：固定 ROI 是按某台设备/某次分辨率量出来的，换号或换分辨率就会
            # 错位，静默给出错误数字比读不到更糟，所以它只产出排障证据
            # （raw + fallback_roi/fallback_value + 日志），一律不计成功读数。
            fallback = spec.get("fixed_roi")
            if fallback is None:
                log.debug("资源 %s 图标未匹配到", spec["label"])
                readings[key] = reading
                continue
            log.info("资源 %s 图标未匹配到，固定 ROI %s 仅作兜底证据（不计成功读数）",
                     spec["label"], fallback)
            text, score, ocr_box = _ocr_number(context, image, list(fallback))
            reading.ocr_box = ocr_box or list(fallback)
            reading.fallback_roi = list(fallback)
            reading.raw = text
            reading.confidence = score
            parsed = _PARSERS[spec["parser"]](text) if text is not None else None
            reading.fallback_value = parsed
            log.info("资源 %s 固定 ROI 兜底 OCR：text=%r 解析=%r（证据，未采信）",
                     spec["label"], text, parsed)
            readings[key] = reading
            continue
        reading.icon_box = list(icon_box)
        # 图标锚定 OCR ROI（1280x720 画布坐标，run_recognition 自动映射到实际分辨率）
        ix, iy, iw, ih = icon_box
        dx, dy, ow, oh = spec["ocr_offset"]
        ocr_roi = [ix + dx, iy + dy, ow, oh]
        text, score, ocr_box = _ocr_number(context, image, ocr_roi)
        reading.ocr_box = ocr_box
        reading.raw = text
        reading.confidence = score
        if text is None or score is None or score < min_score:
            log.info("资源 %s OCR 失败：text=%r score=%s", spec["label"], text, score)
            readings[key] = reading
            continue
        value = _PARSERS[spec["parser"]](text)
        if value is None:
            log.info("资源 %s 数字解析失败：text=%r", spec["label"], text)
            readings[key] = reading
            continue
        if key == "ap" and not _ap_value_sane(value):
            # P-212：旧实现不校验 current<=max，OCR 把相邻数字拼进来时会把
            # 51/240 读成 1240/240 之类而不报错，这里按识别失败处理。
            log.info("资源 %s 读数越界（current>max 或负数）：%r", spec["label"], value)
            readings[key] = reading
            continue
        reading.value = value
        reading.success = True
        readings[key] = reading
    return readings


def _grab_image(context: Context):
    """抓当前帧（抽成模块级函数，便于离线测试注入）。"""
    return context.tasker.controller.post_screencap().wait().get()


# 最近一次双帧读数用到的两张原始帧（只供 unstable 证据帧落盘，正常路径不使用）
_LAST_READ_IMAGES: tuple[Any, Any] = (None, None)


def _merge_two_reads(first: dict[str, ResourceReading], second: dict[str, ResourceReading]) -> dict[str, ResourceReading]:
    """合并两帧读数：两次都成功且值相同才采信第一帧，其余记不稳定（待定）。"""
    merged: dict[str, ResourceReading] = {}
    for key, spec in RESOURCES.items():
        a = first.get(key) or ResourceReading(resource=key, label=spec["label"], value=None)
        b = (second or {}).get(key)
        if b is None:
            merged[key] = a
            continue
        if a.success and b.success and a.value == b.value:
            merged[key] = a
            continue
        if not a.success and not b.success:
            # 两次都失败：沿用第一帧的失败信息，本来就没有可采信的值，不额外标 unstable
            merged[key] = a
            continue
        merged[key] = ResourceReading(
            resource=a.resource,
            label=a.label,
            value=None,
            raw=a.raw,
            confidence=a.confidence,
            icon_box=a.icon_box,
            ocr_box=a.ocr_box,
            success=False,
            unstable=True,
            alt_raw=getattr(b, "raw", None),
            alt_value=getattr(b, "value", None),
        )
        log.warning(
            "[资源统计] 读数两次不一致，不采信：%s 第1次=%r(%r) 第2次=%r(%r)",
            a.label, a.raw, a.value, getattr(b, "raw", None), getattr(b, "value", None),
        )
    return merged


def read_resources(context: Context, image=None, read_once=None, grab=None) -> dict[str, ResourceReading]:
    """连读两帧，两次一致的读数才采信（P-212）。

    read_once / grab 是可注入点（离线测试用假读数/假抓帧替换，不需要设备或 OCR 引擎）：
        read_once(context, image) -> dict[str, ResourceReading]
        grab(context) -> image
    第二帧抓帧或读数抛异常时退回单帧（与旧行为一致），方向/量级守卫仍然生效，
    不让旁路统计打断任务。
    """
    global _LAST_READ_IMAGES
    reader = read_once or read_frame
    grabber = grab or _grab_image
    first_image = image if image is not None else grabber(context)
    first = reader(context, first_image)
    second_image = None
    second = None
    try:
        second_image = grabber(context)
        second = reader(context, second_image)
    except Exception as exc:
        log.warning("[资源统计] 第二帧复读失败，本次按单帧读数记账：%s", exc)
    _LAST_READ_IMAGES = (first_image, second_image)
    if second is None:
        return first
    return _merge_two_reads(first, second)


# ---------- P-212 守卫：任务方向期望 + delta 量级 ----------

# 任务 → 各货币的期望方向：
#   "down" = 只应减少或不变；"up" = 只应增加或不变；"flat" = 不应变化；
#   未列出的货币不判方向（体力不在此表：嗑药会增、扫荡会减，两者都合法，只判量级）。
# 必须覆盖「会用到资源统计」的全部 task 名：2026-11-26 全仓扫描 assets/resource/pipeline，
# resource_stats 的 task 参数恰好只有这 6 个。逐条依据：
#   ShopPurchase    —— 限时贸易/异星灰域/罕见星尘/镜像竞技/角斗场五个商店 pipeline
#                      （docs/resource_stats.md「2026-11-15 采集扩容」）只花货币不产出；
#                      P-212 现场：0 花费时 304957 不变，真扣 75000。⇒ 金币/粲晶只减。
#   StartUp         —— 启动游戏只从启动页走到主界面，不改货币
#                      （P-212 用户口径「StartUp 之类不应改变金币」）。⇒ 金币/粲晶不变。
#   DailyRewards    —— 领取奖励（邮件→每日→通行证→免费礼包）只发奖不扣钱。⇒ 只增。
#   MailAttachments —— 邮件附件领取只发奖。⇒ 只增。
#   InfraShift      —— 基建换班会交付「基建_星币_可交付」订单（基建.json:1215），
#                      星币=金币只进不出；粲晶不消耗。⇒ 只增。
#   ChipCraft       —— 芯片制造消耗金币/粲晶合成，不产出货币。⇒ 只减。
TASK_DIRECTIONS = {
    "ShopPurchase": {"coin": "down", "gem": "down"},
    "StartUp": {"coin": "flat", "gem": "flat"},
    "DailyRewards": {"coin": "up", "gem": "up"},
    "MailAttachments": {"coin": "up", "gem": "up"},
    "InfraShift": {"coin": "up", "gem": "up"},
    "ChipCraft": {"coin": "down", "gem": "down"},
    "DailyExplore": {"coin": "up", "gem": "up"},
}

# 量级上限：|delta| > ratio * max(|before|, |after|, 1) 即拒收。
# 取 50% 的依据（都能在 docs/问题登记.md 的 P-212 行核对）：
#   - 假账 1（06:09）：379957 → 2304957，delta +1925000 = 余额的 83%；
#   - 假账 2（06:20）：before 2304957（错读）→ 304957，delta -2000000 = 余额的 87%；
#   - 假账 3（同 run 粲晶）：before 83（截断）→ 8316，delta -8233 = 余额的 99%；
#   - 见过的最大的合法单任务变动：限时贸易真扣 75000 / 304957 = 24.6%。
# 50% 相对最大合法变动留 2 倍余量，同时把上面三个假账（83%/87%/99%）全部挡掉。
GUARD_MAX_RATIO = {"coin": 0.5, "gem": 0.5}

# 体力不走比例：满体力一次扫荡就是 100%（240→0 正常），比例阈值会误杀。
# 体力改用「一管体力」硬上限：单任务 |delta| > max(240, before.max, after.max) 即拒收。
AP_MAX_DEFAULT = 240

_DIRECTION_WORDS = {"down": "只应减少或不变", "up": "只应增加或不变", "flat": "不应变化"}

# P-214 预期支出放行：|delta| <= 预期支出 * (1 + 5%) + 1000 时放行量级守卫。
# 取 5% / 1000 的依据（2026-11-26 12:02 限时贸易真机轮）：
#   计划两件 108000 + 120000 = 228000，实际扣 228000，误差 0；
#   但「购买所有本商品」会因限购/售罄中途停手，实际支出可能少于计划 ⇒ 只做上界，不做下界；
#   1000 的余量覆盖 OCR 读价的个位误差，5% 覆盖折扣/涨价导致的单件价差。
EXPECTED_SPEND_MARGIN_RATIO = 0.05
EXPECTED_SPEND_MARGIN_ABS = 1000

# task -> 本轮预期的金币支出（正整数）。由业务侧写入，资源统计 after 用完即清。
_EXPECTED_SPEND: dict[str, int] = {}
_EXPECTED_SPEND_LOCK = threading.Lock()


def set_expected_spend(task: str, amount) -> None:
    """登记本任务本轮的预期金币支出；amount 为 0/None/非法时清空（P-214）。"""
    task = str(task or "")
    if not task:
        return
    try:
        value = int(amount)
    except (TypeError, ValueError):
        value = 0
    with _EXPECTED_SPEND_LOCK:
        if value > 0:
            _EXPECTED_SPEND[task] = value
        else:
            _EXPECTED_SPEND.pop(task, None)


def get_expected_spend(task: str):
    """读本任务登记的预期支出（未登记返回 None）。"""
    with _EXPECTED_SPEND_LOCK:
        return _EXPECTED_SPEND.get(str(task or ""))


def pop_expected_spend(task: str) -> None:
    """取走并清空本任务的预期支出（after 记账后调用，避免串到下一个任务）。"""
    with _EXPECTED_SPEND_LOCK:
        _EXPECTED_SPEND.pop(str(task or ""), None)


def _expected_spend_allows(expected, delta: int) -> bool:
    """扣减额不超过登记的预期支出（含容差）时返回 True；只用于减少方向的货币。"""
    if not isinstance(expected, int) or expected <= 0:
        return False
    if delta >= 0:
        return False
    limit = int(expected * (1 + EXPECTED_SPEND_MARGIN_RATIO)) + EXPECTED_SPEND_MARGIN_ABS
    return abs(delta) <= limit


def _ap_current(value):
    return value.get("current") if isinstance(value, dict) else None


def _ap_guard_limit(before_value, after_value) -> int:
    """体力单任务允许的最大变动：max(240, before.max, after.max)。"""
    limits = [AP_MAX_DEFAULT]
    for value in (before_value, after_value):
        max_value = value.get("max") if isinstance(value, dict) else None
        if isinstance(max_value, int) and max_value > 0:
            limits.append(max_value)
    return max(limits)


def guard_delta(task: str, key: str, before_val, after_val, delta: int,
                ap_limit: int | None = None, expected_spend: int | None = None) -> str | None:
    """P-212 守卫：方向或量级不合理时返回原因码（"direction"/"magnitude"），放行返回 None。

    P-214：金币的扣减额不超过业务侧登记的预期支出时，量级守卫放行（连买多件的合法大额支出）。
    """
    direction = TASK_DIRECTIONS.get(str(task), {}).get(key)
    if direction == "down" and delta > 0:
        return "direction"
    if direction == "up" and delta < 0:
        return "direction"
    if direction == "flat" and delta != 0:
        return "direction"
    if key == "ap":
        if abs(delta) > (ap_limit or AP_MAX_DEFAULT):
            return "magnitude"
        return None
    ratio = GUARD_MAX_RATIO.get(key)
    if ratio is not None:
        scale = max(abs(before_val), abs(after_val), 1)
        if abs(delta) > ratio * scale:
            if key == "coin" and _expected_spend_allows(expected_spend, delta):
                return None
            return "magnitude"
    return None


def _guard_reason_text(task: str, key: str, info: dict) -> str:
    """把守卫原因码翻成人话，供 log.warning 一行说明依据。"""
    label = RESOURCES[key]["label"]
    if info["reason"] == "direction":
        expect = TASK_DIRECTIONS.get(str(task), {}).get(key)
        return "方向不符：%s 在 %s 中%s" % (label, task, _DIRECTION_WORDS.get(expect, "期望未知"))
    if key == "ap":
        return "量级越界：体力单任务变动超过一管体力（%d）" % AP_MAX_DEFAULT
    ratio = GUARD_MAX_RATIO.get(key) or 0.5
    return "量级越界：|delta| 超过余额的 %d%%" % int(ratio * 100)


def evaluate_deltas(task: str, before_resources: dict, readings: dict) -> tuple[dict, dict]:
    """算 after-before 差值并过守卫，返回 (delta, rejected)。纯函数：不写日志、不落盘。

    rejected[key] = {"reason": "direction"|"magnitude", "before": bv, "after": av, "delta": d}
    """
    delta: dict[str, Any] = {}
    rejected: dict[str, dict] = {}
    for key in RESOURCES:
        before_value = (before_resources.get(key) or {}).get("value")
        after_reading = readings.get(key)
        after_value = after_reading.value if after_reading else None
        if key == "ap":
            bv = _ap_current(before_value)
            av = _ap_current(after_value)
        else:
            bv = before_value
            av = after_value
        if bv is None or av is None:
            delta[key] = None
            continue
        d = av - bv
        reason = guard_delta(
            task, key, bv, av, d,
            ap_limit=_ap_guard_limit(before_value, after_value) if key == "ap" else None,
            expected_spend=get_expected_spend(task) if key == "coin" else None,
        )
        if reason is None:
            delta[key] = d
        else:
            # 拒收：delta 记 null（不写假账），证据放 rejected 里留给复核
            delta[key] = None
            rejected[key] = {"reason": reason, "before": bv, "after": av, "delta": d}
    return delta, rejected


# ---------- 存储 ----------

def _jsonl_append(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


@dataclass
class TaskSnapshot:
    ts: str
    resources: dict[str, ResourceReading]

    def to_dict(self) -> dict:
        return {
            "ts": self.ts,
            "resources": {k: v.to_dict() for k, v in self.resources.items()},
        }


def record_before(account: str, task: str, run_id: str, readings: dict[str, ResourceReading]) -> dict:
    """记录任务前快照，返回写入的记录。"""
    ts = datetime.now().isoformat(timespec="seconds")
    record = {
        "schema": SCHEMA_VERSION,
        "ts": ts,
        "account": account,
        "task": task,
        "run_id": run_id,
        "phase": "before",
        "resources": {k: v.to_dict() for k, v in readings.items()},
    }
    _jsonl_append(jsonl_path(account), record)
    return record


def record_after(account: str, task: str, run_id: str, before: dict, readings: dict[str, ResourceReading],
                 extra: dict | None = None, guard_result: tuple[dict, dict] | None = None) -> dict:
    """记录任务后快照 + 差值，返回写入的记录。

    P-212：delta 先过 evaluate_deltas 守卫。被拒收的资源 delta 记 null，记录新增 rejected
    （原因/两次读数），并逐条 log.warning；extra 用于附加证据帧位置等新增字段。
    """
    ts = datetime.now().isoformat(timespec="seconds")
    before_resources = before.get("resources", {})
    if guard_result is None:
        delta, rejected = evaluate_deltas(task, before_resources, readings)
    else:
        delta, rejected = guard_result
    for key, info in rejected.items():
        log.warning(
            "[资源统计] 拒收读数 run_id=%s 任务=%s %s before=%s after=%s delta=%s 原因=%s（%s）",
            run_id, task, RESOURCES[key]["label"], info["before"], info["after"],
            info["delta"], info["reason"], _guard_reason_text(task, key, info),
        )
    record = {
        "schema": SCHEMA_VERSION,
        "ts": ts,
        "account": account,
        "task": task,
        "run_id": run_id,
        "phase": "after",
        "resources": {k: v.to_dict() for k, v in readings.items()},
        "delta": delta,
        "before_ts": before.get("ts"),
    }
    if rejected:
        record["rejected"] = rejected
    if extra:
        record.update(extra)
    _jsonl_append(jsonl_path(account), record)
    return record


def record_missing(account: str, task: str, readings: dict[str, ResourceReading],
                   reason: str, frame=None) -> dict:
    """无配对 before 时写入的 after 记录：delta 全 null，并标出缺失原因。

    P-177 拍板：统计是旁路不是任务目的，缺 before 只标注、不写假 0、不阻断任务。
    """
    ts = datetime.now().isoformat(timespec="seconds")
    record = {
        "schema": SCHEMA_VERSION,
        "ts": ts,
        "account": account,
        "task": task,
        "run_id": datetime.now().strftime("%Y%m%d%H%M%S%f"),
        "phase": "after",
        "resources": {k: v.to_dict() for k, v in readings.items()},
        "delta": {key: None for key in RESOURCES},
        "before_ts": None,
        "stats_missing": reason,
    }
    if frame is not None:
        record["frame"] = str(frame)
    _jsonl_append(jsonl_path(account), record)
    return record


def _save_stats_frame(context: Context, image=None):
    """统计缺失留帧：复用 ui_mask 的 logs/mask_fail/ 约定；失败不影响主流程。"""
    try:
        from ui_mask import _save_frame

        return _save_frame(context, "资源统计_no_pair_before", image)
    except Exception as exc:
        log.warning("[资源统计] 存帧失败（不影响主流程）：%s", exc)
        return None


def _save_evidence_frame(context: Context, label: str, image=None):
    """证据帧：复用 ui_mask 的 logs/mask_fail/ 约定；image 为 None 时直接跳过。

    跳过而不重新截屏，是为了不让证据帧变成「事发之后」的另一张图。
    """
    if image is None:
        return None
    try:
        from ui_mask import _save_frame

        return _save_frame(context, label, image)
    except Exception as exc:
        log.warning("[资源统计] 证据帧保存失败（不影响主流程）：%s", exc)
        return None


def _save_rejected_frames(context: Context, run_id: str, rejected: dict,
                          before_image, after_image) -> dict:
    """被拒收的资源：把 before/after 两帧落盘，返回 {key: {"before": 路径, "after": 路径}}。"""
    frames: dict[str, dict] = {}
    for key in rejected:
        label = RESOURCES[key]["label"]
        pair: dict[str, str] = {}
        before_path = _save_evidence_frame(context, "资源统计_拒收_%s_%s_before" % (label, run_id), before_image)
        if before_path:
            pair["before"] = str(before_path)
        after_path = _save_evidence_frame(context, "资源统计_拒收_%s_%s_after" % (label, run_id), after_image)
        if after_path:
            pair["after"] = str(after_path)
        if pair:
            frames[key] = pair
    return frames


def _save_unstable_frames(context: Context, run_id: str, unstable: list) -> dict:
    """读数两次不一致：把参与比对的两帧落盘，返回 {"first": 路径, "second": 路径}。"""
    if not unstable:
        return {}
    first_image, second_image = _LAST_READ_IMAGES
    frames: dict[str, str] = {}
    first_path = _save_evidence_frame(context, "资源统计_读数不稳定_%s_first" % run_id, first_image)
    if first_path:
        frames["first"] = str(first_path)
    second_path = _save_evidence_frame(context, "资源统计_读数不稳定_%s_second" % run_id, second_image)
    if second_path:
        frames["second"] = str(second_path)
    return frames


def _log_unstable(task: str, run_id: str, readings: dict) -> list:
    """unstable 的资源逐条 log.warning，返回这些资源的 key 列表。"""
    unstable: list[str] = []
    for key, reading in readings.items():
        if getattr(reading, "unstable", False):
            unstable.append(key)
            log.warning(
                "[资源统计] 读数两次不一致，本次不采信 run_id=%s 任务=%s %s 第1次=%r 第2次=%r",
                run_id, task, getattr(reading, "label", key),
                getattr(reading, "raw", None), getattr(reading, "alt_raw", None),
            )
    return unstable


def format_summary(task: str, delta: dict[str, Any], before: dict, after: dict) -> str:
    """生成日志摘要行，如：本次 +1240 金币, +3 粲晶, 体力 201→200"""
    parts = []
    for key, spec in RESOURCES.items():
        d = delta.get(key)
        if d is None:
            parts.append(f"{spec['label']} 识别失败")
            continue
        if key == "ap":
            bv = before.get("ap", {}).get("value")
            av = after.get("ap", {}).get("value")
            bc = bv.get("current") if isinstance(bv, dict) else "?"
            ac = av.get("current") if isinstance(av, dict) else "?"
            parts.append(f"{spec['label']} {bc}→{ac}")
        else:
            sign = "+" if d > 0 else ""
            parts.append(f"{spec['label']} {sign}{d}")
    return f"本次 {task}：{'，'.join(parts)}"


# ---------- 自定义动作 ----------

class ResourceStatsAction(CustomAction):
    """资源统计动作。param: {task, phase: 'before'|'after', account?}"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        try:
            raw = getattr(argv, "custom_action_param", None) or "{}"
            param = json.loads(raw)
            if isinstance(param, str):
                param = json.loads(param)
            task = str(param.get("task") or "unknown")
            phase = str(param.get("phase") or "before")
            account = resolve_account_id(param.get("account"))

            image = context.tasker.controller.post_screencap().wait().get()
            readings = read_resources(context, image)

            if phase == "before":
                # P-214：新一轮开始即清掉上一轮登记的预期支出，避免串账。
                set_expected_spend(task, 0)
                run_id = datetime.now().strftime("%Y%m%d%H%M%S%f")
                record = record_before(account, task, run_id, readings)
                with _SESSION_LOCK:
                    _SESSION[run_id] = record
                    _SESSION_FRAMES[run_id] = image
                if _log_unstable(task, run_id, readings):
                    log.warning("[资源统计] %s 任务前读数存在不稳定项 run_id=%s", task, run_id)
                log.info("[资源统计] %s 任务前快照已记录 run_id=%s", task, run_id)
                return True

            if phase == "after":
                # 取同任务的最近一条 before；无配对即失败，不写假记录
                with _SESSION_LOCK:
                    before = None
                    for rec in reversed(list(_SESSION.values())):
                        if rec.get("task") == task:
                            before = rec
                            break
                    if before is None:
                        # P-177：无配对 before（进程重启必然丢 _SESSION）只标注缺失，不阻断任务。
                        frame = _save_stats_frame(context, image)
                        record_missing(account, task, readings, "no_pair_before", frame=frame)
                        detail = (
                            "任务 %s 没有可配对的任务前快照（stats_missing=no_pair_before），"
                            "本次不计算差值，任务继续；证据帧=%s"
                        ) % (task, frame or "未保存")
                        log.warning("[资源统计] %s", detail)
                        diag.notify("资源统计缺失：%s" % detail, level="warn")
                        diag.stage("资源统计·SKIP_no_pair_before", detail, result="skip")
                        return True
                    run_id = before["run_id"]
                    _SESSION.pop(run_id, None)
                    before_image = _SESSION_FRAMES.pop(run_id, None)

                # P-212：先算守卫结果，被拒收时把两次读数帧落盘，再写记录
                unstable = _log_unstable(task, run_id, readings)
                delta, rejected = evaluate_deltas(task, before["resources"], readings)
                extra: dict[str, Any] = {}
                frames = _save_rejected_frames(context, run_id, rejected, before_image, image)
                if frames:
                    extra["evidence_frames"] = frames
                unstable_frames = _save_unstable_frames(context, run_id, unstable)
                if unstable_frames:
                    extra["unstable_frames"] = unstable_frames

                record = record_after(
                    account, task, run_id, before, readings,
                    extra=extra or None, guard_result=(delta, rejected),
                )
                summary = format_summary(
                    task, record["delta"],
                    before["resources"], record["resources"],
                )
                log.info("[资源统计] %s", summary)
                # P-214：预期支出只对本轮有效，用完即清。
                pop_expected_spend(task)
                return True

            log.error("[资源统计] 未知 phase: %s", phase)
            return False
        except Exception:
            log.exception("[资源统计] 动作执行失败")
            return False


_INSTANCES.append(ResourceStatsAction())
