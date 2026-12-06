# -*- coding: utf-8 -*-
"""异星灰域商店的商品区解析工具。

2026-11-24 P-191 起，逐件商品的「可买 / 售罄 / 买不起」判定不再由 pipeline 的
每商品三节点承担，而是由 alien_shop_dispatch 一次 OCR 后在本地解析完成
（见 agent/alien_shop_dispatch.py）。这里只保留纯解析层：

1) _find_card —— 按「商品名 + 消耗代币」双重核对同一张卡，返回 (名字框, 剩余, 单价)。
   存在两个同名商品「数据协议」：一档单价 10、一档单价 30（2026-11-24 P-169 取证帧：
   同屏「剩余20 =10」与「剩余20 =30」），两档只能靠单价区分，所以调用方必须显式给
   档位；档位缺失由 price_of 返回 None，由调用方 fail-closed，绝不猜档位。
   MaaFW 的 OCR expected 是多选一、没有 AND/取反/组合器，纯 pipeline 表达不了
   「同一张卡上名字 AND 价格」，所以绑定写在 Python 里。
   注意：代币图标会被 OCR 读成前导 0（10 -> '010'），价格必须去前导零后比较。

2) _row_state —— 名字 + 价格绑到具体那一行后判「售罄 / 可买 / 状态不明」。

3) price_of —— 商品价目表 + 档位解析（余额闸只看单价，见下）。

2026-11-24 P-190（用户 m05556 拍板方案②）：余额闸只看【单价 <= 余额】，不再按
「剩余 x 单价」算总价（「剩余N」OCR 会多读一位，会把买得起误判成买不起）；
余量合计超不超余额由游戏弹窗兜底。
"""

import re
import time
import unicodedata
from pathlib import Path


# 1280 基准
# 商品区（两行名字行与价格行）。右边界 1250：旧值 970（右边界 1110）会把第 5 列整列
# 切在 ROI 外，整届货架都读不到（P-191 取证帧：第 5 列 x≈1175-1250 的家具币/数据协议全丢）。
DEFAULT_ROI = [140, 240, 1110, 360]
# 右上角代币数量。左边界必须够靠左：实测 1200 会把千位的 3 切掉，
# 3895 被读成 895 -> 会被误判成买不起而提前结束任务。
DEFAULT_TOKENS_ROI = [1130, 10, 170, 60]

# 「数据协议」两档同名，只能靠单价区分（2026-11-24 P-169 取证帧：同屏 剩余20 =10 与 剩余20 =30）。
# 分档商品必须由调用方显式给档位：缺档位 / 非 {10,30} 一律不命中（fail-closed）。
DATA_PROTOCOL = "数据协议"
TIERED_ITEMS = {DATA_PROTOCOL: (10, 30)}

MAX_COLUMN_OFFSET = 160    # 名字与价格的水平中心偏差上限（列间距约 240）
MIN_GAP, MAX_GAP = 0, 140  # 价格相对名字底边的垂直间距范围
REMAIN_GAP = (0, 90)       # 「剩余N」相对名字顶边的垂直间距范围（在名字上方）

# 商品价目表（1280 基准实机帧逐张核对）。分档商品「数据协议」不在表内：
# 它的单价只能由档位（10 / 30）给出，缺少档位一律 fail-closed。
PRICE_BY_ITEM = {
    "传说星尘券": 50,
    "构建蓝图": 150,
    "赤狼星源": 150,
    "破碎程式x50": 50,
    "稀有礼物箱": 16,
    "家具币x10": 10,
    "装饰券x5": 20,
    "总队长星源": 300,
    "罕见星尘券x20": 10,
    "高纯硅化剂": 75,
    "进化之息": 40,
}


def price_of(item, tier=None):
    """商品单价：分档商品用调用方给的档位，其余查固定价目表。

    查不到返回 None，调用方必须 fail-closed（绝不用默认价猜）。
    """
    if tier is not None:
        try:
            number = int(tier)
        except (TypeError, ValueError):
            return None
        tiers = TIERED_ITEMS.get(item)
        if tiers is None or number not in tiers:
            return None
        return number
    return PRICE_BY_ITEM.get(item)


LOG_FILE = Path(__file__).resolve().parent.parent / "logs" / "alien_shop.log"
_DEFERRED_BY_TASK = {}


def log(message):
    """MCC 调 agent 时 print 不进 MFA 日志，所以落文件。"""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message))
    except Exception:
        pass


def _text_of(item):
    return str(getattr(item, "text", "")).strip()


def _box_of(item):
    try:
        x, y, w, h = item.box
        return float(x), float(y), float(w), float(h)
    except (TypeError, ValueError):
        return None


def _digits(text):
    """取数字部分并去前导零：'010'->'10'（代币图标被读成前导 0）。"""
    d = re.sub(r"\D", "", text)
    return (d.lstrip("0") or "0") if d else ""


def _task_id(argv):
    return int(getattr(getattr(argv, "task_detail", None), "task_id", 0) or 0)


# 商品名归一化：OCR 常把「破碎程式x50」读成「破碎程式 ×50」「家具币ｘ10 」，
# 旧实现用原文子串匹配，名字对不上就直接判「不在可买区」（P-191：
# 买不起/售罄/购买三条支路全不命中 -> 反复走左右横滑耗掉 5 分钟）。
# 归一化只去掉排版差异（空白、全半角、乘号写法、大小写），不改变任何字符内容，
# 不会把两个不同商品名混成同一个。
_MUL_SIGNS = "×✕✖╳＊*"


def _norm_name(text):
    raw = unicodedata.normalize("NFKC", str(text or ""))
    raw = raw.replace("（", "(").replace("）", ")")
    for sign in _MUL_SIGNS:
        raw = raw.replace(sign, "x")
    raw = re.sub(r"\s+", "", raw)
    return raw.lower()


# OCR 把「售罄」的「罄」认成字形相近的「馨」（实机 2026-11-24 22:20 帧：
# 售罄卡读到「售馨」「已售馨」）⇒ 逐字面比「售罄」永远不命中，售罄卡被当成
# 「状态不明」，分派就会为了找它把左右都滑到底再空转收工。
_SOLDOUT_CHARS = ("罄", "馨")


def _is_soldout_text(text):
    t = str(text or "")
    if "售罄" in t:
        return True
    return "售" in t and any(ch in t for ch in _SOLDOUT_CHARS)


def _name_in(text, name):
    """OCR 文本里是否含该商品名（按归一化比较）。"""
    return bool(name) and _norm_name(name) in _norm_name(text)


def deferred_items(task_id):
    return set(_DEFERRED_BY_TASK.get(int(task_id or 0), set()))


def _defer_item(argv, item):
    _DEFERRED_BY_TASK.setdefault(_task_id(argv), set()).add(item)


def _image(context, argv):
    """自定义动作的 argv 不带画面，必须自己截；自定义识别的 argv 带 image 就直接用。

    P-191 之后逐件分派从「自定义识别」搬进了「自定义动作」，RunArg 没有 image 属性，
    沿用时会在实机里每轮抛 AttributeError（线上 2026-11-24 22:16 实测）。
    """
    image = getattr(argv, "image", None)
    if image is not None:
        return image
    return context.tasker.controller.post_screencap().wait().get()


def _ocr(context, argv, roi):
    reco = context.run_recognition(
        "AlienShopOCR",
        _image(context, argv),
        pipeline_override={
            "AlienShopOCR": {
                "recognition": "OCR",
                "roi": list(roi)[:4],
                "expected": [],
                "threshold": 0.2,
            }
        },
    )
    if not reco or not reco.hit:
        return []
    return list(getattr(reco, "all_results", None) or [])


def read_tokens(context, argv, roi=None):
    """读右上角代币数量，读不到返回 None。"""
    results = _ocr(context, argv, roi or DEFAULT_TOKENS_ROI)
    for r in results:
        value = _digits(_text_of(r))
        if value:
            log("代币读数=%s（原文 %r）" % (value, _text_of(r)))
            return int(value)
    log("代币读取失败（roi=%r，命中 %d 条）" % (roi or DEFAULT_TOKENS_ROI, len(results)))
    return None


def _find_card(results, name, price):
    """找「名字 + 单价」同卡的那一张，返回 (名字框, 剩余, 单价)；找不到返回 None。"""
    names = [r for r in results if _name_in(_text_of(r), name)]
    if not names:
        # 别静默返回：这条日志是判断「商品不在可买区」还是「OCR 没认出」的唯一依据
        log("  找 %s：OCR %d 条里没有这个名字（商品可能已售罄/已买，移出可买区）"
            % (name, len(results)))
        return None

    prices = []
    for r in results:
        d = _digits(_text_of(r))
        if d and d == price:
            prices.append(r)
    if not prices:
        log("  找 %s：有名字 %d 个，但没有去前导零后 == %s 的价格" % (name, len(names), price))
        return None

    for n in names:
        nb = _box_of(n)
        if nb is None:
            continue
        nx, ny, nw, nh = nb
        ncx = nx + nw / 2.0
        for p in prices:
            pb = _box_of(p)
            if pb is None:
                continue
            px, py, pw, ph = pb
            pcx = px + pw / 2.0
            if abs(pcx - ncx) > MAX_COLUMN_OFFSET:
                continue
            gap = py - (ny + nh)
            if not (MIN_GAP <= gap <= MAX_GAP):
                continue

            # 同一列、名字上方的「剩余N」
            remain = None
            for r in results:
                if "剩余" not in _text_of(r):
                    continue
                rb = _box_of(r)
                if rb is None:
                    continue
                rx, ry, rw, rh = rb
                if abs((rx + rw / 2.0) - ncx) > MAX_COLUMN_OFFSET:
                    continue
                up = ny - (ry + rh)
                if not (REMAIN_GAP[0] <= up <= REMAIN_GAP[1]):
                    continue
                d = _digits(_text_of(r))
                if d:
                    remain = int(d)
                    break
            return (nx, ny, nw, nh), remain, int(price)
    return None


def _row_state(results, name, price):
    """返回 (状态, 名字框)。状态：True=售罄 False=可买(有价格且无售罄) None=不在视野/状态不明。
    名字框用于让上层 Click 点到商品名字上（MAAFW 的 Click 默认用识别结果的框）。"""
    names = [r for r in results if _name_in(_text_of(r), name)]
    if not names:
        log("  [row_state] %s：OCR %d 条里没有这个名字（不在当前视野）" % (name, len(results)))
        return None, None

    def same_col_gap(box, ncx, ny, nh):
        px, py, pw, ph = box
        if abs((px + pw / 2.0) - ncx) > MAX_COLUMN_OFFSET:
            return None
        gap = py - (ny + nh)
        return gap if MIN_GAP <= gap <= MAX_GAP else None

    for n in names:
        nb = _box_of(n)
        if nb is None:
            continue
        nx, ny, nw, nh = nb
        ncx = nx + nw / 2.0

        # 价格位置出现「售罄」-> 售罄
        for r in results:
            if not _is_soldout_text(_text_of(r)):
                continue
            rb = _box_of(r)
            if rb is None:
                continue
            if same_col_gap(rb, ncx, ny, nh) is not None:
                log("  [row_state] %s：该行价格位置读到「售罄」-> 售罄" % name)
                return True, (nx, ny, nw, nh)

        # 价格位置有对应单价 -> 可买
        for r in results:
            dd = _digits(_text_of(r))
            if not dd or dd != price:
                continue
            rb = _box_of(r)
            if rb is None:
                continue
            if same_col_gap(rb, ncx, ny, nh) is not None:
                log("  [row_state] %s：该行读到单价 %s -> 可买" % (name, dd))
                return False, (nx, ny, nw, nh)

    log("  [row_state] %s：有名字但既无售罄也无单价，状态不明" % name)
    return None, None
