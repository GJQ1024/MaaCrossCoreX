"""Offline guards for the creation-particle entry click retry."""

from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "创生微粒刷取.json"


class CreationParticlePipelineTests(unittest.TestCase):
    def test_core_development_click_has_single_retry(self):
        data = json.loads(PIPELINE.read_text(encoding="utf-8"))
        node = data["创生微粒_点击核心开发"]
        retry = data["创生微粒_点击核心开发_重试"]
        self.assertEqual(node["on_error"], ["创生微粒_点击核心开发_重试"])
        self.assertEqual(retry["next"], ["创生微粒_选择超维跃升"])
        self.assertEqual(retry["on_error"], ["创生微粒_入口点击失败"])


if __name__ == "__main__":
    unittest.main()
