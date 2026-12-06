import json
import logging
import re
import time
import itertools

from pathlib import Path

from maa.custom_action import CustomAction
from maa.context import Context

import jdc_select_character as jdc
import diag


log = logging.getLogger("laa.jdc_build_team")


# ============================================================
# 配置
# ============================================================

JDC_CHARACTER_GRID_HEIGHT_RATIO = 0.46

JDC_CHARACTER_NAME_BAND_START = 0.62

JDC_CHARACTER_NAME_BAND_HEIGHT = 0.36

# 编队重试上限：超过即显式失败，不再无限重编
JDC_BUILD_MAX_RETRY = 6

# 候选列表状态轮询周期（只用于状态采样，不用于凑时间）
JDC_LIST_POLL_INTERVAL = 0.25

# 等待候选列表重排/清空完成的上限
JDC_LIST_SETTLE_TIMEOUT = 3.0

# 角斗场编队人数（仅用于日志/断言，不参与完成判定）
JDC_TEAM_SIZE = 5

# 拖拽后等待该角色从候选列表消失的上限
JDC_DRAG_CONFIRM_TIMEOUT = 4.0

# 单个角色允许的拖拽尝试次数（含首次）
JDC_DRAG_MAX_ATTEMPTS = 2

# P-160：一轮编队里「按真实棋盘重排」的最多次数（用尽即显式失败，不盲重试）
JDC_PLACEMENT_REPLAN_MAX = 3

# P-220：落位被游戏拒绝（棋盘逐格无变化）时，同一轮最多换几个格重试
JDC_CELL_RETRY_MAX = 3

# P-223：拖拽后棋盘逐格无变化时，先按「手势没抓住卡」保守重试同一落点；
# 同格连续无变化达到这个次数才判「格位被拒」。
# 实机（2026-11-26 19:15/19:17）：同角色、同落点、同占格，先 6.9s 失败、
# 两分钟后 3.6s 成功 ⇒ 格子本身合法，是拖拽偶发没抓住卡。
JDC_SAME_CELL_DRAG_RETRY_MAX = 2

# P-223：一轮编队里最多换几个人（真实棋盘上排不下的角色由「剩余」替补顶上）。
JDC_SUBSTITUTE_MAX = 2

# P-223：清空整队重来是最后手段；清空次数达上限即显式失败（0 = 不限制）。
JDC_CLEAR_RESTART_MAX = 3

# 极端分支留帧目录（可见角色不足时取证，不覆盖旧帧）
FRAME_DIR = (
    Path(__file__).resolve().parent.parent
    / "debug"
    / "jdc"
)

# ============================================================
# 特殊组队规避
# ============================================================

# 软规避：有其它可选组合时尽量避开；
# 实在无法凑够5人时仍允许。
JDC_TEAM_AVOID_RULES = {
    "洛贝拉": [
        "拉"
    ]
}

JDC_TEAM_AVOID_PENALTY = 1000000.0


# ============================================================
# 同步角色
# ============================================================

def sync_owned_characters(
    owned
):

    current = {
        c["name"]
        for c
        in jdc.jdc_preliminary
    }

    for c in owned:

        if c["name"] in current:
            continue

        jdc.jdc_preliminary.append(
            c
        )

        current.add(
            c["name"]
        )


# ============================================================
# 最终5人
# ============================================================

def final_team_candidate_score(
    character,
    team
):

    keys = [
        "dps",
        "np",
        "heal",
        "buff"
    ]

    deficit = {}

    score = 0.0

    for key in keys:

        current = jdc.team_metric(
            team,
            key,
            jdc.JDC_MODES[
                key
            ]
        )

        target = float(
            jdc.JDC_TARGET[
                key
            ]
        )

        if (
            target > 0
            and
            current < target
        ):

            deficit[key] = (
                target
                -
                current
            ) / target

        else:

            deficit[key] = 0.0

        value = float(
            character.get(
                key,
                0
            )
            or
            0
        )

        factor = jdc.priority_factor(
            jdc.JDC_PRIORITIES[
                key
            ]
        )

        if deficit[key] > 0:

            score += (
                value
                *
                factor
                *
                (
                    1
                    +
                    deficit[key]
                    *
                    2.4
                )
            )

        else:

            score += (
                value
                *
                factor
                *
                0.18
            )

    return score


def team_total_score(
    team,
    owned
):
    """
    对完整5人组合进行整体评分。
    """

    keys = [
        "dps",
        "np",
        "heal",
        "buff"
    ]

    score = 0.0
    detail = {}

    for key in keys:

        current = jdc.team_metric(
            team,
            key,
            jdc.JDC_MODES[
                key
            ]
        )

        target = float(
            jdc.JDC_TARGET[
                key
            ]
        )

        factor = jdc.priority_factor(
            jdc.JDC_PRIORITIES[
                key
            ]
        )

        if target > 0:

            covered = min(
                current,
                target
            )

            overflow = max(
                current - target,
                0
            )

            deficit = max(
                target - current,
                0
            )

            base_part = (
                covered
                *
                factor
                *
                2.0
            )

            overflow_part = (
                overflow
                *
                factor
                *
                0.30
            )

            deficit_penalty = (
                deficit
                *
                factor
                *
                2.5
            )

            key_score = (
                base_part
                +
                overflow_part
                -
                deficit_penalty
            )

        else:

            key_score = (
                current
                *
                factor
            )

        detail[
            key
        ] = {
            "current": current,
            "target": target,
            "score": key_score
        }

        score += (
            key_score
        )

    team_names = {
        c.get(
            "name",
            ""
        )
        for c in team
    }

    avoid_reasons = []

    for preferred, avoided_names in (
        JDC_TEAM_AVOID_RULES.items()
    ):

        if preferred not in team_names:
            continue

        for avoided in avoided_names:

            if avoided not in team_names:
                continue

            score -= (
                JDC_TEAM_AVOID_PENALTY
            )

            avoid_reasons.append(
                f"{preferred}+{avoided}"
            )

    return (
        score,
        detail,
        avoid_reasons
    )


def build_final_team(
    owned,
    size=5
):

    if len(owned) < size:

        # §24 规则 2：早退原因三处可见。结构化 stage 落 task_steps.jsonl，
        # log.warning 落 agent 日志；面板那一行由调用方聚合后统一出（规则 3）。
        diag.stage(
            "角斗场·编队·选人",
            "可用角色不足%s人：%s" % (size, len(owned)),
            result="skip"
        )
        log.warning(
            "[角斗场] 可用角色不足%s人：%s",
            size,
            len(owned)
        )

        return None

    combinations = list(
        itertools.combinations(
            owned,
            size
        )
    )

    log.info(
        "[角斗场] 开始枚举5人组合，共 %s 种",
        len(combinations)
    )

    ranked = []
    unplaceable = []

    for combo in combinations:

        team = list(
            combo
        )

        # ----------------------------------------------------
        # 先判断这5个人能不能在3x3里合法摆下。
        # 不能摆的组合直接淘汰，避免最后选出高分但无法编队的队伍。
        # ----------------------------------------------------
        placement = build_placement(
            team
        )

        if placement is None:

            names = [
                c["name"]
                for c in team
            ]

            unplaceable.append(
                names
            )

            log.debug(
                "[角斗场] 组合无法合法摆位，跳过：%s",
                names
            )

            continue

        score, detail, avoid_reasons = (
            team_total_score(
                team,
                owned
            )
        )

        ranked.append(
            (
                score,
                team,
                detail,
                avoid_reasons,
                placement
            )
        )

    if not ranked:

        diag.stage(
            "角斗场·编队·选人",
            "所有%s人组合都无法合法摆位" % (size,),
            result="skip"
        )
        log.warning(
            "[角斗场] 所有%s人组合都无法合法摆位",
            size
        )

        if unplaceable:

            log.warning(
                "[角斗场] 无法摆位组合数量：%s",
                len(unplaceable)
            )

        return None

    ranked.sort(
        key=lambda item: -item[0]
    )

    (
        best_score,
        best_team,
        best_detail,
        best_avoid,
        best_placement
    ) = ranked[0]

    log.debug(
        "[角斗场] 可摆位组合评分TOP5："
    )

    for (
        score,
        team,
        detail,
        avoid_reasons,
        placement
    ) in ranked[:5]:

        names = [
            c["name"]
            for c in team
        ]

        metrics = (
            f"DPS={detail['dps']['current']:.0f} "
            f"NP={detail['np']['current']:.0f} "
            f"Heal={detail['heal']['current']:.0f} "
            f"Buff={detail['buff']['current']:.0f}"
        )

        line = (
            f"  {score:.2f} "
            f"{names} "
            f"[{metrics}] "
            f"摆位分={placement['score']:.2f}"
        )

        if avoid_reasons:

            line += (
                " 规避="
                +
                ",".join(
                    avoid_reasons
                )
            )

        log.debug(
            "[角斗场] %s",
            line
        )

    log.info(
        "[角斗场] 最优可摆位5人组合：%s",
        [
            c["name"]
            for c in best_team
        ]
    )

    log.info(
        "[角斗场] 最优组合属性：DPS=%.0f NP=%.0f Heal=%.0f Buff=%.0f",
        best_detail["dps"]["current"],
        best_detail["np"]["current"],
        best_detail["heal"]["current"],
        best_detail["buff"]["current"]
    )

    if best_avoid:

        log.warning(
            "[角斗场] 注意：最优组合仍触发规避：%s",
            ",".join(
                best_avoid
            )
        )

    return list(
        best_team
    )


# ============================================================
# TAG
# ============================================================

def calculate_tag_route(
    team
):

    scores = {
        "extra": 0.0,
        "dot": 0.0,
        "ret": 0.0,
        "aoe": 0.0
    }

    for c in team:

        tag = c.get(
            "tag",
            {}
        ) or {}

        for key in scores:

            scores[key] += float(
                tag.get(
                    key,
                    0
                )
                or
                0
            )

    # 分数高优先
    # 同分使用：
    # 额外 > 持续 > 反击 > 群体

    ordered = sorted(
        scores.keys(),
        key=lambda key: (
            -scores[key],
            jdc.JDC_TAG_PRIORITIES[
                key
            ]
        )
    )

    return (
        scores,
        ordered
    )


def save_route_plan(
    team
):
    """算 TAG 路线并写进 jdc 状态，返回 True。

    P-160 A1：队伍已经摆好（跳过清空重摆）时也要走这一步，
    否则后续「推关路线」拿不到 jdc_route_*。
    """

    scores, order = (
        calculate_tag_route(
            team
        )
    )

    jdc.jdc_route_scores = dict(
        scores
    )

    jdc.jdc_route_tags = list(
        order
    )

    jdc.jdc_route_names = [
        jdc.JDC_TAG_LABELS[
            key
        ]
        for key in order
    ]

    jdc.jdc_phase = (
        jdc.JDC_PHASE_ROUTE
    )

    jdc.save_jdc_state()

    log.info(
        "[角斗场] TAG分数：额外 extra=%.0f 持续 dot=%.0f "
        "反击 ret=%.0f 群体 aoe=%.0f",
        scores["extra"],
        scores["dot"],
        scores["ret"],
        scores["aoe"]
    )
    log.info(
        "[角斗场] 后续路线优先级：%s",
        " > ".join(
            jdc.jdc_route_names
        )
    )

    return True


# ============================================================
# buffPattern
# ============================================================

def normalize_pattern(
    pattern
):

    result = [
        [0, 0, 0],
        [0, 0, 0],
        [0, 0, 0]
    ]

    try:

        for r in range(3):

            for c in range(3):

                value = int(
                    pattern[r][c]
                )

                if value in (
                    0,
                    1,
                    2
                ):

                    result[r][c] = value

    except Exception:

        result[1][1] = 2

    if not any(
        result[r][c] == 2
        for r in range(3)
        for c in range(3)
    ):

        result[1][1] = 2

    return result


def offsets(
    character,
    value
):

    pattern = normalize_pattern(
        character.get(
            "buffPattern"
        )
    )

    result = []

    for r in range(3):

        for c in range(3):

            if pattern[r][c] == value:

                result.append(
                    (
                        r - 1,
                        c - 1
                    )
                )

    return result


# ============================================================
# 棋盘占用 / 落位（P-160）
#
# 实机标定（2026-11-24 角斗场编队页，20+ 帧）：
# 空格 mean 37.3~61.6 / std 0.9~5.5；有角色的格 mean 114.0~169.3 / std 44.1~90.9。
# 分离带（mean 70~85 或 std<20 但 mean 偏高）一律判「未知」→ 整盘不可判定。
# ============================================================

JDC_BOARD_OCCUPIED_MIN_MEAN = 85.0

JDC_BOARD_OCCUPIED_MIN_STD = 20.0

JDC_BOARD_EMPTY_MAX_MEAN = 70.0

# 取样内缩：避开格子的圆角亮边
JDC_BOARD_CELL_INSET_X = 22

JDC_BOARD_CELL_INSET_Y = 28

# P-230：锚点 = buffPattern 那张 3x3 帧的中心格，帧本身可以伸到棋盘外。
#
# 旧实现把锚点硬限在 0..2（帧中心必须落在棋盘内），等于把「加成格的相对偏移」
# 当成「角色能站的物理位置」：value-2 偏移不在中心格的 1 格角色（乌琳
# off=(-1,+1)、随想曲 off=(+1,+1)）候选格被砍到 4 个，棋盘上明明空着的格
# 永远试不到。实机 2026-11-27 22:58 第2轮：棋盘占 {1,3,4,6,7}，乌琳只剩
# {2,5} 两个候选（agent 日志里正是各拖 3 次），两格被拉黑后判「没有合法落点」。
# 放开到 -1..3：帧中心可以在棋盘外（游戏按棋盘边界裁剪加成区），角色自己的
# 占格仍必须全在棋盘内（placement_cells 的 inside() 判据不变）。
JDC_ANCHOR_MIN = -1

JDC_ANCHOR_MAX = 3

# P-230：抓取点漂移阈值（像素）。候选列表重排会让卡位整体平移几十像素，
# 超过这个距离就认为「按旧抓取点拖的那一下没抓住卡」，不计入格位被拒。
JDC_GRAB_MOVE_MIN = 8

# P-230：同一角色每轮按新抓取点重拖的上限（防止列表一直动导致无限重拖）。
JDC_GRAB_REFRESH_MAX = 2


def anchor_range():
    """锚点（3x3 帧中心）的枚举范围：-1..3，见 JDC_ANCHOR_MIN 注释。"""
    return range(
        JDC_ANCHOR_MIN,
        JDC_ANCHOR_MAX + 1
    )


def board_is_occupied(
    value
):
    """棋盘单元是否被占用。

    read_board_occupancy 返回 "occupied"/"empty"；测试与调用方也可直接给
    True/False/1/0。
    """

    if value is None:

        return False

    if isinstance(value, str):

        return value == "occupied"

    return bool(value)


def normalize_board(
    board
):
    """把任意棋盘表示归一成 9 个 bool；不是 9 格就返回 None（fail-closed）。"""

    if board is None:

        return None

    try:

        items = list(board)

    except TypeError:

        return None

    if len(items) != 9:

        return None

    return [board_is_occupied(item) for item in items]


def cell_rect(
    roi,
    row,
    column
):
    """第 (row,column) 格的矩形，与 build_grid_centers 同一套三等分。"""

    x, y, w, h = roi

    cell_w = w / 3.0
    cell_h = h / 3.0

    return (
        int(x + column * cell_w),
        int(y + row * cell_h),
        int(cell_w),
        int(cell_h)
    )


def cell_state_from_stats(
    mean,
    std
):
    """单格亮度统计 → "occupied" / "empty" / None（未知）。"""

    if mean is None or std is None:

        return None

    if (
        mean >= JDC_BOARD_OCCUPIED_MIN_MEAN
        and
        std >= JDC_BOARD_OCCUPIED_MIN_STD
    ):

        return "occupied"

    if (
        mean <= JDC_BOARD_EMPTY_MAX_MEAN
        and
        std < JDC_BOARD_OCCUPIED_MIN_STD
    ):

        return "empty"

    return None


def board_state_from_image(
    image,
    roi
):
    """截图 → 9 格占用状态；任何一格未知就返回 None（fail-closed）。"""

    try:

        import numpy as np

    except Exception:

        log.warning("[角斗场] 棋盘读占用失败：缺少 numpy")

        return None

    try:

        array = np.asarray(image)

        if array.ndim != 3 or array.shape[2] < 3:

            log.warning(
                "[角斗场] 棋盘读占用失败：截图维度异常 %s",
                getattr(array, "shape", None)
            )

            return None

        # 只取前三个通道（MaaFW 是 BGR；逐像素三通道均值即亮度）
        brightness = (
            array[:, :, :3]
            .astype("float32")
            .mean(axis=2)
        )

    except Exception as exc:

        log.warning(
            "[角斗场] 棋盘读占用失败：%s: %s",
            type(exc).__name__,
            exc
        )

        return None

    result = []

    for r in range(3):

        for c in range(3):

            x, y, w, h = cell_rect(roi, r, c)

            x0 = x + JDC_BOARD_CELL_INSET_X
            y0 = y + JDC_BOARD_CELL_INSET_Y
            x1 = x + w - JDC_BOARD_CELL_INSET_X
            y1 = y + h - JDC_BOARD_CELL_INSET_Y

            if x1 <= x0 or y1 <= y0:

                return None

            patch = brightness[y0:y1, x0:x1]

            if patch.size == 0:

                return None

            mean = float(patch.mean())
            std = float(patch.std())

            state = cell_state_from_stats(mean, std)

            if state is None:

                log.warning(
                    "[角斗场] 棋盘第%s格不可判定：mean=%.1f std=%.1f",
                    r * 3 + c + 1,
                    mean,
                    std
                )

                return None

            result.append(state)

    return result


def format_board(
    board
):
    """棋盘状态 → 3 段日志文本（人 = 占用，口 = 空，? = 未知）。"""

    marks = []

    for index in range(9):

        value = board[index] if board and index < len(board) else None

        if isinstance(value, str):

            marks.append(
                {"occupied": "人", "empty": "口"}.get(value, "?")
            )

        elif value is None:

            marks.append("?")

        else:

            marks.append("人" if value else "口")

    return " | ".join(
        "".join(marks[r * 3 + c] for c in range(3))
        for r in range(3)
    )


def read_board_occupancy(
    context,
    roi
):
    """截当前帧读 9 格占用；截图失败或有格未知都返回 None。"""

    try:

        image = screencap(context)

    except Exception as exc:

        log.warning(
            "[角斗场] 棋盘截图失败：%s: %s",
            type(exc).__name__,
            exc
        )

        return None

    return board_state_from_image(image, roi)


def placement_cells(
    character,
    anchor_r,
    anchor_c
):
    """角色落位后实际占据的 9 格下标（buffPattern 里值为 2 的格）。"""

    cells = []

    for dr, dc in offsets(character, 2):

        r = anchor_r + dr
        c = anchor_c + dc

        if not inside(r, c):

            return []

        cells.append(index_of(r, c))

    return cells


def drop_point_for_cells(
    cells,
    centers
):
    """落手点 = 占格矩形的几何中心（不是左上格）。

    实机结论（2026-11-24）：游戏按「人物中心」落位。纵向 2 格取两行交界线
    （y=323 为第 1-2 行、y=477 为第 2-3 行），横向 2 格同理取两列交界线。
    按左上格点击会随机偏上/偏下，把已经放好的角色顶掉（P-160）。
    """

    if not cells:

        return None

    xs = []
    ys = []

    for index in cells:

        if index < 0 or index >= len(centers):

            return None

        xs.append(centers[index][0])
        ys.append(centers[index][1])

    return (
        int(round(sum(xs) / float(len(xs)))),
        int(round(sum(ys) / float(len(ys))))
    )


def cells_are_free(
    board,
    cells
):
    """cells 是否全空；board 非法或 cells 为空都按「不空」处理（fail-closed）。"""

    normalized = normalize_board(board)

    if normalized is None or not cells:

        return False

    return all(not normalized[index] for index in cells)


def evicted_cells(
    board_before,
    board_after,
    keep_cells
):
    """落手前占用、落手后空掉、且不属于本次占格的格 → 被顶掉的角色。"""

    before = normalize_board(board_before)
    after = normalize_board(board_after)

    if before is None or after is None:

        return None

    keep = set(keep_cells or [])

    return [
        index
        for index in range(9)
        if before[index] and not after[index] and index not in keep
    ]


def isolated_bottom_cell(
    cells,
    occupied
):
    """占格是不是「最下排孤立单格」：单格、最后一行，左右与上方都没人占。

    P-220 实机（2026-11-26 17:22:56）：第 5 人拖进最下排空格后游戏拒绝落位
    （释放后棋盘逐像素 diff=0，同格重拖 6 轮全无效）。这类格只当最后手段用。
    """

    if len(cells) != 1:

        return False

    index = cells[0]

    if not 0 <= index < 9:

        return False

    row = index // 3
    column = index % 3

    if row != 2:

        return False

    neighbours = [
        index_of(
            row - 1,
            column
        )
    ]

    for offset_c in (-1, 1):

        if inside(row, column + offset_c):

            neighbours.append(
                index_of(
                    row,
                    column + offset_c
                )
            )

    return not any(
        occupied[neighbour]
        for neighbour in neighbours
    )


def isolated_bottom_count(
    placed,
    occupied
):
    """placed 里有多少个「最下排孤立单格」（P-220：越少越好）。"""

    return sum(
        1
        for entry in placed
        if isolated_bottom_cell(
            entry["cells"],
            occupied
        )
    )


def preferred_placement(
    isolated,
    value,
    best
):
    """新候选 (isolated, value) 是否比 best 更该选。

    P-220：「最下排孤立单格」降为最后手段——isolated 更少者优先（多格计划里
    传孤立单格个数），同等档位再比加成 value 大。best 为 None 表示还没候选。
    """

    if best is None:

        return True

    best_isolated, best_value = best

    if isolated != best_isolated:

        return isolated < best_isolated

    return value > best_value


def blocked_board(
    board,
    blocked_cells
):
    """把本轮已判「不可用」的格并进占用，供规划器避让（不改真实读数）。"""

    normalized = normalize_board(
        board
    )

    if normalized is None:

        return None

    merged = list(
        normalized
    )

    for index in blocked_cells or ():

        if 0 <= index < 9:

            merged[index] = True

    return merged


def plan_greedy(
    team,
    board
):
    """在给定棋盘占用上重排角色：面积大的先放，放不下就跳过。

    返回 [{"character","anchor_r","anchor_c","cells"}]（可能为空）。
    打分只用于挑落点：让自己的加成格盖住已放角色时加分。
    """

    occupied = normalize_board(board)

    if occupied is None:

        return []

    order = sorted(
        team,
        key=lambda c: (
            -len(offsets(c, 2)),
            -float(c.get("dps", 0))
        )
    )

    placed = []
    result = []

    for character in order:

        best = None

        # P-220：候选排序键 (isolated, gain)——最下排孤立单格降为最后手段
        best_key = None

        for r in anchor_range():

            for c in anchor_range():

                cells = placement_cells(character, r, c)

                if not cells:

                    continue

                if any(occupied[index] for index in cells):

                    continue

                gain = 0.0
                buff_cells = set()

                for dr, dc in offsets(character, 1):

                    br = r + dr
                    bc = c + dc

                    if inside(br, bc):

                        buff_cells.add(index_of(br, bc))

                for target in placed:

                    if any(
                        index in buff_cells
                        for index in target["cells"]
                    ):

                        gain += (
                            float(target["character"].get("dps", 0))
                            + 25
                        )

                isolated = isolated_bottom_cell(
                    cells,
                    occupied
                )

                if not preferred_placement(
                    isolated,
                    gain,
                    best_key
                ):

                    continue

                best_key = (
                    isolated,
                    gain
                )

                best = {
                    "anchor_r": r,
                    "anchor_c": c,
                    "cells": cells,
                    "gain": gain
                }

        if best is None:

            log.warning(
                "[角斗场] 重排：%s 在真实棋盘上没有合法落点，跳过",
                character.get("name")
            )

            continue

        for index in best["cells"]:

            occupied[index] = True

        entry = {
            "character": character,
            "anchor_r": best["anchor_r"],
            "anchor_c": best["anchor_c"],
            "cells": best["cells"]
        }

        placed.append(entry)
        result.append(entry)

    return result


def same_cell_retry_allowed(
    attempts
):
    """同格连续第 attempts 次「拖拽后棋盘无变化」是否还该原格重拖。

    P-223：拖拽偶发没抓住卡时棋盘也一格不变，旧实现把它当「游戏拒绝该格」，
    于是同格重拖的机会被永远放弃（拉 的竖 2 格在 3x3 上唯一空位被拉黑 →
    整轮无解 → 清空重来 → 900s 不收敛）。
    attempts 含本次：1、2 次原格重试，连续第 3 次才判「格位被拒」。
    """

    return (
        0 < attempts <= JDC_SAME_CELL_DRAG_RETRY_MAX
    )


def unplaceable_characters(
    team,
    board,
    blocked_cells=None
):
    """真实棋盘（含本轮拉黑格）上排不进的角色列表。"""

    merged = blocked_board(
        board,
        blocked_cells
    )

    if merged is None:

        return []

    placed = {
        entry["character"]["name"]
        for entry
        in plan_greedy(
            team,
            merged
        )
    }

    return [
        character
        for character
        in team
        if character["name"] not in placed
    ]


def substitute_plan(
    team,
    board,
    blocked_cells=None,
    pool=None,
    max_substitutions=JDC_SUBSTITUTE_MAX
):
    """排不下的角色先用「剩余候选」换人，返回 (plan, team, substitutions)。

    P-223：某角色在真实棋盘上（含本轮拉黑格）确实没有合法落点时，先在剩余
    候选里找替补换人重排，而不是直接清空整队重来。替补也排不下时原样返回
    （team 不变、substitutions 为空），由调用方决定是否清空。
    substitutions 为 [(被换下者, 换上者)]。
    """

    merged = blocked_board(
        board,
        blocked_cells
    )

    current = list(
        team
    )

    if merged is None or not current:

        return [], current, []

    substitutions = []

    available = [
        character
        for character
        in (pool or [])
        if character is not None
    ]

    for _ in range(
        max(0, int(max_substitutions))
    ):

        stuck = unplaceable_characters(
            current,
            merged
        )

        if not stuck:

            break

        used_names = {
            character["name"]
            for character
            in current
        }

        target = stuck[0]
        replaced = None

        for candidate in available:

            if candidate["name"] in used_names:

                continue

            trial = [
                candidate
                if character["name"] == target["name"]
                else character
                for character
                in current
            ]

            trial_plan = plan_greedy(
                trial,
                merged
            )

            # 替补必须能和其余角色一起排下，否则这个替补不算数。
            if len(trial_plan) == len(trial):

                replaced = candidate
                current = trial
                break

        if replaced is None:

            break

        substitutions.append(
            (
                target["name"],
                replaced["name"]
            )
        )

        available = [
            character
            for character
            in available
            if character["name"] != replaced["name"]
        ]

    plan = plan_greedy(
        current,
        merged
    )

    if len(plan) != len(current):

        return [], list(team), []

    return plan, current, substitutions


def apply_substitutions(
    team,
    substitutions,
    pool=None
):
    """把 [(被换下者, 换上者)] 应用到正式名单，保持原有顺序。"""

    by_name = {
        character["name"]: character
        for character
        in (pool or [])
        if character is not None
    }

    replace = {}

    for old_name, new_name in substitutions or ():

        candidate = by_name.get(
            new_name
        )

        if candidate is not None:

            replace[old_name] = candidate

    result = [
        replace.get(
            character["name"],
            character
        )
        for character
        in team
    ]

    present = {
        character["name"]
        for character
        in result
    }

    for _old_name, new_name in substitutions or ():

        if new_name in present:

            continue

        candidate = by_name.get(
            new_name
        )

        if candidate is not None:

            result.append(
                candidate
            )
            present.add(
                new_name
            )

    return result


def inside(
    r,
    c
):

    return (
        0 <= r < 3
        and
        0 <= c < 3
    )


def index_of(
    r,
    c
):

    return (
        r * 3 + c
    )


def build_placement(
    team,
    board=None
):
    """DFS 枚举 3x3 落位，返回 {"score","placed"} 或 None。

    P-160 三处口径：
    - 排序按「占格面积降序、dps 降序」：多格角色先放、单格后放，
      否则单格先占满会把多格角色逼到没有合法落点。
    - board 可传入当前实机占用（9 格，见 normalize_board）：重排从真实
      棋盘起步，而不是从「空盘」假设起步。
    - placed 里的 cells 是 9 格下标；落手点由调用方按「占格矩形中心」
      换算（drop_point_for_cells），不按左上格。
    """

    order = sorted(
        team,
        key=lambda c: (
            -len(
                offsets(
                    c,
                    2
                )
            ),
            -float(
                c.get(
                    "dps",
                    0
                )
            )
        )
    )

    occupied = [
        None
    ] * 9

    fixed = normalize_board(
        board
    )

    if fixed is not None:

        for index in range(9):

            if fixed[index]:

                occupied[index] = "已占"

    placed = []

    best = None

    # P-220：叶子候选排序键 (孤立单格个数, 加成得分)
    best_key = None

    def can_place(
        character,
        anchor_r,
        anchor_c
    ):

        cells = []

        for dr, dc in offsets(
            character,
            2
        ):

            r = anchor_r + dr
            c = anchor_c + dc

            if not inside(
                r,
                c
            ):

                return None

            index = index_of(
                r,
                c
            )

            if occupied[
                index
            ] is not None:

                return None

            cells.append(
                index
            )

        return cells

    def score():

        value = 0.0

        for source in placed:

            buff_cells = set()

            for dr, dc in offsets(
                source[
                    "character"
                ],
                1
            ):

                r = (
                    source[
                        "anchor_r"
                    ]
                    +
                    dr
                )

                c = (
                    source[
                        "anchor_c"
                    ]
                    +
                    dc
                )

                if inside(
                    r,
                    c
                ):

                    buff_cells.add(
                        index_of(
                            r,
                            c
                        )
                    )

            for target in placed:

                if target is source:
                    continue

                if any(
                    cell in buff_cells
                    for cell
                    in target[
                        "cells"
                    ]
                ):

                    value += (
                        float(
                            target[
                                "character"
                            ].get(
                                "dps",
                                0
                            )
                        )
                        +
                        25
                    )

                    value *= (
                        1
                        +
                        float(
                            source[
                                "character"
                            ].get(
                                "buff",
                                0
                            )
                        )
                        /
                        200
                    )

        return value

    def dfs(
        i
    ):

        nonlocal best
        nonlocal best_key

        if i >= len(order):

            current_score = (
                score()
            )

            # P-220：优先避开「最下排孤立单格」，同档再比加成得分
            isolated = isolated_bottom_count(
                placed,
                occupied
            )

            if not preferred_placement(
                isolated,
                current_score,
                best_key
            ):

                return

            best_key = (
                isolated,
                current_score
            )

            best = {
                    "score": (
                        current_score
                    ),

                    "placed": [
                        {
                            "character": p[
                                "character"
                            ],

                            "anchor_r": p[
                                "anchor_r"
                            ],

                            "anchor_c": p[
                                "anchor_c"
                            ],

                            "cells": list(
                                p[
                                    "cells"
                                ]
                            )
                        }

                        for p in placed
                    ]
                }

            return

        character = order[
            i
        ]

        for r in anchor_range():

            for c in anchor_range():

                cells = can_place(
                    character,
                    r,
                    c
                )

                if cells is None:
                    continue

                for cell in cells:

                    occupied[
                        cell
                    ] = (
                        character[
                            "name"
                        ]
                    )

                placed.append(
                    {
                        "character": character,
                        "anchor_r": r,
                        "anchor_c": c,
                        "cells": cells
                    }
                )

                dfs(
                    i + 1
                )

                placed.pop()

                for cell in cells:

                    occupied[
                        cell
                    ] = None

    dfs(0)

    return best


def get_drag_cell_index(
    character,
    anchor_r,
    anchor_c
):

    pattern = normalize_pattern(
        character.get(
            "buffPattern"
        )
    )

    for r in range(3):

        for c in range(3):

            if pattern[r][c] != 2:
                continue

            target_r = (
                anchor_r
                +
                r
                -
                1
            )

            target_c = (
                anchor_c
                +
                c
                -
                1
            )

            if inside(
                target_r,
                target_c
            ):

                return index_of(
                    target_r,
                    target_c
                )

    return index_of(
        anchor_r,
        anchor_c
    )


# ============================================================
# UI
# ============================================================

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


def save_frame(
    context,
    tag
):

    # 极端分支取证：文件名带秒级时间戳，不覆盖旧帧。
    try:

        FRAME_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        image = screencap(
            context
        )

        path = FRAME_DIR / (
            f"{tag}_"
            f"{time.strftime('%Y%m%d_%H%M%S')}.png"
        )

        try:

            import cv2

            cv2.imwrite(
                str(path),
                image
            )

        except Exception:

            from PIL import Image

            Image.fromarray(
                image[:, :, ::-1]
            ).save(
                path
            )

        log.info(
            "[角斗场] 已留帧：%s",
            path
        )

        return path

    except Exception as exc:

        log.error(
            "[角斗场] 留帧失败：%s: %s",
            type(exc).__name__,
            exc
        )

        return None


def rect_center(
    rect
):

    x, y, w, h = rect

    return (
        int(
            x + w / 2
        ),
        int(
            y + h / 2
        )
    )


def build_grid_centers(
    roi
):

    x, y, w, h = roi

    cell_w = w / 3
    cell_h = h / 3

    result = []

    for r in range(3):

        for c in range(3):

            result.append(
                (
                    int(
                        x
                        +
                        c
                        *
                        cell_w
                        +
                        cell_w
                        /
                        2
                    ),

                    int(
                        y
                        +
                        r
                        *
                        cell_h
                        +
                        cell_h
                        /
                        2
                    )
                )
            )

    return result


def build_character_slots(
    roi
):

    x, y, w, h = roi

    used_h = (
        h
        *
        JDC_CHARACTER_GRID_HEIGHT_RATIO
    )

    card_w = w / 3

    card_h = (
        used_h
        /
        2
    )

    result = []

    for r in range(2):

        for c in range(3):

            card_x = (
                x
                +
                c
                *
                card_w
            )

            card_y = (
                y
                +
                r
                *
                card_h
            )

            result.append(
                {
                    "drag_point": (
                        int(
                            card_x
                            +
                            card_w
                            /
                            2
                        ),

                        int(
                            card_y
                            +
                            card_h
                            /
                            2
                        )
                    ),

                    "name_roi": [
                        int(card_x),

                        int(
                            card_y
                            +
                            card_h
                            *
                            JDC_CHARACTER_NAME_BAND_START
                        ),

                        int(card_w),

                        int(
                            card_h
                            *
                            JDC_CHARACTER_NAME_BAND_HEIGHT
                        )
                    ]
                }
            )

    return result


def scan_candidate_slots(
    context,
    image,
    roi
):

    # 逐格 OCR，保留未入库角色的原始文本：
    # 判断「候选区有几格有卡」不能只数匹配到的角色。
    result = []

    for slot in build_character_slots(
        roi
    ):

        raw, box = (
            jdc.ocr_character_name_box(
                context,
                image,
                slot[
                    "name_roi"
                ]
            )
        )

        raw = raw or ""

        result.append(
            {
                "raw": raw,

                "name": (
                    jdc.match_character_name(
                        raw
                    )
                    if raw
                    else None
                ),

                "box": box,

                "slot": slot
            }
        )

    return result


def scan_character_list(
    context,
    image,
    roi
):

    result = {}

    for item in scan_candidate_slots(
        context,
        image,
        roi
    ):

        name = item[
            "name"
        ]

        if name is None:
            continue

        box = item[
            "box"
        ]

        # 拖拽起点取该帧 OCR 名字框中心；
        # 名字框缺失时才退回槽位中心。
        if box:

            drag_point = (
                int(
                    box[0]
                    +
                    box[2]
                    /
                    2
                ),

                int(
                    box[1]
                    +
                    box[3]
                    /
                    2
                )
            )

        else:

            drag_point = (
                item[
                    "slot"
                ][
                    "drag_point"
                ]
            )

        result[name] = {
            "drag_point": drag_point,
            "box": box
        }

    return result


def list_signature(
    visible
):

    return tuple(
        sorted(
            (
                name,
                int(
                    item[
                        "drag_point"
                    ][0]
                    /
                    8
                ),
                int(
                    item[
                        "drag_point"
                    ][1]
                    /
                    8
                )
            )
            for name, item
            in visible.items()
        )
    )


def candidate_signature(
    slots
):

    # 只关心「哪一格有卡、是不是同一张」：
    # 未入库角色只保留占位，避免 OCR 抖动被当成列表还在变。
    return tuple(
        (
            item["name"] or "",
            1 if item["raw"] else 0
        )
        for item
        in slots
    )


def scan_character_list_settled(
    context,
    roi,
    timeout=JDC_LIST_SETTLE_TIMEOUT
):
    """
    连续两次单帧扫描一致才返回。

    游戏在拖拽落位后会异步删卡并重排候选列表，
    重排动画期间按下拖拽会落空，所以动作前必须先确认列表已稳定。
    """

    deadline = (
        time.monotonic()
        +
        timeout
    )

    visible = (
        scan_character_list(
            context,
            screencap(
                context
            ),
            roi
        )
    )

    while True:

        if (
            time.monotonic()
            >=
            deadline
        ):

            log.warning(
                "[角斗场] 候选列表在 %.1fs 内未稳定，按当前帧继续",
                timeout
            )

            return visible

        time.sleep(
            JDC_LIST_POLL_INTERVAL
        )

        again = (
            scan_character_list(
                context,
                screencap(
                    context
                ),
                roi
            )
        )

        if (
            list_signature(
                again
            )
            ==
            list_signature(
                visible
            )
        ):

            return again

        visible = again


def wait_character_gone(
    context,
    roi,
    name,
    timeout=JDC_DRAG_CONFIRM_TIMEOUT
):
    """
    等待该角色从候选列表消失。

    返回 (是否消失, 最近一次扫描结果)。
    """

    deadline = (
        time.monotonic()
        +
        timeout
    )

    while True:

        visible = (
            scan_character_list(
                context,
                screencap(
                    context
                ),
                roi
            )
        )

        if name not in visible:

            return True, visible

        if (
            time.monotonic()
            >=
            deadline
        ):

            return False, visible

        time.sleep(
            JDC_LIST_POLL_INTERVAL
        )


# 编队页左上角「上阵：N/M」的读数区域
# P-220：旧 [20,155,240,45] 下沿 200 把「/5」切掉（实机帧 2026.11.26-17.26.17
# 里「上阵: 4/5」文字 bbox 是 x47-145 / y167-194），容量读数恒 None。右扩下扩。
JDC_TEAM_COUNT_ROI = [
    30,
    158,
    158,
    56
]

_JDC_TEAM_COUNT_RE = re.compile(
    r"上阵\s*[：:]?\s*(\d+)\s*(?:[/／]\s*(\d+))?"
)

# P-220：OCR 偶尔把容量「/5」拆成单独一框
_JDC_TEAM_COUNT_SPLIT_RE = re.compile(
    r"^\s*[/／]\s*(\d+)\s*$"
)


def parse_team_count(
    texts
):
    """从 OCR 文本里解析 (上阵, 容量)。

    P-220：先找带容量的框（"上阵: 4/5" 或 "上阵: 4／5"）；再把所有框拼成一行
    兜住 OCR 把 "上阵: 4" 和 "/5" 拆成两个框的情况；都读不到容量才退成
    (N, None)——调用方仍按「容量未知」处理，不改成完成判据。

    texts 为空或都不匹配返回 (None, None)。
    """

    for text in texts:

        matched = _JDC_TEAM_COUNT_RE.search(
            text
        )

        if not matched:

            continue

        total = matched.group(2)

        if total:

            return (
                int(
                    matched.group(1)
                ),

                int(
                    total
                )
            )

    joined = " ".join(
        text
        for text in texts
        if text
    )

    for matched in _JDC_TEAM_COUNT_RE.finditer(
        joined
    ):

        total = matched.group(2)

        if not total:

            continue

        return (
            int(
                matched.group(1)
            ),

            int(
                total
            )
        )

    count = None

    for text in texts:

        matched = _JDC_TEAM_COUNT_RE.search(
            text
        )

        if not matched:

            continue

        count = int(
            matched.group(1)
        )

        break

    if count is None:

        return None, None

    # 容量被 OCR 拆成单独一框（"/5"）时，在别的框里捞回来
    for text in texts:

        matched = _JDC_TEAM_COUNT_SPLIT_RE.search(
            text
        )

        if not matched:

            continue

        return (
            count,
            int(
                matched.group(1)
            )
        )

    return count, None


def read_team_count(
    context
):
    """读「上阵：N/M」，返回 (N, M)；读不到返回 (None, None)。

    2026-11-20 实机：拖拽落位原先只靠「角色名从候选列表消失」确认，
    列表重排/名字 OCR 抖动时会误报离场（.tmp/jdc_verify/full-20261120-005155
    里 5 次全报离场、实际只上阵 3 人）。上阵计数是直接状态量，改用它。
    """

    detail = (
        context.run_recognition(
            "角斗场_角色OCR",
            screencap(
                context
            ),
            pipeline_override={
                "角斗场_角色OCR": {
                    "recognition": "OCR",
                    "expected": ".+",
                    "roi": JDC_TEAM_COUNT_ROI
                }
            }
        )
    )

    texts = []

    for item in (
        getattr(
            detail,
            "all",
            None
        )
        or
        []
    ):

        text = getattr(
            item,
            "text",
            None
        )

        if text:

            texts.append(
                text
            )

    best_text = jdc.extract_ocr_text(
        detail
    )

    if (
        best_text
        and
        best_text not in texts
    ):

        texts.append(
            best_text
        )

    count, capacity = parse_team_count(
        texts
    )

    if count is not None:

        return count, capacity

    if texts:

        # 结构化判据读数（只进 task_steps.jsonl）：记下「读到了什么」。
        diag.judge(
            "上阵计数OCR",
            expect="匹配「上阵 N/M」",
            actual=texts,
            ok=False
        )
        log.warning(
            "[角斗场] 上阵计数解析失败：%s",
            texts
        )

    return None, None


def wait_team_count_grow(
    context,
    before,
    timeout=JDC_DRAG_CONFIRM_TIMEOUT
):
    """等「上阵」读数比 before 大，返回 (是否增加, 当前读数, 上限)。"""

    deadline = (
        time.monotonic()
        +
        timeout
    )

    while True:

        current, cap = (
            read_team_count(
                context
            )
        )

        if (
            before is not None
            and
            current is not None
            and
            current > before
        ):

            return True, current, cap

        if (
            time.monotonic()
            >=
            deadline
        ):

            return False, current, cap

        time.sleep(
            JDC_LIST_POLL_INTERVAL
        )


def is_team_cleared(
    count_now,
    signature,
    previous
):
    """上阵=0 且候选区签名两帧稳定。候选数量不参与判定。"""

    return (
        count_now == 0
        and
        signature is not None
        and
        signature == previous
    )


def team_complete(
    count,
    cap
):
    """编队完成判据：上阵计数与容量都必须读到，且 count >= cap。"""

    return (
        count is not None
        and
        cap is not None
        and
        count >= cap
    )


def team_at_target(
    count,
    cap,
    target=None
):
    """上阵人数是否已到目标：容量读得到按容量判，读不到按目标人数判。

    2026-11-25 实机：「上阵：5/5」的右半边常被 OCR 丢掉（读成 5/None）。
    旧判据只看 team_complete ⇒ 每轮都判「编队不符合」→ 清空重摆 6 次后放弃，
    用户看到的就是「上阵 5/5 了还清空队伍、反复拖列表」。
    team_complete 保持 fail-closed（cap 未知不许冒充满员），本函数只用于
    「还要不要清空重摆」这个决策。
    """

    if count is None:

        return False

    if cap is not None:

        return count >= cap

    if target is None:

        return False

    return count >= target


def plan_board_cells(
    placement
):
    """摆位方案占用的 9 格下标（多格角色按实际占格展开）。"""

    if not placement:

        return []

    cells = set()

    for item in placement.get(
        "placed"
    ) or ():

        for index in placement_cells(
            item["character"],
            item["anchor_r"],
            item["anchor_c"]
        ):

            cells.add(
                index
            )

    return sorted(
        cells
    )


def board_occupied_cells(
    board
):
    """棋盘已占用的格下标；board 非法返回 None。"""

    normalized = normalize_board(
        board
    )

    if normalized is None:

        return None

    return [
        index
        for index in range(9)
        if normalized[index]
    ]


def team_already_as_planned(
    context,
    list_roi,
    formation_roi,
    size=JDC_TEAM_SIZE
):
    """P-160 A1：队伍满员且棋盘占格与本次计划一致 → (True, 计划5人)。

    返回 (state, team)：
    - True  → 已经在位、本轮可以完全不动；
    - False → 明确不一致（棋盘有占格但和计划不同），要清空重摆；
    - None  → 判不了（棋盘/名单/摆位任一缺失），调用方按原路清空重摆。

    只比占格几何：棋盘上不显示角色名，拿不到「谁在场上」，
    因此几何相同但角色不同时这里也会判成一致（已知局限，见 P-160 台账）。
    """

    board = read_board_occupancy(
        context,
        formation_roi
    )

    if board is None:

        return None, None

    occupied = board_occupied_cells(
        board
    )

    if not occupied:

        return False, None

    visible = scan_character_list_settled(
        context,
        list_roi
    )

    owned = []

    for name in visible:

        character = jdc.find_character(
            name
        )

        if character is not None:

            owned.append(
                character
            )

    if len(owned) < size:

        return None, None

    team = build_final_team(
        owned,
        size
    )

    if not team:

        return None, None

    placement = build_placement(
        team
    )

    if placement is None:

        return None, None

    planned = plan_board_cells(
        placement
    )

    if not planned:

        return None, None

    if planned == occupied:

        return True, team

    return False, None


# P-230：一次 action 调用里只做一次失败收尾（内层带精确原因的调用优先）。
JDC_CLEANUP_STATE = {
    "done": False
}


def cleanup_after_failure(
    context,
    reason
):
    """P-230：编队失败必须有明确收尾，不能把界面留在编队页/地图页/详情面板。

    实机 1.0.6（2026-11-27 22:59:46）编队失败后界面停在地图页 + 关卡详情面板
    带红色「确定」；紧接着两次「角斗场_进入配置」在 首页_出击 上干等 20s
    reco_timeout（23:00:26 / 23:01:22），用户观感是角斗场整条链路彻底不能用。
    失败的是编队流程，界面必须回到可重入状态：统一回主页。
    """

    if JDC_CLEANUP_STATE.get(
        "done"
    ):

        log.info(
            "[角斗场] 失败收尾已做过，跳过重复回主页（%s）",
            reason
        )

        return True

    JDC_CLEANUP_STATE["done"] = True

    diag.stage(
        "角斗场·编队收尾",
        "编队失败后回主页（原因：%s）" % (reason,)
    )

    try:

        ok = jdc.escape_to_home(
            context,
            reason=reason
        )

    except Exception as e:

        log.warning(
            "[角斗场] 编队失败收尾回主页异常：%s",
            repr(e)
        )
        diag.notify(
            "角斗场 编队失败收尾回主页异常：%s" % (repr(e),),
            level="warn"
        )

        return False

    if ok:

        log.info(
            "[角斗场] 编队失败收尾：界面已回主页（%s）",
            reason
        )
        diag.notify(
            "角斗场 编队失败，已回到主页（原因：%s）" % (reason,),
            level="info"
        )

        return True

    frame = save_frame(
        context,
        "cleanup_failed"
    )

    log.warning(
        "[角斗场] 编队失败收尾：回不到主页（%s），已留帧（%s）",
        reason,
        frame
    )
    diag.notify(
        "角斗场 编队失败后回不到主页（原因：%s），界面可能停在编队/地图/详情页"
        % (reason,),
        level="warn"
    )

    return False


def clear_team(
    context,
    roi,
    list_roi,
    timeout=JDC_LIST_SETTLE_TIMEOUT
):
    """
    点清空队伍，等上阵=0 且候选区签名两帧稳定。

    清空判据只看上阵=0 + 签名稳定；容量仅日志。
    候选区有卡格数可少于容量（池不足时最多只有池内张数），
    不拿它当期望，避免判据跟着当前状态漂移。
    """

    x, y = rect_center(
        roi
    )

    diag.stage(
        "角斗场·清空队伍",
        "点击清空队伍，等上阵=0 且候选区两帧稳定"
    )
    log.info(
        "[角斗场] 清空队伍"
    )

    context.tasker.controller.post_click(
        x,
        y
    ).wait()

    # 2x3 候选网格容量，只用于日志；
    # 池不足 6 人时候选区有卡格数会小于它。
    slot_capacity = len(
        build_character_slots(
            list_roi
        )
    )

    deadline = (
        time.monotonic()
        +
        timeout
    )

    previous = None

    while True:

        slots = (
            scan_candidate_slots(
                context,
                screencap(
                    context
                ),
                list_roi
            )
        )

        filled = sum(
            1
            for item
            in slots
            if item["raw"]
        )

        signature = (
            candidate_signature(
                slots
            )
        )

        count_now, _ = (
            read_team_count(
                context
            )
        )

        if count_now is None:

            # 计数读不到 → 紧接重读一次（不加延时）
            count_now, _ = (
                read_team_count(
                    context
                )
            )

        if (
            is_team_cleared(
                count_now,
                signature,
                previous
            )
        ):

            diag.done(
                "角斗场·清空队伍",
                "清空完成：上阵=%s，候选区 %s/%s 格有卡（容量仅日志）"
                % (count_now, filled, slot_capacity)
            )
            log.info(
                "[角斗场] 清空完成，候选区 %s/%s 格有卡（容量仅日志），上阵=%s",
                filled,
                slot_capacity,
                count_now
            )

            return True

        if count_now is None:

            # fail-closed：计数读不到就不能判定已清空
            frame = save_frame(
                context,
                "clear_unreadable"
            )

            # §24：动作返回 False 之前必须 diag.fail；帧指向这次留帧。
            diag.fail(
                "清空队伍",
                actual="上阵计数两次都读不到，清空不可判定",
                expect="读到「上阵 0/M」且候选区两帧稳定",
                frame=frame
            )
            log.warning(
                "[角斗场] 上阵计数读不到，清空不可判定（fail-closed）"
            )

            return False

        if (
            time.monotonic()
            >=
            deadline
        ):

            actual = (
                "候选区 %s/%s 格有卡（容量仅日志），上阵=%s"
                % (filled, slot_capacity, count_now)
            )
            diag.fail(
                "清空队伍",
                actual="超时 %.1fs 仍未清空：%s" % (timeout, actual),
                expect="上阵=0 且候选区签名两帧稳定"
            )
            log.warning(
                "[角斗场] 清空未完成（超时 %.1fs）：%s",
                timeout,
                actual
            )

            return False

        previous = signature

        time.sleep(
            JDC_LIST_POLL_INTERVAL
        )


# ============================================================
# Action
# ============================================================

class JdcBuildTeam(
    CustomAction
):

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        # P-230：编队失败必须有明确收尾——run() 里有 13 条失败出口，
        # 在这里统一兜住，失败就把界面带回主页，绝不留在编队页/地图页/详情面板
        # （1.0.6 实机就是失败后留在地图页+「确定」面板，后面两次进入配置直接
        # 在 首页_出击 上 reco_timeout）。
        JDC_CLEANUP_STATE["done"] = False

        try:

            ok = self._run_action(
                context,
                argv
            )

        except Exception as e:

            log.error(
                "[角斗场] 编队外层异常：%s",
                repr(e)
            )
            cleanup_after_failure(
                context,
                "编队外层异常：%s" % (repr(e),)
            )

            raise

        if not ok:

            cleanup_after_failure(
                context,
                "编队失败（明细见上方 fail 判据与失败帧）"
            )

        return ok

    def _run_action(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        try:

            diag.stage(
                "角斗场·编队",
                "jdc_build_team 开始"
            )
            log.info(
                "[角斗场] jdc_build_team 开始"
            )

            # Agent重启以后恢复
            jdc.load_jdc_state()

            param = json.loads(
                argv.custom_action_param
            )

            list_roi = param[
                "character_list_roi"
            ]

            formation_roi = param[
                "formation_roi"
            ]

            clear_roi = param.get(
                "clear_team_roi",
                [
                    51,
                    554,
                    80,
                    68
                ]
            )

            # P-220：拖入/调站位是「长按拖拽」，600ms 会被游戏当成快速划动。
            # docs/coords.md「拖入/调站位必须长按 3000」；取 2000ms 兼顾
            # 前 4 人已验证可用的手势与整轮耗时。
            swipe_duration = int(
                param.get(
                    "swipe_duration",
                    2000
                )
            )

            # =================================================
            # 编队前确保队伍已清空
            #
            # 管道里的「清空队伍」点击可能被吞：2026-11-20 07:18 实机
            # 点击后仍停在 5/5，候选只剩 3 张，随后被误判「不足5人」。
            # 这里按「上阵 N/M」计数补一次清空并复核。
            # =================================================

            count_now, cap_now = (
                read_team_count(
                    context
                )
            )

            # =================================================
            # P-160 A1（用户口径）：队伍已满员、且棋盘占格与本次计划
            # 一致时不动队伍。否则每轮都先把一整队清空重摆，
            # 一旦后面某步读不到就会把好队白清掉。
            # =================================================

            if team_at_target(
                count_now,
                cap_now,
                JDC_TEAM_SIZE
            ):

                ready, planned_team = (
                    team_already_as_planned(
                        context,
                        list_roi,
                        formation_roi
                    )
                )

                if ready:

                    diag.done(
                        "角斗场·编队",
                        "上阵=%s/%s 且摆位与本次计划一致，本轮不动作"
                        % (count_now, cap_now)
                    )
                    log.info(
                        "[角斗场] 上阵=%s/%s 且摆位与计划一致，跳过清空重摆",
                        count_now,
                        cap_now
                    )

                    return save_route_plan(
                        planned_team
                    )

                log.info(
                    "[角斗场] 上阵=%s/%s，但摆位与计划%s，改走清空重摆",
                    count_now,
                    cap_now,
                    "读不到可比" if ready is None else "不一致"
                )

            if count_now is None or count_now > 0:

                if count_now is not None:

                    log.info(
                        "[角斗场] 编队前上阵=%s，先清空队伍",
                        count_now
                    )

                if not clear_team(
                    context,
                    clear_roi,
                    list_roi
                ):

                    frame = save_frame(
                        context,
                        "clear_failed"
                    )

                    diag.fail(
                        "编队前清空队伍",
                        actual="点清空后上阵未归零或计数读不到，放弃本次编队",
                        expect="清空后上阵=0 且候选区两帧稳定",
                        step="角斗场·编队",
                        frame=frame
                    )
                    log.warning(
                        "[角斗场] 编队前清空失败，放弃本次编队"
                    )
                    diag.notify(
                        "角斗场 编队前清空队伍失败，本轮放弃编队"
                        "（上阵未归零或计数读不到，详见 agent 日志）",
                        level="warn"
                    )

                    return False

            # =================================================
            # OCR完整角色
            # =================================================

            visible = (
                scan_character_list_settled(
                    context,
                    list_roi
                )
            )

            log.info(
                "[角斗场] 当前角色：%s",
                list(
                    visible.keys()
                )
            )

            # 当前可见集合就是本次选人范围：
            # 候选区可少于容量（池不足 6 人时最多只有池内张数），
            # 编队人数检查在下面「当前可见角色不足5人」分支，
            # 不做全局滚动搜索，避免把重排竞态再引回来。
            visible_owned = []

            for name in visible:

                c = jdc.find_character(
                    name
                )

                if c is not None:

                    visible_owned.append(
                        c
                    )

            # 同步进全局池只用于后续轮次与状态记录，
            # 不参与本次选人。
            sync_owned_characters(
                visible_owned
            )

            log.info(
                "[角斗场] 完整已获得角色池：%s",
                [
                    c["name"]
                    for c
                    in jdc.jdc_preliminary
                ]
            )

            if len(visible_owned) < 5:

                frame = save_frame(
                    context,
                    "visible_lt5"
                )

                diag.fail(
                    "可见角色数",
                    actual="当前可见角色不足5人：%s" % (len(visible_owned),),
                    expect="可见候选区至少 5 名已获得角色",
                    step="角斗场·编队",
                    frame=frame
                )
                log.warning(
                    "[角斗场] 当前可见角色不足5人：%s，不编队",
                    len(visible_owned)
                )
                diag.notify(
                    "角斗场 当前可见角色不足5人（%s 人），本轮不编队；"
                    "候选列表可能没刷全，或角色池不足5人" % (len(visible_owned),),
                    level="warn"
                )

                return False

            owned = visible_owned

            jdc.jdc_phase = (
                jdc.JDC_PHASE_BUILD_TEAM
            )

            jdc.save_jdc_state()

            # =================================================
            # 最终5人
            # =================================================

            final_team = (
                build_final_team(
                    owned,
                    5
                )
            )

            if not final_team:

                diag.fail(
                    "5人组合摆位",
                    actual="枚举完所有5人组合，没有任何一组能合法摆位",
                    expect="至少一组5人组合可摆位",
                    step="角斗场·编队"
                )
                log.warning(
                    "[角斗场] 没有找到可合法摆位的5人组合"
                )
                diag.notify(
                    "角斗场 没有找到可合法摆位的5人组合，本轮编队失败",
                    level="warn"
                )

                return False

            jdc.jdc_final_team = list(
                final_team
            )

            owned_names = {
                c["name"]
                for c in owned
            }

            final_names = {
                c["name"]
                for c
                in final_team
            }

            remaining = (
                owned_names
                -
                final_names
            )

            log.info(
                "[角斗场] 最终5人：%s",
                [
                    c["name"]
                    for c
                    in final_team
                ]
            )

            log.info(
                "[角斗场] 剩余：%s",
                list(
                    remaining
                )
            )

            # =================================================
            # 摆位
            # =================================================

            placement = (
                build_placement(
                    final_team
                )
            )

            if placement is None:

                diag.fail(
                    "5人组合摆位",
                    actual="已筛出可摆位组合，重新计算摆位却返回 None",
                    expect="build_placement 对已筛出的组合返回摆位方案",
                    step="角斗场·编队"
                )
                log.error(
                    "[角斗场] 异常：已筛选为可摆位组合，但再次计算摆位失败"
                )
                diag.notify(
                    "角斗场 内部异常：已筛出的可摆位组合重算摆位失败，"
                    "本轮编队失败（需按日志排查）",
                    level="err"
                )

                return False

            centers = (
                build_grid_centers(
                    formation_roi
                )
            )

            # 名义摆位计划：每次落手前都拿实机棋盘复核，绝不直接照计划点。
            base_plan = []

            for p in placement[
                "placed"
            ]:

                c = p[
                    "character"
                ]

                cells = placement_cells(
                    c,
                    p[
                        "anchor_r"
                    ],
                    p[
                        "anchor_c"
                    ]
                )

                base_plan.append(
                    {
                        "character": c,
                        "anchor_r": p["anchor_r"],
                        "anchor_c": p["anchor_c"],
                        "cells": cells
                    }
                )

                log.info(
                    "[角斗场] 摆位：%s → 格%s（落手点 %s）",
                    c["name"],
                    [index + 1 for index in cells],
                    drop_point_for_cells(
                        cells,
                        centers
                    )
                )

            # =================================================
            # 重编循环
            # =================================================

            retry = 0

            # P-223：本轮拉黑格按「轮」清零——上一轮被拒的格在下一轮重新参与
            # 规划（否则竖 2 格角色唯一空位被拉黑后整轮必然无解）。
            blocked_cells = set()

            # P-223：清空整队重来的次数（最后手段，达上限显式失败）。
            clear_restarts = 0

            # P-223：本轮已被换下的角色，不再放回替补池（避免 A→B→A 来回换）。
            substituted_out = set()

            while True:

                retry += 1

                if blocked_cells:

                    log.info(
                        "[角斗场] 第%s次编队：本轮拉黑格已清零（上一轮拉黑 %s）",
                        retry,
                        [
                            index + 1
                            for index
                            in sorted(blocked_cells)
                        ]
                    )

                    blocked_cells = set()

                log.info(
                    "[角斗场] 第%s次编队",
                    retry
                )

                if retry > 1:

                    # P-160：清空前先读一次上阵数。
                    # ①读不到 → 不可判定，不点清空，直接收手（fail-closed）；
                    # ②已经是 0 → 再点清空是白点，还可能点到别处，直接重摆。
                    count_pre, _cap_pre = read_team_count(context)

                    if count_pre is None:

                        # 读数不全 → 紧接重读一次（不加延时）
                        count_pre, _cap_pre = read_team_count(
                            context
                        )

                    if count_pre is None:

                        pre_frame = save_frame(
                            context,
                            "retry_clear_unreadable"
                        )
                        diag.fail(
                            "重编前清空队伍",
                            actual="上阵计数两次都读不到，清空不可判定",
                            expect="先读到「上阵 N/M」再决定是否点清空",
                            step="角斗场·编队",
                            frame=pre_frame
                        )
                        log.warning(
                            "[角斗场] 第%s次编队前读不到上阵计数，"
                            "不点清空，本轮放弃",
                            retry
                        )
                        diag.notify(
                            "角斗场 第%s次编队前上阵计数读不到，"
                            "不点清空（fail-closed）" % (retry,),
                            level="warn"
                        )

                        return False

                    if count_pre == 0:

                        log.info(
                            "[角斗场] 第%s次编队前上阵已是 0，"
                            "不再点清空",
                            retry
                        )

                    else:

                        # P-223：清空整队重来是最后手段：先计数，达上限即显式
                        # 失败，不再无限次「清空重来」。
                        clear_restarts += 1

                        if (
                            JDC_CLEAR_RESTART_MAX > 0
                            and
                            clear_restarts
                            >
                            JDC_CLEAR_RESTART_MAX
                        ):

                            diag.fail(
                                "编队清空重来",
                                actual="清空重来 %s 次仍编不出目标队伍"
                                % (clear_restarts - 1,),
                                expect="清空重来不超过 %s 次即编出队伍"
                                % (JDC_CLEAR_RESTART_MAX,),
                                step="角斗场·编队"
                            )
                            log.warning(
                                "[角斗场] 清空重来已达上限 %s 次，放弃本轮编队",
                                JDC_CLEAR_RESTART_MAX
                            )
                            diag.notify(
                                "角斗场 清空重来已达上限（%s 次），"
                                "本轮编队失败"
                                % (JDC_CLEAR_RESTART_MAX,),
                                level="warn"
                            )

                            return False

                        log.info(
                            "[角斗场] 清空重来计数：第%s/%s次",
                            clear_restarts,
                            JDC_CLEAR_RESTART_MAX
                        )

                    if count_pre != 0 and not clear_team(
                        context,
                        clear_roi,
                        list_roi
                    ):

                        log.warning(
                            "[角斗场] 第%s次编队前清空失败，本轮放弃",
                            retry
                        )

                        if (
                            JDC_BUILD_MAX_RETRY > 0
                            and
                            retry >=
                            JDC_BUILD_MAX_RETRY
                        ):

                            diag.fail(
                                "编队重试",
                                actual="第%s次编队前清空失败，已达重试上限 %s"
                                % (retry, JDC_BUILD_MAX_RETRY),
                                expect="重编前清空队伍成功",
                                step="角斗场·编队"
                            )
                            diag.notify(
                                "角斗场 编队重试已达上限（%s 次），"
                                "最后因重编前清空失败放弃"
                                % (JDC_BUILD_MAX_RETRY,),
                                level="warn"
                            )

                            return False

                        continue

                failed = False

                # P-160：本轮从名义计划起步；每次落手前按实机棋盘复核，
                # 计划被打穿就在真实棋盘上重排（次数上限见 JDC_PLACEMENT_REPLAN_MAX）。
                replans = 0

                plan = list(
                    base_plan
                )

                # P-160：计划只是名义值，真实占用以这一轮开局时的棋盘为准。
                # 开局棋盘非空（残留 / 上一轮没清干净）时按真实占用重新摆位，
                # 否则基线计划可能把人往别人已经占着的格上放。
                board_round = read_board_occupancy(
                    context,
                    formation_roi
                )

                if board_round is None:

                    frame = save_frame(
                        context,
                        "board_unreadable"
                    )

                    diag.fail(
                        "棋盘占用读取",
                        actual="开局截图读不出 9 格占用",
                        expect="9 格都能判成占用/空",
                        step="角斗场·编队",
                        frame=frame
                    )
                    log.warning(
                        "[角斗场] 开局棋盘占用读不到，不落手（fail-closed）"
                    )

                    cleanup_after_failure(
                        context,
                        "棋盘占用读不到（开局截图读不出 9 格占用）"
                    )

                    return False

                if any(
                    board_is_occupied(value)
                    for value
                    in board_round
                ):

                    placement_round = build_placement(
                        final_team,
                        board_round
                    )

                    if placement_round is None:

                        plan = plan_greedy(
                            final_team,
                            board_round
                        )

                    else:

                        plan = placement_round["placed"]

                    log.info(
                        "[角斗场] 开局棋盘非空（%s），按真实占用重新摆位：%s",
                        format_board(board_round),
                        [
                            entry["character"]["name"]
                            for entry
                            in plan
                        ]
                    )

                # 初始只显示前6个角色，第7/8个可能被挡在后面。
                # 每拖走一个角色，右侧列表会补位，所以这里动态挑选
                # “当前可见且尚未上阵”的目标角色，而不是死按固定顺序。
                pending = {
                    c["name"]
                    for c in final_team
                }

                drag_attempts = {}

                # P-223：同一角色同一落点「拖拽疑似未生效」的连续次数；
                # 换格或落位成功即清零（blocked_cells 按轮清零，见循环开头）。
                same_cell_retries = {}

                grab_refreshes = {}

                # P-220：本轮换格重试次数（用尽即显式失败，不围着空格转）。
                cell_retries = 0

                # P-160：谁占了哪些格——顶掉时按占格反查角色，把它放回待上阵。
                placed_owners = {}

                while pending:

                    # P-160：每次落手前重读实机棋盘。
                    # 计划里的占用只是假设，真实占用以截图为准；
                    # 读不到就收手（fail-closed），不盲拖。
                    board = read_board_occupancy(
                        context,
                        formation_roi
                    )

                    if board is None:

                        frame = save_frame(
                            context,
                            "board_unreadable"
                        )

                        diag.fail(
                            "棋盘占用读取",
                            actual="截图读不出 9 格占用（有格不可判定或截图失败）",
                            expect="9 格都能判成占用/空",
                            step="角斗场·编队",
                            frame=frame
                        )
                        log.warning(
                            "[角斗场] 棋盘占用读不到，不落手（fail-closed）"
                        )
                        diag.notify(
                            "角斗场 棋盘占用读不到，本轮编队失败（fail-closed）",
                            level="warn"
                        )

                        cleanup_after_failure(
                            context,
                            "棋盘占用读不到（截图读不出 9 格占用）"
                        )

                        return False

                    log.info(
                        "[角斗场] 棋盘占用：%s",
                        format_board(
                            board
                        )
                    )

                    # 动作前先确认列表已停止重排
                    visible = (
                        scan_character_list_settled(
                            context,
                            list_roi
                        )
                    )

                    chosen = None
                    chosen_cells = []

                    for entry in plan:

                        entry_name = entry[
                            "character"
                        ][
                            "name"
                        ]

                        if entry_name not in pending:

                            continue

                        if entry_name not in visible:

                            continue

                        # P-220：本轮已被游戏拒绝的格不再选（换了格也一样）。
                        if set(
                            entry["cells"]
                        ) & blocked_cells:

                            log.info(
                                "[角斗场] 跳过 %s：计划落点 %s 本轮已判不可用",
                                entry_name,
                                [
                                    index + 1
                                    for index
                                    in entry["cells"]
                                ]
                            )

                            continue

                        # 该角色要占的所有格当前必须全空。
                        # 占格被别人占着就不许落手——落手就是顶掉别人。
                        if not cells_are_free(
                            board,
                            entry["cells"]
                        ):

                            log.info(
                                "[角斗场] 跳过 %s：计划落点 %s 当前不空",
                                entry_name,
                                [
                                    index + 1
                                    for index
                                    in entry["cells"]
                                ]
                            )

                            continue

                        chosen = entry
                        chosen_cells = entry["cells"]

                        break

                    if chosen is None:

                        # 计划落点全被现实占用打穿 → 在真实棋盘上重排剩余角色
                        if replans < JDC_PLACEMENT_REPLAN_MAX:

                            replans += 1

                            remaining_team = [
                                entry["character"]
                                for entry in plan
                                if entry["character"]["name"] in pending
                            ]

                            if not remaining_team:

                                remaining_team = [
                                    c
                                    for c
                                    in final_team
                                    if c["name"] in pending
                                ]

                            replanned = plan_greedy(
                                remaining_team,
                                blocked_board(
                                    board,
                                    blocked_cells
                                )
                            )

                            log.info(
                                "[角斗场] 计划落点不可用，按真实棋盘重排（第%s次）：%s",
                                replans,
                                [
                                    entry["character"]["name"]
                                    for entry
                                    in replanned
                                ]
                            )

                            if replanned:

                                plan = replanned

                                continue

                        # P-223：换人替补——某角色在真实棋盘上（含本轮拉黑格）
                        # 确实没有合法落点时，先在「剩余」候选里找替补顶上，
                        # 替补也排不下才走清空整队重来（最后手段）。
                        pending_team = [
                            character
                            for character
                            in final_team
                            if character["name"] in pending
                        ]

                        substitute_pool = [
                            character
                            for character
                            in owned
                            if character["name"] not in final_names
                            and character["name"] not in substituted_out
                        ]

                        (
                            substituted_plan,
                            _substituted_team,
                            substitutions
                        ) = substitute_plan(
                            pending_team,
                            board,
                            blocked_cells,
                            pool=substitute_pool
                        )

                        if substitutions and substituted_plan:

                            for old_name, new_name in substitutions:

                                log.info(
                                    "[角斗场] 换人替补：%s → %s",
                                    old_name,
                                    new_name
                                )

                                if old_name in pending:

                                    pending.discard(
                                        old_name
                                    )
                                    pending.add(
                                        new_name
                                    )

                                substituted_out.add(
                                    old_name
                                )

                            final_team = apply_substitutions(
                                final_team,
                                substitutions,
                                owned
                            )

                            final_names = {
                                c["name"]
                                for c
                                in final_team
                            }

                            remaining = (
                                owned_names
                                -
                                final_names
                            )

                            jdc.jdc_final_team = list(
                                final_team
                            )

                            plan = substituted_plan

                            log.info(
                                "[角斗场] 换人后按真实棋盘重排：%s",
                                [
                                    entry["character"]["name"]
                                    for entry
                                    in substituted_plan
                                ]
                            )

                            continue

                        # 重排也用尽 / 无可放角色 → 回到原判据：
                        # 已满就是完成，否则本轮失败（不盲重试）。
                        count_full, cap_full = (
                            read_team_count(
                                context
                            )
                        )

                        if (
                            count_full is None
                            or
                            cap_full is None
                        ):

                            # 读数不全 → 紧接重读一次（不加延时）
                            count_full, cap_full = (
                                read_team_count(
                                    context
                                )
                            )

                        if (
                            count_full is None
                            or
                            cap_full is None
                        ):

                            # fail-closed：容量/计数读不到，拖拽完成度不可判定
                            frame = save_frame(
                                context,
                                "team_cap_unreadable"
                            )

                            diag.judge(
                                "上阵容量OCR",
                                expect="同时读到「上阵 N」与容量 M",
                                actual="上阵=%s，容量=%s"
                                % (count_full, cap_full),
                                ok=False
                            )
                            diag.fail(
                                "上阵容量读数",
                                actual="上阵=%s、容量=%s，拖拽完成度不可判定"
                                % (count_full, cap_full),
                                expect="读到「上阵 N/M」两个数",
                                step="角斗场·编队",
                                frame=frame
                            )
                            log.warning(
                                "[角斗场] 上阵容量读不到，拖拽完成度不可判定"
                                "（上阵=%s，容量=%s）",
                                count_full,
                                cap_full
                            )
                            # P-150 既有验收（test_jdc_clear_team.DragCapUnreadableTest）
                            # 要求这句在面板可见，故除 log 外再上面板一行（warn）。
                            diag.notify(
                                "角斗场 上阵容量读不到，拖拽完成度不可判定"
                                "（上阵=%s，容量=%s），本轮按失败处理"
                                % (count_full, cap_full),
                                level="warn"
                            )

                            cleanup_after_failure(
                                context,
                                "上阵容量读不到（上阵=%s，容量=%s）"
                                % (count_full, cap_full)
                            )

                            # P-160：读数缺失是「不可判定」，不是「队伍已空」。
                            # 绝不能让它变成 failed → 下一轮 retry>1 去清空队伍，
                            # 那会把用户已经摆好的阵容清掉。这里直接收手。
                            return False

                        if team_complete(
                            count_full,
                            cap_full
                        ):

                            log.info(
                                "[角斗场] 候选已无待上阵角色，"
                                "上阵=%s/%s，视为完成",
                                count_full,
                                cap_full
                            )
                            # P-150 既有验收要求「视为完成」在面板可见；
                            # 这是进度回执不是告警，固定用 info（不进 MaxLogCount 告警流）。
                            diag.notify(
                                "角斗场 上阵=%s/%s，视为完成"
                                % (count_full, cap_full),
                                level="info"
                            )

                            break

                        diag.fail(
                            "待上阵角色",
                            actual="当前可见角色中找不到待上阵：%s"
                            % (sorted(pending),),
                            expect="最终5人里还有人没上阵时，候选区能找到他",
                            step="角斗场·编队"
                        )
                        log.warning(
                            "[角斗场] 当前可见角色中找不到任何待上阵角色：%s",
                            sorted(
                                pending
                            )
                        )

                        failed = True
                        break

                    name = chosen[
                        "character"
                    ][
                        "name"
                    ]

                    sx, sy = (
                        visible[
                            name
                        ][
                            "drag_point"
                        ]
                    )

                    # 落手点 = 该角色占格的矩形中心（不是左上格）。
                    tx, ty = drop_point_for_cells(
                        chosen_cells,
                        centers
                    )

                    if tx is None or ty is None:

                        frame = save_frame(
                            context,
                            "drop_point_invalid"
                        )
                        diag.fail(
                            "落手点换算",
                            actual="%s 占格 %s 换算不出屏幕坐标"
                            % (name, chosen_cells),
                            expect="每个占格都能换算成格心",
                            step="角斗场·编队",
                            frame=frame
                        )
                        log.warning(
                            "[角斗场] 落手点换算失败：%s 占格 %s",
                            name,
                            chosen_cells
                        )

                        return False

                    # 拖拽前先读一次上阵计数，落位后看它是否 +1。
                    count_before, team_cap = (
                        read_team_count(
                            context
                        )
                    )

                    log.info(
                        "[角斗场] 拖拽：%s (%s,%s) -> (%s,%s) 占格=%s 上阵=%s/%s",
                        name,
                        sx,
                        sy,
                        tx,
                        ty,
                        [
                            index + 1
                            for index
                            in chosen_cells
                        ],
                        count_before,
                        team_cap
                    )

                    drag_start = (
                        time.monotonic()
                    )

                    context.tasker.controller.post_swipe(
                        sx,
                        sy,
                        tx,
                        ty,
                        swipe_duration
                    ).wait()

                    # 落位判据：上阵计数 +1。
                    # 旧的「名字从候选列表消失」会被列表重排/名字 OCR 抖动骗过，
                    # 只有读不到计数时才退回旧判据。
                    if count_before is None:

                        placed, after_visible = (
                            wait_character_gone(
                                context,
                                list_roi,
                                name
                            )
                        )

                        count_after = None

                    else:

                        placed, count_after, team_cap = (
                            wait_team_count_grow(
                                context,
                                count_before
                            )
                        )

                        after_visible = None

                    # P-160：计数 +1 还不够——再读一次棋盘核对占格，
                    # 顶掉别人 / 落错格都必须当「没放上」处理，绝不盲信。
                    if placed:

                        board_after = (
                            read_board_occupancy(
                                context,
                                formation_roi
                            )
                        )

                        if board_after is None:

                            frame = save_frame(
                                context,
                                "board_unreadable_after"
                            )

                            diag.fail(
                                "落位后棋盘占用",
                                actual="落位后截图读不出 9 格占用",
                                expect="落位后 9 格都能判成占用/空",
                                step="角斗场·编队",
                                frame=frame
                            )
                            log.warning(
                                "[角斗场] 落位后棋盘占用读不到，不继续（fail-closed）"
                            )

                            return False

                        log.info(
                            "[角斗场] 落位后棋盘占用：%s",
                            format_board(
                                board_after
                            )
                        )

                        missing = [
                            index
                            for index
                            in chosen_cells
                            if not board_is_occupied(
                                board_after[index]
                            )
                        ]

                        evicted = evicted_cells(
                            board,
                            board_after,
                            chosen_cells
                        )

                        # P-160：落位偏移不算失败。只要没顶掉别人、棋盘上确实
                        # 多出了这个角色的格、上阵数也涨了，就按实际占格继续，
                        # 免得为一格偏差白清一轮（实机：第 1 轮曾整轮白跑）。
                        landed = [
                            index
                            for index
                            in range(9)
                            if board_is_occupied(board_after[index])
                            and not board_is_occupied(board[index])
                        ]

                        if (
                            missing
                            and not evicted
                            and landed
                            and count_before is not None
                            and count_after is not None
                            and count_after > count_before
                        ):

                            log.warning(
                                "[角斗场] 落位偏移：%s 实际占格 %s（计划 %s），"
                                "按实际占用继续",
                                name,
                                [index + 1 for index in landed],
                                [index + 1 for index in chosen_cells]
                            )
                            chosen_cells = landed
                            missing = []

                        if missing or evicted is None or evicted:

                            diag.judge(
                                "落位占格核对",
                                expect="目标格 %s 都被占用，且没有别的格被清空"
                                % ([i + 1 for i in chosen_cells],),
                                actual="目标格缺 %s，被顶掉 %s"
                                % (
                                    [i + 1 for i in missing],
                                    None if evicted is None
                                    else [i + 1 for i in evicted]
                                ),
                                ok=False
                            )
                            log.warning(
                                "[角斗场] 落位与计划不符：%s 占格 %s，目标格缺 %s，"
                                "被顶掉 %s，按未放上处理",
                                name,
                                [i + 1 for i in chosen_cells],
                                [i + 1 for i in missing],
                                None if evicted is None
                                else [i + 1 for i in evicted]
                            )

                            placed = False

                            if evicted:

                                restored = []

                                for owner_name, owner_cells in list(
                                    placed_owners.items()
                                ):

                                    if set(owner_cells) & set(evicted):

                                        pending.add(owner_name)
                                        placed_owners.pop(
                                            owner_name,
                                            None
                                        )
                                        restored.append(owner_name)

                                if restored:

                                    log.warning(
                                        "[角斗场] 被顶掉的角色回到待上阵：%s",
                                        restored
                                    )

                    if placed:

                        log.info(
                            "[角斗场] 已确认上阵：%s 用时 %.2fs 上阵=%s/%s",
                            name,
                            time.monotonic() - drag_start,
                            count_after,
                            team_cap
                        )

                    else:

                        # P-220：先分清「手势没生效」和「游戏拒绝这个格」。
                        # 落手后棋盘逐格没变化 ⇒ 棋子根本没落在任何格上，是这
                        # 一格不可用（2026-11-26 17:22:56 第 5 人同格重拖 6 轮
                        # 全无效）：换一个空格重试，别同格重拖。
                        board_after_reject = (
                            read_board_occupancy(
                                context,
                                formation_roi
                            )
                        )

                        rejected = (
                            board_after_reject is not None
                            and
                            normalize_board(
                                board_after_reject
                            )
                            ==
                            normalize_board(
                                board
                            )
                        )

                        if rejected:

                            # P-223：棋盘逐格无变化有两种可能——
                            #   ① 手势没抓住卡（拖拽偶发失效）；
                            #   ② 游戏确实不接受这个格。
                            # 2026-11-26 实机：同角色、同落点、同占格，
                            # 19:16:29 失败 6.9s、19:17:06 成功 3.6s ⇒ 格子合法，
                            # 是拖拽偶发没抓住卡，不能一判就拉黑整轮。
                            # 先原格原样重拖（最多 JDC_SAME_CELL_DRAG_RETRY_MAX 次），
                            # 同格连续无变化满 3 次才判「格位被拒」。
                            retry_key = (
                                name,
                                tuple(
                                    sorted(chosen_cells)
                                )
                            )

                            same_cell_attempts = (
                                same_cell_retries.get(
                                    retry_key,
                                    0
                                )
                                + 1
                            )

                            same_cell_retries[retry_key] = (
                                same_cell_attempts
                            )

                            # P-230：抓取点过期也会让棋盘一格不变。
                            # 实机 2026-11-27 22:58：昆仑 同点同落点前两次无效、
                            # 第三次成功（P-223 的解释成立）；而乌琳 在候选列表
                            # 连续重排的 44 秒里拖 6 次零变化，被判「格位被拒」→
                            # 拉黑两格 → 最后「没有合法落点」，整轮编队失败。
                            # 判「格位被拒」之前重新取一次抓取点：起点变了就按新
                            # 点重拖同一格，这一下不算游戏拒绝。
                            fresh_visible = None

                            try:

                                fresh_visible = scan_character_list(
                                    context,
                                    screencap(
                                        context
                                    ),
                                    list_roi
                                )

                            except Exception as e:

                                log.warning(
                                    "[角斗场] 抓取点复核失败（按原判据继续）：%s",
                                    repr(e)
                                )

                            fresh_point = None

                            if fresh_visible:

                                fresh_entry = fresh_visible.get(
                                    name
                                ) or {}

                                fresh_point = fresh_entry.get(
                                    "drag_point"
                                )

                            grab_refresh_used = grab_refreshes.get(
                                name,
                                0
                            )

                            if (
                                fresh_point is not None
                                and
                                grab_refresh_used < JDC_GRAB_REFRESH_MAX
                                and
                                (
                                    abs(fresh_point[0] - sx)
                                    > JDC_GRAB_MOVE_MIN
                                    or
                                    abs(fresh_point[1] - sy)
                                    > JDC_GRAB_MOVE_MIN
                                )
                            ):

                                grab_refreshes[name] = grab_refresh_used + 1

                                # 这一击按「抓取点过期」处理，不计入格位被拒
                                if same_cell_attempts > 1:

                                    same_cell_retries[retry_key] = (
                                        same_cell_attempts - 1
                                    )

                                else:

                                    same_cell_retries.pop(
                                        retry_key,
                                        None
                                    )

                                log.warning(
                                    "[角斗场] 候选列表在动：%s 抓取点 "
                                    "(%s,%s) → (%s,%s)，按新点重拖同一格"
                                    "（刷新 %s/%s，不计格位被拒）",
                                    name,
                                    sx,
                                    sy,
                                    fresh_point[0],
                                    fresh_point[1],
                                    grab_refreshes[name],
                                    JDC_GRAB_REFRESH_MAX
                                )

                                continue

                            if same_cell_retry_allowed(
                                same_cell_attempts
                            ):

                                log.warning(
                                    "[角斗场] 拖拽疑似未生效：%s 占格 %s "
                                    "原格重试 %s/%s，棋盘无变化 上阵=%s/%s",
                                    name,
                                    [
                                        index + 1
                                        for index
                                        in chosen_cells
                                    ],
                                    same_cell_attempts,
                                    JDC_SAME_CELL_DRAG_RETRY_MAX,
                                    count_after,
                                    team_cap
                                )

                                continue

                            same_cell_retries.pop(
                                retry_key,
                                None
                            )

                            blocked_cells.update(
                                chosen_cells
                            )

                            cell_retries += 1

                            log.warning(
                                "[角斗场] 格位被拒：%s 占格 %s 连续%s次拖拽后"
                                "棋盘无变化（本轮拉黑该格，换格第%s次）"
                                " 上阵=%s/%s",
                                name,
                                [
                                    index + 1
                                    for index
                                    in chosen_cells
                                ],
                                same_cell_attempts,
                                cell_retries,
                                count_after,
                                team_cap
                            )

                            if (
                                cell_retries
                                >
                                JDC_CELL_RETRY_MAX
                            ):

                                # §24：判失败前先留证（不额外截屏）。
                                frame = save_frame(
                                    context,
                                    "cell_retry_exhausted"
                                )

                                diag.fail(
                                    "拖拽上阵",
                                    actual="%s 换个格落位仍被拒绝（换格%s次），棋盘逐格无变化"
                                    % (name, cell_retries),
                                    expect="换一个空格后落位成功、上阵计数 +1",
                                    step="角斗场·编队",
                                    frame=frame
                                )
                                log.warning(
                                    "[角斗场] 换格重试用尽：%s 换格%s次仍被拒绝，放弃本轮",
                                    name,
                                    cell_retries
                                )

                                failed = True
                                break

                            # 换格重排：把整个待上阵集合按真实棋盘重排一遍，
                            # 而不是只给被拒的这个角色单找空位——单找容易抢掉
                            # 别人唯一的成对落点（假棋盘上两双三单就会卡死）。
                            remaining_pending = [
                                entry["character"]
                                for entry in plan
                                if entry["character"]["name"] in pending
                            ]

                            if not remaining_pending:

                                remaining_pending = [
                                    character
                                    for character
                                    in final_team
                                    if character["name"] in pending
                                ]

                            replanned_blocked = build_placement(
                                remaining_pending,
                                blocked_board(
                                    board,
                                    blocked_cells
                                )
                            )

                            if replanned_blocked:

                                plan = replanned_blocked[
                                    "placed"
                                ]

                            else:

                                # 整套排不下 → 退一步只给这个人找别的格，
                                # 别把他排到队尾（别人先占满，他永远没地方）。
                                alternatives = plan_greedy(
                                    [
                                        chosen["character"]
                                    ],
                                    blocked_board(
                                        board,
                                        blocked_cells
                                    )
                                )

                                if alternatives:

                                    plan = alternatives + [
                                        entry
                                        for entry in plan
                                        if entry["character"]["name"] != name
                                    ]

                            # 不记拖拽失败、不删 pending：避开该格重排后重试
                            continue

                        drag_attempts[name] = (
                            drag_attempts.get(
                                name,
                                0
                            )
                            +
                            1
                        )

                        log.warning(
                            "[角斗场] 拖拽未生效：%s（第%s次），上阵=%s/%s",
                            name,
                            drag_attempts[name],
                            count_after,
                            team_cap
                        )

                        if (
                            drag_attempts[name]
                            >=
                            JDC_DRAG_MAX_ATTEMPTS
                        ):

                            # §24：判本轮失败之前先留证（不额外截屏）。
                            diag.fail(
                                "拖拽上阵",
                                actual="%s 连续%s次拖拽后上阵计数都没 +1"
                                % (name, drag_attempts[name]),
                                expect="拖拽后上阵计数 +1",
                                step="角斗场·编队"
                            )
                            log.warning(
                                "[角斗场] 放弃本轮：%s 连续%s次未上阵",
                                name,
                                drag_attempts[name]
                            )

                            failed = True
                            break

                        # 不删 pending：按新棋盘重排后重拖
                        continue

                    pending.remove(
                        name
                    )

                    placed_owners[name] = list(
                        chosen_cells
                    )

                if failed:

                    log.warning(
                        "[角斗场] 第%s次编队失败，清空重来",
                        retry
                    )

                else:

                    # 最终验证：只认「上阵 N/M」到满。
                    # 名单判据在人数多、卡片重排时会受名字 OCR 影响，
                    # 降级为日志，不参与成功判定。
                    count_final, cap_final = (
                        read_team_count(
                            context
                        )
                    )

                    if count_final is None:

                        # 计数读不到 → 紧接重读一次（不加延时）
                        count_final, cap_final = (
                            read_team_count(
                                context
                            )
                        )

                    final_visible = (
                        scan_character_list_settled(
                            context,
                            list_roi
                        )
                    )

                    visible_owned = {
                        name
                        for name
                        in final_visible
                        if name in owned_names
                    }

                    log.info(
                        "[角斗场] 编队校验：上阵=%s/%s（目标 %s 人，仅日志）",
                        count_final,
                        cap_final,
                        JDC_TEAM_SIZE
                    )

                    log.info(
                        "[角斗场] 候选剩余=%s 本队名单=%s 待上阵名单=%s",
                        sorted(
                            visible_owned
                        ),
                        sorted(
                            final_names
                        ),
                        sorted(
                            remaining
                        )
                    )

                    # 名单判据只作上面的日志；
                    # success 只看 team_at_target：容量读得到按容量判，
                    # 容量读不到时按目标人数判（5/None 不算失败，见 P-160 A2）。
                    success = (
                        team_at_target(
                            count_final,
                            cap_final,
                            JDC_TEAM_SIZE
                        )
                    )

                    if (
                        success
                        and
                        cap_final is None
                    ):

                        log.info(
                            "[角斗场] 容量读不到，上阵=%s 已到目标 %s 人，"
                            "按完成处理（不清空重摆）",
                            count_final,
                            JDC_TEAM_SIZE
                        )

                    if count_final is None:

                        frame = save_frame(
                            context,
                            "team_count_unreadable"
                        )

                        diag.fail(
                            "上阵计数读数",
                            actual="两次读都读不到上阵计数，编队判失败",
                            expect="读到「上阵 N/M」",
                            step="角斗场·编队",
                            frame=frame
                        )
                        log.warning(
                            "[角斗场] 上阵计数两次读不到，编队判失败"
                        )

                    if success:

                        diag.done(
                            "角斗场·编队",
                            "编队成功：上阵=%s/%s" % (count_final, cap_final)
                        )
                        log.info(
                            "[角斗场] 编队成功（上阵=%s/%s）",
                            count_final,
                            cap_final
                        )

                        break

                    log.warning(
                        "[角斗场] 编队不符合（上阵=%s/%s），清空重来",
                        count_final,
                        cap_final
                    )

                if (
                    JDC_BUILD_MAX_RETRY > 0
                    and
                    retry >=
                    JDC_BUILD_MAX_RETRY
                ):

                    last_visible = (
                        scan_character_list_settled(
                            context,
                            list_roi
                        )
                    )

                    diag.fail(
                        "编队重试",
                        actual="重试 %s 次仍编队不符合，当前候选：%s"
                        % (JDC_BUILD_MAX_RETRY, sorted(last_visible.keys())),
                        expect="重试上限内编队符合（上阵计数到满）",
                        step="角斗场·编队"
                    )
                    log.warning(
                        "[角斗场] 编队重试已达上限 %s 次，放弃；当前候选：%s",
                        JDC_BUILD_MAX_RETRY,
                        sorted(
                            last_visible.keys()
                        )
                    )
                    diag.notify(
                        "角斗场 编队重试已达上限（%s 次）仍不符合，本轮编队失败"
                        % (JDC_BUILD_MAX_RETRY,),
                        level="warn"
                    )

                    cleanup_after_failure(
                        context,
                        "编队重试 %s 次仍不符合" % (JDC_BUILD_MAX_RETRY,)
                    )

                    return False


            # =================================================
            # TAG
            # =================================================

            save_route_plan(
                final_team
            )

            diag.done(
                "角斗场·编队",
                "编队最终完成，后续路线：%s"
                % (" > ".join(jdc.jdc_route_names),)
            )
            log.info(
                "[角斗场] 编队最终完成"
            )

            return True

        except Exception as e:

            diag.fail(
                "jdc_build_team 异常",
                actual=repr(e),
                expect="编队流程不抛异常",
                step="角斗场·编队"
            )
            log.error(
                "[角斗场] jdc_build_team异常：%s",
                repr(e)
            )
            diag.notify(
                "角斗场 编队异常中断：%s" % (repr(e),),
                level="err"
            )

            cleanup_after_failure(
                context,
                "编队异常中断：%s" % (repr(e),)
            )

            return False