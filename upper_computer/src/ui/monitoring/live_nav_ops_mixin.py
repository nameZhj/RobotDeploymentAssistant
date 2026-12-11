# @file: src/ui/monitoring/live_nav_ops_mixin.py
# @brief: Streamlined field navigation ops (auto/manual relocalization, click-to-go toggle, and SSE telemetry sync) for PerformanceMonitorPage.
# @exports: LiveNavOpsMixin

from __future__ import annotations

import math
import time
from typing import Any, Dict, Optional, Tuple

from src.core.diag_logger import log_diag_event
from src.core.event_bus import StudioEvent
from src.network.fleet_selection_store import get_fleet_selection_store
from src.network.robot_fleet_registry import get_fleet_registry
from src.persistence.pcd_grid_generator import is_world_point_blocked
from src.ui.common.async_task import TaskHandle, run_in_background
from src.ui.design_system.u_dialog import show_alert_dialog, show_confirm_dialog
from src.ui.mapping.nav_relocalize_helper import evaluate_nav_alert, extract_track_fallback_pose


class LiveNavOpsMixin:
    """Provides automatic relocalization, 2D click-to-go navigation, and live SSE pose sync on PerformanceMonitorPage."""

    def _init_live_nav_ops(self) -> None:
        self._last_nav_alert_key: str = ""
        self._last_nav_tid: str = ""
        self._last_ensure_loc_mono: Dict[str, float] = {}
        self.refresh_nav_targets()
        self._refresh_map_level_tf()
        self._sync_live_nav_overlay_from_store()

    def _refresh_map_level_tf(self) -> None:
        self.state.get_map_stage_transform()

    def refresh_nav_targets(self) -> None:
        if not hasattr(self, "nav_target_sel"):
            return
        prev_pair = self._active_nav_target_and_ip()
        cur_ip = prev_pair[1]
        reg = get_fleet_registry()
        robots = reg.get_robots()
        sel_ids = set(get_fleet_selection_store().get_selected_ids()) if robots else None
        reg_ips = reg.get_ip_map()
        candidates: list[Tuple[str, str, str]] = []
        seen: set[str] = set()
        for tr in self.state.tracks:
            tid = str(tr.target_id or "").strip().upper()
            ip = reg_ips.get(tid) or str(tr.robot_ip or "").strip()
            if tid:
                seen.add(tid)
                candidates.append((f"{tr.name} [{tid}]", tid, ip))
        for r in robots:
            tid, ip = str(r.get("id") or "").strip().upper(), str(r.get("ip") or "").strip()
            if tid and ip and tid not in seen:
                seen.add(tid)
                candidates.append((f"G1-{tid} [{tid}]", tid, ip))
        filtered = [c for c in candidates if sel_ids is None or c[1] in sel_ids] or candidates
        self.nav_target_sel.blockSignals(True)
        self.nav_target_sel.clear()
        for label, tid, ip in filtered:
            self.nav_target_sel.addItem(label, (tid, ip))
        if cur_ip:
            for idx in range(self.nav_target_sel.count()):
                d = self.nav_target_sel.itemData(idx)
                if isinstance(d, tuple) and len(d) >= 2 and d[1] == cur_ip:
                    self.nav_target_sel.setCurrentIndex(idx)
                    break
        self.nav_target_sel.blockSignals(False)
        if self._active_nav_target_and_ip() != prev_pair:
            self.sync_live_nav_stream()

    def _active_nav_target_and_ip(self) -> Tuple[str, str]:
        if hasattr(self, "nav_target_sel"):
            d = self.nav_target_sel.current_data()
            if isinstance(d, tuple) and len(d) >= 2 and d[1]:
                return str(d[0] or "A").upper(), str(d[1]).strip()
        store = get_fleet_selection_store()
        sel = set(store.get_selected_ids()) if store.get_robots() else None
        tr = next((t for t in self.state.tracks if t.robot_ip and (sel is None or t.target_id.strip().upper() in sel)), None) or next((t for t in self.state.tracks if t.robot_ip), None)
        return (tr.target_id.upper(), tr.robot_ip.strip()) if tr else ("A", "")

    def _active_nav_target_ip(self) -> str:
        return self._active_nav_target_and_ip()[1]

    def sync_live_nav_stream(self) -> None:
        tid, _ = self._active_nav_target_and_ip()
        if getattr(self, "_last_nav_tid", "") and tid != self._last_nav_tid:
            self.map2d._live_nav.active_goal = None
        self._last_nav_tid = tid
        self._sync_live_nav_overlay_from_store()

    def _ensure_live_localization_bg(self) -> None:
        if not self.isVisible():
            return
        live = self.state.live_poses.get_all_stage_poses(selected_only=False)
        robots = get_fleet_registry().get_robots()
        sel_ids = set(get_fleet_selection_store().get_selected_ids()) if robots else None
        cands: Dict[str, str] = {}
        for r in robots:
            tid, ip = str(r.get("id") or "").strip().upper(), str(r.get("ip") or "").strip()
            if tid and ip and (sel_ids is None or tid in sel_ids):
                cands[tid] = ip
        for tr in self.state.tracks:
            tid, ip = str(getattr(tr, "target_id", "") or "").strip().upper(), str(getattr(tr, "robot_ip", "") or "").strip()
            if tid and ip and tid not in cands and (sel_ids is None or tid in sel_ids):
                cands[tid] = ip
        now = time.monotonic()
        throttle_map = getattr(self, "_last_ensure_loc_mono", None)
        if throttle_map is None:
            throttle_map = {}
            self._last_ensure_loc_mono = throttle_map
        for ip in sorted({ip for tid, ip in cands.items() if tid not in live}):
            if (now - throttle_map.get(ip, 0.0)) < 20.0:
                continue
            throttle_map[ip] = now
            run_in_background(lambda r_ip=ip: self.state.http_rpc.ensure_localization(r_ip, prepare_posture=False, allow_interrupt_mapping=False, wait_timeout_s=4.0, wait_for_planner=False))

    def _require_nav_ip(self, msg: str = "请先添加并选择机器人") -> str:
        ip = self._active_nav_target_ip()
        if not ip:
            self.state.notify(msg, "warn")
        return ip

    def _set_map_tool(self, tool: str) -> None:
        self.map2d.set_draw_mode(tool)
        if tool != "view":
            self.mode_switch.set_current("2D 地图")
            self.stage_stack.setCurrentIndex(1)
        if hasattr(self, "btn_tool_goal"):
            active_goal = tool == "set_nav_goal"
            self.btn_tool_goal.set_variant("primary" if active_goal else "default")
            self.btn_tool_goal.setText("取消指点" if active_goal else "指点前往")
        if hasattr(self, "btn_relocalize"):
            active_reloc = tool == "set_initialpose"
            self.btn_relocalize.set_variant("primary" if active_reloc else "default")
            self.btn_relocalize.setText("取消重定位" if active_reloc else "重定位")
        if tool == "set_initialpose":
            self.state.notify("请在 2D 地图点选机器人位置并拉出朝向线", "info")

    def _toggle_goal_tool(self) -> None:
        self._set_map_tool("view" if self.map2d.draw_mode == "set_nav_goal" else "set_nav_goal")

    def _toggle_relocalize_tool(self) -> None:
        self._set_map_tool("view" if self.map2d.draw_mode == "set_initialpose" else "set_initialpose")

    def _cmd_restart_localization(self) -> Optional[TaskHandle]:
        if getattr(self, "_show_state", "idle") != "idle":
            self.state.notify("演出进行中，请先停止演出后再重启定位", "warn"); return None
        tid, ip = self._active_nav_target_and_ip()
        if not ip:
            self.state.notify("请先添加并选择机器人", "warn"); return None
        self._set_map_tool("view"); self.state.live_poses.clear_nav_paths([tid]); self._sync_live_nav_overlay_from_store()
        self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {"ip": ip, "online": True, "has_pose": False, "locating": True})
        if hasattr(self, "log_box"):
            self.log_box.appendPlainText(f"[重启定位 {tid}@{ip}] 正在执行 sudo /opt/vsis_nav/navctl restart localization...")
        return run_in_background(
            lambda: self.state.http_rpc.navctl(ip, "restart localization", prepare_posture=False),
            on_done=lambda res, t=tid, h=ip: self._on_restart_localization_done(t, h, res),
            on_error=lambda err, t=tid, h=ip: self._on_restart_localization_err(t, h, err),
            busy_widgets=[self.btn_restart_loc], busy_text=f"正在重启 [{tid}] 定位服务...",
            notifier=self.state.notify, button_labels={self.btn_restart_loc: "重启中..."},
        )

    def _on_restart_localization_done(self, tid: str, ip: str, res: Any) -> None:
        data = res.data if isinstance(res.data, dict) else {}
        msg = str(data.get("message") or data.get("reason") or res.message or ("重启定位启动成功" if res.ok else "重启定位启动失败"))
        log_diag_event("UI_RESTART_LOC", f"[{tid}@{ip}] {msg}", ok=res.ok, status=res.status_code)
        if hasattr(self, "log_box"):
            self.log_box.appendPlainText(f"[重启定位 {tid}@{ip}] {'启动成功' if res.ok else '启动失败'}: {msg}")
        self.state.notify(f"[{tid}] {msg}", "ok" if res.ok else "danger")
        self._last_ensure_loc_mono.pop(ip, None)
        if res.ok and callable(getattr(self, "refresh_fleet_health", None)):
            self.refresh_fleet_health()
        self._sync_live_nav_overlay_from_store()

    def _on_restart_localization_err(self, tid: str, ip: str, err: str) -> None:
        brief = str(err or "未知错误").splitlines()[0]
        log_diag_event("UI_RESTART_LOC", f"[{tid}@{ip}] {brief}", ok=False)
        if hasattr(self, "log_box"):
            self.log_box.appendPlainText(f"[重启定位 {tid}@{ip}] 启动失败: {brief}")
        self.state.notify(f"[{tid}] 重启定位失败: {brief}", "danger")

    def _run_auto_relocalize(self) -> Optional[TaskHandle]:
        tid, ip = self._active_nav_target_and_ip()
        if not ip:
            self.state.notify("请先添加并选择机器人", "warn")
            return None
        fb = extract_track_fallback_pose(self.state.tracks, ip)
        if fb is not None:
            rx, ry, ryaw = self.state.stage_pose_to_ros(fb["x"], fb["y"], fb["yaw"], target_id=tid)
            fb = {"x": rx, "y": ry, "yaw": ryaw}
        return run_in_background(
            lambda: self.state.http_rpc.relocalize(ip, mode="auto", fallback_pose=fb, allow_restart=True),
            on_done=self._on_auto_relocalize_done,
            busy_widgets=[self.btn_relocalize],
            busy_text="正在自动重定位...",
            notifier=self.state.notify,
            button_labels={self.btn_relocalize: "重定位中..."},
        )

    def _on_auto_relocalize_done(self, res) -> None:
        if res.ok:
            self._set_map_tool("view")
            self.state.notify("自动重定位完成", "ok")
            return
        if res.data.get("needs_manual") or res.status_code == 200:
            self._set_map_tool("set_initialpose")
            self.state.notify("自动定位未完成，请在 2D 地图按住拖拽设定机器人位置与朝向", "warn")
            return
        self.state.notify("重定位失败，请检查机器人连接", "warn")

    def _send_initialpose(self, x: float, y: float, yaw: float) -> Optional[TaskHandle]:
        tid, ip = self._active_nav_target_and_ip()
        if not ip:
            self.state.notify("请先添加并选择机器人", "warn")
            return None
        self._set_map_tool("view")
        rx, ry, ryaw = self.state.stage_pose_to_ros(x, y, yaw, target_id=tid)
        self.state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {"ip": ip, "online": True, "has_pose": False, "locating": True})

        def _bg():
            resp = self.state.http_rpc.relocalize(ip, mode="manual", x=rx, y=ry, yaw=ryaw, allow_restart=True)
            return self.state.http_rpc.set_initial_pose(ip, rx, ry, ryaw) if resp.status_code == 404 else resp

        return run_in_background(
            _bg,
            on_done=lambda res: self._on_manual_relocalize_done(x, y, yaw, res),
            busy_text="正在下发手动重定位...",
            notifier=self.state.notify,
        )

    def _on_manual_relocalize_done(self, x: float, y: float, yaw: float, res) -> None:
        if not res.ok and isinstance(res.data, dict) and res.data.get("needs_manual"):
            self._set_map_tool("set_initialpose")
        self.state.notify("初始位置已校准" if res.ok else "初始位置校准失败", "ok" if res.ok else "warn")

    def _send_nav_goal(self, x: float, y: float, yaw: float) -> Optional[TaskHandle]:
        grid_img = getattr(self.map2d, "_grid_img", None)
        ox, oy, res = getattr(self.map2d, "_grid_meta", (0.0, 0.0, 0.05))
        if is_world_point_blocked(grid_img, ox, oy, res, x, y, clearance_m=0.1):
            show_alert_dialog(self, "绘制点不合法", "目标点位于地图障碍物上或距离障碍物不足 0.1 米，已拒绝该路线，请重新选择空旷位置。", confirm_text="我知道了", tone="warn")
            self.state.notify("绘制点不合法：目标点位于障碍物或距离障碍物不足 0.1 米", "warn")
            return None

        tid, ip = self._active_nav_target_and_ip()
        if not ip:
            self.state.notify("请先添加并选择机器人", "warn")
            self._set_map_tool("view")
            return None

        prev_goal = self.map2d._live_nav.active_goal
        self.map2d.set_live_nav_overlay(pose=None, active_goal=(x, y, yaw))
        confirmed = show_confirm_dialog(self, "确认前往", "是否确认让机器人前往当前选定位置？", confirm_text="确认", cancel_text="取消", tone="info")
        if not confirmed:
            self.map2d._live_nav.active_goal = prev_goal; self.map2d.update(); return None

        rx, ry, ryaw = self.state.stage_pose_to_ros(x, y, yaw, target_id=tid)
        self._set_map_tool("view")
        return run_in_background(
            lambda: self.state.http_rpc.send_nav_goal(ip, rx, ry, ryaw),
            on_done=lambda r: self._on_nav_goal_done(x, y, yaw, r), busy_text="正在发送目标位置...", notifier=self.state.notify,
        )

    def _on_nav_goal_done(self, x: float, y: float, yaw: float, res) -> None:
        log_diag_event("UI_NAV_GOAL", f"({x:.2f},{y:.2f}): {res.message}", ok=res.ok, status=res.status_code)
        if res.ok:
            self.map2d.set_live_nav_overlay(pose=None, active_goal=(x, y, yaw))
        else:
            self.map2d._live_nav.active_goal = None
            self.map2d.update()
        self.state.notify("机器人已前往目标位置" if res.ok else "发送目标位置失败，请检查网络连接", "ok" if res.ok else "warn")

    def _sync_live_nav_overlay_from_store(self) -> None:
        tid, _ = self._active_nav_target_and_ip()
        ov = self.state.live_poses.get_stage_nav_overlay(tid, tf=self.state.get_map_stage_transform())
        gpath = ov["global_path"]
        self.map2d._live_nav.pose = None
        self.map2d._live_nav.global_path = gpath
        self.map2d._live_nav.scan_xy = ov["scan_xy"]
        self.viewport._live_pose = None
        self.viewport._live_path = gpath
        rs = ov["robot_state"] if isinstance(ov["robot_state"], dict) else {}
        _tone, _badge_txt, clear_goal, alert_msg = evaluate_nav_alert(rs)
        if clear_goal:
            self.map2d._live_nav.active_goal = None
        (self.viewport if self.stage_stack.currentIndex() == 0 else self.map2d).update()
        if alert_msg and alert_msg != self._last_nav_alert_key:
            self._last_nav_alert_key = alert_msg
            self.state.notify(alert_msg, "warn")
        elif not alert_msg:
            self._last_nav_alert_key = ""
