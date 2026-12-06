> 权威级别：权威结论

# 版本规范（feat/relative-coords 分支 / 私有仓库）

适用范围：本仓库（MCC_Framework 克隆）在私有远端上的所有提交与 tag。上游 `origin` 只读。

## 提交信息格式

```
<type>: <一句话主题，≤50 字>

<空行>
<要点列表，每行 ≤72 字，写"为什么"和验证结果>
```

`type` 取值：`feat` / `fix` / `refactor` / `docs` / `chore` / `revert`。

## 什么算"一个功能点"

一个功能点 = 一次提交 = 一个可独立回滚的完整变更，必须满足：

1. 单一目的：pipeline 迁移、选项新增、模板替换、文档，各自独立成提交；
2. 提交时 `validate_resource.py` 通过（涉及 assets 的改动）；
3. 涉及实机行为的改动，提交信息里写明验证场景与耗时；
4. 反例（不允许）：assets 改动混进 GUI/评估产物；"顺手"改无关文件。

## 必须单独提交的内容

- 渠道/选项类 interface.json 变更（影响 GUI 展示，便于单独 revert）
- 模板图替换（二进制，单独提交便于对比溯源）
- 文档（迁移说明、版本规范、调试记录）
- 依赖/工程化文件（CI、pre-commit、schema）

## tag 命名与准入

- 格式：`vMAJOR.MINOR.PATCH`（当前 v0.1.0 = 四条任务实机验证通过）
- 准入条件（缺一不打）：
  1. 该提交的实机验证全部通过（记录场景与耗时）；
  2. `validate_resource.py` PASS；
  3. 工作区干净（无未提交的 assets 改动）。
- 每完成一个功能点即提交推送；大改动拆分为多个功能点分别提交。

## 历史处理：revert 优先于重写

- 错误提交用 `git revert <sha>` 生成反向提交，**禁止** force-push / rebase 改写已推送历史；
- 本地未推送的提交允许 `commit --amend` 与软重排，推送后即冻结。

## 远端策略

- `origin`：上游 MAACrossCore/MCC_Framework，**只读**，仅用于 `git fetch` / diff，永不 push；
- `private`：自己的私有仓库 `GJQ1024/MaaCrossCoreX-Private`，推送 `feat/relative-coords` 分支与全部 tag；勿与公共发布仓 `GJQ1024/MaaCrossCoreX` 混淆；
- `ui/`（另一会话的 GUI 开发）不入本仓库版本管理边界，提交时只 `git add` 自己明确改动的路径，禁止 `git add -A` / `git commit -a`。

## 推送前检查清单（每次 push 前过一遍）

1. **体积阈值**：整个仓库 push 体积应 < 20 MB；单文件 > 1 MB 需人工确认（当前最大 362 KB，合规）。
2. **禁止入库的目录**（出现即拦下，先加 .gitignore）：
   - `shots/`、日志（`*.log`、`logs/`）、评估产物（`third_party/gui-eval/` 在本仓库外的应用层，不入此库）；
   - `assets/resource/model/ocr/`（OCR 模型 14.9 MB，已通过嵌套 .gitignore 排除，保持）；
   - 虚拟环境（`venv*`、`sandbox/`）、`node_modules/`、构建产物（`dist/`、`build/`、安装包）。
3. **tag 准入**：见上节（实机验证 + validate PASS + 工作区干净）。
4. **revert 优先**：见上节。
5. 推送前最后一步：`git status` 确认只含计划内文件；`git ls-files` 抽查无上述禁止目录。

当前基线（2026-11-01）：376 个跟踪文件、工作区 6.5 MB、`.git` 6.6 MB → 推送体积约 6-7 MB，远低于阈值；无敏感文件入库。

## 首次推送步骤（待执行，勿自动跑）

```powershell
# 0. 前置：gh 已登录（gh auth status 有账号，凭据在 sandbox/gh-config）；私有仓库已建：GJQ1024/MaaCrossCoreX-Private（private）
$gh = "gh"
$env:GH_CONFIG_DIR = "<gh-config-dir>"

# 1. 添加私有远端（HTTPS 走代理）
git remote add private https://github.com/GJQ1024/MaaCrossCoreX-Private.git

# 2. 推分支与 tag（HTTPS 需代理环境变量）
$env:HTTPS_PROXY='http://127.0.0.1:<proxy-port>'
git push private feat/relative-coords
git push private v0.1.0        # 或 git push private --tags

# 3. 验证
git remote -v                  # origin 指上游、private 指私有仓库
git ls-remote private
```

需要用户操作的部分：均已完成——gh 已登录（账号 GJQ1024，keyring 持久化，需设 `GH_CONFIG_DIR`）、私有仓库已建（GJQ1024/MaaCrossCoreX-Private，private，空仓库）。剩余唯一动作是执行上面的 push。
