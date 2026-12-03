# @file: src/protocol/receipt_bus.py
# @brief: Process-wide thread-safe structured CommandReceipt ring buffer (2000 items) and pub/sub bus.
# @exports: CommandReceipt, CommandReceiptBus, get_receipt_bus

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional
import uuid


@dataclass(frozen=True)
class CommandReceipt:
    """Structured multi-robot command/safety/map execution receipt."""

    receipt_id: str
    request_id: str
    robot_id: str
    robot_uuid: str
    robot_ip: str
    category: str
    level: str
    code: str
    message: str
    progress: int = 100
    ts_ms: int = 0
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CommandReceiptBus:
    """Thread-safe bounded ring buffer + reactive observer bus for structured robot receipts."""

    def __init__(self, maxlen: int = 2000) -> None:
        self._lock = threading.RLock()
        self._items: Deque[CommandReceipt] = deque(maxlen=max(100, int(maxlen)))
        self._subscribers: List[Callable[[CommandReceipt], None]] = []

    def emit(
        self,
        *,
        robot_id: str = "",
        robot_uuid: str = "",
        robot_ip: str = "",
        category: str = "SYSTEM",
        level: str = "INFO",
        code: str = "OK",
        message: str = "",
        progress: int = 100,
        request_id: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> CommandReceipt:
        rec = CommandReceipt(
            receipt_id=f"rcpt_{uuid.uuid4().hex[:12]}",
            request_id=request_id or f"req_{uuid.uuid4().hex[:10]}",
            robot_id=str(robot_id or "").strip().upper(),
            robot_uuid=str(robot_uuid or "").strip(),
            robot_ip=str(robot_ip or "").strip(),
            category=str(category or "SYSTEM").strip().upper(),
            level=str(level or "INFO").strip().upper(),
            code=str(code or "OK").strip().upper(),
            message=str(message or "").strip(),
            progress=max(0, min(100, int(progress))),
            ts_ms=int(time.time() * 1000),
            details=dict(details or {}),
        )
        with self._lock:
            self._items.append(rec)
            cbs = list(self._subscribers)
        for cb in cbs:
            try:
                cb(rec)
            except Exception:
                pass
        return rec

    def recent(self, limit: int = 200, robot_id: str = "", level: str = "") -> List[Dict[str, Any]]:
        rid_f = str(robot_id or "").strip().upper()
        lvl_f = str(level or "").strip().upper()
        with self._lock:
            rows = list(self._items)
        if rid_f:
            rows = [r for r in rows if r.robot_id == rid_f]
        if lvl_f:
            rows = [r for r in rows if r.level == lvl_f]
        if limit > 0:
            rows = rows[-limit:]
        return [r.to_dict() for r in rows]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def subscribe(self, cb: Callable[[CommandReceipt], None]) -> None:
        with self._lock:
            if cb not in self._subscribers:
                self._subscribers.append(cb)

    def unsubscribe(self, cb: Callable[[CommandReceipt], None]) -> None:
        with self._lock:
            self._subscribers = [fn for fn in self._subscribers if fn is not cb]


_BUS_LOCK = threading.Lock()
_BUS: Optional[CommandReceiptBus] = None


def get_receipt_bus() -> CommandReceiptBus:
    """Return process-wide CommandReceiptBus singleton."""
    global _BUS
    with _BUS_LOCK:
        if _BUS is None:
            _BUS = CommandReceiptBus()
        return _BUS
