> 权威级别：权威结论

# 决策：全仓 ROI 的基准由「截图恒为 1280x720」保证（P-207，2026-11-26）

## 结论

**不改代码。** P-207 担心的「1080p/1440p 双重缩放错位」在当前配置下不成立：
产品把截图统一归一到 1280×720，所以 pipeline 的 1280 基准 roi 与 agent 的 1920 基准（走 `scale_roi`）
在**任何 16:9 设备**上都同时正确。风险不在运行时，而在「有人改掉归一配置」——已用回归钉住。

## 实测（2026-11-26 14:43–14:50，emulator-5556）

设备先 `adb shell wm size 1080x1920`（`wm size` 显示 Override size: 1080x1920）：

| 取图方式 | 尺寸 |
|---|---|
| `adb exec-out screencap -p` | 1920×1080 |
| `maa.controller.AdbController(...).post_screencap()`（默认） | **1280×720** |
| 同上 + `set_screenshot_target_long_side(1920)` | 1920×1080 |

探针（`.tmp/p207/probe_scale.py`，复用生产路径 `chip_build_select._ocr` → `通用_OCR探针` + pipeline_override）：

- 1920×1080 截图下：roi `[60,840,1800,240]` 命中 11 条（历战试炼 / 基地 y≈1003 / 任务 y≈1004 / 编队 y≈1004），
  roi `[40,560,1200,160]` 只命中 1 个残框 `O` ⇒ **pipeline 的 roi 按截图绝对像素解释，框架不缩放**。
- 1280×720 截图（默认）下：`[40,560,1200,160]` 才是底部条。

归一的来源有两处，缺一不可：

1. `assets/interface.json:75-79`：controller「ADB 默认方式」带 `"display_short_side": 720`，壳
   （`dist/B/MFAAvalonia/Extensions/MaaFW/MaaProcessor.cs:5545-5561`）据此调用
   `SetOption_ScreenshotTargetShortSide(720)`；仅当 `display_expand` / `display_long_side` 存在时才改用别的选项。
2. MaaFramework 的默认截图长边 1280（实测默认即 1280×720）。

## 为什么这足以解释 P-207 的两套基准

- pipeline roi（如 `限时贸易_落地页闸` 的 `[40,560,1200,160]`、`通用_OCR探针` 的 `[0,0,1280,720]`）
  是 **1280 基准**，直接落在 1280×720 截图上 → 对。
- agent 侧 1920 基准（如 `agent/limited_trade.py:960-985`）先经 `agent/viewport.py:21-30 scale_roi(image, roi)`
  按 image 实际尺寸换算 → 2/3 → 也落在同一张 1280×720 上 → 对。
- 只要截图是 1280×720，两者等价；一旦截图变成 1920×1080，pipeline 那套会静默取到错的区域（上表第二行）。

## 保护措施

新增 `tools/test_display_scale_lock.py`（3 例）：

1. `interface.json` 每个 controller 的 `display_short_side` 必须 == 720；
2. 不许出现互斥的 `display_long_side` / `display_raw` / `display_expand`；
3. `通用_OCR探针.roi` 必须正好 `[0,0,1280,720]`。

红证：把 `display_short_side` 临时改成 1080 → `AssertionError: 1080 != 720`，退出码 1；还原后 3 例绿。

## 已知局限

- 只在 16:9 上验证；非 16:9 仍由既有规则明确报错（项目只保证 16:9）。
- 若将来真要支持「不归一的原始分辨率」，必须一次性把所有 pipeline roi 迁到 1920 基准（或反把 agent 侧全改 1280），
  并改这条回归——不是改个数字能糊过去的。
- `_read_popup_text` 的 docstring 说「roi 由框架映射到实际截图分辨率」措辞容易被误读成「按设计分辨率缩放」，
  本轮未改文案（属文档债，不影响行为）。

## 回滚

删掉 `tools/test_display_scale_lock.py` 与本文件即可；没有改任何生产代码。
