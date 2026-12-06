# -*- coding: utf-8 -*-
"""筛选复用契约（P-196，用户 m09448）。

用户口径：游戏会保存筛选状态，只有要换芯片主技能时才需要重新筛选。于是：
- 上次应用的「主技能 + 品质」与本次一致，且筛选按钮写着「筛选中」⇒ 不重开面板；
- 换主技能 / 换品质 / 按钮上不是「筛选中」/ 强制复核 ⇒ 重设一次并记盘；
- 每轮合成后只重扫，不再重开面板（旧实现在这里每轮都筛一次）；
- 复用的筛选下凑不满 3 张 ⇒ 先重设一次再数，避免筛选停在别的主技能上误报缺货；
- 第 3 张读到的主技能与目标不符 ⇒ 本轮不投料、重设筛选后只重试一次。

老实现（MCC_CHIP_SYNTH_AGENT_DIR 指向改动前的备份）会在「每轮不再重筛」与
「复用筛选」两处变红。
"""

from pathlib import Path
from types import SimpleNamespace
import contextlib
import json
import os
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = Path(os.environ.get("MCC_CHIP_SYNTH_AGENT_DIR") or (ROOT / "agent"))
sys.path.insert(0, str(AGENT_DIR))

import chip_synth  # noqa: E402

W, H = 1280, 720


def _detail(main_name, main_level=1, subs=(1, 1, 1)):
    return {
        "main_skill": {"name": main_name, "level": main_level},
        "sub_skills": [
            {"name": name, "level": level}
            for name, level in zip(("攻击", "命中", "暴伤"), subs)
        ],
    }


def _cell_of(point):
    x, y = point
    for row, cy in enumerate(chip_synth.GRID_ROWS):
        for col, cx in enumerate(chip_synth.GRID_COLS):
            if abs(x - cx) <= 12 and abs(y - cy) <= 12:
                return row, col
    return None


class _Grid:
    """假设备：一屏最多两行三列的卡；点击只对栅格生效，材料槽单独计数。"""

    def __init__(self, cards, slots=0):
        self.cards = list(cards)
        self.slots = slots
        self.clicks = []

    def visible(self):
        return [card for card in self.cards if not card.get("fed")]

    def cell(self, index):
        visible = self.visible()
        return visible[index] if index < len(visible) else None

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
        card["fed"] = True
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
    def __init__(self, directory, skills=("连击",), qualities=("R5",), threshold=(3, 3, 3, 3)):
        self.dir = Path(directory)
        self.report = {"notes": [], "produced": [], "currency_before": None}
        self.shots = []
        self.dry_run = False
        self.max_rounds = 1
        self.options = {
            "skills": list(skills),
            "qualities": list(qualities),
            "threshold": list(threshold),
            "threshold_raw": "/".join(str(v) for v in threshold),
        }

    def shot(self, _context, name):
        self.shots.append(name)
        return name

    def flush(self):
        pass


def _cards(names):
    return [{"detail": _detail(name), "tag": index} for index, name in enumerate(names)]


@contextlib.contextmanager
def _device(grid, session, filter_texts=("筛选中",), apply_hook=None):
    """把界面原子操作换成假设备；yield (context, session, action, state)。"""
    state = {"apply": 0, "scan": 0}
    saved = {name: getattr(chip_synth, name)
             for name in ("_shot", "_open_detail", "_close_detail", "_detail_open", "_ocr")}
    saved_sleep = chip_synth.time
    saved_running = chip_synth.ensure_running

    def fake_shot(_context):
        return grid.image()

    def fake_ocr(_context, _image, roi):
        if list(roi) == list(chip_synth.FILTER_ROI):
            return [(text, (400, 90, 60, 40)) for text in filter_texts]
        return []

    def fake_open(_context, point, evidence=None):
        found = _cell_of(point)
        if found is None:
            return False
        index = found[0] * len(chip_synth.GRID_COLS) + found[1]
        card = grid.cell(index)
        if card is None:
            return False
        grid.opened = card.get("detail", card)
        return True

    chip_synth._shot = fake_shot
    chip_synth._ocr = fake_ocr
    chip_synth._open_detail = fake_open
    chip_synth._close_detail = lambda _context: True
    chip_synth._detail_open = lambda _context, _image=None, trace=None: False
    chip_synth.time = SimpleNamespace(sleep=lambda *_a, **_k: None,
                                      monotonic=lambda: 0.0,
                                      strftime=lambda *_a, **_k: "20261125_000000")
    chip_synth.ensure_running = lambda _context: None

    controller = _Controller(grid)
    context = SimpleNamespace(tasker=SimpleNamespace(controller=controller))
    action = chip_synth.ChipSynthAction()
    action._read_detail = lambda _context, evidence=None: getattr(grid, "opened", None)
    counter = {"apply": 0, "scan": 0}

    def counting_apply(_context, _session, _skill):
        counter["apply"] += 1
        if apply_hook is not None:
            apply_hook(grid, counter["apply"])
        return True

    action._apply_filter = counting_apply
    action._clear_slots = lambda *_a, **_k: True

    real_scan = action._scan

    def counting_scan(*args, **kwargs):
        counter["scan"] += 1
        return real_scan(*args, **kwargs)

    action._scan = counting_scan
    try:
        yield context, session, action, counter
    finally:
        for name, func in saved.items():
            setattr(chip_synth, name, func)
        chip_synth.time = saved_sleep
        chip_synth.ensure_running = saved_running


@contextlib.contextmanager
def _state_dir():
    saved = os.environ.get("CHIP_SYNTH_FILTER_DIR")
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["CHIP_SYNTH_FILTER_DIR"] = tmp
        try:
            yield Path(tmp)
        finally:
            if saved is None:
                os.environ.pop("CHIP_SYNTH_FILTER_DIR", None)
            else:
                os.environ["CHIP_SYNTH_FILTER_DIR"] = saved


def _entry(skill="连击"):
    return {"skill": skill, "scanned": 0, "unknown": 0, "locked_skipped": 0,
            "notes": [], "cards": [], "status": "pending", "rounds": 0,
            "consumed_chips": 0, "consumed_currency": 0, "outputs": [], "states": []}


# ---------------------------------------------------------------- 状态文件

def test_state_roundtrip_and_matching():
    with _state_dir() as tmp:
        chip_synth.save_filter_state("连击", ["R5"])
        assert (tmp / "chip_synth_filter_default.json").exists(), list(tmp.iterdir())
        state = chip_synth.load_filter_state()
        assert state["skill"] == "连击", state
        assert state["qualities"] == ["R5"], state
        assert chip_synth.filter_state_matches(state, "连击", ["R5"]) is True
        assert chip_synth.filter_state_matches(state, "神力", ["R5"]) is False
        assert chip_synth.filter_state_matches(state, "连击", ["R4"]) is False
        (tmp / "chip_synth_filter_default.json").write_text("{坏掉的", encoding="utf-8")
        assert chip_synth.load_filter_state() == {}, "损坏的状态文件必须当作没有"


# ---------------------------------------------------------------- 要不要重筛

def test_reuses_saved_filter_for_same_skill():
    with _state_dir():
        chip_synth.save_filter_state("连击", ["R5"])
        grid = _Grid(_cards(["连击"] * 6))
        with _device(grid, _Session(tempfile.mkdtemp())) as (context, session, action, counter):
            ok, reused = action._ensure_filter(context, session, "连击", _entry())
    assert (ok, reused) == (True, True), (ok, reused)
    assert counter["apply"] == 0, "同主技能同品质不该重开筛选面板"


def test_reapplies_when_skill_changes():
    with _state_dir():
        chip_synth.save_filter_state("连击", ["R5"])
        grid = _Grid(_cards(["神力"] * 6))
        entry = _entry("神力")
        with _device(grid, _Session(tempfile.mkdtemp())) as (context, session, action, counter):
            ok, reused = action._ensure_filter(context, session, "神力", entry)
        assert (ok, reused) == (True, False), (ok, reused)
        assert counter["apply"] == 1, "换主技能必须重设筛选"
        assert chip_synth.load_filter_state()["skill"] == "神力", chip_synth.load_filter_state()


def test_reapplies_when_quality_changes():
    with _state_dir():
        chip_synth.save_filter_state("连击", ["R5"])
        grid = _Grid(_cards(["连击"] * 6))
        with _device(grid, _Session(tempfile.mkdtemp(), qualities=("R4",))) as (
                context, session, action, counter):
            ok, reused = action._ensure_filter(context, session, "连击", _entry())
        assert (ok, reused) == (True, False), (ok, reused)
        assert counter["apply"] == 1, "品质变了必须重设筛选"


def test_reapplies_when_game_filter_is_off():
    with _state_dir():
        chip_synth.save_filter_state("连击", ["R5"])
        grid = _Grid(_cards(["连击"] * 6))
        with _device(grid, _Session(tempfile.mkdtemp()), filter_texts=("筛选",)) as (
                context, session, action, counter):
            ok, reused = action._ensure_filter(context, session, "连击", _entry())
        assert (ok, reused) == (True, False), (ok, reused)
        assert counter["apply"] == 1, "按钮上不是「筛选中」就要重设一次"


def test_force_reapplies_even_when_matching():
    with _state_dir():
        chip_synth.save_filter_state("连击", ["R5"])
        grid = _Grid(_cards(["连击"] * 6))
        with _device(grid, _Session(tempfile.mkdtemp())) as (context, session, action, counter):
            ok, reused = action._ensure_filter(context, session, "连击", _entry(), force=True)
    assert (ok, reused) == (True, False), (ok, reused)
    assert counter["apply"] == 1, "force=True 必须真的重设一次"


# ---------------------------------------------------------------- 主技能核对

def test_third_card_with_wrong_skill_feeds_nothing():
    grid = _Grid(_cards(["神力"] * 6))
    with _device(grid, _Session(tempfile.mkdtemp())) as (context, session, action, _counter):
        entry = _entry()
        candidates = action._scan(context, session, "连击", entry)
        picked = action._select_three(context, session, candidates, entry)
    assert picked == [], picked
    assert entry["select_reason"] == "filter_mismatch", entry.get("select_reason")
    assert entry["filter_mismatch"]["seen"] == "神力", entry["filter_mismatch"]
    assert [c for c in grid.clicks if c.get("card")] == [], "筛选不符时一张都不许投"


def test_mismatch_refilters_once_then_feeds():
    grid = _Grid(_cards(["神力"] * 6))
    entry = _entry()

    def switch_to_wanted(grid, _count):
        for card in grid.cards:
            card["detail"] = _detail("连击")
            card.pop("fed", None)
        grid.slots = 0
        grid.clicks = []

    with _state_dir():
        with _device(grid, _Session(tempfile.mkdtemp()), apply_hook=switch_to_wanted) as (
                context, session, action, counter):
            candidates = action._scan(context, session, "连击", entry)
            picked, candidates = action._select_three_checked(
                context, session, "连击", entry, candidates)
    assert len(picked) == 3, picked
    assert counter["apply"] == 1, "只许重设一次筛选"
    assert entry["filter_mismatch"]["retried"] is True, entry["filter_mismatch"]
    assert len([c for c in grid.clicks if c.get("card")]) == 3, grid.clicks


# ---------------------------------------------------------------- 每轮不重筛

def _fake_synth(_context, _session, _entry, _currency, _picked):
    return {"state": "synth_committed", "cost": chip_synth.COST_PER_SYNTH,
            "delta": -chip_synth.COST_PER_SYNTH, "slots_empty": True}


def _run_process_skill(session, grid, action, skill="连击"):
    action._currency = lambda _context: 999999
    action._synth_once = _fake_synth
    action._clear_slots = lambda *_a, **_k: True
    context = SimpleNamespace(tasker=SimpleNamespace(controller=_Controller(grid)))
    entry = _entry(skill)
    action._process_skill(context, session, skill, entry)
    return entry


def test_second_run_does_not_reopen_filter_panel():
    with _state_dir():
        chip_synth.save_filter_state("连击", ["R5"])
        session = _Session(tempfile.mkdtemp())
        grid = _Grid(_cards(["连击"] * 6))
        with _device(grid, session) as (context, _session, action, counter):
            entry = _run_process_skill(session, grid, action)
        assert counter["apply"] == 0, "筛选已保存且目标没变，第二次运行不该再开面板"
        assert entry.get("filter_reused") is True, entry.get("filter_reused")


def test_followup_round_does_not_reapply_filter():
    with _state_dir():
        session = _Session(tempfile.mkdtemp())
        grid = _Grid(_cards(["连击"] * 6))
        with _device(grid, session) as (context, _session, action, counter):
            entry = _run_process_skill(session, grid, action)
    assert counter["apply"] == 1, "首次要设筛选，但每轮合成后不该再设：%d" % counter["apply"]
    assert counter["scan"] == 2, "初次扫描 + 合完重扫 = 2 次，实际 %d" % counter["scan"]
    assert entry["rounds"] == 1, entry


def test_reused_filter_with_short_stock_reverifies_once():
    with _state_dir():
        chip_synth.save_filter_state("连击", ["R5"])
        session = _Session(tempfile.mkdtemp())
        grid = _Grid(_cards(["连击"] * 2))
        with _device(grid, session) as (context, _session, action, counter):
            entry = _run_process_skill(session, grid, action)
        assert counter["apply"] == 1, "凑不满 3 张时先重设一次确认，不该直接报缺货"
        assert entry.get("filter_reverified") is True, entry.get("filter_reverified")
        assert entry["status"] == "stock_short", entry["status"]


if __name__ == "__main__":
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            func()
            print("ok", name)
    print("CHIP_FILTER_REUSE_OK")
