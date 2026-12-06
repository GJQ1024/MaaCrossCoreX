import logging

from maa.custom_action import CustomAction
from maa.context import Context

import jdc_select_character as jdc
import diag


log = logging.getLogger("laa.jdc_reset_state")


class JdcResetState(CustomAction):

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg
    ) -> bool:

        try:
            # §24：阶段进出进 task_steps.jsonl，摘要走 stderr（预算内）。
            diag.stage(
                "角斗场·清空状态",
                "reset_jdc_state()"
            )
            log.info(
                "[角斗场] 开始清空角斗场持久化状态"
            )

            jdc.reset_jdc_state()

            diag.done(
                "角斗场·清空状态",
                "角斗场状态已清空"
            )
            log.info(
                "[角斗场] 角斗场状态已清空"
            )
            diag.notify(
                "角斗场 持久化状态已清空",
                level="info"
            )

            return True

        except Exception as e:
            # §24：返回 False 之前必须 diag.fail；面板一行是用户唯一可见的出口。
            diag.fail(
                "角斗场·清空状态",
                actual=repr(e),
                expect="reset_jdc_state() 不抛异常"
            )
            log.error(
                "[角斗场] 清空状态失败：%s",
                repr(e)
            )
            diag.notify(
                "角斗场 清空状态失败：%s" % (repr(e),),
                level="err"
            )

            return False
