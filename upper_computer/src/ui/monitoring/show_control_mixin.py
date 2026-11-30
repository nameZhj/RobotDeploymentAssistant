# @file: src/ui/monitoring/show_control_mixin.py
# @brief: Streamlined 3-button show control (Start/Stop, Pause/Resume, Emergency, Health) mixed into PerformanceMonitorPage.
# @exports: ShowControlMixin

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.core.event_bus import StudioEvent
from src.protocol.robot_http_client import RobotHttpResponse
from src.protocol.timeline_lrmp_compiler import TimelineLrmpCompiler
from src.ui.common.async_task import TaskHandle, run_in_background


class ShowControlMixin:
    """One-click Start/Stop, Pause/Resume, Emergency Stop, and Fleet Status checks over Wi-Fi HTTP."""

    def _sync_show_buttons(self, state: str) -> None:
        self._show_state = state
        if state == "running":
            self.play_stop_b.setText("停止演出")
            self.play_stop_b.set_variant("default")
            self.play_stop_b.setEnabled(True)
            self.pause_resume_b.setText("暂停")
            self.pause_resume_b.set_variant("default")
            self.pause_resume_b.setEnabled(True)
        elif state == "paused":
            self.play_stop_b.setText("停止演出")
            self.play_stop_b.set_variant("default")
            self.play_stop_b.setEnabled(True)
            self.pause_resume_b.setText("继续")
            self.pause_resume_b.set_variant("primary")
            self.pause_resume_b.setEnabled(True)
        else:
            self._show_state = "idle"
            self.play_stop_b.setText("开始演出")
            self.play_stop_b.set_variant("primary")
            self.play_stop_b.setEnabled(True)
            self.pause_resume_b.setText("暂停")
            self.pause_resume_b.set_variant("default")
            self.pause_resume_b.setEnabled(False)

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
        for tr in self.state.tracks:
            tid = tr.target_id.upper()
            resp = results.get(tid)
            if resp is None:
                self._health_cache[tid] = "未配置"
            elif resp.ok:
                ok_cnt += 1
                ros_tag = "已定位" if resp.data.get("ros_master_reachable") else "待定位"
                faults = [f for f in (resp.data.get("active_faults") or []) if isinstance(f, dict)]
                if resp.data.get("safety_locked"):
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
        self.log_box.appendPlainText(f"[状态] 机群检测完成: {ok_cnt}/{len(self.state.tracks)} 台在线")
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
        plan = TimelineLrmpCompiler.compile_plan(self.state.tracks, self.state.blocks)
        self._active_run_id = plan.run_id
        for tr in self.state.tracks:
            res = self.state.arbiter.apply_command(tr.target_id, "PREP")
            if not res.allowed:
                self.state.notify(res.reason, "warn")
                self.log_box.appendPlainText(f"[DENY] {res.reason}")
                return None
        self._has_action_nodes = any(b.block_type == "action" and not b.is_ignored for b in self.state.blocks)
        self.phase_badge.setText("启动中...")
        self.phase_badge.set_tone("accent")
        return run_in_background(
            lambda: self.state.launch_show_chains_http(plan_id=plan.plan_id, run_id=plan.run_id),
            on_done=self._on_launch_done,
            on_error=lambda err: (self._sync_show_buttons("idle"), self.phase_badge.setText("启动失败"), self.state.notify("启动演出失败，请检查机器人连接", "warn")),
            busy_widgets=[self.play_stop_b, self.pause_resume_b],
            busy_text="正在准备并启动演出...",
            notifier=self.state.notify,
            button_labels={self.play_stop_b: "启动中..."},
        )

    def _on_launch_done(self, res_list: List[Dict[str, Any]]) -> None:
        for r in res_list:
            self.log_box.appendPlainText(f"[HTTP-LAUNCH {r['target_id']}@{r['robot_ip']}] {r['message']}")
            if not r.get("ok"):
                tid = str(r.get("target_id", ""))
                if tid:
                    self.state.arbiter.apply_command(tid, "STOP")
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
        if not self.state.tracks:
            return None
        return run_in_background(
            self.state.pause_show_chains_http,
            on_done=self._on_pause_done,
            on_error=lambda err: (self._sync_show_buttons("running"), self.state.notify(f"暂停失败: {err.splitlines()[0]}", "warn")),
            busy_widgets=[self.pause_resume_b],
            busy_text="正在暂停演出...",
            notifier=self.state.notify,
            button_labels={self.pause_resume_b: "暂停中..."},
        )

    def _on_pause_done(self, results: List[Dict[str, Any]]) -> None:
        for r in results:
            self.log_box.appendPlainText(f"[HTTP-PAUSE {r['target_id']}@{r['robot_ip']}] {r['message']}")
        ok_cnt = sum(1 for r in results if r.get("ok"))
        if ok_cnt > 0:
            self._sync_show_buttons("paused")
            self.phase_badge.setText("已暂停")
            self.phase_badge.set_tone("warn")
        else:
            self._sync_show_buttons("running")
        self._refresh_table()

    def _cmd_resume_show(self) -> Optional[TaskHandle]:
        if not self.state.tracks:
            return None
        return run_in_background(
            self.state.resume_show_chains_http,
            on_done=self._on_resume_done,
            on_error=lambda err: (self._sync_show_buttons("paused"), self.state.notify(f"继续失败: {err.splitlines()[0]}", "warn")),
            busy_widgets=[self.pause_resume_b],
            busy_text="正在继续演出...",
            notifier=self.state.notify,
            button_labels={self.pause_resume_b: "继续中..."},
        )

    def _on_resume_done(self, results: List[Dict[str, Any]]) -> None:
        for r in results:
            self.log_box.appendPlainText(f"[HTTP-RESUME {r['target_id']}@{r['robot_ip']}] {r['message']}")
        ok_cnt = sum(1 for r in results if r.get("ok"))
        if ok_cnt > 0:
            self._sync_show_buttons("running")
            self.phase_badge.setText("演出中")
            self.phase_badge.set_tone("ok")
        else:
            self._sync_show_buttons("paused")
        self._refresh_table()

    def _cmd_stop_show(self) -> Optional[TaskHandle]:
        self.playback.pause()
        for tr in self.state.tracks:
            self.state.arbiter.apply_command(tr.target_id, "STOP")
        self.phase_badge.setText("正在停止...")
        self.phase_badge.set_tone("neutral")
        return run_in_background(
            lambda: self.state.stop_all_robots_and_return_origin_http(return_to_origin=False),
            on_done=self._on_stop_done,
            on_error=lambda _err: self._on_stop_done([]),
            busy_widgets=[self.play_stop_b, self.pause_resume_b],
            busy_text="正在停止演出...",
            notifier=self.state.notify,
            button_labels={self.play_stop_b: "停止中..."},
        )

    def _on_stop_done(self, results: List[Dict[str, Any]]) -> None:
        for r in results:
            self.log_box.appendPlainText(f"[HTTP-STOP {r['target_id']}@{r['robot_ip']}] {r['message']}")
        self._sync_show_buttons("idle")
        self.phase_badge.setText("已停止")
        self.phase_badge.set_tone("neutral")
        self._refresh_table()

    def _cmd_emergency(self) -> Optional[TaskHandle]:
        self.playback.pause()
        self._sync_show_buttons("idle")
        self.phase_badge.setText("已急停")
        self.phase_badge.set_tone("danger")
        if not self.state.tracks:
            return None
        pending: List[Tuple[str, str, List[str]]] = [(tr.target_id, "EMERGENCY", []) for tr in self.state.tracks]
        return run_in_background(
            lambda: self.state.dispatch_targets_http(pending),
            on_done=self._on_emergency_done,
            busy_widgets=[self.emg_b],
            busy_text=f"正在向 {len(pending)} 台机器人发送急停...",
            notifier=self.state.notify,
            button_labels={self.emg_b: "急停中..."},
        )

    def _on_emergency_done(self, results: List[Dict[str, Any]]) -> None:
        for r in results:
            tid = str(r.get("target_id", ""))
            self.state.arbiter.apply_command(tid, "EMERGENCY")
            self.log_box.appendPlainText(f"[急停 {tid}@{r.get('robot_ip')}] -> {r.get('message', '')}")
        self._refresh_table()
