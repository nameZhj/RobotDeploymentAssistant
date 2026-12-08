# @file: src/services/ai_log_reporter.py
# @brief: Fleet-aware deduplicated log collector, disconnect-silence gate, lower-computer relay, and 8h/incident GitHub uploader.
# @exports: AiLogReporter, get_ai_log_reporter

from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

from src.core.diag_logger import set_diag_log_listener
from src.core.settings import get_settings
from src.protocol.receipt_bus import CommandReceipt, get_receipt_bus
from src.protocol.robot_http_client import RobotHttpClient
from src.services.ai_log_formatter import format_incident_markdown, format_periodic_markdown, normalize_error_fingerprint, slugify_code
from src.services.github_log_client import GithubLogUploader, load_github_log_config, save_github_log_config

_DEDUP_WINDOW_S = 300.0
_INCIDENT_DEBOUNCE_S = 20.0
_NOISE_CATS = frozenset({"HEARTBEAT", "TELEOP_PING", "SLAM_FRAME"})
_KEY_MILESTONE_CATS = frozenset({"SYNC_DANCE", "HTTP_POSTURE", "HTTP_DANCE", "HTTP_STOP", "NAV", "MAPPING", "TASK_CHAIN", "RECONNECTED", "SYSTEM"})


class AiLogReporter:
    """Collects upper+lower errors & milestones with strict disconnect silence, dedup, and 8h/incident GitHub upload."""

    def __init__(self, client: Optional[RobotHttpClient] = None) -> None:
        self._lock, self._stop_ev, self._thread = threading.RLock(), threading.Event(), None
        self._http = client or RobotHttpClient(timeout_s=2.5)
        self._cfg = load_github_log_config()
        self._uploader = GithubLogUploader(self._cfg)
        self._started, self._suppressed, self._pending_incident_at = False, 0, 0.0
        self._robot_conn: Dict[str, Dict[str, Any]] = {}
        self._dedup: Dict[str, Dict[str, Any]] = {}
        self._incident_errors: Dict[str, Dict[str, Any]] = {}
        self._periodic_errors: Dict[str, Dict[str, Any]] = {}
        self._timeline: Deque[Dict[str, Any]] = deque(maxlen=80)
        self._disconnect_notices: List[Dict[str, Any]] = []
        self._last_incident_meta: Tuple[str, str] = ("ALL", "FAULT")
        self._last_periodic_mono, self._period_start_wall = time.monotonic(), 0.0
        self._last_upload_ok, self._last_upload_msg, self._last_upload_at = None, "", ""
        try: self._app_version = str(get_settings().version)
        except Exception: self._app_version = "unknown"

    def start(self) -> None:
        with self._lock:
            if self._started and self._thread is not None and self._thread.is_alive(): return
            self._started = True
        self._stop_ev.clear(); get_receipt_bus().subscribe(self._on_receipt); set_diag_log_listener(self._on_diag_event)
        self._thread = threading.Thread(target=self._worker_loop, daemon=True, name="UpperAiLogReporter")
        self._thread.start()

    def stop(self) -> None:
        with self._lock: self._started = False
        get_receipt_bus().unsubscribe(self._on_receipt); set_diag_log_listener(None); self._stop_ev.set()
        if self._thread is not None and self._thread.is_alive(): self._thread.join(timeout=0.3)

    def has_any_online(self) -> bool:
        with self._lock: return any(st.get("state") == "ONLINE" for st in self._robot_conn.values())

    def _endpoint_meta_unlocked(self) -> Tuple[Dict[str, str], Dict[str, str]]:
        return ({rid: str(st.get("ip") or "") for rid, st in self._robot_conn.items() if st.get("ip")}, {rid: str(st.get("state") or "") for rid, st in self._robot_conn.items()})

    def _online_targets(self) -> List[Tuple[str, str, int, int]]:
        with self._lock:
            return [(rid, str(st.get("ip") or ""), int(st.get("port") or 8090), int(st.get("last_digest_seq") or 0)) for rid, st in self._robot_conn.items() if st.get("state") == "ONLINE" and st.get("ip")]

    def update_fleet_connectivity(self, health_map: Dict[str, Any], targets_map: Dict[str, Any]) -> None:
        """Track ONLINE -> MUTED_OFFLINE transitions and stop logging immediately after final disconnect notice."""
        try: self._update_fleet_connectivity_inner(health_map, targets_map)
        except Exception: pass

    def _update_fleet_connectivity_inner(self, health_map: Dict[str, Any], targets_map: Dict[str, Any]) -> None:
        now_s, now_m, now_w = datetime.now().strftime("%H:%M:%S"), time.monotonic(), time.time()
        all_ids = sorted(set(targets_map.keys()) | set(health_map.keys()))
        with self._lock:
            was_online = any(st.get("state") == "ONLINE" for st in self._robot_conn.values())
            for rid in all_ids:
                h = health_map.get(rid) if isinstance(health_map.get(rid), dict) else {}
                t = targets_map.get(rid) if isinstance(targets_map.get(rid), dict) else {}
                online = bool(h.get("online", False))
                ip, port = str(t.get("ip") or h.get("ip") or "").strip(), int(t.get("port") or 8090)
                st = self._robot_conn.setdefault(rid, {"state": "UNKNOWN", "miss": 0, "ip": ip, "port": port, "mode": "", "dance": "", "last_digest_seq": 0})
                if ip:
                    st["ip"], st["port"] = ip, port
                if online:
                    prev_st = st["state"]
                    st["state"], st["miss"] = "ONLINE", 0
                    st["mode"] = str(h.get("motion_state") or h.get("mode") or st.get("mode") or "")
                    st["dance"] = str(h.get("active_dance") or "")
                    if prev_st == "MUTED_OFFLINE":
                        self._timeline.append({"ts": now_s, "source": "upper", "robot_id": rid, "level": "INFO", "category": "RECONNECTED", "message": f"下位机重连恢复记录: {rid}@{ip}"})
                elif st["state"] == "UNKNOWN":
                    st["state"] = "MUTED_OFFLINE"
                elif st["state"] == "ONLINE":
                    st["miss"] = int(st.get("miss", 0)) + 1
                    if st["miss"] >= 2:
                        st["state"], st["miss"] = "MUTED_OFFLINE", 0
                        msg = f"下位机网络断开: {rid}@{ip or '-'}（已停止该机日志记录，待重连后恢复）"
                        self._timeline.append({"ts": now_s, "source": "upper", "robot_id": rid, "level": "ERROR", "category": "DISCONNECTED", "message": msg})
                        self._disconnect_notices.append({"robot_id": rid, "ip": ip or "-", "ts": now_s, "message": msg})
            now_online = any(st.get("state") == "ONLINE" for st in self._robot_conn.values())
            if not was_online and now_online and self._period_start_wall <= 0.0:
                self._last_periodic_mono, self._period_start_wall = now_m, now_w
            if not now_online:
                self._pending_incident_at = 0.0

    def _is_target_muted(self, robot_id: str) -> bool:
        if not any(st.get("state") == "ONLINE" for st in self._robot_conn.values()):
            return True
        toks = [x.strip().upper() for x in str(robot_id or "").split(",") if x.strip() and x.strip().upper() != "ALL"]
        if not toks:
            return False
        known = [self._robot_conn[x].get("state") for x in toks if x in self._robot_conn]
        return bool(known) and all(s != "ONLINE" for s in known)

    def _on_receipt(self, rec: CommandReceipt) -> None:
        try:
            rid_one = str(rec.robot_id or "").strip().upper()
            if rid_one and "," not in rid_one and rec.robot_ip:
                with self._lock:
                    if rid_one in self._robot_conn and not self._robot_conn[rid_one].get("ip"):
                        self._robot_conn[rid_one]["ip"] = str(rec.robot_ip).strip()
            self._ingest("upper", rec.robot_id, rec.category, rec.level, rec.code, rec.message)
        except Exception:
            pass

    def _on_diag_event(self, category: str, message: str, fields: Dict[str, Any]) -> None:
        try:
            lvl_raw = str(fields.get("level") or "").upper()
            lvl = "ERROR" if fields.get("ok") is False else ("WARN" if lvl_raw == "WARN" else "INFO")
            self._ingest("upper", str(fields.get("robot_id") or fields.get("target") or "").upper(), category, lvl, str(fields.get("code") or category).upper(), message)
        except Exception:
            pass

    def _ingest(self, source: str, robot_id: str, category: str, level: str, code: str, message: str) -> None:
        cat, lvl = str(category or "SYSTEM").strip().upper(), str(level or "INFO").strip().upper()
        if cat in _NOISE_CATS or (lvl == "INFO" and cat not in _KEY_MILESTONE_CATS):
            return
        clean_msg = str(message or "").strip()[:220]
        if not clean_msg:
            return
        is_err = lvl in ("ERROR", "WARN") or ("ERR" in cat) or ("FAIL" in cat)
        now_m, ts_s = time.monotonic(), datetime.now().strftime("%H:%M:%S")
        with self._lock:
            if source == "upper" and self._is_target_muted(robot_id):
                return
            if is_err:
                fp = normalize_error_fingerprint(source, robot_id, cat, code, clean_msg)
                rec = self._dedup.get(fp)
                if rec is not None and (now_m - float(rec["last_mono"])) < _DEDUP_WINDOW_S:
                    rec["count"] = int(rec["count"]) + 1
                    rec["last_ts"], rec["last_mono"] = ts_s, now_m
                    self._suppressed += 1
                    return
                if rec is None and len(self._dedup) >= 200:
                    self._dedup.pop(min(self._dedup, key=lambda k: float(self._dedup[k]["last_mono"])), None)
                entry = {"source": source, "robot_id": robot_id or "-", "category": cat, "code": code or cat, "count": int(rec["count"]) + 1 if rec else 1, "last_ts": ts_s, "last_mono": now_m, "message": clean_msg}
                self._dedup[fp] = self._incident_errors[fp] = self._periodic_errors[fp] = entry
                if source == "upper":
                    if self._pending_incident_at <= 0.0:
                        self._pending_incident_at = now_m
                    self._last_incident_meta = (robot_id or "FLEET", code or cat)
            self._timeline.append({"ts": ts_s, "source": source, "robot_id": robot_id or "-", "level": lvl, "category": cat, "message": clean_msg})

    def _pull_lower_digests(self, targets: List[Tuple[str, str, int, int]]) -> List[Dict[str, Any]]:
        if not targets:
            return []
        def _one(t: Tuple[str, str, int, int]) -> Optional[Dict[str, Any]]:
            resp = self._http.get_log_digest(t[1], since_seq=t[3], port=t[2])
            return {"_rid": t[0], **resp.data} if resp.ok and isinstance(resp.data, dict) else None
        with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
            rows = [r for r in pool.map(_one, targets) if r is not None]
        with self._lock:
            for d in rows:
                rid = str(d.get("_rid") or d.get("robot_id") or "")
                if rid in self._robot_conn:
                    rc = self._robot_conn[rid]
                    rc["last_digest_seq"] = max(int(rc.get("last_digest_seq") or 0), int(d.get("latest_seq") or 0))
                    rc["uptime_s"], rc["lower_total_errors"] = int(d.get("uptime_s") or 0), int(d.get("total_errors") or 0)
                for err in (d.get("errors") or []):
                    self._ingest(f"lower:{rid}", rid, str(err.get("category") or "AGENT"), str(err.get("level") or "ERROR"), str(err.get("category") or "AGENT"), str(err.get("message") or ""))
        return rows

    def _do_upload(self, repo_path: str, content: str, commit_msg: str) -> Tuple[bool, str]:
        with self._lock:
            uploader = self._uploader
        if not uploader.is_configured():
            return False, "未配置 Gitea/Git 日志 Token"
        ok, msg = uploader.upload_markdown(repo_path, content, commit_msg)
        with self._lock:
            self._last_upload_ok, self._last_upload_msg, self._last_upload_at = ok, msg, datetime.now().strftime("%H:%M:%S")
        return ok, msg

    def _worker_loop(self) -> None:
        while not self._stop_ev.wait(5.0):
            try:
                now_m = time.monotonic()
                with self._lock:
                    notices, online = list(self._disconnect_notices), self._online_targets()
                    self._disconnect_notices.clear()
                    period_s = max(1800.0, float(self._cfg.periodic_hours) * 3600.0)
                    do_inc = bool(online) and self._pending_incident_at > 0.0 and (now_m - self._pending_incident_at) >= _INCIDENT_DEBOUNCE_S
                    do_per = bool(online) and (now_m - self._last_periodic_mono) >= period_s
                    configured = self._uploader.is_configured()
                if notices and configured:
                    dt = datetime.now()
                    rids = "_".join(slugify_code(n["robot_id"]) for n in notices)[:24]
                    errs = [{"source": "upper", "robot_id": n["robot_id"], "category": "DISCONNECTED", "code": "NET_OFFLINE", "count": 1, "last_ts": n["ts"], "message": n["message"]} for n in notices]
                    with self._lock:
                        tl, sup = list(self._timeline)[-30:], self._suppressed
                        r_ips, r_states = self._endpoint_meta_unlocked()
                    md = format_incident_markdown({"title": f"Disconnect {rids}", "time": dt.strftime("%Y-%m-%d %H:%M:%S"), "trigger": "DISCONNECTED", "robots": ",".join(n["robot_id"] for n in notices), "robot_ips": r_ips, "robot_states": r_states, "version": self._app_version, "suppressed_duplicates": sup}, errs, tl)
                    self._do_upload(f"RobotLog/incidents/{dt.strftime('%Y-%m-%d')}/{dt.strftime('%H%M%S')}_upper_{rids}_DISCONNECTED.md", md, f"log(disconnect): {rids} offline")
                if configured and online:
                    if do_inc: self._flush_incident(online)
                    if do_per: self._flush_periodic(online)
            except Exception:
                pass

    def _flush_incident(self, online: List[Tuple[str, str, int, int]]) -> None:
        digests, dt = self._pull_lower_digests(online), datetime.now()
        with self._lock:
            self._pending_incident_at = 0.0
            errs, tl, sup = list(self._incident_errors.values()), list(self._timeline)[-30:], self._suppressed
            self._incident_errors.clear()
            rids, code = self._last_incident_meta
            r_ips, r_states = self._endpoint_meta_unlocked()
        if not errs:
            return
        r_slug, c_slug = slugify_code(rids), slugify_code(code)
        md = format_incident_markdown({"title": f"{r_slug} / {c_slug}", "time": dt.strftime("%Y-%m-%d %H:%M:%S"), "trigger": "ERROR_INCIDENT", "robots": ",".join(t[0] for t in online), "robot_ips": r_ips, "robot_states": r_states, "version": self._app_version, "suppressed_duplicates": sup}, errs, tl, digests)
        self._do_upload(f"RobotLog/incidents/{dt.strftime('%Y-%m-%d')}/{dt.strftime('%H%M%S')}_upper_{r_slug}_{c_slug}.md", md, f"log(incident): {r_slug} {c_slug}")

    def _flush_periodic(self, online: List[Tuple[str, str, int, int]]) -> None:
        self._pull_lower_digests(online)
        dt, now_m = datetime.now(), time.monotonic()
        with self._lock:
            errs, tl, sup = list(self._periodic_errors.values()), list(self._timeline)[-45:], self._suppressed
            start_s = datetime.fromtimestamp(self._period_start_wall or time.time()).strftime("%Y-%m-%d %H:%M:%S")
            self._periodic_errors.clear(); self._suppressed = 0
            self._last_periodic_mono, self._period_start_wall = now_m, time.time()
            robots_sum = [{"robot_id": rid, "ip": ip, "mode": self._robot_conn.get(rid, {}).get("mode", "-"), "active_dance": self._robot_conn.get(rid, {}).get("dance", "-"), "uptime_s": self._robot_conn.get(rid, {}).get("uptime_s", 0), "lower_total_errors": self._robot_conn.get(rid, {}).get("lower_total_errors", 0)} for rid, ip, _p, _s in online]
            hrs, (r_ips, _r_st) = self._cfg.periodic_hours, self._endpoint_meta_unlocked()
        md = format_periodic_markdown({"window_hours": hrs, "period_start": start_s, "time": dt.strftime("%Y-%m-%d %H:%M:%S"), "online_robots": ",".join(t[0] for t in online), "robot_ips": r_ips, "suppressed_duplicates": sup}, robots_sum, errs, tl)
        self._do_upload(f"RobotLog/periodic/{dt.strftime('%Y-%m-%d')}/fleet_{dt.strftime('%H%M')}.md", md, f"log(periodic): {dt.strftime('%Y-%m-%d %H:%M')}")

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            on = [rid for rid, st in self._robot_conn.items() if st.get("state") == "ONLINE"]
            muted = [rid for rid, st in self._robot_conn.items() if st.get("state") == "MUTED_OFFLINE"]
            return {"config": self._cfg.public_dict(), "online_robots": on, "muted_robots": muted, "logging_active": bool(on), "suppressed_duplicates": self._suppressed, "last_upload_ok": self._last_upload_ok, "last_upload_msg": self._last_upload_msg, "last_upload_at": self._last_upload_at}

    def reload_config(self, data: Dict[str, Any]) -> Dict[str, Any]:
        new_cfg = save_github_log_config(data or {})
        with self._lock: self._cfg, self._uploader = new_cfg, GithubLogUploader(new_cfg)
        return self.get_status()

    def test_github_connection(self) -> Tuple[bool, str]:
        with self._lock: uploader = self._uploader
        return uploader.test_connection()

    def upload_manual_snapshot(self) -> Tuple[bool, str]:
        online = self._online_targets()
        if not online: return False, "当前无在线机器人，按断连静默规则已跳过记录与上传"
        self._flush_periodic(online)
        with self._lock: return bool(self._last_upload_ok), self._last_upload_msg or "上传未完成"

    def sync_config_to_online_robots(self, include_token: bool = True) -> Tuple[bool, str]:
        online = self._online_targets()
        if not online: return False, "当前无在线机器人可同步配置"
        with self._lock:
            payload: Dict[str, Any] = {"enabled": self._cfg.enabled, "api_base": self._cfg.api_base, "repo": self._cfg.repo, "branch": self._cfg.branch, "periodic_hours": self._cfg.periodic_hours}
            if include_token and self._cfg.token.strip(): payload["token"] = self._cfg.token.strip()
        with ThreadPoolExecutor(max_workers=min(6, len(online))) as pool:
            res = list(pool.map(lambda t: (t[0], self._http.push_log_upload_config(t[1], payload, port=t[2])), online))
        fail_ids = [f"{rid}:{r.message}" for rid, r in res if not r.ok]
        return (False, f"部分下位机同步失败: {'; '.join(fail_ids)}") if fail_ids else (True, f"已同步云日志配置至在线下位机 [{','.join(rid for rid, _r in res)}]")


_REPORTER_LOCK, _REPORTER = threading.Lock(), None


def get_ai_log_reporter() -> AiLogReporter:
    """Return process-wide AiLogReporter singleton."""
    global _REPORTER
    with _REPORTER_LOCK:
        if _REPORTER is None: _REPORTER = AiLogReporter()
        return _REPORTER
