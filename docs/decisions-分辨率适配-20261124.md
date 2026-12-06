> 权威级别：权威结论

# 决策：16:9 分辨率适配（2026-11-24）

## 结论

采用**方案 2**：不改 pipeline、不改模板、不改 MaaFramework 配置，只把外围「裸 adb 帧」链路的判据从「帧必须恰为 1280×720」换成「按框架公式预测归一尺寸必须为 1280×720」：

```
pred_w = round(720 * w / h)        # w>h，短边 720 来自 assets/interface.json display_short_side
通过 ⇔ abs(pred_w - 1280) <= 1
```

这样 1280×720 / 1600×900 / 1920×1080 / 2560×1440 / 3840×2160 / 960×540 一律通过；1920×1200（→1152×720）、2400×1080（→1600×720）、1680×720 给出可读报错，明确要求用户改回 16:9。

## 为什么 pipeline 不用改（源码证据）

- `repos/MaaFramework/source/MaaFramework/Controller/ControllerAgent.cpp:1268-1325` `calc_target_image_size`，short-side 分支 `:1300-1310`：`scale=raw_w/raw_h; target_w=round(short_side*scale); target_h=short_side`；`:1243-1265` 每帧 `cv::resize` 到该尺寸。
- 点击自动反映射：`ControllerAgent.cpp:1220-1241 preproc_touch_point`（`scale_width=raw_w/target_w`）。
- ROI 越界不报错：`Vision/VisionUtils.hpp:335-380 correct_roi` 裁到整屏。
- 实测换算（recon-res 复算）：6 种 16:9 尺寸全部 → 1280×720。
- pipeline 47 个 JSON、229 个模板（0 个超过 1280×720）、agent 侧 1280 常量都在归一后的画布上书写 ⇒ 只要原始帧仍是精确 16:9，一行都不用改。

## 要改的点（6 文件 + 文档）

1. `scripts/device_judge.py`：`:25/30-32` 增 `SHORT_SIDE=720`，`:387-396` 换预测判据（失败文案要写「会被归一成 WxH，与 1280 画布不符，请设 16:9」，并按 `docs/device.md:408-409` 报 `tablet.2=1280×720@240`、`tablet.0=1920×1080@280`，现 `:392` 误写 `tablet.3`）；`:156-170 ensure_density` 只在本次确实切换了尺寸时才写 density。
2. `scripts/pretask_landscape.py`：`:738-748` 只改判据与文案；`:463-468` 的逐像素统计改行采样（1080p 会慢约 2.3×）。
3. `scripts/account_switch.py`：`:251-254` 删精确尺寸断言（改 16:9/预测尺寸校验）；`:292` roi 用 1280×720 基准。
4. `tools/capture.py`（`:39/:124-133/:149-154` manifest 语义）、`tools/audit_recognition.py`（`:297/:323-375` 改收 16:9 并在载入时 resize 到 1280×720 再匹配）。
5. `ui/CrossCoreAuto.DevGui/Services/AdbService.cs`：`:31-36/:204-214` 去掉「强制写 wm size 且等值断言」，`:287-292` 换预测判据，`:343-349` 删 bbox 宽高比判据（python 侧早已废弃该判据），`MainWindow.axaml.cs:229` 文案同步。
6. 文档/文案：`docs/coords.md:8-11`、`README.md:50/131`、`assets/interface.json:59` pretask description、`tools/device_mode.py:4`。

**不动**：`agent/viewport.py` 与 `agent/navigation.py` 的 1920 基准、pipeline、模板、`display_short_side`。

## 离线证据（2026-11-24，lead 亲测）

把 3 张 1280×720 实帧做 1920×1080 → 1280×720 往返（BILINEAR / LANCZOS），用真实 MaaFW OCR 对比：

| 帧 | 原始 token | BILINEAR 往返 | LANCZOS 往返 | 丢失内容 |
|---|---|---|---|---|
| 角斗场自选模式列表 live-1512 | 31 | 27（27 命中，0 多余） | 30（30 命中） | 只丢 `一`/`d`/`级`/`0` 这类 1-2 字形小字 |
| 香川扫荡弹窗 xc-13 | 43 | 40 | 41 | 只丢 `业`/`波塞冬`/`切`/`00` |
| 主界面 143627-984 | 27 | 27（26 命中 1 多余） | 29（27 命中 2 多余） | 只丢 `L`；多出的是噪声单字 |

结论：**归一后 OCR 主体标签全部健在，衰减仅发生在 1-2 字形的极小字**（这些原本也是噪声或低分项）。

## 未验证（上线前必须补）

1. **真机 1080p 帧**：游戏 UI 是否等比铺满（若固定 1280 画布加黑边，方案作废，必须转 pipeline viewport 化）。
2. **模板余量**：下采样后 TemplateMatch 分数降幅未测（离线往返只能给下界；且 `assets/resource` 220+ 模板的阈值多为 0.7-0.85）。
3. **ColorMatch count 漂移**：7 节点 20 处 `count`（`领取奖励.json:194-198 count:2000`、`角斗场.json:880-892 count:710`、`新手教程-战斗.json:272 count=3500`）在 1080p 下采样后的计数变化未测。
4. **MuMu 改分辨率必须完整重启实例**（`docs/device.md:438-439`），对最终用户的操作成本要写进发版说明。
5. 非 16:9 的边界策略（1680×720 / 2560×1080 / 20:9 手机）本轮一律拒绝并给可执行文案。

## 回滚

只剩外围判据改动：`git checkout -- scripts/device_judge.py scripts/pretask_landscape.py scripts/account_switch.py tools/capture.py tools/audit_recognition.py ui/.../AdbService.cs` + 重跑 `tools/install.py` 两模式 + `check_copies`。可选在 `device_judge.py` 留 `MCC_STRICT_720P=1` 开关恢复旧精确断言（发版降级用）。
