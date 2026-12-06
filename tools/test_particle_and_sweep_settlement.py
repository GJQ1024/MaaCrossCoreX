#!/usr/bin/env python3
"""P-285 离线回归测试：通用扫荡结算误命中弹窗标题 & 创生微粒 0 票死锁双门拦截。

实机证据：
- dist/B/debug/on_error/2026.12.05-12.47.55.938_扫荡结束.png（创生微粒 0 票打开扫荡弹窗，红字 -1，右下票数数量：0）
- dist/B/debug/on_error/2026.12.05-12.31.22.771_每日探索_按体力计算次数.png（正常有体力扫荡弹窗，白字 0）
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

SWEEP_JSON = ROOT / "assets" / "resource" / "pipeline" / "base" / "通用-扫荡.json"
PARTICLE_JSON = ROOT / "assets" / "resource" / "pipeline" / "base" / "创生微粒刷取.json"

SHOT_1247 = (
    ROOT
    / "dist"
    / "B"
    / "debug"
    / "on_error"
    / "2026.12.05-12.47.55.938_扫荡结束.png"
)
SHOT_1231 = (
    ROOT
    / "dist"
    / "B"
    / "debug"
    / "on_error"
    / "2026.12.05-12.31.22.771_每日探索_按体力计算次数.png"
)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _resolve_win_x64_native_dir() -> Path | None:
    candidates = [
        ROOT / "dist" / "B" / "runtimes" / "win-x64" / "native",
        ROOT / "dist" / "B" / "python" / "Lib" / "site-packages" / "maa" / "bin",
        ROOT / "deps" / "bin",
        ROOT / "install" / "runtimes" / "win-x64" / "native",
    ]
    for cand in candidates:
        if (cand / "MaaFramework.dll").is_file():
            return cand
    return None


def _resolve_bundle_resource_dir() -> Path | None:
    candidates = [
        ROOT / "dist" / "B" / "resource",
        ROOT / "assets" / "resource",
        ROOT / "install" / "resource",
    ]
    for cand in candidates:
        if (cand / "model" / "ocr").is_dir():
            return cand
    return None


class _MaaPostRecoHarness:
    """用 MaaFW Tasker + ImageController(CustomController) 对单帧截图跑真实 post_recognition。"""

    def __init__(self, native_dir: Path, resource_dir: Path, initial_img):
        os.environ["MAAFW_BINARY_PATH"] = str(native_dir)
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(native_dir))

        import ocr_screenshot as oc
        from maa.library import Library
        from maa.pipeline import JColorMatch, JOCR, JRecognitionType
        from maa.resource import Resource
        from maa.tasker import Tasker

        self.JRecognitionType = JRecognitionType
        self.JOCR = JOCR
        self.JColorMatch = JColorMatch

        Library.open(native_dir)
        log_dir = ROOT / ".tmp" / "test-particle-and-sweep-maa-log"
        log_dir.mkdir(parents=True, exist_ok=True)
        Tasker.set_log_dir(log_dir)

        self.resource = Resource()
        if not self.resource.post_bundle(resource_dir).wait().succeeded:
            raise RuntimeError(f"Resource.post_bundle failed: {resource_dir}")

        self.controller = oc.ImageController(initial_img)
        if not self.controller.post_connection().wait().succeeded:
            raise RuntimeError("ImageController.post_connection failed")

        self.tasker = Tasker()
        if not (self.tasker.bind(self.resource, self.controller) and self.tasker.inited):
            raise RuntimeError("Tasker.bind failed")

    def run_node_recognition(self, node: dict, img):
        rec = node["recognition"]
        rtype = rec["type"] if isinstance(rec, dict) else rec
        param = dict(rec.get("param") or {}) if isinstance(rec, dict) else {}

        self.controller.set_image(img)
        if rtype == "OCR":
            expected = param.get("expected", [])
            if isinstance(expected, str):
                expected = [expected]
            roi = tuple(param.get("roi", (0, 0, 0, 0)))
            roi_offset = tuple(param.get("roi_offset", (0, 0, 0, 0)))
            threshold = float(param.get("threshold", 0.3))
            jparam = self.JOCR(
                expected=list(expected),
                roi=roi,
                roi_offset=roi_offset,
                threshold=threshold,
                only_rec=bool(param.get("only_rec", False)),
            )
            job = self.tasker.post_recognition(
                self.JRecognitionType.OCR, jparam, img
            ).wait()
        elif rtype == "ColorMatch":
            lower = param["lower"]
            upper = param["upper"]
            if lower and isinstance(lower[0], int):
                lower = [list(lower)]
            if upper and isinstance(upper[0], int):
                upper = [list(upper)]
            roi = tuple(param.get("roi", (0, 0, 0, 0)))
            roi_offset = tuple(param.get("roi_offset", (0, 0, 0, 0)))
            jparam = self.JColorMatch(
                lower=lower,
                upper=upper,
                roi=roi,
                roi_offset=roi_offset,
                method=int(param.get("method", 4)),
                count=int(param.get("count", 1)),
                connected=bool(param.get("connected", False)),
            )
            job = self.tasker.post_recognition(
                self.JRecognitionType.ColorMatch, jparam, img
            ).wait()
        else:
            raise ValueError(f"Unsupported recognition type in test: {rtype}")

        td = job.get()
        if not td or not td.nodes:
            raise RuntimeError(f"Empty task detail for {rtype}")
        return td.nodes[-1].recognition


class ParticleAndSweepSettlementStaticTest(unittest.TestCase):
    """JSON 语法、节点结构契约与 check_antipatterns 门禁校验。"""

    def setUp(self) -> None:
        self.sweep = _load_json(SWEEP_JSON)
        self.particle = _load_json(PARTICLE_JSON)

    def test_sweep_settlement_nodes_tightened_against_dialog_header(self) -> None:
        for node_name in ("扫荡成功", "扫荡成功-检查"):
            with self.subTest(node=node_name):
                self.assertIn(node_name, self.sweep)
                node = self.sweep[node_name]
                self.assertEqual(node["recognition"]["type"], "OCR")
                param = node["recognition"]["param"]
                self.assertEqual(param["roi"], [5, 2, 530, 118])
                self.assertEqual(param["expected"], ["扫荡成功", "扫荡成坊"])
                self.assertEqual(node["action"]["type"], "Click")

    def test_particle_zero_ticket_first_gate_tightened_roi_and_expected(self) -> None:
        node = self.particle["创生微粒_票数为0结束"]
        self.assertEqual(node["recognition"]["type"], "OCR")
        param = node["recognition"]["param"]
        self.assertEqual(param["roi"], [1100, 550, 150, 45])
        self.assertEqual(
            param["expected"],
            ["票数数量：0", "票数数量:0", "数量：0", "数量:0"],
        )
        self.assertEqual(param.get("threshold"), 0.2)
        self.assertEqual(node["next"], ["创生微粒_完成后返回主界面"])

    def test_particle_dialog_no_ticket_fallback_gate_wired_before_battle(self) -> None:
        click_sweep = self.particle["创生微粒_点击扫荡"]
        self.assertEqual(
            click_sweep["next"],
            ["创生微粒_弹窗无票关闭", "开始战斗"],
        )

        self.assertIn("创生微粒_弹窗无票关闭", self.particle)
        guard = self.particle["创生微粒_弹窗无票关闭"]
        self.assertEqual(guard["recognition"]["type"], "ColorMatch")
        self.assertEqual(
            guard["recognition"]["param"],
            {
                "roi": [730, 545, 80, 40],
                "method": 4,
                "lower": [175, 40, 50],
                "upper": [225, 80, 90],
                "count": 15,
            },
        )
        self.assertEqual(
            guard["action"],
            {
                "type": "Click",
                "param": {"target_offset": [-660, -200, 0, 0]},
            },
        )
        self.assertEqual(guard["post_delay"], 1000)
        self.assertEqual(guard["next"], ["创生微粒_完成后返回主界面"])
        self.assertTrue(isinstance(guard.get("next_doc"), str) and guard["next_doc"])
        self.assertIn("position", guard.get("$__mpe_code", {}))

    def test_check_antipatterns_no_findings_for_modified_files(self) -> None:
        ci_dir = ROOT / "tools" / "ci"
        if str(ci_dir) not in sys.path:
            sys.path.insert(0, str(ci_dir))
        import check_antipatterns as ca

        report = ca.scan(ROOT)
        self.assertEqual(
            report["summary"]["errors"],
            [],
            f"JSON/文件扫描解析报错：{report['summary']['errors']}",
        )
        self.assertEqual(
            report["summary"]["by_rule"]["A"],
            0,
            f"不应出现规则 A 硬编码设备地址：{report['findings']}",
        )
        baseline, _ = ca._load_baseline(ROOT)
        target_files = {
            "assets/resource/pipeline/base/通用-扫荡.json",
            "assets/resource/pipeline/base/创生微粒刷取.json",
            "tools/test_particle_and_sweep_settlement.py",
            "assets/interface.json",
        }
        our_new_findings = [
            item
            for item in report["findings"]
            if ca._fingerprint(item) not in baseline
            and (
                item.get("file") in target_files
                or str(item.get("node") or "").startswith("创生微粒")
                or str(item.get("node") or "").startswith("扫荡成功")
            )
        ]
        self.assertEqual(
            our_new_findings,
            [],
            f"本次修改引入了新的反模式：{our_new_findings}",
        )


class ParticleAndSweepLiveFrameRecognitionTest(unittest.TestCase):
    """基于 2026-12-05 12:47 / 12:31 真机帧的 MaaFW post_recognition 离线回归断言。"""

    harness: _MaaPostRecoHarness | None = None
    img_1247 = None
    img_1231 = None
    skip_reason: str | None = None

    @classmethod
    def setUpClass(cls) -> None:
        if not SHOT_1247.is_file() or not SHOT_1231.is_file():
            cls.skip_reason = (
                f"实机截图不存在，跳过 post_recognition：{SHOT_1247} / {SHOT_1231}"
            )
            return
        native_dir = _resolve_win_x64_native_dir()
        resource_dir = _resolve_bundle_resource_dir()
        if native_dir is None or resource_dir is None:
            cls.skip_reason = (
                f"MaaFW 运行库或 OCR 模型目录缺失：native={native_dir}, resource={resource_dir}"
            )
            return
        try:
            import ocr_screenshot as oc

            cls.img_1247 = oc.read_png(SHOT_1247)
            cls.img_1231 = oc.read_png(SHOT_1231)
            cls.harness = _MaaPostRecoHarness(native_dir, resource_dir, cls.img_1247)
        except Exception as exc:  # pragma: no cover - 仅环境不具备时优雅降级
            cls.skip_reason = f"MaaFW Tasker 初始化失败，优雅跳过：{exc}"

    def setUp(self) -> None:
        if self.skip_reason:
            self.skipTest(self.skip_reason)
        self.sweep = _load_json(SWEEP_JSON)
        self.particle = _load_json(PARTICLE_JSON)

    def test_sweep_settlement_does_not_hit_sweep_dialog_header(self) -> None:
        assert self.harness is not None
        for node_name in ("扫荡成功", "扫荡成功-检查"):
            node = self.sweep[node_name]
            with self.subTest(node=node_name, frame="12:47_particle_0_ticket"):
                rec_1247 = self.harness.run_node_recognition(node, self.img_1247)
                self.assertFalse(
                    rec_1247.hit,
                    f"{node_name} 不应误命中 12:47 扫荡弹窗标题：{rec_1247.best_result}",
                )
            with self.subTest(node=node_name, frame="12:31_daily_explore"):
                rec_1231 = self.harness.run_node_recognition(node, self.img_1231)
                self.assertFalse(
                    rec_1231.hit,
                    f"{node_name} 不应误命中 12:31 扫荡弹窗标题：{rec_1231.best_result}",
                )

    def test_particle_zero_ticket_hits_on_1247_frame(self) -> None:
        assert self.harness is not None
        node = self.particle["创生微粒_票数为0结束"]
        rec = self.harness.run_node_recognition(node, self.img_1247)
        self.assertTrue(
            rec.hit,
            f"创生微粒_票数为0结束 应在 12:47 帧命中：{rec.all_results}",
        )

    def test_particle_dialog_red_minus_one_hits_1247_and_ignores_1231(self) -> None:
        assert self.harness is not None
        node = self.particle["创生微粒_弹窗无票关闭"]

        rec_1247 = self.harness.run_node_recognition(node, self.img_1247)
        self.assertTrue(
            rec_1247.hit,
            f"创生微粒_弹窗无票关闭 应在 12:47 红字 -1 帧命中：{rec_1247.all_results}",
        )

        rec_1231 = self.harness.run_node_recognition(node, self.img_1231)
        self.assertFalse(
            rec_1231.hit,
            f"创生微粒_弹窗无票关闭 不应在 12:31 正常白字 0 帧误命中：{rec_1231.all_results}",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
