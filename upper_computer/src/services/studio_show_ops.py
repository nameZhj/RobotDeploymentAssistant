# @file: src/services/studio_show_ops.py
# @brief: High-level Wi-Fi HTTP show-control ops delegating multi-robot sync waves & DAG dependencies to MultiRobotShowCoordinator.
# @exports: stop_show_coordinator, launch_show_chains_http_op, pause_show_chains_http_op, resume_show_chains_http_op

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Dict, List
import weakref

from src.network.fleet_selection_store import get_fleet_selection_store
from src.services.multi_robot_show_coordinator import MultiRobotShowCoordinator
from src.services.studio_http_ops import _endpoint_for_track, _missing_ip_msg

if TYPE_CHECKING:
    from src.services.studio_state_service import StudioStateService

_COORD_LOCK = threading.Lock()
_COORDS: "weakref.WeakKeyDictionary[Any, MultiRobotShowCoordinator]" = weakref.WeakKeyDictionary()


def _get_coordinator(svc: StudioStateService) -> MultiRobotShowCoordinator:
    with _COORD_LOCK:
        coord = _COORDS.get(svc)
        if coord is None:
            coord = MultiRobotShowCoordinator(svc)
            _COORDS[svc] = coord
        return coord


def stop_show_coordinator(svc: StudioStateService) -> None:
    """Stop any active multi-robot DAG coordinator attached to svc."""
    with _COORD_LOCK:
        coord = _COORDS.get(svc)
    if coord is not None:
        coord.stop_session_only()


def _resolve_show_tracks(svc: StudioStateService) -> List[Any]:
    """Return unmuted tracks filtered strictly to GlobalFleetSelectionStore.selected_ids when fleet configured."""
    active = [tr for tr in svc.tracks if not tr.muted]
    store = get_fleet_selection_store()
    if not store.get_robots():
        return active
    selected = set(store.get_selected_ids())
    return [tr for tr in active if tr.target_id.strip().upper() in selected]


def launch_show_chains_http_op(
    svc: StudioStateService,
    plan_id: str = "8001",
    run_id: str = "9001",
) -> List[Dict[str, Any]]:
    """Validate show DAG, sync LAN clocks, and launch all selected tracks with coordinator barriers."""
    return _get_coordinator(svc).launch_show(
        _resolve_show_tracks(svc), _endpoint_for_track, _missing_ip_msg, plan_id=plan_id, run_id=run_id,
    )


def pause_show_chains_http_op(svc: StudioStateService) -> List[Dict[str, Any]]:
    """Pause running task chains across selected active tracks in parallel."""
    return _get_coordinator(svc).pause_show(_resolve_show_tracks(svc), _endpoint_for_track, _missing_ip_msg)


def resume_show_chains_http_op(svc: StudioStateService) -> List[Dict[str, Any]]:
    """Resume paused task chains across selected active tracks in parallel."""
    return _get_coordinator(svc).resume_show(_resolve_show_tracks(svc), _endpoint_for_track, _missing_ip_msg)
