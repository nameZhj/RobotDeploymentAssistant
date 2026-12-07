# @file: src/config/robot_config_reader.py
# @brief: Reads authentic onboard robot_id, lora_recv_group.yaml dance_map, license, and hardware machine ID.
# @exports: RobotConfigReader

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import socket
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from src.config.ros_env_config import RosEnvConfig


def _parse_dance_map_yaml(raw_text: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Parse dance_map and motion axis limits from lora_recv_group.yaml without external YAML deps."""
    motion: Dict[str, float] = {"forward_axis": 0.60, "lateral_axis": 0.50, "turn_axis": 0.70}
    for key in ("forward_axis", "lateral_axis", "turn_axis"):
        m = re.search(rf"^\s*{key}\s*:\s*([0-9.]+)", raw_text, re.MULTILINE)
        if m:
            try:
                motion[key] = float(m.group(1))
            except ValueError:
                pass

    pattern = re.compile(r"^\s*([A-Za-z0-9_]+)\s*:\s*\[([^\]]+)\](?:\s*#\s*(.*))?$")
    groups_map: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    cur_gid: Optional[str] = None
    seen = set()

    for line in raw_text.splitlines():
        s = line.strip()
        if not s or s.startswith("dance_map:"):
            continue
        if s.startswith("#") and ("group" in s.lower() or "组" in s):
            gm = re.search(r"Group\s*(\d+)", s, re.IGNORECASE)
            gid = f"G{gm.group(1)}" if gm else f"G{len(order) + 1}"
            cur_gid = gid
            if gid not in groups_map:
                groups_map[gid] = {"group_id": gid, "title": f"{gid} 动作组", "items": []}
                order.append(gid)
            continue
        m = pattern.match(line)
        if not m:
            continue
        alias = m.group(1).strip()
        if alias in seen:
            continue
        seen.add(alias)
        keys = [k.strip() for k in m.group(2).split(",") if k.strip()]
        comment = (m.group(3) or "").strip()
        name = comment.split(" RL_")[0].strip() if comment else alias
        gid = cur_gid or (alias.split("_", 1)[0] if alias.startswith(("G1_", "G2_", "G3_")) else "G1")
        if gid not in groups_map:
            groups_map[gid] = {"group_id": gid, "title": f"{gid} 动作组", "items": []}
            order.append(gid)
        groups_map[gid]["items"].append({
            "alias": alias,
            "name": name or alias,
            "keys": keys,
            "select_key": keys[0] if len(keys) > 0 else "",
            "action_key": keys[1] if len(keys) > 1 else "",
            "comment": comment,
            "cmd": f"DANCE,{alias}",
        })
    return [groups_map[g] for g in order if groups_map[g]["items"]], motion


class RobotConfigReader:
    """Reads real onboard files and hardware identity; returns honest unavailable metadata when absent."""

    def __init__(self, cfg: Optional[RosEnvConfig] = None) -> None:
        self.cfg = cfg or RosEnvConfig()
        self._cached_machine_id_info: Optional[Dict[str, Any]] = None
        self._robot_id_cache: Optional[Tuple[int, Dict[str, Any]]] = None
        self._dance_reg_cache: Optional[Tuple[int, Dict[str, Any]]] = None

    def read_robot_id(self) -> Dict[str, Any]:
        env_id = os.environ.get("ROBOT_ID", "").strip().upper()
        try:
            st = self.cfg.robot_id_file.stat()
            if self._robot_id_cache is not None and self._robot_id_cache[0] == st.st_mtime_ns:
                return dict(self._robot_id_cache[1])
            val = self.cfg.robot_id_file.read_text(encoding="utf-8", errors="ignore").strip().upper()
            if val and val != "ALL":
                res = {"robot_id": val, "source": str(self.cfg.robot_id_file), "configured": True}
                self._robot_id_cache = (st.st_mtime_ns, res)
                return dict(res)
        except OSError:
            self._robot_id_cache = None
        if env_id and env_id != "ALL":
            return {"robot_id": env_id, "source": "ENV:ROBOT_ID", "configured": True}
        return {"robot_id": "UNCONFIGURED", "source": str(self.cfg.robot_id_file), "configured": False}

    def read_dance_registry(self) -> Dict[str, Any]:
        try:
            st = self.cfg.lora_yaml_file.stat()
        except OSError:
            self._dance_reg_cache = None
            return {
                "available": False,
                "source": str(self.cfg.lora_yaml_file),
                "groups": [],
                "alias_map": {},
                "motion_limits": {"forward_axis": 0.60, "lateral_axis": 0.50, "turn_axis": 0.70},
                "total_count": 0,
                "raw": "",
                "reason": f"机载动作配置文件不存在: {self.cfg.lora_yaml_file}",
            }
        if self._dance_reg_cache is not None and self._dance_reg_cache[0] == st.st_mtime_ns:
            return dict(self._dance_reg_cache[1])
        raw = self.cfg.lora_yaml_file.read_text(encoding="utf-8", errors="ignore")
        groups, motion = _parse_dance_map_yaml(raw)
        alias_map = {it["alias"]: it for g in groups for it in g.get("items", [])}
        res = {
            "available": True,
            "source": str(self.cfg.lora_yaml_file),
            "groups": groups,
            "alias_map": alias_map,
            "motion_limits": motion,
            "total_count": len(alias_map),
            "raw": raw,
        }
        self._dance_reg_cache = (st.st_mtime_ns, res)
        return dict(res)

    @staticmethod
    def decode_license_payload(data: Dict[str, Any]) -> Dict[str, Any]:
        """Merge decoded Ed25519 payload_b64 claims into raw license dict when present."""
        merged = dict(data)
        b64 = str(merged.get("payload_b64") or "").strip()
        if b64:
            try:
                padded = b64 + "=" * (-len(b64) % 4)
                payload = json.loads(base64.b64decode(padded).decode("utf-8"))
                if isinstance(payload, dict):
                    for k, v in payload.items():
                        if k not in merged or not merged[k]:
                            merged[k] = v
            except Exception:
                pass
        return merged

    def read_license_summary(self) -> Dict[str, Any]:
        if not self.cfg.license_file.exists():
            return {"present": False, "path": str(self.cfg.license_file), "reason": "license.json 不存在"}
        try:
            raw = json.loads(self.cfg.license_file.read_text(encoding="utf-8"))
            m = self.decode_license_payload(raw)
            machine_id = str(m.get("machine_id") or m.get("machine_code") or m.get("hardware_id") or "").strip().lower()
            customer = str(m.get("customer_id") or m.get("customer") or m.get("client") or "").strip()
            model = str(m.get("product") or m.get("robot_model") or m.get("model") or "G1").strip()
            expire_date = str(m.get("expire_at") or m.get("expire_date") or m.get("valid_until") or m.get("expiration") or "永久授权 (Permanent)").strip()
            dances_raw = m.get("features") or m.get("authorized_dances") or m.get("dances") or m.get("dance_list") or []
            dances = list(dances_raw.keys()) if isinstance(dances_raw, dict) else ([str(d).strip() for d in dances_raw] if isinstance(dances_raw, list) else [])
            return {
                "present": True,
                "path": str(self.cfg.license_file),
                "customer": customer,
                "model": model,
                "expire_date": expire_date,
                "machine_id": machine_id,
                "machine_id_prefix": machine_id[:16],
                "dances": dances,
                "dance_count": len(dances),
            }
        except Exception as ex:
            return {"present": False, "path": str(self.cfg.license_file), "reason": f"解析失败: {ex}"}

    def read_machine_id_digest(self, allow_subprocess: bool = True) -> Dict[str, Any]:
        if self._cached_machine_id_info is not None:
            return dict(self._cached_machine_id_info)
        cache_paths = (
            Path("/etc/vsis_machine_id"),
            Path("/home/ubuntu/vsis_mimic_deploy/.machine_id"),
            Path("/home/ubuntu/vsis_mimic_deploy/config_vsis/.machine_id"),
            Path("/tmp/.vsis_machine_id"),
        )
        for cf in cache_paths:
            try:
                if cf.exists():
                    m_hex = re.search(r"[0-9a-fA-F]{64}", cf.read_text(encoding="utf-8", errors="ignore"))
                    if m_hex:
                        mid = m_hex.group(0).lower()
                        res = {"available": True, "machine_id": mid, "digest": mid, "length": len(mid)}
                        self._cached_machine_id_info = res
                        return dict(res)
            except OSError:
                pass
        if not allow_subprocess:
            return {"available": False, "digest": "", "reason": "未缓存硬件机器码"}
        if not self.cfg.g1_ctrl_bin.exists():
            return {"available": False, "digest": "", "reason": f"未找到 {self.cfg.g1_ctrl_bin}"}
        try:
            env = dict(os.environ)
            ld_extra = "/home/ubuntu/vsis_mimic_deploy/thirdparty/onnxruntime-linux-aarch64-1.22.0/lib:/home/ubuntu/unitree_sdk2/thirdparty/lib/aarch64:/usr/local/lib"
            env["LD_LIBRARY_PATH"] = f"{ld_extra}:{env['LD_LIBRARY_PATH']}" if env.get("LD_LIBRARY_PATH") else ld_extra
            proc = subprocess.run(
                [str(self.cfg.g1_ctrl_bin), "--print-machine-id"],
                capture_output=True, text=True, timeout=5.0, check=False, env=env,
            )
            combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
            m_hex = re.search(r"[0-9a-fA-F]{64}", combined)
            if m_hex:
                mid = m_hex.group(0).lower()
                res = {"available": True, "machine_id": mid, "digest": mid, "length": len(mid)}
                self._cached_machine_id_info = res
                return dict(res)
            for ln in combined.splitlines():
                s = ln.strip()
                if s and not s.startswith("=") and "machine id" not in s.lower():
                    res = {"available": True, "machine_id": s, "digest": s[:16], "length": len(s)}
                    self._cached_machine_id_info = res
                    return dict(res)
            return {"available": False, "digest": "", "reason": proc.stderr.strip() or f"rc={proc.returncode}"}
        except Exception as ex:
            return {"available": False, "digest": "", "reason": str(ex)}

    def read_network_summary(self) -> Dict[str, Any]:
        hostname = socket.gethostname()
        addrs: List[str] = []
        try:
            for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
                ip = info[4][0]
                if ip not in addrs:
                    addrs.append(ip)
        except Exception:
            pass
        return {"hostname": hostname, "ipv4_addresses": addrs}
