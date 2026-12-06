from __future__ import annotations

import json
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
# 红测入口：把 MCC_TASK_OPTIONS_INTERFACE 指向改前备份的 interface.json 可复现失败
INTERFACE_PATH = Path(os.environ.get("MCC_TASK_OPTIONS_INTERFACE") or (ROOT / "assets/interface.json"))


def load(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def load_interface():
    return json.loads(INTERFACE_PATH.read_text(encoding="utf-8"))


def test_reward_mail_merged():
    """P-165 收口：邮箱并入「领取奖励」，不再有独立「邮件附件领取」任务与开关。

    2026-11-24 用户指出「邮箱的功能重复还是没解决」：当时只是把「是否领取邮箱内容」
    默认关掉，两个任务仍并存。现在邮件段复用 邮件附件领取.json 的 mail_claim 健壮链路，
    领完回「领奖_邮件完转每日」继续每日任务段。
    """
    interface = load_interface()
    reward = load("assets/resource/pipeline/base/领取奖励.json")
    mail = load("assets/resource/pipeline/base/邮件附件领取.json")

    names = [item["name"] for item in interface["task"]]
    entries = [item["entry"] for item in interface["task"]]
    assert "领取奖励" in names
    assert "领取奖励(邮箱+每日+通行证)" not in names
    assert "邮件附件领取" not in names
    assert "邮件附件领取" not in entries
    assert "是否领取邮箱内容" not in interface["option"]

    task = next(item for item in interface["task"] if item["entry"] == "领奖_记忆门禁")
    assert task["option"] == ["本次强制执行"]
    assert "邮件" in task["doc"] and "每日" in task["doc"]

    # 旧邮件段与跳过开关彻底消失，不再有第二套实现
    for node in (
        "领取奖励_跳过邮箱",
        "领奖_进邮件",
        "邮件_阶段",
        "邮件_领循环",
        "邮件_一键领取",
        "邮件_结束",
    ):
        assert node not in reward, node
    assert "领取奖励_跳过邮箱" not in reward["领取奖励"]["next"]

    # 主界面锚点之后直接进 mail_claim 链路
    assert reward["领奖_锚点检查"]["next"] == ["邮件领取_门禁"]

    # 邮件链路收尾回到领奖链路，幂等跳过也不吞掉后续每日段
    assert mail["邮件_资源后"]["next"] == ["领奖_邮件完转每日"]
    assert mail["邮件领取_跳过"]["next"] == ["领奖_邮件完转每日"]
    assert mail["邮件领取_失败提示"]["action"]["param"]["custom_action"] == "task_fail"
    assert "邮件附件领取" not in mail


def test_close_emulator_switch_for_both_resources():
    interface = load_interface()
    base = load("assets/resource/pipeline/base/关闭游戏.json")
    bilibili = load("assets/resource/bilibili/pipeline/shutdown.json")
    task = next(item for item in interface["task"] if item["entry"] == "关闭游戏")
    option = interface["option"]["关闭模拟器"]
    expected_next = ["关闭游戏_并关闭模拟器", "关闭游戏_仅关闭游戏"]

    assert "关闭模拟器" in task["option"]
    assert option["type"] == "switch" and option["default_case"] == "Yes"
    # base 版把停游拆成独立的「关闭游戏_停止」节点，再交棒给两个收尾分支；
    # bilibili 版没有中间节点，直接分流。
    assert base["关闭游戏"]["next"] == ["关闭游戏_停止"]
    assert base["关闭游戏_停止"]["action"] == "StopApp"
    assert base["关闭游戏_停止"]["next"] == ["关闭游戏_并关闭模拟器"]
    assert base["关闭游戏_停止"]["on_error"] == ["关闭游戏_仅关闭游戏"]
    assert bilibili["关闭游戏"]["next"] == expected_next
    assert base["关闭游戏_并关闭模拟器"]["custom_action"] == "shutdown_mumu"
    yes, no = option["cases"]
    assert yes["pipeline_override"]["关闭游戏_并关闭模拟器"]["enabled"] is True
    assert yes["pipeline_override"]["关闭游戏_仅关闭游戏"]["enabled"] is False
    assert no["pipeline_override"]["关闭游戏_并关闭模拟器"]["enabled"] is False
    assert no["pipeline_override"]["关闭游戏_仅关闭游戏"]["enabled"] is True


def test_order_friend_merged_task():
    """订单相关统一到「订单」任务：加好友 → 交付 → 拉黑；基建只留收资源/换班。"""
    interface = load_interface()
    add = load("assets/resource/pipeline/base/添加订单好友.json")
    order = load("assets/resource/pipeline/base/订单.json")
    names = [item["name"] for item in interface["task"]]

    assert "订单" in names and "订单好友" not in names
    assert "添加订单好友" not in names and "拉黑订单好友" not in names

    task = next(item for item in interface["task"] if item["name"] == "订单")
    assert task["entry"] == "订单_任务"
    assert "订单好友_好友ID" in task["option"]
    assert "基建_订单群好友ID" not in interface["option"]

    option = interface["option"]["订单好友_好友ID"]
    assert option["type"] == "input"
    assert option["inputs"][0]["name"] == "好友ID"
    assert option["inputs"][0]["default"] == ""

    gate = order["订单_前置_添加订单群好友"]
    assert gate["action"]["param"]["custom_action"] == "订单_检查好友配置"
    assert gate["next"] == ["订单好友添加流程"]
    # 加好友结束进入交付段，不再直接拉黑
    assert add["加好友完毕"]["next"] == ["订单_加好友后衔接"]
    assert order["订单_加好友后衔接"]["next"] == ["订单_交付入口"]
    # 拉黑放在订单收尾
    assert order["订单_后置_拉黑订单群好友"]["action"]["param"]["custom_action"] == "订单好友_拉黑检查"
    assert order["订单_后置_拉黑订单群好友"]["next"] == ["拉黑好友流程"]

    base = next(item for item in interface["task"] if item["name"] == "基建")
    assert not base.get("option")


def test_reward_claims_weekly_on_same_page():
    """「领取奖励」在日常领完后顺手领同一页的周常奖励（不新增任务项）。"""
    reward = load("assets/resource/pipeline/base/领取奖励.json")
    interface = load_interface()

    # 不新增任务：interface 里没有以本段命名的新入口
    assert all(not item["entry"].startswith("常规任务奖励") for item in interface["task"])

    # 页签复位在使用点：进页面后先显式切日常，避免上一轮停在周常导致日常点错页
    assert reward["领奖_进每日任务"]["next"] == ["每日任务_日常页签"]
    daily_tab = reward["每日任务_日常页签"]
    assert daily_tab["expected"] == ["日常"]
    assert daily_tab["roi"] == [20, 80, 240, 240]
    assert daily_tab["next"] == ["每日任务_阶段"]

    assert reward["每日任务_结束"]["next"] == ["常规任务奖励_页面判据"]

    # 入口自足：页面判据失败 → 自导航回任务页 → 点任务（带回首页兜底）
    gate = reward["常规任务奖励_页面判据"]
    assert gate["recognition"] == "OCR" and gate["expected"] == ["常规任务"]
    assert gate["roi"] == [20, 150, 180, 300]
    assert gate["on_error"] == ["常规任务奖励_回任务页"]
    assert reward["常规任务奖励_回任务页"]["next"] == [
        "常规任务奖励_点任务",
        "[JumpBack]子任务_进入首页",
    ]
    assert reward["常规任务奖励_点任务"]["expected"] == ["任务"]
    assert reward["常规任务奖励_点任务"]["next"] == ["常规任务奖励_页面判据"]

    # 只补周常：日常已由 每日任务_一键领取 覆盖，剧情任务整段已删除
    assert reward["常规任务奖励_周常页签"]["expected"] == ["周常"]
    assert reward["常规任务奖励_周常页签"]["roi"] == [20, 300, 160, 40]
    assert reward["常规任务奖励_周常确认"]["roi"] == [650, 185, 560, 110]
    assert "常规任务奖励_剧情页签" not in reward
    assert "常规任务奖励_剧情一键领取" not in reward

    # 领取判据：点完必须由通用遮罩命中「获得物品」；按钮判据复用每日任务那份
    node = reward["常规任务奖励_周常一键领取"]
    assert node["next"][0] == "[JumpBack]通用-遮罩处理"
    assert node["max_hit"] == 2
    # P-201：领取后不再自环（自环在灰态要空转 10s 并留一个 Failed），改走「周常领循环」，
    # 循环里第二项是「结束」，无可领立即掉头。周常确认也补「结束」兜底，覆盖一次都没领到的情况。
    assert node["next"] == ["[JumpBack]通用-遮罩处理", "常规任务奖励_周常领循环"]
    assert reward["常规任务奖励_周常领循环"]["next"] == [
        "常规任务奖励_周常一键领取",
        "常规任务奖励_结束",
    ]
    assert reward["常规任务奖励_周常确认"]["next"] == [
        "常规任务奖励_周常一键领取",
        "常规任务奖励_结束",
    ]
    btn = node["recognition"]["param"]["all_of"][0]["recognition"]["param"]
    assert btn["template"] == ["一键领取.png"]
    assert btn["roi"] == [1000, 60, 260, 90]

    # 无奖可领 → 跳过并正常收尾，仍回到原通行证链路
    assert node["on_error"] == ["常规任务奖励_结束"]
    assert reward["常规任务奖励_周常页签"]["on_error"] == ["常规任务奖励_结束"]
    assert reward["常规任务奖励_周常确认"]["on_error"] == ["常规任务奖励_结束"]
    assert reward["常规任务奖励_结束"]["next"] == ["领奖_每日完转通行证"]


def test_chip_path_option_wiring():
    """P-178：「获取途径」通过 path 扁平键下发，三个 case 分别写 全部/芯片嵌合/其他途径。"""
    interface = load_interface()
    craft = load("assets/resource/pipeline/base/芯片制造.json")

    task = next(item for item in interface["task"] if item["name"] == "芯片制造")
    assert "芯片制造_获取途径" in task["option"]
    # 顺序固定：品质/类型/佩戴/获取途径/主技能
    assert task["option"] == [
        "芯片制造_芯片品质",
        "芯片制造_芯片类型",
        "芯片制造_佩戴类型",
        "芯片制造_获取途径",
        "芯片制造_主技能",
    ]

    option = interface["option"]["芯片制造_获取途径"]
    assert option["type"] == "select"
    assert option["default_case"] == "全部"
    assert [case["name"] for case in option["cases"]] == ["全部", "芯片嵌合", "其他途径"]
    for case in option["cases"]:
        override = case["pipeline_override"]["芯片_筛选选片"]
        param = override["action"]["param"]["custom_action_param"]
        # 只用扁平 path 键，避免覆盖 targets/levels/chip_type/wear 等既有键
        assert param == {"path": case["name"]}

    # 默认「全部」= 不点，节点参数里不该预先带 path（重置态就是全部）
    node = craft["芯片_筛选选片"]["action"]["param"]["custom_action_param"]
    assert "path" not in node
    assert node["chip_type"] == "全部" and node["wear"] == "全部"


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print(f"TASK_OPTION_FLOWS_OK ({len(tests)} tests)")
