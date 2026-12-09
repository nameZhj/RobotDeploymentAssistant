# @file: src/ui/monitoring/show_control_mixin.py
# @brief: Streamlined 3-button show control (Start/Stop, Pause/Resume, Emergency, Health) mixed into PerformanceMonitorPage.
# @exports: ShowControlMixin

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.core.event_bus import StudioEvent
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.receipt_bus import get_receipt_bus
from src.protocol.robot_http_client import RobotHttpResponse
from src.protocol.teleop_bridge import dispatch_clear_estop_all, dispatch_global_estop_all
from src.protocol.timeline_lrmp_compiler import TimelineLrmpCompiler
from src.services.show_readiness_gate import evaluate_show_readiness
from src.services.task_chain_normalizer import ordered_track_chain
from src.ui.common.async_task import TaskHandle, run_in_background


class ShowControlMixin:
    """One-click Start/Stop, Pause/Resume, Emergency Stop, and Fleet Status checks over Wi-Fi HTTP."""

    def _physically_busy_tids(self) -> set[str]:
        busy: set[str] = set()
        for tr in self.state.tracks:
            tid = tr.target_id.strip().upper()
            rec = self.state.live_poses.get_record(tid)
            if rec is not None and rec.online and (str(rec.motion_state or "").upper() in ("DANCE", "DANCING", "NAV_ACTIVE") or bool(rec.active_dance)):
                busy.add(tid)
        return busy

    def _sync_show_buttons(self, state: str) -> None:
        self._show_state = state
        self.state.is_show_running = state in ("running", "paused")
        self.stop_b.setEnabled(True); self.stop_b.setText("停止演出")
        if state == "running":
            self.play_b.setText("演出中"); self.play_b.set_variant("default"); self.play_b.setEnabled(False)
            self.stop_b.set_variant("danger"); self.pause_resume_b.setText("暂停"); self.pause_resume_b.set_variant("default"); self.pause_resume_b.setEnabled(True)
        elif state == "paused":
            self.play_b.setText("已暂停"); self.play_b.set_variant("default"); self.play_b.setEnabled(False)
            self.stop_b.set_variant("danger"); self.pause_resume_b.setText("继续"); self.pause_resume_b.set_variant("primary"); self.pause_resume_b.setEnabled(True)
        else:
            self._show_state = "idle"; self._active_show_tids = set()
            busy = self._physically_busy_tids()
            self.play_b.setText("等待停机" if busy else "开始演出")
            self.play_b.set_variant("default" if busy else "primary"); self.play_b.setEnabled(not busy)
            self.stop_b.set_variant("danger" if busy else "default")
            self.pause_resume_b.setText("暂停"); self.pause_resume_b.set_variant("default"); self.pause_resume_b.setEnabled(False)

    # ------------------------------------------------------------------ fleet health
    def refresh_fleet_health(self) -> Optional[TaskHandle]:
        """Probe /api/v1/health on every configured track in parallel."""
        if not self.state.tracks:
            self.log_box.appendPlainText("[状态] 暂无机器人轨道")
            return None
        return run_in_background(
            self.state.fleet_health,
            on_done=self._on_fleet_health,
            busy_widgets=[self.ping_b],
            busy_text="正在刷新设备在线状态...",
            notifier=self.state.notify,
            button_labels={self.ping_b: "刷新中..."},
        )

    def _on_fleet_health(self, results: Dict[str, RobotHttpResponse]) -> None:
        ok_cnt = 0
        latest: Dict[str, Any] = {}
        for tr in self.state.tracks:
            tid = tr.target_id.upper()
            resp = results.get(tid)
            if resp is None:
                self._health_cache[tid] = "未配置"
            elif resp.ok:
                ok_cnt += 1
                data = resp.data if isinstance(resp.data, dict) else {}
                latest[tid] = data
                self.state.live_poses.update_from_health(tid, tr.robot_ip, data, publish=False)
                ros_tag = "已定位" if data.get("ros_master_reachable") else "待定位"
                faults = [f for f in (data.get("active_faults") or []) if isinstance(f, dict)]
                if data.get("safety_locked") or data.get("estop_locked"):
                    self._health_cache[tid] = "安全锁定"
                elif faults:
                    self._health_cache[tid] = "设备告警"
                else:
                    self._health_cache[tid] = f"在线 · {ros_tag}"
            else:
                self._health_cache[tid] = "离线"
            if tr.robot_ip:
                self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {
                    "ip": tr.robot_ip.strip(),
                    "online": bool(resp is not None and resp.ok),
                    "ros_available": bool(resp is not None and resp.ok and resp.data.get("ros_master_reachable")),
                    "robot_state": (resp.data if resp is not None and resp.ok and isinstance(resp.data, dict) else {}),
                })
        self._latest_health = latest
        self.log_box.appendPlainText(f"[状态] 机群检测完成: {ok_cnt}/{len(self.state.tracks)} 台在线")
        if hasattr(self, "_sync_lock_badge_recovery"):
            self._sync_lock_badge_recovery()
        self._refresh_table()

    # ------------------------------------------------------------------ show actions
    def _on_toggle_start_stop(self) -> Optional[TaskHandle]:
        return self._cmd_start_show() if self._show_state == "idle" else self._cmd_stop_show()

    def _on_toggle_pause_resume(self) -> Optional[TaskHandle]:
        if self._show_state == "running":
            return self._cmd_pause_show()
        if self._show_state == "paused":
            return self._cmd_resume_show()
        return None

    def _cmd_start_show(self) -> Optional[TaskHandle]:
        if not self.state.tracks:
            self.state.notify("暂无真实机器人轨道，请先添加机器人", "warn")
            return None
        busy_now = self._physically_busy_tids()
        if self._show_state != "idle" or busy_now:
            self.state.notify(f"机器人 [{','.join(sorted(busy_now))}] 仍在动作或导航中，请先点击「停止演出」待机后再开始", "warn")
            return None
        sel_ids = get_fleet_selection_store().get_selected_ids()
        gate = evaluate_show_readiness(self.state, selected_ids=sel_ids, health_map=None, block_trajectory_collisions=False)
        for w in gate["warnings"]:
            self.log_box.appendPlainText(f"[PRECHECK WARN] {w}")
        for c in gate.get("collision_warnings") or ():
            self.log_box.appendPlainText(f"[PRECHECK WARN] {c}")
        if not gate["ok"]:
            for b in gate["blockers"]:
                self.log_box.appendPlainText(f"[PRECHECK BLOCK] {b}")
            first_blocker = gate["blockers"][0]
            self.state.notify(first_blocker, "danger")
            get_receipt_bus().emit(robot_id="FLEET", category="SAFETY", level="WARN", code="SHOW_PRECHECK_BLOCKED", message=first_blocker)
            return None
        target_set = set(gate["target_ids"])
        target_tracks = [tr for tr in self.state.tracks if tr.target_id.strip().upper() in target_set and ordered_track_chain(self.state.blocks, tr.id or 0)]
        if not target_tracks:
            self.state.notify("所选机器人任务链均为空，请先拖入轨迹或动作节点", "warn"); return None
        self._active_show_tids = {tr.target_id.strip().upper() for tr in target_tracks}
        plan = TimelineLrmpCompiler.compile_plan(target_tracks, self.state.blocks)
        self._active_run_id = plan.run_id
        acquired: List[str] = []
        for tr in target_tracks:
            res = self.state.arbiter.apply_command(tr.target_id, "PREP")
            if not res.allowed:
                for prev_tid in acquired:
                    self.state.arbiter.apply_command(prev_tid, "STOP")
                self._active_show_tids = set()
                self.state.notify(res.reason, "warn")
                self.log_box.appendPlainText(f"[DENY] {res.reason}")
                return None
            acquired.append(tr.target_id)
        self._has_action_nodes = any(b.block_type == "action" and not b.is_ignored for b in self.state.blocks)
        self.phase_badge.setText("启动中...")
        self.phase_badge.set_tone("accent")
        return run_in_background(
            lambda: self.state.launch_show_chains_http(plan_id=plan.plan_id, run_id=plan.run_id),
            on_done=self._on_launch_done, on_error=lambda _err, acq=list(acquired): self._on_launch_error(acq),
            busy_widgets=[self.play_b, self.pause_resume_b], busy_text="正在准备并启动演出...",
            notifier=self.state.notify, button_labels={self.play_b: "启动中..."},
        )

    def _on_launch_error(self, acquired: List[str]) -> None:
        for tid in acquired:
            self.state.arbiter.apply_command(tid, "STOP")
        self._active_show_tids = set()
        self._sync_show_buttons("idle")
        self.phase_badge.setText("启动失败")
        self.state.notify("启动演出失败，请检查机器人连接", "warn")
        self._refresh_table()

    def _on_launch_done(self, res_list: List[Dict[str, Any]]) -> None:
        for r in res_list:
            self.log_box.appendPlainText(f"[HTTP-LAUNCH {r['target_id']}@{r['robot_ip']}] {r['message']}")
            if not r.get("ok"):
                tid = str(r.get("target_id", "")).strip().upper()
                if tid:
                    self.state.arbiter.apply_command(tid, "STOP")
                    getattr(self, "_active_show_tids", set()).discard(tid)
        ok_cnt = sum(1 for r in res_list if r.get("ok"))
        self.playback.pause()
        self._sync_live_3d_poses()
        if ok_cnt > 0:
            self._sync_show_buttons("running")
            self.phase_badge.setText(f"演出中 ({ok_cnt}/{len(res_list)})")
            self.phase_badge.set_tone("ok")
        else:
            self._sync_show_buttons("idle")
            err_msg = next((str(r.get("message") or "") for r in res_list if r.get("message")), "")
            self.phase_badge.setText("启动失败")
            self.phase_badge.set_tone("warn")
            self.state.notify(err_msg or "启动演出失败，请检查机器人连接", "warn")
        self._refresh_table()

    def _cmd_pause_show(self) -> Optional[TaskHandle]:
        if not self.state.tracks: return None
        return run_in_background(
            self.state.pause_show_chains_http, on_done=self._on_pause_done,
            on_error=lambda err: (self._sync_show_buttons("running"), self.state.notify(f"暂停失败: {err.splitlines()[0]}", "warn")),
            busy_widgets=[self.pause_resume_b], busy_text="正在暂停演出...",
            notifier=self.state.notify, button_labels={self.pause_resume_b: "暂停中..."},
        )

    def _on_pause_done(self, results: List[Dict[str, Any]]) -> None:
        for r in results: self.log_box.appendPlainText(f"[HTTP-PAUSE {r['target_id']}@{r['robot_ip']}] {r['message']}")
        if sum(1 for r in results if r.get("ok")) > 0:
            self._sync_show_buttons("paused"); self.phase_badge.setText("已暂停"); self.phase_badge.set_tone("warn")
            self.state.live_poses.clear_nav_paths(None); self._sync_live_nav_overlay_from_store()
        else:
            self._sync_show_buttons("running")
        self._refresh_table()

    def _cmd_resume_show(self) -> Optional[TaskHandle]:
        if not self.state.tracks: return None
        return run_in_background(
            self.state.resume_show_chains_http, on_done=self._on_resume_done,
            on_error=lambda err: (self._sync_show_buttons("paused"), self.state.notify(f"继续失败: {err.splitlines()[0]}", "warn")),
            busy_widgets=[self.pause_resume_b], busy_text="正在继续演出...",
            notifier=self.state.notify, button_labels={self.pause_resume_b: "继续中..."},
        )

    def _on_resume_done(self, results: List[Dict[str, Any]]) -> None:
        for r in results: self.log_box.appendPlainText(f"[HTTP-RESUME {r['target_id']}@{r['robot_ip']}] {r['message']}")
        if sum(1 for r in results if r.get("ok")) > 0:
            self._sync_show_buttons("running"); self.phase_badge.setText("演出中"); self.phase_badge.set_tone("ok")
        else:
            self._sync_show_buttons("paused")
        self._refresh_table()

    def _cmd_stop_show(self) -> Optional[TaskHandle]:
        self.playback.pause()
        busy_init = self._physically_busy_tids()
        stop_tids = set(getattr(self, "_active_show_tids", None) or ()) | set(get_fleet_selection_store().get_selected_ids()) | busy_init
        for tr in self.state.tracks:
            if not stop_tids or tr.target_id.strip().upper() in stop_tids: self.state.arbiter.apply_command(tr.target_id, "STOP")
        self._active_show_tids = set()
        self.state.live_poses.clear_nav_paths(stop_tids or None); self._sync_live_nav_overlay_from_store()
        self.phase_badge.setText("正在停止..."); self.phase_badge.set_tone("neutral")

        def _stop_bg() -> List[Dict[str, Any]]:
            res_list = self.state.stop_all_robots_and_return_origin_http(return_to_origin=False, target_ids=(stop_tids or None))
            need_soft = {str(r.get("target_id") or "").upper() for r in res_list if not r.get("ok")} | busy_init
            for tid in sorted(need_soft):
                ip, port = get_fleet_registry().resolve_endpoint(tid)
                if ip: self.state.http_rpc.send_stop(ip, emergency=False, port=port, timeout_override=2.0)
            return res_list

        return run_in_background(
            _stop_bg, on_done=self._on_stop_done, on_error=lambda _err: self._on_stop_done([]),
            busy_widgets=[self.stop_b, self.pause_resume_b], busy_text="正在停止演出...",
            notifier=self.state.notify, button_labels={self.stop_b: "停止中..."},
        )

    def _on_stop_done(self, results: List[Dict[str, Any]]) -> None:
        for r in results:
            self.log_box.appendPlainText(f"[HTTP-STOP {r['target_id']}@{r['robot_ip']}] {r['message']}")
        self._sync_show_buttons("idle")
        self.state.live_poses.clear_nav_paths(None); self._sync_live_nav_overlay_from_store()
        self.phase_badge.setText("已停止")
        self.phase_badge.set_tone("neutral")
        self._refresh_table()

    def _cmd_emergency(self) -> Optional[TaskHandle]:
        self.playback.pause()
        self._sync_show_buttons("idle")
        self.state.live_poses.clear_nav_paths(None); self._sync_live_nav_overlay_from_store()
        self.phase_badge.setText("已急停")
        self.phase_badge.set_tone("danger")
        for tr in self.state.tracks:
            self.state.arbiter.apply_command(tr.target_id, "EMERGENCY")
        return run_in_background(
            dispatch_global_estop_all, on_done=self._on_emergency_done,
            busy_widgets=[self.emg_b], busy_text="正在向全部在线机器人下发全局急停...",
            notifier=self.state.notify, button_labels={self.emg_b: "急停中..."},
        )

    def _cmd_clear_estop(self) -> Optional[TaskHandle]:
        def _done_clear(p: Dict[str, Any]) -> None:
            if p.get("ok"):
                for tr in self.state.tracks:
                    self.state.arbiter.apply_command(tr.target_id, "STOP")
            self.state.notify(f"复位急停：{p.get('ok_count', 0)}/{p.get('total_count', 0)} 台完成", "ok" if p.get("ok") else "danger")
            self.refresh_fleet_health()
        return run_in_background(
            dispatch_clear_estop_all, on_done=_done_clear,
            busy_widgets=[self.clear_emg_b], busy_text="正在解除全部在线机器人急停锁定...", notifier=self.state.notify,
        )

    def _on_emergency_done(self, payload: Any) -> None:
        rows = payload.get("results", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        for r in rows:
            tid = str(r.get("target") or r.get("target_id") or "")
            if tid:
                self.state.arbiter.apply_command(tid, "EMERGENCY")
            self.log_box.appendPlainText(f"[急停 {tid}@{r.get('robot_ip')}] -> {r.get('msg') or r.get('message', '')}")
        if isinstance(payload, dict) and payload.get("msg"):
            self.state.notify(f"全局急停：{payload['msg']}", "warn" if payload.get("ok") else "danger")
        self._refresh_table()
