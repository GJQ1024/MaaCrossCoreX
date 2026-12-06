# -*- coding: utf-8 -*-
"""选卡契约：只读第 3 张 + 回填下连点头格（P-161，用户 m09198）。

用户口径（2026-11-24 排序更正 + 2026-11-25 m09198「排序是可靠的，你只要按我说的做」）：
芯片列表按「先比主技能、再比四技能之和」升序，第 3 张主技能最高；_verdict 档 1 只卡主技能，
所以第 3 张通过 ⇒ 前两张必然通过。于是只读第 3 张，过阈值就连点头格三下。

本文件用一台假设备（numpy 画出来的栅格 + 左移回填模型）固化四条契约：
- 扫描阶段一张详情都不长按（_scan 只数卡）；
- 选卡阶段只长按第 3 张一次，命中的是列表第 3 张那张；
- 投料三张 = 列表前 3 张（回填后头格即下一张，所以三次点击都落在第一格）；
- 第 3 张不命中 / 读不出 / 可见不足 3 张 ⇒ 一张都不点（fail-closed，不多读也不猜）。
老实现（MCC_CHIP_SYNTH_AGENT_DIR 指向 P-184 之前的备份）必然变红。
"""

from pathlib import Path
from types import SimpleNamespace
import contextlib
import os
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(os.environ.get("MCC_CHIP_SYNTH_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

import chip_synth  # noqa: E402

W, H = 1280, 720


def _detail(main, subs=(1, 1, 1)):
    return {
        "main_skill": {"name": "连击", "level": main},
        "sub_skills": [
            {"name": name, "level": level}
            for name, level in zip(("攻击", "命中", "暴伤"), subs)
        ],
    }


def _cell_of(point):
    """栅格坐标 → (row, col)；不在格心上就返回 None（长按落点有 -4/-5 偏移）。"""
    x, y = point
    for row, cy in enumerate(chip_synth.GRID_ROWS):
        for col, cx in enumerate(chip_synth.GRID_COLS):
            if abs(x - cx) <= 12 and abs(y - cy) <= 12:
                return row, col
    return None


class _ReflowGrid:
    """假设备：order 是列表顺序（已按游戏排序），投进材料槽的卡从可见序列里消失、后面整体前移。"""

    def __init__(self, order, slots=0, detail_readable=True):
        self.order = list(order)
        self.removed = set()
        self.slots = slots
        self.clicks = []
        self.opened = None
        self.open_count = 0
        self.detail_readable = detail_readable

    def visible(self):
        return [card for card in self.order if card["tag"] not in self.removed]

    def cell(self, index):
        vis = self.visible()
        return vis[index] if index < len(vis) else None

    def click(self, x, y):
        found = _cell_of((x, y))
        if found is None:
            self.clicks.append({"point": (x, y), "card": None, "off_grid": True})
            return
        index = found[0] * len(chip_synth.GRID_COLS) + found[1]
        card = self.cell(index)
        if card is None or self.slots >= 3:
            self.clicks.append({"point": (x, y), "index": index, "card": None})
            return
        self.slots += 1
        self.removed.add(card["tag"])
        self.clicks.append({"point": (x, y), "index": index, "card": card})

    def image(self):
        image = np.full((H, W, 3), 30, dtype=np.uint8)
        for index in range(len(chip_synth.GRID_COLS) * len(chip_synth.GRID_ROWS)):
            if self.cell(index) is None:
                continue
            row, col = divmod(index, len(chip_synth.GRID_COLS))
            cx, cy = chip_synth.GRID_COLS[col], chip_synth.GRID_ROWS[row]
            image[cy - 48:cy + 48, cx - 48:cx + 48] = 150
        for slot in range(self.slots):
            x, y = chip_synth.SLOT_MINUS[slot]
            image[y - 12:y + 12, x - 22:x + 22] = 220
        return image


class _Controller:
    def __init__(self, grid):
        self.grid = grid
        self._pending = None

    @property
    def clicks(self):
        return self.grid.clicks

    def post_click(self, x, y):
        self._pending = (x, y)
        return self

    def post_touch_down(self, x, y):
        self._pending = ("down", x, y)
        return self

    def post_touch_up(self):
        self._pending = ("up",)
        return self

    def wait(self):
        pending, self._pending = self._pending, None
        if pending and pending[0] not in ("down", "up"):
            self.grid.click(*pending)
        return self


class _Session:
    def __init__(self, directory, threshold=(2, 1, 1, 1)):
        self.dir = directory
        self.report = {"notes": []}
        self.shots = []
        self.options = {
            "skills": ["连击"],
            "threshold": list(threshold),
            "threshold_raw": "/".join(str(v) for v in threshold),
        }

    def shot(self, _context, name):
        self.shots.append(name)
        return name

    def flush(self):
        pass


@contextlib.contextmanager
def _fake_device(grid, threshold=(2, 1, 1, 1)):
    """把 chip_synth 的界面原子操作换成假设备；yield (context, session, entry, action, controller)。"""
    saved = {}
    names = ("_shot", "_open_detail", "_close_detail", "_detail_open")
    for name in names:
        saved[name] = getattr(chip_synth, name)
    saved_sleep = chip_synth.time

    def fake_shot(_context):
        return grid.image()

    def fake_open(_context, point, evidence=None):
        found = _cell_of(point)
        if found is None:
            return False
        index = found[0] * len(chip_synth.GRID_COLS) + found[1]
        card = grid.cell(index)
        if card is None:
            return False
        grid.opened = card
        grid.open_count += 1
        if evidence is not None:
            evidence["open_image"] = grid.image()
        return True

    def fake_close(_context):
        grid.opened = None
        return True

    def fake_visible(_context, _image=None, trace=None):
        return grid.opened is not None

    chip_synth._shot = fake_shot
    chip_synth._open_detail = fake_open
    chip_synth._close_detail = fake_close
    chip_synth._detail_open = fake_visible
    chip_synth.time = SimpleNamespace(sleep=lambda *_a, **_k: None,
                                      monotonic=lambda: 0.0,
                                      strftime=lambda *_a, **_k: "20261125_000000")
    controller = _Controller(grid)
    context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
    try:
        with tempfile.TemporaryDirectory() as tmp:
            session = _Session(tmp, threshold)
            entry = {"skill": "连击", "scanned": 0, "unknown": 0, "locked_skipped": 0,
                     "notes": [], "cards": []}
            action = chip_synth.ChipSynthAction()
            action._read_detail = lambda _context, evidence=None: (
                grid.opened if grid.detail_readable else None)
            yield context, session, entry, action, controller
    finally:
        for name, func in saved.items():
            setattr(chip_synth, name, func)
        chip_synth.time = saved_sleep


def _order(mains):
    """按给定主技能序列造列表；tag 用于按身份断言。"""
    order = []
    for index, main in enumerate(mains):
        card = _detail(main)
        card["tag"] = index
        order.append(card)
    return order


def _fed(controller):
    return [item.get("card").get("tag") for item in controller.clicks if item.get("card")]


def test_scan_does_not_read_any_detail():
    """扫描阶段一张详情都不长按：只数卡。"""
    grid = _ReflowGrid(_order([1] * 6))
    with _fake_device(grid) as (context, session, entry, action, _controller):
        candidates = action._scan(context, session, "连击", entry)
    assert len(candidates) == 6, [card["col"] for card in candidates]
    assert grid.open_count == 0, "扫描不该长按任何一张，实际 %d 次" % grid.open_count
    assert entry["scanned"] == 6, entry["scanned"]


def test_reads_only_third_card_and_feeds_first_three():
    """只长按第 3 张一次；投进去的三张就是列表前 3 张，三次点击都落在第一格。"""
    grid = _ReflowGrid(_order([1, 1, 1, 2, 2, 3]))
    with _fake_device(grid) as (context, session, entry, action, controller):
        candidates = action._scan(context, session, "连击", entry)
        picked = action._select_three(context, session, candidates, entry)
    assert grid.open_count == 1, "只许长按第 3 张一次，实际 %d 次" % grid.open_count
    assert entry["third_card"]["row"] == 1 and entry["third_card"]["col"] == 3, entry["third_card"]
    assert [item.get("index") for item in controller.clicks] == [0, 0, 0], (
        "回填后每次都点第一格：%r" % [item.get("index") for item in controller.clicks])
    assert _fed(controller) == [0, 1, 2], "投进材料槽的卡不对：%r" % _fed(controller)
    assert len(picked) == 3, picked
    assert [item["detail_text"] for item in picked[:2]] == [chip_synth.READ_THIRD_TEXT] * 2
    assert picked[2]["detail"] is not None and picked[2]["levels"] == [1, 1, 1, 1], picked[2]
    assert [item["levels"] for item in picked[:2]] == [None, None], "没读过的卡不许编造等级"


def test_third_card_rejected_feeds_nothing():
    """第 3 张（主技能最高）不满足阈值 ⇒ 一张都不点。"""
    grid = _ReflowGrid(_order([1, 1, 3, 3, 3, 3]))
    with _fake_device(grid) as (context, session, entry, action, controller):
        candidates = action._scan(context, session, "连击", entry)
        picked = action._select_three(context, session, candidates, entry)
    assert picked == [], picked
    assert _fed(controller) == [], _fed(controller)
    assert entry["select_reason"] == "third_card_rejected", entry.get("select_reason")
    assert entry["third_card"]["hit"] is False, entry["third_card"]


def test_third_card_unreadable_feeds_nothing():
    """第 3 张详情读不出 ⇒ 不投料、也不改去读别的卡。"""
    grid = _ReflowGrid(_order([1, 1, 1, 1, 1, 1]), detail_readable=False)
    with _fake_device(grid) as (context, session, entry, action, controller):
        candidates = action._scan(context, session, "连击", entry)
        picked = action._select_three(context, session, candidates, entry)
    assert picked == [], picked
    assert _fed(controller) == [], _fed(controller)
    assert grid.open_count == 1, grid.open_count
    assert entry["select_reason"] == "third_card_unreadable", entry.get("select_reason")
    assert entry["unknown"] == 1, entry["unknown"]


def test_fewer_than_three_visible_feeds_nothing():
    """可见不足 3 张 ⇒ 连详情都不读。"""
    grid = _ReflowGrid(_order([1, 1]))
    with _fake_device(grid) as (context, session, entry, action, controller):
        candidates = action._scan(context, session, "连击", entry)
        picked = action._select_three(context, session, candidates, entry)
    assert picked == [], picked
    assert _fed(controller) == []
    assert grid.open_count == 0, grid.open_count


def test_locked_head_is_skipped_without_reusing_coordinates():
    """头格卡住时跳过它，但每次点前都重新判格，绝不拿旧坐标去点别的卡。"""
    grid = _ReflowGrid(_order([1] * 8))
    original_click = grid.click

    def click_with_locked_head(x, y):
        found = _cell_of((x, y))
        index = found[0] * len(chip_synth.GRID_COLS) + found[1] if found else -1
        if index == 0:
            grid.clicks.append({"point": (x, y), "index": index, "card": None})
            return
        original_click(x, y)

    grid.click = click_with_locked_head
    with _fake_device(grid) as (context, session, entry, action, controller):
        candidates = action._scan(context, session, "连击", entry)
        picked = action._select_three(context, session, candidates, entry)
    assert len(picked) == 3, picked
    assert _fed(controller) == [1, 2, 3], "锁定卡跳过之后仍只能按顺序投：%r" % _fed(controller)
    assert entry["locked_skipped"] == 3, entry.get("locked_skipped")


if __name__ == "__main__":
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            func()
            print("ok", name)
    print("CHIP_REFLOW_OK")
