# @file: src/persistence/action_repo.py
# @brief: SQLite repository managing real serial-synced actions and user-imported local motion assets.
# @exports: ActionRepository

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.core.paths import get_paths
from src.domain.action_entities import ActionEntity
from src.persistence.db_engine import StudioDatabase

_PREVIEW_NPZ_MAP = {
    "G3_KUNGFU": "preview/G1_KUNG_FU.npz",
    "G2_MOONWALK": "preview/G1_MOONWALK.npz",
    "G1_TIKTOK": "preview/G1_TIKTOK.npz",
    "G1_TURN_JUMP": "preview/G1_TURN_JUMP.npz",
    "G2_WAVE": "preview/G2_WAVE.npz",
    "G3_CYBER": "preview/G3_CYBER.npz",
}


class ActionRepository:
    """Provides searchable and filterable CRUD operations on choreography ActionEntity records."""

    def __init__(self, db: StudioDatabase) -> None:
        self.db = db

    def list_actions(self, keyword: str = "", robot_model: str = "ALL") -> List[ActionEntity]:
        sql = "SELECT * FROM actions WHERE 1=1"
        params: List[object] = []
        if keyword.strip():
            kw = f"%{keyword.strip()}%"
            sql += " AND (name LIKE ? OR lrmp_code LIKE ? OR CAST(no AS TEXT) LIKE ?)"
            params.extend([kw, kw, kw])
        if robot_model and robot_model != "ALL":
            sql += " AND robot_model = ?"
            params.append(robot_model)
        sql += " ORDER BY no ASC, id ASC"
        with self.db.session() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [self._row_to_action(r) for r in rows]

    def get_action(self, action_id: int) -> Optional[ActionEntity]:
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
            return self._row_to_action(row) if row else None

    def find_by_code_or_no(self, code_or_no: str) -> Optional[ActionEntity]:
        with self.db.session() as conn:
            row = conn.execute(
                "SELECT * FROM actions WHERE lrmp_code=? OR CAST(no AS TEXT)=? LIMIT 1",
                (code_or_no, code_or_no),
            ).fetchone()
            return self._row_to_action(row) if row else None

    def upsert_action(self, action: ActionEntity) -> ActionEntity:
        with self.db.session() as conn:
            if action.id is None:
                cur = conn.execute(
                    """INSERT INTO actions (no, name, category, lrmp_code, robot_model, duration,
                       motion_file_path, is_builtin, sync_status, allow_move, allow_stretch)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        action.no, action.name, action.category, action.lrmp_code,
                        action.robot_model, action.duration, action.motion_file_path,
                        int(action.is_builtin), action.sync_status,
                        int(action.allow_move), int(action.allow_stretch),
                    ),
                )
                action.id = cur.lastrowid
            else:
                conn.execute(
                    """UPDATE actions SET no=?, name=?, category=?, lrmp_code=?, robot_model=?,
                       duration=?, motion_file_path=?, is_builtin=?, sync_status=?,
                       allow_move=?, allow_stretch=? WHERE id=?""",
                    (
                        action.no, action.name, action.category, action.lrmp_code,
                        action.robot_model, action.duration, action.motion_file_path,
                        int(action.is_builtin), action.sync_status,
                        int(action.allow_move), int(action.allow_stretch), action.id,
                    ),
                )
        return action

    def list_group_meta(self) -> List[Dict[str, str]]:
        """Return ordered onboard action group metadata [{group_id, title}] persisted in schema_meta."""
        with self.db.session() as conn:
            row = conn.execute("SELECT value FROM schema_meta WHERE key='action_group_meta'").fetchone()
        if not row:
            return []
        try:
            raw = json.loads(row["value"] or "[]")
            if not isinstance(raw, list):
                return []
            out: List[Dict[str, str]] = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                gid = str(item.get("group_id") or "").strip()
                if not gid:
                    continue
                title = str(item.get("title") or "").strip() or f"{gid} 动作组"
                out.append({"group_id": gid, "title": title})
            return out
        except ValueError:
            return []

    @staticmethod
    def _load_custom_motions(conn) -> Dict[str, str]:
        row = conn.execute("SELECT value FROM schema_meta WHERE key='custom_action_motions'").fetchone()
        if not row:
            return {}
        try:
            raw = json.loads(row["value"] or "{}")
            return {str(k).strip().upper(): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
        except ValueError:
            return {}

    def bind_motion_file(self, action_id: int, motion_file_path: str) -> Optional[ActionEntity]:
        """Bind or clear a custom .npz preview file on an action and persist across serial resyncs."""
        paths = get_paths()
        default_csv = str(paths.g1_dance_csv) if paths.g1_dance_csv.exists() else ""
        clean_path = str(motion_file_path or "").strip()
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
            if row is None:
                return None
            code = str(row["lrmp_code"] or "").strip().upper()
            custom_map = self._load_custom_motions(conn)
            if clean_path:
                if code:
                    custom_map[code] = clean_path
                final_path = clean_path
            else:
                if code:
                    custom_map.pop(code, None)
                final_path = _PREVIEW_NPZ_MAP.get(code, default_csv)
            conn.execute("UPDATE actions SET motion_file_path=? WHERE id=?", (final_path, action_id))
            conn.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('custom_action_motions', ?)", (json.dumps(custom_map, ensure_ascii=False),))
            updated = conn.execute("SELECT * FROM actions WHERE id=?", (action_id,)).fetchone()
            return self._row_to_action(updated) if updated else None

    def clear_serial_actions(self) -> None:
        """Remove all serial-synced or legacy builtin actions while keeping custom local imports."""
        with self.db.session() as conn:
            conn.execute("DELETE FROM actions WHERE sync_status='serial' OR is_builtin=1")
            conn.execute("DELETE FROM schema_meta WHERE key='action_group_meta'")

    def replace_serial_actions(self, groups: List[Dict[str, Any]]) -> int:
        """Replace non-custom action entries strictly with groups returned from the serial port."""
        paths = get_paths()
        default_csv = str(paths.g1_dance_csv) if paths.g1_dance_csv.exists() else ""
        count = 0
        group_meta: List[Dict[str, str]] = []
        with self.db.session() as conn:
            custom_map = self._load_custom_motions(conn)
            conn.execute("DELETE FROM actions WHERE sync_status='serial' OR is_builtin=1")
            seq_no = 550001
            for grp in groups:
                gid = str(grp.get("group_id") or "G1").strip() or "G1"
                title = str(grp.get("title") or "").strip() or f"{gid} 动作组"
                grp_added = 0
                for item in grp.get("items") or []:
                    alias = str(item.get("alias") or "").strip()
                    if not alias:
                        continue
                    name = str(item.get("name") or alias).strip()
                    custom_p = str(custom_map.get(alias.upper()) or "").strip()
                    motion_path = custom_p if (custom_p and Path(custom_p).is_file()) else _PREVIEW_NPZ_MAP.get(alias, default_csv)
                    conn.execute(
                        """INSERT INTO actions (no, name, category, lrmp_code, robot_model, duration,
                           motion_file_path, is_builtin, sync_status, allow_move, allow_stretch)
                           VALUES (?, ?, ?, ?, 'G1', 14.0, ?, 0, 'serial', 0, 0)""",
                        (seq_no, name, gid, alias, motion_path),
                    )
                    seq_no += 1
                    count += 1
                    grp_added += 1
                if grp_added > 0:
                    group_meta.append({"group_id": gid, "title": title})
            conn.execute(
                "INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('action_group_meta', ?)",
                (json.dumps(group_meta, ensure_ascii=False),),
            )
        return count

    @staticmethod
    def _row_to_action(r: object) -> ActionEntity:
        return ActionEntity(
            id=r["id"], no=r["no"], name=r["name"], category=r["category"],
            lrmp_code=r["lrmp_code"], robot_model=r["robot_model"], duration=r["duration"],
            motion_file_path=r["motion_file_path"], is_builtin=bool(r["is_builtin"]),
            sync_status=r["sync_status"], allow_move=bool(r["allow_move"]),
            allow_stretch=bool(r["allow_stretch"]),
        )
