> 权威级别：权威结论

# 发布配置清单：config/purchase_whitelist.json 必须随包发布（P-168 后续）

日期：2026-11-26 · 相关：`tools/install.py`、`tools/ci/check_copies.py`、`tools/test_check_copies.py`、
`tools/test_whitelist_publish.py`、`config/purchase_whitelist.json`、`agent/store_purchase.py`、`agent/limited_trade.py`

## 结论

1. **发布产物（`install/`、`dist/A/`、`dist/B/`）必须包含 `config/purchase_whitelist.json`。**
   `tools/install.py` 新增 `install_publish_config()`，按 `PUBLISH_CONFIG_FILES = ("config/purchase_whitelist.json",)`
   逐个复制到 `<out>/config/purchase_whitelist.json`（先 mkdir parents），并打印一行
   `Copied required release config: config/purchase_whitelist.json`。
   只复制清单里的这一个文件，**绝不整目录覆盖**用户的 `config/instances`。
   源文件缺失时打印 `Error: required release config missing: …` 并 `sys.exit(1)`——宁可打包失败，也不让缺配置的包出门。
2. `tools/ci/check_copies.py` 把这份文件纳入四副本一致性检查：
   `Scope("whitelist", "config/purchase_whitelist.json", "config/purchase_whitelist.json", directory=False)`；
   `config/` 下其它文件继续豁免。
3. 缺配置不再静默：
   - `agent/limited_trade.py::_discover_chip_types` 新增 `FileNotFoundError` 分支，`log.error` 明写
     「缺少 config/purchase_whitelist.json（发布产物必须带上该配置）」，行为不变（仍返回 `()`，芯片箱 fail-closed）；
     其它异常同样升到 `log.error`。
   - `agent/store_purchase.py::_load_whitelist` 在文件缺失时抛
     `RuntimeError('缺少 config/purchase_whitelist.json（发布产物必须带上该配置），商店任务无法按白名单运行')`，
     取代裸 `FileNotFoundError`（调用点只打印「白名单读取失败：…」）。
4. 三份现有部署已同步（10064 B，`sha256 b1b98331…b80c68`，源/install/dist/A/dist/B 四份全等）：
   `install/config/`、`dist/A/config/`、`dist/B/config/`。`dist/B/config/instances/` 未改动。

## 理由

- **白名单是运行期必需配置，不是运行期产物**：`agent/store_purchase.py:42` 的 `WHITELIST_PATH` 与
  `agent/limited_trade.py:52` 都从 `PROJECT_ROOT/config/purchase_whitelist.json` 读。打包版缺它 ⇒
  万物贸易所/角斗场兑换/镜像竞技兑换/每日免费礼包/异星灰域所有商店任务跑不起来，
  限时贸易芯片箱整类静默不买（fail-closed 返回空元组，连任务失败都不报）。
- **漏发根因是双不管**：`tools/install.py` 只 copytree `resource/scripts/agent/interface/default`，从不复制 `config`；
  `tools/ci/check_copies.py` 又把 `config` 整个目录列进 `IGNORED_DIRECTORY_NAMES`。于是「仓库里有这个文件」和
  「产物里有这个文件」之间没有任何机制校验，漏发可以持续很久且全绿。
- **只纳这一个文件、不纳整个 config 目录**：`config/` 下的 `instances/`、`task_memory/`、`resource_stats/`、
  `*_state.json` 是各副本各不相同的用户运行期数据；整目录纳入会产生大量假差异，还会诱使后来者用「同步」去覆盖用户配置。

## 验证

- **BEFORE**（加 scope、尚未同步副本）`python tools/ci/check_copies.py` → exit 1，比较范围多出
  `- config/purchase_whitelist.json -> */config/purchase_whitelist.json (文件)`，三个副本段各一条
  `[缺失] config/purchase_whitelist.json`，汇总「缺失 3，额外 0，内容不一致 12，错误 0」。
- **AFTER**（三副本已同步 + 我改的两个 agent 文件已同步）→ whitelist 缺失消失，
  汇总「缺失 0，额外 0，内容不一致 12，错误 0」，`--json` 里 whitelist scope 的 finding 为空。
  剩下的 12 条是本次改动之前就存在的漂移（见「已知局限」）。
- `python -m unittest tools.test_check_copies -v` → exit 0，14 例全绿。新增 5 例覆盖：
  白名单在比较范围内且一致时 exit 0、某副本缺失报 `missing`（同时证明 `config/instances` 仍豁免）、
  内容不同报 `different`、纯格式差异（重排键+改缩进）不算漂移、`config/` 其它文件继续豁免。
- `python -m unittest tools.test_whitelist_publish -v` → exit 0，7 例全绿：仓库白名单可解析且能派生
  `limited_trade.chip_types`、缺文件时 `_discover_chip_types` 返回 `()` 且 ERROR 文案含缺配置说明、
  坏 JSON 仍 fail-closed 但不冒充「缺文件」、缺文件时 `_load_whitelist` 抛精确文案的 `RuntimeError`、
  坏 JSON 与缺 `stores` 的旧异常类型不变。
- **红证（变异）**：把两处新容错退回旧行为（`log.warning` / 裸 `read_text`）→ `tools.test_whitelist_publish`
  2 例转红（`FileNotFoundError` 未被包成 `RuntimeError`；ERROR 文案不含缺配置说明）；恢复后两文件 sha256 回到
  `d02c58d053ecfca2` / `13432913cc1a6ffa`。
- `python tools/validate_resource.py --resource assets/resource` → PASS（资源闭包未被本次改动影响）。

## 已知局限 / 未验证

- **没有实机结论**：打包版里没有起壳、没有连模拟器跑商店任务；本轮只到源码 + 副本 + 离线用例。
- **全局 `check_copies` 仍 exit 1**：12 条预存漂移（`resource/pipeline/base/基建.json`、
  `resource/pipeline/base/芯片制造.json`、`agent/jdc_build_team.py`、`interface.json` 各 3 副本）来自 HEAD 已提交内容
  （P-177 芯片制造 task_fail 出口、`jdc_build_team.team_at_target`、「兑换普通星币订单」开关）尚未同步到三副本，
  属于其它任务的收尾项，本变更既未引入也未处理（改前基线同样是这 12 条）。
- `install_publish_config()` 未在真实打包流程里跑过：`tools/install.py` 会 `clean_output()` 重建 `install/`、`dist/`，
  会清掉 `dist/B/config/instances` 等运行期数据，本轮按红线不触发。

## 回滚

`git checkout -- tools/install.py tools/ci/check_copies.py tools/test_check_copies.py agent/limited_trade.py agent/store_purchase.py docs/用户安装.md DEVELOPMENT.md`，
删除 `tools/test_whitelist_publish.py` 与本文件，再删掉三副本的 `config/purchase_whitelist.json` 即可回到改前状态
（四个 `config/` 目录下该文件是本次新增的，删掉不影响其它文件）。

## 待定

- `config/` 下其它 `*.json`（`arena_settings.json`、`chip_synth_filter_default.json`、`config.json` 等）是否也要纳入发布清单？
  建议判据：「缺了会不会让任务静默失效、且用户无从自查」——是则加进 `PUBLISH_CONFIG_FILES` 与 whitelist 式 scope，
  否则继续留在本地运行期数据。这条需要用户按实际缺配置故障补一条再定。
- 是否需要让 `check_copies` 支持 `--only <scope>`，或对「新增 scope 但副本缺失」给出更醒目的一次性提示，
  避免以后再出现「整目录豁免 + 从不复制」的双不管。
