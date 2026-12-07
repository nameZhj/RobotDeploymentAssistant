# @file: src/services/live_pose_store.py
# @brief: Single-source-of-truth live robot telemetry store normalizing SSE/HTTP poses and syncing 2D/3D stage views.
# @exports: LiveRobotRecord, LiveRobotPoseStore

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from src.core.event_bus import StudioEvent
from src.math.map_stage_transform import MapStageTransform
from src.network.fleet_selection_store import get_fleet_selection_store

_TERMINAL_DANCE_EVENTS = ("DANCE_DONE", "DANCE_COMPLETED", "DANCE_ABORTED", "CHAIN_COMPLETED", "CHAIN_ABORTED", "TASK_ERROR")


@dataclass
class LiveRobotRecord:
    """Thread-safe snapshot of one real robot's latest localization and execution state."""

    target_id: str
    robot_ip: str = ""
    raw_pose: Optional[Dict[str, Any]] = None
    pose_source: str = ""
    pose_mono_s: float = 0.0
    motion_state: str = ""
    active_dance: str = ""
    dance_start_s: float = 0.0
    fault: bool = False
    robot_state: Dict[str, Any] = field(default_factory=dict)
    ros_available: bool = False
    localization_confidence: Optional[float] = None
    local_nav_status: str = ""
    global_path: List[Tuple[float, float]] = field(default_factory=list)
    scan_xy: List[Tuple[float, float]] = field(default_factory=list)
    raw_sse_state: Dict[str, Any] = field(default_factory=dict)
    online: bool = True
    needs_relocalization: bool = False
    _cb_dance_active: bool = False


def _clean_raw_pose(p: Dict[str, Any], prev_pose: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    raw_q = p.get("q")
    q = [float(v) for v in raw_q[:4]] if isinstance(raw_q, (list, tuple)) and len(raw_q) >= 4 else None
    has_z = "z" in p and p.get("z") is not None
    if has_z:
        z_val = float(p["z"])
    elif prev_pose and prev_pose.get("has_z"):
        z_val, has_z = float(prev_pose.get("z", 0.0)), True
        if q is None and isinstance(prev_pose.get("q"), list):
            q = list(prev_pose["q"])
    else:
        z_val = 0.0
    return {
        "x": float(p["x"]),
        "y": float(p["y"]),
        "z": z_val,
        "has_z": bool(has_z),
        "yaw": float(p.get("yaw", 0.0) or 0.0),
        "q": q,
    }


class LiveRobotPoseStore:
    """Single source of truth for live robot ROS poses and 2D/3D stage coordinate conversion."""

    def __init__(self, state) -> None:
        self._state = state
        self._lock = threading.RLock()
        self._records: Dict[str, LiveRobotRecord] = {}

    def update_from_sse(
        self,
        target_id: str,
        robot_ip: str,
        sse_state: Dict[str, Any],
        *,
        publish_global_status: bool = True,
    ) -> Optional[Tuple[float, float, float]]:
        tid = str(target_id or "A").upper()
        ip = str(robot_ip or "").strip()
        p = sse_state.get("pose") if isinstance(sse_state, dict) else None
        rs = sse_state.get("robot_state") if isinstance(sse_state, dict) and isinstance(sse_state.get("robot_state"), dict) else {}
        ros_ok = bool(sse_state.get("ros_available", False)) if isinstance(sse_state, dict) else False
        has_pose = isinstance(p, dict) and "x" in p and "y" in p
        now = time.monotonic()

        with self._lock:
            rec = self._records.setdefault(tid, LiveRobotRecord(target_id=tid))
            if ip:
                rec.robot_ip = ip
            rec.online = True
            rec.ros_available = ros_ok
            rec.robot_state = dict(rs)
            needs_reloc = bool(
                isinstance(sse_state, dict) and (
                    sse_state.get("needs_relocalization")
                    or rs.get("needs_relocalization")
                    or str(rs.get("operational_state") or "").upper() == "NEEDS_RELOCALIZATION"
                )
            )
            rec.needs_relocalization = needs_reloc
            if rs:
                ms = str(rs.get("motion_state") or rec.motion_state or "").upper()
                rec.motion_state = ms
                rec.fault = bool(rs.get("safety_locked")) or bool(rs.get("estop_locked")) or ms in ("ESTOP", "FAULT")
                sse_dance = str(rs.get("active_dance") or "").strip()
                if ms in ("PASSIVE", "ESTOP", "FAULT"):
                    rec._cb_dance_active = False
                    rec.active_dance, rec.dance_start_s = "", 0.0
                elif sse_dance:
                    if rec.active_dance != sse_dance:
                        rec.active_dance, rec.dance_start_s = sse_dance, now
                elif not rec._cb_dance_active:
                    rec.active_dance, rec.dance_start_s = "", 0.0
            if needs_reloc:
                rec.raw_pose = None
                has_pose = False
            elif has_pose:
                rec.raw_pose = _clean_raw_pose(p, prev_pose=rec.raw_pose)
                rec.pose_source = "sse"
                rec.pose_mono_s = now
            if isinstance(sse_state, dict):
                rec.raw_sse_state = dict(sse_state)
                conf = sse_state.get("localization_confidence")
                rec.localization_confidence = float(conf) if isinstance(conf, (int, float)) else rec.localization_confidence
                if sse_state.get("local_nav_status") is not None:
                    rec.local_nav_status = str(sse_state.get("local_nav_status") or "")
                rec.global_path = [(float(pt[0]), float(pt[1])) for pt in (sse_state.get("global_path") or []) if isinstance(pt, (list, tuple)) and len(pt) >= 2]
                rec.scan_xy = [(float(pt[0]), float(pt[1])) for pt in (sse_state.get("scan_xy") or []) if isinstance(pt, (list, tuple)) and len(pt) >= 2]

        self._state.bus.publish(StudioEvent.LIVE_POSE_UPDATED, tid)
        if publish_global_status and ip:
            self._state.bus.publish(StudioEvent.GLOBAL_STATUS_UPDATED, {
                "ip": ip, "online": True, "ros_available": ros_ok,
                "has_pose": has_pose, "locating": not has_pose, "robot_state": rs,
            })
        return self.get_stage_pose(tid)

    def update_from_callback(
        self,
        target_id: str,
        payload: Dict[str, Any],
        cb_record: Optional[Dict[str, Any]] = None,
    ) -> None:
        tid = str(target_id or "A").upper()
        p = payload if isinstance(payload, dict) else {}
        rec_cb = cb_record if isinstance(cb_record, dict) else {}
        ev_name = str(p.get("event", ""))
        rs_cb = p.get("robot_state") if isinstance(p.get("robot_state"), dict) else {}
        now = time.monotonic()

        with self._lock:
            rec = self._records.setdefault(tid, LiveRobotRecord(target_id=tid))
            ms = str(rec_cb.get("motion_state") or rs_cb.get("motion_state") or p.get("state") or rec.motion_state or "").upper()
            rec.motion_state = ms
            locked = bool(rec_cb.get("safety_locked") or p.get("safety_locked"))
            if ev_name == "ROBOT_FAULT" and p.get("level") in ("ERROR", "FATAL"):
                locked = True
            elif ev_name == "ROBOT_FAULT_CLEARED" and not p.get("safety_locked"):
                locked = False
            rec.fault = locked or ms in ("ESTOP", "FAULT")

            terminal = ev_name in _TERMINAL_DANCE_EVENTS or (
                ev_name == "ROBOT_STATE_CHANGED" and p.get("state") in ("PASSIVE", "STAND", "FREE", "ESTOP", "FAULT", "MANUAL_OVERRIDE")
            )
            cb_dance = str(rec_cb.get("active_dance") or "").strip()
            if ev_name == "DANCE_STARTED" or (ev_name in ("TASK_STARTED", "STEP_STARTED") and (p.get("alias") or p.get("task_type") == "dance")):
                alias = str(p.get("alias") or rs_cb.get("active_dance") or p.get("title") or "")
                if alias:
                    rec._cb_dance_active = True
                    if rec.active_dance != alias:
                        rec.active_dance, rec.dance_start_s = alias, now
            elif terminal or ms in ("ESTOP", "FAULT", "PASSIVE"):
                rec._cb_dance_active = False
                rec.active_dance, rec.dance_start_s = "", 0.0
            elif cb_dance and str(rec_cb.get("last_event") or "") not in _TERMINAL_DANCE_EVENTS:
                if rec.active_dance != cb_dance:
                    rec.active_dance, rec.dance_start_s = cb_dance, now

            cb_pose = rec_cb.get("pose") if isinstance(rec_cb.get("pose"), dict) else (p.get("pose") if isinstance(p.get("pose"), dict) else None)
            if isinstance(cb_pose, dict) and "x" in cb_pose and "y" in cb_pose and not rec.needs_relocalization:
                # Fresh SSE poses include Z + full quaternion; never let stale/2D callbacks overwrite them.
                if rec.raw_pose is None or rec.pose_source != "sse" or (now - rec.pose_mono_s) > 3.0:
                    rec.raw_pose = _clean_raw_pose(cb_pose, prev_pose=rec.raw_pose)
                    rec.pose_source = "callback"
                    rec.pose_mono_s = now

        self._state.bus.publish(StudioEvent.LIVE_POSE_UPDATED, tid)

    def mark_offline(self, target_id: str) -> None:
        tid = str(target_id or "A").upper()
        with self._lock:
            rec = self._records.get(tid)
            if rec is None or not rec.online: return
            rec.online = False
        self._state.bus.publish(StudioEvent.LIVE_POSE_UPDATED, tid)

    def prune_missing_targets(self, valid_target_ids: Set[str]) -> None:
        keep = {str(t).strip().upper() for t in valid_target_ids if str(t).strip()}
        with self._lock:
            dead = [k for k in self._records if k not in keep]
            for k in dead: self._records.pop(k, None)
        if dead: self._state.bus.publish(StudioEvent.LIVE_POSE_UPDATED, None)

    def clear_poses_for_targets(self, target_ids: Optional[Iterable[str]] = None, *, mark_needs_reloc: bool = True) -> None:
        want = {str(t).strip().upper() for t in target_ids if str(t).strip()} if target_ids is not None else None
        changed = False
        with self._lock:
            for tid, rec in self._records.items():
                if want is not None and tid not in want: continue
                if rec.raw_pose is not None or rec.needs_relocalization != bool(mark_needs_reloc):
                    rec.raw_pose = None; rec.needs_relocalization = bool(mark_needs_reloc); changed = True
        if changed: self._state.bus.publish(StudioEvent.LIVE_POSE_UPDATED, None)

    def get_online_target_ids(self) -> List[str]:
        with self._lock:
            return sorted(tid for tid, rec in self._records.items() if rec.online)

    def get_record(self, target_id: str) -> Optional[LiveRobotRecord]:
        with self._lock:
            rec = self._records.get(str(target_id or "A").upper())
            return copy.deepcopy(rec) if rec is not None else None

    def get_robot_leveled_z(
        self, target_id: Optional[str] = None, tf: Optional[MapStageTransform] = None, default: Optional[float] = 0.0
    ) -> Optional[float]:
        """Return robot height along leveled stage Z axis using real 3D pose (with has_z) when available."""
        with self._lock:
            rp = None
            if target_id:
                rec = self._records.get(str(target_id).upper())
                if rec is not None and rec.raw_pose is not None and rec.raw_pose.get("has_z"):
                    rp = dict(rec.raw_pose)
            if rp is None:
                sse_rec = next((r for r in self._records.values() if r.raw_pose is not None and r.raw_pose.get("has_z") and r.pose_source == "sse"), None)
                any_rec = sse_rec or next((r for r in self._records.values() if r.raw_pose is not None and r.raw_pose.get("has_z")), None)
                if any_rec is not None and any_rec.raw_pose is not None:
                    rp = dict(any_rec.raw_pose)
        if rp is None:
            return default
        use_tf = tf or self._state.get_map_stage_transform()
        return use_tf.level_tf.leveled_z_of(rp["x"], rp["y"], rp.get("z", 0.0))

    def get_stage_pose(self, target_id: str, tf: Optional[MapStageTransform] = None) -> Optional[Tuple[float, float, float]]:
        with self._lock:
            rec = self._records.get(str(target_id or "A").upper())
            rp = dict(rec.raw_pose) if (rec and rec.online and not rec.needs_relocalization and rec.raw_pose) else None
        if rp is None:
            return None
        use_tf = tf or self._state.get_map_stage_transform()
        return use_tf.ros_pose_to_stage(rp["x"], rp["y"], rp.get("z", 0.0), rp.get("yaw", 0.0), rp.get("q"))

    @staticmethod
    def _selected_set(selected_only: bool, include_targets: Optional[Iterable[str]] = None) -> Optional[Set[str]]:
        if not selected_only or not (store := get_fleet_selection_store()).get_robots(): return None
        sel = set(store.get_selected_ids())
        return sel | {str(t).strip().upper() for t in include_targets if str(t).strip()} if include_targets else sel

    def get_all_stage_poses(self, tf: Optional[MapStageTransform] = None, *, selected_only: bool = True, include_targets: Optional[Iterable[str]] = None) -> Dict[str, Tuple[float, float, float]]:
        use_tf, sel = tf or self._state.get_map_stage_transform(), self._selected_set(selected_only, include_targets)
        with self._lock:
            items = [(tid, dict(rec.raw_pose)) for tid, rec in self._records.items() if rec.online and not rec.needs_relocalization and rec.raw_pose is not None and (sel is None or tid in sel)]
        return {tid: use_tf.ros_pose_to_stage(rp["x"], rp["y"], rp.get("z", 0.0), rp.get("yaw", 0.0), rp.get("q")) for tid, rp in items}

    def get_all_viewport_states(self, tf: Optional[MapStageTransform] = None, *, selected_only: bool = True, include_targets: Optional[Iterable[str]] = None) -> Dict[str, Dict[str, object]]:
        use_tf, sel = tf or self._state.get_map_stage_transform(), self._selected_set(selected_only, include_targets)
        with self._lock:
            snap = [(tid, rec.motion_state, rec.active_dance, rec.dance_start_s, rec.fault, rec.needs_relocalization, dict(rec.raw_pose)) for tid, rec in self._records.items() if rec.online and not rec.needs_relocalization and rec.raw_pose is not None and (sel is None or tid in sel)]
        return {tid: {"pose": use_tf.ros_pose_to_stage(rp["x"], rp["y"], rp.get("z", 0.0), rp.get("yaw", 0.0), rp.get("q")), "motion_state": ms, "active_dance": dance, "dance_start_s": t0, "fault": fault, "needs_relocalization": nrel} for tid, ms, dance, t0, fault, nrel, rp in snap}

    def get_stage_nav_overlay(self, target_id: str, tf: Optional[MapStageTransform] = None) -> Dict[str, Any]:
        """Return calibrated 2D/3D nav overlay (global_path, scan_xy, robot_state, conf, nav_status) for target_id."""
        with self._lock:
            rec = self._records.get(str(target_id or "A").upper())
            if rec is None:
                return {"global_path": [], "scan_xy": [], "robot_state": {}, "localization_confidence": None, "local_nav_status": "", "ros_available": False}
            gpath_raw, scan_raw, rs = list(rec.global_path), list(rec.scan_xy), dict(rec.robot_state)
            conf, nav_st, ros_ok = rec.localization_confidence, rec.local_nav_status, rec.ros_available
        use_tf = tf or self._state.get_map_stage_transform()
        return {
            "global_path": [use_tf.ros_xy_to_stage(x, y) for x, y in gpath_raw],
            "scan_xy": [use_tf.ros_xy_to_stage(x, y) for x, y in scan_raw],
            "robot_state": rs, "localization_confidence": conf, "local_nav_status": nav_st, "ros_available": ros_ok,
        }

    def sync_stage_views(self, canvas_2d=None, viewport_3d=None, tf: Optional[MapStageTransform] = None, *, selected_only: bool = True, include_targets: Optional[Iterable[str]] = None) -> Dict[str, Tuple[float, float, float]]:
        use_tf = tf or self._state.get_map_stage_transform()
        poses = self.get_all_stage_poses(tf=use_tf, selected_only=selected_only, include_targets=include_targets)
        states = self.get_all_viewport_states(tf=use_tf, selected_only=selected_only, include_targets=include_targets)
        if canvas_2d is not None:
            canvas_2d._live_nav.pose = None; canvas_2d.set_live_robot_poses(poses)
        if viewport_3d is not None:
            viewport_3d._live_pose = None; viewport_3d.set_live_robot_states(states)
        return poses
