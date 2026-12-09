# @file: src/ros_bridge/mapping_session_manager.py
# @brief: High-level teleop SLAM mapping lifecycle manager handling posture prep, navctl start/finish/stop, and PCD discovery.
# @exports: MappingSessionManager

from __future__ import annotations

import json
from pathlib import Path
import shutil
import socket
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from src.config.agent_logger import log_agent_event
from src.ros_bridge.map_registry import (
    ensure_loc_map_present, ensure_unique_map_stem, is_primary_pcd_fresh,
    link_or_copy_pcd, record_active_map_meta, resolve_loc_data_dir,
    snapshot_primary_pcds, unlink_shared_primary_pcds, wait_fresh_pcd_stable,
)
from src.ros_bridge.pcd_preview_sampler import read_pcd_point_count
from src.ros_bridge.relocalize_helper import _read_onboard_last_pose
from src.ros_bridge.ros_inproc_helper import reset_inproc_publishers

if TYPE_CHECKING:
    from src.api.routes import LowerComputerContext


class MappingSessionManager:
    """Orchestrates teleop mapping start, cancel, save, and shared navigation posture preparation."""

    def __init__(self, ctx: LowerComputerContext) -> None:
        self.ctx, self._loc_lock, self._last_ros_pose = ctx, threading.Lock(), None
        self._boot_prewarm_started: bool = False

    def remember_last_ros_pose(self) -> Optional[Tuple[float, float, float]]:
        """Cache latest valid ROS map pose before stopping localization for dance/teleop."""
        st = self.ctx.slam_tap.get_live_state()
        p = st.get("pose") if isinstance(st.get("pose"), dict) else self.ctx.slam_tap.get_last_good_pose()
        if isinstance(p, dict) and "x" in p and "y" in p:
            self._last_ros_pose = (float(p["x"]), float(p["y"]), float(p.get("yaw", 0.0) or 0.0))
        return self._last_ros_pose

    @staticmethod
    def _is_nav_web_ready(host: str = "127.0.0.1", port: int = 8095) -> bool:
        try:
            with socket.create_connection((host, int(port)), timeout=0.15):
                return True
        except OSError:
            return False

    def _wait_nav_stack_ready(
        self, deadline: float, seed_pose: Optional[Tuple[float, float, float]],
        force_restart_tap: bool = False, wait_for_planner: bool = True,
    ) -> Tuple[bool, bool, bool]:
        ctx = self.ctx
        if force_restart_tap or not ctx.slam_tap.is_streaming() or ctx.slam_tap.mapping_mode or ctx.slam_tap.is_stale():
            ctx.slam_tap.start(mapping_mode=False)
        eff_seed = seed_pose or _read_onboard_last_pose()
        pose_t0, next_disc_ts, seed_count = time.monotonic(), 0.0, 0
        has_pose = nav_web_ready = planner_ready = False
        while time.monotonic() < deadline:
            st = ctx.slam_tap.get_live_state()
            has_pose = isinstance(st.get("pose"), dict) and "x" in st["pose"]
            now = time.monotonic()
            if not has_pose and eff_seed is not None:
                elapsed_p = now - pose_t0
                if (seed_count == 0 and elapsed_p >= 1.5) or (seed_count == 1 and elapsed_p >= 4.5):
                    seed_count += 1
                    ctx.ros_bridge.publish_initial_pose(eff_seed[0], eff_seed[1], eff_seed[2], xy_var=0.5, yaw_var=0.35)
            if not wait_for_planner:
                if has_pose: return nav_web_ready, planner_ready, True
                time.sleep(0.15); continue
            nav_web_ready = nav_web_ready or self._is_nav_web_ready()
            if not planner_ready and not nav_web_ready and now >= next_disc_ts:
                ep = ctx.discovery.discover_topics(force=True)
                planner_ready = "/move_base_simple/goal" in ep.subscribed_topics
                next_disc_ts = now + 2.5
            if has_pose and (nav_web_ready or planner_ready):
                time.sleep(0.2); return nav_web_ready, planner_ready, True
            time.sleep(0.2)
        return nav_web_ready, planner_ready, has_pose

    def prepare_posture_for_nav(self, action_label: str) -> Tuple[Optional[Tuple[int, Dict[str, Any]]], Optional[Dict[str, Any]]]:
        """Verify safety lock and walk posture up to GAIT before starting mapping or localization."""
        ctx = self.ctx
        if ctx.arbiter.is_estop_locked: return (409, {"ok": False, "code": "ESTOP_LOCKED", "action": action_label, "message": "急停锁定生效，禁止姿态切换"}), None
        if ctx.motion_udp is None: return None, None
        if ctx.arbiter.is_safety_locked and ctx.motion_exec.refresh_safety_lock():
            msg = ctx.arbiter.safety_lock_reason
            return (409, {"ok": False, "available": ctx.navctl.is_available(), "action": action_label, "reason": msg, "message": msg}), None
        ok_g, err_g, trace = ctx.motion_exec.ensure_gait_for_nav_detailed(allow_stand_from_passive=True)
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        if not ok_g:
            code = 503 if ("超时" in err_g or "未回复" in err_g or "socket" in err_g.lower()) else 409
            log_agent_event("NAVCTL", f"pre-posture failed for {action_label}: {err_g}", ok=False, trace=trace)
            return (code, {"ok": False, "available": ctx.navctl.is_available(), "action": action_label, "reason": err_g, "message": f"启动 {action_label} 前姿态预备失败: {err_g}", "posture_trace": trace}), trace
        return None, trace

    def inspect_post_nav_state(self, action_label: str) -> Optional[Dict[str, Any]]:
        """Poll G1 UDP state right after nav start and log warning if robot dropped out of GAIT."""
        ctx = self.ctx
        if ctx.arbiter.is_estop_locked:
            return (409, {"ok": False, "code": "ESTOP_LOCKED", "action": action_label, "message": "急停锁定生效，禁止姿态切换"}), None
        if ctx.motion_udp is None:
            return None
        ctx.motion_udp.sync_state(ctx.motion_exec._robot_id(), timeout_s=0.4)
        tr = ctx.motion_udp.tracker
        post = {"mode": tr.mode, "nav_input": tr.nav_input, "safety_locked": tr.is_safety_locked, "last_error": tr.last_error}
        if tr.mode in ("PASSIVE", "ESTOP", "FAULT") or tr.is_safety_locked:
            log_agent_event("NAVCTL_POST_DROP", f"{action_label} succeeded but robot in {tr.mode}", ok=False, nav_input=tr.nav_input, last_error=tr.last_error)
        return post

    def _stop_motion_best_effort(self) -> Dict[str, Any]:
        ctx = self.ctx
        cmd_stop = ctx.ros_bridge.stop_cmd_vel()
        udp_stop = ctx.motion_exec.execute("STOP").to_dict() if ctx.motion_udp is not None else None
        return {"cmd_vel_stop": cmd_stop, "udp_stop": udp_stop}

    def _probe_navctl_state(self) -> Tuple[Optional[bool], str]:
        st = self.ctx.navctl.execute("status", timeout_s=4.0)
        if st.ok and st.stdout:
            try:
                parsed = json.loads(st.stdout)
                if isinstance(parsed, dict):
                    return bool(parsed.get("alive")), str(parsed.get("mode") or "")
            except ValueError:
                pass
        return None, ""

    def schedule_boot_prewarm_localization(self) -> bool:
        """Warm up MID360/Open3D localization once at agent boot with zero motion or posture commands."""
        with self._loc_lock:
            if self._boot_prewarm_started: return False
            self._boot_prewarm_started = True
        def _worker() -> None:
            time.sleep(0.5)
            ctx = self.ctx
            if not ctx.navctl.is_available() or ctx.arbiter.is_estop_locked or ctx.navctl.active_mode == "mapping": return
            if ctx.ros_bridge.is_ros_master_reachable(): return
            self.ensure_localization_ready(wait_timeout_s=35.0, prepare_posture=False, allow_interrupt_mapping=False, wait_for_planner=False)
        threading.Thread(target=_worker, daemon=True, name="BootPrewarmLocalization").start()
        return True

    def ensure_localization_ready(
        self, wait_timeout_s: float = 35.0, prepare_posture: bool = True,
        allow_interrupt_mapping: bool = True, wait_for_planner: bool = True,
    ) -> Tuple[bool, str]:
        """Automatically start ROS localization and wait for ROS Master, slam_tap pose, and optional planner readiness."""
        ctx = self.ctx
        with self._loc_lock:
            t0 = time.monotonic()
            if not allow_interrupt_mapping and ctx.navctl.active_mode == "mapping": return True, ""
            if ctx.ros_bridge.is_ros_master_reachable() and ctx.navctl.active_mode != "mapping":
                if not ctx.slam_tap.is_streaming() or ctx.slam_tap.mapping_mode or ctx.slam_tap.is_stale():
                    ctx.slam_tap.start(mapping_mode=False)
                if ctx.safety.get_nav_mode() in ("", "stopped"): ctx.safety.set_nav_mode("localization")
                if wait_for_planner and not self._is_nav_web_ready():
                    self._wait_nav_stack_ready(time.monotonic() + min(10.0, float(wait_timeout_s)), self._last_ros_pose, wait_for_planner=True)
                return True, ""
            if not ctx.navctl.is_available(): return False, f"ROS Master ({ctx.cfg.ros_master_uri}) 不可达"
            if prepare_posture:
                if ctx.motion_udp is not None and ((ctx.motion_udp.tracker.mode or "").upper() in ("DANCE", "DANCING") or bool(ctx.motion_udp.tracker.active_dance)):
                    ctx.motion_udp.wait_for_state(lambda t: (t.mode or "").upper() not in ("DANCE", "DANCING") and not t.active_dance, timeout_s=5.0)
                err_resp, _ = self.prepare_posture_for_nav("localization")
                if err_resp is not None: return False, str(err_resp[1].get("message") or err_resp[1].get("reason") or "定位前姿态准备失败")
            alive, cur_mode = (self._probe_navctl_state() if ctx.navctl.active_mode != "mapping" else (None, "mapping"))
            if alive and cur_mode == "localization":
                log_agent_event("AUTO_LOCALIZATION_REUSE", "localization already booting, skipping restart", elapsed_s=round(time.monotonic() - t0, 2))
            else:
                ctx.slam_tap.stop(clear_pose=True); ensure_loc_map_present(ctx)
                action = "start localization" if (ctx.navctl.active_mode == "stopped" or alive is False) else "restart localization"
                res = ctx.navctl.execute(action, timeout_s=45.0); reset_inproc_publishers()
                if not res.ok: return False, res.reason or res.stderr or "自动启动定位导航失败"
            deadline = time.monotonic() + max(0.5, float(wait_timeout_s))
            while not ctx.ros_bridge.is_ros_master_reachable():
                if time.monotonic() >= deadline: return False, f"定位服务已启动，但 ROS Master ({ctx.cfg.ros_master_uri}) 等待超时"
                time.sleep(0.2)
            ctx.safety.set_nav_mode("localization")
            wait_dl = deadline if wait_for_planner else min(deadline, time.monotonic() + 4.0)
            nav_web_ok, planner_ok, has_pose = self._wait_nav_stack_ready(wait_dl, self._last_ros_pose, force_restart_tap=True, wait_for_planner=wait_for_planner)
            ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
            log_agent_event("AUTO_LOCALIZATION_READY", "auto-started localization", ok=True, elapsed_s=round(time.monotonic() - t0, 2), planner_ok=planner_ok, nav_web_ok=nav_web_ok, has_pose=has_pose, wait_for_planner=wait_for_planner)
            return True, ""

    def _pcd_search_dirs(self) -> List[Path]:
        disc = self.ctx.discovery.discover_pcd_maps()
        dirs = [Path(d) for d in (disc.get("search_dirs") or [])]
        if self.ctx.cfg.maps_dir not in dirs:
            dirs.append(self.ctx.cfg.maps_dir)
        return dirs

    def start_mapping(self, data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Ensure GAIT posture, unlink shared primary map hardlinks, start mapping via navctl, and tap live cloud."""
        ctx = self.ctx
        if ctx.arbiter.is_estop_locked: return 409, {"ok": False, "code": "ESTOP_LOCKED", "message": "急停锁定生效，禁止启动建图"}
        if ctx.task_chain.state.status in ("PREPARING", "READY", "RUNNING", "PAUSED", "WAITING_BARRIER"): return 409, {"ok": False, "code": "STATE_CONFLICT", "message": "任务链正在执行中，禁止启动建图"}
        trace: Optional[Dict[str, Any]] = None
        if bool(data.get("prepare_posture", True)):
            err_resp, trace = self.prepare_posture_for_nav("mapping")
            if err_resp is not None: return err_resp

        dirs = self._pcd_search_dirs()
        unlink_shared_primary_pcds(dirs); ensure_loc_map_present(ctx)
        ctx.slam_tap.stop(clear_pose=True); ctx.safety.set_nav_mode("mapping")
        res = ctx.navctl.execute("restart mapping", timeout_s=45.0)
        reset_inproc_publishers()
        if res.ok:
            ctx.safety.set_nav_mode("mapping"); ctx.discovery.discover_topics(force=False); ctx.slam_tap.start(mapping_mode=True)
        elif not ctx.navctl.active_mode:
            ctx.safety.set_nav_mode("")

        out = res.to_dict(); out["nav_mode"] = "mapping" if res.ok else ""
        if not out.get("message"): out["message"] = "遥控建图已启动" if res.ok else (res.reason or "启动遥控建图失败")
        if trace is not None: out["posture_trace"] = trace
        if res.ok and (post := self.inspect_post_nav_state("mapping")) is not None: out["post_state"] = post
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        log_agent_event("MAPPING_START", out["message"], ok=res.ok)
        return (200 if res.ok else (503 if not res.available else 400)), out

    def cancel_mapping(self, _data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Stop motion, stop SLAM tap, and explicitly exit navigation mode without saving map."""
        ctx = self.ctx; stop_diag = self._stop_motion_best_effort()
        ctx.slam_tap.stop(clear_pose=True); res = ctx.navctl.execute("stop"); reset_inproc_publishers()
        ctx.safety.set_nav_mode("stopped"); ctx.arbiter.evaluate_and_apply("RELEASE")
        ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())
        out = res.to_dict(); out["nav_exited"], out["motion_stop"] = bool(res.ok), stop_diag
        out["message"] = "已取消建图并退出导航模式" if res.ok else f"取消建图退出导航失败: {res.reason or res.stderr}"
        log_agent_event("MAPPING_CANCEL", out["message"], ok=res.ok)
        return (200 if res.ok else (503 if not res.available else 400)), out

    def save_mapping(self, data: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        """Finish mapping (up to 300s + flush-stability recovery for >2GB PCD), link archive, and exit nav."""
        ctx = self.ctx; raw_name = str(data.get("map_name", "") or "slam_scan").strip()
        stop_diag = self._stop_motion_best_effort(); ctx.slam_tap.stop(clear_pose=True)
        dirs = self._pcd_search_dirs(); before_snap, started_wall = snapshot_primary_pcds(dirs), time.time()

        res_fin = ctx.navctl.execute("finish-mapping", timeout_s=300.0); res_stop = ctx.navctl.execute("stop", timeout_s=30.0)
        reset_inproc_publishers(); ctx.safety.set_nav_mode("stopped")
        ctx.arbiter.evaluate_and_apply("RELEASE"); ctx.slam_tap.set_robot_state(ctx.safety.build_robot_state())

        fresh = wait_fresh_pcd_stable(dirs, before_snap, started_wall, max_wait_s=(20.0 if res_fin.ok else 45.0))
        recovered, finish_ok = (not res_fin.ok) and (fresh is not None), bool(res_fin.ok or (fresh is not None))
        saved_path, unique_stem, onboard_sha, onboard_size, onboard_points = "", raw_name or "slam_scan", "", 0, 0
        if finish_ok:
            saved_path, unique_stem, onboard_sha = self._resolve_and_alias_saved_pcd(raw_name, fresh, before_snap, started_wall)
            if saved_path and Path(saved_path).is_file():
                onboard_size, onboard_points = Path(saved_path).stat().st_size, read_pcd_point_count(Path(saved_path))
                ctx.active_map_id, ctx.active_map_hash, ctx.active_map_logical_hash, ctx.needs_relocalization = unique_stem, onboard_sha, onboard_sha, True
                ctx.cas_maps.ensure_bundle_async(unique_stem, Path(saved_path), display_name=unique_stem)

        ok = bool(finish_ok and res_stop.ok)
        if not finish_ok:
            free_mb = int(shutil.disk_usage(dirs[0] if dirs else ctx.cfg.maps_dir).free // (1024 * 1024)) if (dirs or ctx.cfg.maps_dir.exists()) else -1
            msg = f"{res_fin.reason or '保存建图失败'}（机载可用空间约 {free_mb}MB）"
        else:
            msg = f"已保存建图点云并退出导航模式 ({saved_path or unique_stem})" if ok else (res_stop.reason or "退出导航模式失败")
        out: Dict[str, Any] = {
            **res_fin.to_dict(), "ok": ok, "finish_ok": finish_ok, "recovered_from_rc1": recovered,
            "nav_exited": bool(res_stop.ok), "stop_result": res_stop.to_dict(), "saved_path": saved_path,
            "onboard_size_bytes": onboard_size, "onboard_point_count": onboard_points, "onboard_sha256": onboard_sha,
            "download_url": f"/api/v1/slam/map.pcd?path={quote(saved_path)}" if saved_path else "",
            "map_name": unique_stem, "motion_stop": stop_diag, "message": msg,
        }
        log_agent_event("MAPPING_SAVE", msg, ok=ok, saved_path=saved_path, recovered=recovered, nav_exited=bool(res_stop.ok))
        return (200 if ok else (503 if not res_fin.available else 400)), out

    def _resolve_and_alias_saved_pcd(self, raw_name: str, preferred_src: Optional[Path] = None, before_snap: Optional[Dict[str, Tuple[int, int]]] = None, started_wall: float = 0.0) -> Tuple[str, str, str]:
        disc = self.ctx.discovery.discover_pcd_maps()
        maps, search_dirs = disc.get("maps") or [], [Path(d) for d in (disc.get("search_dirs") or [])]
        if self.ctx.cfg.maps_dir.exists() and self.ctx.cfg.maps_dir not in search_dirs: search_dirs.append(self.ctx.cfg.maps_dir)
        unique_stem = ensure_unique_map_stem(raw_name, search_dirs, reserved=("scans", "map"))
        chosen = str(preferred_src) if (preferred_src is not None and preferred_src.is_file()) else (next((m["path"] for m in maps if Path(m["path"]).name in ("map.pcd", "scans.pcd")), maps[0]["path"]) if maps else "")
        if not chosen: return "", unique_stem, ""
        src = Path(chosen)
        if not src.exists(): return str(src), unique_stem, ""
        target_dir = self.ctx.cfg.maps_dir if self.ctx.cfg.maps_dir.exists() else src.parent
        try:
            alias = target_dir / f"{unique_stem}.pcd"; link_or_copy_pcd(src, alias)
            loc_map = resolve_loc_data_dir(search_dirs, self.ctx.cfg.maps_dir) / "map.pcd"
            need_sync = (not loc_map.is_file()) or loc_map.stat().st_size <= 0 or (src.resolve() != loc_map.resolve() and not is_primary_pcd_fresh(loc_map, before_snap or {}, started_wall))
            if need_sync and alias.is_file() and alias.resolve() != loc_map.resolve(): link_or_copy_pcd(alias, loc_map)
            meta = record_active_map_meta(self.ctx, unique_stem, alias, active_target=(loc_map if loc_map.is_file() else src))
            return str(alias), unique_stem, str(meta.get("sha256") or "")
        except OSError:
            return str(src), unique_stem, ""
