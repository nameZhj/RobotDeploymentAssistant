# @file: src/core/crash_guard.py
# @brief: Process-wide native faulthandler & Python/threading uncaught-exception capture for field diagnostics.
# @exports: install_crash_guard

from __future__ import annotations

from datetime import datetime
import faulthandler
import logging
import sys
import threading
import traceback
from typing import Any, TextIO

from src.core.diag_logger import log_diag_event
from src.core.paths import get_paths

logger = logging.getLogger("CrashGuard")
_FAULT_FH: TextIO | None = None
_INSTALLED = False


def _flush_previous_native_crash(fault_path: Any) -> None:
    try:
        if not fault_path.exists():
            return
        lines = [ln for ln in fault_path.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.strip() and not ln.startswith("=== session start")]
        if not lines:
            return
        tail = "\n".join(lines)[-1800:]
        logger.critical("检测到上次运行残留崩溃栈 (%s):\n%s", fault_path, tail)
        first_line = next((ln.strip() for ln in lines if ln.strip()), "native crash")
        log_diag_event("CRASH", f"上次运行异常崩溃残留: {first_line[:160]}", ok=False, code="NATIVE_CRASH_PREV")
    except Exception:
        pass


def install_crash_guard() -> None:
    """Enable native faulthandler + sys/threading uncaught exception hooks idempotently."""
    global _FAULT_FH, _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True

    try:
        logs_dir = get_paths().logs_dir
        logs_dir.mkdir(parents=True, exist_ok=True)
        fault_path = logs_dir / "crash_faulthandler.log"
        _flush_previous_native_crash(fault_path)
        _FAULT_FH = open(fault_path, "w", encoding="utf-8", buffering=1)
        _FAULT_FH.write(f"=== session start {datetime.now().isoformat(timespec='seconds')} ===\n")
        _FAULT_FH.flush()
        faulthandler.enable(file=_FAULT_FH, all_threads=True)
    except Exception:
        logger.debug("启用 faulthandler 失败", exc_info=True)

    prev_sys_hook = sys.excepthook

    def _sys_hook(exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            prev_sys_hook(exc_type, exc_value, exc_tb)
            return
        tb_txt = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.critical("未捕获主线程异常:\n%s", tb_txt)
        try:
            log_diag_event("CRASH", f"未捕获异常: {exc_type.__name__}: {str(exc_value)[:140]}", ok=False, code="UNCAUGHT_EXCEPTION")
        except Exception:
            pass
        try:
            prev_sys_hook(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = _sys_hook

    if hasattr(threading, "excepthook"):
        prev_thr_hook = threading.excepthook

        def _thr_hook(args: Any) -> None:
            exc_type = getattr(args, "exc_type", Exception)
            if issubclass(exc_type, SystemExit):
                return
            exc_val = getattr(args, "exc_value", None)
            exc_tb = getattr(args, "exc_traceback", None)
            tname = getattr(getattr(args, "thread", None), "name", "worker")
            tb_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
            logger.critical("未捕获子线程异常 [%s]:\n%s", tname, tb_txt)
            try:
                log_diag_event("CRASH", f"子线程 {tname} 异常: {exc_type.__name__}: {str(exc_val)[:120]}", ok=False, code="THREAD_EXCEPTION")
            except Exception:
                pass
            try:
                prev_thr_hook(args)
            except Exception:
                pass

        threading.excepthook = _thr_hook
