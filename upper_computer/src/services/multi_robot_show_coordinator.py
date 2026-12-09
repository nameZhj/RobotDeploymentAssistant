# @file: src/services/multi_robot_show_coordinator.py
# @brief: Push+poll 6-12+ robot show coordinator driving clock-synced waves, cross-robot handoff barriers, and peer fault aborts.
# @exports: MultiRobotShowCoordinator

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from src.core.event_bus import StudioEvent, Subscription
from src.network.clock_sync_service import get_clock_sync_service
from src.protocol.receipt_bus import get_receipt_bus
from src.protocol.robot_http_client import RobotHttpClient
from src.services.show_dag_compiler import BarrierGateSpec, CompiledMultiRobotShow, CompiledRobotChain, compile_multi_robot_show

if TYPE_CHECKING:
    from src.services.studio_state_service import StudioStateService

_WAKE_EVENTS = frozenset({
    "BARRIER_WAITING", "STEP_COMPLETED", "CHAIN_COMPLETED",
    "TASK_ERROR", "CHAIN_ABORTED", "ROBOT_FAULT", "CHAIN_PAUSED", "CHAIN_RESUMED",
})


class MultiRobotShowCoordinator:
    """Orchestrates synchronized multi-robot waves and cross-robot DAG dependencies via push + 450ms status polling."""

    def __init__(self, state: StudioStateService) -> None:
        self.state = state
        self._lock = threading.RLock()
        self._stop_ev = threading.Event()
        self._wake_ev = threading.Event()
        self._paused: bool = False
        self._coord_thread: Optional[threading.Thread] = None
        self._active_show: Optional[CompiledMultiRobotShow] = None
        self._bus_sub: Optional[Subscription] = None
        self._clock_offsets: Dict[str, Tuple[float, bool, float]] = {}
        self._last_clock_sync_mono: float = 0.0

    def stop_session_only(self) -> None:
        """Stop background coordination thread and event subscription cleanly."""
        self._stop_ev.set()
        self._wake_ev.set()
        t = self._coord_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        sub = self._bus_sub
        self._bus_sub = None
        if sub is not None:
            self.state.bus.unsubscribe(sub.topic, sub.callback)
        with self._lock:
            self._coord_thread = None
            self._active_show = None
            self._paused = False

    def _on_telemetry_event(self, evt: object) -> None:
        if isinstance(evt, dict):
            payload = evt.get("payload")
            ev_name = str(payload.get("event") or "") if isinstance(payload, dict) else ""
            if ev_name in _WAKE_EVENTS:
                self._wake_ev.set()

    def launch_show(
        self,
        target_tracks: List[Any],
        resolve_ep_fn: Callable[[Any, Any], Tuple[str, int]],
        missing_ip_fn: Callable[[str], str],
        plan_id: str = "8001",
        run_id: str = "9001",
    ) -> List[Dict[str, Any]]:
        """Validate DAG, sync LAN clocks for sync waves, launch all robots, and start push+poll barrier loop."""
        self.stop_session_only()
        if not target_tracks:
            return []
        try:
            show = compile_multi_robot_show(self.state, target_tracks, resolve_ep_fn, plan_id=plan_id, run_id=run_id)
        except ValueError as ex:
            msg = str(ex)
            self.state.notify(msg, "warn")
            return [
                {"target_id": tr.target_id, "robot_ip": resolve_ep_fn(self.state, tr)[0], "ok": False, "status_code": 400, "message": msg}
                for tr in target_tracks
            ]

        missing = [c for c in show.chains.values() if not c.robot_ip]
        if missing:
            return [
                {"target_id": c.target_id, "robot_ip": c.robot_ip, "ok": False, "status_code": 0, "message": missing_ip_fn(c.target_id) if not c.robot_ip else "未启动（同伴未配置 IP）"}
                for c in show.chains.values()
            ]

        has_multi_sync = any(g.mode == "sync_wave" and len(g.participants) > 1 for g in show.gates.values())
        self._clock_offsets.clear()
        if has_multi_sync:
            sync_targets = [(c.target_id, c.robot_ip, c.robot_port) for c in show.chains.values()]
            samples = get_clock_sync_service().ensure_synced_multi(sync_targets, max_age_s=20.0)
            for tid, smp in samples.items():
                self._clock_offsets[tid] = (float(smp.offset_ms), bool(smp.supported and smp.health in ("SYNCED", "DEGRADED")), float(smp.min_rtt_ms))
            self._last_clock_sync_mono = time.monotonic()

        def _launch_one(chain: CompiledRobotChain) -> Dict[str, Any]:
            cb_url = self.state.callback_listener.callback_url_for(chain.robot_ip)
            client = RobotHttpClient(timeout_s=45.0)
            res = client.launch_task_chain(
                chain.robot_ip, chain.target_id, chain.payload, run_id=run_id, callback_url=cb_url, auto_barrier=False, port=chain.robot_port,
            )
            if res.status_code == 404:
                up = client.upload_task_chain(chain.robot_ip, chain.target_id, chain.payload, port=chain.robot_port)
                if not up.ok:
                    return {"target_id": chain.target_id, "robot_ip": chain.robot_ip, "ok": False, "status_code": up.status_code, "message": up.message}
                res = client.start_task_chain(chain.robot_ip, run_id, callback_url=cb_url, port=chain.robot_port)
            return {"target_id": chain.target_id, "robot_ip": chain.robot_ip, "ok": res.ok, "status_code": res.status_code, "message": res.message}

        chains_list = list(show.chains.values())
        with ThreadPoolExecutor(max_workers=min(32, max(1, len(chains_list)))) as pool:
            results = list(pool.map(_launch_one, chains_list))

        failed = [r for r in results if not r.get("ok")]
        if failed:
            succeeded = [show.chains[r["target_id"]] for r in results if r.get("ok") and r["target_id"] in show.chains]
            if succeeded:
                self._abort_chains_parallel(succeeded, reason="PEER_LAUNCH_FAILED")
                for r in results:
                    if r.get("ok"):
                        r["ok"], r["status_code"], r["message"] = False, 409, "同伴启动失败，已自动回滚停止"
            return results

        self._stop_ev.clear()
        self._wake_ev.clear()
        self._paused = False
        with self._lock:
            self._active_show = show
        self._bus_sub = self.state.bus.subscribe(StudioEvent.ROBOT_TELEMETRY_UPDATED, self._on_telemetry_event)
        self._coord_thread = threading.Thread(target=self._coord_loop, args=(show,), daemon=True, name="MultiRobotCoordinator")
        self._coord_thread.start()
        return results

    def _abort_chains_parallel(self, chains: Iterable[CompiledRobotChain], reason: str) -> None:
        items = list(chains)
        if not items:
            return
        fast = RobotHttpClient(timeout_s=4.5)

        def _stop_one(c: CompiledRobotChain) -> None:
            if not c.robot_ip:
                return
            cb_url = self.state.callback_listener.callback_url_for(c.robot_ip)
            res = fast.stop_and_return_origin(c.robot_ip, None, callback_url=cb_url, port=c.robot_port, return_to_origin=False)
            if not res.ok:
                fast.send_stop(c.robot_ip, emergency=False, port=c.robot_port, timeout_override=2.0)

        with ThreadPoolExecutor(max_workers=min(32, len(items))) as pool:
            list(pool.map(_stop_one, items))

    def _release_gate_participants(
        self, show: CompiledMultiRobotShow, gate: BarrierGateSpec, need_ack: List[str], acked: Set[str], gate_exec_ms: Dict[str, int],
    ) -> None:
        fast = RobotHttpClient(timeout_s=2.5)
        exec_at_ms, max_late = 0, 0
        if gate.mode == "sync_wave" and len(gate.participants) > 1:
            if not acked and (time.monotonic() - self._last_clock_sync_mono) > 45.0:
                sync_targets = [(show.chains[p].target_id, show.chains[p].robot_ip, show.chains[p].robot_port) for p in gate.participants if p in show.chains]
                if sync_targets:
                    samples = get_clock_sync_service().ensure_synced_multi(sync_targets, max_age_s=15.0)
                    for tid_s, smp in samples.items():
                        self._clock_offsets[tid_s] = (float(smp.offset_ms), bool(smp.supported and smp.health in ("SYNCED", "DEGRADED")), float(smp.min_rtt_ms))
                    self._last_clock_sync_mono = time.monotonic()
            all_synced = all(self._clock_offsets.get(p, (0.0, False, 0.0))[1] for p in gate.participants)
            if all_synced and not acked:
                max_rtt = max((self._clock_offsets.get(p, (0.0, False, 30.0))[2] for p in gate.participants), default=30.0)
                lead_ms = max(250, min(900, int(max_rtt * 2.5 + 220 + max(0, len(gate.participants) - 6) * 20)))
                exec_at_ms = int(time.time() * 1000) + lead_ms; max_late = 600; gate_exec_ms[gate.barrier_id] = exec_at_ms
            elif all_synced:
                prev_ms = gate_exec_ms.get(gate.barrier_id, 0)
                if prev_ms > int(time.time() * 1000) + 50: exec_at_ms, max_late = prev_ms, 600

        def _send_one(tid: str) -> Tuple[str, bool]:
            c = show.chains[tid]
            off_ms, supported, _rtt = self._clock_offsets.get(tid, (0.0, False, 0.0))
            rel_ms = int(round(exec_at_ms + off_ms)) if (exec_at_ms > 0 and supported) else 0
            res = fast.barrier_task_chain(
                c.robot_ip, show.run_id, barrier_id=gate.barrier_id, release_ms=rel_ms, max_late_tolerance_ms=max_late, port=c.robot_port,
            )
            return tid, bool(res.ok)

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(need_ack)))) as pool:
            for tid, ok in pool.map(_send_one, need_ack):
                if ok:
                    acked.add(tid)

    def _emit_poll_terminal(self, show: CompiledMultiRobotShow, ev: str, reason: str = "") -> None:
        for tid in show.chains:
            if self.state.arbiter.get_state(tid).value == "CHOREO":
                self.state.arbiter.apply_command(tid, "STOP")
                self.state.bus.publish(StudioEvent.ROBOT_TELEMETRY_UPDATED, {"target_id": tid, "payload": {"event": ev, "reason": reason, "source": "coordinator_poll"}})

    def _coord_loop(self, show: CompiledMultiRobotShow) -> None:
        completed_nodes: Set[str] = set()
        status_by_robot: Dict[str, str] = {tid: "RUNNING" for tid in show.chains}
        waiting_by_robot: Dict[str, str] = {}
        fail_streak: Dict[str, int] = {tid: 0 for tid in show.chains}
        released_ack: Dict[str, Set[str]] = {bid: set() for bid in show.gates}
        gate_exec_ms: Dict[str, int] = {}
        fast = RobotHttpClient(timeout_s=1.5)

        with ThreadPoolExecutor(max_workers=min(32, max(1, len(show.chains)))) as poll_pool:
            while not self._stop_ev.is_set():
                pending_chains = [c for tid, c in show.chains.items() if status_by_robot.get(tid) != "COMPLETED"]
                if not pending_chains: break
                polled = list(poll_pool.map(lambda c: (c.target_id, fast.get_task_chain_status(c.robot_ip, port=c.robot_port)), pending_chains))

                fault_msg = ""
                for tid, resp in polled:
                    if not resp.ok or not isinstance(resp.data, dict):
                        fail_streak[tid] += 1
                        if fail_streak[tid] >= 7: fault_msg = f"机器人 [{tid}] 状态轮询连续超时失联，已触发安全联动停机"; break
                        continue
                    fail_streak[tid] = 0
                    st = resp.data.get("state") if isinstance(resp.data.get("state"), dict) else {}
                    r_status = str(st.get("status") or "").upper()
                    if r_status: status_by_robot[tid] = r_status
                    waiting_by_robot[tid] = str(st.get("waiting_barrier_id") or "").strip()
                    for nuid in st.get("completed_node_ids") or []:
                        if str(nuid).strip(): completed_nodes.add(str(nuid).strip())
                    if r_status == "COMPLETED": completed_nodes.update(show.chains[tid].node_uids)
                    if r_status == "ERROR" or resp.data.get("estop_locked") or resp.data.get("safety_locked"):
                        err_detail = str(st.get("last_error") or ("急停/安全锁定" if (resp.data.get("estop_locked") or resp.data.get("safety_locked")) else "执行异常"))
                        fault_msg = f"机器人 [{tid}] 异常中止 ({err_detail})，已联动停止全队"; break
                    if r_status in ("STOPPED", "IDLE") and not self._stop_ev.is_set():
                        fault_msg = f"机器人 [{tid}] 任务链意外停止 ({r_status})，已联动停止全队"; break

                if fault_msg and not self._stop_ev.is_set():
                    self._abort_chains_parallel([c for t, c in show.chains.items() if status_by_robot.get(t) != "COMPLETED"], reason="PEER_FAULT")
                    self._emit_poll_terminal(show, "CHAIN_ABORTED", fault_msg); self.state.notify(fault_msg, "danger")
                    get_receipt_bus().emit(robot_id="FLEET", category="SAFETY", level="ERROR", code="MULTI_SHOW_PEER_ABORT", message=fault_msg); break

                if all(status_by_robot.get(t) == "COMPLETED" for t in show.chains):
                    self._emit_poll_terminal(show, "CHAIN_COMPLETED"); break

                if not self._paused:
                    for bid, gate in show.gates.items():
                        acked = released_ack[bid]
                        if gate.participants <= acked or not (gate.required_completed_nodes <= completed_nodes): continue
                        if not all((p in acked) or (waiting_by_robot.get(p) == bid) for p in gate.participants): continue
                        need_ack = [p for p in gate.participants if p not in acked and waiting_by_robot.get(p) == bid]
                        if need_ack: self._release_gate_participants(show, gate, need_ack, acked, gate_exec_ms)

                self._wake_ev.wait(timeout=0.45); self._wake_ev.clear()

        self.stop_session_only()

    def _resolve_control_endpoints(self, target_tracks: List[Any], resolve_ep_fn: Any) -> List[Tuple[str, str, int]]:
        with self._lock:
            show = self._active_show
        if show is not None and show.chains:
            return [(c.target_id, c.robot_ip, c.robot_port) for c in show.chains.values()]
        return [(tr.target_id, *resolve_ep_fn(self.state, tr)) for tr in target_tracks]

    def pause_show(self, target_tracks: List[Any], resolve_ep_fn: Any, missing_ip_fn: Callable[[str], str]) -> List[Dict[str, Any]]:
        self._paused = True; self._wake_ev.set()
        eps = self._resolve_control_endpoints(target_tracks, resolve_ep_fn)
        if not eps: return []
        fast = RobotHttpClient(timeout_s=3.0)
        def _pause_one(ep: Tuple[str, str, int]) -> Dict[str, Any]:
            tid, ip, port = ep
            if not ip: return {"target_id": tid, "robot_ip": "", "ok": False, "status_code": 0, "message": missing_ip_fn(tid)}
            res = fast.pause_task_chain(ip, port=port)
            if res.status_code == 404: res = fast.send_stop(ip, emergency=False, port=port)
            return {"target_id": tid, "robot_ip": ip, "ok": res.ok, "status_code": res.status_code, "message": res.message}
        with ThreadPoolExecutor(max_workers=min(32, len(eps))) as pool:
            return list(pool.map(_pause_one, eps))

    def resume_show(self, target_tracks: List[Any], resolve_ep_fn: Any, missing_ip_fn: Callable[[str], str]) -> List[Dict[str, Any]]:
        eps = self._resolve_control_endpoints(target_tracks, resolve_ep_fn)
        if not eps: return []
        client = RobotHttpClient(timeout_s=15.0)
        def _resume_one(ep: Tuple[str, str, int]) -> Dict[str, Any]:
            tid, ip, port = ep
            if not ip: return {"target_id": tid, "robot_ip": "", "ok": False, "status_code": 0, "message": missing_ip_fn(tid)}
            res = client.resume_task_chain(ip, port=port)
            return {"target_id": tid, "robot_ip": ip, "ok": res.ok, "status_code": res.status_code, "message": res.message}
        with ThreadPoolExecutor(max_workers=min(32, len(eps))) as pool:
            results = list(pool.map(_resume_one, eps))
        if any(r.get("ok") for r in results):
            self._paused = False; self._wake_ev.set()
        return results
