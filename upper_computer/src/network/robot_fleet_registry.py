# @file: src/network/robot_fleet_registry.py
# @brief: Unified thread-safe robot fleet/endpoint store bridging http_robot_fleet.json and Stage Studio SQLite.
# @exports: RobotEndpoint, RobotFleetRegistry, get_fleet_registry, sync_db_path_from_fleet_map

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.core.paths import get_paths
from src.network.network_constants import get_default_http_port


@dataclass(frozen=True)
class RobotEndpoint:
    """Canonical network endpoint for a controlled robot."""
    id: str
    ip: str = ""
    port: int = 8090

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _canonical_fleet_path() -> Path:
    return get_paths().runtime_dir / "http_robot_fleet.json"


def _apply_ip_map_to_conn(conn: Any, ip_map: Dict[str, str], insert_when_nonempty: bool = False) -> int:
    """Apply `{TARGET_ID: ip}` updates onto an open `tracks` SQLite connection and insert missing fleet tracks."""
    from src.services.fleet_ip_sync import upsert_missing_fleet_tracks
    return upsert_missing_fleet_tracks(conn, ip_map, insert_when_nonempty=insert_when_nonempty)


def sync_db_path_from_fleet_map(ip_map: Dict[str, str], db_path: Optional[Path] = None, insert_when_nonempty: bool = True) -> int:
    """Update existing Studio SQLite tracks.robot_ip directly from `{TARGET_ID: ip}` mapping."""
    if not ip_map:
        return 0
    target_db = db_path or get_paths().db_path
    if not target_db.exists():
        return 0
    try:
        conn = sqlite3.connect(str(target_db), timeout=5.0)
        try:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tracks'").fetchone():
                return 0
            updated = _apply_ip_map_to_conn(conn, ip_map, insert_when_nonempty=insert_when_nonempty)
            if updated > 0:
                conn.commit()
            return updated
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return 0


class RobotFleetRegistry:
    """Thread-safe shared fleet registry backing both Web Console and Stage Studio."""

    def __init__(self, storage_file: Optional[Path] = None, default_port_override: Optional[int] = None) -> None:
        self._lock = threading.RLock()
        self._storage_file = storage_file or _canonical_fleet_path()
        self._default_port_override = int(default_port_override) if default_port_override else None
        self._robots: List[Dict[str, Any]] = []
        self._selected: List[str] = []
        self._ip_map: Dict[str, str] = {}
        self._port_map: Dict[str, int] = {}
        self._active_ip: str = ""
        self._subscribers: List[Callable[[Dict[str, str]], None]] = []
        self.reload()

    @property
    def storage_file(self) -> Path:
        return self._storage_file

    @property
    def default_port(self) -> int:
        return self._default_port_override if self._default_port_override else get_default_http_port()

    @property
    def is_canonical(self) -> bool:
        try:
            return self._storage_file.resolve() == _canonical_fleet_path().resolve()
        except OSError:
            return False

    def reload(self) -> None:
        with self._lock:
            self._robots.clear()
            self._selected.clear()
            self._ip_map.clear()
            self._port_map.clear()
            self._active_ip = ""
            if not self._storage_file.exists():
                return
            try:
                data = json.loads(self._storage_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            for item in data.get("robots") or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                rid = str(item["id"]).strip().upper()
                ip = str(item.get("ip", "")).strip()
                port = int(item.get("port") or self.default_port)
                uuid_s = str(item.get("uuid", "")).strip().lower()
                rec: Dict[str, Any] = {"id": rid, "ip": ip, "port": port}
                if uuid_s: rec["uuid"] = uuid_s
                self._robots.append(rec)
                if ip: self._ip_map[rid], self._port_map[rid], self._active_ip = ip, port, ip
            self._selected.extend(str(s).strip().upper() for s in (data.get("selected") or []) if str(s).strip())

    def get_robots(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._robots]

    def list_robots(self, selected_only: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            if selected_only and "NONE" in self._selected: return []
            if not selected_only or not self._selected or "ALL" in self._selected:
                return [dict(r) for r in self._robots]
            sel = set(self._selected)
            chosen = [dict(r) for r in self._robots if r.get("id") in sel]
            return chosen or [dict(r) for r in self._robots]

    def get_selected(self) -> List[str]:
        with self._lock:
            return list(self._selected)

    def get_ip_map(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._ip_map)

    def get_port_map(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._port_map)

    @property
    def active_robot_ip(self) -> str:
        with self._lock:
            return self._active_ip

    @active_robot_ip.setter
    def active_robot_ip(self, value: str) -> None:
        with self._lock:
            self._active_ip = (value or "").strip()

    def subscribe(self, cb: Callable[[Dict[str, str]], None]) -> None:
        with self._lock:
            if cb not in self._subscribers:
                self._subscribers.append(cb)

    def unsubscribe(self, cb: Callable[[Dict[str, str]], None]) -> None:
        with self._lock:
            self._subscribers = [fn for fn in self._subscribers if fn is not cb]

    def _emit(self, snapshot: Dict[str, str]) -> None:
        with self._lock:
            cbs = list(self._subscribers)
        for cb in cbs:
            try:
                cb(snapshot)
            except Exception:
                pass

    def save_fleet(self, robots: List[Any], selected: Optional[List[str]] = None, sync_studio_db: bool = True) -> Dict[str, Any]:
        with self._lock:
            clean, seen, prev_active = [], set(), self._active_ip
            ip_map, port_map, active_ip = {}, {}, ""
            prev_uuids = {r["id"]: str(r.get("uuid") or "").strip().lower() for r in self._robots if r.get("uuid")}
            for item in robots or []:
                rid = str(item.get("id", "") if isinstance(item, dict) else item).strip().upper()
                if not rid or rid == "ALL" or rid in seen: continue
                seen.add(rid)
                ip = str(item.get("ip", "")).strip() if isinstance(item, dict) else self._ip_map.get(rid, "")
                port = int((item.get("port") if isinstance(item, dict) else self._port_map.get(rid)) or self.default_port)
                uuid_s = str(item.get("uuid", "")).strip().lower() if isinstance(item, dict) and "uuid" in item else prev_uuids.get(rid, "")
                rec: Dict[str, Any] = {"id": rid, "ip": ip, "port": port}
                if uuid_s: rec["uuid"] = uuid_s
                clean.append(rec)
                if ip: ip_map[rid], port_map[rid], active_ip = ip, port, ip
            self._robots[:] = clean
            self._ip_map.clear(); self._ip_map.update(ip_map)
            self._port_map.clear(); self._port_map.update(port_map)
            self._active_ip = active_ip or (prev_active if prev_active in ip_map.values() else "")
            self._selected[:] = [str(s).strip().upper() for s in (selected or []) if str(s).strip()]
            try:
                self._storage_file.parent.mkdir(parents=True, exist_ok=True)
                self._storage_file.write_text(json.dumps({"robots": self._robots, "selected": self._selected}, ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError: pass
            canonical, snap, full_ip_map = self.is_canonical, dict(self._ip_map), {r["id"]: r["ip"] for r in self._robots}
        if canonical and sync_studio_db and full_ip_map: sync_db_path_from_fleet_map(full_ip_map)
        self._emit(snap); return {"success": True, "robots": self.get_robots(), "selected": self.get_selected()}

    def upsert_endpoint(self, target_id: str, ip: str, port: Optional[int] = None, sync_studio_db: bool = True, auto_select: bool = False) -> Dict[str, Any]:
        tgt, clean_ip, changed = (target_id or "A").strip().upper(), (ip or "").strip(), False
        with self._lock:
            robots, selected = [dict(r) for r in self._robots], list(self._selected)
            entry = next((r for r in robots if r["id"] == tgt), None)
            use_port = int(port) if port else (int(entry["port"]) if (entry is not None and entry.get("port")) else self.default_port)
            if clean_ip:
                if entry is not None: entry["ip"], entry["port"] = clean_ip, use_port
                else: robots.append({"id": tgt, "ip": clean_ip, "port": use_port})
                if (auto_select or not selected) and tgt not in selected: selected.append(tgt)
                changed = True
            elif entry is not None and entry.get("ip"):
                entry["ip"] = ""; changed = True
        if changed: self.save_fleet(robots, selected, sync_studio_db=sync_studio_db)
        return {"ok": bool(clean_ip), "target_id": tgt, "robot_ip": clean_ip, "port": use_port, "map": self.get_ip_map()}

    def set_robot_uuid(
        self, target_id: str, robot_uuid: str, sync_studio_db: bool = False, clear_duplicates: bool = False,
    ) -> None:
        tgt, clean_uuid = (target_id or "").strip().upper(), (robot_uuid or "").strip().lower()
        if not tgt: return
        with self._lock:
            robots = [dict(r) for r in self._robots]
            entry = next((r for r in robots if r.get("id") == tgt), None)
            if entry is None: return
            cleared = False
            if clear_duplicates and clean_uuid:
                for other in robots:
                    if other.get("id") != tgt and str(other.get("uuid") or "").strip().lower() == clean_uuid:
                        other["uuid"] = ""
                        cleared = True
            if not cleared and str(entry.get("uuid") or "").strip().lower() == clean_uuid: return
            entry["uuid"] = clean_uuid
            selected = list(self._selected)
        self.save_fleet(robots, selected, sync_studio_db=sync_studio_db)

    def remove_endpoint(self, target_id: str, sync_studio_db: bool = False) -> None:
        tgt = (target_id or "").strip().upper()
        if not tgt: return
        with self._lock:
            robots = [dict(r) for r in self._robots if r.get("id") != tgt]
            selected = [s for s in self._selected if s != tgt]
        self.save_fleet(robots, selected, sync_studio_db=sync_studio_db)

    def resolve_endpoint(
        self, target_id: str = "", explicit_ip: str = "", explicit_port: Optional[int] = None, allow_active_fallback: bool = True,
    ) -> Tuple[str, int]:
        tgt = (target_id or "").strip().upper()
        with self._lock:
            ip = (explicit_ip or "").strip() or self._ip_map.get(tgt, "")
            if not ip and allow_active_fallback and (not tgt or tgt == "ALL" or not self._ip_map): ip = self._active_ip
            if explicit_port: port = int(explicit_port)
            elif tgt and tgt in self._port_map: port = self._port_map[tgt]
            else:
                matched = next((r.get("port") for r in self._robots if ip and r.get("ip") == ip and r.get("port")), None)
                port = int(matched) if matched else self.default_port
            return ip, port

    def resolve_port_for_ip(self, robot_ip: str) -> Optional[int]:
        clean = (robot_ip or "").strip()
        if not clean: return None
        with self._lock:
            matched = next((r.get("port") for r in self._robots if r.get("ip") == clean and r.get("port")), None)
            return int(matched) if matched else None

    def candidate_ports(self, wanted_ids: Optional[set] = None) -> List[int]:
        ports: List[int] = []
        with self._lock:
            raw = [self._port_map.get(r) for r in (wanted_ids or ())] + [
                item.get("port") for item in self._robots if not wanted_ids or item.get("id") in wanted_ids
            ]
        for p in [*raw, self.default_port, 8090]:
            if p and int(p) not in ports: ports.append(int(p))
        return ports or [8090]

    def sync_studio_tracks(self, db: Any) -> int:
        if not self.is_canonical: return 0
        try:
            if db.db_path.resolve() != get_paths().db_path.resolve(): return 0
        except OSError: return 0
        self.reload()
        full_ip_map = {r["id"]: r["ip"] for r in self.get_robots()}
        if not full_ip_map: return 0
        with db.session() as conn:
            return _apply_ip_map_to_conn(conn, full_ip_map, insert_when_nonempty=True)


_REGISTRY_LOCK = threading.Lock()
_CACHED_REGISTRY: Optional[RobotFleetRegistry] = None
_CACHED_FLEET_PATH: Optional[Path] = None


def get_fleet_registry(reset: bool = False) -> RobotFleetRegistry:
    """Return process-wide canonical RobotFleetRegistry, auto-recreating if workspace root changes."""
    global _CACHED_REGISTRY, _CACHED_FLEET_PATH
    target = _canonical_fleet_path().resolve()
    with _REGISTRY_LOCK:
        if reset or _CACHED_REGISTRY is None or _CACHED_FLEET_PATH != target:
            _CACHED_REGISTRY = RobotFleetRegistry(storage_file=target)
            _CACHED_FLEET_PATH = target
        return _CACHED_REGISTRY
