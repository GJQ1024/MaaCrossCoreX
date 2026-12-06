# -*- coding: utf-8 -*-
"""诊断包导出动作：把 shell 里「导出诊断包」任务接到 tools/export_diagnostics.py。

要点：导出逻辑只有一份实现（tools/export_diagnostics.py 的 export()），
本模块只做「取工程根 → 调 export() → 写日志/阶段记录」，不复制任何收集或脱敏逻辑。
失败只记日志并返回 False，不抛异常到壳上。
"""

import importlib.util
import logging
import sys
from pathlib import Path

import diag
from maa.context import Context
from maa.custom_action import CustomAction

log = logging.getLogger("laa.diagnose_export")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_EXPORTER_PATH = PROJECT_ROOT / "tools" / "export_diagnostics.py"
_MODULE_NAME = "mccx_export_diagnostics"

_exporter = None


def load_exporter():
    """加载 tools/export_diagnostics.py（同一进程只执行一次）。"""
    global _exporter
    if _exporter is not None:
        return _exporter
    if not _EXPORTER_PATH.is_file():
        raise FileNotFoundError("缺少导出脚本：%s" % _EXPORTER_PATH)
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, str(_EXPORTER_PATH))
    if spec is None or spec.loader is None:
        raise ImportError("无法加载导出脚本：%s" % _EXPORTER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    _exporter = module
    return module


class ExportDiagnosticsAction(CustomAction):
    """导出诊断包：行为只读原始日志，唯一副作用是写出一个 zip。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = getattr(argv, "custom_action_param", None) or {}
        frames = param.get("frames")
        max_mb = param.get("max_mb")
        try:
            exporter = load_exporter()
            result = exporter.export(
                app_dir=PROJECT_ROOT,
                frames=exporter.DEFAULT_FRAMES if frames is None else int(frames),
                max_mb=exporter.DEFAULT_MAX_MB if max_mb is None else float(max_mb),
            )
        except Exception as exc:  # 任何异常都只记日志，不冒泡到壳
            log.error("诊断包导出失败：%s: %s", type(exc).__name__, exc)
            diag.notify("诊断包导出失败：%s" % exc, level="err")
            return False

        zip_path = result["zip_path"]
        log.info(
            "诊断包已生成：%s（%.2f MB，%d 个文件，缺失 %d 项，丢弃 %d 项）",
            zip_path,
            result["zip_mb"],
            len(result["entries"]),
            len(result["missing"]),
            len(result["dropped"]),
        )
        diag.stage("导出诊断包", detail="%s（%.2f MB）" % (zip_path, result["zip_mb"]))
        diag.notify("诊断包已生成：%s" % zip_path, level="success")
        return True
