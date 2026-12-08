# @file: src/config/agent_logger.py
# @brief: Rotating structured diagnostic logger for lower-computer HTTP/UDP/ROS/navctl lifecycle.
# @exports: get_agent_logger, configure_agent_logger, set_agent_log_listener, log_agent_event

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Dict, Optional

_LOGGER_NAME = "lower_computer.agent"
_CURRENT_PATH: str = ""
_LISTENER: Optional[Callable[[str, str, Dict[str, Any]], None]] = None


def configure_agent_logger(log_path: Path) -> logging.Logger:
    """Bind the rotating diagnostic log file for the lower-computer agent."""
    global _CURRENT_PATH
    resolved = Path(log_path).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    target_str = str(resolved)
    if _CURRENT_PATH == target_str and logger.handlers:
        return logger

    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    handler = RotatingFileHandler(target_str, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(handler)
    _CURRENT_PATH = target_str
    return logger


def get_agent_logger() -> logging.Logger:
    """Return the shared lower-computer agent logger instance."""
    return logging.getLogger(_LOGGER_NAME)


def set_agent_log_listener(listener: Optional[Callable[[str, str, Dict[str, Any]], None]]) -> None:
    """Register optional structured event sink for digest/cloud reporting."""
    global _LISTENER
    _LISTENER = listener


def log_agent_event(category: str, message: str, **fields: Any) -> None:
    """Write one compact structured line to the lower-computer agent diagnostic log."""
    if _LISTENER is not None:
        try:
            _LISTENER(category, message, dict(fields))
        except Exception:
            pass
    logger = get_agent_logger()
    if not logger.handlers:
        return
    parts = [f"{k}={v!r}" if isinstance(v, (dict, list)) else f"{k}={v}" for k, v in fields.items() if v is not None and v != ""]
    line = f"[{category}] {message}" + (" | " + " ".join(parts) if parts else "")
    if fields.get("ok") is False or fields.get("level") == "WARN":
        logger.warning(line)
    else:
        logger.info(line)
