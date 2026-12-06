# -*- coding: utf-8 -*-
"""Run the registered build-ticket Custom Recognition against an explicit static PNG.

No ADB controller is created. Every input method raises, and the probe task uses
DoNothing. Optional --wrong-amount writes a clearly synthetic image copy for a
negative amount-gate check; it is not represented as a real UI screenshot.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "agent"))

from maa.controller import CustomController  # noqa: E402
from maa.resource import Resource  # noqa: E402
from maa.tasker import Tasker  # noqa: E402

from ocr_screenshot import read_png  # noqa: E402


class StaticNoInputController(CustomController):
    def __init__(self, image):
        self.image = image
        self.input_attempts = []
        super().__init__()

    def connect(self): return True
    def request_uuid(self): return "static-build-ticket-probe"
    def start_app(self, _intent): return True
    def stop_app(self, _intent): return True
    def screencap(self): return self.image

    def _forbid(self, name, *args):
        self.input_attempts.append((name, args))
        raise AssertionError("static probe attempted controller input: %s" % name)

    def click(self, *args): return self._forbid("click", *args)
    def swipe(self, *args): return self._forbid("swipe", *args)
    def touch_down(self, *args): return self._forbid("touch_down", *args)
    def touch_move(self, *args): return self._forbid("touch_move", *args)
    def touch_up(self, *args): return self._forbid("touch_up", *args)
    def click_key(self, *args): return self._forbid("click_key", *args)
    def input_text(self, *args): return self._forbid("input_text", *args)
    def key_down(self, *args): return self._forbid("key_down", *args)
    def key_up(self, *args): return self._forbid("key_up", *args)


def load_recognition():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_infra_order_callback_probe", ROOT / "agent" / "infra_order.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.InfraBuildTicketRecognition()


def run_case(image_path: Path, amount: int):
    image = read_png(image_path)
    if amount < 0:
        import numpy as np
        image = np.array(image, copy=True)
        h, w = image.shape[:2]
        # Synthetic negative: erase both amount regions, retaining icons/buttons.
        sx, sy = w / 1280.0, h / 720.0
        for icon in ([638, 438, 72, 79], [1091, 134, 72, 79]):
            x, y, iw, ih = icon
            rx, ry, rw, rh = (int(round(v * s)) for v, s in zip((x - 117, y + 133, 119, 29), (sx, sy, sx, sy)))
            image[max(0, ry):min(h, ry + rh), max(0, rx):min(w, rx + rw)] = 0
    controller = StaticNoInputController(image)
    resource = Resource()
    with tempfile.TemporaryDirectory(prefix="mccx-build-ticket-bundle-") as temp_dir:
        bundle = Path(temp_dir) / "resource"
        shutil.copytree(ROOT / "assets" / "resource", bundle)
        if not resource.post_bundle(bundle).wait().succeeded:
            raise RuntimeError("current assets/resource bundle failed to load")
        recognition = load_recognition()
        if not resource.register_custom_recognition("infra_build_ticket", recognition):
            raise RuntimeError("register_custom_recognition(infra_build_ticket) failed")
        if not controller.post_connection().wait().succeeded:
            raise RuntimeError("static controller connection failed")
        tasker = Tasker()
        if not tasker.bind(resource, controller) or not tasker.inited:
            raise RuntimeError("Tasker bind/init failed")
        node = "BuildTicketCallbackProbe_%d_%s" % (amount, image_path.stem)
        override = {node: {
            "recognition": "Custom",
            "custom_recognition": "infra_build_ticket",
            "custom_recognition_param": {"amount": max(amount, 0)},
            "action": "DoNothing",
            "timeout": 0,
        }}
        job = tasker.post_task(node, override).wait()
        detail = tasker.get_task_detail(node) if hasattr(tasker, "get_task_detail") else None
        latest = tasker.get_latest_node(node) if hasattr(tasker, "get_latest_node") else None
        result = {
            "input": str(image_path),
            "synthetic_negative": amount < 0,
            "amount": amount,
            "job_succeeded": bool(getattr(job, "succeeded", False)),
            "job_status": str(getattr(job, "status", "")),
            "detail_available": detail is not None,
            "node_available": latest is not None,
            "node_name": getattr(latest, "name", None),
            "node_box": getattr(latest, "recognition", None),
            "input_attempts": controller.input_attempts,
        }
        print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
        if controller.input_attempts:
            raise AssertionError("controller input was attempted")
        tasker.post_stop().wait()
        return 0 if job.succeeded else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("image", type=Path, help="explicit local PNG; no implicit device fallback")
    parser.add_argument("--amount", type=int, default=10)
    parser.add_argument("--wrong-amount", action="store_true", help="synthetic negative: erase amount regions")
    args = parser.parse_args()
    if not args.image.is_file():
        parser.error("image path does not exist: %s" % args.image)
    if args.wrong_amount:
        return run_case(args.image.resolve(), -args.amount)
    if args.amount not in (6, 8, 10, 16, 18):
        parser.error("amount must be one of 6, 8, 10, 16, 18")
    return run_case(args.image.resolve(), args.amount)


if __name__ == "__main__":
    raise SystemExit(main())
