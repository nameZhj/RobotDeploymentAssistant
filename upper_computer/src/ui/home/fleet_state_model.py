# @file: src/ui/home/fleet_state_model.py
# @brief: Pure-Python fleet list, multi-select >=1 invariant, backend rebound sync, and summary formatting model.
# @exports: FleetStateModel

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from src.services.robot_ip_discovery_service import apply_discovered_robot_to_list


class FleetStateModel:
    """In-memory fleet configuration, health cache, and anti-race selection model."""

    def __init__(self, default_port: int = 8090) -> None:
        self.default_port = int(default_port or 8090)
        self.fleet: List[Dict[str, Any]] = []
        self.selected_targets: set[str] = set()
        self.health_map: Dict[str, Dict[str, Any]] = {}
        self.selection_edit_seq = 0
        self.saving_selection_count = 0

    @staticmethod
    def normalize_robot(item: Any, def_port: int) -> Optional[Dict[str, Any]]:
        if isinstance(item, str):
            rid = item.strip().upper()
            return {"id": rid, "ip": "", "port": def_port} if rid and rid != "ALL" else None
        if isinstance(item, dict) and item.get("id"):
            rid = str(item.get("id") or "").strip().upper()
            if not rid or rid == "ALL":
                return None
            return {
                "id": rid,
                "ip": str(item.get("ip") or "").strip(),
                "port": int(item.get("port") or def_port),
            }
        return None

    def apply_backend_sync(
        self,
        fleet_list: Any,
        rebound_map: Optional[Dict[str, Any]] = None,
        selected_list: Optional[List[str]] = None,
        force_replace: bool = False,
    ) -> Tuple[bool, bool]:
        changed, sel_changed = False, False
        if isinstance(fleet_list, list):
            parsed = [n for x in fleet_list if (n := self.normalize_robot(x, self.default_port)) is not None]
            if force_replace or parsed != self.fleet:
                keep_ids = {r["id"] for r in parsed}
                for gone in set(self.health_map) - keep_ids:
                    self.health_map.pop(gone, None)
                    self.selected_targets.discard(gone)
                    sel_changed = True
                self.fleet, changed = parsed, True

        for rid, meta in (rebound_map or {}).items():
            if isinstance(meta, dict) and meta.get("ip"):
                np_ = int(meta.get("port") or self.default_port)
                for r in self.fleet:
                    if r["id"] == rid and (r["ip"] != meta["ip"] or r["port"] != np_):
                        r["ip"], r["port"], changed = meta["ip"], np_, True

        if isinstance(selected_list, list) and self.fleet:
            valid = {r["id"] for r in self.fleet}
            toks = [x for raw in selected_list if (x := str(raw or "").strip().upper()) == "ALL" or x in valid]
            next_eff = [r["id"] for r in self.fleet] if "ALL" in toks else toks
            if next_eff and next_eff != self.effective_selected():
                self.selected_targets = {"ALL"} if (len(self.fleet) > 1 and len(next_eff) == len(self.fleet)) else set(next_eff)
                changed, sel_changed = True, True

        if not self.fleet and self.selected_targets:
            self.selected_targets.clear()
            changed, sel_changed = True, True
        elif self.fleet and not self.effective_selected():
            self.selected_targets = {self.fleet[0]["id"]} if len(self.fleet) == 1 else {"ALL"}
            changed, sel_changed = True, True
        return changed, sel_changed

    def effective_selected(self) -> List[str]:
        if not self.fleet:
            return []
        ids = [r["id"] for r in self.fleet]
        if "ALL" in self.selected_targets or all(r in self.selected_targets for r in ids):
            return list(ids)
        return [r for r in ids if r in self.selected_targets]

    def targets_map(self) -> Dict[str, Dict[str, Any]]:
        return {
            r["id"]: {"ip": r.get("ip", ""), "port": int(r.get("port") or self.default_port)}
            for r in self.fleet
        }

    def summary_text(self) -> str:
        if not self.fleet:
            return "暂无机器人 (请先添加)"
        eff = self.effective_selected()
        if not eff:
            return "未选择机器 (请点击卡片勾选)"
        if len(eff) == 1:
            return f"Robot {eff[0]}"
        tag = "全选" if len(eff) == len(self.fleet) else "多选"
        return f"{tag} [{','.join(eff)}] (共 {len(eff)} 台)"

    def command_prefix(self) -> str:
        eff = self.effective_selected()
        return f"{','.join(eff)}|" if eff else "ALL|"

    def click_robot(self, robot_id: str, is_multi: bool) -> Tuple[bool, Optional[str]]:
        if not self.fleet:
            return False, None
        ids = [r["id"] for r in self.fleet]
        if not is_multi:
            self.selected_targets = {robot_id}
            return True, None
        if "ALL" in self.selected_targets:
            self.selected_targets = set(ids) - {robot_id} or {robot_id}
            return True, None
        if robot_id in self.selected_targets:
            if len(self.selected_targets) <= 1:
                return False, "[TARGET] 至少保留 1 台受控机器人"
            self.selected_targets.discard(robot_id)
            return True, None
        self.selected_targets.add(robot_id)
        if len(ids) > 1 and all(r in self.selected_targets for r in ids):
            self.selected_targets = {"ALL"}
        return True, None

    def toggle_select_all(self) -> Tuple[bool, Optional[str]]:
        if not self.fleet:
            return False, "[TARGET] 当前尚未添加机器人，请先点击「添加机器人」"
        if len(self.effective_selected()) == len(self.fleet):
            if len(self.fleet) <= 1:
                return False, None
            self.selected_targets = {self.fleet[0]["id"]}
            return True, "[TARGET] 至少保留 1 台受控机器人，已切换为仅选首台"
        self.selected_targets = {self.fleet[0]["id"]} if len(self.fleet) == 1 else {"ALL"}
        return True, None

    def upsert_robot_by_id(
        self,
        robot_id: str,
        ip: str,
        port: Optional[int] = None,
        health: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        rid = str(robot_id or "").strip().upper()
        use_port = int(port or self.default_port)
        was_empty = not self.fleet
        info = apply_discovered_robot_to_list(self.fleet, rid, str(ip or "").strip(), use_port)
        self.fleet = info["robots"]
        for gone in info["displaced_ids"]:
            self.health_map.pop(gone, None)
        if info["action"] == "added":
            if was_empty:
                self.selected_targets = {rid}
            elif "ALL" in self.selected_targets:
                self.selected_targets = {r["id"] for r in self.fleet if r["id"] != rid}
        if isinstance(health, dict):
            self.health_map[rid] = dict(health)
        return info

    def add_robot(self, robot_id: str, ip: str, port: Optional[int] = None) -> Tuple[str, int]:
        info = self.upsert_robot_by_id(robot_id, ip, port)
        return info["id"], info["port"]

    def update_robot_endpoint(
        self, old_id: Optional[str], new_id: str, ip: str, port: Optional[int] = None
    ) -> Tuple[str, int]:
        clean_new = str(new_id or "").strip().upper()
        clean_ip = str(ip or "").strip()
        use_port = int(port or self.default_port)
        clean_old = str(old_id or "").strip().upper() if old_id else ""
        idx = next((i for i, r in enumerate(self.fleet) if r["id"] == clean_old), -1) if clean_old else -1
        if idx < 0:
            return self.add_robot(clean_new, clean_ip, use_port)
        self.fleet[idx] = {"id": clean_new, "ip": clean_ip, "port": use_port}
        self.fleet = [r for i, r in enumerate(self.fleet) if i == idx or r["id"] != clean_new]
        if clean_old != clean_new:
            if clean_old in self.selected_targets:
                self.selected_targets.discard(clean_old)
                self.selected_targets.add(clean_new)
            if clean_old in self.health_map:
                self.health_map[clean_new] = self.health_map.pop(clean_old)
        return clean_new, use_port

    def remove_robot(self, robot_id: str) -> None:
        self.fleet = [r for r in self.fleet if r["id"] != robot_id]
        self.health_map.pop(robot_id, None)
        self.selected_targets.discard(robot_id)
        if not self.fleet:
            self.selected_targets.clear()
        elif not self.effective_selected():
            self.selected_targets = {self.fleet[0]["id"]}
