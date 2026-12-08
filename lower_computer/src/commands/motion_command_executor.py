# @file: src/commands/motion_command_executor.py
# @brief: Dispatches G1 LRMP/ROS/UDP commands, enforces transition convergence, and executes sequential chain actions.
# @exports: CommandExecutionResult, MotionCommandExecutor

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.commands.control_arbiter import ControlArbiter
from src.commands.g1_udp_motion_bridge import G1UdpMotionBridge, UdpSendResult
from src.commands.g1_udp_protocol import TRANSIENT_COMM_FAULTS
from src.commands.motion_action_helpers import dispatch_reserved_slot, fire_prepared_dance_slot, parse_velocity_args, prepare_dance_posture
from src.commands.posture_guard import ensure_gait_for_nav as _guard_ensure_gait, recover_posture_from_wrong_mode, recover_stand_from_standing, wait_posture_settled
from src.commands.teleop_order_guard import TeleopOrderGuard
from src.config.robot_config_reader import RobotConfigReader
from src.ros_bridge.ros_topic_service_bridge import RosTopicServiceBridge


@dataclass
class CommandExecutionResult:
    """Authentic command dispatch outcome (REAL, RESERVED_SLOT, REJECTED, or UNAVAILABLE)."""
    ok: bool; command: str; params: List[str]; execution_mode: str; authority: str; message: str
    details: Dict[str, Any] = field(default_factory=dict)
    def to_dict(self) -> Dict[str, Any]: return asdict(self)


DdsActionHook = Callable[[str, List[str], Dict[str, Any]], Dict[str, Any]]
VelocityHook = Callable[[float, float, float, float], Dict[str, Any]]
StopNavHook = Callable[[], Dict[str, Any]]


class MotionCommandExecutor:
    """Dispatches all known G1 motion/status commands and exposes reserved slots for complex dances."""

    def __init__(
        self, arbiter: ControlArbiter, config_reader: RobotConfigReader, ros_bridge: RosTopicServiceBridge,
        dds_action_hook: Optional[DdsActionHook] = None, velocity_hook: Optional[VelocityHook] = None,
        motion_udp: Optional[G1UdpMotionBridge] = None, transition_timeout_s: float = 6.0, stop_nav_hook: Optional[StopNavHook] = None,
    ) -> None:
        self.arbiter, self.config_reader, self.ros_bridge = arbiter, config_reader, ros_bridge
        self._dds_hook, self._vel_hook, self.motion_udp, self._stop_nav_hook, self._watchdog = dds_action_hook, velocity_hook, motion_udp, stop_nav_hook, None
        self._transition_timeout_s = max(0.5, float(transition_timeout_s))
        self._teleop_guard, self._motion_lock = TeleopOrderGuard(), threading.Lock()
        self._active_motion: Dict[str, Any] = {"state": "PASSIVE", "vx": 0.0, "vy": 0.0, "vyaw": 0.0, "active_dance": ""}

    def set_watchdog(self, watchdog: Optional[Any]) -> None: self._watchdog = watchdog
    def _arm_wd(self) -> None:
        if self._watchdog is not None: self._watchdog.arm_move(self._robot_id())
    def _disarm_wd(self) -> None:
        if self._watchdog is not None: self._watchdog.disarm()
    def set_stop_nav_hook(self, hook: Optional[StopNavHook]) -> None: self._stop_nav_hook = hook
    def _robot_id(self) -> str: return str(self.config_reader.read_robot_id().get("robot_id") or "A").strip().upper() or "A"
    def _send_udp(self, cmd_line: str, ack_timeout_s: Optional[float] = None) -> Optional[UdpSendResult]: return self.motion_udp.send_command(self._robot_id(), cmd_line, ack_timeout_s=ack_timeout_s) if self.motion_udp is not None else None
    @staticmethod
    def _udp_fail_mode(udp_res: UdpSendResult) -> str: return "UNAVAILABLE" if udp_res.error_code in ("ACK_TIMEOUT", "SOCKET_CLOSED", "SEND_FAILED") else "REJECTED"

    def handle_udp_event(self, event: str, payload: Dict[str, Any]) -> None:
        """Synchronize local motion state and arbiter safety lock from G1 UDP replies."""
        if self.motion_udp is not None:
            tr = self.motion_udp.tracker; self.arbiter.set_safety_lock(tr.is_safety_locked, tr.safety_lock_reason())
        with self._motion_lock:
            if event == "DANCE_START":
                self._active_motion["active_dance"] = str(payload.get("alias", ""))
                if payload.get("state"): self._active_motion["state"] = str(payload["state"])
            elif event == "DANCE_DONE":
                self._active_motion["active_dance"] = ""
                if payload.get("state"): self._active_motion["state"] = str(payload["state"])
                elif payload.get("ok"): self._active_motion["state"] = "STAND"
                self._active_motion["last_dance_result"] = f"{payload.get('alias', '')}:{payload.get('result', '')}"
            elif event == "STATE":
                if payload.get("state"): self._active_motion["state"] = str(payload["state"])
                self._active_motion["active_dance"] = str(payload.get("active_dance", ""))

    def _merged_motion_state(self) -> Dict[str, Any]:
        with self._motion_lock:
            motion = dict(self._active_motion)
        if self.motion_udp is not None:
            snap = self.motion_udp.tracker.snapshot()
            if snap["remote_state"]:
                motion["state"], motion["active_dance"] = snap["remote_state"], snap["remote_dance"]
            for k in ("nav_input", "nav_status", "nav_reason", "active_faults", "safety_locked", "lock_reason"):
                motion[k] = snap[k]
            motion["last_dance_result"] = snap["last_dance_result"] or motion.get("last_dance_result", "")
        else:
            motion.update({
                "nav_input": "", "nav_status": "", "nav_reason": "", "active_faults": [],
                "safety_locked": self.arbiter.is_safety_locked, "lock_reason": self.arbiter.safety_lock_reason,
            })
        return motion

    def _wait_posture_settled(self, target_posture: str, stop_event: Optional[threading.Event] = None) -> Tuple[bool, str]:
        return wait_posture_settled(self.motion_udp, target_posture, self._transition_timeout_s, stop_event)

    def ensure_gait_for_nav_detailed(self, stop_event: Optional[threading.Event] = None, allow_stand_from_passive: bool = True) -> Tuple[bool, str, Dict[str, Any]]:
        """Sync state and step PASSIVE->STAND->GAIT or STAND/STANDING->GAIT, returning step trace."""
        return _guard_ensure_gait(self, stop_event=stop_event, allow_stand_from_passive=allow_stand_from_passive)

    def ensure_gait_for_nav(self, stop_event: Optional[threading.Event] = None, allow_stand_from_passive: bool = True) -> Tuple[bool, str]:
        """Ensure G1 receiver is in GAIT/READY mode before ROS navigation or mapping starts."""
        ok, msg, _ = self.ensure_gait_for_nav_detailed(stop_event=stop_event, allow_stand_from_passive=allow_stand_from_passive)
        return ok, msg

    def get_state(self) -> Dict[str, Any]: return {"authority": self.arbiter.state.value, "motion": self._merged_motion_state()}

    def execute_posture(self, posture: str, wait_ready: bool = False) -> CommandExecutionResult:
        p = (posture or "").strip().upper()
        if p not in ("STAND", "GAIT", "PASSIVE", "RELEASE"): return CommandExecutionResult(False, p, [], "REJECTED", self.arbiter.state.value, f"不支持的姿态模式: {posture}")
        res = self.execute(p)
        if res.ok and wait_ready and p in ("STAND", "GAIT", "PASSIVE"):
            ok_w, err_w = self._wait_posture_settled(p)
            if not ok_w: return CommandExecutionResult(False, p, [], "UNAVAILABLE" if "超时" in err_w else "REJECTED", res.authority, err_w, {**res.details, "motion": self._merged_motion_state()})
            res.details["motion"] = self._merged_motion_state()
        return res

    def execute_velocity(self, direction: str = "", duration: float = 1.0, vx: Optional[float] = None, vy: Optional[float] = None, vyaw: Optional[float] = None, teleop_session: str = "", teleop_seq: int = 0) -> CommandExecutionResult:
        if direction: return self.execute(direction.strip().upper(), [str(duration)], teleop_session=teleop_session, teleop_seq=teleop_seq)
        lim = self.config_reader.read_dance_registry()["motion_limits"]
        rx, ry = max(-1.0, min(1.0, (vx or 0.0) / max(0.05, lim["forward_axis"]))), max(-1.0, min(1.0, (vy or 0.0) / max(0.05, lim["lateral_axis"])))
        rz = max(-1.0, min(1.0, (vyaw or 0.0) / max(0.05, lim["turn_axis"])))
        return self.execute("MOVE", [str(rx), str(ry), str(rz), str(duration)], teleop_session=teleop_session, teleop_seq=teleop_seq)

    def execute_dance(self, alias: str) -> CommandExecutionResult: return self.execute("DANCE", [alias])
    def execute_stop(self, emergency: bool = False, teleop_session: str = "", teleop_seq: int = 0) -> CommandExecutionResult: return self.execute("EMERGENCY" if emergency else "STOP", teleop_session=teleop_session, teleop_seq=teleop_seq)

    def prepare_sync_dance(self, canonical: str, stop_event: Optional[threading.Event] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """Pre-converge robot posture during two-phase PREPARE before exec_at_ms fire."""
        ok, msg, trace = prepare_dance_posture(self.motion_udp, self._send_udp, self._robot_id(), stop_event=stop_event, transition_timeout_s=self._transition_timeout_s)
        if self.motion_udp is not None:
            tr = self.motion_udp.tracker; self.arbiter.set_safety_lock(tr.is_safety_locked, tr.safety_lock_reason())
        return ok, msg, trace

    def fire_prepared_dance(self, canonical: str, mapped_keys: Optional[List[str]] = None) -> CommandExecutionResult:
        """Execute pre-prepared DANCE,<canonical> at target_ms without blocking disk/ROS/navctl I/O."""
        decision = self.arbiter.evaluate_and_apply("DANCE")
        if not decision.allowed: return CommandExecutionResult(False, "DANCE", [canonical], "REJECTED", decision.authority.value, decision.reason)
        self._disarm_wd()
        with self._motion_lock: snap = dict(self._active_motion)
        res = fire_prepared_dance_slot(canonical, list(mapped_keys or []), decision.authority.value, snap, self._dds_hook, self.motion_udp, self._send_udp, self._udp_fail_mode, CommandExecutionResult)
        self._upd_motion(snap); return res

    def _set_motion(self, d: Dict[str, Any]) -> None:
        with self._motion_lock: self._active_motion = d

    def _upd_motion(self, d: Dict[str, Any]) -> None:
        with self._motion_lock: self._active_motion.update(d)

    def pause_motion_hold(self) -> None:
        """Pause robot movement without revoking CHOREO lease (used by task-chain pause)."""
        self._upd_motion({"vx": 0.0, "vy": 0.0, "vyaw": 0.0}); self._send_udp("STOP")

    def refresh_safety_lock(self, timeout_s: float = 0.35) -> bool:
        """Re-sync live G1 state when locked by transient comm faults (e.g. DDS_DISCONNECTED) so recovery unlocks."""
        if self.motion_udp is None or not self.arbiter.is_safety_locked:
            return self.arbiter.is_safety_locked
        tr = self.motion_udp.tracker
        snap = tr.snapshot()
        fault_codes = {str(f.get("code", "")).upper() for f in snap.get("active_faults", []) if isinstance(f, dict)}
        has_persistent_fault = bool(fault_codes - TRANSIENT_COMM_FAULTS)
        if not has_persistent_fault and (snap.get("remote_state") == "FAULT" or bool(fault_codes)):
            self.motion_udp.sync_state(self._robot_id(), timeout_s=timeout_s)
            self.arbiter.set_safety_lock(tr.is_safety_locked, tr.safety_lock_reason())
        return self.arbiter.is_safety_locked

    def execute(self, command: str, params: Optional[List[str]] = None, teleop_session: str = "", teleop_seq: int = 0) -> CommandExecutionResult:
        raw_cmd = (command or "").strip()
        args = [str(p).strip() for p in (params or []) if str(p).strip()]
        if "," in raw_cmd and not args:
            parts = [p.strip() for p in raw_cmd.split(",") if p.strip()]
            raw_cmd, args = (parts[0] if parts else ""), parts[1:]
        cmd = raw_cmd.upper()
        if self.arbiter.is_safety_locked and cmd not in ("STOP", "EMERGENCY", "PASSIVE", "RELEASE", "STATUS", "GETDANCELIST", "DISCOVER"):
            self.refresh_safety_lock()
        decision = self.arbiter.evaluate_and_apply(cmd)
        if not decision.allowed:
            return CommandExecutionResult(False, cmd, args, "REJECTED", decision.authority.value, decision.reason)
        auth = decision.authority.value
        if cmd in ("STAND", "GAIT", "PASSIVE", "STOP", "EMERGENCY"):
            return self._dispatch_posture_or_stop(cmd, args, auth, teleop_session=teleop_session, teleop_seq=teleop_seq)
        if cmd == "CLEAR_ESTOP": return CommandExecutionResult(True, cmd, args, "REAL", auth, "已复位急停锁定")
        if cmd == "RELEASE":
            self._disarm_wd(); self._set_motion({"state": "STAND", "vx": 0.0, "vy": 0.0, "vyaw": 0.0, "active_dance": ""})
            return CommandExecutionResult(True, cmd, args, "REAL", auth, "已安全释放控制权至 FREE")
        if cmd in ("PREP", "PLAY", "BARRIER"):
            self._upd_motion({"state": "CHOREO"})
            return CommandExecutionResult(True, cmd, args, "REAL", auth, f"编舞同步指令 {cmd} 已生效", {"choreo_cmd": cmd, "params": args})
        if cmd in ("FORWARD", "BACK", "BACKWARD", "MOVE_LEFT", "MOVE_RIGHT", "TURN_LEFT", "TURN_RIGHT", "MOVE"):
            return self._execute_velocity_cmd(cmd, args, auth, teleop_session=teleop_session, teleop_seq=teleop_seq)
        if cmd == "STATUS": return self._execute_status(args, auth)
        if cmd == "DISCOVER":
            return CommandExecutionResult(True, cmd, args, "REAL", auth, "设备在线发现响应", {"robot_id": self.config_reader.read_robot_id(), "network": self.config_reader.read_network_summary(), "motion": self._merged_motion_state()})
        if cmd == "GETDANCELIST":
            reg = self.config_reader.read_dance_registry()
            return CommandExecutionResult(reg["available"], cmd, args, "REAL", auth, f"读取动作配置 ({reg['total_count']} 项)" if reg["available"] else reg["reason"], reg)
        if cmd in ("DANCE", "BUTTON", "MASK"):
            self._disarm_wd()
            return self._dispatch_slot_locked(cmd, args, auth, stop_nav_hook=self._stop_nav_hook)
        return CommandExecutionResult(False, cmd, args, "REJECTED", auth, f"未实现指令 {cmd}")

    def _execute_velocity_cmd(
        self, cmd: str, args: List[str], auth: str, teleop_session: str = "", teleop_seq: int = 0, arm_watchdog: bool = True,
    ) -> CommandExecutionResult:
        lim = self.config_reader.read_dance_registry()["motion_limits"]
        try: vx, vy, vyaw, dur, udp_line = parse_velocity_args(cmd, args, lim)
        except ValueError as ex: return CommandExecutionResult(False, cmd, args, "REJECTED", auth, f"运动参数错误: {ex}")
        vel_state = {"state": "GAIT", "vx": round(vx, 3), "vy": round(vy, 3), "vyaw": round(vyaw, 3), "duration": dur, "active_dance": ""}
        use_wd = arm_watchdog and auth == "MANUAL"
        if self._vel_hook:
            self._set_motion(vel_state)
            if use_wd: self._arm_wd()
            return CommandExecutionResult(True, cmd, args, "REAL", auth, f"已映射速度指令 ({vx:.2f}, {vy:.2f}, {vyaw:.2f}, {dur:.1f}s)", {**vel_state, "ros_cmd_vel": self._vel_hook(vx, vy, vyaw, dur)})
        if self.motion_udp is not None:
            stale, payload = self._teleop_guard.dispatch_move(teleop_session, teleop_seq, cmd, lambda: self._send_udp(udp_line, ack_timeout_s=0.12))
            if stale: return CommandExecutionResult(True, cmd, args, "STALE_DROPPED", auth, str(payload), {"stale_dropped": True, "teleop_session": teleop_session, "teleop_seq": teleop_seq})
            udp_res = payload
            if udp_res.ok:
                self._set_motion(vel_state)
                if use_wd: self._arm_wd()
            with self._motion_lock: cur_m = dict(self._active_motion)
            return CommandExecutionResult(udp_res.ok, cmd, args, "REAL" if udp_res.ok else self._udp_fail_mode(udp_res), auth, f"已下发 UDP 运动指令 {udp_line}" if udp_res.ok else udp_res.message, {**(vel_state if udp_res.ok else cur_m), "udp": udp_res.to_dict()})
        self._set_motion(vel_state)
        if use_wd: self._arm_wd()
        return CommandExecutionResult(True, cmd, args, "REAL", auth, f"已映射速度指令 ({vx:.2f}, {vy:.2f}, {vyaw:.2f}, {dur:.1f}s)", {**vel_state, "ros_cmd_vel": self.ros_bridge.publish_cmd_vel(vx, vy, vyaw, duration_s=dur)})

    def _execute_status(self, args: List[str], auth: str) -> CommandExecutionResult:
        sub = args[0].upper() if args else "ALL"
        details: Dict[str, Any] = {"authority": auth, "motion": self._merged_motion_state()}
        if sub in ("ALL", "ID"): details["robot_id"], details["machine_id"] = self.config_reader.read_robot_id(), self.config_reader.read_machine_id_digest()
        if sub in ("ALL", "NET"): details["network"] = self.config_reader.read_network_summary()
        if sub in ("ALL", "LICENSE"): details["license"] = self.config_reader.read_license_summary()
        if sub in ("ALL", "SHOW"): details["ros_telemetry"] = self.ros_bridge.read_telemetry_snapshot().to_dict()
        return CommandExecutionResult(True, "STATUS", args, "REAL", auth, f"已采集真实状态 ({sub})", details)

    def _dispatch_posture_or_stop(
        self, cmd: str, args: List[str], auth: str, teleop_session: str = "", teleop_seq: int = 0,
    ) -> CommandExecutionResult:
        if cmd in ("STOP", "EMERGENCY"):
            stale, payload = self._teleop_guard.dispatch_stop(teleop_session, teleop_seq, cmd == "EMERGENCY", lambda: self._send_udp("STOP", ack_timeout_s=0.15))
            if stale:
                return CommandExecutionResult(True, cmd, args, "STALE_DROPPED", auth, str(payload), {"stale_dropped": True, "teleop_session": teleop_session, "teleop_seq": teleop_seq})
            self._disarm_wd()
            with self._motion_lock: self._active_motion = {"state": "STOP", "vx": 0.0, "vy": 0.0, "vyaw": 0.0, "active_dance": ""}
            udp_res, extra = payload, {}
            if self.motion_udp is None:
                extra = {"ros_cancel": self.ros_bridge.cancel_planning(), "ros_cmd_vel": self.ros_bridge.stop_cmd_vel()}
            elif cmd == "EMERGENCY" or self._merged_motion_state().get("nav_status") == "ACTIVE":
                extra["ros_async"] = True
                threading.Thread(target=lambda: (self.ros_bridge.cancel_planning(), self.ros_bridge.stop_cmd_vel()), daemon=True, name="AsyncStopRos").start()
            if udp_res is not None: extra["udp"] = udp_res.to_dict()
            ok = True if udp_res is None else udp_res.ok
            return CommandExecutionResult(ok, cmd, args, "REAL" if ok else self._udp_fail_mode(udp_res), auth, ("已执行急停 STOP" if cmd == "EMERGENCY" else "已执行软停 STOP") if ok else udp_res.message, extra)
        self._disarm_wd()
        udp_res = self._send_udp(cmd)
        if udp_res is not None and not udp_res.ok:
            fail_res = CommandExecutionResult(False, cmd, args, self._udp_fail_mode(udp_res), auth, udp_res.message, {"udp": udp_res.to_dict()})
            err_txt = f"{udp_res.error_code} {udp_res.message}".upper()
            if cmd == "STAND" and udp_res.error_code == "NOT_READY": return recover_stand_from_standing(self, auth, fail_res)
            if cmd in ("GAIT", "STAND") and "WRONG_MODE" in err_txt: return recover_posture_from_wrong_mode(self, cmd, auth, fail_res)
            return fail_res
        with self._motion_lock:
            self._active_motion = {"state": cmd, "vx": 0.0, "vy": 0.0, "vyaw": 0.0, "active_dance": ""}
            extra = dict(self._active_motion)
        if self._dds_hook is not None: extra["dds"] = self._dds_hook(cmd, args, {})
        if udp_res is not None: extra["udp"] = udp_res.to_dict()
        return CommandExecutionResult(True, cmd, args, "REAL", auth, f"已切换运动状态至 {cmd}", extra)

    def _dispatch_slot_locked(self, cmd: str, args: List[str], auth: str, stop_nav_hook: Optional[StopNavHook] = None, stop_event: Optional[threading.Event] = None) -> CommandExecutionResult:
        with self._motion_lock: snap = dict(self._active_motion)
        res_d = dispatch_reserved_slot(cmd, args, auth, self.config_reader.read_dance_registry(), snap, self._dds_hook, self.motion_udp, self.ros_bridge, self._send_udp, self._udp_fail_mode, CommandExecutionResult, stop_nav_hook=stop_nav_hook, robot_id=self._robot_id(), stop_event=stop_event)
        self._upd_motion(snap); return res_d

    def execute_chain_action(self, node: Dict[str, Any], stop_event: threading.Event) -> Tuple[bool, str]:
        """Execute a sequential task-chain action node and await convergence / DANCE_DONE."""
        raw = str(node.get("lrmp_code") or node.get("lrmpCode") or node.get("code_no") or node.get("title") or "").strip().upper()
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        cmd, args = (parts[0], parts[1:]) if parts else (raw, [])
        auth = self.arbiter.state.value
        try: dur = float(node.get("duration", node.get("time", 0.0)) or 0.0)
        except (TypeError, ValueError): dur = 0.0
        if self.arbiter.is_estop_locked: return False, "急停锁定生效，禁止执行任务链动作"
        if self.arbiter.is_safety_locked and cmd not in ("STOP", "PASSIVE"): return False, f"安全联锁生效，禁止执行 {cmd}: {self.arbiter.safety_lock_reason}"
        if cmd in ("STAND", "GAIT", "PASSIVE", "STOP"):
            res = self._dispatch_posture_or_stop(cmd, args, auth)
            return self._wait_posture_settled(cmd, stop_event) if res.ok else (False, res.message)
        if cmd in ("FORWARD", "BACK", "BACKWARD", "MOVE_LEFT", "MOVE_RIGHT", "TURN_LEFT", "TURN_RIGHT", "MOVE"):
            if cmd != "MOVE" and not args and dur > 0.0: args = [str(dur)]
            res = self._execute_velocity_cmd(cmd, args, auth, arm_watchdog=False)
            if not res.ok: return False, res.message
            deadline = time.monotonic() + min(10.0, max(0.0, float(res.details.get("duration", dur))))
            while time.monotonic() < deadline:
                if stop_event.is_set() or self.arbiter.is_safety_locked or self.arbiter.is_estop_locked: return False, self.arbiter.safety_lock_reason or "任务已中止"
                time.sleep(0.05)
            return True, res.message
        res = self._dispatch_slot_locked("DANCE", [cmd], auth, stop_nav_hook=None, stop_event=stop_event)
        if not res.ok: return False, res.message
        return self.motion_udp.wait_dance_completion(res.params[0] if res.params else cmd, dur, stop_event, target=self._robot_id()) if self.motion_udp is not None else (True, res.message)
