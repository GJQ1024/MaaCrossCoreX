import json
import logging
import re
import time
import unicodedata

import numpy as np

from maa.custom_action import CustomAction
from maa.context import Context

import jdc_select_character as jdc
import diag


log = logging.getLogger("laa.jdc_route_push")


JDC_STAGE_SEARCH_ROI = [
    156,
    101,
    1074,
    443
]


JDC_ROUTE_TAG_TEXT_MAP = {
    "额外": "extra",
    "持续": "dot",
    "反击": "ret",
    "群体": "aoe"
}


JDC_DEFAULT_ROUTE = [
    "extra",
    "dot",
    "ret",
    "aoe"
]


JDC_PAIR_MAX_DX = 180
JDC_PAIR_MIN_DY = 0
JDC_PAIR_MAX_DY = 110


JDC_SWIPE_START = (
    1100,
    360
)

JDC_SWIPE_END = (
    430,
    360
)

JDC_SWIPE_DURATION = 600
JDC_SWIPE_DELAY = 0.8
JDC_MAX_SWIPE = 10


# 2026-11-09 02:15 实机帧（probe_6_round5_tap2s.png）：
# 点击未通关卡片后，右侧弹出关卡详情面板，红色「确定」按钮中心约 (1058,648)；
# 已通关卡片的右下角是青色 CLEAR 章，整张卡不可点击，点击后画面完全不变。
# 所以不能固定点「确定」——必须先确认卡片点击后真的弹出了详情面板。
JDC_CONFIRM_TEXT_ROI = [
    930,
    600,
    350,
    90
]

JDC_DETAIL_PANEL_ROI = [
    850,
    20,
    430,
    560
]

JDC_CONFIRM_FALLBACK_POINT = (
    1058,
    648
)

JDC_CONFIRM_ROI = [
    871,
    628,
    375,
    41
]

# 2026-11-11 23:24 实机帧（on_error/2026.11.11-23.24.02.796_模拟军演_角斗场_推关.png）：
# 关卡详情页底部「当前编队」+ 5 个空槽位显示 NONE，确定按钮置灰点不动。
# 推关若在对空队点确定，只会原地打转直到 20 分钟超时，必须先回编队入口。
JDC_TEAM_LABEL_ROI = [
    9,
    611,
    129,
    47
]

JDC_TEAM_SLOTS_ROI = [
    170,
    598,
    580,
    72
]


# ---- 进战取证（P-138）与无面板二次取证（P-139）----
# enter_stage 的结论必须能让 run() 区分「已入战 / 已通关 / 转编队 / 明确失败」，
# 不能再用 True/False 混着表达四件事。
ENTER_BATTLE = "battle"
ENTER_CLEARED = "cleared"
ENTER_REDIRECT = "redirect"
ENTER_BLOCKED = "blocked"

# 点确定后离开关卡列表的上限：列表消失是一次点击就能观测到的状态变化。
JDC_LEAVE_LIST_TIMEOUT = 8.0

# 战斗 HUD 出现上限：events.log 实测「点确定 → 结算页」约 44s，
# 给到 60s 覆盖加载较慢的一局。
JDC_BATTLE_START_TIMEOUT = 60.0

# 轮询间隔，以及详情面板的等待上限
# （原来是固定 sleep 1.2 后读一次，属于「用延时猜状态」）。
JDC_BATTLE_PROBE_INTERVAL = 0.4
JDC_PANEL_TIMEOUT = 6.0

# 战斗 HUD 阳性证据窗口：来源帧
# .tmp/jdc_verify/full-20261120-005155/shots/005345-0043.png，
# 左上「操作 5/40」「波次 1/1」两块 HUD 都落在这个窗口内。
JDC_BATTLE_HUD_ROI = [
    118,
    24,
    170,
    82
]

JDC_BATTLE_HUD_EXPECTED = [
    "操作",
    "波次"
]

# CLEAR 通关章识别：用 ColorMatch 判「本卡右下角是否有一圈青蓝像素」。
# 模板图 jdc/jdc_clear_stamp.png 是 P-139 取证过程的产物，保留作证据与未来回退，
# 当前节点不再引用它：live/归档帧实测它在真章上只有 0.395~0.981
# （54x54 裁片把卡面立绘圈进去，分数由立绘决定），与背景误检最高 0.874 分不开。
# 颜色判据（ColorMatch method=4 RGB，闭区间）：R∈[0,170] G∈[151,255] B∈[151,255]。
# count 来自 b/.tmp/p139-color/probe.py 的三类帧实测（58 个关卡列表页帧）：
#   带章卡窗口 1019~1589 px（min 1019），不带章卡窗口最大 468 px
#   （005309-0029 卡面青蓝高光），1019/468=2.18 ≥1.5；
#   710 距负最大值 1.52×、距真最小值 1.44×，偏向「绝不把没通关的卡判成已通关」。
# 阈值只在 pipeline 节点里写一份，agent 只覆写 roi（避免两处漂移）。
JDC_CLEAR_STAMP_NODE = "角斗场_通关章识别"

# 旧 TemplateMatch 方案的模板路径，仅作证据/回退留档（当前节点不再引用）。
JDC_CLEAR_STAMP_TEMPLATE = "jdc/jdc_clear_stamp.png"

# 章 ROI 相对「被点卡片标签中心」的偏移：章体 bbox 实测落在点击点
# +160..+166 / +3..+7、尺寸 51~57；窗口 100x100 罩住整章，
# 又够不到邻卡（横向间距 370、纵向 153）。
JDC_CLEAR_STAMP_WINDOW = [
    150,
    -8,
    100,
    100
]

# ---- P-228：章窗口的位置闸（判据/阈值/窗口偏移一个都不动，只拒绝「量不准」的位置）----
#
# 实机 .tmp/verify-1126/cases/arena/20261126-214451（21:55:13）就是这样误推的：
# 回合7 那张卡点击 x=1047，窗口 1197×100 被列表右界 (x=1230) 裁成 33x100 的
# 纯灰背景条，灰像素 (165,170,165) 落在 CLEAR 判据 R∈[0,170] G∈[151,255]
# B∈[151,255] 里，748 ≥ 710 ⇒ 没通关的回合7 被写成 last_round=7，之后滑满
# 10 次也挑不出候选（地图上真正的下一回合被自己过滤掉了）。
# 量测（同目录 film/0227_215512.png、0234_215531.png，100x100 滑窗、y=162/314/467）：
#   - 真章（0217 回合5 群体 / 回合6 群体）1267 / 992 px，裁图上能看见青色圆环；
#   - 没通关的回合7 三张卡 223 / 309 / 111 px；
#   - 右侧「>>」箭头 + 暗角带 x≈1130..1230：整窗 752~1232 px（0227 达 1232），
#     这段是 UI 渐变，和青色章在线性判据下分不开，只能靠位置排除。
# 两条闸都 fail-closed：量不到章就交给「点开看有没有详情面板」的取证路径
# （点已通关卡 → 无面板 → 同回合三张都试过 → advance_cleared_round），
# 慢一点但不会把没通关的关写成已通关。
JDC_CLEAR_STAMP_SAFE_RIGHT = 1130


# ---- P-226：通关章判决只认稳定帧 ----
# 2026-11-26 20:58 真机：回合6 打赢回地图后，取样帧落在入场/滚动动画里，
# 同一秒的静态帧上回合7 三个章窗口只有 213/222/101 像素（阈值 710），
# 单帧判决却把 last_round 6 -> 7，之后滑 10 次无候选。
# 阈值 / 窗口 / 颜色区间一个都不动，只改「拿哪一帧去判」。
JDC_STABLE_MAX_DIFF_RATIO = 0.002
JDC_STABLE_ATTEMPTS = 3
JDC_STABLE_INTERVAL = 0.25
JDC_STABLE_DIFF_TOLERANCE = 8
JDC_STABLE_SAMPLE_TARGET = 12000
JDC_STABLE_STAMP_CONFIRM_DELAY = 0.3


# ---- P-225：UI 进度自愈 / 灰卡不再判死 / 死循环护栏 ----
#
# 入口页（角斗场主页，进地图之前那页）的「X进行中，当前第N回合」。
# 依据 .tmp/p225/progress-signals.md §1.1：.tmp/verify-223/frames/f0016~f0018
# 三帧 3/3 全中，1280基准 bbox (616,468,308,31)；地图页同一 ROI 读到的是
# 「回合2/回合3/持续」，不含「当前第」，所以用 expected 就能区分两页。
JDC_PROGRESS_ROUND_ROI = [
    560,
    440,
    720,
    90
]

JDC_PROGRESS_ROUND_EXPECTED = [
    "当前第"
]

# pipeline 节点名（agent 只手写覆写 roi，识别参数仍只有一份在 pipeline 里）。
JDC_PROGRESS_ROUND_NODE = "角斗场_读进度"

# 「当前第6回合」→ 6；允许中间有空格、全角数字（NFKC 归一化后再匹配）。
JDC_PROGRESS_ROUND_PATTERN = r"当前第\s*([0-9]+)\s*回合"

# 随机模式每回合 3 条路线（docs/导航图.md:895-910：每列 3 条）。
# 一回合「三张都试过」才允许按已通关推进 last_round，少一张都算证据不足。
JDC_ROUND_ROUTE_COUNT = 3

# 连续多少次「推关没进战」就认定死循环，改道去失败节点收尾。
JDC_PUSH_MAX_NO_BATTLE = 3

# 死循环中止节点：DirectHit + task_fail(reason) + 收尾回主页。
JDC_ABORT_NODE = "角斗场_推关死循环中止"

# ---- P-228：推关穷尽时的第二证据源（地图页星数）----
#
# 实机案例 .tmp/verify-1126/cases/arena/20261126-214451：任务从「选角」页起跑、
# last_round 起点 0，于是先重打了已通关的回合1-6；21:55:13 通关章误命中把
# last_round 写成 7（真章像素量测见上，回合7 其实没通关）⇒ 回合7 的卡被
# choose_stages 永久过滤 ⇒ 21:55:34 / 21:56:52 / 21:58:06 三次「连续滑动 10 次
# 仍找不到可推的关卡」⇒ 3 连 streak 走 角斗场_推关死循环中止，803s FAIL。
#
# 病灶是「追踪进度被证据推到超过真实进度」，所以第二证据源必须能**把进度拉回来**，
# 而不是宣布成功：
#   1. 不点任何东西，只读地图右下「累计获得 星数/27」（角斗场_推关 param 里
#      star_roi=[1080,610,180,70]，P-225 §1.2 地图页 4/4 命中，agent 侧一直没用）；
#   2. 27 = 9 回合 × 3 星（P-225 §1.3，与同帧入口页「当前第6回合」互证），
#      已完成回合 = 星数 // 3；连续两次读数一致才算数；
#   3. 已完成回合 < last_round ⇒ PUSH_EXHAUST_CORRECT：把 last_round 回退到真实
#      进度，清滑动计数继续推真正的下一回合（不是收工）；
#   4. 否则 PUSH_EXHAUST_PENDING ⇒ 维持原 task_fail（地图上还有回合没打）；
#   5. 读不到 / 两次读数不一致 / 总数不是 27 ⇒ PUSH_EXHAUST_UNKNOWN ⇒ 维持
#      原 task_fail，绝不默认成功。
# 早期版本是「回入口页读『当前第N回合』，N-1 <= last_round 就按成功收尾」，已废弃：
# 从入口页接着推关必须重新入场（随机模式→入场确认→费用闸→使用体力入场），
# 读完无法继续，只能判死；且「按成功收尾」会把误推的进度洗成假成功。
JDC_STAR_ROI = [
    1080,
    610,
    180,
    70
]

# 「累计获得」这行文字的 OCR 锚点（pipeline 里没有同名节点，agent 用
# pipeline_override 塞 recognition=OCR；与 角斗场_地图OCR 等既有写法一致）。
JDC_STAR_NODE = "角斗场_读星数"
JDC_STAR_EXPECTED = [
    "累计获得"
]

# 9 回合 × 每回合 3 星 = 27（P-225 .tmp/p225/progress-signals.md §1.3）。
JDC_STAR_TOTAL = 27
JDC_STAR_PER_ROUND = 3

# 「累计获得 18/27」→ 18、27（NFKC 之后全角斜杠也已归一）。
JDC_STAR_PATTERN = r"([0-9]{1,3})\s*[/／]\s*([0-9]{1,3})"

# 一次推关里最多接受几次「星数把 last_round 拉回来」。
# 拉回后本轮不再用通关章抬进度（见 run() 的 stamp_seed_enabled），
# 所以正常只需要 1 次；给 2 次是留给「拉回后真的又打赢一关」的情形，
# 超过就说明有别的循环，交 task_fail。
JDC_PUSH_EXHAUST_MAX_CORRECT = 2

# 交叉校核结论
PUSH_EXHAUST_CORRECT = "correct"
PUSH_EXHAUST_PENDING = "pending"
PUSH_EXHAUST_UNKNOWN = "unknown"


# 推关节点的默认出边：战斗结束先判胜负与奖励，再回到选关。
# 2026-11-20 实机：编队为空/角色为空的分支把出边覆盖成 [编队入口] 后没有复原，
# 补完人入战后 pipeline 在「战斗胜利」结算页只找「当前编队」，
# 00:14:49–00:27:14 空转 12 分钟才被游戏自身退回关卡页。
JDC_ROUTE_DEFAULT_NEXT = [
    "模拟军演_角斗场_全部领取",
    "模拟军演_角斗场_战斗失败",
    "模拟军演_角斗场_战斗胜利_等待"
]


def _dump_jdc_frame(
    context,
    name
):
    """取证：把当前整屏存到 debug/，失败不影响主流程。"""
    try:
        import os

        import numpy as np
        from PIL import Image
        from pathlib import Path

        image = screencap(context)
        directory = Path(__file__).resolve().parent.parent / "debug"
        os.makedirs(directory, exist_ok=True)
        path = directory / name

        # 同一轮里可能多次取证同一个名字（逐张试卡尤其明显），
        # 加序号而不是覆盖，避免后一次把前一次的证据吃掉。
        if path.exists():
            stem, suffix = path.stem, path.suffix
            index = 2

            while (
                directory
                / f"{stem}_{index}{suffix}"
            ).exists():
                index += 1

            path = directory / f"{stem}_{index}{suffix}"

        Image.fromarray(np.asarray(image)[:, :, ::-1]).save(path)
        log.info(f"[角斗场] 已保存取证帧 {path}")
        return str(path)
    except Exception as exc:  # noqa: BLE001 取证失败不阻断任务
        log.warning(f"[角斗场] 保存取证帧 {name} 失败：{exc}")
        return None


def _ocr_texts(
    context,
    image,
    node_name,
    expected,
    roi
):
    detail = context.run_recognition(
        node_name,
        image,
        pipeline_override={
            node_name: {
                "recognition": "OCR",
                "expected": expected,
                "roi": roi
            }
        }
    )

    results = []

    collect_ocr_results(
        detail,
        results,
        set()
    )

    return [
        normalize_text(
            item["text"]
        )
        for item in results
    ]


def on_team_page(
    context,
    image
):
    """当前页是否是编队页（底部有「当前编队」标签）。"""
    return any(
        "当前编队" in text
        for text in _ocr_texts(
            context,
            image,
            "角斗场_编队标签OCR",
            "当前编队",
            JDC_TEAM_LABEL_ROI
        )
    )


def count_empty_team_slots(
    context,
    image,
    roi
):
    """数底部编队区里显示 NONE 的空槽位数。"""
    return sum(
        1
        for text in _ocr_texts(
            context,
            image,
            "角斗场_编队槽位OCR",
            "NONE",
            roi
        )
        if "NONE" in text.upper()
    )


def screencap(
    context
):
    return (
        context
        .tasker
        .controller
        .post_screencap()
        .wait()
        .get()
    )


def frame_diff_ratio(
    a,
    b
):
    """两张同分辨率画面的差异比例（0..1），网格采样，不逐像素全图。

    P-226：1280x720 有 92 万像素，逐点比较在 agent 线程里太贵；
    采样约 1.2 万点足够区分「静止的地图页」与「入场/滚动动画」。
    形状不一致或取不到像素时按 1.0（最不稳定）处理。
    """
    try:
        left = np.asarray(
            a
        )

        right = np.asarray(
            b
        )
    except Exception:
        return 1.0

    if (
        left.shape != right.shape
        or
        left.ndim < 2
        or
        left.size == 0
    ):
        return 1.0

    height, width = left.shape[0], left.shape[1]

    step = max(
        1,
        int(
            (
                height * width
                /
                float(
                    JDC_STABLE_SAMPLE_TARGET
                )
            )
            **
            0.5
        )
    )

    sample_a = left[::step, ::step]
    sample_b = right[::step, ::step]

    try:
        diff = np.abs(
            sample_a.astype(
                np.int16
            )
            -
            sample_b.astype(
                np.int16
            )
        )
    except (
        TypeError,
        ValueError
    ):
        return 1.0

    if diff.ndim == 3:
        diff = diff.max(
            axis=2
        )

    return float(
        (
            diff > JDC_STABLE_DIFF_TOLERANCE
        ).mean()
    )


def wait_stable_frame(
    context,
    attempts=JDC_STABLE_ATTEMPTS,
    interval=JDC_STABLE_INTERVAL,
    max_diff_ratio=JDC_STABLE_MAX_DIFF_RATIO
):
    """连拍两帧比较：稳定则返回 (image, ratio)，做不到稳定返回 None。

    任何异常都不外抛（稳定帧是增强证据，不是任务生命线）。
    """
    try:
        attempts = max(
            1,
            int(
                attempts
            )
        )

        interval = max(
            0.0,
            float(
                interval
            )
        )

        threshold = float(
            max_diff_ratio
        )
    except (
        TypeError,
        ValueError
    ):
        return None

    previous = None

    for index in range(attempts):

        try:
            image = screencap(
                context
            )
        except Exception as exc:
            log.warning(
                "[角斗场] 稳定帧采样失败："
                +
                repr(exc)
            )

            return None

        if previous is not None:
            ratio = frame_diff_ratio(
                previous,
                image
            )

            if ratio <= threshold:
                return image, ratio

        previous = image

        if index < attempts - 1:
            time.sleep(
                interval
            )

    return None


def normalize_text(
    text
):
    if not text:
        return ""

    return (
        str(text)
        .replace(
            " ",
            ""
        )
        .replace(
            "\n",
            ""
        )
        .replace(
            "\r",
            ""
        )
        .strip()
    )


def rect_to_list(
    rect
):
    if rect is None:
        return None

    if isinstance(
        rect,
        (list, tuple)
    ):
        if len(rect) >= 4:
            return [
                int(rect[0]),
                int(rect[1]),
                int(rect[2]),
                int(rect[3])
            ]

    if isinstance(
        rect,
        dict
    ):
        try:
            return [
                int(
                    rect.get(
                        "x",
                        rect.get(
                            "left"
                        )
                    )
                ),
                int(
                    rect.get(
                        "y",
                        rect.get(
                            "top"
                        )
                    )
                ),
                int(
                    rect.get(
                        "w",
                        rect.get(
                            "width"
                        )
                    )
                ),
                int(
                    rect.get(
                        "h",
                        rect.get(
                            "height"
                        )
                    )
                )
            ]
        except Exception:
            return None

    for attrs in [
        (
            "x",
            "y",
            "w",
            "h"
        ),
        (
            "x",
            "y",
            "width",
            "height"
        )
    ]:
        try:
            return [
                int(
                    getattr(
                        rect,
                        name
                    )
                )
                for name in attrs
            ]
        except Exception:
            pass

    return None


def rect_center(
    rect
):
    rect = rect_to_list(
        rect
    )

    if rect is None:
        return None

    x, y, w, h = rect

    return (
        int(
            x + w / 2
        ),
        int(
            y + h / 2
        )
    )


def get_text(
    obj
):
    if isinstance(
        obj,
        dict
    ):
        return (
            obj.get(
                "text"
            )
            or
            obj.get(
                "content"
            )
        )

    for attr in [
        "text",
        "content"
    ]:
        try:
            value = getattr(
                obj,
                attr
            )

            if value:
                return value

        except Exception:
            pass

    return None


def get_box(
    obj
):
    if isinstance(
        obj,
        dict
    ):
        for key in [
            "box",
            "rect",
            "roi"
        ]:
            if key in obj:
                box = rect_to_list(
                    obj[
                        key
                    ]
                )

                if box:
                    return box

    for attr in [
        "box",
        "rect",
        "roi"
    ]:
        try:
            box = rect_to_list(
                getattr(
                    obj,
                    attr
                )
            )

            if box:
                return box

        except Exception:
            pass

    return None


def collect_ocr_results(
    obj,
    output,
    visited
):
    if obj is None:
        return

    obj_id = id(
        obj
    )

    if obj_id in visited:
        return

    visited.add(
        obj_id
    )

    text = get_text(
        obj
    )

    box = get_box(
        obj
    )

    if (
        text
        and
        box
    ):
        output.append(
            {
                "text": str(
                    text
                ).strip(),
                "box": box
            }
        )

    if isinstance(
        obj,
        dict
    ):
        for value in obj.values():
            collect_ocr_results(
                value,
                output,
                visited
            )

        return

    if isinstance(
        obj,
        (list, tuple)
    ):
        for value in obj:
            collect_ocr_results(
                value,
                output,
                visited
            )

        return

    for attr in [
        "best_result",
        "raw_detail",
        "detail",
        "details",
        "result",
        "results",
        "all",
        "filtered",
        "children",
        "items"
    ]:
        try:
            value = getattr(
                obj,
                attr
            )
        except Exception:
            continue

        collect_ocr_results(
            value,
            output,
            visited
        )


def run_map_ocr(
    context,
    image,
    roi
):
    detail = context.run_recognition(
        "角斗场_地图OCR",
        image,
        pipeline_override={
            "角斗场_地图OCR": {
                "recognition": "OCR",
                "expected": ".+",
                "roi": roi
            }
        }
    )

    raw_results = []

    collect_ocr_results(
        detail,
        raw_results,
        set()
    )

    roi_x, roi_y, roi_w, roi_h = roi

    results = []
    seen = set()

    for item in raw_results:
        text = normalize_text(
            item[
                "text"
            ]
        )

        box = rect_to_list(
            item[
                "box"
            ]
        )

        if (
            not text
            or
            not box
        ):
            continue

        x, y, w, h = box

        # MaaFramework OCR 返回的 box 已经是全屏绝对坐标。
        # 搜索 ROI 仅用于限制识别范围，不能再次叠加 roi_x / roi_y。

        key = (
            text,
            x,
            y,
            w,
            h
        )

        if key in seen:
            continue

        seen.add(
            key
        )

        results.append(
            {
                "text": text,
                "box": [
                    x,
                    y,
                    w,
                    h
                ]
            }
        )

    return results


def find_confirm_button(
    context,
    image,
    fallback_point
):
    detail = context.run_recognition(
        "角斗场_确认按钮OCR",
        image,
        pipeline_override={
            "角斗场_确认按钮OCR": {
                "recognition": "OCR",
                "expected": "确定",
                "roi": JDC_CONFIRM_TEXT_ROI
            }
        }
    )

    results = []

    collect_ocr_results(
        detail,
        results,
        set()
    )

    for item in results:
        text = normalize_text(
            item[
                "text"
            ]
        )

        box = rect_to_list(
            item[
                "box"
            ]
        )

        if (
            "确定" in text
            and
            box
        ):
            return rect_center(
                box
            )

    # 红底白字的「确定」在个别帧可能读不出，退一步用面板标题判存在性，
    # 面板确实存在时用实机测得的固定点。
    detail = context.run_recognition(
        "角斗场_关卡详情OCR",
        image,
        pipeline_override={
            "角斗场_关卡详情OCR": {
                "recognition": "OCR",
                "expected": [
                    "关卡目标",
                    "掉落物品"
                ],
                "roi": JDC_DETAIL_PANEL_ROI
            }
        }
    )

    results = []

    collect_ocr_results(
        detail,
        results,
        set()
    )

    for item in results:
        text = normalize_text(
            item[
                "text"
            ]
        )

        box = rect_to_list(
            item[
                "box"
            ]
        )

        if (
            box
            and
            (
                "关卡目标" in text
                or
                "掉落物品" in text
            )
        ):
            return fallback_point

    return None


def parse_round(
    text
):
    text = normalize_text(
        text
    )

    for pattern in [
        r"回合(\d+)",
        r"合(\d+)"
    ]:
        match = re.search(
            pattern,
            text
        )

        if match:
            try:
                return int(
                    match.group(
                        1
                    )
                )
            except Exception:
                pass

    return None


def parse_tag(
    text
):
    text = normalize_text(
        text
    )

    for cn, key in (
        JDC_ROUTE_TAG_TEXT_MAP.items()
    ):
        if cn in text:
            return {
                "tag": key,
                "tag_text": cn
            }

    return None


def scan_stages(
    context,
    image,
    roi
):
    results = run_map_ocr(
        context,
        image,
        roi
    )

    rounds = []
    tags = []

    for item in results:
        center = rect_center(
            item[
                "box"
            ]
        )

        if center is None:
            continue

        round_number = parse_round(
            item[
                "text"
            ]
        )

        if round_number is not None:
            rounds.append(
                {
                    "round": round_number,
                    "center": center,
                    "box": item[
                        "box"
                    ],
                    "text": item[
                        "text"
                    ]
                }
            )

        tag = parse_tag(
            item[
                "text"
            ]
        )

        if tag:
            tags.append(
                {
                    "tag": tag[
                        "tag"
                    ],
                    "tag_text": tag[
                        "tag_text"
                    ],
                    "center": center,
                    "box": item[
                        "box"
                    ],
                    "text": item[
                        "text"
                    ]
                }
            )

    log.info(
        "[角斗场] OCR回合："
        +
        str(
            [
                (
                    x[
                        "round"
                    ],
                    x[
                        "center"
                    ]
                )
                for x in rounds
            ]
        )
    )

    log.info(
        "[角斗场] OCR标签："
        +
        str(
            [
                (
                    x[
                        "tag_text"
                    ],
                    x[
                        "center"
                    ]
                )
                for x in tags
            ]
        )
    )

    stages = []
    used_tags = set()

    for round_item in rounds:
        rx, ry = (
            round_item[
                "center"
            ]
        )

        best = None
        best_index = None

        for i, tag_item in enumerate(
            tags
        ):
            if i in used_tags:
                continue

            tx, ty = (
                tag_item[
                    "center"
                ]
            )

            dx = abs(
                tx - rx
            )

            dy = (
                ty - ry
            )

            if dy < JDC_PAIR_MIN_DY:
                continue

            if dy > JDC_PAIR_MAX_DY:
                continue

            if dx > JDC_PAIR_MAX_DX:
                continue

            score = (
                dx
                +
                dy
                *
                1.5
            )

            if (
                best is None
                or
                score < best
            ):
                best = score
                best_index = i

        if best_index is None:
            continue

        tag_item = tags[
            best_index
        ]

        used_tags.add(
            best_index
        )

        click_point = tag_item[
            "center"
        ]

        log.info(
            "[角斗场] 配对："
            f"回合{round_item['round']} "
            f"回合框={round_item['box']} "
            f"标签={tag_item['tag_text']} "
            f"标签框={tag_item['box']} "
            f"点击={click_point}"
        )

        stages.append(
            {
                "round": round_item[
                    "round"
                ],
                "tag": tag_item[
                    "tag"
                ],
                "tag_text": tag_item[
                    "tag_text"
                ],
                "click_point": click_point
            }
        )

    return stages


def get_route():
    route = getattr(
        jdc,
        "jdc_route_tags",
        []
    )

    result = []

    for tag in route:
        if tag in (
            "extra",
            "dot",
            "ret",
            "aoe"
        ):
            if tag not in result:
                result.append(tag)

    if not result:
        result = list(
            JDC_DEFAULT_ROUTE
        )

    for tag in JDC_DEFAULT_ROUTE:
        if tag not in result:
            result.append(tag)

    return result


def choose_stages(
    stages
):
    """返回「下一目标回合」的**全部**候选卡（同回合按路线优先级排好）。

    P-225 之前这里只返回一张卡：那张卡点不开就直接判整轮失败，
    外层回编队 → 同一张卡 → 死循环。现在把同回合其余卡一起交出去，
    由 run() 逐张试，三张都试过才算「这回合打不了」。
    """
    if not stages:
        return []

    route = get_route()

    rank = {
        tag: i
        for i, tag in enumerate(
            route
        )
    }

    # ========================================================
    # 关键：
    #
    # last_stage_round 是上一次已经选择并进入战斗的回合。
    #
    # 回到地图后，已经打过的卡片仍然会被 OCR 识别出来，
    # 例如：
    #
    # 回合7 额外 CLEAR
    #
    # 以前代码只取当前画面最大的回合数，
    # 因此会再次点击已经打过的回合7。
    #
    # 现在只允许选择：
    #
    #   round > last_stage_round
    #
    # 如果当前画面没有更大的回合，
    # 返回 None，让外层自动从右往左滑地图继续找。
    # ========================================================

    last_round = int(
        getattr(
            jdc,
            "jdc_route_last_round",
            0
        )
        or
        0
    )

    available_stages = [
        stage
        for stage in stages
        if int(
            stage.get(
                "round",
                0
            )
        )
        >
        last_round
    ]

    log.info(
        "[角斗场] 已记录最后完成/进入回合："
        f"{last_round}"
    )

    if not available_stages:

        log.info(
            "[角斗场] 当前画面识别到的回合都已处理过，"
            "需要继续向后滑动寻找下一回合"
        )

        return []

    # 在尚未处理的回合里，取最小的下一回合。
    #
    # 例如 last_round=7，同时画面意外看到了 8 和 9，
    # 应该先打回合8，而不是直接跳到9。
    next_round = min(
        stage["round"]
        for stage in available_stages
    )

    next_round_stages = [
        stage
        for stage in available_stages
        if stage["round"] == next_round
    ]

    # 同一回合按之前计算好的 TAG 路线优先级排序
    next_round_stages.sort(
        key=lambda stage: (
            rank.get(
                stage[
                    "tag"
                ],
                999
            )
        )
    )

    if not next_round_stages:
        return []

    log.info(
        "[角斗场] 下一目标回合："
        f"{next_round}"
        "（候选 "
        + "、".join(
            str(stage.get("tag_text") or stage.get("tag"))
            for stage in next_round_stages
        )
        + "）"
    )

    return next_round_stages


def choose_stage(
    stages
):
    """兼容旧调用：只取下一目标回合的第一张卡。"""
    candidates = choose_stages(stages)

    return candidates[0] if candidates else None


def wait_for_value(
    probe,
    timeout,
    interval=JDC_BATTLE_PROBE_INTERVAL
):
    """按 interval 轮询 probe()，读到真值立刻返回；超时返回 None。

    判据必须来自 probe 读到的可观测状态，不用固定 sleep 猜
    （docs/项目规范.md §22 反模式 3/4）。
    """
    deadline = time.time() + timeout

    while True:
        value = probe()

        if value:
            return value

        if time.time() >= deadline:
            return None

        time.sleep(
            interval
        )


def stage_list_visible(
    context
):
    """关卡列表还在吗：列表卡片上有「回合N」文字。"""
    texts = _ocr_texts(
        context,
        screencap(context),
        "角斗场_地图OCR",
        "回合",
        JDC_STAGE_SEARCH_ROI
    )

    return any(
        "回合" in text
        for text in texts
    )


def wait_list_left(
    context
):
    """阶段1：等「点确定后离开关卡列表」这个可观测状态。"""
    return bool(
        wait_for_value(
            lambda: (
                None
                if stage_list_visible(context)
                else
                True
            ),
            JDC_LEAVE_LIST_TIMEOUT
        )
    )


def battle_hud_visible(
    context
):
    """战斗 HUD 是否出现：左上「操作」「波次」任一条读到即为阳性。"""
    texts = _ocr_texts(
        context,
        screencap(context),
        "角斗场_战斗HUDOCR",
        JDC_BATTLE_HUD_EXPECTED,
        JDC_BATTLE_HUD_ROI
    )

    return any(
        ("操作" in text) or ("波次" in text)
        for text in texts
    )


def wait_battle_started(
    context
):
    """阶段2：等战斗 HUD 阳性证据。"""
    return bool(
        wait_for_value(
            lambda: (
                True
                if battle_hud_visible(context)
                else
                None
            ),
            JDC_BATTLE_START_TIMEOUT
        )
    )


def wait_confirm_point(
    context,
    fallback_point
):
    """点卡片后等详情面板：轮询「确定」/面板标题，读到即返回。"""
    return wait_for_value(
        lambda: find_confirm_button(
            context,
            screencap(context),
            fallback_point
        ),
        JDC_PANEL_TIMEOUT
    )


def reopen_detail(
    context,
    click_point,
    fallback_point
):
    """点一次这张卡重新打开详情面板（只重试一次）。"""
    context.tasker.controller.post_click(
        click_point[0],
        click_point[1]
    ).wait()

    return wait_confirm_point(
        context,
        fallback_point
    )


def clear_stamp_roi(
    click_point,
    search_roi
):
    """把 CLEAR 章识别 ROI 钉在「刚点的那张卡」上；量不准的位置返回 None。

    来源帧 .tmp/jdc_verify/full-20261120-005155/shots/005233-0014.png：
    章体青蓝像素 bbox=(385,173,56,57)，点击点=卡片标签文字框中心约 (222,170)，
    即章在点击点 +160..+166 / +3..+7（尺寸 51~57）。
    窗口偏移、颜色区间、count 全部沿用 P-225/P-226 的取值，这里只加两道
    位置闸（整窗在列表内、不伸进右侧暗角带），见 JDC_CLEAR_STAMP_SAFE_RIGHT 注释。
    """
    dx, dy, width, height = JDC_CLEAR_STAMP_WINDOW

    left = click_point[0] + dx
    top = click_point[1] + dy
    right = left + width
    bottom = top + height

    # P-228 位置闸 1：整窗必须**完整**落在关卡列表区域内。
    # 以前是把窗口夹进 search_roi，右侧被夹出来的窄条只有裸背景，
    # 灰像素照样过 CLEAR 判据（实机 33x100 → 748 ≥ 710，见常量注释）。
    # 量不全就干脆不量：宁可走点击取证，也不拿半截窗口判「已通关」。
    if (
        left < search_roi[0]
        or
        top < search_roi[1]
        or
        right > search_roi[0] + search_roi[2]
        or
        bottom > search_roi[1] + search_roi[3]
    ):
        return None

    # P-228 位置闸 2：整窗不许伸进右侧「>>」箭头/暗角带。
    # 这条带是 UI 渐变，整窗也能过判据（实测 752~1232 px），
    # 和青色章在最宽的颜色判据下分不开，只能按位置排除。
    if right > JDC_CLEAR_STAMP_SAFE_RIGHT:
        return None

    return [
        left,
        top,
        width,
        height
    ]


def clear_stamp_hit(
    context,
    image,
    stage_box
):
    """在本卡窗口里查通关章（pipeline 节点 角斗场_通关章识别，ColorMatch）。

    只覆写 roi，识别类型/颜色区间/count 都由 pipeline 节点持有；
    节点缺失时 run_recognition 拿不到结果 → 视为没章 → ENTER_BLOCKED（fail-closed）。
    """
    detail = context.run_recognition(
        JDC_CLEAR_STAMP_NODE,
        image,
        pipeline_override={
            JDC_CLEAR_STAMP_NODE: {
                "roi": list(stage_box)
            }
        }
    )

    return bool(
        detail
        and
        detail.hit
    )


def parse_progress_round(
    texts
):
    """从「X进行中，当前第6回合」里取 N；取不到返回 None（不猜）。"""
    for text in texts or []:

        normalized = unicodedata.normalize(
            "NFKC",
            str(
                text
                or
                ""
            )
        )

        match = re.search(
            JDC_PROGRESS_ROUND_PATTERN,
            normalized
        )

        if not match:
            continue

        try:
            value = int(
                match.group(1)
            )
        except (
            TypeError,
            ValueError
        ):
            continue

        if value > 0:
            return value

    return None


def read_progress_round(
    context,
    image=None
):
    """读入口页的「当前第N回合」；读不到返回 None。"""
    texts = _ocr_texts(
        context,
        image if image is not None else screencap(context),
        JDC_PROGRESS_ROUND_NODE,
        JDC_PROGRESS_ROUND_EXPECTED,
        JDC_PROGRESS_ROUND_ROI
    )

    return parse_progress_round(
        texts
    )


def raise_last_round(
    value,
    source
):
    """把 jdc_route_last_round **只向上**修正；返回是否真的改动并落盘。

    P-225 之前 state 一旦归零（或落后于真实进度），
    choose_stage 就会一直挑出已经通关的回合，点不动 → 判失败 → 回编队 → 再挑同一回合。
    这里用可观测的 UI 证据单向修正，绝不向下（向下会把已打的关重打一遍）。
    """
    current = int(
        getattr(jdc, "jdc_route_last_round", 0)
        or 0
    )

    target = int(
        value
        or
        0
    )

    if target <= current:
        return False

    jdc.jdc_route_last_round = target

    log.info(
        "[角斗场] "
        f"按 {source} 修正 last_round: {current} -> {target}"
    )

    diag.stage(
        "角斗场·推关",
        f"按 {source} 修正最后完成回合：{current} -> {target}",
        result="skip"
    )

    jdc.save_jdc_state()

    return True


def clamp_last_round(
    value,
    source
):
    """把 last_round **向下**修正到 value；只给两条「UI 说得比 state 准」的路径用。

    P-226：state 可能被历史误判污染（盘上 last_round=7、真实只打到 6）。
    只向上自愈救不了这种「超前进度」，必须允许入口页 UI 把它拉回来。
    P-228：推关穷尽时的地图页星数校核（cross_check_push_exhausted）是第二条：
    它同样只读 UI、不点屏幕，结论是「追踪进度被推高了」时也走这里回退。
    其余路径（地图章 / advance_cleared_round）仍然只用 raise_last_round。
    """
    current = int(
        getattr(jdc, "jdc_route_last_round", 0)
        or 0
    )

    target = int(
        value
        or
        0
    )

    if target < 0 or target >= current:
        return False

    jdc.jdc_route_last_round = target

    log.warning(
        "[角斗场] "
        f"{source} 与 last_round={current} 矛盾，"
        f"按 UI 进度回退为 {target}"
    )

    diag.stage(
        "角斗场·推关",
        f"按 {source} 回退最后完成回合：{current} -> {target}",
        result="skip"
    )

    jdc.save_jdc_state()

    return True


def seed_last_round_from_progress(
    context,
    image=None
):
    """入口页读到「当前第N回合」⇒ 前 N-1 回合已完成，按 UI 精确同步。

    向上照旧 raise；比 current 小时（state 被污染成超前进度）允许回退，
    但必须再读一次：两次读数一致才回退，防止 OCR 抖动把进度打回去。
    """
    round_number = read_progress_round(
        context,
        image
    )

    if not round_number:
        log.info(
            "[角斗场] 入口页未读到「当前第N回合」，last_round 保持原值"
        )

        return False

    current = int(
        getattr(jdc, "jdc_route_last_round", 0)
        or 0
    )

    target = round_number - 1

    source = f"入口页进度 当前第{round_number}回合"

    if target > current:
        return raise_last_round(
            target,
            source
        )

    if target == current:
        return False

    # 向下回退是危险动作：第二帧/第二次 OCR 必须读到同一个 N。
    confirm = read_progress_round(
        context
    )

    if confirm != round_number:
        log.warning(
            "[角斗场] 入口页进度两次读数不一致（"
            f"{round_number} vs {confirm}），last_round 保持 {current}"
        )

        return False

    return clamp_last_round(
        target,
        source
    )


def stamp_cleared_rounds(
    context,
    image,
    stages,
    search_roi,
    last_round=None
):
    """按列扫 CLEAR 章，返回「有已通关证据的回合号」集合。

    只测 round > last_round 的列：<= last_round 的回合本来就会被
    choose_stage 过滤，再识别一遍纯属浪费；同一列命中一次即可，
    后面同回合的卡不用再测。
    """
    if last_round is None:
        last_round = int(
            getattr(jdc, "jdc_route_last_round", 0)
            or 0
        )

    cleared = set()

    for stage in stages or []:

        round_number = int(
            stage.get("round")
            or
            0
        )

        if round_number <= int(
            last_round
            or
            0
        ):
            continue

        if round_number in cleared:
            continue

        stamp_roi = clear_stamp_roi(
            stage.get("click_point") or (0, 0),
            search_roi
        )

        if not stamp_roi:
            continue

        if clear_stamp_hit(
            context,
            image,
            stamp_roi
        ):
            cleared.add(round_number)

    return cleared


def seed_last_round_from_stamps(
    context,
    image,
    stages,
    search_roi,
    last_round=None
):
    """地图页按列扫通关章，把 last_round 只向上修正到已完成的最大回合。"""
    cleared = stamp_cleared_rounds(
        context,
        image,
        stages,
        search_roi,
        last_round
    )

    if not cleared:
        return False

    log.info(
        "[角斗场] 地图通关章命中的回合："
        + str(
            sorted(cleared)
        )
    )

    return raise_last_round(
        max(cleared),
        f"地图通关章（已完成回合 {sorted(cleared)}）"
    )


def seed_last_round_from_stamps_stable(
    context,
    stages,
    search_roi,
    last_round=None,
    confirm_delay=JDC_STABLE_STAMP_CONFIRM_DELAY,
    reference_image=None
):
    """P-226：通关章判决 = 稳定帧 + 双帧交集（主循环走这条）。

    单帧判决在入场/滚动动画里会误命中邻列已通关的章（真机 6 -> 7）：
    1. 只拿「两帧几乎一致」的画面扫章，拿不到就 warn、本帧不参与判定；
    2. 第一帧命中后隔 confirm_delay 再取一对稳定帧复扫；
    3. 两次命中集合的交集才允许 raise_last_round（只向上语义不变）。
    """
    if last_round is None:
        last_round = int(
            getattr(jdc, "jdc_route_last_round", 0)
            or 0
        )

    # 没有 > last_round 的列 = 没有可判定的章，别为它白拍稳定帧。
    if not any(
        int(
            stage.get("round")
            or
            0
        )
        > int(
            last_round
            or
            0
        )
        for stage in (stages or [])
    ):
        return False

    first = wait_stable_frame(
        context
    )

    if first is None:
        log.warning(
            "[角斗场] 地图画面仍在变化（diff 超阈值 "
            f"{JDC_STABLE_MAX_DIFF_RATIO}），本帧不参与通关章判定"
        )

        return False

    first_image, first_ratio = first

    # 章窗口是按 reference_image 上的 OCR 框算出来的；判定帧若是另一版画面，
    # 窗口就落在别的卡上（P-226 就是这样命中的）。两者不一致 ⇒ 本次不作数。
    if reference_image is not None:
        reference_ratio = frame_diff_ratio(
            reference_image,
            first_image
        )

        if reference_ratio > JDC_STABLE_MAX_DIFF_RATIO:
            log.warning(
                "[角斗场] 画面自上次关卡识别后已变化（diff="
                f"{reference_ratio:.4f}），本次通关章不作数"
            )

            return False

    first_cleared = stamp_cleared_rounds(
        context,
        first_image,
        stages,
        search_roi,
        last_round
    )

    if not first_cleared:
        return False

    log.info(
        "[角斗场] 第一对稳定帧命中通关章："
        + str(
            sorted(first_cleared)
        )
        + f"（diff={first_ratio:.4f}）"
    )

    try:
        time.sleep(
            max(
                0.0,
                float(confirm_delay)
            )
        )
    except (
        TypeError,
        ValueError
    ):
        pass

    second = wait_stable_frame(
        context
    )

    if second is None:
        log.warning(
            "[角斗场] 复检帧不稳定（地图画面仍在变化），本次通关章不作数"
        )

        return False

    second_image, second_ratio = second

    if frame_diff_ratio(
        first_image,
        second_image
    ) > JDC_STABLE_MAX_DIFF_RATIO:
        log.warning(
            "[角斗场] 复检帧与第一帧画面不同（diff 超阈值），本次通关章不作数"
        )

        return False

    second_cleared = stamp_cleared_rounds(
        context,
        second_image,
        stages,
        search_roi,
        last_round
    )

    log.info(
        "[角斗场] 通关章双帧佐证：第一帧 "
        + str(
            sorted(first_cleared)
        )
        + "，第二帧 "
        + str(
            sorted(second_cleared)
        )
        + f"（diff={second_ratio:.4f}）"
    )

    confirmed = set(
        first_cleared
    ) & set(
        second_cleared
    )

    if not confirmed:
        log.warning(
            "[角斗场] 通关章双帧无交集（第一帧 "
            + str(
                sorted(first_cleared)
            )
            + " / 第二帧 "
            + str(
                sorted(second_cleared)
            )
            + "），本次不推进 last_round"
        )

        return False

    return raise_last_round(
        max(confirmed),
        f"地图通关章双帧佐证（已完成回合 {sorted(confirmed)}）"
    )


def enter_stage(
    context,
    selected,
    param,
    node_name=None
):
    round_number = selected[
        "round"
    ]

    tag = selected[
        "tag"
    ]

    tag_text = selected[
        "tag_text"
    ]

    x, y = selected[
        "click_point"
    ]

    log.info(
        "[角斗场] 最终选择："
        f"回合{round_number} "
        f"{tag_text}"
    )

    log.info(
        "[角斗场] OCR标签点击位置："
        f"({x},{y})"
    )

    context.tasker.controller.post_click(
        x,
        y
    ).wait()

    log.info(
        "[角斗场] "
        "关卡已点击，等待关卡详情面板"
    )

    confirm_roi = param.get(
        "confirm_roi",
        JDC_CONFIRM_ROI
    )

    fallback_point = (
        rect_center(
            confirm_roi
        )
        or
        JDC_CONFIRM_FALLBACK_POINT
    )

    confirm_point = wait_confirm_point(
        context,
        fallback_point
    )

    # P-139：confirm_point 为 None 的真实语义只是「确定文字、关卡目标、
    # 掉落物品标题三个 OCR 都没读到」（见 find_confirm_button），
    # 它不等于这张卡已经通关。整卡不可点的已通关卡片右下角有青色 CLEAR 章，
    # 必须先拿到这个可观测证据才允许推进 last_round；
    # 拿不到就按「面板没打开」明确失败，不改 state（§23 硬规则 3）。
    if confirm_point is None:
        stamp_roi = clear_stamp_roi(
            (x, y),
            param.get(
                "stage_search_roi",
                JDC_STAGE_SEARCH_ROI
            )
        )

        stamp_hit = bool(
            stamp_roi
        ) and clear_stamp_hit(
            context,
            screencap(
                context
            ),
            stamp_roi
        )

        if stamp_hit:
            log.info(
                "[角斗场] "
                f"回合{round_number} "
                "点击后无详情面板，但本卡命中 CLEAR 通关章"
                f"（roi={stamp_roi}），判定为已通关"
            )

            _dump_jdc_frame(
                context,
                f"jdc_cleared_round{round_number}.png"
            )

            # §24：壳面板只认行首 info:/warn:/err: 前缀，
            # 这里的 print 只进文件日志与 stderr，用户看不到。
            diag.notify(
                "角斗场 "
                f"回合{round_number} 已通关（CLEAR 章命中），跳过",
                level="info"
            )

            diag.stage(
                "角斗场·推关",
                f"回合{round_number} 已通关（CLEAR 章命中），跳过",
                result="skip"
            )

            jdc.jdc_route_last_round = (
                round_number
            )

            jdc.save_jdc_state()

            return ENTER_CLEARED

        # 没有 CLEAR 章：可能是面板渲染慢或点击没落上，
        # 再点一次这张卡重新取证（只重试一次）。
        log.info(
            "[角斗场] "
            f"回合{round_number} "
            "点击后无详情面板且无 CLEAR 章，重新点击卡片取证一次"
        )

        confirm_point = reopen_detail(
            context,
            (x, y),
            fallback_point
        )

        if confirm_point is None:
            # P-225：这张卡点不开 ≠ 整轮推关失败。
            # 同一回合还有另外两条路线的卡；已通关的灰卡本来就不画 CLEAR 章。
            # 这里只留证 + 降级为 warn，由 run() 继续试同回合其余卡，
            # 三张都逐张试过才允许按「已通关」推进 last_round。
            no_panel_frame = _dump_jdc_frame(
                context,
                f"jdc_no_panel_round{round_number}_{tag}.png"
            )

            log.warning(
                "[角斗场] "
                f"回合{round_number} {tag_text} "
                "点击后既没有详情面板、也没有 CLEAR 章"
                f"（state 未修改，取证帧 {no_panel_frame}），"
                "继续试同回合其余卡"
            )

            diag.notify(
                "角斗场 推关："
                f"回合{round_number} {tag_text} 点击卡片后既没有详情面板、也没有 CLEAR 章"
                "（未进战，state 未修改），继续试同回合其余卡",
                level="warn"
            )

            return ENTER_BLOCKED

    # 注意：last_round 只能在「本关真的入战」时推进（见下方取证通过后）。
    # 空队伍分支会在补人前调用本函数，若提前写盘，补完人回来
    # choose_stage 会把 <= N 全部过滤掉，该关被直接跳过。

    team_roi = param.get(
        "team_roi",
        JDC_TEAM_SLOTS_ROI
    )

    empty_slots = count_empty_team_slots(
        context,
        screencap(context),
        team_roi
    )

    # 空队时点确定不落地，只会在关卡详情页与失败页之间空转到 20 分钟超时。
    # 先回编队入口补人，再回来推关（不点确定、不把 phase 置成 battle）。
    # P-120：这条分支只改出边、不写 last_round，改后是 ENTER_REDIRECT，
    # run() 仍按 True 处理。
    if empty_slots > 0:
        log.info(
            "[角斗场] "
            f"关卡详情页编队为空（NONE×{empty_slots}），"
            "不点确定，改走编队入口"
        )

        diag.stage(
            "角斗场·推关",
            f"回合{round_number} 关卡详情页编队为空（NONE×{empty_slots}），改走编队入口补人",
            result="skip"
        )

        _dump_jdc_frame(
            context,
            f"jdc_empty_team_round{round_number}.png"
        )

        if node_name:
            context.override_next(
                node_name,
                [
                    "模拟军演_角斗场_编队入口"
                ]
            )

        return ENTER_REDIRECT

    log.info(
        "[角斗场] 点击关卡确定："
        f"{confirm_point}"
    )

    context.tasker.controller.post_click(
        confirm_point[0],
        confirm_point[1]
    ).wait()

    # 阶段1：确认真的离开关卡列表（「回合」OCR 不再命中）。
    # 原来这里是 sleep 1.0 后直接 return True，点了就算成功（§22 反模式 4）。
    if not wait_list_left(
        context
    ):
        log.info(
            "[角斗场] "
            f"回合{round_number} "
            "点确定后仍停在关卡列表，重新打开详情面板再点一次确定"
        )

        retry_point = reopen_detail(
            context,
            (x, y),
            fallback_point
        )

        if retry_point is not None:
            log.info(
                "[角斗场] 重试点击关卡确定："
                f"{retry_point}"
            )

            context.tasker.controller.post_click(
                retry_point[0],
                retry_point[1]
            ).wait()

        if not wait_list_left(
            context
        ):
            click_miss_frame = _dump_jdc_frame(
                context,
                f"jdc_click_miss_round{round_number}.png"
            )

            log.error(
                "[角斗场] "
                f"回合{round_number} "
                f"点确定后 {JDC_LEAVE_LIST_TIMEOUT}s 内没离开关卡列表，"
                "未进战，state 未修改，本轮明确失败"
            )

            diag.notify(
                "角斗场 推关结束："
                f"回合{round_number} 点确定后仍停在关卡列表（已重试一次）"
                "（未进战，state 未修改）",
                level="warn"
            )

            diag.fail(
                False,
                f"回合{round_number} 点确定后 {JDC_LEAVE_LIST_TIMEOUT}s 内没离开关卡列表",
                expect="点确定后离开关卡列表（「回合」OCR 不再命中）",
                frame=click_miss_frame
            )

            return ENTER_BLOCKED

    # 阶段2：战斗 HUD 阳性证据。
    # 明确不要复用 combat_autobattle.CombatAutoStateRecognition：
    # 它在 005345 战斗帧上 ok=False（reason=aspect count=135 aspect=1.263，
    # 上限 1.26），而且会自己点 HUD、预算 65s —— 既不是纯查询，
    # 也不许为了「让它过」去调它的阈值（docs/项目规范.md §22 反模式 3）。
    if not wait_battle_started(
        context
    ):
        no_battle_frame = _dump_jdc_frame(
            context,
            f"jdc_no_battle_round{round_number}.png"
        )

        log.error(
            "[角斗场] "
            f"回合{round_number} "
            f"已离开关卡列表，但 {JDC_BATTLE_START_TIMEOUT}s 内没读到战斗 HUD"
            "（操作/波次），未进战，state 未修改，本轮明确失败"
        )

        diag.notify(
            "角斗场 推关结束："
            f"回合{round_number} 已离开关卡列表但没读到战斗 HUD（操作/波次）"
            "（未进战，state 未修改）",
            level="warn"
        )

        diag.fail(
            False,
            f"回合{round_number} 已离开关卡列表，但 {JDC_BATTLE_START_TIMEOUT}s 内没读到战斗 HUD",
            expect="战斗界面左上出现「操作」「波次」HUD",
            frame=no_battle_frame
        )

        return ENTER_BLOCKED

    # 只有「离开关卡列表 + 战斗 HUD 出证据」两条都成立才落盘：
    # 写盘后 choose_stage 会按 last_round 永久跳过该回合（P-138）。
    jdc.jdc_route_last_round = (
        round_number
    )

    jdc.jdc_route_last_tag = (
        tag
    )

    jdc.jdc_route_history.append(
        {
            "round": round_number,
            "tag": tag,
            "tag_name": tag_text,
            "stars_before": (
                jdc.jdc_route_current_stars
            )
        }
    )

    jdc.jdc_phase = (
        jdc.JDC_PHASE_BATTLE
    )

    jdc.save_jdc_state()

    diag.stage(
        "角斗场·推关",
        f"回合{round_number}（{tag_text}）进战取证通过（已离开列表 + 战斗 HUD 可见）",
        result="enter"
    )

    log.info(
        "[角斗场] "
        f"回合{round_number} 进战取证通过（已离开列表 + 战斗 HUD 可见），"
        "已写入 last_round"
    )

    return ENTER_BATTLE


def swipe_forward(
    context
):
    context.tasker.controller.post_swipe(
        JDC_SWIPE_START[0],
        JDC_SWIPE_START[1],
        JDC_SWIPE_END[0],
        JDC_SWIPE_END[1],
        JDC_SWIPE_DURATION
    ).wait()

    time.sleep(
        JDC_SWIPE_DELAY
    )


def reset_push_fail_streak():
    """本轮真的进战/转编队 ⇒ 连续未进战计数清零。"""
    if int(
        getattr(jdc, "jdc_push_fail_streak", 0)
        or 0
    ) == 0:
        return

    jdc.jdc_push_fail_streak = 0

    jdc.save_jdc_state()

    log.info(
        "[角斗场] 本轮已进战或已转编队，连续未进战计数清零"
    )


def advance_cleared_round(
    round_number,
    tried
):
    """一回合三张卡都逐张取证过仍打不开 ⇒ 按已通关推进 last_round。

    这是「三张都试过」这个证据的落地点：调用方必须在 blocked >=
    JDC_ROUND_ROUTE_COUNT 之后才允许调用，单张失败一律不算。

    P-228：返回「last_round 是否真的被推进」。raise_last_round 只向上，
    若 state 已经是这个回合或更高（超前进度/被误推），这里什么都改不了，
    而 run() 下一轮还会把同一列当候选、再点三张、再调用本函数 —— 没有返回值
    就没有出口，真机上会是无限循环（离线的 blocked 用例就是这样挂死的）。
    """
    log.warning(
        "[角斗场] "
        f"回合{round_number} 三张卡均无面板"
        f"（已逐张取证 {tried} 张），按已通关推进 last_round"
    )

    diag.notify(
        "角斗场 "
        f"回合{round_number} 三张卡均无面板（{tried} 张已逐张取证），"
        "按已通关推进 last_round",
        level="warn"
    )

    diag.stage(
        "角斗场·推关",
        f"回合{round_number} 三张卡均无面板，按已通关推进",
        result="skip"
    )

    return raise_last_round(
        round_number,
        f"回合{round_number} 三张卡均无面板（逐张取证 {tried} 张）"
    )


def parse_push_stars(
    texts
):
    """从「累计获得 18/27」里取 18；读不到/格式不对/总数不是 27 返回 None。

    P-228：这是「推关穷尽」唯一的第二证据源（地图页右下，不点任何东西）。
    P-225 §1.3 已核实 27 = 9 回合 × 3 星，所以 星数 // 3 就是已完成回合数；
    与同帧入口页「当前第6回合」互证过（15 星 ↔ 5 回合已完成）。
    """
    for text in texts or []:

        normalized = unicodedata.normalize(
            "NFKC",
            str(
                text
                or
                ""
            )
        )

        match = re.search(
            JDC_STAR_PATTERN,
            normalized
        )

        if not match:
            continue

        try:
            stars = int(
                match.group(1)
            )

            total = int(
                match.group(2)
            )
        except (
            TypeError,
            ValueError
        ):
            continue

        if total != JDC_STAR_TOTAL:
            continue

        if stars < 0 or stars > total:
            continue

        return stars

    return None


def read_push_stars(
    context,
    image=None,
    star_roi=None
):
    """读地图页右下「累计获得 X/27」里的 X；读不到返回 None。"""
    return parse_push_stars(
        _ocr_texts(
            context,
            image if image is not None else screencap(context),
            JDC_STAR_NODE,
            JDC_STAR_EXPECTED,
            star_roi if star_roi else JDC_STAR_ROI
        )
    )


def cross_check_push_exhausted(
    context,
    last_round,
    star_roi=None
):
    """推关穷尽时用地图页星数校核「追踪进度是否超前进度」。

    返回 (verdict, completed_rounds, frame)：
    - PUSH_EXHAUST_CORRECT ：星数折算的已完成回合 < last_round
                             ⇒ 追踪进度被推高了，调用方回退后继续推关；
    - PUSH_EXHAUST_PENDING ：已完成回合 >= last_round
                             ⇒ 地图上确实还有回合没打，却没找到可推的关卡，
                               维持原 task_fail；
    - PUSH_EXHAUST_UNKNOWN ：读不到 / 两次读数不一致
                             ⇒ 不敢下结论，维持原 task_fail（绝不默认成功）。
    校核本身不改 state、不点屏幕（回退由调用方做），只留一张取证帧。
    """
    # 识别链路可能抛异常（老版本离线上下文没有 run_recognition 之类）：
    # 校核只是「第二证据」，抛异常一律按读不到处理，绝不能把整轮推关打成异常退出
    # —— 那会绕过 note_push_without_battle 的死循环护栏。
    first = None
    try:
        first = read_push_stars(
            context,
            None,
            star_roi
        )
    except Exception as exc:
        log.warning(
            "[角斗场] 推关穷尽校核：星数识别抛异常（%r），按读不到处理", exc
        )

    # 读不到就不再读第二次：省一次截图，也避免「第二次读到了就采信」。
    second = None
    if first is not None:
        try:
            second = read_push_stars(
                context,
                None,
                star_roi
            )
        except Exception as exc:
            log.warning(
                "[角斗场] 推关穷尽校核：第二次星数识别抛异常（%r），按不一致处理", exc
            )
            second = None

    frame = _dump_jdc_frame(
        context,
        "jdc_push_exhaust_progress.png"
    )

    if first is None:
        log.warning(
            "[角斗场] 推关穷尽校核：地图上读不到「累计获得 X/27」，"
            f"不敢判成功也不回退（last_round={last_round}）"
        )

        diag.stage(
            "角斗场·推关穷尽校核",
            "读不到星数，维持原判断",
            result="skip"
        )

        return PUSH_EXHAUST_UNKNOWN, None, frame

    # 星数是「进度回退」的唯一依据，必须两次读数一致才敢用（同 seed_last_round_from_progress）。
    if second != first:
        log.warning(
            "[角斗场] 推关穷尽校核：星数两次读数不一致（"
            f"{first} vs {second}），本次不采信"
        )

        diag.stage(
            "角斗场·推关穷尽校核",
            f"星数两次读数不一致（{first} vs {second}），维持原判断",
            result="skip"
        )

        return PUSH_EXHAUST_UNKNOWN, None, frame

    completed = int(
        first
    ) // JDC_STAR_PER_ROUND

    if completed < int(
        last_round
        or
        0
    ):
        log.warning(
            "[角斗场] "
            f"推关穷尽校核：地图「累计获得 {first}/{JDC_STAR_TOTAL}」⇒ "
            f"只完成 {completed} 回合，而 last_round={last_round} 是超前进度"
            "（通关章/点击取证误推），按星数回退后继续推关"
        )

        diag.stage(
            "角斗场·推关穷尽校核",
            f"星数 {first}/{JDC_STAR_TOTAL} ⇒ 已完成 {completed} 回合 < "
            f"last_round={last_round}，回退后继续",
            result="skip"
        )

        return PUSH_EXHAUST_CORRECT, completed, frame

    log.error(
        "[角斗场] "
        f"推关穷尽校核：地图「累计获得 {first}/{JDC_STAR_TOTAL}」⇒ "
        f"已完成 {completed} 回合 >= last_round={last_round}，"
        "还有回合没打却找不到可推的关卡"
    )

    diag.stage(
        "角斗场·推关穷尽校核",
        f"星数 {first}/{JDC_STAR_TOTAL} ⇒ 已完成 {completed} 回合 >= "
        f"last_round={last_round}，仍有未处理回合",
        # diag.stage 的 result 只允许 enter/exit/skip（tools/test_jdc_diag_batch3.py
        # 的契约）：这里是「校核跑完、结论是维持原判断」，判死由后面的 diag.fail 记。
        result="exit"
    )

    return PUSH_EXHAUST_PENDING, completed, frame


def note_push_without_battle(
    context,
    node_name,
    reason,
    expect=None
):
    """记一次「推关没进战」；连续到上限就把出边改到死循环中止节点。

    返回 True  = 已经改道去 task_fail 收尾（调用方直接 return True）；
    返回 False = 还没到上限（调用方按原逻辑 return False / 继续滑图）。
    """
    streak = int(
        getattr(jdc, "jdc_push_fail_streak", 0)
        or 0
    ) + 1

    jdc.jdc_push_fail_streak = streak

    jdc.save_jdc_state()

    frame = _dump_jdc_frame(
        context,
        f"jdc_push_no_battle_{streak}.png"
    )

    if streak < JDC_PUSH_MAX_NO_BATTLE:
        log.warning(
            "[角斗场] "
            f"本轮未进战（{reason}），"
            f"连续 {streak}/{JDC_PUSH_MAX_NO_BATTLE} 次，取证帧 {frame}"
        )

        diag.notify(
            "角斗场 推关未进战："
            f"{reason}（连续 {streak}/{JDC_PUSH_MAX_NO_BATTLE} 次）",
            level="warn"
        )

        diag.fail(
            False,
            f"推关未进战：{reason}",
            expect=expect,
            frame=frame
        )

        return False

    # 到这里就是死循环：连续多次推关都没进战，再回编队只会重来一遍。
    log.error(
        "[角斗场] "
        f"连续{JDC_PUSH_MAX_NO_BATTLE}次推关未进入战斗，停止"
        f"（最近一次：{reason}）"
    )

    diag.notify(
        f"角斗场：连续{JDC_PUSH_MAX_NO_BATTLE}次推关未进入战斗，停止"
        f"（最近一次：{reason}）",
        level="err"
    )

    diag.fail(
        False,
        f"角斗场：连续{JDC_PUSH_MAX_NO_BATTLE}次推关未进入战斗，停止"
        f"（最近一次：{reason}）",
        expect=(
            "每次推关要么进入战斗、要么拿到 CLEAR 章推进回合；"
            f"连续 {JDC_PUSH_MAX_NO_BATTLE} 次都没有就是在死循环"
        ),
        frame=frame
    )

    if node_name:
        context.override_next(
            node_name,
            [
                JDC_ABORT_NODE
            ]
        )

    return True


class JdcRoutePush(
    CustomAction
):

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        try:
            diag.stage(
                "角斗场·推关",
                "jdc_route_push 开始"
            )

            log.info(
                "[角斗场] "
                "jdc_route_push 开始"
            )

            jdc.load_jdc_state()

            param = {}

            try:
                if argv.custom_action_param:
                    param = json.loads(
                        argv.custom_action_param
                    )
            except Exception as exc:  # noqa: BLE001 参数可选，解析失败不阻断但必须可见
                log.warning(
                    "[角斗场] custom_action_param 解析失败，按空参数继续："
                    +
                    repr(exc)
                )

                diag.notify(
                    "角斗场 推关参数解析失败，已按空参数继续："
                    +
                    repr(exc),
                    level="warn"
                )

            # 每次进入推关先把出边恢复成「战斗结果」三选一：
            # 上一次因编队为空/角色为空把出边覆盖成 [编队入口] 后，
            # 必须在这里清掉，否则补完人入战后结算页无人收尾。
            if argv.node_name:
                context.override_next(
                    argv.node_name,
                    list(JDC_ROUTE_DEFAULT_NEXT)
                )

                log.info(
                    "[角斗场] 推关出边已复位："
                    "全部领取/战斗失败/战斗胜利_等待"
                )

            roi = param.get(
                "stage_search_roi",
                JDC_STAGE_SEARCH_ROI
            )

            route = get_route()

            log.info(
                "[角斗场] 当前路线优先级："
                +
                " > ".join(
                    [
                        jdc.JDC_TAG_LABELS[
                            tag
                        ]
                        for tag in route
                    ]
                )
            )

            log.info(
                "[角斗场] 已获得角色："
                +
                str(
                    [
                        c["name"]
                        for c in jdc.jdc_preliminary
                    ]
                )
            )

            if not jdc.jdc_preliminary:
                image = screencap(
                    context
                )

                _dump_jdc_frame(
                    context,
                    "jdc_empty_roster.png"
                )

                if on_team_page(context, image):
                    log.info(
                        "[角斗场] 已获得角色为空且当前在编队页，"
                        "回编队入口补人，不再继续推关"
                    )

                    diag.stage(
                        "角斗场·推关",
                        "已获得角色为空且在编队页，回编队入口补人",
                        result="skip"
                    )

                    context.override_next(
                        argv.node_name,
                        [
                            "模拟军演_角斗场_编队入口"
                        ]
                    )

                    return True

                log.info(
                    "[角斗场] 已获得角色为空（本轮未经选角色或角色池识别为空），"
                    "当前不在编队页，先按关卡页流程继续；本帧已留证"
                )

            selected = None
            swipe_count = 0

            # P-228：本轮是否出现过「有可推候选但点不进去」。
            # 只有从没出现过才值得做星数校核：点得进却打不开说明画面被遮挡/
            # 状态异常（不是「没得推」），此时回退进度只会掩盖真异常、反复撞同一张卡。
            stuck_on_clickable = False

            # P-228：星数把 last_round 拉回来以后，本轮不再用通关章抬进度。
            # 否则「章抬一次 → 星数拉回一次」会来回打乒乓，永远推不完。
            stamp_seed_enabled = True
            corrections = 0

            while True:
                image = screencap(
                    context
                )

                stages = scan_stages(
                    context,
                    image,
                    roi
                )

                log.info(
                    "[角斗场] 当前找到关卡："
                )

                for stage in stages:
                    log.info(
                        f"  回合"
                        f"{stage['round']} "
                        f"{stage['tag_text']} "
                        f"点击="
                        f"{stage['click_point']}"
                    )

                # P-225 第二证据链：地图页按列扫 CLEAR 章，只向上自愈。
                # state 归零/落后时，靠章就能知道这一列已经打过，
                # 不必对着灰卡一张张点到黑。
                # P-226：判决只用稳定帧 + 双帧交集，动画帧不参与（见函数注释）。
                if stamp_seed_enabled:
                    seed_last_round_from_stamps_stable(
                        context,
                        stages,
                        roi,
                        reference_image=image
                    )

                candidates = choose_stages(
                    stages
                )

                if not candidates:
                    swipe_count += 1

                    if (
                        JDC_MAX_SWIPE > 0
                        and
                        swipe_count >= JDC_MAX_SWIPE
                    ):
                        log.error(
                            "[角斗场] "
                            f"连续滑动 {JDC_MAX_SWIPE} 次仍找不到可推的关卡，推关结束"
                        )

                        reason = (
                            f"连续滑动 {JDC_MAX_SWIPE} 次仍找不到可推的关卡"
                            "（可能停在已通关卡片区或非关卡页）"
                        )

                        expect = (
                            "至少识别到一个未处理的回合"
                            "（回合号 + TAG 标签 + 可点位置）"
                        )

                        # P-228：本轮从没出现过「点不进去的可推卡」时，
                        # 用地图页星数校核「last_round 是不是被推高了」。
                        if not stuck_on_clickable:
                            last_round_now = int(
                                getattr(
                                    jdc,
                                    "jdc_route_last_round",
                                    0
                                )
                                or
                                0
                            )

                            verdict, completed_rounds, frame = cross_check_push_exhausted(
                                context,
                                last_round_now,
                                param.get(
                                    "star_roi",
                                    JDC_STAR_ROI
                                )
                            )

                            if (
                                verdict == PUSH_EXHAUST_CORRECT
                                and
                                corrections < JDC_PUSH_EXHAUST_MAX_CORRECT
                            ):
                                # 星数是回退依据：把超前的 last_round 拉回真实进度，
                                # 再清滑动计数重新扫图 —— 此时下一回合的卡就"可推"了。
                                stars = completed_rounds * JDC_STAR_PER_ROUND

                                if clamp_last_round(
                                    completed_rounds,
                                    f"地图「累计获得 {stars}/{JDC_STAR_TOTAL}」星"
                                    f"（已完成 {completed_rounds} 回合）"
                                ):
                                    corrections += 1
                                    stamp_seed_enabled = False
                                    swipe_count = 0

                                    log.warning(
                                        "[角斗场] 推关穷尽已校核：last_round "
                                        f"{last_round_now} 是超前进度，回退到 "
                                        f"{completed_rounds} 后继续推关"
                                        f"（取证帧 {frame}，本轮不再用通关章抬进度）"
                                    )

                                    # 不上面板 notify：这是自愈动作（面板只留
                                    # 真失败/真跳过，diag 批次测试把 run 的
                                    # notify 计数钉在 参数warn+异常err 两条）。
                                    # 证据在 log.warning + diag.stage 明细里。
                                    continue

                            if verdict == PUSH_EXHAUST_PENDING:
                                reason = (
                                    "推关穷尽但地图星数显示仍有未处理回合"
                                    f"（累计获得 {completed_rounds * JDC_STAR_PER_ROUND}"
                                    f"/{JDC_STAR_TOTAL} ⇒ 已完成 {completed_rounds} 回合"
                                    f" >= last_round={last_round_now}）"
                                )

                                expect = (
                                    "地图右下「累计获得」星数应显示比 "
                                    f"{completed_rounds * JDC_STAR_PER_ROUND}/{JDC_STAR_TOTAL} "
                                    "更少的进度，或地图上还能滑出可推回合"
                                )

                        if note_push_without_battle(
                            context,
                            argv.node_name,
                            reason,
                            expect=expect
                        ):
                            return True

                        return False

                    log.info(
                        "[角斗场] "
                        "找不到关卡，"
                        "从右往左滑地图"
                    )

                    swipe_forward(
                        context
                    )

                    continue

                # 一次只处理「下一目标回合」，同回合的卡按路线优先级逐张试。
                next_round = candidates[0]["round"]

                round_candidates = [
                    stage
                    for stage in candidates
                    if stage["round"] == next_round
                ]

                cleared_here = False
                blocked = 0

                for stage in round_candidates:
                    outcome = enter_stage(
                        context,
                        stage,
                        param,
                        argv.node_name
                    )

                    # 已入战 / 转编队补人：都算这一轮正常落地，交给出边去结算。
                    if outcome in (
                        ENTER_BATTLE,
                        ENTER_REDIRECT
                    ):
                        reset_push_fail_streak()

                        return True

                    # 已经通关：这一列不用再试别的卡，回去找下一回合。
                    if outcome == ENTER_CLEARED:
                        cleared_here = True

                        break

                    # ENTER_BLOCKED：只是「这张卡现在打不开」，
                    # 不再是整轮失败（P-225）。先试同回合其余卡。
                    blocked += 1
                    stuck_on_clickable = True

                    log.info(
                        "[角斗场] "
                        f"回合{next_round} "
                        f"{stage.get('tag_text')} 打不开，"
                        f"本回合还剩 {len(round_candidates) - blocked} 张待试"
                    )

                if cleared_here:
                    swipe_count = 0

                    continue

                if blocked < JDC_ROUND_ROUTE_COUNT:
                    # 本回合可见的卡不到 3 张且都打不开：证据不足，不许推进回合，
                    # 先把地图往左滑，看看是不是还有卡在视口外。
                    log.warning(
                        "[角斗场] "
                        f"回合{next_round} 只有 {blocked} 张卡可见且都打不开，"
                        "证据不足以判定已通关，先滑地图找同回合其余卡"
                    )

                    swipe_count += 1

                    if (
                        JDC_MAX_SWIPE > 0
                        and
                        swipe_count >= JDC_MAX_SWIPE
                    ):
                        if note_push_without_battle(
                            context,
                            argv.node_name,
                            f"回合{next_round} 只有 {blocked} 张卡可见且都打不开，"
                            f"滑满 {JDC_MAX_SWIPE} 次仍没找到可推的关卡",
                            expect="同一回合的 3 张卡都能点到，或滑出更多可推回合"
                        ):
                            return True

                        return False

                    swipe_forward(
                        context
                    )

                    continue

                # 三张都逐张试过、都打不开 ⇒ 这一回合按已通关推进（有证据的推进）。
                # 注意：推进回合是**进展不是失败**，所以不计「未进战」——
                # 否则 state 归零时连推 3 个已通关回合就会误触护栏，
                # 连「滑到回合4」的机会都没有。护栏只数「整轮推关没进战」。
                if not advance_cleared_round(
                    next_round,
                    blocked
                ):
                    # P-228：三张卡都打不开，却连 last_round 都推不动
                    # （state 里已经是这个回合或更高）⇒ 再滑只会重来同一列。
                    # 真机上这是无限循环，必须收口（离线用例也是这样挂死的）。
                    if note_push_without_battle(
                        context,
                        argv.node_name,
                        f"回合{next_round} 三张卡都打不开，但 last_round 已是 "
                        f"{int(getattr(jdc, 'jdc_route_last_round', 0) or 0)}，"
                        "推不动也退不出这一列",
                        expect=(
                            f"last_round 应 <= {next_round - 1}，"
                            f"才允许把回合{next_round}记为已通关"
                        )
                    ):
                        return True

                    return False

                swipe_count = 0

                continue

        except Exception as e:
            log.error(
                "[角斗场] "
                "jdc_route_push异常："
                +
                repr(e)
            )

            diag.fail(
                False,
                f"jdc_route_push 异常：{repr(e)}",
                expect="jdc_route_push 正常返回 True/False，不抛异常"
            )

            diag.notify(
                "角斗场 推关异常退出："
                +
                repr(e),
                level="err"
            )

            return False


class JdcProgressSeed(
    CustomAction
):
    """入口页按「当前第N回合」自愈 last_round（P-225）。

    只在角斗场主页（进地图之前那页）识别一次：那页的
    「X进行中，当前第N回合」是游戏自己写的真实进度，
    比 agent/jdc_state.json 可靠（state 可能被重置/丢失）。

    读进度是尽力而为：读不到、识别失败都保持原值，
    绝不让任务因为「没读到」失败。
    """

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        try:
            jdc.load_jdc_state()

            changed = seed_last_round_from_progress(
                context
            )

            if changed:
                log.info(
                    "[角斗场] 入口页进度自愈完成："
                    "last_round="
                    f"{jdc.jdc_route_last_round}"
                )

                diag.notify(
                    "角斗场 按入口页进度修正最后完成回合："
                    f"{jdc.jdc_route_last_round}",
                    level="info"
                )
            else:
                diag.stage(
                    "角斗场·推关",
                    "入口页未读到「当前第N回合」或无需修正，last_round 保持原值",
                    result="skip"
                )

            return True

        except Exception as e:
            log.error(
                "[角斗场] "
                "jdc_progress_seed 异常（不影响推关）："
                +
                repr(e)
            )

            diag.notify(
                "角斗场 读进度异常，已忽略："
                +
                repr(e),
                level="warn"
            )

            return True
