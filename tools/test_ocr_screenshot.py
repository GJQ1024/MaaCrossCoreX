# -*- coding: utf-8 -*-
"""P-154 回归测试：多帧批量 OCR 不许把上一帧的结果串到本帧。

缺陷（改前）：`tools/ocr_screenshot.py` 的 probe() 用固定节点名 PROBE，
而 MaaFW 的 latest_node 缓存按**节点名**存（source/MaaFramework/Tasker/RuntimeCache.cpp）；
当某一帧在 ROI 内一条文字都没识别到时，PipelineTask 超时退出、TaskBase 不写节点记录
（source/MaaFramework/Task/TaskBase.cpp:169-188 只在 name 非空时 set_latest_node），
于是 get_latest_node(PROBE) 取回**上一帧**的节点 ⇒ 上一帧的文字/坐标被当成本帧结果（假 HIT）。

三条用例：
  1) P154StaleResultTests.test_missing_node_yields_zero_rows
     纯逻辑：桩按真机语义建模（上一帧有结果、本帧取不到节点），断言本帧 0 条、
     打印「本帧无识别结果（节点未产生记录）」、上一帧的文字不再出现、两帧节点名不同。
  2) P154StaleResultTests.test_node_not_from_this_task_is_rejected
     纯逻辑：即便取到节点，node_id / name 不属于本次任务时按 0 条处理并告警。
  3) P154RealFrameTests.test_second_frame_is_zero
     真跑：两张现成帧，一张 ROI 内命中文字、一张命不中，断言第二帧 0 条；
     maa 不可用或缺帧时 SkipTest 并打印原因。

前两条只依赖 Tasker 桩，不需要 MaaFW 运行时（不读 resource、不开 Tasker）；
但由于 ocr_screenshot.py 顶部 import maa，整个文件要求 maa python 包可导入。
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from pathlib import Path


TOOLS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TOOLS_DIR.parent

# 优先仓库自带 runtime；本机没有时退回 venv 里 maa 包自带的二进制目录。
_RUNTIME_DIRS = (
    REPO_ROOT / "install" / "runtimes" / "win-x64" / "native",
    Path(sys.prefix) / "Lib" / "site-packages" / "maa" / "bin",
)
for _dir in _RUNTIME_DIRS:
    if _dir.is_dir():
        os.environ.setdefault("MAAFW_BINARY_PATH", str(_dir))
        break
os.environ.setdefault("TEMP", str(REPO_ROOT / ".tmp" / "ocr-shot"))
os.environ.setdefault("TMP", os.environ["TEMP"])

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def _load_target():
    try:
        import ocr_screenshot  # noqa: F405
    except Exception as exc:  # maa / numpy 缺失时退化为纯逻辑用例
        return None, exc
    return ocr_screenshot, None


TARGET, IMPORT_ERROR = _load_target()

# 真跑用例用的两张现成帧（同一 ROI：前者有文字，后者空白）；可用环境变量换帧。
HIT_FRAME = Path(os.environ.get(
    "P154_HIT_FRAME", "E:/MAA-screenshots/2026-11-20/商店购买_角斗场兑换/143336-984.png"))
MISS_FRAME = Path(os.environ.get(
    "P154_MISS_FRAME", "E:/MAA-screenshots/2026-11-20/角斗场/001225-216.png"))
ROI = [1090, 445, 170, 90]


class _FakeOcrResult:
    def __init__(self, text, box, score=0.9):
        self.text = text
        self.box = box
        self.score = score


class _FakeRecognition:
    def __init__(self, results):
        self.all_results = list(results)
        self.best_result = self.all_results[0] if self.all_results else None


class _FakeNode:
    def __init__(self, node_id, name, results):
        self.node_id = node_id
        self.name = name
        self.recognition = _FakeRecognition(results)
        self.action = None
        self.completed = True


class _FakeTaskDetail:
    def __init__(self, task_id, entry, node_id_list):
        self.task_id = task_id
        self.entry = entry
        self.node_id_list = list(node_id_list)


class _FakeJob:
    def __init__(self, task_detail):
        self._task_detail = task_detail
        self.job_id = task_detail.task_id

    def wait(self):
        return self

    def get(self, wait=False):
        return self._task_detail


class _FakeTasker:
    """按 MaaFW 真语义建模的 Tasker 桩：

    - latest_node 缓存在 **节点名** 维度（RuntimeCache::latest_nodes_ 是 map<string, MaaNodeId>）；
    - 某帧识别不到文字 ⇒ 不写该名字的记录（TaskBase::set_node_detail 的 name 为空分支）；
    - 每次 post_task 一定产生一个新的 node_id，并进本次 TaskDetail.node_id_list。
    """

    def __init__(self, frames, reuse_stale_after=0):
        self._frames = list(frames)
        self._reuse_stale_after = reuse_stale_after
        self.latest_nodes = {}
        self.tasks = {}
        self.posted_names = []
        self._node_id = 1000
        self._task_id = 0

    def post_task(self, entry, override=None):
        self.posted_names.append(entry)
        index = len(self.posted_names) - 1
        text = self._frames[index] if index < len(self._frames) else None
        self._task_id += 1
        self._node_id += 1
        node_id = self._node_id
        if text:
            self.latest_nodes[entry] = _FakeNode(
                node_id, entry, [_FakeOcrResult(text, (10, 20, 60, 20))])
        elif self._reuse_stale_after and index >= self._reuse_stale_after:
            # 模拟「缓存被串/取到了别人的记录」：名字对得上，node_id 却是旧的。
            first = self.posted_names[0]
            stale = self.latest_nodes.get(first)
            if stale is not None:
                self.latest_nodes[entry] = _FakeNode(
                    stale.node_id, entry, stale.recognition.all_results)
        task = _FakeTaskDetail(self._task_id, entry, [node_id])
        self.tasks[self._task_id] = task
        return _FakeJob(task)

    def get_latest_node(self, name):
        return self.latest_nodes.get(name)


@unittest.skipIf(TARGET is None, "导入 tools/ocr_screenshot.py 失败（需要 maa 包可导入）：%r"
                 % (IMPORT_ERROR,))
class P154StaleResultTests(unittest.TestCase):
    def _probe(self, tasker, image=None):
        import numpy as np

        frame = np.zeros((720, 1280, 3), dtype=np.uint8) if image is None else image
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            rows = TARGET.probe(tasker, frame, list(ROI))
        return rows, buffer.getvalue()

    def test_missing_node_yields_zero_rows(self):
        old_text = "香川大典"
        tasker = _FakeTasker([old_text, None], reuse_stale_after=0)

        first, first_out = self._probe(tasker)
        self.assertEqual([row["text"] for row in first], [old_text],
                         "第一帧 ROI 内能读到文字，应命中 1 条")

        second, second_out = self._probe(tasker)
        self.assertEqual([row["text"] for row in second], [],
                         "本帧 ROI 内没有文字，必须 0 条；实际复用了上一帧：%r" % (
                             [row["text"] for row in second],))
        self.assertNotIn(old_text, second_out, "本帧输出里不许出现上一帧的文字")
        self.assertIn("本帧无识别结果", second_out, "取不到节点时要打印「本帧无识别结果」")
        self.assertNotEqual(tasker.posted_names[0], tasker.posted_names[1],
                            "每帧必须用唯一节点名，否则 latest_node 缓存必然串帧")

    def test_node_not_from_this_task_is_rejected(self):
        old_text = "香川大典"
        tasker = _FakeTasker([old_text, None], reuse_stale_after=1)

        self._probe(tasker)
        second, second_out = self._probe(tasker)
        self.assertEqual([row["text"] for row in second], [],
                         "取到的节点不属于本次 post_task 时，必须按 0 条处理")
        self.assertIn("串结果", second_out, "判为串结果时要打印告警")


class P154RealFrameTests(unittest.TestCase):
    def test_second_frame_is_zero(self):
        if TARGET is None:
            self.skipTest("导入 tools/ocr_screenshot.py 失败（需要 maa 包可导入）：%r"
                          % (IMPORT_ERROR,))

        missing = [str(p) for p in (HIT_FRAME, MISS_FRAME) if not p.is_file()]
        if missing:
            reason = "缺现成帧，跳过真跑用例（可用 P154_HIT_FRAME / P154_MISS_FRAME 指定）：%s" % (
                "；".join(missing),)
            print(reason)
            self.skipTest(reason)

        temp = Path(os.environ["TEMP"])
        temp.mkdir(parents=True, exist_ok=True)
        try:
            TARGET.Tasker.set_log_dir(temp / "maa-log")
            hit_image, miss_image = TARGET.read_png(HIT_FRAME), TARGET.read_png(MISS_FRAME)
            tasker, controller = TARGET.build_tasker(hit_image)
        except (SystemExit, Exception) as exc:  # maa 二进制/资源加载失败 ⇒ 跳过
            reason = "maa 不可用（%r），跳过真跑用例" % (exc,)
            print(reason)
            self.skipTest(reason)

        seen = {}
        for path, image in ((HIT_FRAME, hit_image), (MISS_FRAME, miss_image)):
            controller.set_image(image)
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                rows = TARGET.probe(tasker, image, list(ROI))
            seen[path.name] = ([row["text"] for row in rows], buffer.getvalue())

        hit_texts, _ = seen[HIT_FRAME.name]
        miss_texts, miss_out = seen[MISS_FRAME.name]
        self.assertTrue(hit_texts, "命中帧 ROI=%r 里应当读到文字，实际 0 条（帧或 ROI 变了？）" % (ROI,))
        self.assertEqual(miss_texts, [],
                         "第二帧 ROI 内没有文字，必须 0 条；实际复用了上一帧：%r" % (miss_texts,))
        for text in hit_texts:
            self.assertNotIn(text, miss_out, "第二帧输出里不许出现第一帧的文字")
        self.assertIn("本帧无识别结果", miss_out, "取不到节点时要打印「本帧无识别结果」")


if __name__ == "__main__":
    unittest.main()
