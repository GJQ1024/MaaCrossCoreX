# OCR 模型

本目录是流水线 OCR 识别使用的模型，随仓库一起跟踪，是发布包与本地运行的唯一准绳。

## 文件

| 文件 | 用途 |
| --- | --- |
| `det.onnx` | 文本检测模型 |
| `rec.onnx` | 文本识别模型 |
| `keys.txt` | 识别字典 |
| `models.sha256` | 三份模型的 sha256 与字节数，格式 `sha256  size  filename` |

## 换模型

必须同步更新 `models.sha256`，并在提交说明里写清换的是哪套、为什么换。

## 与子模块的关系

`assets/MaaCommonAssets/OCR/ppocr_v6/small` 那套（约 31.1 MB）**不是**本项目的准绳，
与已发布包使用的模型不是同一套。`tools/configure.py` 不会用子模块覆盖这里的模型；
本目录缺文件时直接报错，请从仓库恢复。
