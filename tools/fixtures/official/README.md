# 官服人工页面真帧（P-233）

两张 1280x720 官服首启帧，2026-11-28 19:48 实机抓取（包名修复后首启官服
`com.megagame.crosscore`）。仅供 `tools/test_official_abort_gates.py` 做离线 OCR
回归，**不参与资源包加载**，也不进 install/dist 三个副本（check_copies 的同步范围
只有 `assets/resource` / `agent` / `scripts` / `assets/interface.json` /
`assets/default` / `config/purchase_whitelist.json`）。

| 文件 | 页面 | 原始路径 | 抓帧时间 | 尺寸 | 字节 | sha256 |
|---|---|---|---|---|---|---|
| `shot_85s_login.png` | 官服登录页（白色卡片：MEGA GAME logo / +86 请输入手机号码 / 请输入验证码 + 获取验证码 / 进入游戏） | `D:/Trae-CN/MAA/.tmp/channel-test/shot_85s.png` | 2026-11-28 19:48（启动后 85s 帧） | 1280x720 | 112556 | `ee8b59c51ece48b2521f713d6b14ecbd3ed4c89bf42312d0c1d6dab8b29509f2` |
| `03_47s_download.png` | 官服资源下载页（黑底中央橙色百分比 + 底部「当前需要更新约2975.4MB的游戏资源，请尽量在wifi环境下下载」） | `D:/Trae-CN/MAA/.tmp/official/03_47s.png` | 2026-11-28 19:30（首启后 47s 帧） | 1280x720 | 739222 | `c6df6c844bcb420685003803a8bc9956712ecd048033da31e133ffa09c50eda2` |

负样本使用仓库既有帧 `tools/fixtures/mask/home_clean.png`（干净主界面，
sha256 `a9aa3a358705c3064a068cf0718efa48a74667ed9ae4425c3fd18f0e3eb5c397`）。

## 判据 ROI（1280x720，与 `assets/resource/pipeline/base/启动游戏.json` 中节点一致）

- 登录闸 `启动_官服登录闸`：`[380, 220, 520, 340]`，命中原样文本
  `+86请输入手机号码`（box 420,251,180,21，score 1.000）与 `获取验证码`
  （box 758,336,94,24，score 1.000）。
- 下载闸 `启动_官服下载闸`：`[300, 620, 700, 80]`，命中原样文本
  `当前需要更新约2975.4MB的游戏资源，请尽量在wifi环境下下载`（box 358,664,564,20，
  score 0.998）。ROI 高度比初版建议的 60 高 20px：高 60 时下沿切掉字形底部，
  OCR 只出「环境下下载」，退化成假阴性。

离线跑法（必须带 `MAAFW_BINARY_PATH`，Windows 绝对路径）：

```
MAAFW_BINARY_PATH=D:\\Trae-CN\\MAA\\apps\\crosscore-auto\\third_party\\MCC_Framework\\dist\\B\\runtimes\\win-x64\\native \
  dist/B/python/python.exe tools/test_official_abort_gates.py
```
