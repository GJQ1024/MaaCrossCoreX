"""离线回归：pretask 的 MuMu 自动启动不能因为实例配置里的枚举名而崩（P-193）。

现场（2026-11-24 23:47，用户 dist/B 壳日志）：
    pretask failed: An error occurred trying to start process .../python/python.exe
补上嵌入式 Python 后再跑同一条命令，pretask 抛：
    ValueError: invalid literal for int() with base 10: 'Default'
    at ensure_mumu.py update_instance -> int(old.get("InputMethods") or 4)

根因：MFA 壳写回实例配置时把 AdbDevice.InputMethods / ScreencapMethods 写成**枚举名**
（"Default" / "EmulatorExtras"），而 ensure_mumu 旧实现假定是位掩码整数。前者被
_normalize_screencap 兜住了，后者没有，于是整条 pretask 以退出码 1 结束、任务队列当场中止。

本文件只读本地文件 + 临时目录，不连模拟器、不启 MuMu。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

import ensure_mumu  # noqa: E402

ALL_METHODS = 18446744073709551559


class CoerceInputMethodsTests(unittest.TestCase):
    """名字原样保留，数字/数字串转 int，空值退默认 4。"""

    def test_enum_name_is_kept(self):
        # 现场就是这样一份配置；保留名字，MFA 自己认得。
        self.assertEqual(ensure_mumu._coerce_input_methods("Default"), "Default")
        self.assertEqual(ensure_mumu._coerce_input_methods("All"), "All")

    def test_numeric_string_becomes_int(self):
        self.assertEqual(ensure_mumu._coerce_input_methods("4"), 4)

    def test_int_is_kept(self):
        self.assertEqual(ensure_mumu._coerce_input_methods(4), 4)
        self.assertEqual(ensure_mumu._coerce_input_methods(0), 0)

    def test_missing_or_bool_falls_back_to_default(self):
        self.assertEqual(ensure_mumu._coerce_input_methods(None), 4)
        self.assertEqual(ensure_mumu._coerce_input_methods(""), 4)
        self.assertEqual(ensure_mumu._coerce_input_methods(True), 4)


class UpdateInstanceTests(unittest.TestCase):
    """整条 update_instance 在真实现场配置上不许抛异常。"""

    def test_shell_written_instance_config_does_not_crash(self):
        instance = {
            "InstanceName": "default",
            "AdbDevice": {
                "Name": "JCZX-MuMuPlayer v5+",
                "AdbPath": "D:/Program Files/Netease/MuMu/nx_main/adb.exe",
                "AdbSerial": "127.0.0.1:16416",
                "ScreencapMethods": "EmulatorExtras",
                "InputMethods": "Default",
                "Config": "{}",
                "AgentPath": "./MaaAgentBinary",
            },
            "CurrentTasks": ["启动游戏<|||>启动_资源前"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "default.json"
            path.write_text(json.dumps(instance, ensure_ascii=False), encoding="utf-8")
            ensure_mumu.update_instance(path, instance, "adb", "127.0.0.1:16416", None, 1)
            saved = json.loads(path.read_text(encoding="utf-8"))
        device = saved["AdbDevice"]
        self.assertEqual(device["InputMethods"], "Default")
        self.assertEqual(device["ScreencapMethods"], ALL_METHODS)
        self.assertEqual(device["AdbSerial"], "127.0.0.1:16416")
        self.assertTrue(saved["RememberAdb"])
        self.assertTrue(saved["UseFingerprintMatching"])
        self.assertEqual(saved["CurrentTasks"], ["启动游戏<|||>启动_资源前"])

    def test_numeric_input_methods_still_work_and_64_is_widened(self):
        instance = {
            "AdbDevice": {"ScreencapMethods": 64, "InputMethods": 4},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "default.json"
            path.write_text("{}", encoding="utf-8")
            ensure_mumu.update_instance(path, instance, "adb", "emulator-5556", None, None)
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["AdbDevice"]["InputMethods"], 4)
        self.assertEqual(saved["AdbDevice"]["ScreencapMethods"], ALL_METHODS)


if __name__ == "__main__":
    unittest.main()
