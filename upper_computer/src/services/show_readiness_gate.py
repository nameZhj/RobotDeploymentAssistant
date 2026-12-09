# @file: src/services/show_readiness_gate.py
# @brief: Pre-show readiness verification and G8 spatial anti-collision gate for selected performing robots.
# @exports: evaluate_show_readiness

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from src.core.settings import get_settings
from src.domain.show_dag import validate_show_dag
from src.network.fleet_selection_store import get_fleet_selection_store
from src.services.studio_http_ops import _endpoint_for_track

if TYPE_CHECKING:
    from src.domain.track_entities import TrackEntity
    from src.services.studio_state_service import StudioStateService


def _final_pose_for_track(state: StudioStateService, tr: TrackEntity) -> Tuple[float, float]:
    end_x, end_y = float(tr.init_x), float(tr.init_y)
    traj_blocks = sorted(
        (b for b in state.blocks if b.track_id == tr.id and not b.is_ignored and b.block_type == "trajectory"),
        key=lambda b: b.start_time,
    )
    for blk in traj_blocks:
        arr = state.sampled_trajs.get(blk.ref_id)
        if arr is not None and len(arr) > 0:
            end_x, end_y = float(arr[-1, 1]), float(arr[-1, 2])
    return end_x, end_y


def _is_safety_locked(
    h: Dict[str, Any], rs: Dict[str, Any], cb: Dict[str, Any], rec: Any,
) -> Tuple[bool, str]:
    """Judge lock state by authority precedence: fresh health > live online SSE/health rs > cached callback."""
    keys = ("safety_locked", "estop_locked", "operational_state", "motion_state")
    if any(k in h for k in keys):
        op = str(h.get("operational_state") or "").upper()
        ms = str(h.get("motion_state") or "").upper()
        locked = bool(h.get("estop_locked") or h.get("safety_locked") or ms in ("ESTOP", "FAULT", "MANUAL_OVERRIDE") or op in ("ESTOP_LOCKED", "MAPPING"))
        return locked, (op or ms or "LOCKED")
    if rec is not None and getattr(rec, "online", False) and any(k in rs for k in keys):
        op = str(rs.get("operational_state") or "").upper()
        ms = str(rs.get("motion_state") or "").upper()
        locked = bool(rs.get("estop_locked") or rs.get("safety_locked") or ms in ("ESTOP", "FAULT", "MANUAL_OVERRIDE") or op in ("ESTOP_LOCKED", "MAPPING"))
        return locked, (op or ms or "LOCKED")
    op = str(cb.get("operational_state") or "").upper()
    ms = str(cb.get("motion_state") or "").upper()
    locked = bool(cb.get("safety_locked") or cb.get("estop_locked") or (rec and rec.fault) or ms in ("ESTOP", "FAULT", "MANUAL_OVERRIDE") or op in ("ESTOP_LOCKED", "MAPPING"))
    return locked, (op or ms or "LOCKED")


def evaluate_show_readiness(
    state: StudioStateService,
    selected_ids: Optional[List[str]] = None,
    health_map: Optional[Dict[str, Any]] = None,
    block_trajectory_collisions: bool = True,
) -> Dict[str, Any]:
    """Verify target IP, identity binding, safety/estop state, and spatial anti-collision before launch."""
    blockers: List[str] = []
    warnings: List[str] = []
    collision_warnings: List[str] = []

    if getattr(state.slam_client.state, "active", False):
        blockers.append("当前正在执行建图任务，请先结束建图后再启动演出")

    active_tracks = [tr for tr in state.tracks if not tr.muted]
    if not active_tracks:
        blockers.append("暂无可演出的启用轨道，请先添加机器人轨道")
        return {"ok": False, "blockers": blockers, "warnings": warnings, "collision_warnings": collision_warnings, "target_ids": []}

    sel_set = {str(s or "").strip().upper() for s in (selected_ids or []) if str(s or "").strip() and str(s).upper() != "ALL"}
    if selected_ids is not None and not sel_set and get_fleet_selection_store().get_robots():
        blockers.append("请先在顶部受控机群选择至少一台参演机器人")
        return {"ok": False, "blockers": blockers, "warnings": warnings, "collision_warnings": collision_warnings, "target_ids": []}
    if sel_set:
        target_tracks = [tr for tr in active_tracks if tr.target_id.strip().upper() in sel_set]
        if not target_tracks:
            blockers.append("当前勾选的机器人均无启用编排轨道，请先在舞台或顶部勾选参演机器人")
            return {"ok": False, "blockers": blockers, "warnings": warnings, "collision_warnings": collision_warnings, "target_ids": []}
    else:
        target_tracks = active_tracks

    target_ids = [tr.target_id.strip().upper() for tr in target_tracks]
    active_tids = {tr.id for tr in target_tracks if tr.id is not None}
    if not any(not b.is_ignored and b.track_id in active_tids for b in state.blocks):
        blockers.append("所选机器人任务链均为空，请先向轨道拖入轨迹或动作节点")
    ok_dag, err_dag = validate_show_dag(state.blocks, target_tracks)
    if not ok_dag and err_dag:
        blockers.append(err_dag)
    target_set = set(target_ids)
    conflicts = get_fleet_selection_store().get_all_identity_conflicts()
    cb_map = state.callback_listener.latest_by_target
    hmap = health_map if isinstance(health_map, dict) else {}

    for tr in target_tracks:
        tid = tr.target_id.strip().upper()
        ip, _port = _endpoint_for_track(state, tr)
        if not ip:
            blockers.append(f"[{tid}] 未配置有效设备地址")
        if tid in conflicts:
            blockers.append(f"[{tid}] 存在身份冲突(IP漂移)，请先在首页确认重绑")
        h = hmap.get(tid) if isinstance(hmap.get(tid), dict) else {}
        cb = cb_map.get(tid) if isinstance(cb_map.get(tid), dict) else {}
        rec = state.live_poses.get_record(tid)
        rs = rec.robot_state if (rec and isinstance(rec.robot_state, dict)) else {}
        op_state = str(h.get("operational_state") or rs.get("operational_state") or "").upper()
        is_locked, lock_tag = _is_safety_locked(h, rs, cb, rec)
        if is_locked:
            blockers.append(f"[{tid}] 处于安全锁定/急停状态({lock_tag})，请先复位")
        if h.get("needs_relocalization") or rs.get("needs_relocalization") or (rec and rec.needs_relocalization) or op_state == "NEEDS_RELOCALIZATION":
            blockers.append(f"[{tid}] 地图已切换待重定位，请先完成重定位后再启动演出")

    d_safe = max(0.3, float(get_settings().stage_defaults.safety_distance_m))
    live_poses = state.live_poses.get_all_stage_poses(selected_only=False)
    start_pts: List[Tuple[str, float, float]] = []
    end_pts: List[Tuple[str, float, float]] = []
    for tr in target_tracks:
        tid = tr.target_id.strip().upper()
        if tid in live_poses:
            lx, ly, _ = live_poses[tid]
            start_pts.append((tid, float(lx), float(ly)))
        else:
            start_pts.append((tid, float(tr.init_x), float(tr.init_y)))
        ex, ey = _final_pose_for_track(state, tr)
        end_pts.append((tid, ex, ey))

    for i in range(len(start_pts)):
        t1, x1, y1 = start_pts[i]
        for j in range(i + 1, len(start_pts)):
            t2, x2, y2 = start_pts[j]
            dist = math.hypot(x1 - x2, y1 - y2)
            if dist < d_safe - 1e-6:
                if block_trajectory_collisions:
                    blockers.append(f"初始站位防碰撞拦截: [{t1}] 与 [{t2}] 间距 {dist:.2f}m < 安全距离 {d_safe:.2f}m")
                else:
                    warnings.append(f"初始站位间距提醒: [{t1}] 与 [{t2}] 间距 {dist:.2f}m < 安全距离 {d_safe:.2f}m")

    coll_keys = target_set | {tr.name.strip().upper() for tr in target_tracks if getattr(tr, "name", "")}
    for c in state.collisions:
        ta = str(c.track_a).strip().upper()
        tb = str(c.track_b).strip().upper()
        if ta in coll_keys and tb in coll_keys:
            if block_trajectory_collisions:
                blockers.append(
                    f"轨迹时空冲突拦截: [{ta}] 与 [{tb}] 在 {c.start_time:.1f}s~{c.end_time:.1f}s 最小间距 {c.min_dist:.2f}m < {d_safe:.2f}m"
                )
            else:
                collision_warnings.append(
                    f"轨迹时空冲突提醒: [{ta}] 与 [{tb}] 在 {c.start_time:.1f}s~{c.end_time:.1f}s 最小间距 {c.min_dist:.2f}m < {d_safe:.2f}m"
                )

    for i in range(len(end_pts)):
        t1, x1, y1 = end_pts[i]
        for j in range(i + 1, len(end_pts)):
            t2, x2, y2 = end_pts[j]
            dist = math.hypot(x1 - x2, y1 - y2)
            if dist < d_safe * 0.8:
                if block_trajectory_collisions:
                    blockers.append(f"终点防碰撞拦截: [{t1}] 与 [{t2}] 终点间距 {dist:.2f}m 过近 (< {d_safe * 0.8:.2f}m)")
                else:
                    warnings.append(f"终点安全提醒: [{t1}] 与 [{t2}] 终点间距 {dist:.2f}m < {d_safe:.2f}m")
            elif dist < d_safe - 1e-6:
                warnings.append(f"终点安全提醒: [{t1}] 与 [{t2}] 终点间距 {dist:.2f}m < {d_safe:.2f}m")

    return {
        "ok": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "collision_warnings": collision_warnings,
        "target_ids": target_ids,
    }
