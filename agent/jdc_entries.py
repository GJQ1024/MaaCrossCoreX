import json
import logging
import time

from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition

import jdc_select_character as jdc
import diag


log = logging.getLogger("laa.jdc_entries")


def _param(
    argv
):

    try:

        if argv.custom_action_param:

            return json.loads(
                argv.custom_action_param
            )

    except Exception as e:

        # §24 规则 3 补充：原实现静默吞掉非法 custom_action_param，用户配错的
        # 入场次数会被悄悄忽略（下游一律按默认值）。补日志 + 面板各一行，不改逻辑。
        log.warning(
            "[角斗场] 入场参数解析失败，按默认值处理：%s",
            repr(e)
        )
        diag.notify(
            "角斗场 入场参数解析失败，本次按默认值处理（详情见 agent 日志）：%s" % (repr(e),),
            level="warn"
        )

    return {}


class JdcEntryConfig(CustomAction):
    """记录本次任务的入场次数配置（进入次数 / 清空免费次数）。"""

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        try:

            param = _param(
                argv
            )

            count = param.get(
                "count",
                0
            )

            until_empty = str(
                param.get(
                    "until_empty",
                    "false"
                )
            ).strip().lower() in (
                "true",
                "1",
                "yes",
                "on"
            )

            jdc.set_entry_config(
                count,
                until_empty
            )

            # P-230：前置页守卫。管道下一个节点是「首页_出击」；界面若停在
            # 结算页/随机模式地图页/关卡详情面板（编队失败后就会留在那儿），
            # 本节点只会在错页上干等 20s 后 reco_timeout（实机 1.0.6
            # 2026-11-27 23:00:26 与 23:01:22 两次，就是编队失败留下的现场）。
            # 先按实机帧标定过的三个前置页收回主页，回不去就明确 abort，
            # 不盲等、不盲点。
            if not jdc.escape_to_home(
                context,
                reason="角斗场·进入配置前置页"
            ):

                diag.fail(
                    "角斗场·进入配置前置页",
                    actual="界面不在主页，且三个已知前置页"
                    "（结算页/关卡详情面板/随机模式地图页）都没认到或收不回来，"
                    "现场见 agent 日志与失败帧",
                    expect="先确认在主页（首页_出击 可识别）再进入配置",
                    step="角斗场·进入配置"
                )
                log.warning(
                    "[角斗场] 进入配置前置页不是主页且收不回主页，abort"
                    "（不在 首页_出击 上盲等 20s）"
                )
                diag.notify(
                    "角斗场 进入配置前界面不在主页且收不回来，已中止（现场见日志与帧）",
                    level="err"
                )

                return False

            return True

        except Exception as e:

            diag.fail(
                "角斗场·入场配置",
                actual=repr(e),
                expect="把 count/until_empty 写进入场配置"
            )
            log.error(
                "[角斗场] 写入入场配置失败：%s",
                repr(e)
            )
            diag.notify(
                "角斗场 写入入场配置失败：%s" % (repr(e),),
                level="err"
            )

            return False


class JdcEntryDone(CustomAction):
    """一轮打完（领完全部奖励）后累计一次入场。"""

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        try:

            jdc.record_entry_done()

            return True

        except Exception as e:

            diag.fail(
                "角斗场·记录入场次数",
                actual=repr(e),
                expect="record_entry_done() 不抛异常"
            )
            log.error(
                "[角斗场] 记录入场次数失败：%s",
                repr(e)
            )
            diag.notify(
                "角斗场 记录入场次数失败：%s" % (repr(e),),
                level="err"
            )

            return False


class JdcTeamBack(CustomAction):
    """编队页收尾：面板还在就点左上返回，已经关了就直接放行。

    旧实现是 OCR「清空队伍」+ 点返回；面板关掉后同一轮再被命中时，
    OCR 目标已消失，会空等满 20s 超时并把整条任务判失败。
    """

    TEAM_PANEL_ROI = [47, 544, 87, 80]

    BACK_ARROW = (79, 31)

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        try:

            image = (
                context
                .tasker
                .controller
                .post_screencap()
                .wait()
                .get()
            )

            candidates = jdc.ocr_text_candidates(
                context,
                image,
                self.TEAM_PANEL_ROI
            )

        except Exception as e:

            diag.stage(
                "角斗场·编队返回",
                "读屏失败，按编队面板已关处理：%s" % (repr(e),),
                result="skip"
            )
            log.warning(
                "[角斗场] 读屏失败，按编队面板已关处理：%s",
                repr(e)
            )
            diag.notify(
                "角斗场 编队返回：读屏失败，按面板已关继续（详情见 agent 日志）",
                level="warn"
            )

            return True

        center_x = None

        for text, cx in candidates:

            if "清空队伍" in text:
                center_x = cx
                break

        if center_x is None:

            log.info(
                "[角斗场] 编队面板已关闭，直接继续推关"
            )

            return True

        x = int(center_x) - 12

        try:

            context.tasker.controller.post_click(
                x,
                self.BACK_ARROW[1]
            ).wait()

            log.info(
                "[角斗场] 编队页返回已点击：(%s,%s)",
                x,
                self.BACK_ARROW[1]
            )

        except Exception as e:

            diag.fail(
                "角斗场·编队返回",
                actual="点击返回失败：%s" % (repr(e),),
                expect="点左上返回箭头成功"
            )
            log.error(
                "[角斗场] 编队页返回点击失败：%s",
                repr(e)
            )
            diag.notify(
                "角斗场 编队页返回点击失败：%s" % (repr(e),),
                level="err"
            )

            return False

        time.sleep(1.5)

        return True


class JdcNeedNextEntry(CustomRecognition):
    """还差次数时才命中，供管道决定「再入场」还是「收尾回家」。"""

    def analyze(
        self,
        context: Context,
        argv: CustomRecognition.AnalyzeArg
    ):

        try:

            need = jdc.need_next_entry()

        except Exception as e:

            diag.fail(
                "角斗场·入场次数",
                actual=repr(e),
                expect="need_next_entry() 正常返回"
            )
            log.error(
                "[角斗场] 判断入场次数失败：%s",
                repr(e)
            )
            diag.notify(
                "角斗场 判断是否需要再入场失败：%s" % (repr(e),),
                level="err"
            )

            return None

        log.info(
            "[角斗场] 是否需要再入场：%s（已打 %s 次）",
            "是" if need else "否",
            jdc.jdc_entry_done
        )

        if not need:

            return None

        return CustomRecognition.AnalyzeResult(
            box=(
                0,
                0,
                1,
                1
            ),
            detail="need_next_entry"
        )
