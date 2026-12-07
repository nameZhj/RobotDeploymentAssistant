# @file: src/services/common_action_pool.py
# @brief: Multi-robot common action intersection engine with version/duration compatibility warnings and offline snapshot cache.
# @exports: CommonActionPoolEngine, get_common_action_pool

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set

from src.core.paths import get_paths
from src.network.fleet_selection_store import get_fleet_selection_store


def _snapshot_file() -> Path:
    return get_paths().runtime_dir / "robot_action_snapshots.json"


def _normalize_groups(groups: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    norm: List[Dict[str, Any]] = []
    for g in groups or []:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("group_id") or "G1").strip()
        title = str(g.get("title") or f"{gid} 动作组").strip()
        items: List[Dict[str, Any]] = []
        for it in g.get("items") or []:
            if not isinstance(it, dict):
                continue
            alias = str(it.get("alias") or it.get("action_id") or "").strip()
            if not alias:
                continue
            name = str(it.get("name") or alias).strip()
            dur_ms = int(it.get("duration_ms") or round(float(it.get("duration") or 0.0) * 1000))
            explicit_hash = str(it.get("version_hash") or "").strip()
            weak = not explicit_hash
            sig_src = f"{alias}|{name}|{dur_ms}|{it.get('select_key', '')}|{it.get('action_key', '')}"
            ver_hash = explicit_hash or hashlib.sha256(sig_src.encode("utf-8")).hexdigest()[:16]
            items.append({
                **it,
                "action_id": alias,
                "alias": alias,
                "name": name,
                "duration_ms": dur_ms,
                "version_hash": ver_hash,
                "weak_signature": weak,
                "group_id": gid,
                "group_title": title,
            })
        if items:
            norm.append({"group_id": gid, "title": title, "items": items})
    return norm


class CommonActionPoolEngine:
    """Computes real-time common action intersection across selected robots with offline snapshots & mismatch alerts."""

    def __init__(self, cache_file: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._cache_file = cache_file
        self._snapshots: Dict[str, Dict[str, Any]] = {}
        self._last_pool_ids: List[str] = []
        self._last_selected_ids: List[str] = []
        self._subscribers: List[Callable[[Dict[str, Any]], None]] = []
        self._load_cache()
        store = get_fleet_selection_store()
        self._last_selected_ids = list(store.get_selected_ids())
        store.subscribe(self._on_fleet_changed)

    def _file(self) -> Path:
        return self._cache_file if self._cache_file is not None else _snapshot_file()

    def _load_cache(self) -> None:
        p = self._file()
        if not p.is_file():
            return
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                with self._lock:
                    self._snapshots = {str(k).upper(): v for k, v in raw.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass

    def _save_cache(self) -> None:
        p = self._file()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                txt = json.dumps(self._snapshots, ensure_ascii=False, indent=2)
            tmp = p.with_name(f".{p.name}.tmp")
            tmp.write_text(txt, encoding="utf-8")
            tmp.replace(p)
        except OSError:
            pass

    def _on_fleet_changed(self, snap: Dict[str, Any]) -> None:
        sel = list(snap.get("selected_ids") or [])
        self.compute_common_pool(sel, trigger_reason="selection_changed")

    def update_robot_actions(self, robot_id: str, groups: List[Dict[str, Any]]) -> None:
        rid = str(robot_id or "").strip().upper()
        if not rid:
            return
        norm_groups = _normalize_groups(groups)
        with self._lock:
            self._snapshots[rid] = {"robot_id": rid, "updated_at": time.time(), "groups": norm_groups}
        self._save_cache()
        sel = get_fleet_selection_store().get_selected_ids()
        if not sel or rid in sel:
            self.compute_common_pool(sel or [rid], trigger_reason=f"robot_actions_updated:{rid}")

    def compute_common_pool(
        self,
        selected_ids: List[str],
        online_ids: Optional[Set[str]] = None,
        strict_hash: bool = False,
        trigger_reason: str = "",
    ) -> Dict[str, Any]:
        with self._lock:
            prev_sel = list(self._last_selected_ids)
        targets = [str(s or "").strip().upper() for s in selected_ids if str(s or "").strip() and str(s).upper() != "ALL"]
        if not targets:
            evt = self._record_diff([], [], trigger_reason, prev_selected_ids=prev_sel, groups=[])
            return {
                "groups": [], "total_count": 0, "action_ids": [], "per_robot_counts": {},
                "offline_cached_robots": [], "offline_uncached_robots": [],
                "compatibility_warnings_count": 0, "pool_diff": evt,
                "message": "请先选择至少一台机器人",
            }

        with self._lock:
            snaps = {tid: self._snapshots.get(tid) for tid in targets}

        offline_cached: List[str] = []
        offline_uncached: List[str] = []
        per_counts: Dict[str, int] = {}
        item_maps: Dict[str, Dict[str, Dict[str, Any]]] = {}
        base_groups: List[Dict[str, Any]] = []

        for tid in targets:
            snap = snaps.get(tid)
            is_online = True if online_ids is None else (tid in online_ids)
            if snap is None or not snap.get("groups"):
                offline_uncached.append(tid)
                continue
            if not is_online:
                offline_cached.append(tid)
            gs = snap["groups"]
            if not base_groups:
                base_groups = gs
            amap = {it["action_id"]: it for g in gs for it in g.get("items", []) if it.get("action_id")}
            item_maps[tid] = amap
            per_counts[tid] = len(amap)

        if offline_uncached or not item_maps:
            evt = self._record_diff(
                [], targets, trigger_reason,
                uncached_robots=offline_uncached, prev_selected_ids=prev_sel, groups=[],
            )
            return {
                "groups": [], "total_count": 0, "action_ids": [], "per_robot_counts": per_counts,
                "offline_cached_robots": offline_cached, "offline_uncached_robots": offline_uncached,
                "compatibility_warnings_count": 0, "pool_diff": evt,
                "message": (
                    f"机器人 [{','.join(offline_uncached)}] 离线且无动作库缓存，无法确认公有动作"
                    if offline_uncached else "未获取到选中机器人的动作清单"
                ),
            }

        common_ids = set.intersection(*(set(m.keys()) for m in item_maps.values()))
        merged: List[Dict[str, Any]] = []
        kept_ids: List[str] = []
        compat_warns = 0

        for g in base_groups:
            out_items: List[Dict[str, Any]] = []
            for it in g.get("items", []):
                aid = it["action_id"]
                if aid not in common_ids:
                    continue
                hashes = {item_maps[t][aid]["version_hash"] for t in item_maps}
                durs = [item_maps[t][aid].get("duration_ms", 0) for t in item_maps]
                dur_spread = (max(durs) - min(durs)) if durs else 0
                mismatch = len(hashes) > 1 or dur_spread > 200
                if strict_hash and len(hashes) > 1:
                    continue
                row = dict(it)
                if mismatch and len(item_maps) > 1:
                    compat_warns += 1
                    row["compatibility_warning"] = True
                    row["compatibility_detail"] = (
                        f"动作版本或时长存在差异 (时差 {dur_spread}ms)" if dur_spread > 200 else "跨机动作摘要签名存在差异"
                    )
                else:
                    row["compatibility_warning"] = False
                out_items.append(row)
                kept_ids.append(aid)
            if out_items:
                merged.append({**g, "items": out_items})

        evt = self._record_diff(
            kept_ids, targets, trigger_reason,
            uncached_robots=offline_uncached, prev_selected_ids=prev_sel, groups=merged,
        )
        return {
            "groups": merged,
            "total_count": len(kept_ids),
            "action_ids": kept_ids,
            "per_robot_counts": per_counts,
            "offline_cached_robots": offline_cached,
            "offline_uncached_robots": offline_uncached,
            "compatibility_warnings_count": compat_warns,
            "pool_diff": evt,
            "message": f"公有动作库 ({len(kept_ids)} 项)" if len(targets) > 1 else f"动作库 ({len(kept_ids)} 项)",
        }

    def _record_diff(
        self,
        next_ids: List[str],
        selected_ids: List[str],
        trigger_reason: str,
        uncached_robots: Optional[List[str]] = None,
        prev_selected_ids: Optional[List[str]] = None,
        groups: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            prev_set = set(self._last_pool_ids)
            next_set = set(next_ids)
            changed = prev_set != next_set
            prev_sel = list(prev_selected_ids) if prev_selected_ids is not None else list(self._last_selected_ids)
            sel_changed = prev_sel != list(selected_ids)
            evt = {
                "changed": changed,
                "selection_changed": sel_changed,
                "prev_ids": list(self._last_pool_ids),
                "next_ids": list(next_ids),
                "removed_action_ids": sorted(prev_set - next_set),
                "added_action_ids": sorted(next_set - prev_set),
                "selected_ids": list(selected_ids),
                "prev_selected_ids": prev_sel,
                "uncached_robots": list(uncached_robots or []),
                "groups": list(groups or []),
                "trigger_reason": trigger_reason,
            }
            self._last_pool_ids = list(next_ids)
            self._last_selected_ids = list(selected_ids)
            cbs = list(self._subscribers) if (changed or sel_changed) else []
        for cb in cbs:
            try:
                cb(evt)
            except Exception:
                pass
        return evt

    def subscribe(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            if cb not in self._subscribers:
                self._subscribers.append(cb)

    def unsubscribe(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            self._subscribers = [fn for fn in self._subscribers if fn is not cb]


_POOL_LOCK = threading.Lock()
_POOL: Optional[CommonActionPoolEngine] = None


def get_common_action_pool() -> CommonActionPoolEngine:
    """Return process-wide CommonActionPoolEngine singleton."""
    global _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = CommonActionPoolEngine()
        return _POOL
