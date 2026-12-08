# @file: src/core/diag_logger.py
# @brief: Rotating structured diagnostic logger for upper-computer mapping, navigation, and HTTP control.
# @exports: get_diag_log_path, set_diag_log_listener, log_diag_event

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from src.core.paths import get_paths

_LOGGER_NAME = "upper_computer.diag"
_BOUND_PATH: str = ""
_LISTENER: Optional[Callable[[str, str, Dict[str, Any]], None]] = None


def get_diag_log_path() -> Path:
    """Return canonical rotating diagnostic log path under .agent_workspace/runtime/logs."""
    return get_paths().logs_dir / "upper_control_diag.log"


def _ensure_logger() -> logging.Logger:
    global _BOUND_PATH
    path = get_diag_log_path().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    path_s = str(path)
    if _BOUND_PATH != path_s or not logger.handlers:
        for h in list(logger.handlers):
            logger.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass
        handler = RotatingFileHandler(path_s, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
        _BOUND_PATH = path_s
    return logger


def set_diag_log_listener(listener: Optional[Callable[[str, str, Dict[str, Any]], None]]) -> None:
    """Register optional structured event sink for automated cloud log reporting."""
    global _LISTENER
    _LISTENER = listener


def log_diag_event(category: str, message: str, **fields: Any) -> None:
    """Append one compact structured line to the upper-computer diagnostic log file."""
    if _LISTENER is not None:
        try:
            _LISTENER(category, message, dict(fields))
        except Exception:
            pass
    logger = _ensure_logger()
    parts = [f"{k}={v!r}" if isinstance(v, (dict, list)) else f"{k}={v}" for k, v in fields.items() if v is not None and v != ""]
    line = f"[{category}] {message}" + (" | " + " ".join(parts) if parts else "")
    if fields.get("ok") is False or fields.get("level") == "WARN":
        logger.warning(line)
    else:
        logger.info(line)
