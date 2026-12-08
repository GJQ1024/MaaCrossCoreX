# -*- coding: utf-8 -*-
"""通用 UI 常量与纯函数（不依赖 maa，可被单测直接 import）。

所有遮罩/返回/滑动/确认/资源判据只在本文件存一份；`ui_mask.py` 只负责
Maa 适配（取帧、点击、复核、日志），任务侧一律引用 preset，不再各抄阈值。
坐标基准 1280x720。

来源见 spec `specs/overlay-doomsday-20261109/spec.md` §1A.1。
"""

from __future__ import annotations

import re

import numpy as np

from viewport import scale_roi

# 遮罩集中参数：kind=ocr 用 roi+expected 识别，kind=template 用模板匹配。
# target 为绝对点；target_offset 相对识别框左上角（网络不稳定用 OCR 框基准）。
MASK_SPECS = {
    "item_popup": {
        "kind": "ocr", "roi": [447, 117, 405, 117],
        "expected": ["获得物品", "合成成功"],
        "target": [640, 537],
        "verify_absent": ["获得物品", "合成成功"], "retries": 2, "delay": 1.0,
    },
    "battle_result": {
        "kind": "ocr", "roi": [0, 20, 760, 240],
        # 2026-11-11 实机：扫荡结算页艺术字标题 OCR 恒为「扫荡成坊」(0.8427)，
        # 同页「伤害统计」稳定 0.9917；只写「扫荡成功」永不命中，会漏关整页。
        "expected": ["战斗结束", "战斗胜利", "战斗失败", "战斗实败", "扫荡成功", "扫荡成坊", "伤害统计"],
        "target": [640, 400],
        "verify_absent": ["战斗结束", "战斗胜利", "战斗失败", "战斗实败", "扫荡成功", "扫荡成坊", "伤害统计"],
        "retries": 2, "delay": 1.2,
    },
    # 「确认退出？」= 系统级退出确认，多按一次返回就会弹（P-173 香川大典收尾即此坑）。
    # 1280x720 实帧 E:/MAA-screenshots/2026-11-24/通用UI/exit-confirm-164113.png 离线 OCR：
    # 标题「确认退出？」box(587,288,96,24) 0.952；「取消」(532,391,47,27)、「确定」(701,391,45,27) 均 1.000。
    # target 必须落在「取消」中心 (555,404)：右移 168px 的 (723,404) 是「确定」，点了直接退游戏。
    # 弹窗约 x435-845 / y247-470，会盖住底部导航与「出击」，所以在 MASK_ANY_ORDER 里排在纯遮挡类之前。
    "exit_confirm": {
        "kind": "ocr", "roi": [420, 240, 460, 240],
        "expected": ["确认退出", "退出游戏"],
        "target": [555, 404],
        "verify_absent": ["确认退出", "退出游戏"], "retries": 1, "delay": 1.0,
    },
    "chip_warehouse_full": {
        "kind": "ocr", "roi": [250, 160, 780, 400],
        "expected": ["芯片仓库已达上限"],
        "confirm": {"roi": [420, 390, 340, 120], "expected": ["确定"]},
        "verify_absent": ["芯片仓库已达上限"], "retries": 2, "delay": 1.0,
    },
    "announcement": {
        "kind": "template", "roi": [900, 55, 362, 200],
        "template": "StartUp/CloseAnnouncement.png", "retries": 1, "delay": 1.0,
    },
    "anniversary": {
        "kind": "template", "roi": [900, 55, 362, 200],
        "template": "StartUp/ZNGG.png", "retries": 1, "delay": 1.0,
    },
    # P-231（2026-11-28 00:30 角斗场首页 20s reco_timeout 现场）：星贸凭证 / DISCOUNT PACK 促销弹窗。
    # 双锚点 combo：标题 OCR「星贸凭证 / DISCOUNTPACK」+ 右上 X 模板（StartUp/ClosePromo.png）。
    # 为什么不能只用模板：ClosePromo 匹配的是「右上 X」这个通用元素，在「物品详情浮卡」帧同样
    # 0.986084 命中同一颗 X（.tmp/p231/evidence.md），单模板分不清弹窗与浮卡。
    # title roi 必须避开右上入口标签（干净首页「星贸凭证」box[1068,146,61,21] 0.999）与
    # 左下商店卡「星贸凭证」（box[320,550]）：取 x 430..870，两处都在界外；弹窗两行标题
    # （DISCOUNTPACK [531,137,269,34] / 星贸凭证 [530,174,180,46]）都在界内。
    # retries=0：关不掉就明确失败，禁止盲点第二次（错误帧已在 通用-遮罩_留帧 落地）。
    "promo_xingmao": {
        "kind": "combo",
        "anchor": {"roi": [430, 100, 440, 180], "expected": ["星贸凭证", "DISCOUNTPACK"],
                   "threshold": 0.9},
        "roi": [900, 55, 362, 200],
        "template": "StartUp/ClosePromo.png",
        "verify_absent": ["星贸凭证", "DISCOUNTPACK"],
        "verify_roi": [430, 100, 440, 180],
        "retries": 0, "delay": 1.0,
    },
    "promo": {
        "kind": "template", "roi": [900, 55, 362, 200],
        "template": "StartUp/ClosePromo.png", "retries": 1, "delay": 1.0,
    },
    "network_unstable": {
        "kind": "ocr", "roi": [480, 311, 312, 39],
        "expected": ["网络不稳定"],
        "target_offset": [166, 118],
        "verify_absent": ["网络不稳定"], "retries": 1, "delay": 1.5,
    },
    "login_lost": {
        "kind": "ocr", "roi": [300, 180, 680, 360],
        "expected": ["连接服务器失败", "即将返回登录界面"],
        "action": "wait_login",
    },
}

# 通用遮罩分流器（preset="any"）的识别范围与优先级。
# 断线/登录类不在此列：由 通用-断线恢复 单独处理，避免两条链路抢同一个遮罩。
MASK_ANY_ORDER = [
    # exit_confirm 排在 battle_result 之后、announcement/anniversary/promo 之前：
    # 它虽是模态弹窗（盖住底部导航与「出击」），但只盖中央、不吃右上 X，
    # 而战斗结算页必须先去（结算页上不会有退出确认），晚于它才轮到纯遮挡类公告/促销。
    # 调换到公告之后会让「主界面门禁」在弹窗上先点空右上角，多耗一轮。
    "item_popup", "chip_warehouse_full", "battle_result", "exit_confirm",
    # promo_xingmao 必须早于 announcement/anniversary/promo：实测失败帧上
    # CloseAnnouncement.png 也有 0.8933（同一颗 X 附近），公告模板会先于 promo 命中，
    # 新节点若排在后面就成死代码（P-231 取证 .tmp/p231/evidence.md）。
    "promo_xingmao",
    "announcement", "anniversary", "promo",
]

# 滑动「有没有真的推动画面」的判据（P-144）。阈值只在 ui_common 存一份，JSON 与各任务不抄数。
# 依据（2026-11-22 实机回灌 .tmp/p130-live/swipe-events.jsonl）：卡行真横移 270px → frame_diff=13.169；
# 起点落在卡行留白、手势被吞 → frame_diff=0.000。取 6.0：离「没动」有 6 个点余量，离实测真位移有
# 2.2 倍余量，且偏 fail-closed 一侧（半格虚动也判无效，宁可重试/明确失败，也不放行假成功）。
SWIPE_MOVE_THRESHOLD = 6.0
# 「连续两帧稳定即停」（scroll_top）的稳定判据；原先散在 ui_mask，P-144 起在此单一来源。
SWIPE_STABLE_THRESHOLD = 4.0

# 滑动集中参数：begin/end 为 1280x720 坐标，duration 毫秒。
# require_move=True 的预设：滑完必须在 diff_roi 内测到位移，否则判「滑动无效」（见 swipe_verdict）。
_SLOW_LEFT = {"begin": [1100, 430], "end": [200, 435], "duration": 900, "repeat": 1}
# P-234：与 _SLOW_LEFT 完全对称的反向拖动（手指向右拖 → 露出列表左侧内容），几何仍只存一处。
_SLOW_RIGHT = {"begin": [200, 435], "end": [1100, 430], "duration": 900, "repeat": 1}

SWIPE_PRESETS = {
    "slow_left": dict(_SLOW_LEFT),
    # P-144：「深塔计划_活动卡左滑1/2」专用。几何与 slow_left 同一份（坐标只存一处），额外要求位移证据。
    # 卡行带取样 [0,200,1280,400]：活动探索页卡面 y≈228-588、卡名带 y≈470-534，避开标题栏 0-180
    # （顶部倒计时/进度条会变，整帧判据会把它们算成位移）。
    "slow_left_verified": {
        **_SLOW_LEFT,
        "require_move": True,
        "diff_roi": [0, 200, 1280, 400],
    },
    # P-234：「阀限禁区_列表归位」专用。活动探索是水平轮播，卡可能被别的任务滚到左边，
    # 只朝一个方向滑永远回不去（现场 205710/210600 两帧证明 阀限禁区 卡在 香川大典 左侧）。
    # 所以先反向拖到列表最左端（连续两帧 diff < SWIPE_STABLE_THRESHOLD 即停，最多 5 次），
    # 再从最左端朝右扫。刻意不设 require_move：拖到左端后「再拖也拖不动」是预期结果，
    # 不是失败（判成 ineffective 会让归位永远 return False，比不动更糟）。
    "slow_right_rewind": {
        **_SLOW_RIGHT,
        "repeat": 5,
        "stop_on_stable": True,
    },
    "scroll_top": {
        "begin": [1100, 560], "end": [1100, 160], "duration": 700,
        "repeat": 8, "stop_on_stable": True,
    },
}


def swipe_verdict(spec, diff):
    """把一次滑动的画面差判成 (ok, label)；ok=False 表示「动作执行了但画面没动」。

    调用方拿到 ok=False 必须让它变成可判定的失败（动作 return False → pipeline 走 on_error），
    不许照旧 return True（P-144：起点落在留白/手势被吞时 frame_diff=0.000 却报 success）。

    label：
      moved        有可观位移（diff >= SWIPE_MOVE_THRESHOLD）
      stable       没位移，但本预设不要求位移（slow_left / scroll_top 等既有消费者）⇒ 只记录，不算失败
      ineffective  没位移，且本预设要求位移（require_move）⇒ 必须判失败
    """
    diff = float(diff)
    if diff >= SWIPE_MOVE_THRESHOLD:
        return True, "moved"
    if not spec.get("require_move"):
        return True, "stable"
    return False, "ineffective"

# 主界面守卫（ensure_main）：任务入口「进入前一次性确认 + 有界自救」的唯一参数来源。
# 判据：右下「补给站」OCR 与顶栏任一资源图标同帧命中（两者取与，避免子页残留顶栏被误判为主界面），
# 且同帧没有顶层遮罩（anchor/图标都在底栏与顶栏，模态弹窗只盖中央，单看它们无法排除
# 「主界面 + 付费/公告弹窗」；blocker_presets 复用通用遮罩判据，命中即判 not_main，
# 由恢复阶梯关闭后重判。2026-11-17 G4 帧 s10_promo_popup.png 即该假通过现场）。
# 恢复阶梯：待机点时钟 → 关遮罩 → 取消二次确认 → 点首页按钮 → 点左上返回箭头；
# 绝不盲按 BACK：主界面按 BACK 会退到 B 站游戏中心（见 BACK_TABLE 注释与 11-16 冷启动事故）。
HOME_GUARD = {
    "anchor": {"roi": [934, 582, 176, 127], "expected": ["补给站"], "ocr_threshold": 0.6},
    "resource_roi": [0, 0, 1280, 120],
    "resource_templates": ["HomeResourceAp.png", "HomeResourceCoin.png", "HomeResourceGem.png"],
    "resource_threshold": 0.6,
    "blocker_presets": list(MASK_ANY_ORDER),
    "standby": {
        "roi": [0, 540, 320, 140],
        "pattern": r"^[0-2]?\d\s*[:：.]\s*[0-5]\d",
        "threshold": 0.85,
    },
    "home_templates": ["StartUp/HomeButton.png", "StartUp/HomeButton1.png"],
    "home_roi": [180, 10, 100, 70],
    "back_template": "StartUp/BackButton.png",
    "back_roi": [0, 0, 200, 90],
    "template_threshold": 0.8,
    "max_rounds": 4,
    "step_wait": 1.5,
}

# 返回口径查表：anchor 是页面锚点，action 决定返回动作。
# personal_panel 只点空白，禁止 post_press_key（会退出游戏）。
# profile_page 是点头像打开的档案页：左上「<」可安全返回，BACK 键会退到 B 站游戏中心。
BACK_TABLE = [
    {"id": "personal_panel", "anchor": ["成就", "档案"], "action": "click_blank", "point": [333, 430]},
    {"id": "profile_page", "anchor": ["支援助战", "徽章展示"], "action": "click_back_template"},
    {"id": "dorm_exit", "anchor": ["是否退出宿舍"], "action": "click_text", "text": "确定"},
    {"id": "activity_page", "anchor": ["活动探索", "暴虐", "演算单元"], "action": "click_back_template"},
    {"id": "sub_panel", "anchor": [], "action": "keyevent_back"},
]

# 二次确认白名单：命中任一词时 generic 不代点取消（由各自专用流程处理）。
# 「确认退出」也进白名单：二次确认只点「取消」的通用路径一旦命中它就等于「取消退出」，
# 但退出确认必须走 通用-遮罩_退出确认（ui_mask_close preset=exit_confirm，点 (555,404) 取消），
# 两条链抢同一个弹窗会出现「白名单跳过 → 遮罩链再关」的重复点击。白名单=专用流程接管。
CONFIRM_WHITELIST = [
    "网络不稳定", "连接服务器失败", "即将返回登录界面",
    "是否退出宿舍", "是否撤退", "是否消耗1次战斗次数",
    "是否购买", "是否兑换", "是否使用", "战术重置", "宿舍赠送",
    "确认退出",
]

# 资源 OCR 区域：体力 / 活动券 / 末日战线次数 / 阀限禁区次数。
RESOURCE_ROIS = {
    "stamina": [1000, 20, 105, 55],
    "activity_tickets": [1180, 20, 70, 55],
    "doomsday_attempts": [1035, 585, 110, 40],
    "threshold_attempts": [960, 632, 140, 45],
}


# 「次数：3/3」这类小字在真机上会被 OCR 全并成一串：斜杠读成「1」，
# 2026-11-20 14:28 连续 34 次读到 "次数：313"（原文 3/3），旧实现只认 \d+/\d+
# 于是「次数还在」被当成「读不出」，56s 后页判据超时（P-127）。
# 这里在严格写法之后加一层**有约束的**降级：斜杠可能被读成 1/l/I，按非贪婪切分，
# 并要求 cur <= max、两段都无前导零、且都 <= COUNT_DEGRADE_MAX。分不清时仍返回 None。
COUNT_DEGRADE_MAX = 999
_COUNT_DEGRADE_SEP = "1lI"
# 只有在「次数/剩余/扫荡/体力/券」这类计数语境里才允许降级：裸数字串（战力、UID、
# 订单号）即使碰巧能切成 cur<=max，也不许当成次数，避免把 ID 读成 3/51。
_COUNT_CONTEXT = ("次数", "剩余", "扫荡", "体力", "券")


def parse_count(text) -> tuple[int, int] | None:
    r"""OCR 文本取 cur/max：先按 \d+/\d+ 严格解析，再按 P-127 的斜杠误读降级。

    text 可以是单个字符串，也可以是 OCR 文本列表（按空格拼接）。
    来源：spec §1A.1 / 末日战线次数解析。
    """
    if text is None:
        return None
    if not isinstance(text, str):
        text = " ".join(str(item) for item in text if item is not None)
    match = re.search(r"(\d+)\s*[/／]\s*(\d+)", text)
    if match:
        return int(match.group(1)), int(match.group(2))
    return split_misread_count(text)


def split_misread_count(text) -> tuple[int, int] | None:
    """斜杠被 OCR 读成「1/l/I」时的次数解析（P-127）：有约束，宁缺勿猜。

    例：真机把「次数：3/3」读成「次数：313」→ 非贪婪切分得 (3, 3)。
    约束（任一不满足即返回 None）：
      1. 左右两段都是纯数字、都不带前导零；
      2. cur <= max（否则是别的数字串，比如战力、ID）；
      3. 两段都 <= COUNT_DEGRADE_MAX（三位的量级，含体力 105/240；再大就更像 ID 或战力）；
      4. 文本里要有计数语境词（_COUNT_CONTEXT），否则裸数字串一律不猜；
      5. 两段位数差 <= 1（真值形如 3/3、105/240，斜杠只是被替换成一个字符）。
    """
    if not any(word in text for word in _COUNT_CONTEXT):
        return None
    for match in re.finditer(r"\d{1,3}[%s]\d{1,3}" % _COUNT_DEGRADE_SEP, text):
        token = match.group(0)
        for index, char in enumerate(token):
            if char not in _COUNT_DEGRADE_SEP or index == 0 or index == len(token) - 1:
                continue
            left, right = token[:index], token[index + 1:]
            if not (left.isdigit() and right.isdigit()):
                continue
            if left.startswith("0") or right.startswith("0"):
                continue
            if abs(len(left) - len(right)) > 1:
                continue
            cur, maximum = int(left), int(right)
            if cur < 0 or maximum <= 0 or cur > maximum:
                continue
            if cur > COUNT_DEGRADE_MAX or maximum > COUNT_DEGRADE_MAX:
                continue
            return cur, maximum
    return None


def parse_first_int(text) -> int | None:
    """OCR 文本取第一个连续数字；读不到返回 None。"""
    if text is None:
        return None
    if not isinstance(text, str):
        text = " ".join(str(item) for item in text if item is not None)
    match = re.search(r"\d+", text)
    return int(match.group(0)) if match else None


def ocr_texts(result) -> list[str]:
    """Maa 识别结果的全部文本：best_result + all_results，过滤 None。

    来源：my_action.VerifiedClickAction._ocr_texts / cost_guard 的同口径写法。
    """
    texts = []
    if not result:
        return texts
    candidates = [getattr(result, "best_result", None)]
    candidates.extend(getattr(result, "all_results", None) or [])
    for item in candidates:
        value = getattr(item, "text", None)
        if value is None:
            continue
        texts.append(str(value))
    return texts


def mean_brightness(image, roi=None) -> float:
    """平均亮度：roi 为空取整帧（对应 mainstory _mean_brightness），
    给了 roi 则取该区域三通道灰度均值（对应 _bright / _tab_state）。
    """
    gray = np.asarray(image, dtype=np.float32).mean(axis=2)
    if not roi:
        return float(gray.mean())
    x, y, w, h = [int(v) for v in roi]
    crop = gray[y:y + h, x:x + w]
    if crop.size == 0:
        return 0.0
    return float(crop.mean())


def frame_flatness(image) -> float:
    """16x9 采样网格的灰度标准差（原样搬迁 mainstory _frame_flat）。

    转场淡入淡出时整帧接近纯色，std 很小；扁平帧不能参与锚定比较。
    """
    gray = np.asarray(image, dtype=np.float32).mean(axis=2)
    height, width = gray.shape[:2]
    rows = np.linspace(0, height - 1, 9).astype(int)
    cols = np.linspace(0, width - 1, 16).astype(int)
    return float(gray[np.ix_(rows, cols)].std())


def frame_diff(a, b) -> float:
    """两帧 16x9 采样点的平均灰度差（原样搬迁 mainstory _frame_diff）。

    尺寸不一致视为无法比较，返回 999.0（与原实现一致）。
    """
    ga = np.asarray(a, dtype=np.float32).mean(axis=2)
    gb = np.asarray(b, dtype=np.float32).mean(axis=2)
    if ga.shape[:2] != gb.shape[:2]:
        return 999.0
    height, width = ga.shape[:2]
    rows = np.linspace(0, height - 1, 9).astype(int)
    cols = np.linspace(0, width - 1, 16).astype(int)
    return float(np.abs(ga[np.ix_(rows, cols)] - gb[np.ix_(rows, cols)]).mean())


def frame_diff_roi(a, b, roi=None) -> float:
    """在 roi=[x,y,w,h] 内比较两帧（P-144：位移判据只许看卡行带）。

    先裁切再走 frame_diff 的同一套 16x9 采样，所以 roi=None 时与 frame_diff 逐位一致
    （历史事件里的 diff 口径不变）；给了 roi 就只在带内采样，顶栏倒计时/进度条变化不再算位移。
    """
    if roi:
        x, y, w, h = [int(v) for v in roi]
        a = _crop(a, x, y, w, h)
        b = _crop(b, x, y, w, h)
        if a.size == 0 or b.size == 0:
            return 0.0
    return frame_diff(a, b)


def _crop(image, x, y, w, h):
    """按 roi 裁切，越界部分自动夹到帧内。"""
    array = np.asarray(image)
    height, width = array.shape[:2]
    x0 = max(0, min(int(x), width))
    y0 = max(0, min(int(y), height))
    x1 = max(x0, min(int(x + w), width))
    y1 = max(y0, min(int(y + h), height))
    return array[y0:y1, x0:x1]


def bright_mask(image, roi, threshold=160) -> float:
    """ROI 内亮像素比例：gray=三通道均值，亮像素 = gray >= threshold。

    与 chip_filter_flow._read_detail_lock_visual 的 gray >= 160 同口径
    （默认阈值 160，调用方不得下调）。
    """
    gray = np.asarray(image)[..., :3].astype(np.float32).mean(axis=2)
    x, y, w, h = [int(v) for v in roi]
    crop = gray[y:y + h, x:x + w]
    if crop.size == 0:
        return 0.0
    return float((crop >= float(threshold)).mean())


def _option_box(point) -> list[int]:
    """point=[x,y] 时按 chip_build_select._selected_at 的 70x26 采样框展开；
    已是 4 元组时按原 box 直接使用（兼容 _color_state 的原始调用口径）。
    """
    values = [int(v) for v in point]
    if len(values) >= 4:
        return values[:4]
    return [values[0] - 35, values[1] - 13, 70, 26]


def read_option_state(image, point) -> str | None:
    """读取选项文字颜色状态：gold（选中）/ gray（未选中）/ flash（按压白闪）。

    原样搬迁 chip_build_select._color_state，判据与阈值一字不改：
    Maa 截图是 BGR，选中≈[64,175,233]、未选中≈[141,138,138]、
    点按瞬间整块刷白≈[224,227,232]（必须等白闪消退再判定）。
    point 支持 [x,y]（默认 70x26 采样框）或 [x,y,w,h]。
    """
    try:
        arr = np.asarray(image)
    except Exception:
        return None
    if arr.ndim < 3:
        return None
    x, y, w, h = _option_box(point)
    crop = arr[max(0, y - 2):y + h + 2, max(0, x - 2):x + w + 2, :3].astype(np.int16)
    if crop.size == 0:
        return None
    lum = crop.mean(axis=2)
    mask = lum > 120
    if int(mask.sum()) < 8:
        return None
    mean = crop[mask].mean(axis=0)
    b, g, r = float(mean[0]), float(mean[1]), float(mean[2])
    if b > 200 and g > 200 and r > 200:
        return "flash"
    if r - b > 60 and r > 180:
        return "gold"
    if max(mean) - min(mean) < 25:
        return "gray"
    return None


def yellow_frame_selected(image, point) -> bool | None:
    """读取黄色选中框；原样搬迁 chip_filter_flow.quality_option_is_selected。

    逐像素判据与阈值一字不改：绿>100、边缘通道最大值>160、最小值<130，
    黄色像素占比 >= 0.04 即视为选中；与 RGB/BGR 通道顺序无关。
    """
    x, y, width, height = scale_roi(
        image, [point[0] - 64, point[1] - 58, 128, 118]
    )
    crop = np.asarray(image)[y:y + height, x:x + width]
    if crop.size == 0 or crop.ndim < 3 or crop.shape[2] < 3:
        return None
    channels = crop[..., :3].astype(np.int16)
    edge_a = channels[..., 0]
    green = channels[..., 1]
    edge_b = channels[..., 2]
    yellow = (
        (green > 100)
        & (np.maximum(edge_a, edge_b) > 160)
        & (np.minimum(edge_a, edge_b) < 130)
    )
    return float(yellow.mean()) >= 0.04
