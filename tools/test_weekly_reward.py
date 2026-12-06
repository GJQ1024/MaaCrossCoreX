"""周本死链「删除锁」（P-227，2026-11-26）。

背景：任务「周本」（entry `周本_记忆门禁`）的 BOSS 挑战链自 2026-11 起失联（台账 P-151）。
先前只做「隐藏」——`assets/interface.json` 的任务「周本」带 `"resource": ["隐藏"]`（提交 3ce0025），
壳里 `IsTaskSupportedByResource` 恒 false，节点与选项其实都还在。
2026-11-26 决定**物理删除**（P-227）：把死链从仓库里真删掉，而不是继续留在资源里。

本测试锁定「删干净 + 没误伤」：
- `周本.json` 整文件（52 节点）与其四副本全部消失；
- `interface.json` 无任务「周本」、无 option「周本关卡选择」、`本次强制执行` 不再覆盖 `周本_记忆门禁`；
- `界面导航.json` 无周本选择页相关三节点，但活动探索选择页三节点仍在；
- `nav_graph.json` / `page_graph.json` 无周本页面，且无悬空节点/边；
- 全仓 pipeline 再无 `周本_*` / `活动探索_*` 节点名；
- 未误伤：`碎星虚影领奖`（entry `碎星虚影_记忆门禁`）保留，全仓 pipeline 引用仍可解析。

刻意保留（不在本次范围，理由见各测试注释）：option `周本_挑战次数`、`agent/weekly_run_counter.py`。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PIPELINE_DIR = ROOT / "assets" / "resource" / "pipeline"
BASE = PIPELINE_DIR / "base"

# 删除前：assets 里这份 + install / dist/A / dist/B 三副本
WEEKLY_PATHS = [
    ROOT / "assets" / "resource" / "pipeline" / "base" / "周本.json",
    ROOT / "install" / "resource" / "pipeline" / "base" / "周本.json",
    ROOT / "dist" / "A" / "resource" / "pipeline" / "base" / "周本.json",
    ROOT / "dist" / "B" / "resource" / "pipeline" / "base" / "周本.json",
]

REMOVED_NAV_NODES = [
    "导航到_周本选择页",
    "导航边_活动探索到周本选择",
    "导航识别_周本选择页",
]
KEPT_NAV_NODES = [
    "导航到_活动探索选择页",
    "导航识别_活动探索选择页",
    "导航边_出击到活动探索",
]
REMOVED_NAV_PAGES = ["weekly_boss", "weekly_stage", "weekly_reward"]
MEMORY_GATE_OVERRIDES = [
    "领奖_记忆门禁",
    "碎星虚影_记忆门禁",
    "末日战线_记忆门禁",
    "阀限禁区_记忆门禁",
]


def _load(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def test_weekly_pipeline_file_removed_everywhere():
    """周本.json 整文件删除，四副本同步删除（52/52 节点均为死链，无跨任务入边）。"""
    alive = [p for p in WEEKLY_PATHS if p.exists()]
    assert not alive, "周本.json 仍存在：" + "; ".join(str(p) for p in alive)


def test_interface_task_option_and_override_removed():
    """任务「周本」、option「周本关卡选择」、override 键「周本_记忆门禁」全部删除。"""
    interface = _load(ROOT / "assets" / "interface.json")
    names = [t["name"] for t in interface["task"]]
    assert "周本" not in names, "任务「周本」未删"
    assert "周本关卡选择" not in interface["option"], "option「周本关卡选择」未删"

    override = interface["option"]["本次强制执行"]["cases"][0]["pipeline_override"]
    assert "周本_记忆门禁" not in override, "本次强制执行仍覆盖已删节点 周本_记忆门禁"
    for kept in MEMORY_GATE_OVERRIDES:
        assert kept in override, f"误删其它任务的记忆门禁覆盖：{kept}"

    # 未误伤：碎星虚影领奖是另一个任务，必须还在
    starshadow = next((t for t in interface["task"] if t["name"] == "碎星虚影领奖"), None)
    assert starshadow is not None, "误删任务「碎星虚影领奖」"
    assert starshadow["entry"] == "碎星虚影_记忆门禁"


def test_weekly_option_count_removed_after_p187():
    """option「周本_挑战次数」已在 P-187 清理中移除，且不再有任何任务引用。"""
    interface = _load(ROOT / "assets" / "interface.json")
    assert "周本_挑战次数" not in interface["option"], "option「周本_挑战次数」应已在 P-187 中删除"
    users = [t["name"] for t in interface["task"] if "周本_挑战次数" in (t.get("option") or [])]
    assert users == [], f"「周本_挑战次数」不应再有任务引用，实际：{users}"


def test_navigation_weekly_nodes_removed_activity_kept():
    """界面导航.json：周本选择页三节点删除，活动探索选择页三节点保留。"""
    nav = _load(BASE / "界面导航.json")
    for name in REMOVED_NAV_NODES:
        assert name not in nav, f"导航节点未删：{name}"
    for name in KEPT_NAV_NODES:
        assert name in nav, f"误删仍在用的导航节点：{name}"
    leaked = [k for k in nav if "周本" in k]
    assert not leaked, "界面导航.json 仍残留周本节点：" + ", ".join(leaked)


def test_nav_graph_weekly_pages_removed_and_no_dangling():
    """nav_graph.json：三个周本页删除，活动探索选择页改归「活动」组，且无悬空边。"""
    graph = _load(ROOT / "assets" / "navigation" / "nav_graph.json")
    for page in REMOVED_NAV_PAGES:
        assert page not in graph["nodes"], f"nav_graph 仍有周本页节点：{page}"
    assert "weekly_select" in graph["nodes"], "误删仍在用的 weekly_select（活动探索选择页）"
    assert graph["nodes"]["weekly_select"]["group"] == "活动", graph["nodes"]["weekly_select"]["group"]

    dangling = [
        e.get("id")
        for e in graph["edges"]
        if e.get("from") not in graph["nodes"] or e.get("to") not in graph["nodes"]
    ]
    assert not dangling, "nav_graph 悬空边：" + ", ".join(map(str, dangling))

    bad_entry = []
    for key, node in graph["nodes"].items():
        frm = (node.get("entry") or {}).get("from")
        if frm and frm not in graph["nodes"] and frm not in ("any", "*", ""):
            bad_entry.append(f"{key}<-{frm}")
    assert not bad_entry, "nav_graph entry.from 指向不存在的节点：" + ", ".join(bad_entry)


def test_page_graph_weekly_selection_removed():
    """page_graph.json：weekly_selection 页与边删除，两处 task_refs 不再列 周本.json。"""
    pages = _load(ROOT / "assets" / "navigation" / "page_graph.json")
    assert "weekly_selection" not in pages["pipeline_entries"], "pipeline_entries 仍登记 weekly_selection"
    assert "weekly_selection" not in pages["pages"], "pages 仍登记 weekly_selection"
    weekly_edges = [
        e for e in pages["edges"]
        if e.get("from") == "weekly_selection" or e.get("to") == "weekly_selection"
    ]
    assert not weekly_edges, "page_graph 仍有 weekly_selection 边：" + json.dumps(weekly_edges, ensure_ascii=False)
    assert "周本" not in json.dumps([pages["pages"], pages["pipeline_entries"]], ensure_ascii=False)
    assert "周本.json" not in json.dumps(pages, ensure_ascii=False)


def test_no_weekly_or_activity_explore_nodes_left():
    """全仓 pipeline 不再有任何 周本_* / 活动探索_* 节点名；碎星虚影链路不受影响。"""
    leftovers = []
    for path in PIPELINE_DIR.rglob("*.json"):
        data = _load(path)
        if not isinstance(data, dict):
            continue
        for key in data:
            if key.startswith("周本") or key.startswith("活动探索_"):
                leftovers.append(f"{path.relative_to(ROOT).as_posix()}::{key}")
    assert not leftovers, "仍有周本/活动探索节点：" + "; ".join(leftovers[:10])

    starshadow = _load(BASE / "碎星虚影.json")
    assert "碎星虚影_记忆门禁" in starshadow, "误伤 碎星虚影.json：记忆门禁节点不见了"


def test_weekly_counter_agent_retained_on_purpose():
    """agent/weekly_run_counter.py 暂留：删 周本.json 后已无调用方，但属 agent 注册面，留给 P-187 一起清。"""
    agent = ROOT / "agent" / "weekly_run_counter.py"
    assert agent.exists(), "agent/weekly_run_counter.py 被误删"
    main = (ROOT / "agent" / "main.py").read_text(encoding="utf-8-sig")
    assert 'custom_action("weekly_run_count")' in main, "main.py 不再注册 weekly_run_count（与保留决定不符）"
    assert 'custom_recognition("weekly_run_reached")' in main, "main.py 不再注册 weekly_run_reached（与保留决定不符）"


def test_all_pipeline_references_resolve():
    """全仓管道里所有 next/on_error 目标都必须能解析到已定义节点（防删链留悬空）。"""
    names = set()
    files = []
    for path in PIPELINE_DIR.rglob("*.json"):
        try:
            data = _load(path)
        except Exception:
            continue
        files.append(data)
        names.update(k for k, v in data.items() if isinstance(v, dict) and not k.startswith("$__mpe_config"))

    missing = []
    for data in files:
        for key, node in data.items():
            if not isinstance(node, dict):
                continue
            for field in ("next", "on_error"):
                value = node.get(field)
                if not isinstance(value, list):
                    value = [value] if value else []
                for target in value:
                    if not isinstance(target, str):
                        continue
                    target = re.sub(r"^\[(JumpBack|Anchor)\]", "", target)
                    if target and target not in names:
                        missing.append(f"{key}.{field} -> {target}")
    assert not missing, "悬空引用：" + "; ".join(sorted(set(missing))[:10])


def test():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for case in tests:
        case()
    print(f"WEEKLY_DELETE_OK ({len(tests)} tests)")


if __name__ == "__main__":
    test()
