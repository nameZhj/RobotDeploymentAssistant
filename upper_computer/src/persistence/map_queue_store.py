# @file: src/persistence/map_queue_store.py
# @brief: Per-(task, map, robot_target_id) persistent playback queue save/restore helpers.
# @exports: save_map_robot_queues, restore_map_robot_queues, delete_queues_for_map

from __future__ import annotations

from datetime import datetime
import json
from typing import Any, Dict, List, Optional, Sequence

from src.domain.timeline_entities import TimelineBlockEntity
from src.domain.track_entities import TrackEntity
from src.persistence.db_engine import StudioDatabase


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _robot_key(track: TrackEntity) -> str:
    return (track.target_id or f"TRACK_{track.track_no}").strip().upper()


def save_map_robot_queues(
    db: StudioDatabase,
    task_id: int,
    map_id: Optional[int],
    tracks: Sequence[TrackEntity],
    blocks: Sequence[TimelineBlockEntity],
) -> int:
    """Bind each track's current timeline playback queue to (task_id, map_id, robot_target_id)."""
    if map_id is None:
        return 0
    now = _now()
    by_track: Dict[int, List[TimelineBlockEntity]] = {}
    for blk in blocks:
        by_track.setdefault(int(blk.track_id), []).append(blk)

    saved_cnt = 0
    with db.session() as conn:
        for tr in tracks:
            tid = int(tr.id or 0)
            rkey = _robot_key(tr)
            rows = sorted(by_track.get(tid, []), key=lambda b: (float(b.start_time), b.id or 0))
            payload = [
                {
                    "block_type": b.block_type,
                    "ref_id": int(b.ref_id),
                    "code_no": b.code_no,
                    "title": b.title,
                    "start_time": float(b.start_time),
                    "duration": float(b.duration),
                    "is_ignored": int(bool(b.is_ignored)),
                    "extra": b.extra if isinstance(b.extra, dict) else {},
                }
                for b in rows
            ]
            conn.execute(
                """INSERT OR REPLACE INTO map_robot_queues
                   (task_id, map_id, robot_target_id, blocks_json, updated_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (int(task_id), int(map_id), rkey, json.dumps(payload, ensure_ascii=False), now),
            )
            saved_cnt += 1
    return saved_cnt


def restore_map_robot_queues(
    db: StudioDatabase,
    task_id: int,
    map_id: Optional[int],
    tracks: Sequence[TrackEntity],
) -> int:
    """Clear current live queue and restore saved (task_id, map_id, robot_target_id) blocks if saved."""
    restored = 0
    with db.session() as conn:
        conn.execute("DELETE FROM track_blocks WHERE task_id=?", (int(task_id),))
        if map_id is None:
            return 0
        valid_trajs = {
            int(r["id"])
            for r in conn.execute("SELECT id FROM trajectories WHERE map_id=? OR map_id IS NULL", (int(map_id),)).fetchall()
        }
        action_ids: set[int] = set()
        code_to_act: Dict[str, int] = {}
        for r in conn.execute("SELECT id, lrmp_code, no FROM actions").fetchall():
            aid = int(r["id"])
            action_ids.add(aid)
            if r["lrmp_code"]:
                code_to_act[str(r["lrmp_code"]).strip().upper()] = aid
            code_to_act[str(r["no"]).strip().upper()] = aid

        q_rows = conn.execute(
            "SELECT robot_target_id, blocks_json FROM map_robot_queues WHERE task_id=? AND map_id=?",
            (int(task_id), int(map_id)),
        ).fetchall()
        saved_map = {str(r["robot_target_id"]).strip().upper(): str(r["blocks_json"] or "[]") for r in q_rows}

        for tr in tracks:
            raw_json = saved_map.get(_robot_key(tr))
            if not raw_json:
                continue
            try:
                items = json.loads(raw_json)
            except ValueError:
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                btype = str(item.get("block_type") or "action")
                ref_id = int(item.get("ref_id") or 0)
                code_no = str(item.get("code_no") or "")
                if btype == "trajectory":
                    if ref_id not in valid_trajs:
                        continue
                elif ref_id not in action_ids:
                    ref_id = code_to_act.get(code_no.strip().upper(), 0)
                extra_raw: Any = item.get("extra")
                extra_str = json.dumps(extra_raw if isinstance(extra_raw, dict) else {}, ensure_ascii=False)
                conn.execute(
                    """INSERT INTO track_blocks (task_id, track_id, block_type, ref_id, code_no,
                       title, start_time, duration, is_ignored, extra_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        int(task_id), int(tr.id or 0), btype, ref_id, code_no,
                        str(item.get("title") or ""), float(item.get("start_time") or 0.0),
                        max(0.5, float(item.get("duration") or 5.0)), int(bool(item.get("is_ignored"))), extra_str,
                    ),
                )
                restored += 1
    return restored


def delete_queues_for_map(db: StudioDatabase, map_id: int) -> None:
    """Delete any persisted robot playback queues bound to map_id."""
    with db.session() as conn:
        conn.execute("DELETE FROM map_robot_queues WHERE map_id=?", (int(map_id),))
