# @file: src/ui/shell/global_status_monitor.py
# @brief: Unified silent fleet health/telemetry aggregator feeding real network & robot status into bottom-right UStatusBar.
# @exports: GlobalStatusMonitor, summarize_fleet_status

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, Tuple
from PySide6.QtCore import QObject, QTimer

from src.core.event_bus import StudioEvent
from src.protocol.robot_http_client import RobotHttpClient
from src.services.studio_state_service import StudioStateService
from src.ui.common.async_task import run_in_background
from src.ui.mapping.nav_relocalize_helper import format_motion_state_cn


def summarize_fleet_status(
    tracks: Iterable[Any],
    health_by_ip: Dict[str, Dict[str, Any]],
    telemetry_by_ip: Dict[str, Dict[str, Any]],
) -> Dict[str, str]:
    """Summarize fleet connection and robot operational status for UStatusBar."""
    track_list = list(tracks or [])
    if not track_list:
        return {"net_text": "未添加机器人", "net_tone": "neutral", "robot_text": "状态: 无设备", "robot_tone": "neutral"}

    ips = [str(getattr(tr, "robot_ip", "") or "").strip() for tr in track_list]
    valid_ips = [ip for ip in ips if ip]
    total = len(track_list)
    if not valid_ips:
        return {"net_text": "未配置网络", "net_tone": "neutral", "robot_text": "状态: 待配置", "robot_tone": "neutral"}

    online_states: list[Dict[str, Any]] = []
    online_cnt = 0
    probed_any = False
    for ip in valid_ips:
        h = health_by_ip.get(ip) or {}
        t = telemetry_by_ip.get(ip) or {}
        if h or t:
            probed_any = True
        is_on = bool(h.get("online", False) or t.get("online", False))
        if is_on:
            online_cnt += 1
            merged = dict(h)
            merged.update({k: v for k, v in t.items() if v is not None})
            online_states.append(merged)

    if online_cnt == 0:
        if not probed_any:
            return {"net_text": "连接检测中...", "net_tone": "neutral", "robot_text": "状态: 检测中", "robot_tone": "neutral"}
        return {"net_text": f"网络断开 (0/{total})", "net_tone": "danger", "robot_text": "状态: 离线", "robot_tone": "neutral"}

    net_text = f"已连接 ({online_cnt}/{total})" if online_cnt == total else f"部分在线 ({online_cnt}/{total})"
    net_tone = "ok" if online_cnt == total else "warn"

    robot_text, robot_tone = "状态: 在线待命", "ok"
    for info in online_states:
        rs = info.get("robot_state") if isinstance(info.get("robot_state"), dict) else {}
        if rs.get("safety_locked"):
            return {"net_text": net_text, "net_tone": net_tone, "robot_text": "状态: 安全锁定", "robot_tone": "danger"}
    for info in online_states:
        rs = info.get("robot_state") if isinstance(info.get("robot_state"), dict) else {}
        faults = rs.get("faults") or info.get("faults") or []
        if faults:
            return {"net_text": net_text, "net_tone": net_tone, "robot_text": "状态: 设备告警", "robot_tone": "warn"}

    ms_cn = ""
    for info in online_states:
        rs = info.get("robot_state") if isinstance(info.get("robot_state"), dict) else {}
        ms = str(rs.get("motion_state") or info.get("motion_state") or "").strip()
        if ms:
            ms_cn = format_motion_state_cn(ms, str(rs.get("active_dance") or "")) or "在线"
            break
    any_has_pose = any(info.get("has_pose") is True for info in online_states)
    any_locating = any(info.get("locating") is True or info.get("has_pose") is False for info in online_states)
    any_ros_ready = any(bool(info.get("ros_available")) for info in online_states)
    if any_has_pose or (not any_locating and any_ros_ready):
        loc = "已定位"
    elif any_locating:
        loc = "位置获取中"
        robot_tone = "warn"
    else:
        loc = ""
    if ms_cn and loc:
        robot_text = f"状态: {ms_cn} · {loc}"
    elif ms_cn:
        robot_text = f"状态: {ms_cn}"
    elif loc:
        robot_text = f"状态: {loc}"
    return {"net_text": net_text, "net_tone": net_tone, "robot_text": robot_text, "robot_tone": robot_tone}


class GlobalStatusMonitor(QObject):
    """Silent fleet status monitor pushing real network/robot status into UStatusBar."""

    def __init__(self, state: StudioStateService, statusbar, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._statusbar = statusbar
        self._health_by_ip: Dict[str, Dict[str, Any]] = {}
        self._telemetry_by_ip: Dict[str, Dict[str, Any]] = {}
        self._in_flight: bool = False

        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(self.poll_once)
        self._bar_timer = QTimer(self)
        self._bar_timer.setSingleShot(True)
        self._bar_timer.setInterval(150)
        self._bar_timer.timeout.connect(self.refresh_bar)

        self._bus_subs = [
            state.bus.subscribe(StudioEvent.TRACKS_UPDATED, self._on_tracks_updated),
            state.bus.subscribe(StudioEvent.GLOBAL_STATUS_UPDATED, self._on_global_status),
            state.bus.subscribe(StudioEvent.ROBOT_TELEMETRY_UPDATED, self._on_robot_telemetry),
        ]
        self.destroyed.connect(self._unsub_bus)
        self._sync_timer()
        self._schedule_bar_refresh()

    def _unsub_bus(self) -> None:
        for sub in getattr(self, "_bus_subs", ()):
            self.state.bus.unsubscribe(sub.topic, sub.callback)
        self._bus_subs = []

    def _on_tracks_updated(self, _payload=None) -> None:
        self._sync_timer()
        self._schedule_bar_refresh()

    def _on_global_status(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        ip = str(payload.get("ip") or "").strip()
        if not ip:
            return
        entry = dict(self._telemetry_by_ip.get(ip, {}))
        for key in ("online", "ros_available", "has_pose", "locating", "robot_state", "motion_state", "faults"):
            if key in payload:
                entry[key] = payload[key]
        self._telemetry_by_ip[ip] = entry
        if "online" in payload:
            self._health_by_ip[ip] = {**self._health_by_ip.get(ip, {}), "online": bool(payload["online"])}
        self._schedule_bar_refresh()

    def _on_robot_telemetry(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        tid = str(payload.get("target_id") or "").upper()
        ip = next((tr.robot_ip.strip() for tr in self.state.tracks if tr.target_id.upper() == tid and tr.robot_ip), "")
        if not ip:
            return
        inner = payload.get("payload")
        if isinstance(inner, dict) and isinstance(inner.get("robot_state"), dict):
            rs = dict(inner["robot_state"])
        elif isinstance(inner, dict):
            rs = {k: inner.get(k) for k in ("motion_state", "active_dance", "safety_locked", "estop_locked", "active_faults", "operational_state") if k in inner}
            if inner.get("event") == "ROBOT_FAULT" and inner.get("level") in ("ERROR", "FATAL"):
                rs["safety_locked"] = True
            elif inner.get("event") == "ROBOT_FAULT_CLEARED" and not inner.get("safety_locked"):
                rs["safety_locked"] = False
        else:
            rs = {}
        self._on_global_status({"ip": ip, "online": True, "robot_state": rs, "faults": rs.get("active_faults") or []})

    def _sync_timer(self) -> None:
        has_ips = any(bool(getattr(tr, "robot_ip", "").strip()) for tr in self.state.tracks)
        if has_ips:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def refresh_bar(self) -> None:
        summary = summarize_fleet_status(self.state.tracks, self._health_by_ip, self._telemetry_by_ip)
        self._statusbar.set_connection_status(**summary)

    def poll_once(self) -> None:
        ips = sorted({str(tr.robot_ip).strip() for tr in self.state.tracks if str(tr.robot_ip or "").strip()})
        if self._in_flight or not ips:
            return
        self._in_flight = True

        def _probe() -> Dict[str, Dict[str, Any]]:
            client = RobotHttpClient(timeout_s=1.5)
            def _probe_one(ip: str) -> Tuple[str, Dict[str, Any]]:
                resp = client.health(ip)
                data = resp.data if isinstance(resp.data, dict) else {}
                raw_rs = data.get("robot_state") if isinstance(data.get("robot_state"), dict) else {}
                rs = {
                    "motion_state": raw_rs.get("motion_state", data.get("motion_state", "")),
                    "active_dance": raw_rs.get("active_dance", data.get("active_dance", "")),
                    "safety_locked": bool(raw_rs.get("safety_locked", data.get("safety_locked", False))),
                    "estop_locked": bool(raw_rs.get("estop_locked", data.get("estop_locked", False))),
                    "active_faults": raw_rs.get("active_faults", data.get("active_faults", [])),
                    "operational_state": raw_rs.get("operational_state", data.get("operational_state", "")),
                    "needs_relocalization": bool(raw_rs.get("needs_relocalization", data.get("needs_relocalization", False))),
                }
                ms = str(rs.get("motion_state") or "").strip()
                return ip, {
                    "online": bool(resp.ok),
                    "robot_state": rs,
                    "motion_state": ms,
                    "faults": list(rs.get("active_faults") or []),
                    "ros_available": bool(data.get("ros_available", data.get("ros_master_reachable", False))),
                }
            with ThreadPoolExecutor(max_workers=min(32, max(1, len(ips)))) as pool:
                return dict(pool.map(_probe_one, ips))

        def _done(results: Dict[str, Dict[str, Any]]) -> None:
            self._in_flight = False
            for ip, info in results.items():
                self._health_by_ip[ip] = info
                if not info.get("online"):
                    self._telemetry_by_ip[ip] = {"online": False}
                else:
                    tel = dict(self._telemetry_by_ip.get(ip, {}))
                    tel.update({"online": True, "ros_available": info["ros_available"], "motion_state": info["motion_state"], "robot_state": info["robot_state"], "faults": info["faults"]})
                    self._telemetry_by_ip[ip] = tel
            self._schedule_bar_refresh()

        run_in_background(_probe, on_done=_done, on_error=lambda _e: setattr(self, "_in_flight", False), busy_text=None)

    def _schedule_bar_refresh(self) -> None:
        if not self._bar_timer.isActive():
            self._bar_timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self._bar_timer.stop()
