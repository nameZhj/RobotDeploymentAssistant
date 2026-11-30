# @file: src/ui/common/__init__.py
# @brief: Shared UI infrastructure: background task runner and 500ms-delayed blocking progress dialog keeping blocking I/O safe.
# @exports: BackgroundTaskRunner, BusyProgressDialog, TaskHandle, get_task_runner, run_in_background, wait_for_all_tasks

from src.ui.common.async_task import (
    BackgroundTaskRunner,
    TaskHandle,
    get_task_runner,
    run_in_background,
    wait_for_all_tasks,
)
from src.ui.common.busy_progress_dialog import BusyProgressDialog

__all__ = [
    "BackgroundTaskRunner",
    "BusyProgressDialog",
    "TaskHandle",
    "get_task_runner",
    "run_in_background",
    "wait_for_all_tasks",
]
