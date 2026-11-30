# @file: src/viewport3d/live_motion_controller.py
# @brief: Tracks live ROS robot poses with sliding-window jitter suppression and active NPZ dance sync for StageViewport3D.
# @exports: LiveMotionController

from __future__ import annotations

import math
import time
from typing import Dict, List, Optional, Tuple
import numpy as np

from src.viewport3d.dance_motion_player import DanceMotionPlayer, procedural_gait_angles


class LiveMotionController:
    """Estimates genuine walking velocity (ignoring SLAM jitter) and resolves live/timeline 29-DOF poses."""

    def __init__(self, motion_player: DanceMotionPlayer) -> None:
        self.motion_player = motion_player
        self.live_poses: Dict[str, Tuple[float, float, float]] = {}
        self.live_states: Dict[str, Dict[str, object]] = {}
        self._vel_tracker: Dict[str, Dict[str, object]] = {}

    def set_poses(self, poses: Dict[str, Tuple[float, float, float]]) -> None:
        now = time.monotonic()
        self.live_poses = {k.upper(): v for k, v in poses.items()}
        for tid, pose in self.live_poses.items():
            self._update_vel(tid, pose[0], pose[1], now)
            st = self.live_states.setdefault(tid, {})
            st["pose"] = pose
        for tid in [k for k in self.live_states if k not in self.live_poses]:
            del self.live_states[tid]

    def set_states(self, states: Dict[str, Dict[str, object]]) -> None:
        now = time.monotonic()
        norm_states: Dict[str, Dict[str, object]] = {}
        new_poses: Dict[str, Tuple[float, float, float]] = {}
        for k, rec in states.items():
            tid = k.upper()
            entry = dict(rec)
            norm_states[tid] = entry
            p = entry.get("pose")
            if isinstance(p, (tuple, list)) and len(p) >= 3:
                pt = (float(p[0]), float(p[1]), float(p[2]))
                new_poses[tid] = pt
                self._update_vel(tid, pt[0], pt[1], now)
        self.live_states = norm_states
        self.live_poses = new_poses

    def _update_vel(self, tid: str, x: float, y: float, now: float) -> None:
        tr = self._vel_tracker.get(tid)
        if tr is None:
            self._vel_tracker[tid] = {
                "samples": [(now, x, y)], "last_x": x, "last_y": y, "last_t": now,
                "move_t": 0.0, "v": 0.0, "walking": False,
            }
            return
        step_dist = math.hypot(x - float(tr["last_x"]), y - float(tr["last_y"]))
        step_dt = now - float(tr["last_t"])
        tr["last_x"], tr["last_y"], tr["last_t"] = x, y, now
        # Single-frame relocalization/SLAM teleport guard: reset window cleanly instead of triggering WALK
        if step_dist > 0.65 and step_dt < 0.25:
            tr["samples"] = [(now, x, y)]
            tr["v"] = 0.0
            tr["walking"] = False
            return
        samples: List[Tuple[float, float, float]] = list(tr["samples"])  # type: ignore[arg-type]
        if samples and (now - samples[-1][0]) < 0.01:
            samples[-1] = (now, x, y)
        else:
            samples.append((now, x, y))
        samples = [s for s in samples if (now - s[0]) <= 0.50]
        tr["samples"] = samples
        if len(samples) < 2:
            return
        win_dt = now - samples[0][0]
        if win_dt < 0.18:
            return
        net_dist = math.hypot(x - samples[0][1], y - samples[0][2])
        win_v = net_dist / win_dt
        was_walking = bool(tr["walking"])
        if not was_walking:
            if net_dist >= 0.06 and win_v >= 0.12:
                tr["walking"] = True
                tr["move_t"] = now
                tr["v"] = min(2.0, win_v)
        elif net_dist >= 0.035 and win_v >= 0.07:
            tr["move_t"] = now
            tr["v"] = 0.45 * float(tr["v"]) + 0.55 * min(2.0, win_v)
        else:
            tr["walking"] = False
            tr["v"] = 0.0

    def decay_and_check_active(self) -> bool:
        """Decay stale speeds and return True when any live robot needs continuous animation ticks."""
        now = time.monotonic()
        for tr in self._vel_tracker.values():
            if (now - float(tr["move_t"])) > 0.55:
                tr["v"] = 0.0
                tr["walking"] = False
        for tid, st in self.live_states.items():
            if st.get("active_dance") or bool(self._vel_tracker.get(tid, {}).get("walking", False)):
                return True
        return False

    def resolve_live_motion(
        self, tid: str, now_mono: float
    ) -> Tuple[float, np.ndarray, Optional[np.ndarray], str]:
        st = self.live_states.get(tid, {})
        ms = str(st.get("motion_state") or "").upper()
        dance = str(st.get("active_dance") or "").strip()
        if ms in ("ESTOP", "FAULT"):
            z, q, _ = self.motion_player._basic_directive_clip("PASSIVE").sample_pose_at(0.0)
            return z, q, None, ms
        if dance:
            start_s = float(st.get("dance_start_s") or now_mono)
            clip = self.motion_player.get_clip(self.motion_player.resolve_dance_file(dance) or dance)
            z, q, rq = clip.sample_pose_at(max(0.0, now_mono - start_s))
            return z, q, rq, "DANCE"
        if ms == "PASSIVE":
            z, q, _ = self.motion_player._basic_directive_clip("PASSIVE").sample_pose_at(0.0)
            return z, q, None, "PASSIVE"
        tr = self._vel_tracker.get(tid, {})
        v = float(tr.get("v", 0.0))
        if bool(tr.get("walking", False)):
            z, q = procedural_gait_angles(now_mono, max(v, 0.18))
            return z, q, None, "WALK"
        z, q = procedural_gait_angles(0.0, 0.0)
        return z, q, None, ""

    def resolve_timeline_motion(
        self, state, track, t: float
    ) -> Tuple[float, np.ndarray, Optional[np.ndarray], str]:
        action = state.active_action_at(track, t)
        if action is not None:
            blk = next((b for b in state.blocks if b.track_id == track.id and not b.is_ignored and b.block_type == "action" and b.start_time <= t <= b.end_time), None)
            local_t = max(0.0, t - blk.start_time) if blk is not None else t
            z, q, rq = self.motion_player.get_clip_for_action(action.motion_file_path, lrmp_code=action.lrmp_code, action_no=action.no).sample_pose_at(local_t)
            return z, q, rq, ""
        x0, y0, _ = state.evaluate_robot_pose(track, max(0.0, t - 0.05))
        x1, y1, _ = state.evaluate_robot_pose(track, t + 0.05)
        z, q = procedural_gait_angles(t, math.hypot(x1 - x0, y1 - y0) / 0.1)
        return z, q, None, ""
