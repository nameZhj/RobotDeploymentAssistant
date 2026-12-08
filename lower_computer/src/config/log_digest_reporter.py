# @file: src/config/log_digest_reporter.py
# @brief: Deduplicated key-event digest buffer and 8h/incident standalone GitHub fallback uploader for lower computer.
# @exports: LowerLogDigestReporter

from __future__ import annotations

from collections import deque
from datetime import datetime
import re
import socket
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

from src.config.github_log_client import GithubLogUploader, load_github_log_config, save_github_log_config
from src.config.robot_config_reader import RobotConfigReader
from src.config.ros_env_config import RosEnvConfig

_DEDUP_WINDOW_S = 300.0
_INCIDENT_DEBOUNCE_S = 20.0
_UPPER_RELAY_GRACE_S = 120.0
_NOISE_CATS = frozenset({"HEARTBEAT", "TELEOP_PING", "SLAM_FRAME"})
_KEY_CATS = frozenset({
    "SCHEDULED_ACTION_FIRED", "SCHEDULED_ACTION_ABORTED", "SCHEDULED_ACTION_ABORT_ALL",
    "SCHEDULED_PREPARE_FAIL", "DEADLINE_MISSED", "POSTURE_RECOVER", "POSTURE_GUARD",
    "DANCE_STOP_NAV", "DANCE_MODE_PREP", "SAFETY", "UDP", "HTTP_POSTURE", "HTTP_DANCE",
    "HTTP_STOP", "HTTP_ENSURE_GAIT", "NAV", "MAPPING", "TASK_CHAIN", "SYSTEM",
})
_VOLATILE_RE = re.compile(r"\b(?:batch|req|run)_[0-9A-Za-z_-]+|\d+\.\d+|\b\d{4,}\b")


def _norm_fp(category: str, message: str) -> str:
    txt = _VOLATILE_RE.sub("#", f"{category.upper()}|{message.strip()}")
    return re.sub(r"\s+", " ", txt)[:180]


def _slug(raw: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw or "ERR").strip())
    return (s.strip("_") or "ERR")[:32]


class LowerLogDigestReporter:
    """Thread-safe lower-computer log digest collector with offline GitHub fallback."""

    def __init__(self, cfg: RosEnvConfig, config_reader: RobotConfigReader) -> None:
        self._cfg = cfg
        self._config_reader = config_reader
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._gh_cfg = load_github_log_config(cfg.cache_dir)
        self._uploader = GithubLogUploader(self._gh_cfg)
        self._seq = 0
        self._events: Deque[Dict[str, Any]] = deque(maxlen=100)
        self._dedup: Dict[str, Dict[str, Any]] = {}
        self._suppressed = 0
        self._total_errors = 0
        self._started_at = time.time()
        self._last_upper_pull_mono = 0.0
        self._pending_incident_at = 0.0
        self._last_incident_cat = "FAULT"
        self._last_periodic_mono = time.monotonic()
        self._last_upload_ok: Optional[bool] = None
        self._last_upload_msg = ""
        self._last_upload_at = ""

    def _robot_id(self) -> str:
        try:
            return str(self._config_reader.read_robot_id().get("robot_id") or "A").strip().upper() or "A"
        except Exception:
            return "A"

    def _robot_ip(self) -> str:
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("180.201.6.137", 3000))
            ip = str(sock.getsockname()[0] or "").strip()
            if ip and not ip.startswith("127."):
                return ip
        except Exception:
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        try:
            for addr in (self._config_reader.read_network_summary().get("ipv4_addresses") or []):
                ip = str(addr or "").strip()
                if ip and not ip.startswith("127."):
                    return ip
        except Exception:
            pass
        return "-"

    def record_event(self, category: str, message: str, fields: Optional[Dict[str, Any]] = None) -> None:
        try:
            self._record_event_inner(category, message, fields)
        except Exception:
            pass

    def _record_event_inner(self, category: str, message: str, fields: Optional[Dict[str, Any]] = None) -> None:
        cat = str(category or "AGENT").strip().upper()
        if cat in _NOISE_CATS:
            return
        meta = dict(fields or {})
        lvl_raw = str(meta.get("level") or "").upper()
        is_err = (meta.get("ok") is False) or (lvl_raw in ("ERROR", "WARN")) or ("ERR" in cat) or ("FAIL" in cat)
        if not is_err and cat not in _KEY_CATS:
            return
        lvl = "ERROR" if (meta.get("ok") is False or "ERR" in cat or "FAIL" in cat or lvl_raw == "ERROR") else ("WARN" if lvl_raw == "WARN" else "INFO")
        now_wall, now_mono = time.time(), time.monotonic()
        ts_str = datetime.fromtimestamp(now_wall).strftime("%H:%M:%S")
        compact_msg = str(message or "").strip()[:220]
        extra = " ".join(f"{k}={v}" for k, v in meta.items() if k not in ("ok", "level") and v not in (None, ""))[:120]
        full_msg = f"{compact_msg} ({extra})" if extra else compact_msg

        with self._lock:
            if is_err:
                self._total_errors += 1
                fp = _norm_fp(cat, compact_msg)
                rec = self._dedup.get(fp)
                if rec is not None and (now_mono - float(rec["last_mono"])) < _DEDUP_WINDOW_S:
                    rec["count"] = int(rec["count"]) + 1
                    rec["last_ts"] = ts_str
                    rec["last_mono"] = now_mono
                    self._suppressed += 1
                    return
                if rec is None and len(self._dedup) >= 128:
                    oldest_k = min(self._dedup, key=lambda k: float(self._dedup[k]["last_mono"]))
                    self._dedup.pop(oldest_k, None)
                cnt = int(rec["count"]) + 1 if rec is not None else 1
                self._dedup[fp] = {
                    "category": cat, "level": lvl, "message": full_msg,
                    "count": cnt, "first_ts": rec["first_ts"] if rec else ts_str,
                    "last_ts": ts_str, "last_mono": now_mono,
                }
                if self._pending_incident_at <= 0.0:
                    self._pending_incident_at = now_mono
                self._last_incident_cat = cat
            self._seq += 1
            self._events.append({"seq": self._seq, "ts": ts_str, "level": lvl, "category": cat, "message": full_msg})

    def mark_upper_polled(self) -> None:
        with self._lock:
            self._last_upper_pull_mono = time.monotonic()

    def get_digest_snapshot(self, since_seq: int = 0) -> Dict[str, Any]:
        rid, rip = self._robot_id(), self._robot_ip()
        with self._lock:
            evs = [dict(e) for e in self._events if int(e["seq"]) > int(since_seq)][-40:]
            errs = sorted(self._dedup.values(), key=lambda x: float(x["last_mono"]), reverse=True)[:20]
            clean_errs = [{k: v for k, v in e.items() if k != "last_mono"} for e in errs]
            return {
                "ok": True,
                "robot_id": rid,
                "robot_ip": rip,
                "uptime_s": int(max(0.0, time.time() - self._started_at)),
                "latest_seq": self._seq,
                "total_errors": self._total_errors,
                "suppressed_duplicates": self._suppressed,
                "errors": clean_errs,
                "events": evs,
            }

    def get_upload_status(self) -> Dict[str, Any]:
        rid, rip = self._robot_id(), self._robot_ip()
        with self._lock:
            return {
                "ok": True,
                "robot_id": rid,
                "robot_ip": rip,
                "config": self._gh_cfg.public_dict(),
                "upper_relay_active": (time.monotonic() - self._last_upper_pull_mono) <= _UPPER_RELAY_GRACE_S,
                "last_upload_ok": self._last_upload_ok,
                "last_upload_msg": self._last_upload_msg,
                "last_upload_at": self._last_upload_at,
                "total_errors": self._total_errors,
                "suppressed_duplicates": self._suppressed,
            }

    def update_config(self, data: Dict[str, Any]) -> Dict[str, Any]:
        new_cfg = save_github_log_config(self._cfg.cache_dir, data or {})
        with self._lock:
            self._gh_cfg = new_cfg
            self._uploader = GithubLogUploader(new_cfg)
        return {"ok": True, "config": new_cfg.public_dict(), "message": "已更新下位机云日志配置"}

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(target=self._worker_loop, daemon=True, name="LowerGithubLogReporter")
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.3)

    def _format_md(self, title: str, rid: str, rip: str, errs: List[Dict[str, Any]], evs: List[Dict[str, Any]], sup: int, max_bytes: int) -> str:
        now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rtag = f"{rid}@{rip}" if rip and rip != "-" else rid
        lines = [
            f"# {title}", "",
            f"- **Origin**: `lower_computer` (standalone offline fallback)",
            f"- **Robot**: `{rtag}`", f"- **RobotIP**: `{rip}`", f"- **Time**: `{now_s}`",
            f"- **UptimeSec**: {int(max(0.0, time.time() - self._started_at))}",
            f"- **SuppressedDuplicates**: {sup}", "",
            "## Deduplicated Errors", "",
            "| Level | Robot@IP | Category | Count | Last | Message |",
            "|---|---|---|---|---|---|",
        ]
        if errs:
            for e in errs[:20]:
                msg = str(e.get("message") or "").replace("|", "/").replace("\n", " ")[:160]
                lines.append(f"| {e.get('level','ERR')} | {rtag} | {e.get('category','')} | {e.get('count',1)} | {e.get('last_ts','')} | {msg} |")
        else:
            lines.append(f"| INFO | {rtag} | SYSTEM | 1 | - | No errors recorded in window |")
        lines.extend(["", "## Key Timeline (Recent)", "", "```text"])
        for ev in evs[-30:]:
            lines.append(f"{ev['ts']} [{rtag}] [{ev['level']}] [{ev['category']}] {ev['message']}")
        if not evs:
            lines.append("(no key events)")
        lines.append("```")
        out = "\n".join(lines) + "\n"
        raw = out.encode("utf-8")
        if len(raw) > max_bytes:
            out = raw[: max_bytes - 48].decode("utf-8", errors="ignore") + "\n```\n...(truncated)\n"
        return out

    def _worker_loop(self) -> None:
        while not self._stop_ev.wait(5.0):
            try:
                now_m = time.monotonic()
                with self._lock:
                    uploader = self._uploader
                    period_s = max(1800.0, float(self._gh_cfg.periodic_hours) * 3600.0)
                    relay_recent = self._last_upper_pull_mono > 0.0 and (now_m - self._last_upper_pull_mono) <= _UPPER_RELAY_GRACE_S
                    do_inc = self._pending_incident_at > 0.0 and (now_m - self._pending_incident_at) >= _INCIDENT_DEBOUNCE_S
                    do_per = (now_m - self._last_periodic_mono) >= period_s
                    if not uploader.is_configured() or relay_recent or (not do_inc and not do_per):
                        continue
                    errs = sorted(self._dedup.values(), key=lambda x: float(x["last_mono"]), reverse=True)[:20]
                    evs = list(self._events)[-30:]
                    sup = self._suppressed
                    cat_slug = _slug(self._last_incident_cat)
                    if do_inc:
                        self._pending_incident_at = 0.0
                    if do_per:
                        self._last_periodic_mono = now_m
                rid, rip = self._robot_id(), self._robot_ip()
                rtag = f"{rid}@{rip}" if rip and rip != "-" else rid
                dt = datetime.now()
                day, hm, hms = dt.strftime("%Y-%m-%d"), dt.strftime("%H%M"), dt.strftime("%H%M%S")
                if do_inc:
                    md = self._format_md(f"Lower Incident: {rtag} / {cat_slug}", rid, rip, errs, evs, sup, 14336)
                    ok, msg = uploader.upload_markdown(f"RobotLog/incidents/{day}/{hms}_lower_{rid}_{cat_slug}.md", md, f"log(incident): lower {rtag} {cat_slug}")
                    with self._lock:
                        self._last_upload_ok, self._last_upload_msg, self._last_upload_at = ok, msg, dt.strftime("%H:%M:%S")
                if do_per:
                    md = self._format_md(f"Lower Periodic 8h Summary: {rtag}", rid, rip, errs, evs, sup, 32768)
                    ok, msg = uploader.upload_markdown(f"RobotLog/periodic/{day}/lower_{rid}_{hm}.md", md, f"log(periodic): lower {rtag} {day} {hm}")
                    with self._lock:
                        self._last_upload_ok, self._last_upload_msg, self._last_upload_at = ok, msg, dt.strftime("%H:%M:%S")
            except Exception:
                pass
