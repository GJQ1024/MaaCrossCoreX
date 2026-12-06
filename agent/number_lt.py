# -*- coding: utf-8 -*-
"""自定义识别：ROI 内 OCR 数字，小于 threshold 则命中（为真）。

可选参数（缺省时行为与旧版完全一致）：
  strict: true  数字读不出时先 diag.notify(warn) 再 raise RuntimeError，
                父节点因此失败并走自己的 on_error；
  derive: {}    气泡数字读不出时改读「合计」ROI，用 合计 ÷ 单价 反推数量
                （只有 unit_price>0 且 total % unit_price == 0 才算读成功）。

读数的优先级：气泡 OCR → derive 反推 → strict ? raise : return None。
命中时 detail 里除原有 value 外多一个 source（"ocr" 或 "derive"）。
"""

import json
import re

from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition

import diag

# 气泡数字的默认 ROI（历史默认值，别改）
DEFAULT_ROI = [130, 370, 36, 44]
# derive 里「合计」的默认 ROI（香川大典入场券购买面板实测框）
DEFAULT_TOTAL_ROI = [880, 470, 120, 34]


def _parse_digits(text):
    """从一段 OCR 文本里抽出第一个连续数字；没有则 None。"""
    m = re.search(r"\d+", text or "")
    if not m:
        return None
    return int(m.group(0))


def _read_count(context, image, roi, node_name="NumberLtOCR"):
    """在 roi 里跑一次 OCR，返回读到的整数；读不到返回 None（不做任何兜底）。"""
    reco = context.run_recognition(
        node_name,
        image,
        pipeline_override={
            node_name: {
                "recognition": "OCR",
                "roi": list(roi)[:4],
                "expected": [r"\d+"],  # 期望能匹配到数字
            }
        },
    )
    text = ""
    if reco and reco.best_result and hasattr(reco.best_result, "text"):
        text = str(reco.best_result.text)
    return _parse_digits(text)


def _derive_count(total, unit_price):
    """合计 ÷ 单价 反推数量：只有能整除且单价为正才成立，否则 None。"""
    if total is None or unit_price is None:
        return None
    try:
        total = int(total)
        unit_price = int(unit_price)
    except (TypeError, ValueError):
        return None
    if unit_price <= 0 or total < 0:
        return None
    if total % unit_price != 0:
        return None
    return total // unit_price


@AgentServer.custom_recognition("number_lt")
class NumberLessThan(CustomRecognition):
    def analyze(self, context, argv):
        # pipeline 传入的参数，例如：
        # "custom_recognition_param": { "threshold": 10, "roi": [130, 370, 36, 44] }
        try:
            param = json.loads(argv.custom_recognition_param or "{}")
        except json.JSONDecodeError:
            param = {}
        if not isinstance(param, dict):
            param = {}

        # 小于该值算命中；没写则默认 11
        threshold = int(param.get("threshold", 11))
        # 识别区域 [x, y, w, h]：优先用参数里的 roi，否则用节点 roi / 默认值
        roi = list(param.get("roi") or argv.roi or DEFAULT_ROI)[:4]
        strict = param.get("strict") is True
        derive = param.get("derive")
        if not isinstance(derive, dict):
            derive = None

        # 第一通道：气泡里的数量数字
        value = _read_count(context, argv.image, roi)
        source = "ocr"

        # 第二通道：气泡读不出时，用「合计 ÷ 单价」反推
        if value is None and derive is not None:
            total_roi = list(derive.get("total_roi") or DEFAULT_TOTAL_ROI)[:4]
            total = _read_count(context, argv.image, total_roi)
            derived = _derive_count(total, derive.get("unit_price"))
            if derived is not None:
                value = derived
                source = "derive"

        # 两条通道都读不出
        if value is None:
            if strict:
                diag.notify(
                    "number_lt 读不出数字（气泡与「合计÷单价」反推都失败），"
                    "按 strict 判失败：roi=%s" % (roi,),
                    level="warn",
                )
                raise RuntimeError(
                    "number_lt: 数量读不出（roi=%s），strict=true 时不允许静默返回未命中" % (roi,)
                )
            return None  # 没读到数字 → 未命中（假）

        if value >= threshold:
            return None  # 不小于阈值 → 未命中（假）

        # 小于阈值 → 命中（真），父节点 next 会走进这个节点
        return CustomRecognition.AnalyzeResult(
            box=tuple(roi), detail={"value": value, "source": source}
        )
