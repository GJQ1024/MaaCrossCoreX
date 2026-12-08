import os
import sys
from pathlib import Path

# Embedded Python does not put the script directory on sys.path.
_agent_dir = Path(__file__).resolve().parent
_root = _agent_dir.parent
if str(_agent_dir) not in sys.path:
    sys.path.insert(0, str(_agent_dir))
if Path.cwd().resolve() != _root.resolve():
    os.chdir(_root)

from bootstrap import ensure_dependencies, prepare_runtime

prepare_runtime()
ensure_dependencies()

import diag

diag.setup(_root)

from maa.agent.agent_server import AgentServer
from maa.toolkit import Toolkit

import my_action
import my_reco
import ui_common  # noqa: F401
import ui_mask  # noqa: F401  # 注册通用遮罩/返回/滑动/确认/资源识别与动作
import doomsday_line  # noqa: F401  # 注册 doomsday_attempts / doomsday_team_power
import number_lt  # noqa: F401  # 注册 number_lt 自定义识别
import kagawa_page  # noqa: F401  # 注册 kagawa_page_swipe / kagawa_page_moved
import alien_shop  # noqa: F401
import alien_shop_marker  # noqa: F401  # 注册 alien_shop_week_done / alien_shop_mark（异星灰域周标记）
import alien_shop_dispatch  # noqa: F401  # 注册 alien_shop_dispatch（异星灰域购买分派）/ alien_shop_dispatch_error
import order_fetch  # noqa: F401  # 注册 取下一单、输入当前UID
import infra_order  # noqa: F401  # 注册 好友订单库定位/切换复核与交付核验
from infra_shift import InfraManualSwapAction, InfraShiftAction
from arena_pipeline import ArenaPipelineAction, ArenaPipelineRecognition
from combat_autobattle import CombatAutoStateRecognition
from chip_pipeline import ChipPipelineAction, ChipPipelineRecognition
from chip_synth import ChipSynthAction, ChipSynthRecognition
from daily_chip_rewards import DailyChipRewardAction, DailyChipRewardRecognition
from activity_pipeline import ActivityPipelineAction, ActivityPipelineRecognition
from shutdown_mumu import ShutdownMumuAction
from daily_stamina_pipeline import DailyStaminaAction, DailyStaminaRecognition
from limited_trade import LimitedTradeRecognition, LimitedTradeSetupAction
from mainstory_pipeline import MainStoryAction, MainStoryRecognition
from jdc_select_character import JdcSelectCharacter
from jdc_build_team import JdcBuildTeam
from jdc_route_push import JdcProgressSeed, JdcRoutePush
from jdc_reset_state import JdcResetState
from jdc_entries import JdcEntryConfig, JdcEntryDone, JdcNeedNextEntry, JdcTeamBack
from lastwar_team import LastwarRestoreAction, LastwarTeamAction
from team_presets import (
    TeamPresetCheckAction,
    TeamPresetReady,
    TeamPresetSaveAction,
)
from ability_test import (
    AbilityTestApplyTeamAction,
    AbilityTestBeginRoundAction,
    AbilityTestCheckPresetAction,
    AbilityTestInitRunsAction,
    AbilityTestMarkClearedAction,
    AbilityTestNextRound,
    AbilityTestPickBuffAction,
    AbilityTestPresetReady,
    AbilityTestRecordSettlementAction,
    AbilityTestRecoverScreenAction,
    AbilityTestReportAbortAction,
    AbilityTestSaveEmptySlotAction,
    AbilityTestSavePresetAction,
    AbilityTestSelectNodeAction,
    AbilityTestWaitBattleAction,
)
import lastwar_page  # noqa: F401  （导入即注册 lastwar_read_reward / verify_progress / decide / team_request / pick_difficulty）
from weekly_run_counter import WeeklyRunCounterAction, WeeklyRunReached
from task_memory import TaskMemoryCompleteAction, TaskMemoryGateAction
from job_next import JobNextHintAction
from resource_stats import ResourceStatsAction
from shop_meta import ShopPageStatsAction
from store_purchase import StorePurchaseAction
from mail_claim import MailClaimAction, MailClaimGateAction
from account_switch_action import AccountSwitchAction
from diagnose_export import ExportDiagnosticsAction
import log_archive


AgentServer.custom_action("arena_atomic")(ArenaPipelineAction)
AgentServer.custom_recognition("arena_state")(ArenaPipelineRecognition)
AgentServer.custom_recognition("combat_auto_state")(CombatAutoStateRecognition)
AgentServer.custom_action("chip_atomic")(ChipPipelineAction)
AgentServer.custom_recognition("chip_state")(ChipPipelineRecognition)
AgentServer.custom_action("chip_synth")(ChipSynthAction)
AgentServer.custom_recognition("chip_synth_state")(ChipSynthRecognition)
AgentServer.custom_action("daily_chip_reward")(DailyChipRewardAction)
AgentServer.custom_recognition("daily_chip_reward_state")(DailyChipRewardRecognition)
AgentServer.custom_action("activity_atomic")(ActivityPipelineAction)
AgentServer.custom_recognition("activity_state")(ActivityPipelineRecognition)
AgentServer.custom_action("shutdown_mumu")(ShutdownMumuAction)
AgentServer.custom_action("daily_stamina")(DailyStaminaAction)
AgentServer.custom_recognition("daily_stamina_state")(DailyStaminaRecognition)
AgentServer.custom_action("limited_trade_setup")(LimitedTradeSetupAction)
AgentServer.custom_recognition("limited_trade_state")(LimitedTradeRecognition)
AgentServer.custom_action("mainstory")(MainStoryAction)
AgentServer.custom_recognition("mainstory_state")(MainStoryRecognition)
AgentServer.custom_action("jdc_select_character")(JdcSelectCharacter)
AgentServer.custom_action("jdc_build_team")(JdcBuildTeam)
AgentServer.custom_action("jdc_route_push")(JdcRoutePush)
AgentServer.custom_action("jdc_progress_seed")(JdcProgressSeed)
AgentServer.custom_action("jdc_reset_state")(JdcResetState)
AgentServer.custom_action("jdc_entry_config")(JdcEntryConfig)
AgentServer.custom_action("jdc_entry_done")(JdcEntryDone)
AgentServer.custom_action("jdc_team_back")(JdcTeamBack)
AgentServer.custom_action("lastwar_team")(LastwarTeamAction)
AgentServer.custom_action("lastwar_team_restore")(LastwarRestoreAction)
AgentServer.custom_recognition("team_preset_ready")(TeamPresetReady)
AgentServer.custom_action("team_preset_save")(TeamPresetSaveAction)
AgentServer.custom_action("team_preset_check")(TeamPresetCheckAction)
AgentServer.custom_recognition("ability_test_preset_ready")(AbilityTestPresetReady)
AgentServer.custom_recognition("ability_test_next_round")(AbilityTestNextRound)
AgentServer.custom_action("ability_test_save_preset")(AbilityTestSavePresetAction)
AgentServer.custom_action("ability_test_check_preset")(AbilityTestCheckPresetAction)
AgentServer.custom_action("ability_test_apply_team")(AbilityTestApplyTeamAction)
AgentServer.custom_action("ability_test_pick_buff")(AbilityTestPickBuffAction)
AgentServer.custom_action("ability_test_select_node")(AbilityTestSelectNodeAction)
AgentServer.custom_action("ability_test_init_runs")(AbilityTestInitRunsAction)
AgentServer.custom_action("ability_test_begin_round")(AbilityTestBeginRoundAction)
AgentServer.custom_action("ability_test_record_settlement")(AbilityTestRecordSettlementAction)
AgentServer.custom_action("ability_test_mark_cleared")(AbilityTestMarkClearedAction)
AgentServer.custom_action("ability_test_save_empty_slot")(AbilityTestSaveEmptySlotAction)
AgentServer.custom_action("ability_test_report_abort")(AbilityTestReportAbortAction)
AgentServer.custom_action("ability_test_wait_battle")(AbilityTestWaitBattleAction)
AgentServer.custom_action("ability_test_recover_screen")(AbilityTestRecoverScreenAction)
AgentServer.custom_recognition("jdc_need_next_entry")(JdcNeedNextEntry)
AgentServer.custom_action("weekly_run_count")(WeeklyRunCounterAction)
AgentServer.custom_recognition("weekly_run_reached")(WeeklyRunReached)
AgentServer.custom_action("task_memory_gate")(TaskMemoryGateAction)
AgentServer.custom_action("task_memory_complete")(TaskMemoryCompleteAction)
AgentServer.custom_action("job_next_hint")(JobNextHintAction)
AgentServer.custom_action("resource_stats")(ResourceStatsAction)
AgentServer.custom_action("shop_page_stats")(ShopPageStatsAction)
AgentServer.custom_action("store_purchase")(StorePurchaseAction)
AgentServer.custom_action("mail_claim")(MailClaimAction)
AgentServer.custom_action("mail_claim_gate")(MailClaimGateAction)
AgentServer.custom_action("infra_shift")(InfraShiftAction)
AgentServer.custom_action("infra_manual_swap")(InfraManualSwapAction)
AgentServer.custom_action("account_switch")(AccountSwitchAction)
AgentServer.custom_action("export_diagnostics")(ExportDiagnosticsAction)

print(
    "[agent] custom actions ready: "
    "订单_检查好友配置, 取下一单, 输入当前UID, 取下一待删好友, 删除登记完成"
)


def main():
    Toolkit.init_option("./")

    # 失败证据归档：maafw.log 会被后续任务重建，先落盘再执行任务
    log_archive.start(_root)

    if len(sys.argv) < 2:
        print("Usage: python main.py <socket_id>")
        print("socket_id is provided by AgentIdentifier.")
        sys.exit(1)

    socket_id = sys.argv[-1]

    AgentServer.start_up(socket_id)
    AgentServer.join()
    AgentServer.shut_down()


if __name__ == "__main__":
    main()
