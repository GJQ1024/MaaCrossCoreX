# -*- coding: utf-8 -*-
"""Configure the limited-store OCR whitelist from the current MFA task settings."""

from __future__ import annotations

import diag
import json
import logging
import os
from pathlib import Path
import re
import time

from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

from chip_domain import ALL_SKILLS, normalize_ocr
from chip_filter_flow import DETAIL_CLOSE_BLANK
from chip_plan_service import PROJECT_ROOT, load_filter_plan
from chip_recognition import evaluate_chip
from daily_chip_rewards import DailyChipRewardFlow, _new_summary
from resource_stats import set_expected_spend
from stop_guard import ActionStopped, ensure_running
from viewport import REFERENCE_SIZE, image_size, scale_point, scale_swipe


log = logging.getLogger("laa.limited_trade")

MATERIAL_ITEMS = (
    "亚金合金", "亚金电池", "亚金组件", "亚金半导体", "涅槃剂", "晶片",
    "幻金能源", "幻金碳", "荧晶精华瓶", "荧晶单元", "亚金外壳", "亚金蓄能器",
    "亚金装置", "亚金二极管", "凝胶", "结晶体", "幻金聚变器", "幻金刚石",
    "荧晶培养罐", "荧晶密钥", "初级硅化剂", "进化之息", "涅槃凝胶",
)
SKILL_BOOK_ITEMS = {
    "技能书Ⅰ": "武装技能训练",
    "技能书Ⅱ": "技能2",
    "技能书Ⅲ": "技能3",
}
TRAINING_ITEMS = tuple(SKILL_BOOK_ITEMS.values())
MODULE_ITEMS = ("稀有模块", "定制模块")
def _discover_chip_types(path=None):
    """从 purchase_whitelist 的芯片箱清单派生芯片类型（不硬编码任何版本的商品名）。

    2026-11-24（P-168）：旧常量 (连击/精力/装填/重击/痛击/扩大/特防) 与 11-05
    实测货架（征服/钝化/神速/痛击/蓄能/屏障/装填/乘风/光幕/神威）只有 2 个对得上，
    白名单因此点不出真实商品。这里以配置为唯一事实来源；读不到就返回空元组
    （fail-closed，宁可这轮不买芯片箱，也不拿旧名去猜）。

    2026-11-25（P-182）：配置清单按「获取来源只有商店（每日商店/限时贸易所、
    角斗场商店兑换）」收窄，优先读显式的 chip_types；老配置没有该键时退回
    items 里的 R4/R5…芯片箱 名单。
    """
    source = Path(path) if path else PROJECT_ROOT / "config" / "purchase_whitelist.json"
    try:
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        store = data["stores"]["limited_trade"]
    except FileNotFoundError:
        # 白名单是运行期必需配置：发布产物必须带上它，缺了芯片箱整类静默不买。
        # 行为仍是 fail-closed（返回空元组），但必须 ERROR 级别并写清缺的是哪个文件。
        log.error(
            "缺少 config/purchase_whitelist.json（发布产物必须带上该配置），"
            "芯片箱白名单为空（fail-closed）：%s",
            source,
        )
        return ()
    except Exception as exc:
        log.error("读取限时贸易芯片箱清单失败，芯片箱白名单为空（fail-closed）：%s", exc)
        return ()
    types = []
    declared = store.get("chip_types")
    if isinstance(declared, list):
        for name in declared:
            chip = str(name or "").strip()
            if chip and chip not in types:
                types.append(chip)
    if not types:
        for item in store.get("items") or []:
            if not isinstance(item, dict):
                continue
            match = re.match(r"^R[45](.+?)芯片箱$", str(item.get("name") or ""))
            if match and match.group(1) not in types:
                types.append(match.group(1))
    if not types:
        log.warning("限时贸易芯片箱清单里没有可识别的芯片类型：%s", source)
    return tuple(types)


def _discover_chip_rarities(path=None):
    """从 purchase_whitelist 读「允许购买的芯片箱稀有度」（P-210）。

    2026-11-26（P-210）：稀有度以前是模块常量 ("R4", "R5")，要放开/收紧 R5 只能改代码。
    现在把口径落到 config/purchase_whitelist.json 的 stores.limited_trade.chip_rarities：
    它是「允许买哪些稀有度」的唯一事实来源，GUI 里每种芯片箱的品质勾选只能在其之内再收窄。

    - 缺键 / 读不到 / 内容全非法 ⇒ 退回 ("R4", "R5")（= 放行 R5，与既有行为一致）
    - 声明成 ["R4"] ⇒ 白名单永远不含 R5（fail-closed：不买贵的，R5 单价 120000）
    """
    default = ("R4", "R5")
    source = Path(path) if path else PROJECT_ROOT / "config" / "purchase_whitelist.json"
    try:
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        declared = data["stores"]["limited_trade"].get("chip_rarities")
    except FileNotFoundError:
        log.error(
            "缺少 config/purchase_whitelist.json，芯片箱稀有度退回默认 %s：%s",
            default, source,
        )
        return default
    except Exception as exc:
        log.warning("读取限时贸易芯片箱稀有度失败，退回默认 %s：%s", default, exc)
        return default
    if not isinstance(declared, list):
        return default
    rarities = []
    for name in declared:
        value = str(name or "").strip().upper()
        if re.fullmatch(r"R[45]", value) and value not in rarities:
            rarities.append(value)
    if not rarities:
        log.warning(
            "限时贸易芯片箱稀有度声明里没有可用值，退回默认 %s：%s", default, source,
        )
        return default
    return tuple(rarities)


CHIP_TYPES = _discover_chip_types()
CHIP_RARITIES = _discover_chip_rarities()
SKILL_BOOK_TYPES = tuple(SKILL_BOOK_ITEMS)
STRATEGY_ALL = "购买所有本商品"
STRATEGY_ONE = "仅购买一个本商品"
STRATEGY_FALLBACK = "当没有其他满足要求商品时购买本商品"
STRATEGY_DISCOUNT = "只购买特价商品"
PURCHASE_STRATEGIES = (STRATEGY_ALL, STRATEGY_ONE, STRATEGY_FALLBACK, STRATEGY_DISCOUNT)
CATEGORY_ORDER = ("materials", "training", "modules", "chip_boxes")
# P-224（2026-11-26）：存量实例存的是旧默认 index（素材=兜底 2、芯片箱=全买 0），实例里存的是
# index，不会跟着 interface.json 的 default_case 变。这个界面开关决定这两类「旧默认值」是照旧
# 执行，还是按新版默认（仅购买一个本商品）解释；技能书与模块不受影响，用户显式选过的别的策略
# （如只买特价）也不会被改写 —— 只在当前值恰好等于旧默认值时才迁移。
STRATEGY_COMPAT_OPTION = "限时贸易_旧实例策略兼容"
STRATEGY_COMPAT_MIGRATE = "迁移到新版默认（素材/芯片箱仅购买一个）"
STRATEGY_COMPAT_LEGACY = "沿用旧版默认（素材兜底、芯片箱全买）"
STRATEGY_COMPAT_CASES = (STRATEGY_COMPAT_MIGRATE, STRATEGY_COMPAT_LEGACY)
LEGACY_STRATEGY_DEFAULTS = {
    "materials": STRATEGY_FALLBACK,
    "chip_boxes": STRATEGY_ALL,
}

# 1280x720 reference coordinates.  The first swipe exposes the slightly
# clipped products on the right; the inverse swipe restores the first page.
STORE_SWIPE_LEFT = (1080, 360, 820, 360, 500)
STORE_SWIPE_RIGHT = (820, 360, 1080, 360, 500)
STORE_SWIPE_SETTLE_SECONDS = 1.2
ITEM_OCR_MISS_LIMIT = 5
# 「购买所有本商品」买到缺货（2026-11-26，P-168 ③）的护栏：
# 单轮最多确认买到 MAX_PURCHASES_ALL 件；连续 NO_PROGRESS_LIMIT 次
# 「余额没变、也没买到」就停手，避免点不动时死循环。
MAX_PURCHASES_ALL = 20
NO_PROGRESS_LIMIT = 2
COIN_BALANCE_ROI = [1080, 5, 200, 70]
COIN_BALANCE_ATTEMPTS = 3
COIN_FLOOR_OPTION = "限时贸易_星币保留阈值"
COIN_FLOOR_INPUT = "星币下限"
CHIP_REWARD_POINT = (960, 575)
CHIP_REWARD_RESULT_FILE = PROJECT_ROOT / "config" / "limited_trade_chip_rewards_latest.json"
# 购买确认弹窗核对（2026-11-26，P-168 买错商品的第二道闸）：点商品卡后弹窗里有「购买内容」
# 商品全名和「售价」，点「购买」前必须跟本次计划项（name + price）核一遍。
# 三个 OCR ROI 都是 **1280x720 画布坐标**（pipeline_override 的 roi 按 1280 画布解释，
# 框架再映射到实际截图分辨率 —— 见 docs/resource_stats.md「坐标基准」，所以这里不套
# viewport.scale_roi）；点击点仍走 viewport.scale_point（1920 参考基准）。
# 实测帧（.tmp/verify-1126/cases/limited-ONE/20261126-012100/film/）：
#   0016_012146.png（R5精力 108000 弹窗）：商品名「R5精力芯片箱」1280(722,305,116,24)、
#     售价「108000」1280(753,226,79,28)、「购买」1280(853,522,55,29)、X 1280(1010,131,32,29)
#   0011_012134.png（R4特防 20000 弹窗）：商品名「R4特防芯片箱」1280(725,308,111,20)、
#     售价「20000」1280(757,231,63,19)、「购买」1280(853,523,53,31)、X 1280(1013,133,27,25)
# 两个 ROI 都做过离线 OCR 反证：只在框内取字，命中商品名/售价，且不含「购买内容」标签。
CONFIRM_NAME_ROI = [713, 296, 140, 39]       # 覆盖上面两帧的商品全名框（含 R4/R5 前缀）
CONFIRM_PRICE_ROI = [740, 217, 113, 45]      # 覆盖售价数字
CONFIRM_CLOSE_POINT = (1539, 218)            # 1280 (1026,145)：弹窗右上角关闭 X 的中心
CONFIRM_BUY_BUTTON_ROI = [810, 495, 160, 80]  # 与 pipeline Buyit 的 ^购买$ ROI 同源（实测含「购买」）
CONFIRM_READ_ATTEMPTS = 6
CONFIRM_READ_INTERVAL = 0.3
# 价格文本绑定（2026-11-16 货架帧实测 1280x720）：价格条在商品名正下方
# 40 像素左右；折扣角标「-10%」在卡片左上角，比商品名高约 147 像素。
# 纵向偏移一律以「标记中心 y - 名字中心 y」表示：向下为正，向上为负。
PRICE_MATCH_DX = 80
PRICE_MATCH_DY = (20, 80)
DISCOUNT_MATCH_DX = 100
DISCOUNT_MATCH_DY = (-200, -100)
# 价格文本（2026-11-26 实机帧 .tmp/verify-1126/nd_015945.png 1280x720）：
# 价格条最左边是六边形星币图标，OCR 有时把图标粘成一个符号（实测「@ 20000」，
# 1280 (310,578,90,24)，对应下排左数第一件 R4灵巧芯片箱）。只认纯数字会把整件判成
# 「读不到价」⇒ DISCOUNT/FALLBACK 排除它、ONE 又在价格未知下买（P-208）。
# 规则：允许数字前最多 3 个非文字符号（@ ¥ 空格 等），数字必须在结尾、1–9 位；
# 中文/字母/下划线一律不放过（否则「剩余1」「R4」「已售罄」会被当成价格）。
_PRICE_TEXT_RE = re.compile(r"^[^\w]{0,3}(\d{1,9})$")
_DISCOUNT_TEXT_RE = re.compile(r"\d+\s*%")
FRAME_DIR = Path(os.environ.get("MCC_SANDBOX_DIR") or (Path.home() / ".crosscore-auto")) / "needframes"

_SESSION = {}

# 资源统计的任务名（assets/resource/pipeline/base/限时贸易.json 里 resource_stats 的 task 参数）。
STATS_TASK = "ShopPurchase"


def record_confirmed_spend(price) -> int:
    """确认购买后累计本轮预期支出并登记给资源统计（P-214）。

    只在「购买确认弹窗核对通过、这一件真会花钱」之后调用：价格取弹窗实读售价（读不到由调用方
    传计划价）。累计值交给 resource_stats 的量级守卫，让「一次任务连买几件」造成的合法大额扣款
    （12:02 真机：420957→192957，占余额 54%）不被 50% 比例守卫误杀；价格未知时不登记、不改累计。
    返回累计值。
    """
    try:
        value = int(price)
    except (TypeError, ValueError):
        return int(_SESSION.get("expected_spend") or 0)
    if value <= 0:
        return int(_SESSION.get("expected_spend") or 0)
    total = int(_SESSION.get("expected_spend") or 0) + value
    _SESSION["expected_spend"] = total
    set_expected_spend(STATS_TASK, total)
    log.info("限时贸易所本轮预期支出累计：+%d = %d 星币（供资源统计放行）", value, total)
    return total

DEFAULT_SETTINGS = {
    "coin_floor": 200000,
    "materials": True,
    "training": True,
    "skill_books": set(SKILL_BOOK_TYPES),
    "modules": True,
    "chip_boxes": False,
    "chip_types": set(CHIP_TYPES),
    "chip_rarities": {name: set(CHIP_RARITIES) for name in CHIP_TYPES},
    "strategies": {
        "materials": STRATEGY_ONE,
        "training": STRATEGY_ONE,
        "modules": STRATEGY_ONE,
        "chip_boxes": STRATEGY_ONE,
    },
}


def _project_root():
    return Path(__file__).resolve().parent.parent


def instance_config_path():
    configured = os.environ.get("MAA_INSTANCE_CONFIG")
    instance_id = os.environ.get("MFA_INSTANCE_ID", "").strip()
    root = _project_root()
    candidates = [
        Path(configured) if configured else None,
        root / "config" / "instances" / (instance_id + ".json") if instance_id else None,
        root / "config" / "instances" / "default.json",
        root / "install" / "config" / "instances" / "default.json",
        root / "gui" / "config" / "instances" / "default.json",
    ]
    return next((path for path in candidates if path and path.is_file()), candidates[1])


def _walk_options(items):
    for item in items or []:
        if not isinstance(item, dict):
            continue
        yield item
        yield from _walk_options(item.get("sub_options") or item.get("option"))


def _switch_enabled(item, case_names, default):
    if not isinstance(item, dict):
        return default
    selected = item.get("selected_case")
    if isinstance(selected, str):
        return selected.lower() in {"yes", "y"}
    try:
        index = int(item.get("index"))
    except (TypeError, ValueError):
        return default
    if 0 <= index < len(case_names):
        return str(case_names[index]).lower() in {"yes", "y"}
    return default


def _checkbox_cases(item, case_names, default):
    if not isinstance(item, dict):
        return set(default)
    selected = item.get("selected_cases")
    if isinstance(selected, list):
        return {str(value) for value in selected if str(value) in case_names}
    indices = item.get("index")
    if isinstance(indices, list):
        return {
            case_names[index] for index in indices
            if isinstance(index, int) and 0 <= index < len(case_names)
        }
    return set(default)


def _select_case(item, case_names, default):
    if not isinstance(item, dict):
        return default
    selected = item.get("selected_case")
    if selected in case_names:
        return selected
    try:
        index = int(item.get("index"))
    except (TypeError, ValueError):
        return default
    return case_names[index] if 0 <= index < len(case_names) else default


def _nonnegative_input(item, input_name, default=0):
    if not isinstance(item, dict):
        return default

    def parse(value):
        try:
            return max(0, int(str(value).strip()))
        except (TypeError, ValueError):
            return None

    data = item.get("data") or {}
    if input_name in data:
        parsed = parse(data[input_name])
        if parsed is not None:
            return parsed
    for value in data.values():
        parsed = parse(value)
        if parsed is not None:
            return parsed
    for row in (item.get("input") or item.get("inputs") or []):
        parsed = parse(row.get("value"))
        if parsed is not None:
            return parsed
    return default


def load_settings(path=None):
    settings = {
        "coin_floor": DEFAULT_SETTINGS["coin_floor"],
        "materials": DEFAULT_SETTINGS["materials"],
        "training": DEFAULT_SETTINGS["training"],
        "skill_books": set(DEFAULT_SETTINGS["skill_books"]),
        "modules": DEFAULT_SETTINGS["modules"],
        "chip_boxes": DEFAULT_SETTINGS["chip_boxes"],
        "chip_types": set(DEFAULT_SETTINGS["chip_types"]),
        "chip_rarities": {
            name: set(values)
            for name, values in DEFAULT_SETTINGS["chip_rarities"].items()
        },
        "strategies": dict(DEFAULT_SETTINGS["strategies"]),
    }
    try:
        config_path = Path(path) if path else instance_config_path()
        data = json.loads(config_path.read_text(encoding="utf-8-sig"))
        task = next(
            item for item in data.get("TaskItems", [])
            if item.get("entry") == "限时贸易所购买" or item.get("name") == "限时贸易所购买"
        )
        options = {item.get("name"): item for item in _walk_options(task.get("option", []))}
        settings["coin_floor"] = _nonnegative_input(
            options.get(COIN_FLOOR_OPTION), COIN_FLOOR_INPUT,
            DEFAULT_SETTINGS["coin_floor"],
        )
        settings["materials"] = _switch_enabled(
            options.get("限时贸易_购买素材"), ("Yes", "No"), True
        )
        settings["training"] = _switch_enabled(
            options.get("限时贸易_购买武装技能训练"), ("Yes", "No"), True
        )
        settings["skill_books"] = _checkbox_cases(
            options.get("限时贸易_技能书类型"), SKILL_BOOK_TYPES, SKILL_BOOK_TYPES
        )
        settings["modules"] = _switch_enabled(
            options.get("限时贸易_购买模块"), ("Yes", "No"), True
        )
        settings["chip_boxes"] = _switch_enabled(
            options.get("限时贸易_购买芯片箱"), ("Yes", "No"), False
        )
        settings["chip_types"] = _checkbox_cases(
            options.get("限时贸易_芯片箱类型"), CHIP_TYPES, CHIP_TYPES
        )
        for chip_type in CHIP_TYPES:
            settings["chip_rarities"][chip_type] = _checkbox_cases(
                options.get("限时贸易_%s芯片箱品质" % chip_type),
                CHIP_RARITIES,
                CHIP_RARITIES,
            )
        for category, option_name in (
            ("materials", "限时贸易_素材购买策略"),
            ("training", "限时贸易_技能书购买策略"),
            ("modules", "限时贸易_模块购买策略"),
            ("chip_boxes", "限时贸易_芯片箱购买策略"),
        ):
            settings["strategies"][category] = _select_case(
                options.get(option_name), PURCHASE_STRATEGIES,
                DEFAULT_SETTINGS["strategies"][category],
            )
        # P-224：旧实例策略兼容开关（缺省/读不到一律按迁移）。只改「值等于旧默认值」的项，
        # 技能书/模块不在此表内，用户显式选过的策略也不会被覆盖。
        compat = _select_case(
            options.get(STRATEGY_COMPAT_OPTION),
            STRATEGY_COMPAT_CASES,
            STRATEGY_COMPAT_MIGRATE,
        )
        if compat == STRATEGY_COMPAT_MIGRATE:
            for category, legacy_value in LEGACY_STRATEGY_DEFAULTS.items():
                if settings["strategies"][category] != legacy_value:
                    continue
                settings["strategies"][category] = STRATEGY_ONE
                log.info(
                    "限时贸易旧实例策略兼容：%s %s → %s（旧实例沿用旧默认值，界面开关=%s）",
                    category, legacy_value, STRATEGY_ONE, STRATEGY_COMPAT_MIGRATE,
                )
        else:
            log.info(
                "限时贸易旧实例策略兼容：按实例存的原样执行（界面开关=%s）",
                STRATEGY_COMPAT_LEGACY,
            )
    except Exception as exc:
        log.warning("读取限时贸易所设置失败，使用安全默认值：%s", exc)
    return settings


def _log_rarity_scope(settings):
    """P-210：把「哪些芯片类型只放行了部分稀有度」写进日志（不改白名单本身）。

    稀有度来源链：config/purchase_whitelist.json 的 chip_rarities 决定可选范围，
    GUI 里每种芯片箱的「品质」勾选只能在该范围内再收窄。P-210 现场的白名单只有 7 项
    R4，就是实例配置里这 7 型的品质只勾了 R4 —— 这种事必须在日志里一眼看得出来，
    否则货架上的 R5（单价 120000）被过滤掉时无从追查。
    """
    settings = settings or {}
    if not settings.get("chip_boxes"):
        return
    selected_types = set(settings.get("chip_types") or ())
    rarity_map = settings.get("chip_rarities") or {}
    allowed = set(CHIP_RARITIES)
    narrowed = []
    for chip_type in CHIP_TYPES:
        if chip_type not in selected_types:
            continue
        chosen = set(rarity_map.get(chip_type) or ())
        if chosen != allowed:
            narrowed.append(
                "%s=%s" % (chip_type, "/".join(sorted(chosen)) if chosen else "未勾选")
            )
    if narrowed:
        log.warning(
            "限时贸易所芯片箱稀有度被收窄（可选 %s）：%s；未勾选的稀有度不会购买"
            "（R5 芯片箱单价 120000，价格敏感时保持现状即可）",
            "/".join(CHIP_RARITIES), "、".join(narrowed),
        )


def build_whitelist(settings):
    items = []
    if settings.get("materials"):
        items.extend(MATERIAL_ITEMS)
    if settings.get("training"):
        selected_books = set(settings.get("skill_books") or ())
        items.extend(
            item for name, item in SKILL_BOOK_ITEMS.items()
            if name in selected_books
        )
    if settings.get("modules"):
        items.extend(MODULE_ITEMS)
    if settings.get("chip_boxes"):
        selected_types = set(settings.get("chip_types") or ())
        rarity_map = settings.get("chip_rarities") or {}
        for chip_type in CHIP_TYPES:
            if chip_type not in selected_types:
                continue
            selected_rarities = set(rarity_map.get(chip_type) or ())
            for rarity in CHIP_RARITIES:
                if rarity in selected_rarities:
                    items.append("%s%s芯片箱" % (rarity, chip_type))
    return items


def merge_page_items(first, second):
    """Buy the shifted page first, then only non-overlapping first-page items."""
    second_unique = list(dict.fromkeys(second))
    second_names = set(second_unique)
    first_only = [name for name in dict.fromkeys(first) if name not in second_names]
    return second_unique, first_only


def item_category(name):
    if name in MATERIAL_ITEMS:
        return "materials"
    if name in TRAINING_ITEMS:
        return "training"
    if name in MODULE_ITEMS:
        return "modules"
    if name.startswith(CHIP_RARITIES) and name.endswith("芯片箱"):
        return "chip_boxes"
    return None


def is_chip_box(name):
    return item_category(str(name or "")) == "chip_boxes"


def chip_box_rarity(name):
    value = str(name or "")
    return next((rarity for rarity in CHIP_RARITIES if value.startswith(rarity)), None)


_RARITY_PREFIX_RE = re.compile(r"^R[45]")
CHIP_BOX_NAME_SUFFIXES = ("芯片箱", "芯")


def looks_like_chip_box_name(text):
    """这串 OCR 是否「看着像一件 R4/R5 芯片箱」（P-210 观测性，不参与购买决策）。

    用途只有一个：scan_items 用它把「货架上有、但没归一化到白名单」的芯片箱点名计数
    并打日志。白名单过滤仍只由 _canonical_item 决定，这里绝不参与选品。
    判定刻意放宽到截断名：「R5扩大」「R4光幕芯」这类货架截断串也要能点名，否则货架
    最左列被裁掉的 R5 依旧静默（P-210 现场就是 R5扩大/收割/神威/装填 被静默丢弃）。
    """
    value = "".join(str(text or "").split())
    if not _RARITY_PREFIX_RE.match(value):
        return False
    if value.endswith(CHIP_BOX_NAME_SUFFIXES):
        return True
    return any(chip_type in value for chip_type in CHIP_TYPES)


def spatial_order(items, row_tolerance=80):
    """Sort OCR records left-to-right within visual rows, then top-to-bottom."""
    rows = []
    for item in sorted(items, key=lambda value: (value["y"], value["world_x"])):
        row = next(
            (candidate for candidate in rows if abs(item["y"] - candidate["y"]) <= row_tolerance),
            None,
        )
        if row is None:
            row = {"y": item["y"], "items": []}
            rows.append(row)
        row["items"].append(item)
        row["y"] = sum(value["y"] for value in row["items"]) / len(row["items"])
    ordered = []
    for row in sorted(rows, key=lambda value: value["y"]):
        ordered.extend(sorted(row["items"], key=lambda value: value["world_x"]))
    return ordered


def select_purchase_plan(first, second, settings):
    """Return second-page and first-page item names selected by category strategy.

    2026-11-24 语义（P-168 拍板）：
      * 购买所有本商品   = 该类全部候选（本轮能买到的都买，反复买到缺货）
      * 仅购买一个本商品 = 每种符合条件的商品各买 1 件（不再只取空间序第一件）
      * 只购买特价商品   = 只买带折扣角标的商品；读不到折扣不算特价
      * 兜底策略        = 上面三类一件都没选中时，按类各买 1 件「有价格的最便宜」；
                          读不到价格的不参与比价、不购买（不猜价格，不买贵的）
    """
    # Prefer the shifted-page record for overlap; it is the page currently visible.
    unique = {item["name"]: item for item in first}
    unique.update({item["name"]: item for item in second})
    ordered = spatial_order(list(unique.values()))
    strategies = settings.get("strategies") or DEFAULT_SETTINGS["strategies"]

    def strategy_of(category):
        return strategies.get(
            category,
            DEFAULT_SETTINGS["strategies"].get(category, STRATEGY_ONE),
        )

    selected = []
    for category in CATEGORY_ORDER:
        candidates = [item for item in ordered if item_category(item["name"]) == category]
        if not candidates:
            continue
        strategy = strategy_of(category)
        if strategy == STRATEGY_ALL:
            selected.extend(candidates)
        elif strategy == STRATEGY_ONE:
            # 每种商品各 1 件：同名商品已在 unique 里去重，故每个候选各买一件
            selected.extend(candidates)
        elif strategy == STRATEGY_DISCOUNT:
            selected.extend(item for item in candidates if item.get("discounted"))

    if not selected:
        for category in CATEGORY_ORDER:
            if strategy_of(category) != STRATEGY_FALLBACK:
                continue
            candidates = [item for item in ordered if item_category(item["name"]) == category]
            if not candidates:
                continue
            priced = [
                item for item in candidates
                if isinstance(item.get("price"), int) and item["price"] > 0
            ]
            if not priced:
                log.warning(
                    "限时贸易所兜底策略：%s 类读不到任何价格，本次不购买（不猜价格）",
                    category,
                )
                continue
            cheapest = min(priced, key=lambda item: (item["price"], item["world_x"]))
            selected.append(cheapest)
            unpriced = len(candidates) - len(priced)
            if unpriced:
                log.warning(
                    "限时贸易所兜底策略：%s 类有 %d 件读不到价格，已排除在比价之外",
                    category, unpriced,
                )

    selected_names = {item["name"] for item in selected}
    second_names = [
        item["name"] for item in ordered
        if item["name"] in selected_names and item["page"] == "second"
    ]
    first_names = [
        item["name"] for item in ordered
        if item["name"] in selected_names and item["page"] == "first"
    ]
    return second_names, first_names


def _category_strategy(name, settings):
    category = item_category(str(name or ""))
    strategies = (settings or DEFAULT_SETTINGS).get("strategies") or DEFAULT_SETTINGS["strategies"]
    return strategies.get(
        category, DEFAULT_SETTINGS["strategies"].get(category, STRATEGY_ONE),
    )


def is_repeat_purchase_item(name, settings=None):
    """该商品所属类别是不是「购买所有本商品」——只有它才买到缺货。

    2026-11-26（P-168 ③）：ALL 以前与 ONE 是同一段 `selected.extend(candidates)`，
    计划里每件只出现一次，买完就没了。现在计划仍每件 1 次，由购买循环在确认买到
    之后把同一件留在 pending 里继续买，直到售罄 / 价格读不到 / 触到护栏。
    """
    settings = settings if settings is not None else (_SESSION.get("settings") or DEFAULT_SETTINGS)
    return _category_strategy(name, settings) == STRATEGY_ALL


def all_rebuy_step(record, balance_before, balance_after, bought_times=0,
                   all_purchases=0, stalls=0):
    """一次「购买所有本商品」购买尝试后的判定（纯函数：只吃货架记录与余额，不做 OCR）。

    参数
      record          engine.scan_items 对当前页解析出的同名记录；None = 货架上已找不到
      balance_before  这次购买前读到的星币
      balance_after   这次购买后读到的星币（余额没变小 ⇒ 没买到）
      bought_times    该名字本轮已确认买到的次数（不含这次）
      all_purchases   本轮 ALL 已确认购买总次数（不含这次）
      stalls          此前连续「余额没变且没买到」的次数

    返回 dict：rebuy / confirmed / bought / total / stalls / limited / reason / warn。
      rebuy=True  同一件仍可买（未售罄、价格可读、未触护栏），继续买同一件
      rebuy=False 放手（从 pending 摘掉该名字），reason 给日志与面板
    护栏：单轮最多 MAX_PURCHASES_ALL 次购买；连续 NO_PROGRESS_LIMIT 次无进展即停。
    """
    total = int(all_purchases or 0)
    bought = int(bought_times or 0)
    state = {
        "rebuy": False, "confirmed": False, "bought": bought, "total": total,
        "stalls": int(stalls or 0), "limited": False, "reason": "", "warn": False,
    }
    confirmed = (
        isinstance(balance_before, int)
        and isinstance(balance_after, int)
        and balance_after < balance_before
    )
    if not confirmed:
        state["stalls"] += 1
        state["warn"] = True
        state["rebuy"] = state["stalls"] < NO_PROGRESS_LIMIT
        if state["rebuy"]:
            state["reason"] = ("余额未变化（%s→%s），未确认买到，再试一次"
                               % (balance_before, balance_after))
        else:
            state["reason"] = ("连续%d次余额未变且没买到，停止继续购买该商品"
                               % state["stalls"])
        return state
    state["confirmed"] = True
    state["stalls"] = 0
    state["bought"] = bought + 1
    state["total"] = total + 1
    if state["total"] >= MAX_PURCHASES_ALL:
        state["limited"] = True
        state["warn"] = True
        state["reason"] = "本轮已达单轮上限 %d 次购买，不再继续买" % MAX_PURCHASES_ALL
        return state
    if record is None:
        # 不猜「应该还能买」：货架上读不到这件就放手，由 pipeline 走下一件。
        state["warn"] = True
        state["reason"] = "当前货架上已找不到该商品（不猜，停止继续买）"
        return state
    if record.get("sold_out"):
        state["reason"] = "已售罄"
        return state
    price = record.get("price")
    if not isinstance(price, int) or price <= 0:
        # 价格读不到就不买（P-168 拍板：不猜价格、不按 0 参与）
        state["warn"] = True
        state["reason"] = "价格读不到（不猜价格，停止继续买）"
        return state
    state["rebuy"] = True
    state["reason"] = "仍在售，剩余仍可买"
    return state


def apply_all_outcome(session, name, outcome):
    """把 all_rebuy_step 的判定落到 session 的待购队列与计数上（纯 dict 操作）。

    rebuy=True 才把 all_target 设成这件并把它留在 pending 里；放手时从
    pending / second_pending / first_pending 一起摘掉，回到正常的每件 1 次流程；
    触到单轮上限时把「购买所有本商品」类别的待购项整批摘掉（不再买这一类）。
    """
    counts = dict(session.get("all_counts") or {})
    counts[name] = int(outcome["bought"])
    session["all_counts"] = counts
    session["all_purchases"] = int(outcome["total"])
    session["all_stalls"] = int(outcome["stalls"])
    if outcome.get("limited"):
        session["all_limited"] = True
        session["all_target"] = None
        settings = session.get("settings") or DEFAULT_SETTINGS
        for key in ("pending", "second_pending", "first_pending"):
            session[key] = [
                item for item in (session.get(key) or [])
                if not is_repeat_purchase_item(item, settings)
            ]
        return
    if outcome["rebuy"]:
        session["all_target"] = name
        return
    session["all_target"] = None
    for key in ("pending", "second_pending", "first_pending"):
        session[key] = [item for item in (session.get(key) or []) if item != name]


def _param(raw):
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _hit(detail=None, box=(0, 0, 1, 1)):
    return CustomRecognition.AnalyzeResult(box=tuple(box), detail=detail or {})


def _box_tuple(box):
    if box is None:
        return None
    try:
        return tuple(box)
    except TypeError:
        values = [getattr(box, name, None) for name in ("x", "y", "width", "height")]
        return tuple(values) if all(value is not None for value in values) else None


# OCR 把「售罄」的「罄」认成字形相近的「馨」（实机 2026-11-26 帧 0009_012334.png：
# 售罄卡读到「售馨」「已售馨」「X 已售馨」，53 条 OCR 里 0 条字面「售罄」）⇒ 逐字面比
# 「售罄」永远不命中，售罄件被当成 price=None 的普通商品：ONE/ALL 仍会把它选进计划
# （点上去必然失败），FALLBACK 也只按「读不到价」排除。与 agent/alien_shop.py 的
# _is_soldout_text 同一口径（P-206）。
_SOLDOUT_CHARS = ("罄", "馨")


def is_soldout_text(text):
    """货架文案是否表示「已售罄」（容忍 OCR 把「罄」认成「馨」）。"""
    value = str(text or "")
    if "售罄" in value:
        return True
    return "售" in value and any(ch in value for ch in _SOLDOUT_CHARS)


def product_is_sold_out(product_box, sold_out_boxes):
    """Bind a sold-out label to the product name directly above it."""
    product = _box_tuple(product_box)
    if not product:
        return False
    px, py, pw, ph = product
    product_x = px + pw / 2
    product_y = py + ph / 2
    for raw in sold_out_boxes:
        box = _box_tuple(raw)
        if not box:
            continue
        sx, sy, sw, sh = box
        sold_x = sx + sw / 2
        sold_y = sy + sh / 2
        if abs(sold_x - product_x) <= 100 and 8 <= sold_y - product_y <= 100:
            return True
    return False


def _canonical_item(text, choices, stats=None):
    """把 OCR 串归一成白名单里的商品名；非精确分支必须核对稀有度前缀（P-168 买错商品）。

    2026-11-26 实机：货架最左列被裁成「精力芯片箱」「装填芯片箱」（R5 前缀被裁掉了），
    旧实现靠「反向包含 + 唯一命中」把它们认成白名单里的 R4精力芯片箱 / R4装填芯片箱，
    于是把物理上的 R5 卡当 R4 卡点了购买（两次共误花 228000 星币）。
    现在任何非精确匹配都要求「候选名自带的稀有度前缀确实出现在 OCR 串里」，否则
    fail-closed 返回 None，并计入 stats["missing_rarity"]（调用方汇进「读数不全」统计）。
    不许用「白名单里只有一种稀有度」之类的推断放行 —— 货架上 R4/R5 是同名不同价的实物。
    """
    value = "".join(str(text or "").split())
    exact = {"".join(item.split()): item for item in choices}
    if value in exact:
        return exact[value]

    def gated(candidate):
        rarity = chip_box_rarity(candidate)
        if rarity and rarity not in value:
            if stats is not None:
                stats["missing_rarity"] = int(stats.get("missing_rarity") or 0) + 1
            log.warning(
                "限时贸易货架商品名缺少稀有度前缀，已跳过以免买错：%s（候选 %s）",
                value, candidate,
            )
            return None
        return candidate

    contained = next(
        (item for normalized, item in exact.items() if normalized and normalized in value),
        None,
    )
    if contained:
        return gated(contained)
    # 货架会把长商品名截断（如「R4蓄能芯」「R5扩大」），反向包含只在唯一命中时采用，
    # 避免短前缀（"R4"）把多个芯片箱都匹配进来。
    if len(value) >= 4:
        truncated = [
            item for normalized, item in exact.items()
            if normalized and value in normalized and normalized != value
        ]
        if len(truncated) == 1:
            return gated(truncated[0])
    return None


def verify_purchase_confirm(planned_name, planned_price, popup_name, popup_price):
    """购买确认弹窗里的商品全名/售价是否与本次计划项一致（防误花钱的最后一道闸）。

    口径（读不到就不猜）：
    - 弹窗商品名读不到 → 取消：名字是唯一能区分 R4/R5 的字段，读不到无从核对。
    - 商品名不一致 → 取消（实机 case：计划 R4精力，弹窗 R5精力 108000）。
    - 计划价未知 → 只核名字放行：货架价读不到是常态（例如「@ 20000」不是价格标记），
      为这种情况拒绝购买会让整个限时贸易一件都不敢买。
    - 名字一致但弹窗售价读不到 → 取消：这是最后一秒的闸，宁可少买一次也不赌金额。
    - 售价不一致 → 取消。
    """
    popup = "".join(str(popup_name or "").split())
    planned = "".join(str(planned_name or "").split())
    if not popup:
        return {"ok": False, "reason": "弹窗商品名读不到"}
    if not planned or popup != planned:
        return {"ok": False, "reason": "商品名不一致"}
    if not isinstance(planned_price, int) or planned_price <= 0:
        return {"ok": True, "reason": "计划价格未知，只核对商品名"}
    if not isinstance(popup_price, int):
        return {"ok": False, "reason": "售价读不到（不猜价格）"}
    if planned_price != popup_price:
        return {"ok": False, "reason": "售价不一致"}
    return {"ok": True, "reason": "一致"}


def _locate_pending(detail, pending):
    """在整屏 OCR 结果里找一件待购商品，返回 (名字, box)。

    2026-11-24（P-192）：旧实现只把 detail.best_result 交给 _canonical_item，
    而 best_result 往往是「剩余1」「503757」这类高分数字，商品名永远轮不到
    当 best ⇒ 页面上明明有「进化之息」也判定位失败。实机证据
    .tmp/verify-shop/cases/limited/20261124-204429/rec_item_1.png：进化之息
    box (455,299,76,22) 分数 0.997，best_result 却是 (682,289) 的「剩余1」。
    现在遍历全部结果，按空间序（先上后下、先左后右）取第一件。
    """
    if not detail or not detail.hit:
        return None, None
    results = list(getattr(detail, "all_results", None) or [])
    best = getattr(detail, "best_result", None)
    if best is not None:
        results.insert(0, best)
    hits = []
    seen = set()
    for result in results:
        box = _box_tuple(getattr(result, "box", None))
        if not box or box in seen:
            continue
        name = _canonical_item(getattr(result, "text", ""), pending)
        if not name:
            continue
        seen.add(box)
        hits.append({
            "name": name,
            "box": box,
            "x": box[0] + box[2] / 2,
            "y": box[1] + box[3] / 2,
            "world_x": box[0] + box[2] / 2,
        })
    if not hits:
        return None, None
    first = spatial_order(hits)[0]
    return first["name"], first["box"]


def parse_coin_balance(text):
    """Parse the top-right total coin count; reject mixed labels and prices."""
    value = "".join(str(text or "").split()).replace(",", "").replace("，", "")
    return int(value) if re.fullmatch(r"\d{1,12}", value) else None


def _bind_mark(marks, name_x, name_y, dx_max, dy_min, dy_max):
    """Bind a price/discount OCR mark to the product name in the same column.

    marks 为 (center_x, center_y, value)，绑定条件是同一列（|dx|<=dx_max）
    且纵向偏移 dy = mark_y - name_y 落在 (dy_min, dy_max)（向下为正）；
    取距离最近的一条，读不到返回 None（不猜）。
    """
    best = None
    for mark_x, mark_y, value in marks:
        dx = abs(mark_x - name_x)
        if dx > dx_max:
            continue
        dy = mark_y - name_y
        if not (dy_min <= dy <= dy_max):
            continue
        score = (dx, abs(dy - (dy_min + dy_max) / 2))
        if best is None or score < best[0]:
            best = (score, value)
    return best[1] if best else None


def _save_frame(image, tag):
    """把当前帧留在 needframes/，失败诊断时用（diag.fail 只记路径，不落盘）。"""
    try:
        FRAME_DIR.mkdir(parents=True, exist_ok=True)
        path = FRAME_DIR / ("limited_trade_%s_%s.png" % (tag, time.strftime("%Y%m%d_%H%M%S")))
        try:
            import cv2
            cv2.imwrite(str(path), image)
        except Exception:
            from PIL import Image
            Image.fromarray(image[:, :, ::-1]).save(path)
        return path
    except Exception as exc:
        log.warning("限时贸易存帧失败 %s: %s", tag, exc)
        return None


class LimitedTradeEngine:
    def __init__(self):
        self.viewport = REFERENCE_SIZE
        self.sold_out_marker_count = 0

    def shot(self, context):
        ensure_running(context)
        image = context.tasker.controller.post_screencap().wait().get()
        self.viewport = image_size(image)
        return image

    @staticmethod
    def sleep(context, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            ensure_running(context)
            time.sleep(min(0.1, max(0.0, deadline - time.time())))

    def swipe(self, context, swipe, label):
        ensure_running(context)
        x1, y1, x2, y2, duration = scale_swipe(self.viewport, swipe)
        context.tasker.controller.post_swipe(x1, y1, x2, y2, duration).wait()
        log.info("限时贸易所%s：(%d,%d)->(%d,%d)，%dms", label, x1, y1, x2, y2, duration)

    def click(self, context, point, label):
        """按参考坐标点一下（viewpoint 缩放与 ChipFilterFlow._click 同口径）。"""
        ensure_running(context)
        actual = scale_point(self.viewport, point)
        context.tasker.controller.post_click(*actual).wait()
        log.info("按录制点击%s参考坐标(%d,%d)，实际坐标(%d,%d)", label, point[0], point[1], *actual)

    def recognize(self, context, image):
        """整屏 OCR 出全部文字，不再把 expected 设成白名单。

        2026-11-24（P-168）：旧的 expected=choices 让「售罄」等非白名单文本
        永远进不了结果，sold_out_marker_count 恒为 0，售罄商品被当成可买；
        现在全量取字，白名单/canonical 过滤与售罄判定都在本地做。
        """
        return context.run_recognition(
            "LimitedTradeProductOCR",
            image,
            pipeline_override={
                "LimitedTradeProductOCR": {
                    "recognition": "OCR",
                    "roi": [0, 0, 0, 0],
                    "expected": [],
                }
            },
        )

    def coin_balance(self, context):
        """Read a stable total from the dedicated top-right OCR region."""
        previous = None
        last_valid = None
        for attempt in range(1, COIN_BALANCE_ATTEMPTS + 1):
            image = self.shot(context)
            detail = context.run_recognition("LimitedTradeCoinOCR", image)
            results = list(getattr(detail, "all_results", None) or []) if detail else []
            best = getattr(detail, "best_result", None) if detail else None
            if best is not None:
                results.insert(0, best)
            values = []
            for result in results:
                value = parse_coin_balance(getattr(result, "text", ""))
                if value is not None and value not in values:
                    values.append(value)
            current = values[0] if len(values) == 1 else None
            if current is None:
                log.warning("第%d次未能唯一读取限时贸易所右上角星币：%s", attempt, values)
            elif current == previous:
                log.info("限时贸易所星币 OCR 稳定读取=%d", current)
                return current
            else:
                previous = current
                last_valid = current
                log.info("限时贸易所星币 OCR 第%d次读数=%d，等待复核", attempt, current)
            if attempt < COIN_BALANCE_ATTEMPTS:
                self.sleep(context, 0.25)
        log.error("限时贸易所星币 OCR 未能获得两次一致读数，最后有效读数=%s", last_valid)
        return None

    def scan_items(self, context, image, choices, page, world_x_offset=0, stats=None):
        """整屏 OCR -> 本地白名单过滤，同时绑定价格与折扣角标。

        价格/折扣都只是「读到了就用」：读不到留 None，后续比价必须排除它，
        不许按 0 或猜测值参与（P-168 拍板）。
        """
        detail = self.recognize(context, image)
        if not detail or not detail.hit:
            return []
        results = list(getattr(detail, "all_results", None) or [])
        best = getattr(detail, "best_result", None)
        if best is not None:
            results.insert(0, best)
        boxes = [(result, _box_tuple(getattr(result, "box", None))) for result in results]
        sold_out_boxes = []
        seen_sold_out_boxes = set()
        price_marks = []
        discount_marks = []
        for result, box in boxes:
            text = "".join(str(getattr(result, "text", "")).split())
            if is_soldout_text(text):
                if box and box not in seen_sold_out_boxes:
                    sold_out_boxes.append(box)
                    seen_sold_out_boxes.add(box)
                continue
            if not box:
                continue
            center_x = box[0] + box[2] / 2
            center_y = box[1] + box[3] / 2
            digits = text.replace(",", "").replace("，", "")
            price_match = _PRICE_TEXT_RE.match(digits)
            if price_match:
                price_marks.append((center_x, center_y, int(price_match.group(1))))
            elif _DISCOUNT_TEXT_RE.search(text):
                discount_marks.append((center_x, center_y, text))
        self.sold_out_marker_count += len(sold_out_boxes)
        if stats is not None:
            # 2026-11-26（P-211）：把「这一页的货架到底读不读得到」的证据交给调用方。
            # 返回值只含白名单命中项，所以只看它分辨不出「整屏读不到」和「有货但都不在
            # 白名单」；价格条/折扣角标/售罄角标是页面侧的可读证据，与白名单无关。
            # 星币 HUD 不算：它不随货架消失（见 COIN_BALANCE_ROI）。
            stats["price_marks"] = int(stats.get("price_marks") or 0) + sum(
                1 for mark in price_marks if not _mark_in_roi(mark, COIN_BALANCE_ROI)
            )
            stats["discount_marks"] = int(stats.get("discount_marks") or 0) + len(
                discount_marks
            )
            stats["sold_out_marks"] = int(stats.get("sold_out_marks") or 0) + len(
                sold_out_boxes
            )
        found = {}
        unmatched_chip_boxes = []
        for result, box in boxes:
            name = _canonical_item(getattr(result, "text", ""), choices, stats)
            if not name or not box or name in found:
                text = getattr(result, "text", "")
                if not name and looks_like_chip_box_name(text):
                    label = "".join(str(text or "").split())
                    if label not in unmatched_chip_boxes:
                        unmatched_chip_boxes.append(label)
                continue
            x, y, width, height = box
            center_x = x + width / 2
            center_y = y + height / 2
            price = _bind_mark(
                price_marks, center_x, center_y,
                PRICE_MATCH_DX, PRICE_MATCH_DY[0], PRICE_MATCH_DY[1],
            )
            discount_text = _bind_mark(
                discount_marks, center_x, center_y,
                DISCOUNT_MATCH_DX, DISCOUNT_MATCH_DY[0], DISCOUNT_MATCH_DY[1],
            )
            found[name] = {
                "name": name,
                "page": page,
                "x": center_x,
                "y": center_y,
                "world_x": center_x + world_x_offset,
                "sold_out": product_is_sold_out(box, sold_out_boxes),
                "price": price,
                "discount_text": discount_text,
                "discounted": discount_text is not None,
            }
        if unmatched_chip_boxes:
            # 2026-11-26（P-210）：货架在售的 R5 芯片箱（单价 120000）不在白名单时，旧实现
            # 静默丢弃，日志只能说「货架可读但都不是白名单商品」，看不出漏的正是 R5。
            # 这里只点名 + 计数 + 打一行日志，不改任何购买/失败判定（判定仍由
            # scan_is_blank / describe_scan 决定）。
            labels = list((stats or {}).get("unmatched_chip_boxes") or [])
            for label in unmatched_chip_boxes:
                if label not in labels:
                    labels.append(label)
            if stats is not None:
                stats["unmatched_chip_boxes"] = labels
                stats["unmatched_chip_box_marks"] = (
                    int(stats.get("unmatched_chip_box_marks") or 0)
                    + len(unmatched_chip_boxes)
                )
            log.warning(
                "限时贸易所货架（%s页）有 %d 件芯片箱没归一化到白名单，已跳过不买：%s",
                page, len(unmatched_chip_boxes), "、".join(unmatched_chip_boxes),
            )
        return spatial_order(list(found.values()))


class LimitedTradeChipRewardFlow(DailyChipRewardFlow):
    """Filter the one chip shown after a limited-store chip-box purchase."""

    reward_chip_point = CHIP_REWARD_POINT
    # The store reward card captured at 1280x720 places the lock centre near
    # reference y=241 while the first skill-name OCR begins near y=395.
    # Keep this adapter local: settlement and warehouse cards use other layouts.
    detail_lock_y_offset = 154
    detail_lock_y_min = 220
    detail_lock_y_max = 255
    # 2026-11-26（P-168 奖励详情识别失败）：限时贸易所的「获得物品 -> 详情」弹窗布局跟每日
    # 芯片奖励不同，只在本类内覆盖 ROI，不动 ChipFilterFlow / DailyChipRewardFlow 的共享常量
    # （每日奖励用同一套，改共享会回归 P-165/166）。
    # 实测帧（1280x720，参考坐标 = 1280 值 x1.5）：
    #   .tmp/verify-1126/cases/limited-ONE/20261126-012100/film/0017_012148.png（R5 精力芯片）
    #     标题「R5精力输入芯片」1280(582,146,135,27)；旧标题带 [850,120,360,100] 下沿只到
    #     1280 y=147，标题压在带外 ⇒ 旧 _is_detail_open 判 False，就是 01:21:51
    #     「限时贸易芯片奖励未能打开详情」的失败点。
    #     4 行技能名 1280 左上角 x≈533、y=266/316/366/416（行高 26、行距 50）；
    #     等级 1280 x=702-800、y=267/317/367/415。
    #   .tmp/verify-1126/cases/limited-ONE/20261126-012100/film/0012_012137.png（R4 特防存储芯片）
    #     标题 1280(584,123,134,22)；首行「特防」1280(534,239,43,27) —— 比 R5 首行高 27px，
    #     所以首行 ROI 做成联合带，同时覆盖两种布局。
    detail_title_roi = [850, 100, 360, 170]   # 1280 (567,67,240,113)：同时覆盖 y123-145 与 y146-173
    detail_name_rois = (
        [780, 352, 225, 92],  # 联合带：1280 y235-296，覆盖 R4 首行 239-266 与 R5 首行 266-292
        [780, 465, 225, 56],  # 1280 y310-347，覆盖 R5 第二行「攻击」316-342
        [780, 540, 225, 56],  # 1280 y360-397，「耐久」366-391
        [780, 615, 225, 56],  # 1280 y410-447，「防御」416-442
    )
    detail_level_rois = (
        [1030, 390, 270, 56],  # 1280 x687-867 / y260-297，覆盖「等级.2」702-800
        [1030, 465, 270, 56],
        [1030, 540, 270, 56],
        [1030, 615, 270, 56],
    )
    detail_names_roi = [780, 340, 270, 340]
    detail_levels_roi = [1020, 340, 200, 340]

    def _read_detail_first_skill(self, context, image):
        """首行技能名（R5 是主技能；R4 详情首行可能是「特防」这类主技能），ALL_SKILLS 判据。"""
        texts = self._ocr_results(
            context, image, "ChipSkillName", self.detail_name_rois[0], ALL_SKILLS
        )
        for text in texts:
            normalized = normalize_ocr(text)
            if not normalized:
                continue
            for skill in ALL_SKILLS:
                if skill in normalized:
                    return skill
        return None

    def _is_detail_open(self, context, image):
        """标题带 + 首行技能双判据：R5 的标题落在旧标题带下沿之外，单靠标题会漏判。"""
        try:
            title = normalize_ocr(self._page_text(context, image, self.detail_title_roi))
            if "芯片" not in title:
                return False
            return self._read_detail_first_skill(context, image) is not None
        except Exception:
            return False

    def _wait_until(self, context, predicate, timeout=4.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            image = self._shot(context)
            if predicate(context, image):
                return True
            self._sleep(context, 0.18)
        return False

    def _dismiss_reward(self, context):
        self._click(context, DETAIL_CLOSE_BLANK, "关闭限时贸易芯片详情")
        if not self._wait_until(
            context,
            lambda ctx, shot: not self._is_detail_open(ctx, shot)
            and self._is_reward_popup(ctx, shot),
            timeout=3.0,
        ):
            log.warning("第一次外围点击后未确认回到获得物品层，不会盲点第二次")
            return False
        self._sleep(context, 0.6)
        self._click(context, DETAIL_CLOSE_BLANK, "关闭限时贸易芯片获得页")
        self._sleep(context, 0.8)
        return self._wait_until(
            context,
            lambda ctx, shot: not self._is_reward_popup(ctx, shot)
            and not self._is_detail_open(ctx, shot),
            timeout=3.0,
        )

    def process(self, context, item_name):
        rarity = chip_box_rarity(item_name)
        if rarity not in CHIP_RARITIES:
            log.error("限时贸易芯片奖励缺少可用稀有度：%s", item_name)
            return None

        image = self._shot(context)
        if not self._is_reward_popup(context, image):
            log.warning("限时贸易芯片箱购买后未识别到获得物品页面：%s", item_name)
            return None

        self._click(context, self.reward_chip_point, "限时贸易芯片奖励卡片")
        self._sleep(context, 0.45)
        if not self._wait_until(context, self._is_detail_open, timeout=3.0):
            log.warning("限时贸易芯片奖励未能打开详情：%s", item_name)
            return None
        self._sleep(context, 1.0)

        summary = _new_summary()
        summary["attempted"] = 1
        record = {
            "source_item": item_name,
            "rarity": rarity,
            "changed": False,
        }

        if rarity == "R5":
            plan = load_filter_plan()
            detail = self._read_detail(context)
            if not detail:
                summary["failed"] = 1
                record["skipped_reason"] = "detail_ocr_unstable"
                log.warning(
                    "限时贸易R5芯片详情未能稳定读取，不会点击锁键；"
                    "将安全退出详情并继续任务"
                )
                if not self._dismiss_reward(context):
                    log.warning("限时贸易R5芯片读取失败后未能稳定返回贸易所")
                    return None
                return {"record": record, "summary": summary}
            toggle_point = detail.pop("_lock_toggle_point")
            decision = evaluate_chip(detail, plan)
            matches_plan = bool(decision["desired_locked"])
            main_level = int(detail["main_skill"]["level"])
            auto_locked_by_game = main_level == 3
            should_click = matches_plan and not auto_locked_by_game
            record.update({
                "detail": detail,
                "matches_plan": matches_plan,
                "auto_locked_by_game": auto_locked_by_game,
                "lock_toggle_point": {"x": toggle_point[0], "y": toggle_point[1]},
            })
            if should_click:
                self._click(context, toggle_point, "上锁符合方案的限时贸易R5芯片")
                record["changed"] = True
                self._sleep(context, 1.2)
                summary["locked"] = 1
            else:
                summary["unchanged"] = 1
        else:
            # R4：按用户要求完全不改变锁定状态，保留游戏原有状态。
            summary["unchanged"] = 1

        if not self._dismiss_reward(context):
            log.warning("限时贸易芯片详情处理完成，但未能稳定返回贸易所")
            return None
        return {"record": record, "summary": summary}


def _mark_in_roi(mark, roi):
    """(center_x, center_y, value) 是否落在 roi=[x, y, w, h] 里（参考坐标）。"""
    left, top, width, height = roi
    return left <= mark[0] <= left + width and top <= mark[1] <= top + height


def shelf_readable_marks(stats):
    """本次两页扫描读到多少条「货架可读」证据（价格条 / 折扣角标 / 售罄角标）。

    scan_items 按页累加进 stats。两页加起来是 0，才说明整块货架的文字层没读到；
    只要读到 1 条，就说明「页面是好的，只是没有白名单商品」（P-211）。
    """
    stats = stats or {}
    return sum(
        int(stats.get(key) or 0)
        for key in ("price_marks", "discount_marks", "sold_out_marks")
    )


def scan_is_blank(first_all, second_all, stats=None):
    """两页商品扫描是否「整块货架都读不到」（页面/识别异常）。

    2026-11-26（P-211）实机（.tmp/verify-1126/cases/limited-ONE/20261126-060616/
    film/0008_060647.png）：货架上 10 件商品、10 条价格角标全都读到了，只是没有一件
    属于当时 7 项芯片箱白名单。旧实现只看 first_all/second_all 是否为空，而
    scan_items 只返回白名单命中项 ⇒ 「有货但没有白名单商品」被当成「两页一个商品都
    没识别到」，留帧 + task_fail（0 花费的成功任务被判失败）。

    现在要求 **零白名单商品 且 零可读证据** 才算 blank：
    - 价格条/折扣角标/售罄角标读到任意一条 ⇒ 货架读得到，是「没有可买的」而不是异常；
    - 售罄角标也算证据：两页只剩售罄是正常无购（P-168 复核 B2 的兜底只针对
      「整屏一个字都读不到」，不是「没有白名单商品」）。

    stats 为 None 时（旧调用点）退化成只看两个清单，保持旧语义。
    """
    if first_all or second_all:
        return False
    return shelf_readable_marks(stats) == 0


def describe_scan(first_all, second_all, sold_out, selected_total, missing_rarity=0,
                  shelf_marks=0, unmatched_chip_boxes=0):
    """把一次两页扫描归因成一句可读结论（日志/面板/测试共用）。

    返回 dict：items（可用商品数）、priced（读到价格的件数）、unpriced（读不到价）、
    sold_out（售罄件数）、selected（本轮选中件数）、missing_rarity（读数不全：商品名被
    裁掉稀有度前缀而跳过的次数）、shelf_marks（读到的价格/折扣/售罄角标条数，即
    「货架可读」证据）、reason（一句中文原因）。

    2026-11-26（P-211）：items=0 有两种互斥情形，文案必须能分开 ——
    shelf_marks>0 是「货架有货但都不是白名单商品」（正常无购），
    shelf_marks==0 才是「整屏都没读到」（识别异常，走 task_fail）。

    2026-11-26（P-209）实机：货架上白名单件全部售罄时，旧实现把售罄件也算进 live、
    且两页重叠读到的同一件各算一次，于是日志报「识别到 2 件商品但价格全读不到」——
    真因是「唯一一件白名单商品已售罄」，把人往价格识别方向带偏（P-208 的成因记录
    就是被这句误导）。现在：售罄件不进可用清单，同名件按名字去重（同页多读/两页重叠）。
    """
    live = list(first_all or []) + list(second_all or [])
    available = {}
    for item in live:
        if item.get("sold_out"):
            continue
        name = str(item.get("name") or "")
        previous = available.get(name)
        if previous is None:
            available[name] = item
            continue
        # 同一件被两页读到（货架没拖动/两列重叠）：只要有一次读到价就按有价算。
        if not isinstance(previous.get("price"), int) and isinstance(item.get("price"), int):
            available[name] = item
    live = list(available.values())
    unpriced = [
        item for item in live
        if not isinstance(item.get("price"), int) or item["price"] <= 0
    ]
    priced = len(live) - len(unpriced)
    sold = len(list(dict.fromkeys(sold_out or [])))
    missing = int(missing_rarity or 0)
    # 2026-11-26（P-168 买错商品）：被裁掉稀有度前缀的商品名按「读数不全」跳过，
    # 只在原本就有商品时补一句，不破坏既有文案结构（旧测试断言的句子保持不变）。
    missing_tail = (
        "；读数不全 %d 件（商品名被裁、缺少稀有度前缀，已跳过以免买错）" % missing
        if missing else ""
    )
    shelf = int(shelf_marks or 0)
    unmatched = int(unmatched_chip_boxes or 0)
    if not live and sold:
        reason = "两页商品均已售罄（%d 件）" % sold
    elif not live and shelf:
        # P-211：货架读得到（价格/折扣/售罄角标），但一件白名单商品都没有 ⇒ 正常无购。
        reason = (
            "货架可读（读到 %d 个价格/折扣/售罄角标），但有货的商品都不是白名单商品，"
            "本轮不购买" % shelf
        )
    elif not live:
        reason = "两页都没有识别到可用商品"
    elif selected_total:
        reason = "已按当前购买策略选中 %d 件" % int(selected_total)
    elif selected_total == 0 and priced == 0 and live:
        reason = "识别到 %d 件商品但价格全读不到，不猜价格故不购买" % len(live)
    else:
        reason = (
            "识别到 %d 件商品（有价 %d 件 / 读不到价 %d 件 / 已售罄 %d 件），"
            "按当前购买策略未选中任何商品" % (len(live), priced, len(unpriced), sold)
        ) + missing_tail
    if unmatched:
        # P-210：货架上像芯片箱却没归一化的串（多为没勾选的稀有度/类型）要说出来，
        # 否则「都不是白名单商品」看不出漏的是什么。只补文案，不改任何判定。
        reason += (
            "；另有 %d 件芯片箱名没归一化到白名单（多为没勾选的稀有度/类型，已跳过不买）"
            % unmatched
        )
    return {
        "items": len(live),
        "priced": priced,
        "unpriced": len(unpriced),
        "sold_out": sold,
        "selected": int(selected_total or 0),
        "missing_rarity": missing,
        "shelf_marks": shelf,
        "unmatched_chip_boxes": unmatched,
        "reason": reason,
    }


def _shelf_record(engine, context, name, page):
    """用当前帧的真实货架 OCR 找同一件商品的记录（复用 engine.scan_items，不新造识别）。

    刚买完可能还压在「获得物品」弹窗上，读不到任何商品时等一拍再读一次；仍然读不到
    就返回 None，由 all_rebuy_step 判「放手」——绝不猜「应该还能买」。
    """
    choices = list(_SESSION.get("whitelist") or [])
    if not choices:
        return None
    image = engine.shot(context)
    items = engine.scan_items(context, image, choices, page)
    if not items:
        engine.sleep(context, 0.6)
        image = engine.shot(context)
        items = engine.scan_items(context, image, choices, page)
    record = next((item for item in items if item.get("name") == name), None)
    if record is None and items:
        frame = _save_frame(image, "all_rebuy_missing")
        log.warning(
            "购买所有本商品：重读货架（%d 件）没找到 %s，停止继续买该件；留帧=%s",
            len(items), name, frame or "无",
        )
    return record


def _repeat_purchase_after_balance(engine, context, balance_before, balance):
    """read_coin_balance 尾段：确认「购买所有本商品」这一件买到后，重读货架决定继续与否。

    只处理 ALL 类别：其它策略直接返回（不读货架、不改 _SESSION、不打日志），
    保证 ONE / FALLBACK / DISCOUNT 的输出与日志逐字不变。
    """
    name = str(_SESSION.pop("buy_attempt", "") or "")
    if not name or not is_repeat_purchase_item(name):
        return
    stage = _SESSION.get("stage")
    if stage not in {"first", "second"} or not _SESSION.get("coin_confirmed"):
        return
    record = _shelf_record(engine, context, name, stage)
    outcome = all_rebuy_step(
        record, balance_before, balance,
        (_SESSION.get("all_counts") or {}).get(name, 0),
        _SESSION.get("all_purchases") or 0,
        _SESSION.get("all_stalls") or 0,
    )
    apply_all_outcome(_SESSION, name, outcome)
    if outcome["confirmed"]:
        log.info(
            "购买所有本商品：第%d次 %s（余额 %s→%s）",
            outcome["bought"], name, balance_before, balance,
        )
    if outcome["rebuy"]:
        log.info(
            "购买所有本商品：%s 仍可买（%s），继续买同一件",
            name, outcome["reason"],
        )
        return
    log.warning("购买所有本商品：%s 停止继续购买（%s）", name, outcome["reason"])
    diag.notify(
        "限时贸易：%s 停止继续购买——%s" % (name, outcome["reason"]), "warn",
    )


class LimitedTradeSetupAction(CustomAction):
    @staticmethod
    def _read_popup_text(context, image, roi):
        """在购买确认弹窗的某块 ROI 里取一次字（整屏 OCR 节点 + ROI override）。

        ROI 直接按 1280x720 画布传给框架（不套 scale_roi）：pipeline_override 的 roi
        是画布坐标、由框架映射到实际截图分辨率（docs/resource_stats.md「坐标基准」）。
        """
        node = "LimitedTradeProductOCR"
        detail = context.run_recognition(node, image, pipeline_override={
            node: {
                "recognition": "OCR",
                "roi": list(roi),
                "expected": [],
            },
        })
        if not detail:
            return []
        return [
            str(getattr(item, "text", ""))
            for item in (getattr(detail, "all_results", None) or [])
        ]

    @staticmethod
    def _skip_purchase(name, reason):
        """把这一件标记成跳过：不扣钱、不进奖励处理，继续处理清单里的下一件。"""
        _SESSION.setdefault("skipped", []).append({
            "name": name,
            "reason": reason,
            "page": _SESSION.get("stage"),
        })
        skipped = _SESSION.setdefault("skipped_names", [])
        if name and name not in skipped:
            skipped.append(name)
        if _SESSION.get("all_target") == name:
            # 「购买所有本商品」的目标被跳过时必须放开，否则下一轮又选中同一件死循环。
            _SESSION["all_target"] = None
        # 从待购清单里彻底摘掉，否则「购买所有本商品」会反复选中同一件；
        # 摘完清单空了，下游的「无可购完成 / 完成」终态判据自然命中，任务正常收尾。
        for key in ("pending", "second_pending", "first_pending"):
            _SESSION[key] = [item for item in (_SESSION.get(key) or []) if item != name]
        _SESSION["current_item"] = None
        _SESSION["buy_attempt"] = None
        log.info(
            "限时贸易所跳过本次购买：%s（%s），继续处理清单里的下一件",
            name or "无", reason,
        )

    def _verify_purchase_confirm(self, context, engine):
        """点「购买」前核对弹窗里的商品全名/售价与本次计划项一致（P-168 防误花钱）。

        这是买错商品事件（两次共误花 228000 星币）的第二道闸：即使货架识别把 R5 认成
        R4，只要弹窗里的商品全名/售价与计划不符就点 X 取消、跳过这一件，任务继续。
        读不到就不猜：名字读不到 → 取消；名字对但售价读不到 → 取消。
        """
        name = str(_SESSION.get("current_item") or "")
        planned_price = (_SESSION.get("prices") or {}).get(name)
        popup_name = None
        popup_price = None
        popup_button = False
        for attempt in range(CONFIRM_READ_ATTEMPTS):
            image = engine.shot(context)
            texts = self._read_popup_text(context, image, CONFIRM_NAME_ROI)
            popup_name = "".join("".join(str(text).split()) for text in texts) or None
            popup_price = None
            for text in self._read_popup_text(context, image, CONFIRM_PRICE_ROI):
                value = parse_coin_balance(text)
                if value is not None:
                    popup_price = value
                    break
            popup_button = any(
                "".join(str(text).split()) == "购买"
                for text in self._read_popup_text(context, image, CONFIRM_BUY_BUTTON_ROI)
            )
            if popup_name or popup_button:
                break
            if attempt + 1 < CONFIRM_READ_ATTEMPTS:
                engine.sleep(context, CONFIRM_READ_INTERVAL)
        if not popup_name and not popup_button:
            # 弹窗还没出来：不在这里判死，交给 Buyit 自己的 8s 超时与恢复链路。
            log.warning(
                "限时贸易所购买确认弹窗未出现：%s（交给购买按钮自身的超时判定）",
                name or "无",
            )
            return True
        verdict = verify_purchase_confirm(name, planned_price, popup_name, popup_price)
        if verdict["ok"]:
            log.info(
                "限时贸易所购买确认弹窗核对通过：%s 售价=%s（%s）",
                name or "无", popup_price, verdict["reason"],
            )
            # P-214：这一件真花钱了，累计预期支出交给资源统计放行量级守卫。
            record_confirmed_spend(
                popup_price if isinstance(popup_price, int) else planned_price
            )
            return True
        log.error(
            "购买确认弹窗与计划商品不一致：计划 %s/%s，弹窗 %s/%s（%s），已取消本次购买",
            name or "无", planned_price,
            popup_name or "读不到", popup_price, verdict["reason"],
        )
        self._skip_purchase(name, verdict["reason"])
        engine.click(context, CONFIRM_CLOSE_POINT, "关闭不匹配的购买确认弹窗")
        engine.sleep(context, 0.5)
        return False

    def run(self, context, argv) -> bool:
        operation = "unknown"
        try:
            params = _param(getattr(argv, "custom_action_param", None))
            operation = str(params.get("operation", "setup"))
            engine = LimitedTradeEngine()
            if operation == "setup":
                settings = load_settings()
                whitelist = build_whitelist(settings)
                _log_rarity_scope(settings)
                _SESSION.clear()
                # P-214：上一轮登记的预期支出作废，新的一轮从 0 开始累计。
                set_expected_spend(STATS_TASK, 0)
                _SESSION.update({
                    "initialized": True,
                    "whitelist": whitelist,
                    "settings": settings,
                    "stage": "navigate" if whitelist else "done",
                    "first": [],
                    "second": [],
                    "first_pending": [],
                    "second_pending": [],
                    "pending": [],
                    "attempted": [],
                    "current_item": None,
                    "chip_rewards": [],
                    "sold_out": [],
                    "saw_sold_out": False,
                    "selected_total": 0,
                    "expected_spend": 0,
                    "ocr_misses": 0,
                    "coin_confirmed": False,
                    "prices": {},
                    "missing_rarity": 0,
                    "skipped": [],
                    "skipped_names": [],
                })
                log.info(
                    "限时贸易所购买白名单（%d项）：%s",
                    len(whitelist), "、".join(whitelist) if whitelist else "未选择任何商品",
                )
                return True

            if operation == "scan_pages":
                if not _SESSION.get("initialized"):
                    log.error("限时贸易所尚未完成初始化，拒绝按空白名单结束任务")
                    return False
                whitelist = list(_SESSION.get("whitelist") or [])
                if not whitelist:
                    _SESSION["stage"] = "done"
                    return True
                stats = {
                    "missing_rarity": 0,
                    "price_marks": 0,
                    "discount_marks": 0,
                    "sold_out_marks": 0,
                    "unmatched_chip_boxes": [],
                    "unmatched_chip_box_marks": 0,
                }
                first_image = engine.shot(context)
                first_all = engine.scan_items(context, first_image, whitelist, "first", 0, stats)
                engine.swipe(context, STORE_SWIPE_LEFT, "向左拖动补全右侧商品")
                engine.sleep(context, STORE_SWIPE_SETTLE_SECONDS)
                second_image = engine.shot(context)
                second_all = engine.scan_items(
                    context, second_image, whitelist, "second",
                    STORE_SWIPE_LEFT[0] - STORE_SWIPE_LEFT[2], stats,
                )
                if scan_is_blank(first_all, second_all, stats):
                    # P-168 复核 B2：两页「整块货架一个字都读不到」= 页面/识别异常，
                    # 留帧 + diag.fail + 置 locate_failed，由 pipeline 的
                    # 限时贸易_商品定位失败 走 task_fail；不许再「识别不到就当没有
                    # 可买的」静默成功。
                    # 2026-11-26（P-211）：判据从「零白名单商品」收窄成「零白名单商品
                    # 且零价格/折扣/售罄角标」—— 货架读得到、只是没有白名单商品时，
                    # 不是异常，走下面的「无可购完成」（0 花费、任务 success）。
                    frame = _save_frame(first_image, "trade_scan_blank")
                    _SESSION["locate_failed"] = True
                    _SESSION["selected_total"] = 0
                    _SESSION["stage"] = "done"
                    diag.fail(
                        False,
                        actual=(
                            "限时贸易所两页整屏 OCR 既没识别到商品，也没读到价格/折扣/"
                            "售罄角标（白名单 %d 项）" % len(whitelist)
                        ),
                        expect="两页至少读到 1 条价格/折扣/售罄角标，或 1 件白名单商品",
                        frame=str(frame) if frame else None,
                        step="限时贸易_扫描两页商品",
                    )
                    diag.notify(
                        "限时贸易：两页整屏都没读到货架（连价格角标都没有），"
                        "按识别异常处理（已留帧）",
                        "err",
                    )
                    log.error(
                        "限时贸易所两页整屏 OCR 既没读到商品也没读到价格/折扣/售罄角标"
                        "（货架文字层不可读），判页面/识别异常转失败出口"
                    )
                    return True
                sold_out = [
                    item["name"] for item in first_all + second_all
                    if item.get("sold_out")
                ]
                first = [item for item in first_all if not item.get("sold_out")]
                second = [item for item in second_all if not item.get("sold_out")]
                second_pending, first_pending = select_purchase_plan(
                    first, second, _SESSION.get("settings") or DEFAULT_SETTINGS,
                )
                # 计划价只认货架上确实读到的价格；读不到就留空，由购买确认闸按
                # 「计划价未知只核商品名」处理（不猜价格）。
                prices = {}
                for item in first_all + second_all:
                    price = item.get("price")
                    if isinstance(price, int) and price > 0:
                        prices[item["name"]] = price
                missing_rarity = int(stats.get("missing_rarity") or 0)
                unmatched_chip_boxes = list(stats.get("unmatched_chip_boxes") or [])
                _SESSION.update({
                    "first": [item["name"] for item in first],
                    "second": [item["name"] for item in second],
                    "first_pending": first_pending,
                    "second_pending": second_pending,
                    "pending": list(second_pending),
                    "stage": "second",
                    "sold_out": list(dict.fromkeys(sold_out)),
                    "saw_sold_out": engine.sold_out_marker_count > 0,
                    "selected_total": len(second_pending) + len(first_pending),
                    "ocr_misses": 0,
                    "locate_failed": False,
                    "prices": prices,
                    "missing_rarity": missing_rarity,
                    "unmatched_chip_boxes": unmatched_chip_boxes,
                })
                if missing_rarity:
                    log.warning(
                        "限时贸易所货架上 %d 处商品名读不到稀有度前缀（货架最左列常被裁），"
                        "已按读数不全跳过，不猜是哪件以免买错",
                        missing_rarity,
                    )
                if _SESSION["saw_sold_out"]:
                    log.info(
                        "识别到商店已售罄物品，确认本轮已执行过限时贸易所购买操作；"
                        "与白名单同名的售罄项=%s",
                        "、".join(_SESSION["sold_out"]) or "无",
                    )
                shelf_marks = shelf_readable_marks(stats)
                if _SESSION["selected_total"] == 0:
                    # 走到这里说明 scan_is_blank 为假：货架读得到（shelf_marks>0）
                    # 或至少有一件白名单商品。P-211 的「有货但都不是白名单商品」就落在
                    # 这里 —— 沿 pipeline 的 返回第一页 → 限时贸易所购买_无可购完成
                    # （no_items：stage=first/done、pending 空、selected_total=0、
                    # attempted 空）走正常收尾，0 花费、任务 success。
                    report = describe_scan(
                        first_all, second_all, sold_out, 0,
                        missing_rarity=missing_rarity, shelf_marks=shelf_marks,
                        unmatched_chip_boxes=len(unmatched_chip_boxes),
                    )
                    frame = _save_frame(first_image, "trade_no_candidates")
                    diag.notify(
                        "限时贸易：%s（已留帧）" % report["reason"], "warn"
                    )
                    log.info(
                        "限时贸易所未执行购买：%s；留帧=%s",
                        report["reason"], frame or "无",
                    )
                log.info(
                    "限时贸易所两页识别：第一页=%s；左拖后=%s；去重补充=%s",
                    "、".join(_SESSION["first"]) or "无",
                    "、".join(_SESSION["second"]) or "无",
                    "第二页=" + ("、".join(second_pending) or "无")
                    + "；第一页=" + ("、".join(first_pending) or "无"),
                )
                return True

            if operation == "read_coin_balance":
                # 2026-11-24（P-192）：失败归因要用「本次余额是否真的读到」，
                # 不能只看 _SESSION 里有没有历史余额。
                _SESSION["coin_confirmed"] = False
                balance_before = _SESSION.get("coin_balance")
                balance = engine.coin_balance(context)
                if balance is None:
                    return False
                _SESSION["coin_confirmed"] = True
                _SESSION["coin_balance"] = balance
                floor = int((_SESSION.get("settings") or {}).get("coin_floor") or 0)
                below_floor = balance < floor
                _SESSION["coin_below_floor"] = below_floor
                if below_floor:
                    _SESSION["stage"] = "done"
                    log.info(
                        "限时贸易所星币=%d，低于设置下限=%d；"
                        "不购买任何物品，任务正常结束",
                        balance, floor,
                    )
                else:
                    log.info(
                        "限时贸易所星币=%d，设置下限=%d；允许继续购买",
                        balance, floor,
                    )
                # P-168 ③：确认这一件买到后，用当前帧重读货架决定要不要继续买同一件
                _repeat_purchase_after_balance(engine, context, balance_before, balance)
                return True

            if operation == "return_first":
                engine.shot(context)
                engine.swipe(context, STORE_SWIPE_RIGHT, "向右拖动返回初始商品页")
                engine.sleep(context, STORE_SWIPE_SETTLE_SECONDS)
                _SESSION["stage"] = "first"
                _SESSION["pending"] = list(_SESSION.get("first_pending") or [])
                _SESSION["ocr_misses"] = 0
                return True

            if operation == "verify_purchase_confirm":
                # P-168 买错商品：点「购买」之前核对弹窗里的商品全名/售价。
                return self._verify_purchase_confirm(context, engine)

            if operation == "process_chip_reward":
                item_name = str(params.get("item") or _SESSION.get("current_item") or "")
                if not is_chip_box(item_name):
                    log.error("当前待处理商品不是芯片箱：%s", item_name or "无")
                    return False
                processed = LimitedTradeChipRewardFlow().process(context, item_name)
                if not processed:
                    return False
                _SESSION.setdefault("chip_rewards", []).append(processed["record"])
                _SESSION["current_item"] = None
                CHIP_REWARD_RESULT_FILE.parent.mkdir(parents=True, exist_ok=True)
                CHIP_REWARD_RESULT_FILE.write_text(
                    json.dumps(
                        {
                            "schema": 1,
                            "source": "limited_trade_chip_boxes",
                            "chips": _SESSION["chip_rewards"],
                        },
                        ensure_ascii=False,
                        indent=2,
                    ) + "\n",
                    encoding="utf-8",
                )
                log.info(
                    "限时贸易芯片箱奖励处理完成：%s（累计%d枚）",
                    item_name, len(_SESSION["chip_rewards"]),
                )
                return True

            log.error("未知限时贸易所操作：%s", operation)
            return False
        except ActionStopped:
            log.info("用户停止任务，限时贸易所操作立即停止")
            return False
        except Exception:
            log.exception("限时贸易所操作失败：%s", operation)
            return False


class LimitedTradeRecognition(CustomRecognition):
    def analyze(self, context, argv):
        expected = str(_param(argv.custom_recognition_param).get("expected", ""))
        stage = _SESSION.get("stage")
        pending = _SESSION.get("pending") or []
        skipped_names = set(_SESSION.get("skipped_names") or [])
        if skipped_names:
            # 确认闸取消过的商品不再反复尝试（否则「购买所有本商品」会一直选中同一件）。
            pending = [item for item in pending if item not in skipped_names]

        # 连续定位失败后的失败出口：pipeline 在购买分派最前面先问这一条，
        # 命中就 task_fail，绝不再把「找不到商品」当成「没东西可买」静默成功。
        if expected == "locate_failed":
            if _SESSION.get("locate_failed"):
                return _hit({
                    "pending": list(pending),
                    "attempted": list(_SESSION.get("attempted") or []),
                })
            return None

        if expected == "item" and stage in {"first", "second"} and pending:
            engine = LimitedTradeEngine()
            engine.viewport = image_size(argv.image)
            detail = engine.recognize(context, argv.image)
            target = _SESSION.get("all_target")
            restricted = bool(target) and target in pending
            name, box = _locate_pending(detail, [target] if restricted else pending)
            if name is None and restricted:
                # 目标这件这一帧没定位到：放开目标，用同一份 OCR 结果按待购顺序再找一次
                log.info(
                    "购买所有本商品：本帧没定位到目标 %s，放开目标按待购顺序继续",
                    target,
                )
                _SESSION["all_target"] = None
                name, box = _locate_pending(detail, pending)
            if name and box:
                repeat = is_repeat_purchase_item(name)
                if not repeat:
                    _SESSION["pending"] = [item for item in pending if item != name]
                _SESSION["attempted"].append(name)
                _SESSION["current_item"] = name
                _SESSION["buy_attempt"] = name
                _SESSION["ocr_misses"] = 0
                log.info("限时贸易所准备购买：%s（页面=%s）", name, stage)
                return _hit({"item": name, "page": stage}, box)
            _SESSION["ocr_misses"] = int(_SESSION.get("ocr_misses") or 0) + 1
            if detail and detail.hit:
                seen = [
                    "".join(str(getattr(item, "text", "")).split())
                    for item in (list(getattr(detail, "all_results", None) or []))
                ]
                log.info(
                    "限时贸易所第%d次未在当前页定位到待购商品：待购=%s；屏幕候选=%s",
                    _SESSION["ocr_misses"], "、".join(pending), "、".join(seen[:12]),
                )
            if _SESSION["ocr_misses"] >= ITEM_OCR_MISS_LIMIT:
                # 2026-11-24（P-168）：以前这里清空 pending 后返回 None，任务照常
                # 结束，等于把「定位失败」伪装成「没东西可买」。现在留帧 + diag.fail
                # + 置失败标记，由 pipeline 的 限时贸易_商品定位失败 走 task_fail。
                frame = _save_frame(argv.image, "item_locate_failed")
                _SESSION["locate_failed"] = True
                _SESSION["pending"] = []
                diag.fail(
                    False,
                    actual="连续%d次 OCR 定位不到待购商品：%s"
                           % (ITEM_OCR_MISS_LIMIT, "、".join(pending)),
                    expect="待购商品在货架上可被重新定位",
                    frame=str(frame) if frame else None,
                    step="限时贸易_商品定位",
                )
                diag.notify(
                    "限时贸易：连续%d次无法定位待购商品，任务失败（已留帧）"
                    % ITEM_OCR_MISS_LIMIT,
                    "err",
                )
                log.error(
                    "限时贸易所当前页连续%d次无法重新定位待购商品，转失败出口：%s",
                    ITEM_OCR_MISS_LIMIT, "、".join(pending),
                )
            return None

        if expected == "chip_reward":
            item_name = str(_SESSION.get("current_item") or "")
            if not is_chip_box(item_name):
                return None
            flow = LimitedTradeChipRewardFlow()
            flow._viewport = image_size(argv.image)
            if flow._is_reward_popup(context, argv.image):
                return _hit({"item": item_name, "rarity": chip_box_rarity(item_name)})
            return None

        if (
            expected == "coin_below_floor"
            and _SESSION.get("initialized")
            and _SESSION.get("coin_below_floor")
        ):
            return _hit({
                "balance": int(_SESSION.get("coin_balance") or 0),
                "floor": int((_SESSION.get("settings") or {}).get("coin_floor") or 0),
            })

        # 2026-11-04 付费闸 fail-closed：余额充足必须是阳性判据。
        # 旧的「余额判定 on_error → Buy_something」把「判不出来」和「余额充足」
        # 混成同一个出口，识别失败就会直接去买；拆出 coin_ok 后，判不出来走
        # task_fail，只有明确读到余额且不低于下限才允许购买。
        if (
            expected == "coin_ok"
            and _SESSION.get("initialized")
            and _SESSION.get("coin_confirmed")
            and _SESSION.get("coin_balance") is not None
            and not _SESSION.get("coin_below_floor")
        ):
            return _hit({
                "balance": int(_SESSION.get("coin_balance") or 0),
                "floor": int((_SESSION.get("settings") or {}).get("coin_floor") or 0),
            })

        # 2026-11-24（P-192）：余额未确认必须是「本次没读到余额」这条阳性判据，
        # 而不是「余额充足链路的子节点失败了」。后者以前会把购买链路失败
        # 误报成「余额既未确认低于下限也未确认充足」，并把买成功的任务判失败。
        if expected == "coin_unconfirmed":
            if (
                not _SESSION.get("initialized")
                or _SESSION.get("coin_balance") is None
                or not _SESSION.get("coin_confirmed")
            ):
                return _hit({
                    "balance": _SESSION.get("coin_balance"),
                    "confirmed": bool(_SESSION.get("coin_confirmed")),
                })
            return None

        # 2026-11-24（P-192 补）：余额充足之后若仍失败，先判「钱这一侧是不是真的没问题」。
        # 钱没问题 ⇒ 失败只能来自购买链路（定位不到 / 按钮没点通）；钱读不到 ⇒ 落回余额未确认。
        # 用阳性识别分流，不用 DirectHit 盲分流（§23 硬规则 1 / 反模式 B）。
        if (
            expected == "purchase_gate_ok"
            and _SESSION.get("initialized")
            and _SESSION.get("coin_confirmed")
            and _SESSION.get("coin_balance") is not None
            and not _SESSION.get("coin_below_floor")
        ):
            return _hit({
                "balance": int(_SESSION.get("coin_balance") or 0),
                "floor": int((_SESSION.get("settings") or {}).get("coin_floor") or 0),
            })

        if (
            expected == "no_items"
            and _SESSION.get("initialized")
            and stage in {"first", "done"}
            and not pending
            and int(_SESSION.get("selected_total") or 0) == 0
            and not _SESSION.get("attempted")
        ):
            return _hit({
                "saw_sold_out": bool(_SESSION.get("saw_sold_out")),
                "sold_out": list(_SESSION.get("sold_out") or []),
            })

        if expected == "return_first" and stage == "second" and not pending:
            return _hit({"stage": stage})
        if expected == "need_scan" and stage == "navigate":
            return _hit({"stage": stage})
        if (
            expected == "done"
            and _SESSION.get("initialized")
            and (stage == "done" or (stage == "first" and not pending))
        ):
            return _hit({"attempted": list(_SESSION.get("attempted") or [])})
        return None
