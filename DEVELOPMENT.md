# MCCX 开发入口

本文件是当前项目的开发入口。任务资源的唯一源码仓是 `apps/crosscore-auto/third_party/MCC_Framework`。桌面壳源码是 `work/MFAAvalonia`。

## 目录职责

| 范围 | 作用 | 开发规则 |
|---|---|---|
| `apps/crosscore-auto/third_party/MCC_Framework` | 资源、pipeline、agent、pretask、校验和权威文档 | 资源改动在这里提交 |
| `work/MFAAvalonia` | 桌面壳、队列、调度、设备生命周期、资源包更新 | 壳改动在这里提交 |
| `dist/A`、`dist/B`、`install` | 构建或发布副本 | 禁止直接开发和手工修复 |
| `work/publish-staging`、`work/public-main` | 发布暂存或快照 | 只能由发布流程生成 |
| `apps/crosscore-auto` 旧副本 | 历史工作副本 | 不作为源码来源 |
| `D:/Trae-CN/知识库` | 项目背景、决策和过程资料 | 默认只读 |

## 修改顺序

1. 先读主仓 `docs/README.md` 和对应权威文档。
2. 资源改动先校验 `interface.json`、pipeline、agent 注册和模板引用。
3. 壳改动先确认资源接口版本和运行副本来源。
4. 代码通过离线校验后，再做 MuMu 实机验证。
5. 发布副本只能由同步或构建脚本生成，并记录资源 commit、壳 commit 和版本。

## 提交边界

资源仓和壳仓分别提交。一个提交只处理一个主题。跨仓改动在两个提交的说明中互相引用。

## 运行状态

运行配置、日志、截图和设备绑定状态属于用户数据，不应作为源码提交。实机报告需包含实例、脱敏 android_id、任务、节点、结果、时间和绝对截图路径。

## 权威文档

主仓文档权威级别和引用规则见 `docs/README.md`。`.trae/specs` 只作为编辑器过程材料，不能替代主仓 `docs/` 或 `specs/` 的权威登记。

## 资源引用 manifest

```powershell
python tools/resource_manifest.py
python tools/resource_manifest.py --output .tmp/resource_manifest.json
```

## 四副本一致性校验

`tools/ci/check_copies.py` 只读比较源仓与 `install`、`dist/A`、`dist/B` 三个副本，范围限定为 `assets/resource`、`agent`、`scripts`、`assets/interface.json`、`assets/default` 和 `config/purchase_whitelist.json`（白名单是运行期必需配置，缺了打包版商店任务整类失效，见 `docs/decisions-发布配置清单-20261126.md`）。普通文件使用 SHA-256，JSON 文件（`interface.json`、白名单）使用规范化 JSON 哈希以忽略安装脚本的缩进差异；`config/` 下其它文件（instances、task_memory、resource_stats 等）是用户运行期数据，仍整目录豁免。模式 B 壳自带的 `resource/base` 内容只保留源仓明确提供的 `.gitkeep` 和 `ensure_mumu.cmd`，其余壳资源不纳入源仓漂移判定。脚本不会复制、删除或修复副本。

```powershell
# 人类可读报告（默认检查当前仓）
python tools/ci/check_copies.py

# 稳定排序的 JSON
python tools/ci/check_copies.py --json

# 指定仓库根
python tools/ci/check_copies.py --root D:\Trae-CN\MAA\apps\crosscore-auto\third_party\MCC_Framework
```

退出码：一致 `0`，不一致或路径不存在 `1`，命令行参数错误 `2`。

## 高置信反模式静态检查

`tools/ci/check_antipatterns.py` 只读扫描 `agent`、`scripts`、`tools` 和 `assets/resource` 下的 Python/JSON，不扫描 `docs`、`dist`、`install`、`sandbox`。`assets/interface.json` 不在这几个目录里，它的 `pipeline_override` 由专门的合并扫描单独处理（P-157）。

- 规则 A：Python 中写死的 `127.0.0.1:<数字端口>`、`emulator-<数字>`，或与 `android_id` 关联的固定 16 位十六进制设备号。注释、文档字符串、测试夹具和路径字符串不报告。
- 规则 B：`DirectHit` 节点配了 ≥2 个真实出口 `next`（去掉 `[JumpBack]` 回跳项后计数）就算盲分流器。显式 `recognition: "DirectHit"` 与缺省 recognition（无键、`null`、空 dict、空串）等价，两种形态都算；`on_error` 是失败分支，不参与判定。单出口链式动作、无出口的终止节点、`enabled: false` 的节点、以及 `assets/interface.json` 里任务 `entry` 指向的节点不报告。
- interface override 口径（P-157）：`assets/interface.json` 的 `pipeline_override` 必须先按 MaaFW 的逐字段覆盖语义并到基准节点上再判形态，不能只看 override 字典本身；覆盖范围是任务级 override、输入型选项的选项级 override 和每个 case 的 override，任务 `option` 经 `case.option` 递归闭包展开，没有任务可达的孤儿选项不展开（当前 3 个：`周本_挑战次数`、`基建_换班预设覆盖`、`手动次数`）。同一 (任务入口, 节点, 有效 next) 只算一条，来源 case 名写进 `interface_source`；entry 豁免条数在输出里显式打印（真仓当前 0 条）。
- entry 豁免口径（P-157 判定）：只豁免 `entry` 字段指向的节点；被任务经 override 复用、但本身不是 entry 的普通节点（如 `开始战斗`）不享受「高频入口」豁免。`开始战斗` 不是 entry（30 个 entry 里没有它），它只作为 `每日探索.每日探索_按方案锁定芯片.Yes` 的 override 目标出现，基准 `recognition` 是 OCR，合并后仍有识别，本来就够不上盲分流器。真仓合并扫描得到 8 条 interface finding，全部落在 pipeline 基线已有的 6 个节点上（3 条改写了分派字段：`周本_次数分派`、`香川大典_祭典_模式分派` 的全自动/半自动；5 条 override 不碰分派字段，属继承型重复），所以 P-155 的「145+9=154」不成立：那 9 条 naive 命中里 6 条不成立（`开始战斗`、`活动探索_戈里刻虚影`×2、`活动探索_战斗结束3`×2 的基准有真识别；`自选-次数1` 在不可达的孤儿选项里）。

```powershell
python tools/ci/check_antipatterns.py
python tools/ci/check_antipatterns.py --json
python tools/ci/check_antipatterns.py --root D:\Trae-CN\MAA\apps\crosscore-auto\third_party\MCC_Framework
```

退出码：通过 `0`，存在 finding 或读取/解析错误 `1`，命令行参数错误 `2`。JSON 顶层字段固定为 `ok`、`root`、`findings`、`summary`，输出稳定排序的 UTF-8 文本。

## 发布前聚合校验

`tools/ci/pre_publish.py` 只读串联副本一致性、反模式静态检查、资源 manifest 和资源硬校验。若工作区存在 `sandbox/venv`，会优先使用其中的 MaaFramework Python 绑定。未注册引用一律失败（P-195 已删除 `pipeline/base/基建-订单库.json` 及其精确白名单，不再有放行项）。它不会复制或修复发布副本。

聚合器还会运行 `tools/ci/check_antipatterns.py`：规则 A 拦写死设备身份；规则 B 只拦 `DirectHit` 且真实 `next`（去掉 `[JumpBack]` 回跳项后）≥2 的盲分流器，单出口链式动作、无出口终止节点和任务入口不拦。P-143/P-155/P-157 核定规则 B 存量 153 条（`assets/resource/pipeline` 145 + `assets/interface.json` 8，显式 83 / 隐式 70）；`tools/ci/antipattern_baseline.json` 是 ratchet 基线（interface finding 的指纹额外带任务入口与有效 next），只许收缩、新增即失败，清理后人工运行 `--write-baseline` 更新。

```powershell
python tools/ci/pre_publish.py --json
```

退出码为全部通过 `0`、任一检查失败 `1`、参数错误 `2`。

`.github/workflows/check.yml` 在 Ubuntu 上固定下载 `MaaFramework v5.14.3`，安装 `agent/requirements.txt` 后运行同一发布前聚合器。CI 通过 `MAAFW_BINARY_PATH` 指向下载的原生库，避免本地与 CI 使用不同的资源加载判据。

## 只读首页 smoke

实机只读 smoke 使用 pipeline override 截断在 `首页标志1`，验证设备身份、1280×720 帧和首页识别，不进入 agent 业务链：

```powershell
python apps/crosscore-auto/tools/run_task.py --entry 首页标志1 --serial 127.0.0.1:<port> --resource apps/crosscore-auto/third_party/MCC_Framework/dist/B/resource --override '{"首页标志1":{"next":[]}}'
```

## 发布前聚合检查
- 运行 `python tools/ci/pre_publish.py --json`，固定依次执行副本一致性、反模式检查、资源清单和资源校验。
- 全部成功退出 0，任一检查失败退出 1，参数错误退出 2；缺脚本按失败记录。
- 清单写入临时文件并在结束后清理；聚合器只读，不修改源或副本。
- 可用 `--root PATH` 指定仓库根目录；JSON 顶层字段为 `overall_ok`、`checks`、`root`、`generated_artifacts`。
