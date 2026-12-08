# @file: src/services/home_task_stream.py
# @brief: Thread-safe Qt signal emitter and daemon worker runner replacing Flask SSE task queues.
# @exports: QtTaskStreamEmitter, run_streaming_task

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Tuple, Union

from PySide6.QtCore import QObject, Signal

_logger = logging.getLogger(__name__)
StreamLogFn = Callable[[str, bool], None]
StreamWorkerFn = Callable[[StreamLogFn], Union[bool, Tuple[bool, str]]]


class QtTaskStreamEmitter(QObject):
    """Qt signal carrier marshaling worker log lines and completion safely onto the GUI thread."""

    lineReceived = Signal(str, str, bool)  # task_id, line_text, is_err
    taskFinished = Signal(str, bool, str)  # task_id, ok, summary


def run_streaming_task(
    task_prefix: str,
    worker_fn: StreamWorkerFn,
    emitter: QtTaskStreamEmitter,
) -> Tuple[str, threading.Thread]:
    """Run a streaming deployment task in a daemon thread and emit Qt signals until completion."""
    task_id = f"{task_prefix}_{int(time.time() * 1000)}"

    def _runner() -> None:
        ok = False
        summary = ""

        def _log_cb(line: str, is_err: bool = False) -> None:
            emitter.lineReceived.emit(task_id, str(line), bool(is_err))

        try:
            res = worker_fn(_log_cb)
            if isinstance(res, tuple) and len(res) >= 2:
                ok, summary = bool(res[0]), str(res[1] or "")
            else:
                ok = bool(res)
        except Exception as exc:
            _logger.exception("Streaming task %s crashed: %s", task_id, exc)
            summary = str(exc)
            emitter.lineReceived.emit(task_id, f"[ERROR] 任务执行异常: {exc}\n", True)
        finally:
            emitter.taskFinished.emit(task_id, ok, summary)

    thread = threading.Thread(target=_runner, daemon=True, name=f"Stream-{task_prefix}")
    thread.start()
    return task_id, thread
