# @file: src/domain/show_dag.py
# @brief: Multi-robot DAG dependency & sync-wave helpers (UID assignment, Kahn cycle validation, topological alignment).
# @exports: get_block_uid, get_block_depends_on, get_block_sync_group, ensure_block_uids, validate_show_dag, compute_dag_layout

from __future__ import annotations

from collections import deque
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import uuid

from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity


def get_block_uid(blk: TimelineBlockEntity) -> str:
    """Return stable cross-robot node UID stored in block.extra."""
    return str((blk.extra or {}).get("node_uid") or "").strip()


def get_block_depends_on(blk: TimelineBlockEntity) -> List[str]:
    """Return deduplicated upstream node_uid list that must complete before blk starts."""
    raw = (blk.extra or {}).get("depends_on")
    if not isinstance(raw, (list, tuple)):
        return []
    out: List[str] = []
    seen: Set[str] = set()
    for item in raw:
        tok = str(item or "").strip()
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def get_block_sync_group(blk: TimelineBlockEntity) -> str:
    """Return normalized uppercase sync-wave group label (e.g. 'S1') or empty string."""
    return str((blk.extra or {}).get("sync_group") or "").strip().upper()


def ensure_block_uids(blocks: Sequence[TimelineBlockEntity]) -> Dict[str, TimelineBlockEntity]:
    """Ensure every block owns a unique node_uid and prune self/dangling depends_on references."""
    used: Set[str] = set()
    by_uid: Dict[str, TimelineBlockEntity] = {}
    for blk in blocks:
        if not isinstance(blk.extra, dict):
            blk.extra = {}
        uid = get_block_uid(blk)
        if not uid or uid in used:
            base = f"n_{blk.id}" if blk.id is not None else f"n_{uuid.uuid4().hex[:8]}"
            uid = base
            while uid in used:
                uid = f"{base}_{uuid.uuid4().hex[:4]}"
            blk.extra["node_uid"] = uid
        used.add(uid)
        by_uid[uid] = blk

    for blk in blocks:
        uid = get_block_uid(blk)
        deps = [d for d in get_block_depends_on(blk) if d != uid and d in by_uid]
        if deps:
            blk.extra["depends_on"] = deps
        elif "depends_on" in blk.extra:
            blk.extra.pop("depends_on", None)
    return by_uid


def _build_super_graph(
    blocks: Sequence[TimelineBlockEntity],
    tracks: Sequence[TrackEntity],
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Collapse sync_groups into super-nodes and collect directed edges for Kahn topological analysis."""
    ensure_block_uids(blocks)
    active_tids = {tr.id for tr in tracks if tr.id is not None and not tr.muted}
    active_blks = [b for b in blocks if not b.is_ignored and b.track_id in active_tids]
    if not active_blks:
        return {"supers": {}, "edges": [], "by_uid": {}, "block_super": {}}, ""

    by_uid = {get_block_uid(b): b for b in active_blks}
    supers: Dict[str, List[TimelineBlockEntity]] = {}
    block_super: Dict[str, str] = {}
    sync_tracks: Dict[str, Set[int]] = {}

    for blk in active_blks:
        uid = get_block_uid(blk)
        sg = get_block_sync_group(blk)
        if sg:
            skey = f"sync:{sg}"
            seen_t = sync_tracks.setdefault(sg, set())
            if blk.track_id in seen_t:
                return None, f"同一机器人轨道不能有两个节点同时加入同步组 [{sg}]"
            seen_t.add(blk.track_id)
        else:
            skey = f"node:{uid}"
        block_super[uid] = skey
        supers.setdefault(skey, []).append(blk)

    edges: List[Tuple[TimelineBlockEntity, str]] = []
    for tid in active_tids:
        t_blks = sorted(
            (b for b in active_blks if b.track_id == tid),
            key=lambda b: (round(b.start_time, 4), b.id or 0),
        )
        for idx in range(len(t_blks) - 1):
            edges.append((t_blks[idx], block_super[get_block_uid(t_blks[idx + 1])]))

    for blk in active_blks:
        uid = get_block_uid(blk)
        dst_s = block_super[uid]
        for dep_uid in get_block_depends_on(blk):
            src_blk = by_uid.get(dep_uid)
            if src_blk is None:
                continue
            src_s = block_super[dep_uid]
            if src_s == dst_s:
                return None, f"节点「{blk.title}」不能依赖同一同步组内的节点「{src_blk.title}」"
            edges.append((src_blk, dst_s))

    return {"supers": supers, "edges": edges, "by_uid": by_uid, "block_super": block_super}, ""


def validate_show_dag(
    blocks: Sequence[TimelineBlockEntity],
    tracks: Sequence[TrackEntity],
) -> Tuple[bool, str]:
    """Validate that cross-robot dependencies and sync waves form an acyclic DAG."""
    graph, err = _build_super_graph(blocks, tracks)
    if graph is None:
        return False, err
    supers: Dict[str, List[TimelineBlockEntity]] = graph["supers"]
    if not supers:
        return True, ""

    block_super: Dict[str, str] = graph["block_super"]
    adj: Dict[str, Set[str]] = {s: set() for s in supers}
    indeg: Dict[str, int] = {s: 0 for s in supers}
    for src_blk, dst_s in graph["edges"]:
        src_s = block_super[get_block_uid(src_blk)]
        if dst_s not in adj[src_s]:
            adj[src_s].add(dst_s)
            indeg[dst_s] += 1

    q = deque([s for s, deg in indeg.items() if deg == 0])
    visited = 0
    while q:
        cur = q.popleft()
        visited += 1
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)
    if visited != len(supers):
        return False, "跨机器人任务链存在循环依赖（或同步组次序冲突），请检查依赖连线"
    return True, ""


def compute_dag_layout(
    blocks: Sequence[TimelineBlockEntity],
    tracks: Sequence[TrackEntity],
) -> Dict[str, float]:
    """Topologically align sync-wave columns and stagger dependent blocks; mutates block.start_time."""
    graph, err = _build_super_graph(blocks, tracks)
    if graph is None:
        raise ValueError(err)
    supers: Dict[str, List[TimelineBlockEntity]] = graph["supers"]
    block_super: Dict[str, str] = graph["block_super"]
    if not supers:
        return {}

    adj_edges: Dict[str, List[Tuple[TimelineBlockEntity, str]]] = {s: [] for s in supers}
    unique_pairs: Dict[str, Set[str]] = {s: set() for s in supers}
    indeg: Dict[str, int] = {s: 0 for s in supers}
    for src_blk, dst_s in graph["edges"]:
        src_s = block_super[get_block_uid(src_blk)]
        adj_edges[src_s].append((src_blk, dst_s))
        if dst_s not in unique_pairs[src_s]:
            unique_pairs[src_s].add(dst_s)
            indeg[dst_s] += 1

    earliest: Dict[str, float] = {s: 0.0 for s in supers}
    q = deque([s for s, deg in indeg.items() if deg == 0])
    visited = 0
    out_times: Dict[str, float] = {}
    while q:
        cur = q.popleft()
        visited += 1
        st = round(earliest[cur], 2)
        for blk in supers[cur]:
            blk.start_time = st
            blk.duration = max(0.5, float(blk.duration))
            out_times[get_block_uid(blk)] = st
        for src_blk, dst_s in adj_edges[cur]:
            earliest[dst_s] = max(earliest[dst_s], round(src_blk.start_time + max(0.5, float(src_blk.duration)), 4))
        for dst_s in unique_pairs[cur]:
            indeg[dst_s] -= 1
            if indeg[dst_s] == 0:
                q.append(dst_s)
    if visited != len(supers):
        raise ValueError("跨机器人任务链存在循环依赖（或同步组次序冲突），无法拓扑对齐")
    return out_times
