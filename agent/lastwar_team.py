# -*- coding: utf-8 -*-
"""历战试炼·编队换人原语（Custom action: lastwar_team）。

用户需求（逐字要点，2026-11-28）：
- 换人优先用「不在别的编队」的角色和「单格」角色；
- 用户会勾选九宫格里允许我们动的 1-2 个格子；
- 撤人方式 = 把卡从九宫格拖回右边候选列表；
- 阵营角色靠游戏自带「筛选 → 所属小队」筛出来；阵营只有 6 个：
  山脉 / 乐团 / 不朽 / 气象 / 虫洞 / 灭刃。
- 追加（同日 21:58）：「2 格角色这个严格不用，太容易出问题了」——
  占 2 格的卡永远不进候选，即使九宫格空位足够，也不做「空位够就用」的降级。

坐标来源：.tmp/p237/recon.md 第 1 节（1280x720 实测帧
639fca4d...（编队页）与 abf2f359...（筛选面板）），
夹具见 tools/fixtures/lastwar/formation_page.png / filter_panel.png。

设计要点：
- 能力尽量拆成纯函数（几何、角标解析、选人、棋盘像素判据），I/O 只留一层薄封装
  （_screencap / _ocr_words / _click / _swipe / _anchor_visible / _apply_faction_filter），
  测试可直接 monkeypatch 这些封装断言「零拖拽」。
- 格子编号：内部一律 cells 用 **0–8**（index = r*3+c，左上起横行）；interface 的 1–9
  由上层换算（cell = n-1），本模块不认 1–9。
- 任何角色都不得落到用户没勾选的格子里：pick_candidates 只从 cells 里取格。
- 槽位会变：撤人会把卡拖回候选列表、后面所有卡索引整体后移，所以拖入前一律按名字
  重读列表定位（_place_candidate → _locate_slot），绝不复用撤人前的 slot。
- 保存语义（推断，待实机确认）：编队页真帧上没看到「保存/确认」按钮（可点的只有 自动
  设置/机动战术/编队预设/清空队伍、平面/立体、加成显示、我方队员/支援），故推断拖入即
  生效、退出自动保存；若实机提示未保存，需先在编队页找确认按钮（当前未接线）。
- fail-closed：认不到编队页锚点、筛不出阵营、候选不足、拖拽后校验不过，都不盲点，
  写一行可读原因（log.warning + diag）后收手。

导航（2026-11-28 23:23 总管真机实测；帧 .tmp/p237d/07_team.png / 08_after_card.png）：
- 队伍页 → 3x3 编队页的唯一入口 = 点**任意角色卡**（实测 tap(503,390) 直接进编队页，
  到 08_after_card.png）。旧注释里「点自动设置（中心 1101,393）」是推断，实测不成立，
  已作废；活动-历战试炼_编队.json 里那条「点开自动设置」的入口因此也不可信。
- 页面自保证：进来先 _anchor_visible（编队页锚点＝「清空队伍」OCR roi [47,544,87,80]）；
  认不到时若 OCR 看到「开始行动」（队伍页锚点 roi [915,614,316,85]）就点角色卡 (503,390)
  进编队页再确认一次；编队页与队伍页都不成立 → 写可读 reason 返回 False（fail-closed），
  绝不盲点格子、绝不盲点返回键。
- 换完人退出编队页走 _leave_formation（node 历战试炼_编队_退出回队伍页，失败则点左上
  返回箭头 (79,31)），并**回队伍页确认「开始行动」命中**才算成功。
- 对应 pipeline：assets/resource/pipeline/base/活动-历战试炼_编队.json（入口节点
  历战试炼_编队换人_流程 → 历战试炼_编队换人）；历战试炼主链已绕开该入口，
  直接 run_task(历战试炼_编队换人)，页面导航交给 历战试炼.json 的
  历战试炼-开始战斗_换队 → 队伍页 → 进入编队页 → 编队页。
"""

import hashlib
import json
import logging
import os
import re
import time
from difflib import SequenceMatcher
from typing import Optional

from maa.custom_action import CustomAction
from maa.context import Context

import diag


log = logging.getLogger("laa.lastwar_team")


# ============================================================
# 常量（坐标均为 1280x720 实帧实测值，勿凭空改）
# ============================================================

#: 入口节点名（与 assets/resource/pipeline/base/活动-历战试炼_编队.json 对齐）
TEAM_TASK_ENTRY = "历战试炼_编队换人"

#: 退出编队页后「没回到队伍页」时自己点返回的重试次数（P-256）。
LEAVE_TRIES = 2
#: 退出回队伍页的节点名（复用角斗场已验证的 jdc_team_back 收尾）
TEAM_EXIT_ENTRY = "历战试炼_编队_退出回队伍页"

#: 编队页 3x3 区域（与 角斗场.json:667-672 的 formation_roi 同值）
FORMATION_ROI = [191, 169, 465, 462]

#: 候选列表 3 列 x 4 行 = 12 张卡（列左界 / 行上界 / 卡宽 / 卡高）
LIST_LEFT = (778, 944, 1110)
LIST_TOP = (90, 228, 366, 504)
CARD_W = 144
CARD_H = 138
SLOT_COLS = 3
SLOT_ROWS = 4
SLOT_COUNT = SLOT_COLS * SLOT_ROWS

#: 卡右上「NN」白底角标（卡内偏移 + 尺寸，实测 (906,94,19,16) 对应 slot0）
BADGE_OFFSET = (128, 4)
BADGE_SIZE = (19, 16)

#: 一次 OCR 覆盖整个候选列表区（避免 12 次识别，慢且易抖）
LIST_ROI = [775, 85, 483, 596]

#: 编队页锚点：「清空队伍」按钮（角斗场.json:705-711 / jdc_entries.py:173）
TEAM_PANEL_ROI = [47, 544, 87, 80]
ANCHOR_WORDS = ("清空队伍",)

#: 队伍页锚点（真帧 07_team.png 离线 OCR「开始行动」0.999）；用来判断「在队伍页、
#: 还能点角色卡进编队页」。同一个 roi 在关卡详情页上读到的是「开始战斗」，不会串页。
TEAM_PAGE_ROI = [915, 614, 316, 85]
TEAM_PAGE_WORDS = ("开始行动",)

#: 队伍页 → 3x3 编队页：点第 3 张角色卡（卡中心实测 503,390；不点队长卡 118,390 免得误触）。
ROLE_CARD_POINT = (503, 390)
#: 点角色卡后等入场动画（实测 1 次 tap 后 1s 内到编队页，留 1.5s 余量）。
FORMATION_SETTLE = 1.5
#: 点角色卡进编队页的最多尝试次数（P-241：一次没进就再点，别一次就放弃）。
ROLE_CARD_TRIES = 3
#: P-245：候选卡「没被拖起来/拖偏」这一档最多重拖几次（格位被拒、吐司拒收不重试）。
PLACE_TRIES = 3
#: P-245：两次拖拽之间的等待（让棋盘动画/Toast 收干净再重读上阵数）。
PLACE_RETRY_SETTLE = 0.8

#: 筛选面板：入口按钮 / 6 个阵营 chip / 确定 / 重置（recon.md 第 9 节实测中心）
FILTER_BUTTON = (1184, 36)
FACTION_CHIP = {
    "山脉": (488, 206),
    "乐团": (658, 207),
    "不朽": (828, 206),
    "气象": (997, 206),
    "虫洞": (489, 264),
    "灭刃": (658, 263),
}
FILTER_CONFIRM = (768, 599)
FILTER_RESET = (511, 598)

#: 历战试炼只有这 6 个阵营；筛选面板里的 碎星/其他/盟约/联域 一律拒绝
FACTIONS = ("山脉", "乐团", "不朽", "气象", "虫洞", "灭刃")

#: 筛选面板出现判据（面板左上「所属小队」标题一带）
FILTER_PANEL_ROI = [250, 150, 800, 470]
FILTER_PANEL_WORDS = ("所属小队", "重置")

#: 拖回候选列表的落点：第 1、2 列之间的列缝（面板内、不压在任何卡上）
RETURN_POINT = (933, 400)

#: P-247：候选卡名字框 → 卡片拖拽点的偏移（与 SLOT_NAME_OFFSET 互为逆运算：
#: 名字框左界 = 拖拽点 x - 67、上界 = 拖拽点 y + 18）。
#: 真机 2026-11-29 13:18 事故：慢扫 swipe 之后列表行不再对齐 LIST_TOP 静态网格，
#: 按网格取 drag_point 会落在两张卡之间的缝里 —— input swipe 变成「滚动列表」，
#: 上阵数不变、无 toast，「旋律」连拖 3 次全废（4/5）。名字框是当帧 OCR 读出来的，
#: 位置永远跟着卡走，所以落点一律从名字框反推。
NAME_BOX_TO_DRAG = (67, -18)
#: 名字框的合理尺寸（宽 x 高），用来挡掉「等级.N」「02」角标之类的短词。
NAME_BOX_SIZE = (40, 150, 12, 40)

#: 拖拽参数（角斗场.json:654-675 同源）
TEAM_SWIPE_DURATION = 2000
POST_CHARACTER_DELAY = 500

#: OCR
OCR_NODE = "通用_OCR探针"
OCR_THRESHOLD = 0.3

#: 棋盘占用判据（照抄 jdc_build_team.py:743-752 的实测阈值与内缩）
OCCUPIED_MIN_MEAN = 85.0
OCCUPIED_MIN_STD = 20.0
EMPTY_MAX_MEAN = 70.0
CELL_INSET_X = 22
CELL_INSET_Y = 28

#: P-252：竖长卡（一张卡在棋盘上占上下两格）会被读成两个占用格，导致格位基线
#: 永远和上阵数对不上。真机 2026-11-30 15:04「6 个占用格 vs 上阵 5」就是这么来的。
#: 合并判据只看接缝：竖长卡的卡面跨过两格接缝（最暗行仍很亮），两张独立卡之间
#: 一定有深色边框（真机实测 竖长卡接缝最暗行 141.6；单格卡对 38.3~73.4）。
TALL_SEAM_HALF = 12
TALL_SEAM_INSET = 30
TALL_SEAM_MIN_MEAN = 115.0

#: P-253：接缝判据放宽档。真机 2026-11-30 17:39 的竖长卡（波塞冬）接缝最暗行只有
#: 98.1（卡面本身偏暗），绝对阈值 115 会漏判；但同帧其余候选只有 73.4/52.6，区分度
#: 仍然清楚。所以补一条相对判据：最亮候选 ≥ 85 且比次亮候选高出 20% 以上也算。
TALL_SEAM_MIN_RELAX = 85.0
TALL_SEAM_RATIO = 1.20

#: 卡面上的非角色名文字（OCR 会一并读出来，必须挡掉）
NAME_LABELS = ("等级", "战力", "筛选", "确定", "重置", "全部", "所属小队", "我方队员", "支援")

#: 名字比对：先归一化再精确 / 包含 / 相似度兜底
NAME_SIMILARITY_MIN = 0.75

# ---------------------------------------------------------------- 撤人二次确认弹窗（P-237e）
#: 「是否把角色移除出队伍？」模态框扫描 ROI：真帧四行（提示/正文/取消/确定）全落在里面。
DIALOG_ROI = [250, 150, 800, 380]
#: 正文双锚（命中任一即认为这是撤人弹窗，不认别的提示框）。
REMOVE_DIALOG_WORDS = ("移除出队伍", "是否把角色")
DIALOG_CONFIRM_WORD = "确定"
DIALOG_CANCEL_WORD = "取消"
#: OCR 命中不到按钮时的参考坐标（真帧实测：确定中心 (803,448)、取消中心 (478,449)）。
REFERENCE_CONFIRM_POINT = (803, 448)
REFERENCE_CANCEL_POINT = (478, 449)
#: 点「确定」最多 2 次（第一次可能点偏/弹窗动画未就绪），每次等弹窗收起的时长。
DIALOG_CONFIRM_TRIES = 2
DIALOG_CONFIRM_SETTLE = 0.4
#: 撤人最多 3 次尝试（1 次 + 2 次重试）。
CLEAR_CELL_TRIES = 3
CLEAR_CELL_SETTLE = 0.4

# ---------------------------------------------------------------- 上阵容量 / 拖入被拒（P-237f）
#: 左上「上阵 5/5」计数 ROI（失败帧实测命中 box(47,174,84,22) score 0.990）
TEAM_COUNT_ROI = [0, 160, 260, 60]
#: 上阵计数文本：「上阵：5/5」「5/5」「5／5」都认（OCR 会读到全角冒号/全角斜杠）
TEAM_COUNT_PATTERN = r"(\d)\s*[/／]\s*5"
#: 编队上限：上阵 x/5
TEAM_CAP = 5
#: 拖入被拒 toast 的关键词。整句「无法放置，上阵人数已满！」会被 OCR 拆成多段，只认这四个字
PLACE_BLOCK_WORD = "无法放置"
TOAST_ROI = [0, 330, 1280, 90]

# ---------------------------------------------------------------- 失败还原队伍（P-237h）
#: 已撤下的角色最多还原几次。
#: 用户 11-28 明确要求「任务结束后换回去」，真机 01:27:05 拖错卡后账号停在 4/5。
#: P-252：从 1 提到 2 —— 真机 2026-11-30 15:05 的失败不是「拖不动」，而是筛选还钉在
#: 「山脉」时扫不到虫洞的波塞冬，一次失败就放手会让队伍永久少一人；复位筛选后重试
#: 一次才有意义（且 P-251 之后还原失败 = 任务失败，多花一次拖拽很值）。
RESTORE_MAX_TRIES = 2
#: 还原失败时落诊断帧的目录（诊断产物不进 dist，与 jdc 的 debug 目录同级）。
RESTORE_FRAME_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "debug", "lastwar"
)

#: P-239：不再点格/放大镜/详情页读名字（真机 03:20 连 2 轮 x3 次找不到图标，130 秒失败）。
#: 快照只记三样已验证可读的量：上阵数、战力、候选名单；撤人用「候选名单 diff」认人。
#: 候选名单慢扫：向下再向上各滚一屏，取并集（只读可见屏，不做全库扫描）。
CANDIDATE_SCAN_DOWN = (860, 450, 860, 240)
CANDIDATE_SCAN_UP = (860, 240, 860, 450)
CANDIDATE_SCAN_SETTLE = 0.6
#: P-246：候选列表可能几十张卡，一趟上下扫（2 屏）不够；最多扫 2 趟再考虑筛选。
CANDIDATE_SCAN_ROUNDS = 2
#: 撤人后名单 diff 最多重读几次（0 个或 >1 个都重读，仍不对就 fail，不猜名字）。

#: P-243：候选列表按 LV 降序，撤下的 90 级卡会插到列表顶部；如果 names_before 是在
#: `_locate_slot` 滚动后的中段读的，撤人前后都在同一段视口里，diff 恒为 0。
#: 两次读名单前都先用慢速下扫卷回顶部，并固定读「顶部 + 向下慢扫一屏」两段并集。
CANDIDATE_TOP_SCROLL = (860, 300, 860, 560)
CANDIDATE_TOP_DURATION = 1500
CANDIDATE_TOP_TRIES = 4
CANDIDATE_TOP_SETTLE = 0.6

#: P-243：候选名单 diff 认不出人时的兜底——退回队伍页 OCR 5 张卡名字。
#: 真机队伍页名字行 y≈395（「洛贝拉/瑞泽/赤夕/波塞冬/乌琳」都读得出）。
TEAM_NAMES_ROI = [40, 395, 960, 45]
#: P-244：队伍页 5 张卡的名字框（1280×720；离线 OCR 实测 洛贝拉(65,406,53,20)、
#: 瑞泽(226,401,72,27)、赤夕(396,409,32,16)、波塞冬(559,406,52,20)、乌琳(724,405,37,20)）。
#: 旧实现用一条 [40,395,960,45] 横带，把上沿「等级.90」的残字读成「手级」，5 人读出 6 个
#: 名字 ⇒ 兜底认人整体不可用。改成逐卡窄 ROI（y 从 398 起，避开 y≈387 的「等级」标签），
#: 并且只认 characters.json / 阵营表里能解析的名字。
TEAM_NAME_SLOTS = (
    (50, 398, 165, 34),
    (210, 398, 170, 34),
    (380, 398, 165, 34),
    (545, 398, 165, 34),
    (710, 398, 165, 34),
)
TEAM_NAME_MIN_SCORE = 0.80
TEAM_BACK_POINT = (80, 46)
TEAM_BACK_TRIES = 2
TEAM_BACK_SETTLE = 1.2
#: 快照读上阵数最多试几次（读不出就 diag.fail，不带着 None 往下走）。
SNAPSHOT_COUNT_TRIES = 2
#: 候选列表右上角的筛选按钮（「筛选」/「筛选中」）。
FILTER_ROI = [1080, 20, 200, 60]
FILTER_WORDS = ("筛选中", "筛选")
#: 筛选面板里复位项的文字（OCR 精确匹配），以及面板区域。
FILTER_PANEL_WORD = "全部"
FILTER_PANEL_ROI = [250, 150, 800, 470]
#: 点筛选按钮 / 点「全部」/ 点确定之后的等待（面板淡入淡出，1.0s 实测够）。
FILTER_SETTLE = 1.0

#: 左上「战力：xxxxx」的读数区：编队页离线 OCR 实测「战力：51035」box [46,145,95,19]
#: （2026-11-29 P-242：原 [120,138,150,32] 是按队伍页量的，编队页上只框到数字尾部，
#: 读出过「438」/「135」这种垃圾值 ⇒ 加宽到整行并**必须**匹配「战力」前缀）。
TEAM_POWER_ROI = [40, 130, 240, 44]
TEAM_POWER_RE = re.compile(r"战力\s*[:：]?\s*(\d{3,6})")

#: 换人前队伍快照落盘位置（不写 dist/B/config，避免和用户面板配置混在一起）。
SNAPSHOT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "config", "lastwar_state.json"
)

#: P-251：收尾还原最多试几轮（回不到编队页/读不出名单可重试，认不准就交人工）。
RESTORE_TRIES = 2
REBUILD_ROUNDS = 8

#: P-253：换人流水最多记多少步（一次任务六阵营各换 2 人，几十步足够）。
SWAP_LOG_MAX = 120
#: 基线的有效期：同一次任务里第一次换队拍的快照一直沿用，超过这个时长才允许重拍。
BASELINE_TTL = 8 * 3600
#: 从任意页回主页：左上房子图标（真帧 1280×720 实测 (226,46)）。
HOME_POINT = (226, 46)
#: 主页底部「编队」tab（真帧实测 (802,688)），进去就是队伍页。
TEAM_TAB_POINT = (802, 688)
BACK_POINT = (80, 46)
PAGE_SETTLE = 1.2
#: 主页右下「出击」按钮上的文字 ROI（P-252：用来判断「现在就在主页」，
#: 避免在主页上点顶栏主页键——那一版的 (226,46) 落在玩家信息条上，会打开名片页）。
HOME_ATTACK_ROI = [1120, 600, 160, 110]
#: 点主页 / 点编队 tab 后的等待（页面切换 + 首页动画）。
HOME_SETTLE = 2.0
#: 「确认退出?」弹窗（点主页偶尔会弹）：检测区 + 确定按钮参考点。
EXIT_DIALOG_ROI = [430, 330, 420, 130]
EXIT_DIALOG_WORDS = ("确认退出", "確認退出")
EXIT_DIALOG_OK = (707, 392)

#: 候选列表可安全起拖的最小卡顶 y：卡顶被列表上沿裁掉时，从裁切区起拖是静默无效的
#: （真机乌琳 80 的卡名框到 y≈272 才拖得动），被裁就先滚动一屏再按名字重新定位。
CARD_TOP_MIN = 64
LIST_SCROLL_TRIES = 2
LIST_SCROLL_FROM = (860, 260)
LIST_SCROLL_TO = (860, 460)
LIST_SCROLL_SETTLE = 0.6

CHARACTERS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "characters.json")

#: P-238：角色 → 所属小队 表（2026-11-29 设备抓取，125 角色 / 10 个阵营 / 13 条 OCR 别名）。
#: 懒加载：第一次用到阵营时才读；文件缺失/损坏只 warning 一次并降级为「仅 ·后缀」口径。
FACTION_MAP_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "characters_faction.json"
)
_FACTION_CACHE = None
_FACTION_WARNED = False


# ============================================================
# 模块级状态（request_team 写待办，handle_request 取）
# ============================================================

_STATE = {
    "pending": None,
    "last": None,
}


def _load_characters():
    """读 characters.json（list）；失败返回空列表，由调用方 fail-closed。"""

    try:
        with open(CHARACTERS_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError) as exc:
        log.error("读取角色表失败：%s", repr(exc))
        return []

    if not isinstance(data, list):
        log.error("角色表格式异常：期望 list，实得 %s", type(data).__name__)
        return []

    return [c for c in data if isinstance(c, dict) and c.get("name")]


CHARACTERS = _load_characters()


def _empty_faction_data():
    """阵营表不可用时的空结构（调用方据此降级，不抛异常）。"""

    return {
        "factions": {},
        "aliases": {},
        "names": {},
        "name_faction": {},
        "alias_target": {},
        "alias_faction": {},
    }


def _load_faction_data():
    """读 characters_faction.json；失败返回空表（降级为「仅 ·后缀」口径）。

    P-238 的降级口径：阵营表只是**加分项**，不是任务的前提。文件缺失/损坏时
    characters.json 的精确名照常可用，只有「查不到正式名 -> 按后缀推阵营」这条
    旧路径继续生效；未收录且无后缀的卡（如本次的「昆仑」在旧表里）仍不当作候选。
    """

    global _FACTION_WARNED

    try:
        with open(FACTION_MAP_PATH, "r", encoding="utf-8") as fp:
            raw = json.load(fp)
    except (OSError, ValueError) as exc:
        if not _FACTION_WARNED:
            _FACTION_WARNED = True
            log.warning(
                "[历战] 阵营表读取失败：%s；降级为仅「·后缀」口径"
                "（characters.json 仍可用，任务不中断）",
                repr(exc),
            )
        return _empty_faction_data()

    if not isinstance(raw, dict):
        if not _FACTION_WARNED:
            _FACTION_WARNED = True
            log.warning(
                "[历战] 阵营表格式异常：期望 object，实得 %s；降级为仅「·后缀」口径",
                type(raw).__name__,
            )
        return _empty_faction_data()

    data = _empty_faction_data()
    factions = raw.get("factions")

    if isinstance(factions, dict):

        for faction, names in factions.items():

            if not isinstance(faction, str) or not isinstance(names, list):
                continue

            clean = []

            for name in names:

                if not isinstance(name, str) or not name.strip():
                    continue

                clean.append(name)
                norm = _normalize_name(name)

                # 同一正式名只认第一次出现（两表/多阵营重复时也不互相覆盖）。
                if norm and norm not in data["names"]:
                    data["names"][norm] = name
                    data["name_faction"][norm] = faction

            data["factions"][faction] = clean

    # P-269：unresolved 里的名字是「在队伍里、但从没在任何阵营筛选里出现过」的角色
    # （真机「瑞泽」两表都没有，详情页认人认不出 → 撤人后无法补回）。这些名字一律
    # 登记进名字表（faction 留空），只用于「认人 / 按名字还原」，不参与阵营任务选人。
    unresolved = raw.get("unresolved")

    if isinstance(unresolved, list):

        for name in unresolved:

            if not isinstance(name, str) or not name.strip():
                continue

            norm = _normalize_name(name)

            if norm and norm not in data["names"]:
                data["names"][norm] = name

    aliases = raw.get("aliases")

    if isinstance(aliases, dict):

        for alias, real in aliases.items():

            if not isinstance(alias, str) or not isinstance(real, str):
                continue

            norm_alias = _normalize_name(alias)
            norm_real = _normalize_name(real)

            if not norm_alias or not norm_real:
                continue

            data["aliases"][alias] = real
            data["alias_target"][norm_alias] = real

            faction = data["name_faction"].get(norm_real)

            if faction:
                data["alias_faction"][norm_alias] = faction

    log.info(
        "[历战] 阵营表已加载：%d 角色 / %d 个阵营 / %d 条别名",
        len(data["names"]),
        len(data["factions"]),
        len(data["aliases"]),
    )

    return data


def _faction_data():
    """懒加载阵营表；第一次用到时读，之后复用缓存。"""

    global _FACTION_CACHE

    if _FACTION_CACHE is None:
        _FACTION_CACHE = _load_faction_data()

    return _FACTION_CACHE


def _reset_faction_cache():
    """清缓存（测试用；也让下一次失败重新 warning 一次）。"""

    global _FACTION_CACHE, _FACTION_WARNED

    _FACTION_CACHE = None
    _FACTION_WARNED = False


def faction_of(name):
    """角色 -> 所属小队；先查正向表，再查 OCR 别名；查不到返回 None。"""

    norm = _normalize_name(name)

    if not norm:
        return None

    data = _faction_data()

    return data["name_faction"].get(norm) or data["alias_faction"].get(norm)


def _by_name(name):
    for char in CHARACTERS:
        if char.get("name") == name:
            return char
    return None


# ============================================================
# 纯函数：几何
# ============================================================

#: P-255：已知占 2 格、但 characters.json 里没有 buffPattern 的角色（只在阵营表里）。
#: 真机 2026-11-30 18:12 山脉阵营把「天丛云·山脉」当 1 格选进计划 → 连拖 3 次都不生效 →
#: 该阵营被剔除、队伍被撤 2 人（靠收尾还原补回）。width 对未知名字只能保守按 1 格，
#: 所以名单收录在这里；出现新的 2 格卡时补这一行即可。
TWO_CELL_NAMES = frozenset({"波塞冬", "天丛云·山脉"})


def cell_width(char):
    """角色占几格：buffPattern 里值 2 的个数（1 或 2）。"""

    pattern = (char or {}).get("buffPattern") or []
    total = 0

    for row in pattern:
        for value in (row or []):
            try:
                if int(value or 0) == 2:
                    total += 1
            except (TypeError, ValueError):
                continue

    return total


def grid_centers(roi=None):
    """九宫格 9 个格心，行优先（index 0-8）。"""

    x, y, w, h = list(roi or FORMATION_ROI)[:4]
    centers = []

    for row in range(3):
        for col in range(3):
            centers.append((
                int(x + w * (col + 0.5) / 3.0),
                int(y + h * (row + 0.5) / 3.0),
            ))

    return centers


def cell_index_at(x, y, roi=None):
    """屏幕点落在哪个格子；不在九宫格内返回 None。"""

    x0, y0, w, h = list(roi or FORMATION_ROI)[:4]

    if not (x0 <= x < x0 + w and y0 <= y < y0 + h):
        return None

    col = int((x - x0) * 3 / w)
    row = int((y - y0) * 3 / h)

    if not (0 <= col < 3 and 0 <= row < 3):
        return None

    return row * 3 + col


def cell_label(cell):
    """日志/面板一律按**面板 1 基**显示格子号（格 1–9）；内部一律 0 基（index 0–8）。

    只做显示换算，别拿它当索引回写 cells——索引请用原值或 cell - 1。
    """

    return int(cell) + 1


def build_character_slots(rows=SLOT_ROWS):
    """候选列表的卡槽：默认 4 行 x 3 列 = 12 张。

    每格：slot（行优先）、rect、drag_point（卡心）、badge_roi（卡右上角标区）。
    注意 jdc_build_team.py:2093 的 build_character_slots 只切 3x2=6 张，
    历战候选列表实际是 4 行，不能直接复用。
    """

    rows = max(1, min(int(rows), len(LIST_TOP)))
    slots = []

    for row in range(rows):
        for col in range(SLOT_COLS):
            left = LIST_LEFT[col]
            top = LIST_TOP[row]
            slots.append({
                "slot": row * SLOT_COLS + col,
                "col": col,
                "row": row,
                "rect": [left, top, CARD_W, CARD_H],
                "drag_point": (left + CARD_W // 2, top + CARD_H // 2),
                "badge_roi": [
                    left + BADGE_OFFSET[0],
                    top + BADGE_OFFSET[1],
                    BADGE_SIZE[0],
                    BADGE_SIZE[1],
                ],
            })

    return slots


def slot_at_point(x, y):
    """屏幕点落在候选列表哪张卡上；不在列表内返回 None。"""

    for slot in build_character_slots():

        left, top, w, h = slot["rect"]

        if left <= x < left + w and top <= y < top + h:
            return slot["slot"]

    return None


# ============================================================
# 纯函数：角标解析
# ============================================================

def read_badges(ocr_results):
    """把「卡右上角标」的 OCR 结果收敛成 {slot: "02"}。

    ocr_results: 可迭代的 {"slot": int, "text": str}；只收 1-2 位数字，
    越界 slot 与非数字文本（等级 / LV / 空白）一律丢。
    """

    badges = {}

    for item in (ocr_results or []):

        if not isinstance(item, dict):
            continue

        try:
            slot = int(item.get("slot"))
        except (TypeError, ValueError):
            continue

        if not (0 <= slot < SLOT_COUNT):
            continue

        text = str(item.get("text") or "").strip()

        if re.fullmatch(r"\d{1,2}", text):
            badges[slot] = text.zfill(2)

    return badges


def _box_xywh(box):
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


def _has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text))


def classify_list_words(words):
    """把候选列表区的 OCR 词按卡槽分类成 (names, badges)。

    - 数字 1-2 位且落在卡右上（dy<0.25H、dx>0.6W）= 角标；
    - 含中文、不在标签黑名单、长度合理 = 角色名；
    - 其余（等级 / LV / 战力数字）丢弃。
    """

    names = {}
    badges = {}
    slot_boxes = {s["slot"]: s["rect"] for s in build_character_slots()}

    for word in (words or []):

        if not isinstance(word, dict):
            continue

        text = str(word.get("text") or "").strip()
        box = _box_xywh(word.get("box"))

        if not text or box is None:
            continue

        bx, by, bw, bh = box
        cx = bx + bw / 2.0
        cy = by + bh / 2.0
        slot = slot_at_point(cx, cy)

        if slot is None:
            continue

        left, top, w, h = slot_boxes[slot]
        rel_x = (cx - left) / float(w)
        rel_y = (cy - top) / float(h)

        if re.fullmatch(r"\d{1,2}", text):

            if rel_y < 0.25 and rel_x > 0.6:
                badges.setdefault(slot, text.zfill(2))

            continue

        if any(label in text for label in NAME_LABELS):
            continue

        if not _has_cjk(text):
            continue

        if len(text) > 8:
            continue

        names.setdefault(slot, text)

    return names, badges


#: 名字分离符：OCR 会读成 ・ ／ ． ／ • 等，归一化时一律吃掉。
NAME_SEPARATORS = ("·", "・", ".", "．", "•")

#: 允许相似度兜底的最短长度：2 字及以下必须精确命中。
#: 真机事故：OCR「昆仑」（23 级）被「短名被长名包含 -> ratio 0.99」并到
#: 「昆仑·不朽」（90 级），拖的是错卡，格 6 一直空着。
NAME_FUZZY_MIN_LEN = 3


def _normalize_name(text):
    flat = re.sub(r"\s+", "", str(text or ""))

    for mark in NAME_SEPARATORS:
        flat = flat.replace(mark, "")

    return flat


def _official_names():
    """characters.json ∪ 阵营表的正式名；同归一化名只留第一个（characters.json 优先）。"""

    names = []
    seen = set()

    for char in CHARACTERS:

        name = char.get("name")
        norm = _normalize_name(name)

        if norm and norm not in seen:

            seen.add(norm)
            names.append((name, norm))

    for norm, name in _faction_data()["names"].items():

        if norm and norm not in seen:

            seen.add(norm)
            names.append((name, norm))

    return names


def _closest_name(raw):
    """全表（characters.json ∪ 阵营表）找最接近的正式名；仅用于日志，不用于判定。"""

    best_name = None
    best_ratio = 0.0

    for name, real in _official_names():

        ratio = SequenceMatcher(None, raw, real).ratio()

        if ratio > best_ratio:

            best_ratio = ratio
            best_name = name

    return best_ratio, best_name


def faction_suffix(text):
    """按「·」等分隔符取末尾一段；末尾恰为历战 6 阵营之一才返回，否则 None。

    P-237h 收录不全的降级口径：characters.json 只有 41 条，真机「天丛云·山脉」
    不在表里。这类名字不能硬套到别的角色上，但可以按后缀归阵营（山脉）；
    「卡提那·联域」的 联域 不是历战阵营，返回 None，不当作候选。
    """

    raw = str(text or "").strip()

    for sep in NAME_SEPARATORS:

        if sep in raw:

            tail = _normalize_name(raw.rsplit(sep, 1)[1])

            return tail if tail in FACTIONS else None

    return None


def resolve_character_name(text):
    """把 OCR 名字对齐到正式名（characters.json ∪ characters_faction.json）；对不上返回 None。

    P-237h 严格化（真机事故：2 字「昆仑」被并到「昆仑·不朽」，拖错 23 级卡）：
      1) 归一化后精确相等直接返回——不再有「短名被长名包含 -> 0.99」这种假别名；
      2) alias（设备实测 OCR 误读，如「韵」→「袅韵」）先于任何模糊匹配；
      3) 2 字及以下必须精确，绝不走相似度；
      4) 唯一的模糊：长度 >= 3、similarity >= NAME_SIMILARITY_MIN，且相似名**唯一**；
    候选集是两表并集（125+ 角色），所以「昆仑」精确命中山脉的昆仑，
    不会被模糊到「昆仑·不朽」（不朽）——两边各自归自己阵营。
    解析失败一律 log.warning，写出 raw、最接近的正式名与 ratio，方便发现收录缺口。
    """

    raw = _normalize_name(text)

    if not raw:
        return None

    # 1) 精确命中（两表并集）：characters.json 优先。
    for name, norm in _official_names():

        if norm == raw:
            return name

    # 2) OCR 别名先于模糊：否则 2 字的「韵」永远对不上，3 字误读还可能被模糊到别处。
    alias = _faction_data()["alias_target"].get(raw)

    if alias:
        return alias

    if len(raw) < NAME_FUZZY_MIN_LEN:

        best_ratio, best_name = _closest_name(raw)
        log.warning(
            "[历战] 名字对不上（%d 字，只认精确）：%r；最接近 %r ratio=%.3f；"
            "characters.json 也没有，阵营表也没有",
            len(raw),
            str(text),
            best_name,
            best_ratio,
        )

        return None

    scored = []

    for name, real in _official_names():

        scored.append((SequenceMatcher(None, raw, real).ratio(), name))

    scored.sort(reverse=True)

    if scored and scored[0][0] >= NAME_SIMILARITY_MIN:

        similar = [name for ratio, name in scored if ratio >= NAME_SIMILARITY_MIN]

        if len(similar) == 1:
            return scored[0][1]

        log.warning(
            "[历战] 名字相似但不唯一，拒绝对齐：%r → %s（最高 ratio=%.3f）",
            str(text),
            similar,
            scored[0][0],
        )

        return None

    best_ratio, best_name = (scored[0] if scored else (0.0, None))
    log.warning(
        "[历战] 名字对不上：%r；最接近 %r ratio=%.3f（阈值 %.2f）；"
        "characters.json 也没有，阵营表也没有",
        str(text),
        best_name,
        best_ratio,
        NAME_SIMILARITY_MIN,
    )

    return None


# ---------------------------------------------------------------- 闭集后处理（P-250）
#: 字形混淆组：组内首字为「代表字」，其余字在 OCR 结果里可与之互换。
#: 真机 2026-11-29 23:44（虫洞）：「幽兰」被读成「楼兰」，两字名又只认精确 ⇒ 整阵营剔除。
#: 只收**真机见过**或字形几乎同构的字，宁少不多：组越大误并风险越高，
#: 真正兜底的是「闭集 + 唯一性」两道校验。
CONFUSABLE_GROUPS = (
    ("幽", "楼"),
    ("刃", "刀"),
    ("锋", "峰"),
    ("弦", "弘"),
    ("陨", "损"),
    ("袅", "鸢"),
    ("猁", "俐"),
    ("蛉", "伶"),
    ("蝽", "椿"),
)

#: 闭集内部的相似度下限（全表 NAME_SIMILARITY_MIN=0.75；闭集里只剩本阵营 10–24 人）。
#: 只对 3 字及以上的名字生效：2 字名差一个字 ratio 就是 0.500，靠相似度必误并，
#: 它们的形近误识只能走 CONFUSABLE_GROUPS 那条精确路径。
FACTION_SIMILARITY_MIN = 0.60

#: 闭集近似命中还要领先第二名多少，才算「唯一」。
FACTION_SIMILARITY_MARGIN = 0.05

#: 闭集也认不出的原始文本落盘位置（给将来微调 rec 攒样本）。
OCR_UNKNOWN_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "lastwar_ocr_unknown.jsonl",
)


def _confusable_key(text):
    """把混淆字统一成组内代表字，便于「楼兰 → 幽兰」这种形近误识对齐。"""

    flat = _normalize_name(text)
    table = {}

    for group in CONFUSABLE_GROUPS:

        head = group[0]

        for ch in group[1:]:

            table[ch] = head

    return "".join(table.get(ch, ch) for ch in flat)


def _faction_roster(faction):
    """该阵营的正式名单（阵营表 name_faction 反查）；faction 为空返回 []。"""

    if not faction:

        return []

    owner = _faction_data().get("name_faction") or {}
    roster = []

    for name, norm in _official_names():

        if owner.get(norm) == faction:

            roster.append(name)

    return roster


def _record_unknown_name(raw, faction, best_name, ratio):
    """闭集也认不出的名字追加到 jsonl（每行一条），失败只 warning 不影响主流程。"""

    try:

        record = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "raw": str(raw),
            "faction": faction,
            "closest": best_name,
            "ratio": round(float(ratio), 3),
        }

        parent = os.path.dirname(OCR_UNKNOWN_PATH)

        if parent and not os.path.isdir(parent):

            os.makedirs(parent, exist_ok=True)

        with open(OCR_UNKNOWN_PATH, "a", encoding="utf-8") as fp:

            fp.write(json.dumps(record, ensure_ascii=False) + "\n")

    except Exception as exc:  # noqa: BLE001

        log.warning("[历战] 认不出的名字落盘失败：%s", repr(exc))


def resolve_in_faction(text, faction, quiet=False):
    """闭集对齐（P-250）：只在 faction 自己的名单里找；找不到或不唯一返回 None。

    顺序：归一化精确 → 别名（必须仍属本阵营）→ 混淆归一后精确且唯一 →
    相似度（含混淆归一，阈值 FACTION_SIMILARITY_MIN）且唯一、并领先第二名 margin。
    闭集之外的人绝不拉进来：宁可返回 None（调用方 fail-closed），也不猜。
    """

    raw = _normalize_name(text)

    if not raw:

        return None

    roster = _faction_roster(faction)

    if not roster:

        return None

    by_norm = {_normalize_name(name): name for name in roster}

    # 1) 精确
    if raw in by_norm:

        return by_norm[raw]

    # 2) 别名（只认落在本阵营的）
    alias = _faction_data()["alias_target"].get(raw)

    if alias and alias in roster:

        return alias

    # 3) 混淆归一后精确且唯一
    key = _confusable_key(raw)
    hits = [name for name in roster if _confusable_key(name) == key]

    if len(hits) == 1:

        log.info(
            "[历战] 闭集对齐（形近字）：%r → %r（阵营=%s）",
            str(text),
            hits[0],
            faction,
        )

        return hits[0]

    if len(hits) > 1:

        if not quiet:

            log.warning(
                "[历战] 闭集形近命中不唯一：%r → %s（阵营=%s）",
                str(text),
                hits,
                faction,
            )

        return None

    # 4) 闭集内相似度（2 字名不参与：差一个字就有 0.500，必误并）
    if len(raw) < NAME_FUZZY_MIN_LEN:

        if not quiet:

            log.warning(
                "[历战] 闭集也认不出（%d 字，形近表未收录）：%r（阵营=%s）——已记录原始文本",
                len(raw),
                str(text),
                faction,
            )

            _record_unknown_name(text, faction, None, 0.0)

        return None

    scored = sorted(
        (
            (SequenceMatcher(None, key, _confusable_key(name)).ratio(), name)
            for name in roster
        ),
        reverse=True,
    )

    if not scored:

        return None

    best_ratio, best_name = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else 0.0

    if best_ratio >= FACTION_SIMILARITY_MIN and (best_ratio - runner_up) >= FACTION_SIMILARITY_MARGIN:

        log.info(
            "[历战] 闭集近似对齐：%r → %r（阵营=%s，ratio=%.3f，次高 %.3f）",
            str(text),
            best_name,
            faction,
            best_ratio,
            runner_up,
        )

        return best_name

    if not quiet:

        log.warning(
            "[历战] 闭集也认不出：%r（阵营=%s，最高 %r ratio=%.3f，次高 %.3f）",
            str(text),
            faction,
            best_name,
            best_ratio,
            runner_up,
        )

        _record_unknown_name(text, faction, best_name, best_ratio)

    return None


# ============================================================
# 纯函数：选人
# ============================================================

def _validate_cells(cells):
    """校验勾选格：整数、0-8、不重复。返回 (clean, error)。"""

    clean = []

    for value in (cells or []):

        if isinstance(value, bool) or not isinstance(value, int):
            return [], "勾选格必须是整数：%r" % (value,)

        if not (0 <= value <= 8):
            return [], "勾选格越界（内部只允许 0-8，面板 1–9）：%r" % (value,)

        if value in clean:
            return [], "勾选格重复：%r" % (value,)

        clean.append(value)

    return clean, ""


def pick_candidates(chars, badges, faction_hit, need=2, cells=None, faction=""):
    """从「阵营命中 + 无角标 + 单格」的卡里挑 need 个人，只放进 cells 里的格。

    chars: characters.json 的 list
    badges: {slot: "02"}（有角标 = 已在别的编队）
    faction_hit: {角色名: slot}
    need: 要换几个人
    cells: 用户勾选、允许我们动的格子（index 0-8），长度必须 >= need

    排序：无角标 + 单格（按 slot 升序，即视觉左上到右下）> 其余全部排除；
    2 格角色严格不用（用户 21:58 明确要求），即使九宫格空着也不放行。

    返回 {"ok", "chosen": [{name, slot, cell, width}], "reason", "stats"}；
    任何一项不满足都返回 ok=False 且 chosen=[]（零动作）。
    """

    stats = {
        "faction_hits": 0,
        "eligible": 0,
        "two_cell_excluded": 0,
        "badged_excluded": 0,
        "unknown_excluded": 0,
        "cells": 0,
        "need": int(need or 0),
    }

    clean_cells, cell_error = _validate_cells(cells)

    if cell_error:
        return _pick_fail(cell_error, stats)

    stats["cells"] = len(clean_cells)

    try:
        need = int(need)
    except (TypeError, ValueError):
        return _pick_fail("need 不是整数：%r" % (need,), stats)

    if need < 1:
        return _pick_fail("need 必须 >= 1：%r" % (need,), stats)

    if len(clean_cells) < need:
        return _pick_fail(
            "勾选格不足：勾了 %d 格，需要 %d 格（换 %d 人就要勾 %d 格）"
            % (len(clean_cells), need, need, need),
            stats,
        )

    if not faction_hit:
        return _pick_fail(
            "%s筛选后候选列表 0 命中（OCR 没读到该阵营任何角色名）" % (faction or ""),
            stats,
        )

    cells_sorted = sorted(clean_cells)
    eligible = []

    for name, slot in faction_hit.items():

        stats["faction_hits"] += 1

        try:
            slot = int(slot)
        except (TypeError, ValueError):
            stats["unknown_excluded"] += 1
            continue

        if not (0 <= slot < SLOT_COUNT):
            stats["unknown_excluded"] += 1
            continue

        if slot in badges:
            stats["badged_excluded"] += 1
            continue

        char = _by_name(name) or _by_name(resolve_character_name(name) or "") or {"name": name}

        if name in TWO_CELL_NAMES:

            width = 2

        else:

            width = cell_width(char) if char.get("buffPattern") else 1

        if width != 1:
            # 用户 21:58：2 格角色严格不用，走到这里一律跳过（不做空位够就用的降级）
            stats["two_cell_excluded"] += 1
            continue

        eligible.append({"name": name, "slot": slot, "width": width})

    stats["eligible"] = len(eligible)
    eligible.sort(key=lambda item: item["slot"])

    chosen = []

    for index, item in enumerate(eligible[:need]):
        chosen.append({
            "name": item["name"],
            "slot": item["slot"],
            "cell": cells_sorted[index],
            "width": item["width"],
        })

    if len(chosen) < need:

        return _pick_fail(
            "可换人角色不足：实得 %d，需要 %d；排除 2 格 %d 个、有角标 %d 个"
            % (len(chosen), need, stats["two_cell_excluded"], stats["badged_excluded"]),
            stats,
        )

    reason = "已选 %d 人：%s" % (
        len(chosen),
        "、".join(
            "%s(slot%d→格%d)" % (c["name"], c["slot"], cell_label(c["cell"]))
            for c in chosen
        ),
    )

    return {"ok": True, "chosen": chosen, "reason": reason, "stats": stats}


def _pick_fail(reason, stats):

    return {"ok": False, "chosen": [], "reason": reason, "stats": stats}


# ============================================================
# 纯函数：棋盘像素判据（抄 jdc_build_team.py:847-963 的读法）
# ============================================================

def _to_rgb_array(image):
    """接受 路径 / PIL.Image / numpy 数组，统一成 (h, w, 3) 的 float 数组。"""

    import numpy as np

    if isinstance(image, np.ndarray):
        array = image
    elif hasattr(image, "convert"):
        array = np.asarray(image.convert("RGB"))
    else:
        from PIL import Image

        array = np.asarray(Image.open(str(image)).convert("RGB"))

    if array.ndim != 3 or array.shape[2] < 3:
        raise ValueError("图像通道数异常：%r" % (getattr(array, "shape", None),))

    return array[:, :, :3].astype("float32")


def _cell_lum_stats(array, index, roi=None):
    """某格的亮度 (mean, std)，内缩 22/28 后取前 3 通道均值。"""

    if not isinstance(index, int) or isinstance(index, bool) or not (0 <= index <= 8):
        return None

    x, y, w, h = list(roi or FORMATION_ROI)[:4]
    cw = w / 3.0
    ch = h / 3.0
    row, col = divmod(index, 3)

    x0 = int(x + col * cw + CELL_INSET_X)
    y0 = int(y + row * ch + CELL_INSET_Y)
    x1 = int(x + (col + 1) * cw - CELL_INSET_X)
    y1 = int(y + (row + 1) * ch - CELL_INSET_Y)

    height, width = array.shape[0], array.shape[1]

    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        return None

    crop = array[y0:y1, x0:x1, :]

    if crop.size == 0:
        return None

    lum = crop.reshape(-1, 3).mean(axis=1)

    return float(lum.mean()), float(lum.std())


def cell_state_from_stats(mean, std):
    """占用判据：够亮够花 = occupied；够暗 = empty；中间地带 = unknown。"""

    if mean is None or std is None:
        return "unknown"

    if mean >= OCCUPIED_MIN_MEAN and std >= OCCUPIED_MIN_STD:
        return "occupied"

    if mean <= EMPTY_MAX_MEAN:
        return "empty"

    return "unknown"


def _seam_min_mean(array, cell, roi=None):
    """上下两格接缝处「最暗一行」的平均亮度；cell 是上面那一格（0 基）。"""

    if not isinstance(cell, int) or isinstance(cell, bool):
        return None

    if not (0 <= cell < 6):
        return None

    x, y, w, h = list(roi or FORMATION_ROI)[:4]
    cw = w / 3.0
    ch = h / 3.0
    row, col = divmod(cell, 3)

    x0 = int(x + col * cw + TALL_SEAM_INSET)
    x1 = int(x + (col + 1) * cw - TALL_SEAM_INSET)
    yb = int(y + (row + 1) * ch)
    y0 = yb - TALL_SEAM_HALF
    y1 = yb + TALL_SEAM_HALF

    height, width = array.shape[0], array.shape[1]

    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        return None

    band = array[y0:y1, x0:x1, :]
    rows = band.reshape(band.shape[0], -1, 3).mean(axis=(1, 2))

    if not rows.size:
        return None

    return float(rows.min())


def merge_tall_cells(cells, expected, array=None, roi=None):
    """把「一张竖长卡被读成两格」的占用格列表合并回一张卡；合不了返回 None。

    expected 是上阵人数（声明的卡张数）。占用格多于人数、且多出来的格正好能按
    「同列上下相邻」解释时才算合并成功——否则宁可返回 None 让上层降级，也不猜。
    """

    merged = sorted(int(cell) for cell in cells or [])

    if expected is None or len(merged) <= int(expected):
        return merged

    needed = len(merged) - int(expected)
    log.info(
        "[历战] 格位归一：占用格 %d 个多于上阵数 %d，按竖长卡尝试合并 %d 对",
        len(merged),
        int(expected),
        needed,
    )

    while len(merged) > int(expected):

        candidates = [cell for cell in merged if cell + CELL_COLUMNS in merged]

        if not candidates:
            log.warning("[历战] 格位归一失败：没有同列上下相邻的占用格可合并：%s", merged)
            return None

        scored = []

        for cell in candidates:
            seam = _seam_min_mean(array, cell, roi) if array is not None else None
            scored.append((seam is not None, seam if seam is not None else -1.0, cell))

        scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
        found, seam, best = scored[0]

        runner_up = None

        for ok, value, cell in scored:
            if cell != best and ok and (runner_up is None or value > runner_up):
                runner_up = value

        accepted = found and (
            seam >= TALL_SEAM_MIN_MEAN
            or (
                seam >= TALL_SEAM_MIN_RELAX
                and (runner_up is None or seam >= runner_up * TALL_SEAM_RATIO)
            )
        )

        if not accepted:
            log.warning(
                "[历战] 格位归一失败：格 %d 与格 %d 的接缝最暗行 %.1f 不过判据"
                "（≥%.1f，或 ≥%.1f 且比次亮 %.1f 高 %.0f%%），不认作竖长卡（候选：%s）",
                cell_label(candidates[0]),
                cell_label(candidates[0] + CELL_COLUMNS),
                seam,
                TALL_SEAM_MIN_MEAN,
                TALL_SEAM_MIN_RELAX,
                -1.0 if runner_up is None else runner_up,
                (TALL_SEAM_RATIO - 1.0) * 100.0,
                [
                    "格%d/格%d=%.1f" % (cell_label(cell), cell_label(cell + CELL_COLUMNS), value)
                    for _ok, value, cell in scored
                ],
            )
            return None

        merged.remove(best + CELL_COLUMNS)

        log.info(
            "[历战] 格位归一：格 %d 与格 %d 的接缝最暗行 %.1f（次亮候选 %s）判为一张竖长卡，"
            "按上格保留（合并后 %d 格）",
            cell_label(best),
            cell_label(best + CELL_COLUMNS),
            seam,
            "无" if runner_up is None else "%.1f" % runner_up,
            len(merged),
        )

    return merged


def _box_center(box):
    """OCR box (x, y, w, h) -> 中心点；非法 box 返回 None。"""

    try:
        x, y, w, h = [int(v) for v in list(box)[:4]]
    except (TypeError, ValueError, IndexError):
        return None

    if w <= 0 or h <= 0:
        return None

    return (x + w // 2, y + h // 2)


def _find_word_center(rows, word):
    """在一批 OCR 行里找 word 的 box 中心；精确命中优先，找不到返回 None。"""

    best = None

    for row in rows or []:

        text = re.sub(r"\s+", "", str((row or {}).get("text") or ""))
        if word not in text:
            continue

        center = _box_center((row or {}).get("box") or [])
        if center is None:
            continue

        if text == word:
            return center

        if best is None:
            best = center

    return best


def dialog_buttons(rows):
    """「确定」+「取消」两个按钮都在 -> 返回两点；否则 None（通用模态框判据）。"""

    confirm = _find_word_center(rows, DIALOG_CONFIRM_WORD)
    cancel = _find_word_center(rows, DIALOG_CANCEL_WORD)

    if not confirm or not cancel:
        return None

    return {"confirm": confirm, "cancel": cancel}


def parse_remove_dialog(rows):
    """识别「是否把角色移除出队伍？」弹窗。

    双锚：正文命中 REMOVE_DIALOG_WORDS **且** 有「取消」按钮（正文+按钮一起认，
    避免把别的提示框当成撤人确认）。「确定」文字没读到时 confirm 为 None，由调用方
    退回 REFERENCE_CONFIRM_POINT 并把参考坐标/实点写进日志。
    """

    body = ""

    for row in rows or []:

        text = str((row or {}).get("text") or "")
        if any(word in text for word in REMOVE_DIALOG_WORDS):
            body = text
            break

    if not body:
        return None

    cancel = _find_word_center(rows, DIALOG_CANCEL_WORD)
    if not cancel:
        return None

    return {
        "body": body,
        "cancel": cancel,
        "confirm": _find_word_center(rows, DIALOG_CONFIRM_WORD),
    }


def modal_present(rows):
    """画面里是否有模态弹窗（撤人确认框、或任意带「确定/取消」/「提示」的提示框）。"""

    if parse_remove_dialog(rows):
        return True

    if dialog_buttons(rows):
        return True

    return any("提示" in str((row or {}).get("text") or "") for row in rows or [])


def scan_dialog(context, image):
    """扫一次弹窗 ROI：返回 (rows, remove_info, modal)。读 OCR 异常按「没弹窗」处理。"""

    try:
        rows = _ocr_words(context, image, DIALOG_ROI)
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 弹窗扫描失败：%s", repr(exc))
        rows = []

    return rows, parse_remove_dialog(rows), modal_present(rows)


def read_cell_state(image, index, roi=None, context=None):
    """格子三态读数：occupied / empty / unknown。

    fail-closed（P-237e）：传了 context 就先扫弹窗 ROI——画面被模态框压暗时一律
    unknown。弹窗压暗会让亮度整体下降，旧判据会把「还在棋盘上的卡」读成 empty，
    正是换队失败的根因，宁可 unknown 让上层重试也不要猜。
    """

    if context is not None:

        _rows, _info, modal = scan_dialog(context, image)
        if modal:
            log.info("[历战] 棋盘读数：画面有模态弹窗，格 %r 记 unknown", cell_label(index))
            return "unknown"

    try:
        array = _to_rgb_array(image)
    except Exception:
        return "unknown"

    stats = _cell_lum_stats(array, index, roi)

    if stats is None:
        return "unknown"

    return cell_state_from_stats(*stats)


def board_states(image, roi=None, context=None):
    """9 格状态列表（行优先）；读不出图的格记 unknown。

    传 context 时先看有没有模态弹窗：有则 9 格全部 unknown（不许把压暗页当空棋盘）。
    """

    if context is not None:

        _rows, _info, modal = scan_dialog(context, image)
        if modal:
            log.info("[历战] 棋盘读数：画面有模态弹窗，9 格全部 unknown")
            return ["unknown"] * 9

    try:
        array = _to_rgb_array(image)
    except Exception as exc:
        log.warning("读棋盘失败：%s", repr(exc))
        return ["unknown"] * 9

    states = []

    for index in range(9):

        stats = _cell_lum_stats(array, index, roi)
        states.append("unknown" if stats is None else cell_state_from_stats(*stats))

    return states


def _state_at(states, cell):
    """九格读数里取该格三态；越界/非整数按 unknown（与 read_cell_state 同口径）。"""

    if (
        not isinstance(cell, int)
        or isinstance(cell, bool)
        or not (0 <= cell < len(states or []))
    ):
        return "unknown"

    return states[cell]


def _cell_text(cell):
    """格号文本（面板 1 基）；非法值原样标注，别在这里抛异常。"""

    try:
        return "格%d" % (cell_label(cell),)
    except (TypeError, ValueError):
        return "格 %r（非法）" % (cell,)


def verify_cell_empty(image, index, roi=None, context=None):
    """该格确认是空的（unknown 一律当「不是空的」）。"""

    return read_cell_state(image, index, roi=roi, context=context) == "empty"


def verify_cell_occupied(image, index, roi=None, context=None):
    """该格确认被占（unknown 一律当「没占上」）。"""

    return read_cell_state(image, index, roi=roi, context=context) == "occupied"


# ============================================================
# 待办状态
# ============================================================

def request_team(faction, cells, need=2):
    """登记一次换人待办（由上层任务/节点或其它 action 调用）。

    cells 用 0–8（r*3+c，左上起横行）；interface 的 1–9 由上层换算（cell = n-1），
    本函数只接受 0–8，传 9 会当成越界拒掉。
    """

    if faction not in FACTIONS:
        raise ValueError(
            "未知阵营 %r：历战试炼只有 %s" % (faction, "/".join(FACTIONS))
        )

    clean, error = _validate_cells(list(cells or []))

    if error:
        raise ValueError(error)

    if not clean:
        raise ValueError("勾选格为空：至少勾 1 格")

    try:
        need = int(need)
    except (TypeError, ValueError):
        raise ValueError("need 不是整数：%r" % (need,))

    if need < 1:
        raise ValueError("need 必须 >= 1：%r" % (need,))

    if len(clean) < need:
        raise ValueError(
            "勾选格不足：勾了 %d 格，need=%d" % (len(clean), need)
        )

    _STATE["pending"] = {
        "faction": faction,
        "cells": sorted(clean),
        "need": need,
        "created_at": time.time(),
    }

    log.info(
        "[历战] 登记换人待办：阵营=%s 勾选格=%s need=%d",
        faction,
        [cell_label(cell) for cell in sorted(clean)],
        need,
    )


def take_request():
    """取出待办（取一次即清空）。"""

    pending = _STATE.get("pending")
    _STATE["pending"] = None

    return pending


def _record(ok, reason, **extra):

    entry = {"ok": bool(ok), "reason": str(reason), "at": time.time()}
    entry.update(extra)
    _STATE["last"] = entry

    return entry


def _skip(reason, **extra):
    """fail-closed 出口：只留痕，不盲点。"""

    entry = _record(False, reason, **extra)
    log.warning("[历战] 跳过：%s", reason)
    diag.notify("历战 编队换人跳过：%s" % (reason,), level="warn")

    return entry


def last_result():
    """最近一次换人的结果（上层 run_task 之后读它决定「这档打不打」）。

    返回 dict 副本：{"ok": bool, "reason": str, "at": float, ...}
    （成功时带 faction/cells/chosen/stats）。从未跑过返回 {}。
    """

    last = _STATE.get("last")

    return dict(last) if isinstance(last, dict) else {}


# ============================================================
# 薄 I/O 封装（测试 monkeypatch 这些）
# ============================================================

def _screencap(context):

    return context.tasker.controller.post_screencap().wait().get()


def _click(context, x, y):

    context.tasker.controller.post_click(int(x), int(y)).wait()


def _swipe(context, sx, sy, tx, ty, duration=TEAM_SWIPE_DURATION):

    context.tasker.controller.post_swipe(
        int(sx), int(sy), int(tx), int(ty), int(duration)
    ).wait()


def _ocr_words(context, image, roi):
    """ROI 内 OCR，返回 [{"text": str, "box": (x,y,w,h)}]；异常按空结果处理。"""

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

        log.warning("[历战] OCR 异常：%s", repr(exc))

        return []

    if not result:
        return []

    candidates = [getattr(result, "best_result", None)]
    candidates.extend(getattr(result, "all_results", None) or [])

    words = []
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
        words.append({"text": str(text), "box": box})

    return words


def read_team_count(context, image):
    """读左上「上阵 x/5」，返回 0..5；读不到 / 解析不出一律返回 None（绝不猜）。

    P-237f：上阵已满（5/5）时往空格里拖第 6 人，游戏只会弹「无法放置」toast 且格子不变；
    所以拖之前必须先读这个数，读不到就按「不做容量判断」处理，由拖入后的占用校验兜底。
    """

    try:
        rows = _ocr_words(context, image, TEAM_COUNT_ROI)
    except Exception as exc:  # noqa: BLE001 - OCR 读不到不算致命

        log.warning("[历战] 读上阵计数失败：%s", repr(exc))
        return None

    for row in rows or []:

        text = str(row.get("text") or "")
        match = re.search(TEAM_COUNT_PATTERN, text)

        if not match:
            continue

        try:
            count = int(match.group(1))
        except (TypeError, ValueError):
            continue

        if 0 <= count <= TEAM_CAP:
            return count

        log.warning("[历战] 上阵计数越界：text=%r 解析出 %r", text, count)
        return None

    return None


def read_place_blocked(context, image):
    """toast 里出现「无法放置」= 游戏拒绝了这次拖入（通常是上阵人数已满）。"""

    try:
        rows = _ocr_words(context, image, TOAST_ROI)
    except Exception as exc:  # noqa: BLE001

        log.warning("[历战] 读拖入提示失败：%s", repr(exc))
        return False

    for row in rows or []:

        if PLACE_BLOCK_WORD in str(row.get("text") or ""):
            return True

    return False


def _anchor_visible(context, image):
    """编队页锚点：左列「清空队伍」在不在。"""

    for word in _ocr_words(context, image, TEAM_PANEL_ROI):

        flat = str(word.get("text") or "").replace(" ", "")

        if any(anchor in flat for anchor in ANCHOR_WORDS):
            return True

    return False


def _team_page_visible(context, image):
    """队伍页锚点：「开始行动」在不在（roi 与 pipeline 一致）。"""

    for word in _ocr_words(context, image, TEAM_PAGE_ROI):

        flat = str(word.get("text") or "").replace(" ", "")

        if any(anchor in flat for anchor in TEAM_PAGE_WORDS):
            return True

    return False


def _enter_formation(context, image):
    """保证在编队页：已在 → 原样返回；在队伍页 → 点角色卡进编队页再确认一次。

    返回 (ok, image, reason)。ok 为 False 时 reason 一定可读（含「编队页」），
    调用方必须 fail-closed：不盲点格子、不盲点返回键。
    """

    if _anchor_visible(context, image):
        return True, image, ""

    if not _team_page_visible(context, image):

        return (
            False,
            image,
            "认不到编队页锚点（「清空队伍」不在 roi=%s），也不在队伍页"
            "（「开始行动」不在 roi=%s）：不盲点格子，先人眼确认停在队伍页再跑"
            % (TEAM_PANEL_ROI, TEAM_PAGE_ROI),
        )

    diag.stage(
        "历战·编队换人",
        "在队伍页：点角色卡 (%d,%d) 进编队页" % ROLE_CARD_POINT,
        result="navigate",
    )

    last_reason = ""

    for attempt in range(1, ROLE_CARD_TRIES + 1):

        try:
            _click(context, ROLE_CARD_POINT[0], ROLE_CARD_POINT[1])
        except Exception as exc:  # noqa: BLE001

            return (
                False,
                image,
                "点队伍页角色卡进编队页失败：%s（页面停留，交上层恢复）" % (repr(exc),),
            )

        time.sleep(FORMATION_SETTLE)

        try:
            image = _screencap(context)
        except Exception as exc:  # noqa: BLE001

            return False, image, "点角色卡进编队页后读屏失败：%s" % (repr(exc),)

        if _anchor_visible(context, image):
            return True, image, ""

        last_reason = (
            "在队伍页点了角色卡 (%d,%d) %d 次，仍认不到编队页锚点「清空队伍」（roi=%s）"
            % (ROLE_CARD_POINT[0], ROLE_CARD_POINT[1], attempt, TEAM_PANEL_ROI)
        )

        log.warning("[历战] %s（第 %d/%d 次）", last_reason, attempt, ROLE_CARD_TRIES)

    return False, image, last_reason + "：不盲点格子，先人眼确认编队页再跑"


def _filter_panel_visible(context, image):

    for word in _ocr_words(context, image, FILTER_PANEL_ROI):

        flat = str(word.get("text") or "").replace(" ", "")

        if any(anchor in flat for anchor in FILTER_PANEL_WORDS):
            return True

    return False


def _apply_faction_filter(context, faction):
    """筛选 → 所属小队 → 阵营 chip → 确定；面板没打开或没这个 chip 返回 False。"""

    chip = FACTION_CHIP.get(faction)

    if chip is None:
        log.error("[历战] 没有阵营 %r 的 chip 坐标", faction)
        return False

    # P-241：同一个阵营已经筛好就直接沿用——再点一次 chip 是「开关」，会把筛选关掉，
    # 也会让列表行与已读到的 slot 错开（这就是 17:06 那轮拖不中的根源）。
    pinned = _SWAP.get("pinned_faction")

    if pinned == faction:

        log.info("[历战] 候选筛选已钉住为「%s」，沿用当前列表（P-241）", faction)

        return True

    if pinned:

        _SWAP["pinned_faction"] = None

    # P-247：先复位成「全部」再点目标阵营。游戏里阵营 chip 是开关，直接点新 chip
    # 会与上一次的筛选并集（真机 2026-11-29 13:26：上一轮筛的是「山脉」，这一轮
    # 点「气象」后列表仍是两者交集 ⇒ 空 ⇒ 候选里找不到「裂空」，换人中途失败）。
    _reset_faction_filter(context)

    _click(context, *FILTER_BUTTON)
    time.sleep(0.6)

    if not _filter_panel_visible(context, _screencap(context)):

        log.error("[历战] 点筛选后没看到筛选面板（所属小队/重置），不盲点 chip")

        return False

    _click(context, *chip)
    time.sleep(0.3)
    _click(context, *FILTER_CONFIRM)
    time.sleep(0.8)

    # P-241：从这里到拖拽结束，筛选项保持「<faction>」不动。
    _SWAP["pinned_faction"] = faction

    return True


def _ensure_faction_filter(context, faction):
    """P-249：撤人之后**重新**筛一次阵营并复核，不沿用 pin。

    用户 2026-11-29 23:54 拍板：「先拖下，再筛选拉人」。真机第 3 轮（23:30 / 23:41）
    两次「撤人后候选列表里找不到 X」都发生在撤人之后：撤人要进队伍页认人，回来时
    筛选已被复位成「全部」、列表也滚过，pin 记的是旧状态。与其想办法保住旧筛选，
    不如把顺序改成「撤完再筛」——筛是幂等的，重点卡也不会因此漂移。

    返回 True 只在「重筛动作成功」且（读得到时）右上角确实是「筛选中」；读不到文案
    只记 warning 不算失败（真机偶发 OCR 不到，拖拽落点由名字框决定，不依赖这次读数）。
    """

    _SWAP["pinned_faction"] = None

    if not _apply_faction_filter(context, faction):

        log.error(
            "[历战] 撤人后重筛「%s」失败：点「筛选」没看到面板，或该阵营 chip 不可用",
            faction,
        )

        return False

    state = _read_filter_state(context, _screencap(context))

    if state is None:

        log.warning("[历战] 重筛「%s」后读不到右上角按钮文案，按已生效继续", faction)

        return True

    if state != FILTER_WORDS[0]:

        log.error(
            "[历战] 重筛「%s」后按钮文案是「%s」而不是「%s」，判定筛选未生效",
            faction,
            state,
            FILTER_WORDS[0],
        )

        return False

    log.info("[历战] 已重新筛好「%s」（按钮=%s），开始定位拖入", faction, state)

    return True


# ============================================================
# Custom action 实体
# ============================================================

def _param(argv):
    """Custom action 参数：JSON 字符串（与仓库其它 action 一致）。"""

    raw = getattr(argv, "custom_action_param", None) or {}

    if isinstance(raw, str):

        try:
            raw = json.loads(raw) if raw.strip() else {}
        except (json.JSONDecodeError, TypeError):
            log.warning("[历战] custom_action_param 不是合法 JSON：%r", raw)
            raw = {}

    return raw if isinstance(raw, dict) else {}


def _resolve_request(argv):
    """取本次待办：优先 request_team 登记的，其次节点参数。"""

    pending = take_request()

    if pending:
        return pending

    param = _param(argv)

    if not param:
        return None

    faction = str(param.get("faction") or "").strip()
    cells = param.get("cells")

    if not faction or not isinstance(cells, list):
        return None

    try:
        need = int(param.get("need") or 2)
    except (TypeError, ValueError):
        need = 2

    return {"faction": faction, "cells": cells, "need": need, "created_at": time.time()}


def _read_candidates(context, image):
    """一次 OCR 读完候选列表：返回 (names, badges)。"""

    words = _ocr_words(context, image, LIST_ROI)

    return classify_list_words(words)


def _faction_hits(names, faction=None):
    """把 OCR 名字对齐成正式名：{正式名: slot}；同一正式名只认第一次出现。

    P-238：成员判定扩成「阵营表 faction_of(real) == faction」或「名字 ·后缀 == faction」，
    两条都算。这样无后缀的「袅韵」也归乐团；「昆仑」（山脉）与「昆仑·不朽」（不朽）、
    「卡提那」（灭刃）与「卡提那·联域」（联域）各归各的，不会因为模糊相近互相串。
    传 faction 时只保留该阵营成员（调用方已按阵营筛过列表，这里是第二道保险）；
    不传则返回全部可解析名字（撤人后查候选是否回来时需要）。

    P-237h 收录不全的降级口径：解析不到正式名时，若名字带「·阵营」后缀且后缀是
    历战 6 阵营之一，就按 **OCR 原名占位** 保留一张票（只用于阵营归属，不冒充任何
    角色）；无后缀又查不到的卡不当作任何阵营候选——宁可少一张，也不能拖错卡。
    解析失败的名单汇总成一条 WARNING（点名「阵营表也没有」），不再静默丢弃。

    P-238 阵营表未收录（owner 与后缀都查不到，如 洛贝拉/乌琳）的卡**不当作任何阵营
    候选**（fail-closed，与原口径一致）：宁可少一张，也不能因为表缺人就放它进别的
    阵营去拖错卡；这类卡只汇总一条 INFO 点名，便于后续补表。
    """

    hits = {}
    unresolved = []
    unowned = []

    for slot, raw in sorted(names.items()):

        real = resolve_character_name(raw)

        if real:

            if faction:

                owner = faction_of(real)
                suffix = faction_suffix(real)

                # 阵营表没收录、也没有 ·后缀 的卡（如 harvest 的 unresolved：洛贝拉/乌琳）：
                # fail-closed 丢弃并汇总点名；**已知属于别的阵营**的卡同样丢弃，防止
                # 模糊/OCR 把外阵营的人算进来。
                if owner != faction and suffix != faction:
                    if owner is None and suffix is None:
                        unowned.append(real)
                    continue

            if real not in hits:
                hits[real] = slot

            continue

        # P-250：闭集后处理。解析不到正式名时，先在**当前阵营名单**里对齐一次
        # （真机：'楼兰' 其实就是虫洞的 '幽兰'，字形误识 + 两字名只认精确 ⇒ 整张卡丢掉）。
        # 单字（「级」「林」这类列表装饰/残字）不进闭集，也别往样本文件里灌噪声。
        if faction and len(_normalize_name(raw)) >= 2:

            closed = resolve_in_faction(raw, faction)

            if closed:

                if closed not in hits:
                    hits[closed] = slot

                continue

        suffix = faction_suffix(raw)

        if suffix and (not faction or suffix == faction) and raw not in hits:
            hits[raw] = slot

        unresolved.append((raw, suffix))

    if unowned:

        log.info(
            "[历战] 阵营表无归属的卡 %d 张，不当作任何阵营候选：%s",
            len(unowned),
            "、".join(unowned),
        )

    if unresolved:

        log.warning(
            "[历战] 未收录/对不上的卡 %d 张：%s（阵营表也没有；按后缀归到阵营的保留 "
            "OCR 原名占位，无后缀的不当作任何阵营候选）",
            len(unresolved),
            "、".join(
                "%r%s" % (raw, "→" + suffix if suffix else "")
                for raw, suffix in unresolved
            ),
        )

    return hits


def _candidate_name_keys(context, image):
    """把当前帧候选列表的 OCR 名字归一成身份键集合（精确名优先）。"""

    try:
        names, _badges = _read_candidates(context, image)
    except Exception as exc:  # noqa: BLE001 - 名单读失败按空集合，由调用方判空
        log.warning("[历战] 读候选名单失败：%s", repr(exc))
        return set()

    keys = set()

    for raw in (names or {}).values():
        plain = str(raw or "").strip()
        if not plain:
            continue
        keys.add(resolve_character_name(plain) or _normalize_name(plain))

    return {key for key in keys if key}


def _scan_candidate_names(context, slow=False):
    """读候选名单身份键；slow=True 时向下再向上各滚一屏取并集。

    P-239：撤人认人只比较「撤前/撤后可见名单」，不点格、不开详情页。
    慢扫用于按名字定位（被撤的卡可能在当前屏外），快读用于 diff（前后同一窗口）。
    """

    keys = _candidate_name_keys(context, _screencap(context))

    if not slow:
        return keys

    for sx, sy, tx, ty in (CANDIDATE_SCAN_DOWN, CANDIDATE_SCAN_UP):
        try:
            _swipe(context, sx, sy, tx, ty)
            time.sleep(CANDIDATE_SCAN_SETTLE)
        except Exception as exc:  # noqa: BLE001 - 滚不动就用手上的名单
            log.warning("[历战] 扫描候选名单时滑动失败：%s", repr(exc))
            break
        keys |= _candidate_name_keys(context, _screencap(context))

    return keys


#: P-243：本轮换人是否已经真的改动过队伍。_clear_cell 确认格空的那一刻置 dirty，
#: 失败收尾据此决定「不需要还原」还是「必须还原/必须请用户手动补回」。
_SWAP = {
    "dirty": False,
    "unknown_cell": None,
    "page_lost": False,
    "place_retry": False,
    #: P-250：当前换的阵营（闭集后处理用）；None = 没有阵营上下文，按全表口径。
    "faction": None,
}


def _reset_swap_state():
    _SWAP["dirty"] = False
    _SWAP["unknown_cell"] = None
    _SWAP["page_lost"] = False
    _SWAP["place_retry"] = False
    #: P-241：当前钉住的阵营筛选（None = 未钉住 / 列表为「全部」）。
    _SWAP["pinned_faction"] = None
    #: P-250：阵营上下文由 _apply_plan 按本次任务设置。
    _SWAP["faction"] = None

def classify_team_names(words):
    """把队伍页名字行 OCR 词过滤成角色名列表（按 x 从左到右，去重）。

    只用于候选名单 diff 失败后的兜底认人：过滤「等级」等标签、纯数字/LV 串、
    非中文和超长串；宁可读不全（调用方 fail-closed），不接受垃圾名字。
    """

    names = []
    seen = set()

    def _x_of(word):
        box = _box_xywh(word.get("box"))
        return box[0] if box else 0

    for word in sorted(words or [], key=_x_of):

        if not isinstance(word, dict):
            continue

        text = re.sub(r"\s+", "", str(word.get("text") or "").strip())

        if not text or len(text) > 8:
            continue

        if any(label in text for label in NAME_LABELS):
            continue

        if not _has_cjk(text):
            continue

        key = _normalize_name(text)

        if not key or key in seen:
            continue

        seen.add(key)
        names.append(text)

    return names


def _read_team_names(context, image):
    """队伍页 5 张卡的名字（逐卡窄 ROI；读不出正式名就保留 OCR 原文）。

    P-244：整条横带会把上沿「等级.90」的残字读成「手级」，5 人队伍读出 6 个名字，
    兜底认人因此整体不可用。这里逐卡读、逐卡判，读不出就少一个（调用方 fail-closed）。
    """

    names = []
    seen = set()

    for roi in TEAM_NAME_SLOTS:

        for word in _ocr_words(context, image, roi):

            text = re.sub(r"\s+", "", str(word.get("text") or "").strip())

            if len(text) < 2 or len(text) > 8 or not _has_cjk(text):
                continue

            if any(label in text for label in NAME_LABELS):
                continue

            # 「等级」标签在 y≈387，压进 ROI 上沿后会被读成「手级」这种残字：
            # 名字框实测 y=401..409、高 16..27，残字框矮且顶边靠上，用高度+顶边筛掉。
            box = _box_xywh(word.get("box"))

            if not box or box[3] < 14 or box[1] < 399:
                continue

            real = resolve_character_name(text) or text

            norm = _normalize_name(real)

            if not norm or norm in seen:
                break

            seen.add(norm)
            names.append(real)
            break

    return names


def _go_to_team_page(context):
    """从编队页点返回 (80,46) 回队伍页；回到返回帧，回不到返回 None。"""

    image = _screencap(context)

    if _team_page_visible(context, image):
        return image

    if not _anchor_visible(context, image):
        log.warning("[历战] 退回队伍页前既不在编队页也不在队伍页，不盲点返回")
        return None

    for attempt in range(1, TEAM_BACK_TRIES + 1):

        try:
            _click(context, TEAM_BACK_POINT[0], TEAM_BACK_POINT[1])
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 第 %d/%d 次点返回失败：%s", attempt, TEAM_BACK_TRIES, repr(exc))
            continue

        time.sleep(TEAM_BACK_SETTLE)
        image = _screencap(context)

        if _team_page_visible(context, image):
            log.info("[历战] 已退回队伍页（第 %d 次点返回）", attempt)
            return image

        log.warning("[历战] 第 %d/%d 次点返回后没看到队伍页锚点", attempt, TEAM_BACK_TRIES)

    return None



def read_roster(context):
    """权威读一次「当前队伍 5 人名字」：去队伍页读 → 回编队页；失败返回 None。

    P-238：拖拽后「上阵数没涨 + 无 toast」这个判据不可信——真机 2026-11-29 14:25 那次
    拖拽被判「未生效」，四秒后撤格3 时队伍页名单 diff 显示「缺 幽兰；多 女王蜂」，
    也就是那一拖其实已经换了人。既然上阵计数会早/晚一帧、格子像素会被动画骗，
    就只有在队伍页按名字读到的 5 个人才算数。

    代价是两次导航（约 4~6s），所以只在「需要判定」的分支里调，不在每次拖拽后都调。
    """

    image = _go_to_team_page(context)

    if image is None:
        _SWAP["page_lost"] = True
        log.warning("[历战] 读队伍名单失败：退不回队伍页")
        return None

    names = _read_team_names(context, image)
    ok, _back, why = _enter_formation(context, image)

    if not ok:
        _SWAP["page_lost"] = True
        log.warning("[历战] 读队伍名单后回不到编队页（%s）", why)
        return None

    if not names:
        log.warning("[历战] 队伍页没读出任何名字（fail-closed，不当作空队伍）")
        return None

    log.info("[历战] 队伍页实名：%s", "、".join(names))
    return names


def _scroll_candidates_to_top(context):
    """把候选列表滚回顶部；回顶后静态网格（LIST_TOP）才重新与真实行对齐。

    P-239：慢扫（_locate_slot 的下滑/上滑）之后列表会停在半屏，此时按 LIST_TOP 网格
    算落点会滑到卡缝里；名字框又可能读不出（被裁切/残影）。回顶是唯一能让网格重新
    可信的动作，也是名字框重新可读的前提。
    """

    for attempt in range(1, CANDIDATE_TOP_TRIES + 1):

        try:
            _swipe(
                context,
                CANDIDATE_TOP_SCROLL[0],
                CANDIDATE_TOP_SCROLL[1],
                CANDIDATE_TOP_SCROLL[2],
                CANDIDATE_TOP_SCROLL[3],
                CANDIDATE_TOP_DURATION,
            )
            time.sleep(CANDIDATE_TOP_SETTLE)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 候选列表回顶失败（第 %d 次）：%r", attempt, exc)
            return False

    return True


def _identify_removed_from_team_page(context, expected_team_names):
    """候选名单 diff 失效时，用队伍页 5 卡名字与快照做集合 diff 认出被撤的人。

    返回 (name, detail)：name 非空表示恰好少 1 人；无论成败都尽力先回编队页。
    回不去编队页时置 _SWAP["page_lost"]，调用方不能再盲点格子。
    """

    expected = [name for name in (expected_team_names or []) if name]

    if not expected:
        return None, "快照没有队伍名单，兜底不可用"

    image = _go_to_team_page(context)

    if image is None:
        return None, "退不回队伍页，兜底不可用"

    current = _read_team_names(context, image)

    ok, _back_image, why = _enter_formation(context, image)

    if not ok:
        _SWAP["page_lost"] = True
        return None, "读队伍名单后回不到编队页（%s）" % (why,)

    expected_keys = {_normalize_name(name): name for name in expected}
    current_keys = {_normalize_name(name) for name in current}
    missing = [name for norm, name in expected_keys.items() if norm not in current_keys]
    extra = [name for name in current if _normalize_name(name) not in expected_keys]

    if len(missing) == 1 and not extra:
        log.info(
            "[历战] 队伍页名单 diff 认出被撤的人：%s（队伍页 %s）",
            missing[0],
            "、".join(current) or "无",
        )
        return missing[0], "队伍页名单 diff=1"

    return None, "队伍页名单 diff=%d（缺 %s；多 %s）" % (
        len(missing),
        "、".join(missing) or "无",
        "、".join(extra) or "无",
    )


# ============================================================
# P-269 详情页逐格认人（撤人不再依赖队伍页 5 槽 OCR）
# ============================================================
# 真机 2026-11-30 23:24 探针事实（1280x720）：
#   选中一个格子后，卡旁浮出竖排操作栏：[星标] / [详情 = 放大镜+] / [撤出 = X]。
#   点「详情」进整屏角色页，名字是最大字号（ROI 左上），BACK 干净回编队页、帧字节不变。
#   但操作栏的 x 随列变化（297 / 135）、y 随行变化（288/350/413 vs 530/594），
#   写死坐标必错，所以用模板匹配那个白色放大镜图标来定位「详情」按钮。
# 图标模板：assets/resource/image/lastwar/cell_detail_icon.png（33x35，白色图标本体，
#   不含按钮底色 —— 底色是半透明、会透出卡面，换一张卡就变）。
DETAIL_ICON_TEMPLATE = "lastwar/cell_detail_icon.png"
DETAIL_ICON_NODE = "LastwarCellDetailIcon"
DETAIL_ICON_ROI = [96, 96, 720, 580]
DETAIL_ICON_THRESHOLD = 0.75
DETAIL_NAME_ROI = [40, 118, 240, 120]
# 部分角色（真机 23:52 的 格8）第一窗口只读出英文小字「CINNABAR」，中文名没出来；
# 兜底把窗口放宽一点再读一次。
DETAIL_NAME_ROI_FALLBACK = [26, 100, 340, 160]
DETAIL_TAP_SETTLE = 0.6
DETAIL_OPEN_SETTLE = 1.0
DETAIL_BACK_SETTLE = 0.8
DETAIL_IDENTIFY_TRIES = 2


def _match_template(context, image, template, roi, threshold, node=DETAIL_ICON_NODE):
    """模板匹配，返回 (score, (x,y,w,h)|None)；异常按未命中处理（不抛）。"""

    try:
        result = context.run_recognition(
            node,
            image,
            pipeline_override={
                node: {
                    "recognition": "TemplateMatch",
                    "template": [str(template)],
                    "roi": list(roi),
                    "threshold": float(threshold),
                }
            },
        )
    except Exception as exc:  # noqa: BLE001 - 匹配失败不该让动作抛异常

        log.warning("[历战] 模板匹配异常（%s）：%s", template, repr(exc))
        return 0.0, None

    best = getattr(result, "best_result", None) if result else None

    if best is None:
        return 0.0, None

    return float(getattr(best, "score", 0.0) or 0.0), _box_xywh(getattr(best, "box", None))


def _detail_button_point(context, image):
    """定位「详情」按钮中心；未命中返回 (None, score)。"""

    score, box = _match_template(
        context, image, DETAIL_ICON_TEMPLATE, DETAIL_ICON_ROI, DETAIL_ICON_THRESHOLD
    )

    if not box:
        return None, score

    x, y, w, h = box

    return (int(x + w / 2.0), int(y + h / 2.0)), score


def _read_detail_name(context, image, expected_names=None):
    """详情页左上名字 → 正式名；对不上收录表返回 None（绝不猜）。

    两个窗口依次尝试：主窗口只框中文名那一行，兜底窗口放宽（真机 23:52「格8」主
    窗口只读出英文小字 CINNABAR，中文名没进 OCR 结果）。纯 ASCII 行一律不当名字用
    ——那是角色的英文名，characters.json 里没有，拿它去模糊匹配只会误伤。

    真机 23:57 的另一类噪声：OCR 把名字行和下面的标签行并成一条（「瑞泽、无标签」），
    所以每个 OCR 行先按分隔符拆成候选词，再逐词对齐；「无标签」这种固定标签直接丢。
    """

    expected_map = {_normalize_name(n): n for n in (expected_names or []) if n}
    raw_texts = []

    for roi in (DETAIL_NAME_ROI, DETAIL_NAME_ROI_FALLBACK):

        rows = _ocr_words(context, image, roi) or []

        for row in rows:

            for candidate in _detail_name_candidates(row.get("text") or ""):

                # P-269：收录表里没有、但确实是本队成员的名字（真机「瑞泽」两表都没有）
                # 按「快照队伍名单命中」认——名单是本次开跑时从队伍页读的，可信度高于
                # 任意一个模糊匹配。
                if candidate in expected_map:
                    return expected_map[candidate]

                name = resolve_character_name(candidate)

                if name:
                    return name

                if not _looks_ascii(candidate) and candidate not in raw_texts:
                    raw_texts.append(candidate)

        if raw_texts or rows:
            break

    if raw_texts:

        log.warning(
            "[历战] 详情页名字没收录：%r（ROI %s / %s），认人按失败处理",
            "、".join(raw_texts[:3]),
            DETAIL_NAME_ROI,
            DETAIL_NAME_ROI_FALLBACK,
        )

    return None


#: 详情页名字行会跟这些固定标签黏在一起（真机「瑞泽、无标签」），先剔掉再对齐。
DETAIL_NAME_NOISE = ("无标签", "FRACTURE", "Lv.", "输出")


def _detail_name_candidates(text):
    """把一行 OCR 结果拆成候选名字：整行 → 去标签 → 分隔符切词。"""

    raw = _normalize_name(text)

    if not raw:
        return []

    candidates = [raw]

    stripped = raw

    for noise in DETAIL_NAME_NOISE:

        if noise in stripped:
            stripped = stripped.replace(noise, " ")

    stripped = _normalize_name(stripped)

    if stripped and stripped != raw:
        candidates.append(stripped)

    for part in re.split(r"[、,，/|·\s]+", stripped or raw):

        part = _normalize_name(part)

        if part and part not in candidates:
            candidates.append(part)

    return candidates


def _looks_ascii(text):
    """整串只有 ASCII 字母数字/空格 → 是角色的英文名，不当中文名用。"""

    return all(ord(ch) < 128 for ch in str(text or ""))


def _back_from_detail(context):
    """详情页按系统返回键回编队页（详情页返回键位置固定，系统 BACK 最稳）。"""

    try:
        context.tasker.controller.post_press_key(4).wait()
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 详情页按返回失败：%s", repr(exc))

    time.sleep(DETAIL_BACK_SETTLE)


def _ensure_cell_deselected(context, cell):
    """详情页返回后若操作栏还在（仍是选中态），再点一次同格取消选中。"""

    try:
        image = _screencap(context)
    except Exception:  # noqa: BLE001
        return

    point, _score = _detail_button_point(context, image)

    if not point:
        return

    cx, cy = grid_centers()[cell]
    _click(context, cx, cy)
    time.sleep(DETAIL_TAP_SETTLE)

    log.info(
        "[历战] 详情页返回后格 %s 仍是选中态，再点一次取消选中", cell_label(cell)
    )


def identify_cell_by_detail(context, cell, expected_names=None):
    """点格子 → 点「详情」→ 读整屏名字 → 回编队页；任何一步不确定都返回 None。

    P-269：真机 22:05 撤人时队伍页 5 槽只读出 3 个名字，集合 diff 得「缺 2 人」
    → 认不出撤掉谁 → 换队中断、队伍留在 4/5。详情页名字字号最大、单行居中，
    比队伍页窄 ROI 稳得多。认不出就返回 None，由调用方决定兜底或 fail-closed，
    这里绝不返回猜的名字。
    """

    for attempt in range(1, DETAIL_IDENTIFY_TRIES + 1):

        cx, cy = grid_centers()[cell]
        _click(context, cx, cy)
        time.sleep(DETAIL_TAP_SETTLE)

        image = _screencap(context)
        state = read_cell_state(image, cell, context=context)

        if state == "empty":

            log.info("[历战] 认人：格 %s 是空的，不需要认人", cell_label(cell))
            return None

        point, score = _detail_button_point(context, image)

        if not point:

            log.warning(
                "[历战] 认人：格 %s 选中后没找到「详情」按钮（模板分数 %.3f，第 %d/%d 次）",
                cell_label(cell),
                score,
                attempt,
                DETAIL_IDENTIFY_TRIES,
            )

            _click(context, cx, cy)
            time.sleep(DETAIL_TAP_SETTLE)
            continue

        _click(context, point[0], point[1])
        time.sleep(DETAIL_OPEN_SETTLE)

        detail_image = _screencap(context)
        name = _read_detail_name(context, detail_image, expected_names)

        _back_from_detail(context)
        _ensure_cell_deselected(context, cell)

        if name:

            log.info(
                "[历战] 认人：格 %s = %s（详情页，图标分数 %.3f）",
                cell_label(cell),
                name,
                score,
            )

            return name

        _save_frame(context, "lastwar_detail_name_miss")
        log.warning(
            "[历战] 认人：格 %s 详情页名字读不出（第 %d/%d 次）",
            cell_label(cell),
            attempt,
            DETAIL_IDENTIFY_TRIES,
        )

    return None


def _probe_identify(context):
    """诊断用（节点参数 probe_identify=true）：逐格认人，只读、不改队。"""

    image = _screencap(context)
    states = board_states(image, context=context)

    log.info("[历战] 认人探针：盘面 %s", states)

    expected = []

    try:
        expected = list((_load_state_file() or {}).get("team_names") or [])
    except Exception:  # noqa: BLE001
        expected = []

    log.info("[历战] 认人探针：快照队伍名单 %s", expected)

    result = {}

    for index, state in enumerate(states):

        if state != "occupied":
            continue

        name = identify_cell_by_detail(context, index, expected)
        result[cell_label(index)] = name

        log.info("[历战] 认人探针：格 %s → %s", cell_label(index), name or "读不出")

    log.info("[历战] 认人探针结果：%s", result)
    diag.done("历战·认人探针", "盘面 %s → %s" % (states, result))

    return True


def _reset_faction_filter(context):
    """把候选筛选复位成「全部」；成功返回 True，失败只 warning 返回 False。

    P-239：撤下的卡必须出现在候选名单里，diff 才认得人。面板里「全部」的位置
    没实测过，所以按 OCR 精确文字定位（不写死坐标）。
    """

    # P-241：定位时按下的阵营筛选会被「钉住」，定位→拖拽之间不再复位成「全部」。
    # 真机 2026-11-29 17:06 的顺序是「定位（气象）」→「已复位为「全部」」→ 拖拽，
    # 起点按旧帧算、列表已换一批卡，拖不中；要真复位必须先清掉 _SWAP["pinned_faction"]。
    if _SWAP.get("pinned_faction"):

        log.info(
            "[历战] 候选筛选钉住为「%s」，本轮复位请求跳过（P-241）",
            _SWAP.get("pinned_faction"),
        )

        return True

    for attempt in range(1, 3):

        _click(context, FILTER_BUTTON[0], FILTER_BUTTON[1])
        time.sleep(FILTER_SETTLE)
        image = _screencap(context)

        if not _filter_panel_visible(context, image):
            log.warning(
                "[历战] 第 %d/2 次点「筛选」没看到筛选面板，未改筛选条件", attempt
            )
            time.sleep(FILTER_SETTLE)
            continue

        target = None

        for word in _ocr_words(context, image, FILTER_PANEL_ROI):
            text = str(word.get("text") or "").replace(" ", "")
            if text == FILTER_PANEL_WORD:
                target = _box_center(word.get("box"))
                break

        if target is None:
            log.warning(
                "[历战] 筛选面板里没 OCR 到精确「%s」，保持当前筛选并关闭面板",
                FILTER_PANEL_WORD,
            )
            _click(context, FILTER_CONFIRM[0], FILTER_CONFIRM[1])
            time.sleep(FILTER_SETTLE)
            continue

        _click(context, target[0], target[1])
        time.sleep(0.3)
        _click(context, FILTER_CONFIRM[0], FILTER_CONFIRM[1])
        time.sleep(FILTER_SETTLE)

        state = _read_filter_state(context, _screencap(context))

        if state != FILTER_WORDS[0]:
            _SWAP["pinned_faction"] = None
            log.info("[历战] 候选筛选已复位为「全部」（按钮=%r）", state)
            return True

        log.warning("[历战] 第 %d/2 次复位筛选后仍显示「%s」", attempt, state)
        time.sleep(FILTER_SETTLE)

    return False


def _confirm_remove_dialog(context, image):
    """拖回候选区后处理「是否把角色移除出队伍？」弹窗。

    返回：
      - "absent"：没有这个弹窗（撤人可能不需要确认），交给像素/列表复核；
      - "confirmed"：点「确定」后弹窗消失；
      - "still_open"：点了最多 DIALOG_CONFIRM_TRIES 次弹窗还在（点偏/动画未就绪）。
    """

    rows, info, _modal = scan_dialog(context, image)

    if not info:
        return "absent"

    point = info.get("confirm")

    if point is None:
        log.warning(
            "[历战] 撤人确认框：正文「%s」命中，但 OCR 没读到「确定」按钮，"
            "退回参考坐标 (%d,%d)",
            info.get("body"),
            REFERENCE_CONFIRM_POINT[0],
            REFERENCE_CONFIRM_POINT[1],
        )
        point = REFERENCE_CONFIRM_POINT

    for attempt in range(1, DIALOG_CONFIRM_TRIES + 1):

        log.info(
            "[历战] 撤人确认框「%s」→ 点「确定」(%d,%d)（第 %d/%d 次）",
            info.get("body"),
            point[0],
            point[1],
            attempt,
            DIALOG_CONFIRM_TRIES,
        )
        _click(context, point[0], point[1])
        time.sleep(DIALOG_CONFIRM_SETTLE)

        rows, info, _modal = scan_dialog(context, _screencap(context))

        if not info:
            log.info("[历战] 撤人确认框已关闭（第 %d 次点击生效）", attempt)
            return "confirmed"

        point = info.get("confirm") or point

    return "still_open"


def _clear_cell(context, cell, expected_team_names=None, identify=True):
    """把该格角色拖回候选列表，并用「队伍页名单 diff」认出被撤的是谁。

    返回 (ok, name)：ok=True 时 name 必然非空（队伍页恰好少 1 人），绝不猜名。

    P-246：彻底放弃「候选名单 diff」。候选区要反复卷顶 + 读两屏，真机实测噪声极大
    （diff=3~4，多出「等坊/座兰/送」这类 OCR 碎片），而且一次确认要十几秒。队伍页
    5 张卡的名字框是固定槽位、一趟就够，diff 恰好 1 人时才认。认不出就 fail-closed，
    保留 dirty 标记让上层明确「队伍已被改动、需要人工补回」。
    """

    known_name = None

    if identify:

        # P-269：撤人前先认人。详情页名字是整屏最大字号，比队伍页 5 槽 OCR 稳；
        # 认出了就不用再退队伍页做集合 diff（那条路真机只读出 3/5 个名字）。
        known_name = identify_cell_by_detail(
            context, cell, expected_team_names
        )

    for attempt in range(1, CLEAR_CELL_TRIES + 1):

        cx, cy = grid_centers()[cell]
        _swipe(context, cx, cy, RETURN_POINT[0], RETURN_POINT[1])
        time.sleep(POST_CHARACTER_DELAY / 1000.0)

        status = _confirm_remove_dialog(context, _screencap(context))

        if status == "still_open":

            log.error("[历战] 撤人确认弹窗未关闭（格 %d）", cell_label(cell))
            diag.fail(
                "[历战] 撤人确认弹窗未关闭",
                actual="点「确定」%d 次后「移除出队伍」弹窗仍在" % (DIALOG_CONFIRM_TRIES,),
                expect="点「确定」后弹窗消失、角色回到候选列表",
            )

            return False, None

        image = _screencap(context)
        state = read_cell_state(image, cell, context=context)

        if state == "unknown":
            time.sleep(CLEAR_CELL_SETTLE)
            state = read_cell_state(_screencap(context), cell, context=context)

        if state != "empty":

            log.warning(
                "[历战] 撤人后格 %d 读数=%s（第 %d/%d 次）",
                cell_label(cell),
                state,
                attempt,
                CLEAR_CELL_TRIES,
            )

            continue

        # 格已经确认撤空：从现在起队伍真的被改动了，后面失败绝不能再写「不需要还原」。
        _SWAP["dirty"] = True

        if not identify:
            # P-253：还原流水里撤销「本轮放进去的人」只关心格子腾空，不需要认人
            # （认人要退进队伍页，从编队页回去根本到不了）。
            log.info("[历战] 格 %d 已撤空（不认人）", cell_label(cell))
            return True, None

        if known_name:

            log.info(
                "[历战] 撤人：格%d = %s（详情页认人，未退队伍页）",
                cell_label(cell),
                known_name,
            )

            return True, known_name

        log.info("[历战] 格 %d 已撤空，改用队伍页名单 diff 认人", cell_label(cell))

        team_name, team_detail = _identify_removed_from_team_page(
            context, expected_team_names
        )

        if team_name:

            log.info(
                "[历战] 撤人：格%d = %s（%s）",
                cell_label(cell),
                team_name,
                team_detail,
            )

            return True, team_name

        _SWAP["unknown_cell"] = cell
        detail = "格 %d 已撤空；%s" % (cell_label(cell), team_detail)

        if _SWAP.get("page_lost"):
            detail += "；读队伍名单后回不到编队页，后续不再盲点"

        log.error("[历战] 撤人后认不出被撤的是谁：%s", detail)
        _save_frame(context, "lastwar_clear_diff")
        diag.fail(
            "[历战] 撤人后认不出被撤的是谁",
            actual=detail,
            expect="队伍页名单恰好少 1 人（不猜名）；认不出就请用户手动补回",
        )

        return False, None

    log.error("[历战] 撤人未生效（格 %d，试了 %d 次）", cell_label(cell), CLEAR_CELL_TRIES)
    diag.fail(
        "[历战] 撤人未生效",
        actual="格 %d 拖回候选区后仍被占" % (cell_label(cell),),
        expect="拖回候选区并点「确定」后该格为空",
    )

    return False, None


def _locate_slot_from_top(context, name, rounds=CANDIDATE_SCAN_ROUNDS):
    """回顶后从顶部逐屏扫，返回**当前这一屏**里该名字的 slot；找不到返回 None。

    P-239 补充（真机 2026-11-29 16:43）：扫出来的 slot 只对扫到它的那一帧有效。
    先 _locate_slot 扫到卡、再回顶、再拿旧 slot 去按网格拖，拖的其实是顶行另一张卡
    （「裂空」slot2 (1182,159) 连拖两次都没反应）。所以流程必须反过来：先回顶，
    再一屏一屏读、命中就立刻用这一屏的网格/名字框拖，中间不再滑动。
    """

    _scroll_candidates_to_top(context)

    for attempt in range(rounds + 1):

        try:
            names, _badges = _read_candidates(context, _screencap(context))
            hits = _faction_hits(names)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 回顶后读候选列表失败：%s", repr(exc))
            return None

        if name in hits:
            return hits[name]

        if attempt >= rounds:
            break

        try:
            _swipe(context, CANDIDATE_SCAN_DOWN[0], CANDIDATE_SCAN_DOWN[1], CANDIDATE_SCAN_DOWN[2], CANDIDATE_SCAN_DOWN[3])
            time.sleep(CANDIDATE_SCAN_SETTLE)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 回顶后下滑候选列表失败：%s", repr(exc))
            return None

    return None

def _locate_slot(context, image, name, allow_filter=False):
    """按名字在当前/滚动后的候选列表里定位 slot；找不到返回 None。

    撤人会把卡拖回候选列表，列表整体后移，所以每次拖入前都当场重定位。
    P-239：先读当前屏，再下滑/上滑各读一屏（慢扫）；仍找不到且 allow_filter 时，
    按角色所属阵营筛一次缩小范围（不改变最终身份：仍按名字键命中才返回）。
    """

    def hits_of(img):
        try:
            names, _badges = _read_candidates(context, img)
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 重读候选列表失败：%s", repr(exc))
            return {}
        return _faction_hits(names)

    hits = hits_of(image)

    if name in hits:
        return hits[name]

    for _round in range(CANDIDATE_SCAN_ROUNDS):

        for sx, sy, tx, ty in (CANDIDATE_SCAN_DOWN, CANDIDATE_SCAN_UP):
            try:
                _swipe(context, sx, sy, tx, ty)
                time.sleep(CANDIDATE_SCAN_SETTLE)
            except Exception as exc:  # noqa: BLE001
                log.warning("[历战] 扫描候选列表失败：%s", repr(exc))
                break
            hits = hits_of(_screencap(context))
            if name in hits:
                return hits[name]

    if allow_filter:
        faction = faction_of(name) or faction_suffix(name)
        if faction and faction in FACTIONS:
            if _apply_faction_filter(context, faction):
                hits = hits_of(_screencap(context))
                if name in hits:
                    return hits[name]
            else:
                log.warning("[历战] 按阵营「%s」缩小候选范围失败，继续按名字找", faction)

    return None


#: P-246：候选卡名字框相对卡片拖拽点的偏移（真机实测：名字框在卡面左下，宽约 82）。
SLOT_NAME_OFFSET = (-67, 18, 82, 22)
#: P-254：名字框的候选偏移。默认框左边会裁掉首字（真机 2026-11-30 17:42 把「坍陨」
#: 读成「陨」，重复 6 次都一样，不是噪声）。第 2、3 项只加宽左右各 13px，y/高不变。
SLOT_NAME_OFFSETS = (
    SLOT_NAME_OFFSET,
    (-80, 18, 98, 22),
    (-67, 18, 98, 22),
)
#: P-246：拖之前核对「这张卡到底是谁」的重试次数（列表动画/残影会读不稳）。
SLOT_NAME_TRIES = 2
SLOT_NAME_SETTLE = 0.5


def slot_name_roi(slot, offset=None):
    """候选 slot 的名字框 roi（用于拖之前核对身份）。

    offset 默认用 SLOT_NAME_OFFSET；P-254 允许传 SLOT_NAME_OFFSETS 里的加宽框重读。
    """

    slots = build_character_slots()

    if not (0 <= slot < len(slots)):
        return None

    sx, sy = slots[slot]["drag_point"]
    dx, dy, width, height = offset or SLOT_NAME_OFFSET

    return [sx + dx, sy + dy, width, height]


def drag_point_from_name_box(box):
    """由候选卡名字框（当帧 OCR 的 [x,y,w,h]）反推卡片拖拽点。

    与 SLOT_NAME_OFFSET 互为逆运算：dx = name_left + 67、dy = name_top - 18。
    真机实测（1280x720）：第 1 行卡名字框 left≈783 / top≈177 → 拖拽点 (850,159)，
    与该行卡心 (850,159) 一致。
    """

    if not box:
        return None

    return (
        int(round(box[0] + NAME_BOX_TO_DRAG[0])),
        int(round(box[1] + NAME_BOX_TO_DRAG[1])),
    )


#: P-239：卡面右下「等级」标签相对卡框（left, top）的垂直偏移：
#: 真帧实测（18_formation_settled.png + probe_result.json）：各行卡顶 90/228/366/504，
#: 对应「等级」标签 by 160/297/434/569（160-90=70, 297-228=69, 434-366=68, 569-504=65），取 +69。
LEVEL_TO_CARD_TOP = 69


def drag_point_from_card_box(box):
    """P-239：由候选卡卡框 [left, top, w, h] 取卡心拖拽点。"""

    if not box:
        return None

    return (
        int(round(box[0] + box[2] / 2.0)),
        int(round(box[1] + box[3] / 2.0)),
    )


def _find_card_box_for_slot(context, image, slot):
    """P-239：当名字框读不出时，从当帧 OCR 邻近元素或卡框轮廓反推该槽位的真实卡框。

    顺序：
      1) 先看该槽位列区间（LIST_LEFT[col] ± 16px）内的当帧 OCR 元素：
         - 右上角标数字（"02" 等，位于卡框右上 BADGE_OFFSET=(128,4) 附近）；
         - 卡面底部「等级.N / LV.N」文字（位于卡框 top+LEVEL_TO_CARD_TOP 附近）；
         只要能对上该槽位当前行（与 slot 静态 y 中心距离 < CARD_H），直接按其坐标反推真实卡框。
      2) 若帧图像是真实 ndarray，在 LIST_LEFT[col] 列内沿竖直方向做行边界（卡缝暗行）扫描，
         找到包含该槽位中心的亮区区间 [top, bottom]，还原为真实卡框 [left, top, CARD_W, h]。
    找不到返回 None，绝不返回静态网格假框。
    """

    slots = build_character_slots()

    if not (0 <= slot < len(slots)):
        return None

    col = slot % SLOT_COLS
    left = LIST_LEFT[col]
    slot_rect = slots[slot].get("rect")
    if slot_rect and len(slot_rect) >= 4:
        slot_cy = slot_rect[1] + slot_rect[3] / 2.0
    else:
        row = slot // SLOT_COLS
        top = LIST_TOP[row] if 0 <= row < len(LIST_TOP) else LIST_TOP[0]
        slot_cy = top + CARD_H / 2.0
    col_min_x = left - 16
    col_max_x = left + CARD_W + 16

    try:
        words = _ocr_words(context, image, LIST_ROI)
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 读候选卡框邻近元素失败：%r", exc)
        words = []

    candidates = []

    for word in words or []:

        if not isinstance(word, dict):
            continue

        text = str(word.get("text") or "").strip()
        box = _box_xywh(word.get("box"))

        if not text or box is None:
            continue

        bx, by, bw, bh = box
        cx = bx + bw / 2.0
        cy = by + bh / 2.0

        if not (col_min_x <= cx <= col_max_x):
            continue

        # 距离该槽位中心超过一整张卡高，属于其他行
        if abs(cy - slot_cy) >= CARD_H:
            continue

        # 1a) 右上角标数字（位于卡框右上 left+128, top+4）
        if re.fullmatch(r"\d{1,2}", text) and cx >= left + CARD_W * 0.55:
            card_top = by - BADGE_OFFSET[1]
            candidates.append((abs(cy - slot_cy), [left, int(round(card_top)), CARD_W, CARD_H]))
            continue

        # 1b) 卡面底部等级标签（"等级.90" / "LV.90" / "Lv90"）
        if "等级" in text or re.match(r"^(?:lv|LV)\.?\s*\d+", text):
            card_top = by - LEVEL_TO_CARD_TOP
            candidates.append((abs(cy - slot_cy), [left, int(round(card_top)), CARD_W, CARD_H]))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    # 2) 无 OCR 邻近元素可用时，从真实图像亮度边界反推该槽位的卡片上下边缘（卡缝明显更暗）
    if getattr(image, "ndim", 0) >= 2 and hasattr(image, "shape") and hasattr(image, "mean"):
        import numpy as np

        img_h, img_w = image.shape[:2]
        x0 = max(0, left + 12)
        x1 = min(img_w, left + CARD_W - 12)
        y0 = max(LIST_ROI[1], int(slot_cy - CARD_H * 0.85))
        y1 = min(LIST_ROI[1] + LIST_ROI[3], int(slot_cy + CARD_H * 0.85))

        if x1 > x0 and y1 > y0 + 20:
            strip = image[y0:y1, x0:x1]
            row_means = strip.mean(axis=(1, 2)) if strip.ndim == 3 else strip.mean(axis=1)
            anchor_idx = max(0, min(len(row_means) - 1, int(round(slot_cy - y0))))
            # 卡面内部明显亮于卡缝；取局部阈值区分卡面与卡缝暗带
            hi = float(np.percentile(row_means, 80))
            lo = float(np.percentile(row_means, 15))
            if hi - lo >= 12.0:
                thresh = lo + (hi - lo) * 0.35
                if row_means[anchor_idx] >= thresh:
                    top_idx = anchor_idx
                    while top_idx > 0 and row_means[top_idx - 1] >= thresh:
                        top_idx -= 1
                    bot_idx = anchor_idx
                    while bot_idx + 1 < len(row_means) and row_means[bot_idx + 1] >= thresh:
                        bot_idx += 1
                    card_h = bot_idx - top_idx + 1
                    if int(CARD_H * 0.5) <= card_h <= int(CARD_H * 1.25):
                        return [left, y0 + top_idx, CARD_W, card_h]

    return None


def _find_name_box(context, image, name):
    """在当前帧候选列表里找「就是这个名字」的卡名框；找不到返回 None。

    与 _locate_slot 的区别：不经过静态网格（不依赖 LIST_TOP 对齐），直接按 OCR
    文字 + 名字比对命中，返回名字框本身，让调用方自己算拖拽点。
    """

    try:
        words = _ocr_words(context, image, LIST_ROI)
    except Exception as exc:  # noqa: BLE001
        log.warning("[历战] 读候选列表名字框失败：%r", exc)
        return None

    min_w, max_w, min_h, max_h = NAME_BOX_SIZE

    for word in words or []:

        if not isinstance(word, dict):
            continue

        text = str(word.get("text") or "").strip()

        if not text or any(label in text for label in NAME_LABELS):
            continue

        if not _has_cjk(text) or len(text) > 8:
            continue

        box = _box_xywh(word.get("box"))

        if box is None:
            continue

        if not (min_w <= box[2] <= max_w and min_h <= box[3] <= max_h):
            continue

        if _names_agree(resolve_character_name(text) or text, name):
            return box

    return None


def _slot_name(context, slot):
    """读某个候选 slot 的名字；读不出返回 None（调用方不得盲拖）。

    P-254：名字框默认偏移会裁掉首字（真机 2026-11-30 17:42 把「坍陨」读成「陨」，
    连读 6 次一样），于是按 SLOT_NAME_OFFSETS 一次换框重读，取**能落地**的那条：
    先要读得出正式名，其次要能在当前阵营闭集里唯一对齐。都落不了地就返回最长的
    原始文本（首字被裁的那条更短）。放宽的只是框，不是判据——真读到「沙陨」就返回
    「沙陨」，调用方比对时照样被拒，不会拖错卡。
    """

    image = _screencap(context)
    faction = _SWAP.get("faction")
    texts = []

    for offset in SLOT_NAME_OFFSETS:

        roi = slot_name_roi(slot, offset)

        if roi is None:
            return None

        try:
            words = _ocr_words(context, image, roi)
        except Exception as exc:  # noqa: BLE001

            log.warning("[历战] 候选名 OCR 失败（名字框偏移 %r）：%r", offset, exc)
            continue

        text = ""

        for word in words or []:

            candidate = (word.get("text") or "").strip()

            if not candidate or not re.search(r"[\u4e00-\u9fff]", candidate):
                continue

            text = candidate
            break

        if not text:
            continue

        texts.append((offset, text))

        real = resolve_character_name(text)

        if real:

            if len(texts) > 1 and offset != SLOT_NAME_OFFSET:

                log.info(
                    "[历战] slot%d 名字框换加宽偏移 %r 读到 %r（默认偏移读到 %r）",
                    slot,
                    offset,
                    real,
                    texts[0][1],
                )

            return real

        if faction and len(_normalize_name(text)) >= 2:

            closed = resolve_in_faction(text, faction, quiet=True)

            if closed:

                if len(texts) > 1 and offset != SLOT_NAME_OFFSET:

                    log.info(
                        "[历战] slot%d 名字框换加宽偏移 %r 读到 %r，闭集对齐为 %r（默认偏移读到 %r）",
                        slot,
                        offset,
                        text,
                        closed,
                        texts[0][1],
                    )

                return closed

    if not texts:
        return None

    longest = max(texts, key=lambda item: len(_normalize_name(item[1])))

    if len(texts) > 1 and longest[0] != texts[0][0]:

        log.info(
            "[历战] slot%d 名字框默认偏移读到 %r，加宽偏移读到 %r（都落不了地，取较长的原始文本）",
            slot,
            texts[0][1],
            longest[1],
        )

    return longest[1]

CELL_COLUMNS = 3


def place_anchors(cell):
    """拖拽锚点候选：先目标格，再试正上方那格（2 格角色竖向占位）。

    P-246：面板里占 2 格的角色是**竖向**占位（真机 波塞冬 = 格2+格5）。把它拖到
    「上面那格已被占、下面那格空着」的目标格时，第二格落在目标格下方，若下方被占就
    静默失败（上阵数不涨、无 toast，真机 05:44「天丛云·山脉」→ 格6 连拖 3 次不生效）。
    这时以「正上方那格」为锚点拖入，footprint 正好 = {上方格, 目标格}，用户勾选的目标
    格仍被这个角色站住。锚点只在本列内往上一格，绝不跨列、不碰勾选格之外的落点。
    """

    cell = int(cell)
    anchors = [cell]
    above = cell - CELL_COLUMNS

    if 0 <= above < 9:
        anchors.append(above)

    return anchors


def _place_candidate(context, name, cell, placed=None):
    """按名字把候选卡拖进目标格；「卡没被拖起来」这一档最多重拖 PLACE_TRIES 次。

    P-246：同一格重拖 PLACE_TRIES 次仍「上阵数不涨 + 无 toast」时，换「正上方那格」当
    锚点再拖（见 place_anchors）。确定性拒绝（身份不符/游戏 toast 拒收）绝不换锚点。

    P-245：真机 05:08 收尾还原时拖「波塞冬」回格 2 一次没生效就放弃了。单次拖拽在
    候选卡被裁切/棋盘动画未收时会静默失败，重拖一次往往就成；而「格位被拒」「吐司
    拒收」是确定性拒绝，重拖只是白花钱（也不该把队伍越改越乱），所以只重试第一档。
    """

    for anchor in place_anchors(cell):

        retryable = False

        for attempt in range(1, PLACE_TRIES + 1):

            _SWAP["place_retry"] = False

            if _place_candidate_once(context, name, cell, placed, anchor=anchor):

                if anchor != cell:
                    log.info(
                        "[历战] 「%s」以格 %s 为锚点放入（该角色占 2 格，覆盖 格 %s+格 %s）",
                        name,
                        cell_label(anchor),
                        cell_label(anchor),
                        cell_label(cell),
                    )

                # P-241：这一次放置结束，下一次定位自己会重新筛。
                _SWAP["pinned_faction"] = None

                return True

            retryable = bool(_SWAP.get("place_retry"))

            if not retryable or attempt >= PLACE_TRIES:
                break

            log.warning(
                "[历战] 入队没生效，第 %d/%d 次重拖「%s」→ 格 %s",
                attempt,
                PLACE_TRIES,
                name,
                cell_label(anchor),
            )
            time.sleep(PLACE_RETRY_SETTLE)

        if not retryable:
            return False

        if anchor != cell:
            log.warning(
                "[历战] 「%s」拖格 %s 连拖 %d 次无反应，改以格 %s 为锚点（该角色可能占 2 格）",
                name,
                cell_label(cell),
                PLACE_TRIES,
                cell_label(anchor),
            )

    if _SWAP.get("place_retry"):

        # P-246：留帧，方便区分「卡没拖起来」和「角色占 2 格、相邻格被占」。
        _save_frame(context, "lastwar_place_fail")
        diag.fail(
            "[历战] 入队未生效（连拖 %d 次都没进）" % (PLACE_TRIES,),
            actual="「%s」拖进格 %s 连续 %d 次上阵数都没涨（卡没被拖起来/拖偏；"
            "若该格仍空且 toaster 无提示，也可能是该角色占 2 格、相邻格已被占）"
            % (name, cell_label(cell), PLACE_TRIES),
            expect="拖入后上阵数 +1，且该格为占用状态",
        )

    _SWAP["pinned_faction"] = None

    return False


def _names_agree(observed, planned):
    """判断候选卡上读到的名字是否就是计划里的人（容忍 OCR 截断）。

    真机 05:32：卡片名框宽度有限，「天丛云·山脉」被读成「天丛云·山」，严格相等会把
    正确的卡拒掉。这里只放宽「同一人」的判定：归一化相等 / 一方是另一方的前缀 / 都能
    解析到同一个正式名。放宽方向必须对称，不能把「天丛云」当成「天丛云·山脉」以外的
    人，但调用方期望的是具体名字，所以前缀命中即认为一致。
    """

    left = str(observed or "").strip()
    right = str(planned or "").strip()

    if not left or not right:
        return False

    if _normalize_name(left) == _normalize_name(right):
        return True

    # P-250：闭集后处理。换队过程中已知目标阵营时，两边都先按**本阵营名单**对齐；
    # 只有两边都能在闭集里落地才用闭集结论，任何一边落不了地就回落到下面的全表口径
    # （收尾还原要按原队伍成员拖回，不能被「当前阵营」限制住）。
    faction = _SWAP.get("faction")

    if faction:

        left_closed = resolve_in_faction(left, faction, quiet=True)
        right_closed = resolve_in_faction(right, faction, quiet=True)

        if left_closed and right_closed and left_closed == right_closed:
            return True

    left_real = resolve_character_name(left)
    right_real = resolve_character_name(right)

    if left_real and right_real and left_real == right_real:
        return True

    for short, long in ((left, right), (right, left)):

        core = _normalize_name(short)

        if len(core) >= 3 and _normalize_name(long).startswith(core):
            return True

    return False


def _place_candidate_once(context, name, cell, placed=None, anchor=None):
    """按名字把候选卡拖进目标格（拖前重读列表定位）；成功返回 True。

    anchor：实际落点格（默认就是 cell）。2 格角色改以正上方格为锚点时由
    _place_candidate 传入，落点变了但校验仍看 cell —— 用户要的是「这个格被站住」。
    """

    placed = placed if placed is not None else set()

    if name in placed:

        log.error("[历战] 候选「%s」本轮已拖过一次，拒绝重复拖拽", name)
        diag.fail(
            "[历战] 重复拖拽被拒",
            actual="「%s」已入队一次" % (name,),
            expect="同一角色只拖一次",
        )

        return False

    slot = _locate_slot(context, _screencap(context), name, allow_filter=True)

    if slot is None:

        log.error("[历战] 撤人后候选列表里找不到「%s」", name)
        diag.fail(
            "[历战] 撤人后候选列表里找不到 %s（可能被筛选/滚动挤掉）" % (name,),
            actual="按名字重读列表未命中",
            expect="目标角色仍在候选列表里",
        )

        return False

    slots = build_character_slots()

    if not (0 <= slot < len(slots)):

        log.error("[历战] 定位到越界 slot：%r", slot)
        return False

    # P-237h：候选卡顶被列表裁切时，从裁切区起拖是静默无效的（真机乌琳 80 踩过）。
    # 先滚到卡完整可见，再按名字重新定位；滚不动/仍定位不到就不拖，写清原因。
    slot = _ensure_card_fully_visible(context, name, slot)

    if slot is None:

        log.error("[历战] 候选「%s」滚动后仍定位不到可完整拖拽的卡，未拖拽", name)
        diag.fail(
            "[历战] 候选卡被列表裁切",
            actual="按名字重读列表仍未定位到可完整拖拽的候选卡（%s）" % (name,),
            expect="候选卡完整可见后再拖入",
        )

        return False

    # P-246：拖之前核对这张候选卡到底是谁。真机 05:20 把「阿尔卑斯」拖成了刚撤掉的
    # 「波塞冬」（列表重排/残影导致 slot 与名字错位），于是「换人」变成原样放回、队伍
    # 白掉一个人。
    #
    # 两层保护，顺序不能反：
    # 1) 读得到名字就严格比对（容许 OCR 截断），不一致绝不拖；
    # 2) 读不到名字（候选卡被列表上沿裁切/名字框被盖，真机 05:38 读到 None）时，
    #    不盲信旧 slot，而是当场按名字在整个候选列表里重新定位一次——位置来自名字
    #    OCR 本身，所以依旧是「按名字拖」，不会拖错人。
    confirmed = None
    read_texts = []
    hinted = False

    for name_attempt in range(1, SLOT_NAME_TRIES + 1):

        confirmed = _slot_name(context, slot)

        if confirmed is None or _names_agree(confirmed, name):
            break

        # P-248（真机 2026-11-29 22:55）：慢扫之后列表行与静态网格错开一行时，slot 的
        # 名字框会读到隔壁卡的「等级.10」——而卡其实就在这一屏、名字也读得出来。名字框
        # 是当帧 OCR 读出来的，位置永远跟着卡走；帧内按名字命中就认为身份已确认（依旧
        # 是「按名字拖」，不是按静态网格盲拖）。
        hint_box = _find_name_box(context, _screencap(context), name)

        if hint_box is not None:

            log.info(
                "[历战] slot%d 名字框读到 %r，但帧内按名字找到「%s」的名字框；以名字框为准",
                slot,
                confirmed,
                name,
            )
            confirmed = None
            hinted = True
            break

        read_texts.append(confirmed)
        log.warning(
            "[历战] 候选卡身份不符（第 %d/%d 次）：slot%d 读到 %r，期望 %r；不拖拽",
            name_attempt,
            SLOT_NAME_TRIES,
            slot,
            confirmed,
            name,
        )

        if name_attempt < SLOT_NAME_TRIES:
            time.sleep(SLOT_NAME_SETTLE)

    if confirmed is not None and not _names_agree(confirmed, name):

        # 读错一次不等于拖错人：真机 2026-11-29 14:16 slot0 把「女王蜂」读成「女十整」
        # （同一张卡，OCR 噪声）。先在整张候选列表里按名字重找一次，找到并复核通过就
        # 按新位置拖；重找也失败才 abort——这样把「OCR 抖一下」和「真要拖错人」分开。
        fresh_slot = _locate_slot(context, _screencap(context), name, allow_filter=True)
        accepted = False

        if fresh_slot is not None:

            slot = _ensure_card_fully_visible(context, name, fresh_slot) or fresh_slot
            again = _slot_name(context, slot)

            if again is None or _names_agree(again, name):

                log.info(
                    "[历战] 候选身份读错（%r ≠ %r），按名字重定位到 slot%d 后复核通过，继续拖「%s」",
                    confirmed,
                    name,
                    slot,
                    name,
                )
                confirmed = again
                accepted = True

        if not accepted:

            diag.fail(
                "[历战] 候选卡身份不符，拒绝拖拽",
                actual="slot%d 读到的名字是 %r，不是计划的 %r（读 %d 次；按名字重定位也没复核通过）"
                % (slot, confirmed, name, SLOT_NAME_TRIES),
                expect="拖的卡必须就是计划里的角色；读错一律不拖",
            )

            return False

    if confirmed is None and not hinted:

        log.warning(
            "[历战] slot%d 名字读不出（候选卡可能被裁切），改按名字重新定位后再拖「%s」",
            slot,
            name,
        )

        fresh_slot = _locate_slot(context, _screencap(context), name, allow_filter=True)

        if fresh_slot is None:

            diag.fail(
                "[历战] 候选卡读不出名字，重新定位也失败",
                actual="slot%d 名字读不出；按名字重读整张候选列表仍找不到「%s」" % (slot, name),
                expect="按名字能在候选列表里重新定位到该卡",
            )

            return False

        if fresh_slot != slot:

            log.info("[历战] 重新定位：%s slot%d → slot%d", name, slot, fresh_slot)
            slot = _ensure_card_fully_visible(context, name, fresh_slot)

            if slot is None:

                diag.fail(
                    "[历战] 候选卡被列表裁切",
                    actual="按名字重定位到 slot%d 后仍无法完整拖拽（%s）" % (fresh_slot, name),
                    expect="候选卡完整可见后再拖入",
                )

                return False

    # P-237h：拖入前记一次上阵数，拖完再记一次——「上阵 +1」才是硬判据，格子像素只作
    # 附加 evidence。真机 01:26:5x 拖的是 23 级「昆仑」，格 6 一直是空的；旧代码把它写成
    # 「读不到占用」，既掩盖了拖错卡，也没发现上阵数根本没涨。
    before = read_team_count(context, _screencap(context))
    power_before = read_team_power(context, _screencap(context))

    # P-247：落点优先从「当帧名字框」反推拖拽点，静态网格只作兜底。
    # 慢扫 swipe 之后列表行会与网格错开，按网格拖会滑到卡缝里（真机 13:18 连拖 3 次无效）。
    sx = sy = None
    source = "grid"

    for _attempt in range(1, SLOT_NAME_TRIES + 1):

        box = _find_name_box(context, _screencap(context), name)

        if box is not None:

            point = drag_point_from_name_box(box)

            if point is not None:
                sx, sy = point
                source = "name_box"
                break

        time.sleep(SLOT_NAME_SETTLE)

    if sx is None or sy is None:

        # P-239：名字框读不出时先尝试从当帧候选卡框（邻近角标/等级框或卡框边界）反推落点，
        # 避免还没回顶前就丢失当前帧卡心位置；若当前帧也反推不出再回顶逐屏定位。
        card_box = _find_card_box_for_slot(context, _screencap(context), slot)

        if card_box is not None:

            point = drag_point_from_card_box(card_box)

            if point is not None:
                sx, sy = point
                source = "card_box"
                log.info("[历战] 名字框读不出，按当帧卡框反推「%s」落点 (%d,%d)", name, sx, sy)

    if sx is None or sy is None:

        # P-239：名字框和当帧卡框都拿不到时不要直接按静态网格拖——慢扫之后列表停在半屏，
        # 网格已经错位，按网格拖会滑到卡缝（真机 2026-11-29 13:18/14:16/14:25 都踩过）。
        # 顺序必须是「先回顶、再逐屏读、命中立刻拖」：扫过的 slot 只对那一帧有效，
        # 拿旧 slot 回顶后拖会拖到顶行另一张卡上（真机 16:43「裂空」连拖两次没反应）。
        fresh = _locate_slot_from_top(context, name)

        if fresh is not None:
            slot = fresh

        top_image = _screencap(context)
        box = _find_name_box(context, top_image, name)

        if box is not None:

            point = drag_point_from_name_box(box)

            if point is not None:
                sx, sy = point
                source = "name_box_top"
                log.info("[历战] 回顶后按名字框找到「%s」的落点 (%d,%d)", name, sx, sy)

        if (sx is None or sy is None) and fresh is not None:

            card_box = _find_card_box_for_slot(context, top_image, slot)

            if card_box is not None:

                point = drag_point_from_card_box(card_box)

                if point is not None:
                    sx, sy = point
                    source = "card_box_top"
                    log.info("[历战] 回顶后按卡框找到「%s」的落点 (%d,%d)", name, sx, sy)

        if sx is None or sy is None:

            # P-240（真机 2026-11-29 16:53）：回顶后既读不到名字框、也找不到这张卡时，
            # 旧的静态网格落点完全是猜的——「裂空」按 slot2 (1182,159) 连拖 3 次都没反应，
            # 而那一屏的 slot2 其实是「缇尔锋」。盲拖既白跑一轮，还可能把别的卡拖进队伍
            # （16:56 就发生过换上/换下 幽兰，收尾还原只能靠名字框兜回）。这里改成
            # 「认不出就不拖」，把原因写进日志/诊断帧，符合「没找到卡不算成功」。
            if fresh is None:

                log.error(
                    "[历战] 候选列表里找不到「%s」的卡（滚动 %d 屏 + 阵营筛选都没命中），不做盲拖",
                    name,
                    CANDIDATE_SCAN_ROUNDS,
                )
                diag.fail(
                    "[历战] 候选列表里没有 %s 这张卡（可能未拥有 / 被筛选挤掉）" % (name,),
                    actual="回顶逐屏读 + 阵营筛选后仍无该名字；静态网格 slot%d 处是别的卡"
                    % (slot,),
                    expect="拖拽落点必须能按名字框或当帧列表核对到目标角色",
                )

                return False

            sx, sy = slots[slot]["drag_point"]
            log.warning(
                "[历战] 回顶后读不到「%s」的名字框与卡框，落点按当前这一屏的静态网格 slot%d (%d,%d)",
                name,
                slot,
                sx,
                sy,
            )

    tx, ty = grid_centers()[cell if anchor is None else anchor]

    # P-241 仪表：拖前帧 + 起点/终点/筛选状态一次记全，拖后再落一帧。
    # 真机 17:06 只有一句「候选筛选已复位为「全部」」，无法区分「起点错了」还是
    # 「手势没被识别」，事后只能靠重跑猜。
    _save_frame(context, "lastwar_drag_before")

    try:
        state_before = _read_filter_state(context, _screencap(context))
    except Exception as exc:  # noqa: BLE001 - 仪表不许改变控制流
        log.warning("[历战] 读拖前筛选状态失败：%s", repr(exc))
        state_before = None

    log.info(
        "[历战] 拖拽仪表：目标「%s」起点 (%d,%d) 源=%s slot%d → 终点 (%d,%d) 格 %s；"
        "筛选=%r 钉住=%r 上阵=%s 战力=%s",
        name,
        sx,
        sy,
        source,
        slot,
        tx,
        ty,
        cell_label(cell),
        state_before,
        _SWAP.get("pinned_faction"),
        before,
        power_before,
    )

    _swipe(context, sx, sy, tx, ty)
    time.sleep(POST_CHARACTER_DELAY / 1000.0)

    _save_frame(context, "lastwar_drag_after")

    try:
        state_after = _read_filter_state(context, _screencap(context))
    except Exception as exc:  # noqa: BLE001 - 仪表不许改变控制流
        log.warning("[历战] 读拖后筛选状态失败：%s", repr(exc))
        state_after = None

    if state_before and state_after and state_before != state_after:

        log.warning(
            "[历战] 拖拽期间筛选状态变了：%r → %r（P-241 要钉住的就是这个）",
            state_before,
            state_after,
        )

    after = read_team_count(context, _screencap(context))
    power_after = read_team_power(context, _screencap(context))
    occupied = verify_cell_occupied(_screencap(context), cell, context=context)
    label = cell_label(cell)
    pixel_fallback = "上阵计数读不出，按格子像素兜底"

    # 一档：上阵数 +1 ⇒ 成功（像素没读到只记 warning，不改结论）
    if before is not None and after is not None and after > before:

        placed.add(name)
        log.info(
            "[历战] 「%s」slot%d 已入格 %d（上阵 %d/%d，落点=%s %d,%d）",
            name,
            slot,
            label,
            after,
            TEAM_CAP,
            source,
            sx,
            sy,
        )

        if not occupied:
            log.warning(
                "[历战] 上阵数 +1，但格 %d 像素读不到占用（仍按成功处理；疑似重影/动画延迟）",
                label,
            )

        # P-239：不再开详情页核对身份（读名链真机不可靠）。战力变化只作旁证：
        # 上阵数 +1 说明确实多了一个人；战力没变只 warning，不改结论。
        if power_before is not None and power_after is not None:
            if abs(power_after - power_before) < 1:
                log.warning(
                    "[历战] 上阵数 +1，但战力没变（%d→%d）；仅作旁证告警",
                    power_before,
                    power_after,
                )

        return True

    if before is not None and after is not None:

        # P-237f：游戏直接拒收（上阵已满）会弹 toast，文案保留「无法放置」措辞。
        if read_place_blocked(context, _screencap(context)):

            log.error(
                "[历战] 入队被拒：游戏提示「%s，上阵人数已满」，格 %d 没放进去（上阵 %d/%d）",
                PLACE_BLOCK_WORD,
                label,
                after,
                TEAM_CAP,
            )
            diag.fail(
                "[历战] 入队未生效（拖入被拒）",
                actual="游戏提示『无法放置，上阵人数已满』（拖入被拒）；格 %d 仍空"
                % (label,),
                expect="目标格为空且上阵未满时才拖入",
            )

            return False

        # P-238：上阵计数会早/晚一帧、格子像素会被动画骗，只凭这两样就说「没生效」，
        # 会把「其实已经换过人」当成没变（真机 2026-11-29 14:25 那一拖 4 秒后露馅：
        # 队伍页 diff = 缺 幽兰 / 多 女王蜂）。所以这一档先去队伍页按名字实名读一次：
        # 读到目标角色就按生效处理，读到别人才重拖。
        roster = read_roster(context)

        if _SWAP.get("page_lost"):

            diag.fail(
                "[历战] 拖拽后读不到队伍实名，无法判定是否已入队",
                actual="回队伍页读 5 人名字失败（或读完回不到编队页），上阵计数也没涨",
                expect="先确认队伍真实状态再决定重拖/收尾",
            )

            return False

        if roster:

            if any(_names_agree(name_in_roster, name) for name_in_roster in roster):

                placed.add(name)
                log.info(
                    "[历战] 上阵计数没涨（%s/%d），但队伍页实名里已有「%s」（当前 %s）："
                    "按已入队处理，不再重拖",
                    after,
                    TEAM_CAP,
                    name,
                    "、".join(roster),
                )

                return True

            log.warning(
                "[历战] 队伍页实名核对：拖拽后名单里没有「%s」（当前 %s），确属未入队",
                name,
                "、".join(roster),
            )

        # 二档：上阵数没变 + 无 toast ⇒ 卡根本没被拖起来 / 拖偏；不许再写「读不到占用」。
        # P-245：这一档交给 _place_candidate 包装器重拖（最多 PLACE_TRIES 次），
        # 这里只置标记 + warning，不写 diag.fail（没重试完就宣告失败会误判）。
        _SWAP["place_retry"] = True
        log.warning(
            "[历战] 入队未生效：上阵仍是 %d/%d（拖前 %d/%d），格 %d 仍%s；"
            "toast 未命中，卡可能没被拖起来/拖偏",
            after,
            TEAM_CAP,
            before,
            TEAM_CAP,
            label,
            "空" if not occupied else "被占",
        )
        return False

    # 三档（P-238）：上阵计数读不出（before/after 任一为 None）时，不能直接凭格子像素猜；
    # 先查拒绝 toast，再走队伍页实名核对（read_roster），仅当队伍页也读不出时才做明确标记的像素兜底。
    if read_place_blocked(context, _screencap(context)):

        log.error(
            "[历战] 入队被拒：游戏提示「%s，上阵人数已满」，格 %d 没放进去（%s）",
            PLACE_BLOCK_WORD,
            label,
            pixel_fallback,
        )
        diag.fail(
            "[历战] 入队未生效（拖入被拒）",
            actual="游戏提示『无法放置，上阵人数已满』（拖入被拒）；格 %d 仍空"
            % (label,),
            expect="目标格为空且上阵未满时才拖入",
        )

        return False

    roster = read_roster(context)

    if _SWAP.get("page_lost"):

        diag.fail(
            "[历战] 拖拽后上阵计数与队伍实名均读不出，无法判定是否已入队",
            actual="回队伍页读 5 人名字失败（或读完回不到编队页），上阵计数也不可用（before=%s, after=%s）"
            % (before, after),
            expect="先确认队伍真实状态再决定重拖/收尾",
        )

        return False

    if roster:

        if any(_names_agree(name_in_roster, name) for name_in_roster in roster):

            placed.add(name)
            log.info(
                "[历战] 上阵计数读不出（before=%s, after=%s），但队伍页实名里已有「%s」（当前 %s）："
                "按已入队处理，不再重拖",
                before,
                after,
                name,
                "、".join(roster),
            )

            return True

        _SWAP["place_retry"] = True
        log.warning(
            "[历战] 上阵计数读不出，队伍页实名核对名单里没有「%s」（当前 %s），确属未入队；交由重拖",
            name,
            "、".join(roster),
        )

        return False

    # 最终兜底：上阵计数与队伍页实名都读不出时，才退回格子像素判据，文案必须写清是兜底。
    if occupied:

        placed.add(name)
        log.info(
            "[历战] 「%s」slot%d 已入格 %d（%s，队伍页实名也未读出）",
            name,
            slot,
            label,
            pixel_fallback,
        )

        return True

    log.warning(
        "[历战] 入队后格 %d 读不到占用；%s（toast 未命中，队伍页实名也未读出）",
        label,
        pixel_fallback,
    )
    diag.fail(
        "[历战] 入队未生效",
        actual="格 %d 读不到占用（%s，队伍页实名也未读出）" % (label, pixel_fallback),
        expect="拖入后该格为占用状态（上阵计数与队伍实名均读不出，只能按像素判）",
    )

    return False


def _save_frame(context, tag):
    """把当前帧落盘到 debug/lastwar/<时间戳>_<tag>.png；失败只 warning，不改变控制流。"""

    try:
        image = _screencap(context)
        os.makedirs(RESTORE_FRAME_DIR, exist_ok=True)
        path = os.path.join(
            RESTORE_FRAME_DIR,
            "%s_%s.png" % (time.strftime("%Y.%m.%d-%H.%M.%S"), tag),
        )

        written = False

        try:
            import cv2

            written = bool(cv2.imwrite(path, image))
        except Exception:
            written = False

        if not written:
            from PIL import Image

            Image.fromarray(image[:, :, ::-1]).save(path)

        log.info("[历战] 诊断帧已保存：%s", path)

        return path

    except Exception as exc:

        log.warning("[历战] 诊断帧保存失败（%s）：%s", tag, repr(exc))

        return None


def read_team_power(context, image):
    """读左上「战力：xxxxx」，返回整数或 None（读不到不猜）。"""

    joined = ""

    try:
        for word in _ocr_words(context, image, TEAM_POWER_ROI):
            joined += str(word.get("text") or "")
    except Exception as exc:  # noqa: BLE001 - 战力只是附加核对

        log.warning("[历战] 读战力失败：%s", repr(exc))
        return None

    match = TEAM_POWER_RE.search(joined)

    if not match:

        # P-242：宁可 None 也不猜——把半截数字当战力会让还原核对误判。
        log.warning("[历战] 战力读数里没有「战力：N」（OCR=%r）", joined[:60])
        return None

    try:
        return int(match.group(1))
    except (TypeError, ValueError):

        return None


def _read_filter_state(context, image):
    """候选列表右上角筛选按钮文案（「筛选」/「筛选中」）；读不出 None。

    只观测不点击：2026-11-29 真机发现读名期间筛选状态可能变，但点击筛选按钮会改
    筛选条件（= 换一批候选），比「记录 + 告警」更危险，所以这里只读不点。
    """

    for word in _ocr_words(context, image, FILTER_ROI):

        flat = str(word.get("text") or "").replace(" ", "")

        for label in FILTER_WORDS:

            if label in flat:
                return label

    return None


def _read_board_snapshot(context, run_id=None):
    """换人前快照：上阵数 + 战力 + 候选名单 + 占用的九宫格（筛选先复位「全部」）。

    P-239 取代「逐格点选读名」：真机 03:20 放大镜连 2 轮 x3 次找不到，130 秒失败。
    这里只读三个已验证可读的量；没有逐格名字，还原靠「撤人时 diff 记下的 {cell:name}」。
    """

    # P-241：拍快照必须看全量候选，先把钉住的阵营筛选解开。
    _SWAP["pinned_faction"] = None

    if not _reset_faction_filter(context):
        log.warning(
            "[历战] 筛选没能复位成「全部」，被撤的卡可能不在候选名单里；"
            "仍继续拍快照，撤人后 diff 认不出人时会 fail-closed"
        )

    #: P-251：格位基线 —— 收尾还原要知道「第几格该有谁」，先记这一帧的占用格，
    #: 再和队伍页 5 个名字按顺序配对。读不准（有 unknown）就不采用，只按名字补。
    cells = None
    board_image = None

    try:

        board_image = _screencap(context)
        states = board_states(board_image, context=context)

        if all(state in ("occupied", "empty") for state in states):
            cells = [index for index, state in enumerate(states) if state == "occupied"]
        else:
            log.warning("[历战] 快照棋盘有格读成 unknown，格位基线不采用：%s", states)

    except Exception as exc:  # noqa: BLE001 - 读数失败只降级，不影响换人

        log.warning("[历战] 快照读棋盘失败（%s），格位基线不采用", repr(exc))

    count = None

    for attempt in range(1, SNAPSHOT_COUNT_TRIES + 1):
        count = read_team_count(context, _screencap(context))
        if count is not None:
            break
        if attempt < SNAPSHOT_COUNT_TRIES:
            log.warning("[历战] 第 %d/%d 次读上阵数失败，重读", attempt, SNAPSHOT_COUNT_TRIES)
            time.sleep(CLEAR_CELL_SETTLE)

    if count is None:
        diag.fail(
            "[历战] 换人前快照读不到上阵数",
            actual="read_team_count 连续 %d 次返回 None（roi=%s）"
            % (SNAPSHOT_COUNT_TRIES, TEAM_COUNT_ROI),
            expect="读到「上阵 N/5」后再换人（否则失败时无法复核还原）",
        )
        return None

    if cells is not None and len(cells) != int(count):

        log.info(
            "[历战] 快照占用格 %d 个与上阵数 %d 不一致：%s，按竖长卡归一（P-252）",
            len(cells),
            int(count),
            [cell_label(cell) for cell in cells],
        )

        try:
            array = _to_rgb_array(board_image) if board_image is not None else None
        except Exception as exc:  # noqa: BLE001 - 读数失败只降级
            log.warning("[历战] 快照棋盘转数组失败（%s），格位基线不采用", repr(exc))
            array = None

        cells = merge_tall_cells(cells, int(count), array)

        if cells is None:
            log.warning(
                "[历战] 快照占用格归一后仍与上阵数 %d 对不上，格位基线不采用",
                int(count),
            )

    power = read_team_power(context, _screencap(context))

    if power is None:
        log.warning("[历战] 换人前战力读不出，还原时跳过战力核对")

    candidate_names = _scan_candidate_names(context, slow=False)

    if not candidate_names:
        log.warning("[历战] 换人前候选名单为空（OCR 没读到名字），撤人 diff 可能不可用")

    # P-243：再拍一份队伍页 5 卡名字，候选名单 diff 认不出人时用它做集合 diff 兜底。
    # 读不全（数量 != 上阵数）只 warning、记 None，主路径照旧；回不到编队页才 fail-closed。
    team_names = None
    team_image = _go_to_team_page(context)

    if team_image is None:

        current = _screencap(context)

        if _anchor_visible(context, current):
            log.warning("[历战] 快照拍队伍页名字时退不回队伍页，队伍名单兜底不可用")
        else:
            diag.fail(
                "[历战] 拍快照时退不回队伍页且不在编队页",
                actual="点返回 %d 次后既没看到「开始行动」也没看到「清空队伍」" % (TEAM_BACK_TRIES,),
                expect="退回队伍页读 5 卡名字后再回编队页换人",
            )
            return None

    else:

        names = _read_team_names(context, team_image)

        if len(names) != int(count):
            log.warning(
                "[历战] 队伍页 OCR 到 %d 个名字（上阵 %d），队伍名单兜底不可用：%s",
                len(names),
                count,
                "、".join(names) or "无",
            )
        else:
            team_names = names

        ok, _back_image, why = _enter_formation(context, team_image)

        if not ok:
            diag.fail(
                "[历战] 读队伍名单后回不到编队页",
                actual=why,
                expect="读队伍页 5 卡名字后点角色卡回到编队页（清空队伍可读）",
            )
            return None

    snapshot = {
        "count": int(count),
        "team_power": power,
        "candidate_names": sorted(candidate_names),
        "cells": list(cells or []),
        "team_names": list(team_names or []),
        "run_id": int(run_id or time.time()),
        "task_run": int(time.time()),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    log.info(
        "[历战] 换人前快照：上阵 %d/%d，战力=%s，候选名单 %d 个名字，队伍名单 %d 个名字%s",
        snapshot["count"],
        TEAM_CAP,
        power,
        len(candidate_names),
        len(snapshot["team_names"]),
        "" if team_names else "（兜底不可用）",
    )

    return snapshot


def _load_state_file():
    """读 config/lastwar_state.json；缺失/损坏返回 {}（不抛异常）。"""

    try:
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}

    return data if isinstance(data, dict) else {}


def _baseline_fresh(existing, now=None):
    """P-251：盘上的基线还算「本次任务」的吗。

    同一次任务里后续每个阵营都会再拍一次快照；如果每次都覆盖，基线就变成上一个
    阵营换完的样子，收尾还原等于没还原。判据 = 有格位+名字 且 拍的时间在 TTL 内。
    """

    if not existing:
        return False

    if not existing.get("team_names") or existing.get("cells") is None:
        return False

    try:
        created = float(existing.get("run_id") or existing.get("task_run") or 0)
    except (TypeError, ValueError):
        return False

    if created <= 0:
        return False

    age = (time.time() if now is None else float(now)) - created

    return 0 <= age <= BASELINE_TTL


def _write_state(context, snapshot):
    """把快照落盘到 config/lastwar_state.json（失败只 warning，不影响换人）。

    P-251：cells + team_names 是「格位基线」，收尾还原靠它；同一次任务里
    后续换队不再覆盖，只沿用它（内存里的 snapshot 仍按本次换队前的实况使用）。
    """

    existing = _load_state_file()

    if _baseline_fresh(existing):

        log.info(
            "[历战] 沿用本次任务已有的队伍基线（%s 拍的，上阵 %s/%d，战力=%s，格 %s），不覆盖",
            existing.get("created_at"),
            existing.get("count"),
            TEAM_CAP,
            existing.get("team_power"),
            "、".join(str(cell_label(int(cell))) for cell in (existing.get("cells") or [])) or "无",
        )
        snapshot["run_id"] = existing.get("run_id")
        snapshot["created_at"] = existing.get("created_at")

        return

    payload = {
        "count": snapshot.get("count"),
        "team_power": snapshot.get("team_power"),
        "candidate_names": list(snapshot.get("candidate_names") or []),
        "cells": [int(cell) for cell in (snapshot.get("cells") or [])],
        "team_names": list(snapshot.get("team_names") or []),
        "swaps": [],
        "run_id": snapshot.get("run_id") or int(time.time()),
        "task_run": snapshot.get("task_run") or int(time.time()),
        "created_at": snapshot.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    try:
        directory = os.path.dirname(SNAPSHOT_PATH)

        if directory:
            os.makedirs(directory, exist_ok=True)

        with open(SNAPSHOT_PATH, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1)

        log.info(
            "[历战] 队伍基线已保存：%s（上阵 %s/%d，战力=%s，格 %s，候选 %d 个名字，队伍名单 %d 个名字）",
            SNAPSHOT_PATH,
            payload["count"],
            TEAM_CAP,
            payload["team_power"],
            "、".join(str(cell_label(cell)) for cell in payload["cells"]) or "无",
            len(payload["candidate_names"]),
            len(payload["team_names"]),
        )

    except Exception as exc:  # noqa: BLE001 - 落盘失败不该毁掉换人

        log.warning("[历战] 保存队伍基线失败（%s）", repr(exc))


def _append_swap(record):
    """P-253：把一次成功的「撤人/放人」追加进 state 文件的 swaps 流水。

    收尾还原按它逆序撤销，不依赖队伍页名单（那条链在「从编队页返回」的场景
    不可达）。落盘失败只 warning：换人本身不该因为写盘失败而失败。
    """
    try:
        data = _load_state_file()
        swaps = [item for item in (data.get("swaps") or []) if isinstance(item, dict)]
        swaps.append(
            {
                "op": str(record.get("op")),
                "cell": int(record.get("cell")),
                "name": record.get("name"),
            }
        )
        data["swaps"] = swaps[-SWAP_LOG_MAX:]
        directory = os.path.dirname(SNAPSHOT_PATH)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(SNAPSHOT_PATH, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        log.info(
            "[历战] 换人流水 +1：%s 格%d %s（共 %d 步）",
            "放人" if record.get("op") == "place" else "撤人",
            cell_label(int(record.get("cell"))),
            record.get("name") or "?",
            len(data["swaps"]),
        )
    except Exception as exc:  # noqa: BLE001 - 流水写盘失败不该毁掉换人
        log.warning("[历战] 记录换人流水失败（%s）", repr(exc))


def plan_restore(baseline_cells, baseline_names, current_cells, current_names):
    """纯函数：收尾还原要不要动队伍、要撤哪些格、把谁补回哪个格。

    P-252 改口径：没有逐格名字（P-239 已放弃读名链），基线只能承诺两件事 ——
    「占的是哪几个格」和「队里是哪几个人」，**不承诺谁站哪格**。旧实现按
    `zip(cells, names)` 逐格配对，而 cells 是格位升序、names 是队伍页顺序，
    配出来的对子是错的；照着它去撤/补会把队伍洗牌，而人数与战力不变，复核
    还会静默通过（真机第 6 轮基线 cells=[1,5,6,7,8]、names=["洛贝拉","瑞泽",
    "赤夕","波塞冬","乌琳"] 就是这种情形）。

    现在的判定：
      1）当前占着、基线里没有的格 → 撤；
      2）基线里有、队里没有的名字 → 补回基线的空格（空格不够时按倒序腾一个
         占用的基线格，撤下来的若是基线成员，下一轮会再补回）；
      3）名字/格位没读全（数量对不上）→ 不猜：只撤基线外的格，补人交人工。
    """

    base_cells = [int(cell) for cell in (baseline_cells or [])]
    base_names = [str(name) for name in (baseline_names or [])]
    cur_cells = [int(cell) for cell in (current_cells or [])]
    cur_names = [str(name) for name in (current_names or [])]

    result = {"noop": True, "clear": [], "place": [], "uncertain": False, "reason": ""}

    if not base_names or not base_cells:
        result["reason"] = "没有可用的队伍基线（缺格位或名字），跳过还原"
        return result

    paired_base = len(base_cells) == len(base_names)
    paired_cur = len(cur_cells) == len(cur_names)

    if not paired_base or not paired_cur:

        clear = [cell for cell in sorted(cur_cells) if cell not in base_cells]

        result.update(
            {
                "noop": not clear,
                "clear": clear,
                "place": [],
                "uncertain": True,
                "reason": "队伍名单没读全（基线 %d 格/%d 名，当前 %d 格/%d 名），只撤多出来的格"
                % (len(base_cells), len(base_names), len(cur_cells), len(cur_names)),
            }
        )

        return result

    base_norm = {_normalize_name(name) for name in base_names}
    cur_norm = {_normalize_name(name) for name in cur_names}

    base_grid = sorted(set(base_cells))
    cur_grid = sorted(set(cur_cells))

    missing = [name for name in base_names if _normalize_name(name) not in cur_norm]
    foreign = [cell for cell in cur_grid if cell not in base_grid]

    if not missing and not foreign and cur_grid == base_grid:
        result["reason"] = "队伍已与基线一致（占格 %s，队员 %s）" % (
            "、".join("格%d" % cell_label(cell) for cell in base_grid),
            "、".join(base_names),
        )
        return result

    free = [cell for cell in base_grid if cell not in cur_grid]
    evict = []

    if len(missing) > len(free):
        occupied_base = [cell for cell in base_grid if cell in cur_grid]
        evict = sorted(occupied_base, reverse=True)[: len(missing) - len(free)]

    clear = sorted(foreign + evict)
    place = list(zip(sorted(free + evict), missing))

    result.update(
        {
            "noop": False,
            "clear": clear,
            "place": place,
            "reason": "队伍与基线不一致（缺 %s；基线外占用 %s）"
            % (
                "、".join(missing) or "无",
                "、".join("格%d" % cell_label(cell) for cell in foreign) or "无",
            ),
        }
    )

    return result


def _manual_restore_hint(cells, names):
    """还原失败时给用户的可执行提示：哪个格该是谁。"""

    if cells and len(cells) == len(names):

        body = "、".join(
            "格 %s = %s" % (cell_label(int(cell)), name)
            for cell, name in zip(cells, names)
        )

    else:

        body = "、".join(names)

    return "请手动补回：" + (body or "（基线里没有名字）")


def _dismiss_exit_dialog(context):
    """点主页偶尔会弹「确认退出?」：认到就点确定，别让弹窗吃掉后面的点击。"""

    try:
        image = _screencap(context)
    except Exception:  # noqa: BLE001
        return False

    hit = False

    for word in _ocr_words(context, image, EXIT_DIALOG_ROI):

        flat = str(word.get("text") or "").replace(" ", "")

        if any(anchor in flat for anchor in EXIT_DIALOG_WORDS):
            hit = True
            break

    if not hit:
        return False

    log.info("[历战] 收尾还原：主页弹了「确认退出?」，点「确定」")
    _click(context, EXIT_DIALOG_OK[0], EXIT_DIALOG_OK[1])
    time.sleep(HOME_SETTLE)

    return True


def _home_visible(context, image):
    """主页判定：右下「出击」按钮上那段字。读不到一律当不在主页。"""

    try:
        words = _ocr_words(context, image, HOME_ATTACK_ROI)
    except Exception:  # noqa: BLE001 - 主页判定失败按不在主页处理，走返回兜底
        return False

    text = "".join(str(word.get("text") or "") for word in words).replace(" ", "")

    return "出击" in text


def _open_formation_for_restore(context):
    """收尾还原：从任意页面回到历战编队页（九宫格可读）。返回 (ok, reason)。"""

    last = "认不到编队页锚点（「清空队伍」不在 roi=%s）" % (TEAM_PANEL_ROI,)

    for attempt in range(1, RESTORE_TRIES + 1):

        try:
            image = _screencap(context)
        except Exception as exc:  # noqa: BLE001
            return False, "收尾还原读屏失败：%s" % (repr(exc),)

        if _anchor_visible(context, image):
            return True, ""

        if _team_page_visible(context, image):

            ok, _image, why = _enter_formation(context, image)

            if ok:
                return True, ""

            last = why

        if _home_visible(context, image):

            log.info("[历战] 收尾还原：已在主页，直接点编队 tab")

        else:

            # P-252：不在主页时先按返回退一层。
            # 真机 2026-11-30 17:29 卡在玩家名片页：这一版主页的「主页」键（226,46）
            # 正好落在玩家信息条上，点它反而打开名片页，于是「点主页 → 点编队」
            # 永远到不了编队页。所以先在非主页页面按返回，确认到主页后才点编队。
            log.info("[历战] 收尾还原：当前不在主页，先按返回")

            try:
                _click(context, BACK_POINT[0], BACK_POINT[1])
            except Exception:  # noqa: BLE001 - 返回失败也继续往下试
                pass

            time.sleep(PAGE_SETTLE)

            try:
                image = _screencap(context)
            except Exception:  # noqa: BLE001
                image = None

            if image is not None and _anchor_visible(context, image):
                return True, ""

            if image is not None and _team_page_visible(context, image):

                ok, _image, why = _enter_formation(context, image)

                if ok:
                    return True, ""

                last = why

            if image is not None and not _home_visible(context, image):

                # 还不在主页：这一页的顶栏「主页」键才是真的主页键，点它。
                try:
                    _click(context, HOME_POINT[0], HOME_POINT[1])
                except Exception:  # noqa: BLE001
                    pass

                time.sleep(HOME_SETTLE)
                _dismiss_exit_dialog(context)

        try:
            _click(context, TEAM_TAB_POINT[0], TEAM_TAB_POINT[1])
        except Exception as exc:  # noqa: BLE001
            return False, "收尾还原点编队 tab (%d,%d) 失败：%s" % (
                TEAM_TAB_POINT[0],
                TEAM_TAB_POINT[1],
                repr(exc),
            )

        time.sleep(HOME_SETTLE)

        log.info(
            "[历战] 收尾还原第 %d/%d 轮：点编队 tab，准备读当前队伍",
            attempt,
            RESTORE_TRIES,
        )

    return False, last + "：%d 轮都回不到编队页" % (RESTORE_TRIES,)


def _remove_cell_for_restore(context, cell):
    """收尾还原专用：把格子里的队员拖回候选区、点确定、复核该格已空。"""

    centers = grid_centers()

    if not 0 <= int(cell) < len(centers):
        log.error("[历战] 收尾还原：格位越界 %r", cell)
        return False

    start = centers[int(cell)]

    for attempt in range(1, PLACE_TRIES + 1):

        try:
            _swipe(context, start[0], start[1], RETURN_POINT[0], RETURN_POINT[1])
        except Exception as exc:  # noqa: BLE001
            log.warning("[历战] 收尾还原：从格 %s 起拖失败（%s）", cell_label(cell), repr(exc))
            continue

        time.sleep(CLEAR_CELL_SETTLE)
        status = _confirm_remove_dialog(context, _screencap(context))

        if status == "still_open":
            log.error("[历战] 收尾还原：格 %s 的移除确认框没关掉", cell_label(cell))
            return False

        state = read_cell_state(_screencap(context), int(cell), context=context)

        if state == "empty":
            log.info("[历战] 收尾还原：格 %s 已撤空（第 %d 次成功）", cell_label(cell), attempt)
            return True

        log.warning(
            "[历战] 收尾还原：格 %s 撤人后读数=%s（第 %d/%d 次）",
            cell_label(cell),
            state,
            attempt,
            PLACE_TRIES,
        )
        time.sleep(CLEAR_CELL_SETTLE)

    return False


def _formation_ready(context):
    """当下就在编队页（「清空队伍」锚点在）？读屏失败当 False 处理。"""

    try:
        return bool(_anchor_visible(context, _screencap(context)))
    except Exception:  # noqa: BLE001 - 读屏失败交给调用方重开页面
        return False


def _reapply_baseline(context, base_cells, base_names):
    """把队伍重建回基线：**全程留 1 人**，撤掉多余的再按基线放人。

    P-252 修订（真机 2026-11-30 17:18）：旧实现把 5 人全撤空再逐个放回，撤到 0 人时
    编队页进入「空队伍」形态 —— 「清空队伍」变灰、点角色卡落到个人信息页，之后既认不到
    锚点也找不到候选卡（帧 lastwar_restore_end 就是个人信息页）。改成：
      ① 保留编号最小的占用格，撤掉其余全部（逐格用队伍页名单 diff 认人，只做日志）；
      ② 按基线格从空位开始放人；队伍满员就先撤掉那个「保留格」腾出容量。
    返回 "" 表示没报错（是否真对上由 _baseline_problems 复核）。
    """

    base_cells = sorted(int(cell) for cell in base_cells)
    base_norm = {_normalize_name(name) for name in base_names}

    if not _formation_ready(context):

        ok, reason = _open_formation_for_restore(context)

        if not ok:
            return reason

    image = _screencap(context)
    states = board_states(image, context=context)

    if any(state not in ("occupied", "empty") for state in states):
        return "棋盘有格读成 unknown：%s" % (states,)

    occupied = [index for index, state in enumerate(states) if state == "occupied"]

    if len(occupied) > len(base_names):

        try:
            array = _to_rgb_array(image)
        except Exception:  # noqa: BLE001 - 转数组失败就按原读数比
            array = None

        merged = merge_tall_cells(occupied, len(base_names), array)

        if merged is not None:
            occupied = merged

    if not occupied:
        return "队伍是空的：空队伍形态下认不到编队页锚点，请手动补人"

    keep = sorted(occupied)[0]
    roster = read_roster(context)

    if roster is None:
        return "读不到队伍名单"

    alive = list(roster)
    keep_alive = True

    for cell in sorted(occupied, reverse=True):

        if cell == keep:
            continue

        ok, name = _clear_cell(context, cell, alive)

        if not ok:
            return "格 %s 撤不下来" % cell_label(cell)

        if name:

            alive = [
                item for item in alive if _normalize_name(item) != _normalize_name(name)
            ]

        log.info(
            "[历战] 收尾还原：撤掉格 %d（%s）", cell_label(cell), name or "名字没认出"
        )

    roster = read_roster(context)

    if roster is None:
        return "撤完读不到队伍名单"

    keep_name = roster[0] if roster else None
    placed = []

    if keep_name and keep in base_cells and _normalize_name(keep_name) in base_norm:

        placed.append(keep)
        pending = [
            name for name in base_names if _normalize_name(name) != _normalize_name(keep_name)
        ]
    else:
        pending = list(base_names)

    team_count = len(roster or [])
    current = {keep} if keep_alive else set()

    while pending:

        free = [cell for cell in base_cells if cell not in current]

        if not free:

            if not keep_alive:
                return "基线格全被占着，腾不出位置放「%s」" % (pending[0],)

            ok, name = _clear_cell(context, keep, read_roster(context) or [])

            if not ok:
                return "腾格时格 %s 撤不下来" % cell_label(keep)

            current.discard(keep)
            keep_alive = False
            team_count = max(0, team_count - 1)
            log.info(
                "[历战] 收尾还原：撤掉保留格 %d（%s）腾位置",
                cell_label(keep),
                name or "名字没认出",
            )
            continue

        if team_count >= TEAM_CAP:

            if not keep_alive:
                return "队伍 %d/%d 已满、也没有可腾的格，缺「%s」" % (
                    team_count,
                    TEAM_CAP,
                    pending[0],
                )

            ok, name = _clear_cell(context, keep, read_roster(context) or [])

            if not ok:
                return "腾格时格 %s 撤不下来" % cell_label(keep)

            current.discard(keep)
            keep_alive = False
            team_count = max(0, team_count - 1)
            log.info(
                "[历战] 收尾还原：撤掉保留格 %d（%s）腾容量",
                cell_label(keep),
                name or "名字没认出",
            )
            continue

        cell = free[0]
        name = pending[0]
        _reset_faction_filter(context)

        if not _place_candidate(context, name, cell):
            return "「%s」放不回格 %s" % (name, cell_label(cell))

        current.add(cell)
        pending.pop(0)
        team_count += 1

    return ""


def _baseline_problems(context, baseline, require_names=True):
    """复核还原结果：占格集合 == 基线 + 队员名字集合 == 基线 + 上阵数 + 战力。

    P-252：按集合比，不按「谁站哪格」比（没有逐格名字）；名称归一后比较，
    避免 OCR 形近字（座兰/幽兰）被当成换了人。
    """

    cells = [int(cell) for cell in (baseline.get("cells") or [])]
    names = [str(name) for name in (baseline.get("team_names") or [])]
    problems = []

    image = _screencap(context)
    states = board_states(image, context=context)

    if any(state not in ("occupied", "empty") for state in states):
        return ["棋盘有格读成 unknown：%s" % (states,)]

    occupied = [index for index, state in enumerate(states) if state == "occupied"]

    if len(occupied) > len(names):

        try:
            array = _to_rgb_array(image)
        except Exception:  # noqa: BLE001 - 转数组失败就按原读数比
            array = None

        merged = merge_tall_cells(occupied, len(names), array)

        if merged is None:
            problems.append(
                "占用格 %s 与基线人数 %d 对不上"
                % ("、".join("格%d" % cell_label(cell) for cell in occupied), len(names))
            )
        else:
            occupied = merged

    if sorted(occupied) != sorted(cells):
        problems.append(
            "占用格 %s ≠ 基线 %s"
            % (
                "、".join("格%d" % cell_label(cell) for cell in sorted(occupied)) or "无",
                "、".join("格%d" % cell_label(cell) for cell in sorted(cells)) or "无",
            )
        )

    if not require_names:
        # P-253：流水逆向的复核只认「占格集合 + 上阵数 + 战力」；队伍页名单在
        # 「从编队页返回」的场景不可达，不作为硬判据。
        log.info("[历战] 复核跳过队伍名单（流水逆向模式）")
        roster = None
    else:
        roster = read_roster(context)

    if require_names and roster is None:
        problems.append("读不到当前队伍名单")
    if roster is not None:
        cur_norm = {_normalize_name(name) for name in roster}
        base_norm = {_normalize_name(name) for name in names}

        if cur_norm != base_norm:
            missing = [name for name in names if _normalize_name(name) not in cur_norm]
            extra = [name for name in roster if _normalize_name(name) not in base_norm]
            problems.append(
                "队伍名单不符（缺 %s；多 %s）"
                % ("、".join(missing) or "无", "、".join(extra) or "无")
            )

    expected_count = baseline.get("count")
    total = read_team_count(context, _screencap(context))

    if total is None:
        log.warning("[历战] 还原后上阵数读不出，跳过人数核对")
    elif expected_count is not None and total != expected_count:
        problems.append(
            "上阵 %d/%d（应为 %d/%d）" % (total, TEAM_CAP, expected_count, TEAM_CAP)
        )

    expected_power = baseline.get("team_power")

    if expected_power is not None:
        power = read_team_power(context, _screencap(context))

        if power is None:
            log.warning("[历战] 还原后战力读不出，跳过战力核对")
        elif power != expected_power:
            problems.append("战力 %d≠%d" % (power, expected_power))

    return problems


def _drop_swaps():
    """流水撤销干净后把 swaps 清空（基线保留）：否则同一份流水会被下一次收尾重复回放。"""

    try:

        data = _load_state_file()

        if not isinstance(data, dict) or not data.get("swaps"):
            return

        data["swaps"] = []

        directory = os.path.dirname(SNAPSHOT_PATH)

        if directory:
            os.makedirs(directory, exist_ok=True)

        with open(SNAPSHOT_PATH, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)

        log.info("[历战] 换人流水已回放完毕，清空（基线保留）")

    except Exception as exc:  # noqa: BLE001

        log.warning("[历战] 清空换人流水失败：%r", exc)


def _undo_swaps(context, baseline):
    """P-253/P-258：把流水折叠成「每格开跑前的样子」，再逐格复原。

    真机 2026-11-30 18:26–18:31 用「逆序逐条回放」撤 15 步，花了 4 分钟：同一个人
    被搬来搬去（阿尔卑斯→旋律→莉普丝→裂空 全在格2），每多一步就多一次拖拽失败风险。
    折叠只读流水自己的记录，不猜也不读队伍页：
    - 某格第一次出现是 clear(name) → 这格开跑前是这个人；
    - 某格第一次出现是 place     → 这格开跑前是空的（撤空即复原）。
    然后对每个涉及到的格：占着就先撤（不认人），该放回谁就放回谁 —— 每格最多 2 步，
    而且始终「先撤后放」，队伍人数不会中途归零（0 人的编队页锚点会消失）。
    """

    swaps = [item for item in (baseline.get("swaps") or []) if isinstance(item, dict)]

    if not swaps:

        return ""

    before = {}

    for record in swaps:

        try:

            cell = int(record.get("cell"))

        except (TypeError, ValueError):

            return "流水里有非法格位：%r" % (record,)

        if cell in before:

            continue

        op = record.get("op")
        name = record.get("name")

        if op == "clear":

            before[cell] = name or None

        elif op == "place":

            before[cell] = None

        else:

            log.warning("[历战] 流水里有无法折叠的步骤：%r", record)

    if not before:

        return ""

    log.info(
        "[历战] 折叠换人流水：%s（共 %d 格，原始 %d 步）",
        "、".join(
            ("格%d←%s" % (cell_label(cell), name or "空"))
            for cell, name in sorted(before.items())
        ),
        len(before),
        len(swaps),
    )

    cells = sorted(before)

    for step, cell in enumerate(cells, 1):

        name = before[cell]

        try:

            occupied = _state_at(board_states(_screencap(context), context=context), cell)

        except Exception as exc:  # noqa: BLE001

            return "读不出格%d 的占用状态：%r" % (cell_label(cell), exc)

        if occupied == "occupied":

            ok, got = _clear_cell(context, cell, None, identify=False)

            if not ok:

                return "撤不掉格%d（当前占着「%s」）" % (cell_label(cell), got or "?")

        if not name:

            log.info("[历战] 折叠复原 %d/%d：格%d 撤空（开跑前就是空的）", step, len(cells), cell_label(cell))

            continue

        if not _reset_faction_filter(context):

            log.warning("[历战] 放回「%s」前复位筛选失败，按当前列表试", name)

        if not _place_candidate(context, name, cell):

            return "放不回格%d（%s）" % (cell_label(cell), name)

        log.info("[历战] 折叠复原 %d/%d：格%d ← 「%s」", step, len(cells), cell_label(cell), name)

    return ""

#: P-259：还原结束后要把界面带回「任务奖励」页，否则下游「历战演练-任务奖励领取」节点
#: 在编队页上永远认不到标题。以下 ROI 与点击点都来自真机 1280×720 帧。
REWARD_TITLE_ROI = [60, 80, 420, 90]
DETAIL_WORD_ROI = [430, 540, 420, 90]
STAGE_LIST_WORD_ROI = [20, 500, 420, 120]
SPECIAL_MISSION_ROI = [390, 370, 340, 120]
CAROUSEL_ROI = [60, 180, 1160, 420]
HOME_ATTACK_POINT = (1205, 630)
ACTIVITY_ENTRY_POINT = (640, 152)
REWARD_NAV_ROUNDS = 8
EVENT_TITLE_ROI = [560, 70, 240, 50]
SPECIAL_CONFIRM_POINT = (640, 400)
STAGE_FIRST_CARD_POINT = (223, 350)
REWARD_OPEN_POINT = (113, 619)


def _page_words_text(context, roi):
    """ROI 内 OCR 拼成一段无空格文本；取帧/OCR 异常一律当空串（判页失败按「不是这页」）。"""

    try:
        words = _ocr_words(context, _screencap(context), roi)
    except Exception:  # noqa: BLE001
        return ""

    return "".join(str(word.get("text") or "") for word in words).replace(" ", "")


def _tap_lastwar_card(context):
    """活动探索轮播里找「历战试炼」卡并点开；找不到就左滑再找。返回是否点到。"""

    for _swipe_try in range(5):

        try:
            words = _ocr_words(context, _screencap(context), CAROUSEL_ROI)
        except Exception:  # noqa: BLE001
            words = []

        for word in words:

            if "历战试炼" not in str(word.get("text") or ""):
                continue

            box = list(word.get("box") or (0, 0, 0, 0))

            _click(context, box[0] + box[2] // 2, box[1] + box[3] // 2)
            return True

        _swipe(context, 1100, 430, 220, 430, 600)
        time.sleep(PAGE_SETTLE)

    return False


def _page_tag(context):
    """当前页面的一句话标签，只用于日志（判据仍然各走各的 ROI）。"""

    if "任务奖励" in _page_words_text(context, REWARD_TITLE_ROI):
        return "任务奖励页"

    if "难度选择" in _page_words_text(context, DETAIL_WORD_ROI):
        return "关卡详情页"

    if "任务进度" in _page_words_text(context, STAGE_LIST_WORD_ROI):
        return "关卡列表"

    if "特遣挑战" in _page_words_text(context, SPECIAL_MISSION_ROI):
        return "特遣挑战开场页"

    if "活动探索" in _page_words_text(context, EVENT_TITLE_ROI):
        return "活动探索页"

    return "认不出的页面"


def _back_to_rewards_after_restore(context):
    """P-259/P-261/P-265：还原完队伍后把界面带回「关卡详情」页，交还给下游领奖励节点。

    P-265（20:50 真机）：目标页是「关卡详情」，不是任务奖励页。下游
    「历战演练-任务奖励领取」的识别是 OCR「任务目标」按钮（roi 38,593,155,51，
    该按钮只在关卡详情页上）——导航一直开到任务奖励页后，那个节点认不到按钮，
    迟迟不匹配，框架把「历战试炼-结束还原」判 Failed 再走 task_fail，
    日志里就出现「动作返回 True」紧跟「Node.Failed 历战试炼-结束还原」。
    停在任务奖励页时按一次返回回到详情页，别再往下开。

    真机 2026-11-30 18:50：收尾还原成功（战力回到 40101）后停在编队页，
    下游「历战演练-任务奖励领取」认不到「任务奖励」标题 ⇒ 任务卡住不结束。
    这里按真机验证过的路径走：编队页→返回→主页→出击→活动探索→历战试炼卡
    →特遣挑战→关卡列表→关卡详情→任务目标。

    P-261（19:31 真机）：每步只点一次太脆——点空了或者判据认不出就整段放弃，
    界面留在半路。改成「按当前页逐轮推进」的状态机，每轮都能把卡住的那一步补点；
    认不出页面时最多按一次返回，仍认不出才停（不盲点）。
    """

    for _round in range(1, REWARD_NAV_ROUNDS + 1):

        if "任务奖励" in _page_words_text(context, REWARD_TITLE_ROI):

            # 下游要的是关卡详情页（它自己点「任务目标」开奖励页）；已经开到奖励页就退回去
            log.info("[历战] 还原后停在任务奖励页，按一次返回回到关卡详情（第 %d 轮）", _round)
            _click(context, BACK_POINT[0], BACK_POINT[1])
            time.sleep(PAGE_SETTLE)
            continue

        if "难度选择" in _page_words_text(context, DETAIL_WORD_ROI):

            log.info("[历战] 还原后已回到关卡详情页（第 %d 轮），交给领奖励节点", _round)
            return True

        if "任务进度" in _page_words_text(context, STAGE_LIST_WORD_ROI):

            log.info("[历战] 还原后导航：在关卡列表，点首卡进关卡详情（第 %d 轮）", _round)
            _click(context, STAGE_FIRST_CARD_POINT[0], STAGE_FIRST_CARD_POINT[1])
            time.sleep(HOME_SETTLE)
            continue

        if "特遣挑战" in _page_words_text(context, SPECIAL_MISSION_ROI):

            log.info("[历战] 还原后导航：在特遣挑战开场页，点一下进关卡列表（第 %d 轮）", _round)
            _click(context, SPECIAL_CONFIRM_POINT[0], SPECIAL_CONFIRM_POINT[1])
            time.sleep(HOME_SETTLE)
            continue

        if "活动探索" in _page_words_text(context, EVENT_TITLE_ROI):

            log.info("[历战] 还原后导航：在活动探索页，找「历战试炼」卡（第 %d 轮）", _round)

            if not _tap_lastwar_card(context):
                log.warning("[历战] 还原后活动探索里没找到「历战试炼」卡，任务奖励页没打开")
                return False

            time.sleep(HOME_SETTLE)
            continue

        try:
            image = _screencap(context)
        except Exception:  # noqa: BLE001
            image = None

        if image is not None and _home_visible(context, image):

            log.info("[历战] 还原后导航：在主页，点出击→活动探索（第 %d 轮）", _round)
            _click(context, HOME_ATTACK_POINT[0], HOME_ATTACK_POINT[1])
            time.sleep(HOME_SETTLE)
            _click(context, ACTIVITY_ENTRY_POINT[0], ACTIVITY_ENTRY_POINT[1])
            time.sleep(HOME_SETTLE)
            continue

        log.warning("[历战] 还原后导航：第 %d 轮认不出当前页面（%s），按一次返回再试", _round, _page_tag(context))
        _click(context, BACK_POINT[0], BACK_POINT[1])
        time.sleep(PAGE_SETTLE)

    if "难度选择" in _page_words_text(context, DETAIL_WORD_ROI):

        log.info("[历战] 还原后已回到关卡详情页")
        return True

    log.warning("[历战] 还原后没回到关卡详情页，交给下游节点处理")
    return False

def restore_after_run(context):
    """P-251：任务收尾把队伍还原到「本次任务开跑前」的格位基线。

    基线由第一次换队前的快照落盘（cells + team_names + count + power），同一次任务
    只拍一次。P-252：没有逐格名字，基线只承诺「占的格集合」+「队员名字集合」，
    不承诺谁站哪格；不一致就按基线重建（清空格 → 按基线格放人），再按集合复核。
    还原失败一律返回 False（上层 task_fail + 落帧 + 人工补人清单），
    绝不静默当成成功 —— 用户 2026-11-30 明确要求「还原失败就要任务失败」。
    """

    baseline = _load_state_file()
    names = [str(name) for name in (baseline.get("team_names") or [])]
    cells = baseline.get("cells")
    power = baseline.get("team_power")

    if not names or cells is None:
        log.info("[历战] 收尾还原：没有可用的队伍基线（%s），跳过", SNAPSHOT_PATH)
        diag.done("历战·收尾还原", "没有队伍基线（本次任务没换过人），无需还原")
        return True

    cells = [int(cell) for cell in cells]

    diag.stage(
        "历战·收尾还原",
        "基线：占格 %s；队员 %s；上阵 %s/%d，战力=%s"
        % (
            "、".join("格%d" % cell_label(cell) for cell in sorted(cells)) or "无",
            "、".join(names) or "无",
            baseline.get("count"),
            TEAM_CAP,
            power,
        ),
    )

    problems = []
    swaps = [item for item in (baseline.get("swaps") or []) if isinstance(item, dict)]


    # P-253：流水逆向优先 —— 本轮每次成功撤/放都记在 swaps 里，逆序撤销是唯一不依赖
    # 「队伍页名单」的确定性还原（真机 2026-11-30 17:32：从编队页连点两次返回都回不到
    # 队伍页，名单链在收尾场景基本不可达）。
    if swaps:

        log.info("[历战] 收尾还原：按换人流水逆向撤销（%d 步）", len(swaps))

        for attempt in range(1, RESTORE_TRIES + 1):

            ok, reason = _open_formation_for_restore(context)

            if not ok:
                problems.append(reason)
                log.warning(
                    "[历战] 收尾还原（流水）第 %d/%d 轮：%s", attempt, RESTORE_TRIES, reason
                )
                continue

            fail = _undo_swaps(context, baseline)

            if fail:
                problems.append(fail)
                log.warning(
                    "[历战] 收尾还原（流水）失败：%s（第 %d/%d 轮）",
                    fail,
                    attempt,
                    RESTORE_TRIES,
                )
                continue

            left = _baseline_problems(context, baseline, require_names=False)

            if not left:
                log.info(
                    "[历战] 收尾还原完成（流水逆向）：占格 %s，上阵 %s/%d，战力 %s",
                    "、".join("格%d" % cell_label(cell) for cell in sorted(cells)),
                    baseline.get("count"),
                    TEAM_CAP,
                    power,
                )
                _drop_swaps()
                diag.done("历战·收尾还原", "队伍已还原到换人前（战力 %s）" % (power,))
                _back_to_rewards_after_restore(context)
                return True

            problems.extend(left)
            log.warning("[历战] 收尾还原（流水）后复核不过：%s", "；".join(left))

        log.warning("[历战] 流水逆向没还原干净，改用「按基线重建」再试")

    for attempt in range(1, RESTORE_TRIES + 1):

        ok, reason = _open_formation_for_restore(context)

        if not ok:
            problems.append(reason)

            log.warning("[历战] 收尾还原第 %d/%d 轮：%s", attempt, RESTORE_TRIES, reason)
            continue

        left = _baseline_problems(context, baseline)

        if not left:
            log.info(
                "[历战] 收尾还原：第 %d 轮复核已与基线一致（队员 %s，战力 %s）",
                attempt,
                "、".join(names),
                power,
            )
            diag.done("历战·收尾还原", "队伍已与基线一致（战力 %s）" % (power,))
            _back_to_rewards_after_restore(context)
            return True

        log.info(
            "[历战] 收尾还原第 %d/%d 轮：%s",
            attempt,
            RESTORE_TRIES,
            "；".join(left),
        )

        fail = _reapply_baseline(context, cells, names)

        if fail:
            problems.append(fail)
            log.warning(
                "[历战] 收尾还原失败：%s（第 %d/%d 轮）", fail, attempt, RESTORE_TRIES
            )
            continue

        left = _baseline_problems(context, baseline)

        if not left:
            log.info(
                "[历战] 收尾还原完成：占格 %s，队员 %s（战力 %s）",
                "、".join("格%d" % cell_label(cell) for cell in sorted(cells)),
                "、".join(names),
                power,
            )
            diag.done("历战·收尾还原", "队伍已还原到换人前（战力 %s）" % (power,))
            _back_to_rewards_after_restore(context)
            return True

        problems.extend(left)
        log.warning("[历战] 收尾还原后复核不过：%s", "；".join(left))

    # P-268（真机 2026-11-30 22:59 修正落点）：没有换人流水、本轮也没真撤过人 ⇒ 队伍没被这次任务动过，
    # 这时「读不到队伍名单 / 退不回队伍页」只是拿不到证据，不说明队伍脏，不能把任务判死。
    # 上一版把判据放在「按基线重建」的 `if not ok:` 里，可实际先失败的是 `_baseline_problems`
    # 的「读不到当前队伍名单」，那条分支根本没走到（22:59 那轮就是这样把没换过人的任务判死的）。
    # 反过来，如果队伍读得到且与基线不一致（上次进程被杀留下的脏队伍），上面的重建已经跑过，不会落到这里。
    # 判据只认「证据拿不到」（读不到/读不出/退不回）——真读到不一致（放不回、复核与基线不同）
    # 仍然判失败，那是队伍真的脏了。
    unreadable = bool(problems) and all(
        any(
            word in item
            for word in (
                "读不到",
                "读不出",
                "退不回",
                "回不到",
                "认不到",
                "没看到队伍页锚点",
                "没看到编队页",
            )
        )
        for item in dict.fromkeys(problems)
    )

    if not swaps and not _SWAP.get("dirty") and unreadable:

        log.info(
            "[历战] 收尾还原：没有换人流水、本轮也没撤过人，读不到队伍名单不算失败（%s）",
            "；".join(dict.fromkeys(problems)),
        )
        diag.done("历战·收尾还原", "本次任务没换过人，队伍无需还原")
        _back_to_rewards_after_restore(context)
        return True

    frame = _save_frame(context, "lastwar_restore_end")
    hint = _manual_restore_hint(cells, names)
    actual = "；".join(dict.fromkeys(problems)) or "多次重试仍未还原"
    log.error("[历战] 收尾还原失败：%s", actual)
    diag.fail(
        "历战·收尾还原",
        actual=actual,
        expect="队伍还原到换人前：%s" % hint,
        frame=frame,
    )
    _record(False, "收尾还原失败：%s" % actual)

    return False



def _snapshot_problems(context, snapshot, cleared):
    """复核还原结果：撤过的格子必须重新有队员 + 上阵数/战力回到快照值。

    没有逐格名字（P-239 已放弃读名链），所以这里只能保证「格子非空 + 人数 + 战力」；
    拖回的人身份由撤人时的名单 diff 保证。
    """

    problems = []
    states = board_states(_screencap(context), context=context)

    for cell, name in cleared:
        if cell >= len(states) or states[cell] != "occupied":
            problems.append("格%d 待补 %s（当前空）" % (cell_label(cell), name))

    expected_count = snapshot.get("count")
    total = read_team_count(context, _screencap(context))

    if total is None:
        log.warning("[历战] 还原后上阵数读不出，跳过人数核对")
    elif expected_count is not None and total != expected_count:
        problems.append(
            "上阵 %d/%d（应为 %d/%d）" % (total, TEAM_CAP, expected_count, TEAM_CAP)
        )

    expected_power = snapshot.get("team_power")

    if expected_power is not None:
        power = read_team_power(context, _screencap(context))

        if power is None:
            log.warning("[历战] 还原后战力读不出，跳过战力核对")
        elif power != expected_power:
            problems.append("战力 %d≠%d" % (power, expected_power))

    return problems


def _restore_to_snapshot(context, snapshot, cleared, placed=None, report_fail=True):
    """按撤人逆序把 {cell: name} 拖回原格，再复核上阵数与战力。

    P-239：先撤掉本轮已经放进去的新卡（placed），否则原格被新卡占着，
    旧卡拖不回去、上阵数也对不上。再按撤人逆序补回旧卡。
    只收拾残局，绝不把任务判成功；复核不过就落诊断帧 + diag.fail 并写清待补清单。
    report_fail=False 时只 log.warning、不落帧不 diag（P-243 交给更具体的
    「认不出被撤的人」诊断，避免同一失败重复报两次）。
    """

    placed = list(placed or [])

    if not cleared:
        log.info("[历战] 本次没有撤下任何人，不需要还原")
        return []

    # P-238：收尾必须以「真实读到的队伍」为基线，不能拿记录推断。先实名读一次：
    # 名字集合已经等于快照 ⇒ 不需要动队伍（真机 14:25 那次「未生效」其实已换人，
    # 按记录收尾会把队伍越改越乱）。
    roster = read_roster(context)
    wanted = [_normalize_name(n) for n in (snapshot.get("team_names") or []) if n]

    if roster and wanted and {_normalize_name(n) for n in roster} == set(wanted):
        log.info(
            "[历战] 队伍页实名已与快照一致（%s），本次无需还原",
            "、".join(roster),
        )
        return []

    if _SWAP.get("page_lost"):
        log.warning("[历战] 收尾时读不到队伍实名，按记录尽力还原（结果可能不完整）")

    # 先清掉本轮新放进去的卡，把原格腾出来；清不掉只告警，交给后面复核报待补。
    for cell, name in reversed(placed):

        state = read_cell_state(_screencap(context), cell, context=context)

        if state != "occupied":
            continue

        log.info("[历战] 还原：先撤掉本轮新放入格 %d 的「%s」", cell_label(cell), name)
        # 基线必须是「撤掉那些旧卡之后」的活队伍：快照里还留着本轮已撤的 2 人，
        # 直接拿来比会 diff=3（真机 2026-11-29 14:16 就这么误判「认不出被撤的是谁」）。
        dropped = {_normalize_name(n) for _c, n in cleared if n}
        expected_before = [
            n for n in (snapshot.get("team_names") or []) if n and _normalize_name(n) not in dropped
        ]
        expected_before.extend([p for _c, p in placed if p])
        ok_clear, current = _clear_cell(context, cell, expected_before)

        if not ok_clear:
            log.warning(
                "[历战] 还原时没能撤掉本轮新放入格 %d 的卡（认人失败），继续尝试补回旧卡",
                cell_label(cell),
            )
        elif current != name:
            log.warning(
                "[历战] 还原时格 %d 撤下的是「%s」，与记录的新卡「%s」不一致（继续）",
                cell_label(cell),
                current,
                name,
            )

    restored = []

    # P-252：补回旧卡前必须把候选筛选复位成「全部」。真机 2026-11-30 15:05 收尾时
    # 筛选还钉在「山脉」，被撤的「波塞冬」属于虫洞，列表里根本扫不到，于是拖 1 次就放弃、
    # 队伍少一人（战力 37328≠51035）。
    if not _reset_faction_filter(context):
        log.warning("[历战] 还原前没能把候选筛选复位成「全部」，被撤的卡可能不在列表里")

    for cell, name in sorted(cleared, reverse=True):

        state = read_cell_state(_screencap(context), cell, context=context)

        if state == "occupied":
            log.warning(
                "[历战] 还原时格 %d 已被占用，跳过拖回「%s」（无法在没有读名链的前提下核对身份）",
                cell_label(cell),
                name,
            )
            continue

        placed_ok = False

        for attempt in range(RESTORE_MAX_TRIES):

            if _place_candidate(context, name, cell, set()):
                placed_ok = True
                break

            log.warning(
                "[历战] 还原第 %d/%d 次尝试未能把「%s」拖回格 %d（稍后统一复核）",
                attempt + 1,
                RESTORE_MAX_TRIES,
                name,
                cell_label(cell),
            )

            # P-252：前一次拖拽可能把筛选带走了（定位时会按阵营缩小范围），
            # 下一次尝试前先复位回「全部」，否则后面的旧卡永远扫不到。
            if attempt + 1 < RESTORE_MAX_TRIES:
                _reset_faction_filter(context)

        if placed_ok:
            restored.append((cell, name))
        else:
            log.warning(
                "[历战] 还原失败：格 %d 没能拖回「%s」（稍后统一复核）",
                cell_label(cell),
                name,
            )

    problems = _snapshot_problems(context, snapshot, cleared)
    total = read_team_count(context, _screencap(context))
    count_text = "?" if total is None else str(total)

    if problems:
        text = "%s（上阵 %s/%d）" % ("；".join(problems), count_text, TEAM_CAP)
        log.warning("[历战] 未能自动还原，请手动补回：%s", text)
        if report_fail:
            _save_frame(context, "lastwar_restore")
            diag.fail(
                "[历战] 队伍未能还原到换人前",
                actual="未能自动还原，请手动补回：%s" % (text,),
                expect="按撤人记录逆序拖回原格，且上阵数/战力回到快照值",
            )

        return problems

    if restored:
        names = "、".join(
            "格%d %s" % (cell_label(cell), name) for cell, name in sorted(restored)
        )
        log.info(
            "[历战] 已还原撤销的 %d 人：%s（上阵回到 %s/%d）",
            len(restored),
            names,
            count_text,
            TEAM_CAP,
        )
    else:
        log.info(
            "[历战] 队伍已回到快照状态（上阵 %s/%d），本次无需再拖回",
            count_text,
            TEAM_CAP,
        )

    return []


def _ensure_card_fully_visible(context, name, slot=None):
    """候选卡必须完整可见再拖（首行卡顶被裁时从裁切区起拖是静默无效的）。

    真机踩过：乌琳 80 的候选卡名框到 y≈272 时才拖得动；被裁就往下滚一屏，
    再按名字重新定位（滚动后 slot 会变，绝不复用旧值）。返回最终 slot 或 None。
    """

    for _attempt in range(LIST_SCROLL_TRIES + 1):

        if slot is None:
            slot = _locate_slot(context, _screencap(context), name)

        if slot is None:
            return None

        row = slot // SLOT_COLS
        top = LIST_TOP[row] if 0 <= row < len(LIST_TOP) else None

        if top is None or top >= CARD_TOP_MIN:
            return slot

        log.warning(
            "[历战] 候选「%s」在第 %d 行、卡顶 y=%d 被列表裁切，先滚动到完整可见再拖",
            name,
            row + 1,
            top,
        )
        _swipe(
            context,
            LIST_SCROLL_FROM[0],
            LIST_SCROLL_FROM[1],
            LIST_SCROLL_TO[0],
            LIST_SCROLL_TO[1],
        )
        time.sleep(LIST_SCROLL_SETTLE)
        slot = None

    return None


def _abort_apply(context, snapshot, changed, cleared, placed=None):
    """换人中途失败的统一收尾：改动过队伍就还原，认不出被撤的人就请用户手动补回。

    P-243：_clear_cell 可能「格已撤空但认不出是谁」而返回 False，此时 changed 仍是
    False；只看 changed 会误写「换人还没改动队伍，不需要还原」。所以以 _SWAP["dirty"]
    为准（格确认撤空那一刻置 True）。
    """

    dirty = bool(changed or _SWAP.get("dirty"))

    if not dirty:
        log.info("[历战] 换人还没改动队伍，不需要还原")
        return False

    log.warning(
        "[历战] 换人中途失败，队伍已被改动，开始收尾（快照上阵 %s/5，已撤 %d 人，已放 %d 人）",
        snapshot.get("count"),
        len(cleared),
        len(placed or []),
    )

    if _SWAP.get("page_lost"):

        pending = "、".join(
            "格%d %s" % (cell_label(cell), name) for cell, name in cleared
        ) or "无"
        detail = (
            "已撤掉格 %s 的队员但认不出是谁；读队伍名单后也回不到编队页，"
            "本阵营无法自动还原。请手动把第1战队补回 5/5（已知待补：%s）"
            % (cell_label(_SWAP.get("unknown_cell") or 0), pending)
        )
        log.error("[历战] %s", detail)
        _save_frame(context, "lastwar_restore")
        diag.fail(
            "[历战] 队伍已被改动，但当前回不到编队页",
            actual=detail,
            expect="撤人后能回编队页并按快照还原；回不去时绝不盲点格子",
        )
        return False

    unknown_cell = _SWAP.get("unknown_cell")

    if unknown_cell is not None:

        if cleared:
            # 先尽力把已经认出名字的人放回去；失败细节交给下面的「认不出」诊断，
            # 不再重复落帧/重复报「队伍未能还原」。
            _restore_to_snapshot(
                context, snapshot, cleared, placed, report_fail=False
            )

        detail = (
            "已撤掉格 %s 的队员但认不出是谁，本阵营无法自动还原，请手动把第1战队补回 "
            "5/5（或把『允许换人的九宫格格子』改成当前有队员的格子）"
            % (cell_label(unknown_cell),)
        )
        log.error("[历战] %s", detail)
        _save_frame(context, "lastwar_restore")
        diag.fail(
            "[历战] 队伍已被改动但认不出被撤的人",
            actual=detail,
            expect="撤人后能认出被撤的人并自动还原；认不出时明确请用户手动补回",
        )
        return False

    if changed or cleared:
        _restore_to_snapshot(context, snapshot, cleared, placed)
        return False

    detail = "队伍已被改动，但既没有撤下记录也没有可还原的格子，请手动检查第1战队是否 5/5"
    log.error("[历战] %s", detail)
    _save_frame(context, "lastwar_restore")
    diag.fail(
        "[历战] 队伍已被改动但无法还原",
        actual=detail,
        expect="每次改动队伍都记下可还原的格子与名字",
    )
    return False


def _apply_plan(context, plan, faction=None):
    """按计划逐个「先撤空目标格，再拖入候选」；任何一步失败返回 False。

    P-237h：中途失败要先把已撤下的人拖回原格（_abort_apply），否则队伍会从 5/5
    掉到 4/5，后面每个阵营都会被「勾选格没有队员」的前置判据挡掉。
    """

    # P-243：每轮换人重置脏标记；失败收尾靠它区分「没动过队伍」与「撤了但认不出」。
    _reset_swap_state()

    #: P-250：本轮的阵营上下文（闭集对齐 + 身份核对都按它收口）。
    _SWAP["faction"] = faction

    chosen = list(plan.get("chosen") or [])
    names = [item.get("name") for item in chosen]

    if len(names) != len(set(names)):

        log.error("[历战] 计划里同一角色出现多次：%s", names)
        diag.fail(
            "[历战] 换人计划非法",
            actual="重复角色：%s" % (names,),
            expect="每个角色只拖一次",
        )

        return False

    #: P-239：换人前先拍快照（上阵数 + 战力 + 候选名单）。读不全一律 fail-closed：
    #: 没有快照就没法复核还原，宁可这次不动队伍。
    snapshot = _read_board_snapshot(context)

    if snapshot is None:
        return False

    _write_state(context, snapshot)

    placed = set()
    #: 还能再上阵几个人（TEAM_CAP - 上阵数）；None = 读不到上阵计数，本轮不做容量判断。
    free_slots = None

    image = _screencap(context)
    total = read_team_count(context, image)

    if total is None:
        log.warning(
            "[历战] 上阵计数读不到（roi=%s），本轮不做容量判断，"
            "只按格位读数与拖入后的占用校验兜底",
            TEAM_COUNT_ROI,
        )
    else:
        free_slots = TEAM_CAP - total
        log.info("[历战] 上阵 %d/%d，最多还能再上 %d 人", total, TEAM_CAP, free_slots)

    # P-237g：换人前先看「勾选格现在有没有队员」。真机 5/5 又勾了空格时，P-237f 的
    # 容量守卫要等逐格循环走到空格才触发——那之前可能已经先撤掉一个人；而且报错只说
    # 「上阵已满」，用户不知道该改勾选。所以读首帧时就判：勾选格必须是**当前有队员**的
    # 格子，否则零拖拽、零点击，直接把「当前有队员的格子」写进面板。
    states = board_states(image, context=context)

    chosen_states = [
        (item.get("cell"), _state_at(states, item.get("cell"))) for item in chosen
    ]
    unknown_cells = [index for index, state in enumerate(states) if state == "unknown"]

    for cell, state in chosen_states:
        if state == "unknown" and cell not in unknown_cells:
            unknown_cells.append(cell)

    if unknown_cells:

        log.error(
            "[历战] 换人前棋盘读数不可用：unknown 格=%s，未拖拽",
            [_cell_text(cell) for cell in unknown_cells],
        )
        diag.fail(
            "[历战] 棋盘读数不可用",
            actual="换人前九格里有 %d 格读不出状态（%s）；画面可能有模态弹窗或动画"
            % (len(unknown_cells), "、".join(_cell_text(cell) for cell in unknown_cells)),
            expect="编队页稳定（没有弹窗/动画）后重跑；读不出状态的格子一律不当空处理",
        )

        return False

    occupied_all = [index for index, state in enumerate(states) if state == "occupied"]
    chosen_occupied = [cell for cell, state in chosen_states if state == "occupied"]
    chosen_empty = [cell for cell, state in chosen_states if state != "occupied"]

    log.info(
        "[历战] 换人前棋盘：勾选格 %s 里有 %d 格有队员；当前有队员的格子 %s",
        [_cell_text(cell) for cell, _state in chosen_states],
        len(chosen_occupied),
        [_cell_text(cell) for cell in occupied_all],
    )

    # P-267（真机 2026-11-30 20:50）：空格不等于「没地方站」。格子空着就是空地，
    # 直接拖一张新卡进去即可，不需要先撤人；唯一的硬约束是队里不能超过 5 人。
    # 所以可用格 = 有队员的格 + 能占位数的空地（上阵 5/5 时空地一个都用不了）。
    # 选格按「有队员优先」排序，多勾的格子裁到 need，别让一块空地挡掉整轮换队。
    need = int(plan.get("need") or len(chosen))
    want = min(len(chosen), need)

    usable = [item for item in chosen if _state_at(states, item.get("cell")) == "occupied"]
    empty_place = [
        item for item in chosen if _state_at(states, item.get("cell")) == "empty"
    ]

    if free_slots is None:

        # 上阵计数读不到就证明不了空位，空地一律不当合法落点（fail-closed，别赌）。
        room = 0
        room_text = "上阵计数读不到，空地不当作合法落点"

    else:

        room = min(len(empty_place), max(0, free_slots))
        room_text = "上阵 %d/%d，还能用 %d 个空地" % (total, TEAM_CAP, free_slots)

    can_place = usable + empty_place[:room]

    # P-270（真机 2026-11-30 22:58）：勾选格里混进一格空地时，不能把整轮换队废掉。
    # 那一轮盘面 5/5、勾选格 格2/格6（格6 空），need=2 → can_place 只有 1 格 →
    # 守卫 abort「勾选格里只有 1 格有队员」，三个阵营全换不了人。用户勾的是
    # 「我想换两个」，具体落到哪两格是执行细节：空着没法用的那一格，改用当前
    # 有队员、又还没被选中的格子顶上（人选与顺序都不变，只换落点）。
    # 只在「勾选格里至少有一格确实有队员」时补位：全空说明实例配置指错了格子，
    # 那时替用户改落点等于擅自撤掉他没勾的卡（P-237g 的原始投诉），仍按原样 abort。
    if len(can_place) < want and usable:

        kept_ids = {id(item) for item in can_place}
        leftovers = [item for item in chosen if id(item) not in kept_ids]
        spare_cells = [
            cell for cell in occupied_all if cell not in {item.get("cell") for item in can_place}
        ]
        fills = []

        for item in leftovers:

            if not spare_cells or len(can_place) + len(fills) >= want:
                break

            cell = spare_cells.pop(0)
            moved = dict(item)
            moved["cell"] = cell
            moved["picked_from_cell"] = item.get("cell")
            fills.append(moved)

        if fills:

            log.info(
                "[历战] 选格补位：%s 没有队员，改用 %s（按当前有队员的格子顺序取，人选不变）",
                [_cell_text(item.get("picked_from_cell")) for item in fills],
                [_cell_text(item.get("cell")) for item in fills],
            )

            can_place = can_place + fills

    log.info(
        "[历战] 选格：可换 %d 格（有队员 %d + 可用空地 %d），需要 %d 人；%s",
        len(can_place),
        len(usable),
        room,
        want,
        room_text,
    )

    if len(can_place) < want:

        log.warning(
            "[历战] 勾选格占用：[%s]；当前有队员的格子：[%s]",
            "、".join(
                "%s %s"
                % (
                    _cell_text(cell),
                    {"empty": "空", "occupied": "有队员"}.get(state, "读不出"),
                )
                for cell, state in chosen_states
            ),
            "、".join(_cell_text(cell) for cell in occupied_all),
        )
        diag.fail(
            "[历战] 勾选的换人格子没有队员",
            actual="勾选格 %s 里只有 %d 格有队员（上阵 %s/%d），勾选格 %s 是空的，"
            "换 %d 个人没地方站"
            % (
                "、".join(_cell_text(cell) for cell, _state in chosen_states),
                len(chosen_occupied),
                "?" if total is None else total,
                TEAM_CAP,
                "、".join(_cell_text(cell) for cell in chosen_empty),
                len(chosen_states),
            ),
            expect="把『允许换人的九宫格格子』改成两个当前有队员的格子（当前有队员：%s）"
            % ("、".join(_cell_text(cell) for cell in occupied_all) or "无",),
        )

        return False

    if len(can_place) > want:

        log.info(
            "[历战] 勾选格 %s 里多出 %d 格，按 need=%d 只用前 %d 格",
            [_cell_text(item.get("cell")) for item in can_place],
            len(can_place) - want,
            want,
            want,
        )

    chosen = can_place[:want]

    #: P-237h：是否真的改动过队伍（成功撤/放一次）。没改过就不做还原，避免白读屏白点击。
    changed = False
    #: P-239：撤人时用候选名单 diff 记下的 {cell: name}，还原按它逆序拖回。
    cleared = []
    #: 本轮已经成功放进格子的新卡 {cell: name}；还原前必须先撤掉，否则旧卡没位置。
    placed_cells = []
    #: P-245：随换人推进的「当前队伍名单」（开局 = 快照队伍名单），兜底认人拿它做基线。
    live_team_names = [name for name in (snapshot.get("team_names") or []) if name]

    for item in chosen:

        cell = item["cell"]
        image = _screencap(context)

        state = read_cell_state(image, cell, context=context)

        # P-237e：弹窗/模糊帧会把读数打成 unknown，先重试读数再决定要不要撤人，
        # 绝不能把「unknown」当成「空」直接走去拖候选（那会叠一张卡进占用格）。
        for _retry in range(2):

            if state != "unknown":
                break

            time.sleep(CLEAR_CELL_SETTLE)
            state = read_cell_state(_screencap(context), cell, context=context)

        if state == "unknown":

            log.error("[历战] 格 %d 连续读不出状态（可能有弹窗）", cell_label(cell))
            diag.fail(
                "[历战] 棋盘读数不可用",
                actual="格 %d 重试 3 次仍是 unknown（画面可能有模态弹窗）"
                % (cell_label(cell),),
                expect="能判定目标格是空还是占用后再撤人/拖入",
            )

            return _abort_apply(context, snapshot, changed, cleared, placed_cells)

        if state != "empty":

            ok_clear, raw_name = _clear_cell(context, cell, live_team_names)

            if not ok_clear:
                return _abort_apply(context, snapshot, changed, cleared, placed_cells)

            cleared.append((cell, raw_name))
            changed = True
            _append_swap({"op": "clear", "cell": cell, "name": raw_name})

            # P-245：「兜底认人」的基线必须是**当前队伍名单**，不能一直用开局快照：
            # 第一次换人后波塞冬已经不在队里，第二次撤人再拿快照比就会同时出现
            # 「缺 2 人 + 多 1 人」（真机 05:08 就是这么误判的）。
            if raw_name in live_team_names:
                live_team_names.remove(raw_name)

            if free_slots is not None:
                free_slots += 1

        # P-237f 容量守卫：上阵已满时往空格里拖第 6 人，游戏只会弹 toast 拒收且格子不变，
        # 事后只能看到「读不到占用」。所以拖之前就拦住，写清是「没位子」而不是「没生效」。
        if free_slots is not None and free_slots <= 0:

            total = TEAM_CAP - free_slots
            log.error(
                "[历战] 上阵已满（%d/%d），格 %d 是空格，塞不进第 %d 人，未拖拽",
                total,
                TEAM_CAP,
                cell_label(cell),
                total + 1,
            )
            diag.fail(
                "[历战] 上阵已满，换人无处落位",
                actual="上阵已满（%d/%d），勾选格 %d 是空格，塞不进第 %d 人"
                % (total, TEAM_CAP, cell_label(cell), total + 1),
                expect="换人前该格应有队员，或上阵不足 %d 人" % (TEAM_CAP,),
            )

            return _abort_apply(context, snapshot, changed, cleared, placed_cells)

        # P-249（用户 2026-11-29 23:54 拍板「先拖下，再筛选拉人」）：撤人要进出队伍页，
        # 筛选状态随之丢失——真机第 3 轮 23:42 的失败帧里右上角已从「筛选中」变回「筛选」，
        # 目标卡沉到列表下方，_locate_slot_from_top 扫两屏也读不到。所以不指望 pin：
        # 每次**拖入前**重新筛一次阵营并复核，筛不上就不拖。
        if faction and not _ensure_faction_filter(context, faction):

            diag.fail(
                "[历战] 撤人后重筛阵营失败",
                actual="点「筛选」%s 后没看到筛选面板、或筛选未生效，目标卡可能不在当前列表里"
                % (faction,),
                expect="拖入前筛选已生效（右上角显示「筛选中」）",
            )

            return _abort_apply(context, snapshot, changed, cleared, placed_cells)

        if not faction:
            log.warning("[历战] 没带阵营信息，拖入前无法重筛，只能靠当前列表")

        placed_name = item.get("name")

        if not _place_candidate(context, placed_name, cell, placed):
            return _abort_apply(context, snapshot, changed, cleared, placed_cells)

        placed_cells.append((cell, placed_name))
        changed = True
        _append_swap({"op": "place", "cell": cell, "name": placed_name})

        if placed_name and placed_name not in live_team_names:
            live_team_names.append(placed_name)

        if free_slots is not None:
            free_slots -= 1

    return True


def _team_page_ready(context):
    """当场读一帧，判断是否已在队伍页（读屏异常按未到处理）。"""

    try:
        return bool(_team_page_visible(context, _screencap(context)))
    except Exception as exc:  # noqa: BLE001

        log.warning("[历战] 读队伍页失败：%r", exc)
        return False


def _leave_formation(context):
    """退出回队伍页：先走 jdc_team_back 节点，没回到队伍页就自己点左上返回重试。

    返回 True 只在**真的回到队伍页**（OCR「开始行动」命中）时；读屏/OCR 失败按未回到处理。

    P-256：真机 2026-11-30 18:15 走这条节点时框架报
    「Action is null [node_name=历战试炼_编队_退出回队伍页] [param.name=jdc_team_back]」
    （该动作由主程序注册，跑单任务的验证器没注册），节点直接 Failed 但不抛异常，
    于是「节点不可用就点返回」的兜底从未触发，整段换队被判失败。现在不再信节点结果，
    一律以「当帧能否看到队伍页」为准，看不到就自己点返回，最多重试 LEAVE_TRIES 次。
    """

    try:
        context.run_task(TEAM_EXIT_ENTRY)
        log.info("[历战] 已调用退出节点 %s", TEAM_EXIT_ENTRY)
    except Exception as exc:

        log.warning("[历战] 退出节点调用失败，改为直接点左上返回：%r", exc)

    time.sleep(0.8)

    for attempt in range(1, LEAVE_TRIES + 1):

        if _team_page_ready(context):

            if attempt > 1:

                log.info("[历战] 手动点返回后回到队伍页（第 %d 次重试）", attempt - 1)

            return True

        log.warning(
            "[历战] 退出编队页后没看到队伍页锚点「开始行动」（roi=%s，第 %d/%d 次），点左上返回重试",
            TEAM_PAGE_ROI,
            attempt,
            LEAVE_TRIES,
        )

        try:
            _click(context, 79, 31)
        except Exception as exc:  # noqa: BLE001

            log.warning("[历战] 点返回失败（页面停留，交上层恢复）：%r", exc)

        time.sleep(1.2)

    return False


def handle_request(context, argv) -> bool:
    """Custom action 实体：读待办 → 锚点校验 → 筛阵营 → 选人 → 换人 → 退出。"""

    if _param(argv).get("probe_identify"):

        return _probe_identify(context)

    request = _resolve_request(argv)

    if request is None:
        _skip("没有待办：request_team 未登记且节点参数没给 faction/cells")
        return True

    faction = str(request.get("faction") or "").strip()
    cells = request.get("cells") or []
    need = request.get("need") or 2

    if faction not in FACTIONS:

        _skip(
            "阵营「%s」不在历战 6 阵营（%s）内，拒绝执行" % (faction, "/".join(FACTIONS)),
            faction=faction,
        )

        return True

    clean_cells, cell_error = _validate_cells(list(cells))

    if cell_error:

        _skip("勾选格非法：%s" % (cell_error,), faction=faction)
        return True

    if len(clean_cells) < int(need):

        _skip(
            "勾选格不足：勾了 %d 格，需要 %d 格" % (len(clean_cells), int(need)),
            faction=faction,
        )

        return True

    try:
        image = _screencap(context)
    except Exception as exc:

        _skip("读屏失败：%s" % (repr(exc),), faction=faction)
        return True

    ok, image, why = _enter_formation(context, image)

    if not ok:

        _skip(why, faction=faction)
        return False

    diag.stage(
        "历战·编队换人",
        "锚点命中；阵营=%s 勾选格=%s need=%d"
        % (faction, [cell_label(cell) for cell in clean_cells], int(need)),
        result="enter",
    )

    if not _apply_faction_filter(context, faction):

        _skip(
            "阵营筛选失败：点「筛选」后没看到筛选面板，或「%s」chip 不可用" % (faction,),
            faction=faction,
        )

        return True

    try:
        image = _screencap(context)
    except Exception as exc:

        _skip("筛选后读屏失败：%s" % (repr(exc),), faction=faction)
        return True

    names, badges = _read_candidates(context, image)
    # P-238：按当前筛选阵营再收一道，防止模糊/OCR 把别的阵营的卡算成成员。
    faction_hit = _faction_hits(names, faction=faction)

    log.info(
        "[历战] 候选：读到 %d 个名字 %d 个角标；阵营命中 %d",
        len(names),
        len(badges),
        len(faction_hit),
    )

    plan = pick_candidates(
        CHARACTERS,
        badges,
        faction_hit,
        need=int(need),
        cells=clean_cells,
        faction=faction,
    )

    if not plan["ok"]:

        _skip(plan["reason"], faction=faction, stats=plan["stats"])
        return True

    # P-240：这里**不写** ok=True。换人还没执行，写早了 last_result() 会说谎——
    # 上层 team_request 在 run_task 返回后读它，会把「动作失败但异常被吞」当成换队就绪。
    entry = {
        "ok": True,
        "reason": plan["reason"],
        "faction": faction,
        "cells": clean_cells,
        "chosen": plan["chosen"],
        "stats": plan["stats"],
    }

    log.info("[历战] 换人计划：%s", plan["reason"])
    diag.stage("历战·编队换人", plan["reason"], result="plan")

    if not _apply_plan(context, plan, faction=faction):

        reason = (
            "换人执行失败，队伍已被改动（详见 diag.fail 帧）"
            if _SWAP.get("dirty")
            else "换人执行失败（详见 diag.fail 帧）"
        )
        _record(False, reason, faction=faction)
        return False

    if not _leave_formation(context):

        reason = (
            "换完人退出编队页后没回到队伍页（认不到「开始行动」roi=%s）："
            "队伍未确认就绪，不硬开战" % (TEAM_PAGE_ROI,)
        )
        _record(False, reason, faction=faction)
        diag.fail("历战·编队换人", actual=reason, expect="退出编队页后回到队伍页（开始行动可读）")
        log.warning("[历战] %s", reason)
        return False

    # P-240：只有换人 + 退出到队伍页都成了，才把 ok=True 写进 last_result()。
    _record(
        True,
        plan["reason"],
        faction=faction,
        cells=clean_cells,
        chosen=plan["chosen"],
        stats=plan["stats"],
    )
    diag.done("历战·编队换人", entry["reason"])

    return True


class LastwarTeamAction(CustomAction):
    """历战试炼·编队换人（注册名 lastwar_team）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:

        # P-240 机制性防线：MaaFW 的 ctypes 回调会**吞掉异常并当成 ret=true**。
        # 实测（2026-11-29 03:59）一个 NameError 让动作被判 Succeeded，上层随后
        # 读了旧的 ok=True，把「换队没做」当成就绪、再空转 20s 才报失败。
        # 这里一律兜住：异常 ⇒ 留痕 + 判失败，绝不让异常冒充成功。
        try:

            return handle_request(context, argv)

        except Exception as exc:  # noqa: BLE001 - 兜底，必须是宽异常

            detail = "%s: %s" % (type(exc).__name__, exc)

            try:

                log.exception("[历战] 编队换人异常：%s", detail)

            except Exception:  # noqa: BLE001

                pass

            try:

                diag.fail(
                    "历战·编队换人",
                    actual="动作抛异常（%s）" % detail,
                    expect="换人流程正常跑完，不抛异常",
                )

            except Exception:  # noqa: BLE001

                pass

            try:

                _record(False, "编队换人异常：%s" % detail)

            except Exception:  # noqa: BLE001

                pass

            return False


class LastwarRestoreAction(CustomAction):
    """历战试炼·收尾还原（注册名 lastwar_team_restore）。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:

        # P-240 同理：MaaFW 的 ctypes 回调会吞异常并当成 ret=true，异常必须变 False。
        try:

            result = restore_after_run(context)

            log.info("[历战] 收尾还原动作返回 %s", result)

            return result

        except Exception as exc:  # noqa: BLE001 - 兜底，必须是宽异常

            detail = "%s: %s" % (type(exc).__name__, exc)

            try:

                log.exception("[历战] 收尾还原异常：%s", detail)

            except Exception:  # noqa: BLE001

                pass

            try:

                diag.fail(
                    "历战·收尾还原",
                    actual="动作抛异常（%s）" % detail,
                    expect="收尾还原正常跑完，不抛异常",
                )

            except Exception:  # noqa: BLE001

                pass

            try:

                _record(False, "收尾还原异常：%s" % detail)

            except Exception:  # noqa: BLE001

                pass

            return False