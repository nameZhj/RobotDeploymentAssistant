# @file: src/task_chain/task_chain_state.py
# @brief: Thread-safe lower-computer task chain runtime state with monotonic state_seq and node completion tracking.
# @exports: TaskChainState

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List


@dataclass
class TaskChainState:
    status: str = "IDLE"
    plan_id: str = ""
    run_id: str = ""
    target_id: str = ""
    current_step_index: int = 0
    current_node_title: str = ""
    total_nodes: int = 0
    waiting_barrier_id: str = ""
    origin_pose: Dict[str, float] = field(default_factory=lambda: {"x": 0.0, "y": 0.0, "yaw": 0.0})
    last_error: str = ""
    sha256: str = ""
    saved_path: str = ""
    state_seq: int = 0
    active_node_id: str = ""
    completed_node_ids: List[str] = field(default_factory=list)
    failed_node_id: str = ""
    barrier_ready_ms: int = 0

    def bump(self) -> int:
        """Increment state_seq when any DAG-observable state transition occurs."""
        self.state_seq += 1
        return self.state_seq

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
