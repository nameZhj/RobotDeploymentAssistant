# @file: src/task_chain/task_chain_executor.py
# @brief: Arrival-driven sequential task chain executor with one-click launch, auto-localization, pause/resume, and return-to-origin.
# @exports: TaskChainState, TaskChainExecutor

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from src.commands.control_arbiter import ControlArbiter
from src.commands.motion_command_executor import MotionCommandExecutor
from src.config.ros_env_config import RosEnvConfig
from src.ros_bridge.ros_topic_service_bridge import RosTopicServiceBridge
from src.task_chain.chain_barrier_gate import prepare_node_hardware, wait_barrier_and_release
from src.task_chain.chain_nav_runner import TaskChainState, execute_nav_node, wait_while_paused
from src.task_chain.webhook_dispatcher import WebhookDispatcher


class TaskChainExecutor:
    """Executes uploaded robot task chains with seamless auto-prep, pause/resume, and arrival waits."""

    def __init__(self, cfg: RosEnvConfig, arbiter: ControlArbiter, ros_bridge: RosTopicServiceBridge, motion_exec: MotionCommandExecutor, webhook: WebhookDispatcher, slam_tap: Optional[Any] = None) -> None:
        self.cfg, self.arbiter, self.ros_bridge, self.motion_exec, self.webhook, self.slam_tap = cfg, arbiter, ros_bridge, motion_exec, webhook, slam_tap
        self._lock, self._stop_event, self._pause_event = threading.Lock(), threading.Event(), threading.Event()
        self._barrier_cond = threading.Condition(self._lock)
        self._released_barriers: Dict[str, Tuple[int, int]] = {}
        self._auto_barrier: bool = False
        self._pre_pause_status: str = "RUNNING"
        self._worker: Optional[threading.Thread] = None
        self._nodes: List[Dict[str, Any]] = []
        self._callback_url, self._safety_coordinator = "", None
        self._ensure_loc_fn: Optional[Callable[[], Tuple[bool, str]]] = None
        self.state = TaskChainState()

    def set_safety_coordinator(self, coordinator: Any) -> None: self._safety_coordinator = coordinator
    def set_ensure_localization_hook(self, fn: Callable[[], Tuple[bool, str]]) -> None: self._ensure_loc_fn = fn
    def _clear_nav_path(self) -> None:
        if self.slam_tap is not None and hasattr(self.slam_tap, "clear_nav_path"): self.slam_tap.clear_nav_path()
    def _bind_callback_url(self, callback_url: str) -> str:
        cb = (callback_url or "").strip() or self._callback_url
        if cb:
            self._callback_url = cb
            if self._safety_coordinator is not None:
                self._safety_coordinator.set_callback_url(cb)
        return cb

    def _chain_needs_navigation(self) -> bool:
        return any(str(n.get("node_type") or n.get("type") or "trajectory").lower() == "trajectory" for n in self._nodes)

    def _ensure_localization_if_needed(self) -> Tuple[bool, str]:
        if self._ensure_loc_fn is not None:
            return self._ensure_loc_fn()
        return (True, "") if self.ros_bridge.is_ros_master_reachable() else (False, f"ROS Master ({self.cfg.ros_master_uri}) 不可达")

    def _state_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return self.state.to_dict()

    def _safety_lock_status(self) -> Tuple[bool, str]:
        return (True, "急停锁定生效 (ESTOP_LOCKED)") if self.arbiter.is_estop_locked else (self.arbiter.is_safety_locked, self.arbiter.safety_lock_reason)

    def upload_chain(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._worker is not None and self._worker.is_alive():
            raise RuntimeError("任务链正在运行，请先停止后再上传新任务链")
        target_id = str(payload.get("target_id") or payload.get("targetId") or "A").strip().upper()
        if "chain_nodes" not in payload and "taskChain" not in payload and isinstance(payload.get("robots"), list) and payload["robots"]:
            rb = next((r for r in payload["robots"] if str(r.get("target_id", "")).strip().upper() == target_id), payload["robots"][0])
            target_id = str(rb.get("target_id") or target_id).strip().upper()
            payload = {**payload, "chain_nodes": rb.get("chain_nodes", []), "origin_pose": rb.get("origin_pose", {})}
        nodes = payload.get("chain_nodes") or payload.get("taskChain") or []
        if not isinstance(nodes, list):
            raise ValueError("chain_nodes 必须为数组")
        origin = payload.get("origin_pose") or payload.get("originPose") or {"x": 0.0, "y": 0.0, "yaw": 0.0}
        plan_id = str(payload.get("plan_id") or payload.get("planId") or "8001")
        raw_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.cfg.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = self.cfg.cache_dir / f"chain_{target_id}_{plan_id}.json"
        cache_file.write_text(raw_bytes.decode("utf-8"), encoding="utf-8")
        with self._lock:
            self._nodes = list(nodes); self._released_barriers.clear(); self._pause_event.clear()
            self.state = TaskChainState(
                status="UPLOADED", plan_id=plan_id, target_id=target_id, total_nodes=len(nodes),
                origin_pose={"x": float(origin.get("x", 0.0)), "y": float(origin.get("y", 0.0)), "yaw": float(origin.get("yaw", 0.0))},
                sha256=hashlib.sha256(raw_bytes).hexdigest(), saved_path=str(cache_file), state_seq=1,
            )
        return self.state.to_dict()

    def prep_chain(self, run_id: str, callback_url: str = "") -> Dict[str, Any]:
        if self.arbiter.is_safety_locked:
            return {"ok": False, "status_code": 409, "message": f"安全联锁生效，禁止 PREP: {self.arbiter.safety_lock_reason}"}
        dec = self.arbiter.evaluate_and_apply("PREP")
        if not dec.allowed:
            return {"ok": False, "status_code": 409, "message": dec.reason}
        cb = self._bind_callback_url(callback_url)
        with self._lock:
            self.state.run_id, self.state.status = run_id, "PREPARING"; self._released_barriers.clear()
        if self._nodes and not self._chain_needs_navigation():
            with self._lock:
                self.state.status = "READY"
            self.webhook.emit(cb, "TASK_CHAIN_READY", self.state.to_dict())
            return {"ok": True, "status_code": 202, "message": "动作任务链已就绪（无需 ROS 导航）", "state": self.state.to_dict()}
        ok_loc, err_loc = self._ensure_localization_if_needed()
        if not ok_loc:
            self.arbiter.release_choreo_on_finish()
            with self._lock:
                self.state.status, self.state.last_error = "ERROR", err_loc
            return {"ok": False, "status_code": 503, "message": err_loc, "state": self.state.to_dict()}
        ok_g, err_g = self.motion_exec.ensure_gait_for_nav(allow_stand_from_passive=True)
        if not ok_g:
            self.arbiter.release_choreo_on_finish()
            with self._lock:
                self.state.status, self.state.last_error = "ERROR", err_g
            code = 503 if ("超时" in err_g or "未回复" in err_g or "socket" in err_g.lower()) else 409
            return {"ok": False, "status_code": code, "message": f"PREP 切换 GAIT 失败: {err_g}", "state": self.state.to_dict()}
        ox, oy, oyaw = self.state.origin_pose["x"], self.state.origin_pose["y"], self.state.origin_pose["yaw"]
        goal_res = self.ros_bridge.publish_nav_goal(ox, oy, oyaw)
        if not goal_res.get("ok"):
            self.arbiter.release_choreo_on_finish()
            with self._lock:
                self.state.status, self.state.last_error = "ERROR", str(goal_res.get("reason", "ROS 不可用"))
            return {"ok": False, "status_code": 503, "message": self.state.last_error, "state": self.state.to_dict()}
        with self._lock:
            self.state.status = "READY"
        self.webhook.emit(cb, "TASK_CHAIN_READY", self.state.to_dict())
        return {"ok": True, "status_code": 202, "message": "已就绪并下发初始定位导航", "state": self.state.to_dict()}

    def launch_chain(
        self, payload: Dict[str, Any], run_id: str, callback_url: str = "", auto_barrier: bool = True,
    ) -> Dict[str, Any]:
        """Atomically upload, auto-prepare localization if needed, and start execution in one call."""
        if self.arbiter.is_safety_locked:
            return {"ok": False, "status_code": 409, "message": f"安全联锁生效，禁止启动: {self.arbiter.safety_lock_reason}"}
        try:
            self.upload_chain(payload)
        except RuntimeError as ex:
            return {"ok": False, "status_code": 409, "message": str(ex)}
        except Exception as ex:
            return {"ok": False, "status_code": 400, "message": f"任务链格式错误: {ex}"}
        if self._chain_needs_navigation():
            ok_loc, err_loc = self._ensure_localization_if_needed()
            if not ok_loc:
                with self._lock:
                    self.state.status, self.state.last_error = "ERROR", err_loc
                return {"ok": False, "status_code": 503, "message": err_loc, "state": self.state.to_dict()}
        return self.start_chain(run_id, callback_url=callback_url, auto_barrier=auto_barrier)

    def start_chain(self, run_id: str, callback_url: str = "", auto_barrier: bool = False) -> Dict[str, Any]:
        if self.arbiter.is_safety_locked:
            return {"ok": False, "status_code": 409, "message": f"安全联锁生效，禁止启动任务链: {self.arbiter.safety_lock_reason}"}
        if self._worker is not None and self._worker.is_alive():
            return {"ok": False, "status_code": 409, "message": "任务链正在运行中"}
        if not self._nodes:
            return {"ok": False, "status_code": 400, "message": "尚未上传任何任务链节点"}
        if self.arbiter.state.value != "CHOREO":
            dec = self.arbiter.evaluate_and_apply("PREP")
            if not dec.allowed:
                return {"ok": False, "status_code": 409, "message": dec.reason}
        dec_play = self.arbiter.evaluate_and_apply("PLAY")
        if not dec_play.allowed:
            return {"ok": False, "status_code": 409, "message": dec_play.reason}
        self._bind_callback_url(callback_url)
        self._stop_event.clear(); self._pause_event.clear(); self._auto_barrier = bool(auto_barrier); self._pre_pause_status = "RUNNING"
        with self._lock:
            self.state.run_id, self.state.status, self.state.last_error, self.state.current_step_index = run_id, "RUNNING", "", 0
            self.state.active_node_id, self.state.completed_node_ids, self.state.failed_node_id, self.state.barrier_ready_ms = "", [], "", 0
            self.state.bump()
        self._worker = threading.Thread(target=self._run_chain_loop, daemon=True, name="TaskChainRunner")
        self._worker.start()
        return {"ok": True, "status_code": 202, "message": "演出任务链已启动", "state": self.state.to_dict()}

    def pause_chain(self) -> Dict[str, Any]:
        with self._lock:
            if self.state.status not in ("RUNNING", "WAITING_BARRIER", "PREPARING"):
                return {"ok": False, "status_code": 409, "message": "当前没有运行中的演出"}
            self._pre_pause_status = "WAITING_BARRIER" if self.state.waiting_barrier_id else "RUNNING"
            self._pause_event.set(); self.state.status = "PAUSED"; self.state.bump(); snap = self.state.to_dict()
        self.motion_exec.pause_motion_hold(); self.ros_bridge.cancel_planning(); self._clear_nav_path(); self.ros_bridge.stop_cmd_vel()
        self.webhook.emit_async(self._callback_url, "CHAIN_PAUSED", {"target_id": snap["target_id"], "state": snap}, urgent=True)
        return {"ok": True, "status_code": 200, "message": "演出已暂停", "state": snap}

    def resume_chain(self) -> Dict[str, Any]:
        if self.arbiter.is_estop_locked or self.arbiter.is_safety_locked:
            return {"ok": False, "status_code": 409, "message": f"安全/急停联锁生效，禁止继续: {self.arbiter.safety_lock_reason}"}
        with self._lock:
            if self.state.status != "PAUSED":
                return {"ok": False, "status_code": 409, "message": "当前未处于暂停状态"}
            self.state.status = "WAITING_BARRIER" if self.state.waiting_barrier_id else "RUNNING"
            self.state.bump(); self._pause_event.clear(); snap = self.state.to_dict()
        self.webhook.emit_async(self._callback_url, "CHAIN_RESUMED", {"target_id": snap["target_id"], "state": snap}, urgent=True)
        return {"ok": True, "status_code": 200, "message": "演出已继续", "state": snap}

    def release_barrier(self, run_id: str, barrier_id: str, release_ms: int = 0, max_late_ms: int = 0) -> Dict[str, Any]:
        dec = self.arbiter.evaluate_and_apply("BARRIER")
        if not dec.allowed: return {"ok": False, "status_code": 409, "message": dec.reason}
        bid = str(barrier_id).strip()
        with self._barrier_cond:
            if self.state.run_id and str(run_id) != str(self.state.run_id):
                return {"ok": False, "status_code": 409, "message": f"run_id 不匹配 ({run_id} != {self.state.run_id})"}
            self._released_barriers[bid] = (int(release_ms), max(0, int(max_late_ms)))
            if self.state.waiting_barrier_id == bid:
                self.state.waiting_barrier_id = ""
                if not self._pause_event.is_set(): self.state.status = "RUNNING"
            self.state.bump()
            self._barrier_cond.notify_all()
            snap = self.state.to_dict()
        self.webhook.emit_async(self._callback_url, "BARRIER_RELEASED", {"barrier_id": bid, "release_ms": int(release_ms), "state": snap}, urgent=True)
        return {"ok": True, "status_code": 200, "message": f"同步屏障 {bid} 已放行", "state": snap}

    def abort_running_chain(self, reason: str = "STOP", emit_terminal: bool = True) -> None:
        """Immediately signal and join any running chain worker (used by EMERGENCY/STOP/FAULT)."""
        self._stop_event.set(); self._pause_event.clear()
        self.motion_exec._send_udp("STOP", ack_timeout_s=0.15)
        with self._barrier_cond: self._barrier_cond.notify_all()
        worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread(): worker.join(timeout=1.5)
        with self._lock:
            aborted = self.state.status in ("RUNNING", "PAUSED", "WAITING_BARRIER", "PREPARING", "READY")
            if aborted: self.state.status, self.state.waiting_barrier_id, self.state.last_error = "STOPPED", "", reason
        self.arbiter.release_choreo_on_finish(); self._clear_nav_path()
        if emit_terminal and aborted:
            st = self.state.to_dict()
            self.webhook.emit_async(self._callback_url, "CHAIN_ABORTED", {"target_id": st["target_id"], "reason": reason, "state": st}, urgent=True)

    def stop_and_return_origin(self, origin_pose: Optional[Dict[str, Any]] = None, callback_url: str = "", return_to_origin: bool = False) -> Dict[str, Any]:
        self.abort_running_chain("STOP_RETURN_ORIGIN" if return_to_origin else "STOP", emit_terminal=False)
        cb = self._bind_callback_url(callback_url)
        with self._lock:
            if origin_pose: self.state.origin_pose = {k: float(origin_pose.get(k, 0.0)) for k in ("x", "y", "yaw")}
            ox, oy, oyaw = self.state.origin_pose["x"], self.state.origin_pose["y"], self.state.origin_pose["yaw"]
        stop_res, cancel_res, cmd_stop = self.motion_exec.execute("STOP"), self.ros_bridge.cancel_planning(), self.ros_bridge.stop_cmd_vel()
        self._clear_nav_path()
        ev_name, msg = "STOPPED_RETURNING_ORIGIN", "已停止演出"
        if not return_to_origin:
            goal_res: Dict[str, Any] = {"ok": False, "skipped": True, "reason": "原地停止"}
            st_name, title, err_s, ev_name, msg = "STOPPED", "已停止", "", "CHAIN_STOPPED", "已停止演出（原地驻停）"
        elif self.arbiter.is_estop_locked or self.arbiter.is_safety_locked:
            lock_msg = f"安全/急停联锁生效，仅停机未回原点: {self.arbiter.safety_lock_reason or 'ESTOP_LOCKED'}"
            goal_res, st_name, title, err_s, msg = {"ok": False, "skipped": True, "reason": lock_msg}, "STOPPED", "安全停机", lock_msg, "已停止演出（安全联锁仅停机）"
        elif not self.ros_bridge.is_ros_master_reachable():
            goal_res, st_name, title, err_s = {"ok": False, "skipped": True, "reason": "ROS 导航未运行，已停机"}, "STOPPED", "已停止", ""
        else:
            ok_g, err_g = self.motion_exec.ensure_gait_for_nav(allow_stand_from_passive=True)
            goal_res = self.ros_bridge.publish_nav_goal(ox, oy, oyaw) if ok_g else {"ok": False, "skipped": True, "reason": f"切换 GAIT 失败: {err_g}"}
            st_name = "RETURNING_TO_ORIGIN" if ok_g and goal_res.get("ok") else "STOPPED"
            title, err_s = ("返回原点" if ok_g else "返回原点失败"), ("" if goal_res.get("ok") else str(goal_res.get("reason", "")))
            if ok_g and goal_res.get("ok"): msg = "已停止演出并下发回到原点指令"
        with self._lock:
            self.state.status, self.state.current_step_index, self.state.current_node_title, self.state.waiting_barrier_id, self.state.last_error = st_name, 0, title, "", err_s
        self.arbiter.release_choreo_on_finish()
        self.webhook.emit(cb, ev_name, {"state": self.state.to_dict(), "cancel_result": cancel_res, "cmd_vel_stop": cmd_stop, "return_goal_result": goal_res})
        return {"ok": True, "status_code": 200, "message": msg, "cancel_result": cancel_res, "cmd_vel_stop": cmd_stop, "stop_result": stop_res.to_dict(), "return_goal_result": goal_res, "state": self.state.to_dict()}

    def _fail_step(self, idx: int, node_uid: str, title: str, err: str) -> None:
        self._clear_nav_path()
        with self._lock:
            self.state.status, self.state.last_error, self.state.failed_node_id = "ERROR", err, node_uid
            self.state.active_node_id = ""; self.state.bump(); snap = self.state.to_dict()
        self.webhook.emit_async(self._callback_url, "TASK_ERROR", {"step_index": idx, "node_id": node_uid, "title": title, "error": err, "state": snap}, urgent=True)

    def _run_chain_loop(self) -> None:
        try:
            for idx, node in enumerate(list(self._nodes), start=1):
                if self._stop_event.is_set() or not wait_while_paused(self._pause_event, self._stop_event): return
                title = str(node.get("title") or node.get("name") or f"Node_{idx}")
                ntype = str(node.get("node_type") or node.get("type") or "trajectory").lower()
                node_uid = str(node.get("node_id") or node.get("node_uid") or f"step_{idx}")
                bid = "" if self._auto_barrier else str(node.get("barrier_id") or ("1" if ntype == "barrier" else "")).strip()
                if bid:
                    ok_p, err_p = prepare_node_hardware(node, ntype, self.ros_bridge, self.motion_exec, self._ensure_localization_if_needed, self._stop_event, self.webhook, self._callback_url, self.state.target_id, self._state_snapshot, idx, title)
                    if self._stop_event.is_set(): return
                    if not ok_p: self._fail_step(idx, node_uid, title, err_p); return
                    ok_w, err_w = wait_barrier_and_release(bid, self._barrier_cond, self._released_barriers, self.state, self._stop_event, self._pause_event, self.webhook, self._callback_url)
                    if self._stop_event.is_set(): return
                    if not ok_w: self._fail_step(idx, node_uid, title, err_w); return
                with self._lock:
                    self.state.current_step_index, self.state.current_node_title, self.state.active_node_id = idx, title, node_uid
                    self.state.bump(); snap_start = self.state.to_dict()
                self.webhook.emit_async(self._callback_url, "STEP_STARTED", {"step_index": idx, "node_id": node_uid, "title": title, "node_type": ntype, "state": snap_start}, urgent=True)
                if ntype == "trajectory":
                    cleanup_fn = (lambda: self._safety_coordinator.suppress_nav_noise(5.0)) if self._safety_coordinator is not None else None
                    ok, err = execute_nav_node(self.cfg, self.ros_bridge, self.motion_exec, self.webhook, self._callback_url, self.state.target_id, self._state_snapshot, self._safety_lock_status, self._stop_event, self._pause_event, self._ensure_localization_if_needed, idx, title, node, slam_tap=self.slam_tap, on_nav_cleanup=cleanup_fn, pre_prepared=bool(bid))
                else:
                    ok, err = (True, "") if ntype == "barrier" else self.motion_exec.execute_chain_action({**node, "title": title} if not node.get("title") else node, self._stop_event)
                    if not ok and self._pause_event.is_set() and not self._stop_event.is_set():
                        if not wait_while_paused(self._pause_event, self._stop_event): return
                        ok, err = True, ""
                if self._stop_event.is_set(): return
                if not ok: self._fail_step(idx, node_uid, title, err); return
                with self._lock:
                    if node_uid not in self.state.completed_node_ids: self.state.completed_node_ids.append(node_uid)
                    self.state.active_node_id = ""; self.state.bump(); snap_done = self.state.to_dict()
                self.webhook.emit_async(self._callback_url, "STEP_COMPLETED", {"step_index": idx, "node_id": node_uid, "title": title, "node_type": ntype, "state": snap_done}, urgent=True)
            with self._lock:
                self.state.status = "COMPLETED"; self.state.active_node_id = ""; self.state.bump(); snap_all = self.state.to_dict()
            self.webhook.emit_async(self._callback_url, "CHAIN_COMPLETED", {"state": snap_all}, urgent=True)
        finally:
            self._pause_event.clear(); self._clear_nav_path(); self.arbiter.release_choreo_on_finish()
