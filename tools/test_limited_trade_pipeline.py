"""Offline guards for the limited-trade no-item exit."""

from __future__ import annotations

import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIPELINE = ROOT / "assets" / "resource" / "pipeline" / "base" / "限时贸易.json"


class LimitedTradePipelineTests(unittest.TestCase):
    def test_item_probe_failure_returns_to_dispatch(self):
        data = json.loads(PIPELINE.read_text(encoding="utf-8"))
        node = data["Buy_something"]
        self.assertEqual(node["custom_recognition_param"], {"expected": "item"})
        self.assertEqual(node["on_error"], ["限时贸易_购买分派"])


if __name__ == "__main__":
    unittest.main()
