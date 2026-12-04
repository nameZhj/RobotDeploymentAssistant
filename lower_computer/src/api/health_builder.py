# @file: src/api/health_builder.py
# @brief: Builds /api/v1/health payload with immutable robot_uuid, operational_state, and watchdog telemetry.
# @exports: resolve_robot_uuid, resolve_operational_state, build_health_payload

from __future__ import annotations

import hashlib
from pathlib import Path
import socket
from typing import TYPE_CHECKING, Any, Dict

from src.config.ros_env_config import ROS_COMPONENTS

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext


def resolve_robot_uuid(ctx: LowerComputerContext) -> str:
    """Return deterministic immutable hardware identity fingerprint cached on context without slow subprocesses."""
    cached = getattr(ctx, "_cached_robot_uuid", "")
    if cached:
        return str(cached)
    rid_info = ctx.config_reader.read_robot_id()
    mid_info = ctx.config_reader.read_machine_id_digest(allow_subprocess=False)
    raw = str(mid_info.get("machine_id") or mid_info.get("digest") or "").strip().lower()
    if not raw:
        etc_mid = ""
        try:
            p = Path("/etc/machine-id")
            if p.exists():
                etc_mid = p.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            pass
        seed = f"{etc_mid}:{socket.gethostname()}:{rid_info.get('robot_id', 'A')}"
        raw = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    ctx._cached_robot_uuid = raw
    return raw


def resolve_operational_state(ctx: LowerComputerContext, mon: Dict[str, Any]) -> str:
    """Derive canonical mutually-exclusive operational state for fleet coordination."""
    state_up = str(mon.get("state") or "").strip().upper()
    if ctx.arbiter.is_estop_locked or state_up == "ESTOP" or bool(mon.get("safety_locked")):
        return "ESTOP_LOCKED"
    if ctx.navctl.active_mode == "mapping":
        return "MAPPING"
    if mon.get("active_dance") or state_up in ("DANCE", "DANCING"):
        return "DANCING"
    if getattr(ctx.task_chain.state, "status", "") in ("PREPARING", "READY", "RUNNING", "PAUSED", "WAITING_BARRIER"):
        return "TASK_CHAIN"
    if getattr(ctx, "needs_relocalization", False):
        return "NEEDS_RELOCALIZATION"
    if str(mon.get("nav_status") or "").strip().upper() == "ACTIVE":
        return "NAVIGATING"
    if ctx.arbiter.state.value == "MANUAL":
        return "TELEOP_ACTIVE"
    return "IDLE"


def build_health_payload(ctx: LowerComputerContext) -> Dict[str, Any]:
    """Assemble /api/v1/health JSON preserving legacy fields while adding v2 fleet metadata."""
    rid = ctx.config_reader.read_robot_id()
    ctrl = ctx.motion_exec.get_state()
    mon = ctrl["motion"]
    wd = getattr(ctx, "watchdog", None)
    return {
        "ok": True,
        "protocol_version": "2.0",
        "robot_id": rid["robot_id"],
        "robot_id_configured": rid["configured"],
        "robot_uuid": resolve_robot_uuid(ctx),
        "operational_state": resolve_operational_state(ctx, mon),
        "mapping_active": bool(ctx.navctl.active_mode == "mapping"),
        "needs_relocalization": bool(getattr(ctx, "needs_relocalization", False)),
        "active_map_id": str(getattr(ctx, "active_map_id", "") or ""),
        "active_map_hash": str(getattr(ctx, "active_map_hash", "") or ""),
        "supported_compressions": (ctx.cas_maps.supported_compressions() if getattr(ctx, "cas_maps", None) is not None else ["gzip-3"]),
        "estop_locked": bool(ctx.arbiter.is_estop_locked),
        "watchdog_timeout_event": wd.last_timeout_event() if wd is not None else None,
        "ros_master_reachable": ctx.ros_bridge.is_ros_master_reachable(),
        "navctl_available": ctx.navctl.is_available(),
        "authority": ctrl["authority"],
        "motion_state": mon["state"],
        "active_dance": mon.get("active_dance", ""),
        "nav_input": mon.get("nav_input", ""),
        "nav_status": mon.get("nav_status", ""),
        "nav_reason": mon.get("nav_reason", ""),
        "active_faults": mon.get("active_faults", []),
        "safety_locked": mon.get("safety_locked", False),
        "lock_reason": mon.get("lock_reason", ""),
        "relocalize_status": ctx.safety.get_relocalize_status(),
        "motion_udp_enabled": ctx.motion_udp is not None,
        "motion_udp": ctx.motion_udp.status_summary() if ctx.motion_udp else {"enabled": False, "reachable": False},
        "ros_components": ROS_COMPONENTS,
    }
