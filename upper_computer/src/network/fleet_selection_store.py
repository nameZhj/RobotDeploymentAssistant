# @file: src/network/fleet_selection_store.py
# @brief: Single-source-of-truth GlobalFleetSelectionStore separating global selectedRobotIds from mappingRobotId and tracking identity conflicts.
# @exports: GlobalFleetSelectionStore, get_fleet_selection_store

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

from src.network.robot_fleet_registry import get_fleet_registry
from src.protocol.receipt_bus import get_receipt_bus


class GlobalFleetSelectionStore:
    """Canonical reactive store unifying selected fleet targets while strictly isolating SLAM mapping target."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._mapping_robot_id: str = ""
        self._identity_conflicts: Dict[str, Dict[str, Any]] = {}
        self._subscribers: List[Callable[[Dict[str, Any]], None]] = []
        reg = get_fleet_registry()
        reg.subscribe(self._on_registry_changed)
        self._reconcile_with_registry()
        self._last_selected_ids: List[str] = self.get_selected_ids()
        self._prev_selected_ids: List[str] = list(self._last_selected_ids)

    def _refresh_selected_history(self) -> None:
        cur = self.get_selected_ids()
        with self._lock:
            if cur != self._last_selected_ids:
                self._prev_selected_ids = list(self._last_selected_ids)
                self._last_selected_ids = list(cur)

    def _on_registry_changed(self, _snap: Dict[str, str]) -> None:
        self._reconcile_with_registry()
        self._emit()

    def _reconcile_with_registry(self) -> None:
        reg = get_fleet_registry()
        ids = {str(r.get("id") or "").strip().upper() for r in reg.get_robots()}
        with self._lock:
            if self._mapping_robot_id and self._mapping_robot_id not in ids:
                self._mapping_robot_id = ""
            for dead in [k for k in self._identity_conflicts if k not in ids]:
                self._identity_conflicts.pop(dead, None)
            for cid in list(self._identity_conflicts.keys()):
                rec = self._identity_conflicts.get(cid) or {}
                peer_id = str(rec.get("peer_id") or "").strip().upper()
                reason = str(rec.get("reason") or "")
                if (peer_id and peer_id not in ids) or ("重复" in reason and len(ids) <= 1):
                    self._identity_conflicts.pop(cid, None)

    def get_robots(self) -> List[Dict[str, Any]]:
        return get_fleet_registry().get_robots()

    def get_selected_ids(self) -> List[str]:
        reg = get_fleet_registry()
        robots = reg.get_robots()
        all_ids = [str(r["id"]).strip().upper() for r in robots if str(r.get("id") or "").strip()]
        raw_sel = reg.get_selected()
        if "NONE" in raw_sel:
            return []
        if not raw_sel or "ALL" in raw_sel:
            return all_ids
        chosen = [sid for sid in raw_sel if sid in set(all_ids)]
        return chosen or all_ids

    def set_selected_ids(self, selected_ids: List[str]) -> List[str]:
        """Update canonical fleet selection without disturbing mapping_robot_id."""
        reg = get_fleet_registry()
        robots = reg.get_robots()
        valid = {str(r.get("id") or "").strip().upper() for r in robots}
        clean: List[str] = []
        for s in selected_ids or []:
            tok = str(s or "").strip().upper()
            if tok == "ALL":
                clean = [str(r["id"]).strip().upper() for r in robots if r.get("id")]
                break
            if tok in valid and tok not in clean:
                clean.append(tok)
        persist_sel = clean if clean else (["NONE"] if robots else [])
        reg.save_fleet(robots, persist_sel, sync_studio_db=True)
        return self.get_selected_ids()

    def get_mapping_robot_id(self) -> str:
        """Return strictly single-robot mapping ID (isolated from selected_ids)."""
        self._reconcile_with_registry()
        with self._lock:
            return self._mapping_robot_id

    def set_mapping_robot_id(self, robot_id: str) -> str:
        """Set isolated single-robot mapping ID; never mutates global selected_ids."""
        clean = str(robot_id or "").strip().upper()
        if "," in clean or clean == "ALL":
            clean = clean.split(",", 1)[0].strip() if "," in clean else ""
        with self._lock:
            changed = self._mapping_robot_id != clean
            self._mapping_robot_id = clean
        if changed:
            self._emit()
        return clean

    def set_identity_conflict(self, robot_id: str, info: Optional[Dict[str, Any]]) -> None:
        rid = str(robot_id or "").strip().upper()
        if not rid:
            return
        with self._lock:
            if info:
                changed = self._identity_conflicts.get(rid) != info
                self._identity_conflicts[rid] = dict(info)
            else:
                changed = rid in self._identity_conflicts
                self._identity_conflicts.pop(rid, None)
        if changed:
            self._emit()

    def get_identity_conflict(self, robot_id: str) -> Optional[Dict[str, Any]]:
        rid = str(robot_id or "").strip().upper()
        with self._lock:
            rec = self._identity_conflicts.get(rid)
            return dict(rec) if rec else None

    def get_all_identity_conflicts(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._identity_conflicts.items()}

    def is_identity_conflicted(self, target_str: str) -> Optional[str]:
        targets = [t.strip().upper() for t in (target_str or "").split(",") if t.strip() and t.strip().upper() != "ALL"]
        with self._lock:
            if not targets:
                targets = list(self._identity_conflicts.keys())
            for tid in targets:
                if tid in self._identity_conflicts:
                    return str(self._identity_conflicts[tid].get("reason") or f"机器人 [{tid}] 发生身份冲突")
        return None

    def confirm_rebind_identity(self, robot_id: str) -> Dict[str, Any]:
        """Accept newly reported robot_uuid for robot_id after operator confirmation."""
        rid = str(robot_id or "").strip().upper()
        with self._lock:
            info = self._identity_conflicts.get(rid)
        new_uuid = str((info or {}).get("actual_uuid") or "").strip().lower()
        if not new_uuid:
            return {"ok": False, "success": False, "msg": f"机器人 [{rid}] 当前无待确认的身份冲突"}
        get_fleet_registry().set_robot_uuid(rid, new_uuid, sync_studio_db=False, clear_duplicates=True)
        self.set_identity_conflict(rid, None)
        get_receipt_bus().emit(
            robot_id=rid, robot_uuid=new_uuid, robot_ip=str((info or {}).get("robot_ip") or ""),
            category="SAFETY", level="SUCCESS", code="IDENTITY_REBOUND",
            message=f"操作员已确认将机器人 [{rid}] 重绑至设备指纹 {new_uuid[:8]}",
        )
        return {"ok": True, "success": True, "robot_id": rid, "robot_uuid": new_uuid, "msg": f"已确认重绑机器人 [{rid}]"}

    def snapshot(self) -> Dict[str, Any]:
        self._refresh_selected_history()
        with self._lock:
            prev_sel = list(self._prev_selected_ids)
        return {
            "robots": self.get_robots(),
            "selected_ids": self.get_selected_ids(),
            "prev_selected_ids": prev_sel,
            "mapping_robot_id": self.get_mapping_robot_id(),
            "identity_conflicts": self.get_all_identity_conflicts(),
        }

    def subscribe(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if cb not in self._subscribers:
                self._subscribers.append(cb)

    def unsubscribe(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            self._subscribers = [fn for fn in self._subscribers if fn is not cb]

    def _emit(self) -> None:
        snap = self.snapshot()
        with self._lock:
            cbs = list(self._subscribers)
        for cb in cbs:
            try:
                cb(snap)
            except Exception:
                pass


_STORE_LOCK = threading.Lock()
_STORE: Optional[GlobalFleetSelectionStore] = None


def get_fleet_selection_store() -> GlobalFleetSelectionStore:
    """Return process-wide GlobalFleetSelectionStore singleton."""
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = GlobalFleetSelectionStore()
        return _STORE
