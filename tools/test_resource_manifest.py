# -*- coding: utf-8 -*-
"""Offline tests for tools/resource_manifest.py."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("resource_manifest.py")
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ResourceManifestTest(unittest.TestCase):
    def _write_resource(
        self, root: Path, *, entry: str = "Demo_Entry"
    ) -> tuple[Path, Path, Path]:
        resource_dir = root / "assets" / "resource"
        pipeline_dir = resource_dir / "pipeline"
        image_dir = resource_dir / "image" / "templates"
        agent_dir = root / "agent"
        pipeline_dir.mkdir(parents=True)
        image_dir.mkdir(parents=True)
        agent_dir.mkdir(parents=True)

        interface = root / "assets" / "interface.json"
        interface.write_text(
            json.dumps(
                {"task": [{"name": "Demo", "entry": entry}]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (pipeline_dir / "demo.json").write_text(
            json.dumps(
                {
                    "Demo_Entry": {
                        "custom_action": "demo_action",
                        "custom_recognition": "demo_recognition",
                        "next": ["Demo_Next", "[JumpBack]Demo_Back"],
                        "on_error": "Demo_Error",
                        "template": "templates/demo.png",
                    },
                    "Demo_Back": {},
                    "Demo_Error": {},
                    "Demo_Next": {},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (image_dir / "demo.png").write_bytes(PNG_1X1)
        agent_main = agent_dir / "main.py"
        agent_main.write_text(
            "from maa.agent.agent_server import AgentServer\n"
            "class Action: pass\n"
            "class Recognition: pass\n"
            'AgentServer.custom_action("demo_action")(Action)\n'
            'AgentServer.custom_recognition("demo_recognition")(Recognition)\n',
            encoding="utf-8",
        )
        return resource_dir, interface, agent_main

    def _run(
        self, resource_dir: Path, interface: Path, agent_main: Path, *extra: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--resource",
                str(resource_dir),
                "--interface",
                str(interface),
                "--agent-main",
                str(agent_main),
                *extra,
            ],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_valid_resource_exits_zero_and_writes_manifest(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            resource_dir, interface, agent_main = self._write_resource(root)
            output = root / "manifest.json"
            result = self._run(
                resource_dir, interface, agent_main, "--output", str(output)
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(manifest["status"], "ok")
            self.assertEqual(manifest["tasks"][0]["entry_file"], "pipeline/demo.json")
            entry_node = next(
                node for node in manifest["nodes"] if node["name"] == "Demo_Entry"
            )
            self.assertEqual(entry_node["jump_back"], ["Demo_Back"])

    def test_valid_resource_stdout_is_deterministic(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            resource_dir, interface, agent_main = self._write_resource(root)
            first = self._run(resource_dir, interface, agent_main)
            second = self._run(resource_dir, interface, agent_main)

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(first.stdout, second.stdout)
            self.assertEqual(json.loads(first.stdout)["status"], "ok")

    def test_dangling_entry_exits_one(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            resource_dir, interface, agent_main = self._write_resource(
                root, entry="Missing_Entry"
            )
            result = self._run(resource_dir, interface, agent_main)

            self.assertEqual(result.returncode, 1)
            manifest = json.loads(result.stdout)
            self.assertTrue(
                any(error["kind"] == "task_entry" for error in manifest["errors"]),
                manifest["errors"],
            )

    def test_documented_order_chain_reference_is_allowed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            resource_dir, interface, agent_main = self._write_resource(root)
            order = resource_dir / "base" / "基建-订单库.json"
            order.parent.mkdir(parents=True, exist_ok=True)
            order.write_text(
                json.dumps({"Order": {"next": ["base_order_atomic"]}}, ensure_ascii=False),
                encoding="utf-8",
            )
            result = self._run(resource_dir, interface, agent_main)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["errors"], [])


if __name__ == "__main__":
    unittest.main()
