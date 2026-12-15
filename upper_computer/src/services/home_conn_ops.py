# @file: src/services/home_conn_ops.py
# @brief: In-process Python service ops for robot connection, fleet sync, CH341 driver checks, and Qt file pickers.
# @exports: should_return_http_result, get_status_snapshot_op, get_single_robot_status_op, connect_robot_op, connect_wizard_ssh_op, probe_wizard_ch340_op, disconnect_robot_op, run_startup_check_op, get_fleet_snapshot_op, save_fleet_op, confirm_fleet_identity_op, get_receipts_op, check_win_ch341_op, install_win_ch341_op, pick_local_file_qt, pick_local_folder_qt

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtWidgets import QFileDialog, QWidget

from backend.deployment_core import deployment_core
from backend.http_lower_bridge import http_lower_bridge
from backend.network_manager import network_manager
from backend.ssh_client import ssh_manager
from src.network.network_constants import WIRED_DEFAULT_ROBOT_IP

_logger = logging.getLogger(__name__)


def should_return_http_result(http_res: Any) -> bool:
    """Return True when HTTP bridge succeeded, received a real HTTP response, or SSH is disconnected."""
    if not isinstance(http_res, dict):
        return False
    if http_res.get("ok"):
        return True
    if http_res.get("http_used"):
        return int(http_res.get("status_code", 0) or 0) > 0 or not ssh_manager.is_connected()
    return False


def get_status_snapshot_op() -> Dict[str, Any]:
    """Return navbar-compatible HTTP endpoint online status without SSH fallback."""
    http_ip, http_port, http_info = http_lower_bridge.find_online_http_endpoint()
    if http_info.get("online"):
        return {
            "connected": True,
            "ssh_connected": False,
            "transport": "WIFI_HTTP",
            "host": http_ip,
            "port": http_info.get("port", http_port),
            "username": "http",
            "latency_ms": http_info.get("latency_ms", -1.0),
            "auto_detecting": False,
            "auto_status_msg": f"Wi-Fi HTTP 在线 ({http_ip})",
            "auto_connect_enabled": False,
        }
    return {
        "connected": False,
        "ssh_connected": False,
        "transport": "WIFI_HTTP",
        "host": http_ip,
        "port": http_port,
        "username": "http",
        "latency_ms": -1.0,
        "auto_detecting": False,
        "auto_status_msg": "等待机器人 HTTP (:8090) 上线",
        "auto_connect_enabled": False,
    }


def get_single_robot_status_op(host: str, port: int = 0) -> Dict[str, Any]:
    """Probe strictly one target robot's HTTP :8090 health without roaming the fleet or mutating active_robot_ip."""
    clean_host = (host or "").strip()
    use_port = http_lower_bridge.default_port if int(port or 0) in (0, 22) else int(port)
    if not clean_host:
        return {"connected": False, "ssh_connected": False, "host": "", "port": use_port, "latency_ms": -1.0, "msg": "未指定单机 IP"}
    health = http_lower_bridge.check_health(clean_host, port=use_port)
    online = bool(health.get("online"))
    return {
        "connected": online,
        "ssh_connected": False,
        "transport": "WIFI_HTTP",
        "host": clean_host,
        "port": health.get("port", use_port),
        "robot_id": str(health.get("robot_id") or ""),
        "latency_ms": health.get("latency_ms", -1.0),
        "msg": f"单机在线 ({clean_host}:{use_port})" if online else (health.get("msg") or f"未连接 ({clean_host}:{use_port})"),
    }


def connect_robot_op(
    host: str = "",
    port: int = 0,
    update_global_active: bool = False,
    allow_ssh_fallback: bool = True,
) -> Dict[str, Any]:
    """Connect directly to a robot's HTTP :8090 endpoint, optionally falling back to target-matched SSH."""
    clean_host = (host or WIRED_DEFAULT_ROBOT_IP).strip()
    raw_port = int(port or 0)
    use_port = http_lower_bridge.default_port if raw_port in (0, 22) else raw_port
    health = http_lower_bridge.check_health(clean_host, port=use_port)
    if health.get("online"):
        if update_global_active: http_lower_bridge.active_robot_ip = clean_host
        return {"success": True, "connected": True, "ssh_connected": False, "transport": "WIFI_HTTP", "host": clean_host, "port": use_port, "robot_id": str(health.get("robot_id") or ""), "msg": f"HTTP 直连成功 ({clean_host}:{use_port})"}
    if allow_ssh_fallback and clean_host and ssh_manager.host == clean_host and ssh_manager.username and ssh_manager.password:
        ssh_manager.set_credentials(host=clean_host, port=int(ssh_manager.port or 22), username=ssh_manager.username, password=ssh_manager.password, transport_mode="tcp", serial_port="")
        ok_ssh, ssh_msg = ssh_manager.connect(timeout=4.0)
        if ok_ssh:
            return {"success": True, "connected": True, "ssh_connected": True, "transport": "SSH", "host": clean_host, "port": int(ssh_manager.port or 22), "robot_id": "", "msg": f"HTTP 未上线，SSH 直连成功 ({clean_host}:{ssh_manager.port})"}
        return {"success": False, "connected": False, "ssh_connected": False, "transport": "SSH", "host": clean_host, "port": use_port, "msg": f"HTTP 与 SSH 均连接失败: {ssh_msg}"}
    return {"success": False, "connected": False, "ssh_connected": False, "transport": "WIFI_HTTP", "host": clean_host, "port": use_port, "msg": health.get("msg") or f"无法连接下位机 HTTP ({clean_host}:{use_port})"}


def probe_wizard_ch340_op() -> List[Dict[str, Any]]:
    """Enumerate CH340 USB-serial ports for brand-new robot LoRa SSH connection."""
    try:
        from backend.drivers.ch32_lora_bridge import probe_ch340_ports
        return probe_ch340_ports()
    except Exception:
        return []


def connect_wizard_ssh_op(
    host: str = WIRED_DEFAULT_ROBOT_IP,
    port: int = 22,
    username: str = "unitree",
    password: str = "123",
    transport_mode: str = "tcp",
    serial_port: str = "",
) -> Dict[str, Any]:
    """Wizard-only SSH bootstrap connection (wired/Wi-Fi TCP SSH or CH32 LoRa serial SSH)."""
    clean_host = (host or WIRED_DEFAULT_ROBOT_IP).strip()
    clean_port = int(port or 22)
    clean_user = (username or "unitree").strip()
    clean_pw = password if password is not None else "123"
    mode = "lora_serial" if str(transport_mode or "").strip() == "lora_serial" else "tcp"
    if mode == "tcp" and not network_manager.probe_ssh_banner(clean_host, clean_port, timeout_s=2.0):
        return {"success": False, "connected": False, "transport_mode": "tcp", "host": clean_host, "port": clean_port, "msg": f"目标 {clean_host}:{clean_port} 未返回 SSH- 协议头，请检查网线与 IP"}
    ssh_manager.set_credentials(host=clean_host, port=clean_port, username=clean_user, password=clean_pw, transport_mode=mode, serial_port=serial_port)
    ok_ssh, ssh_msg = ssh_manager.connect(timeout=6.0)
    if not ok_ssh:
        return {"success": False, "connected": False, "transport_mode": mode, "host": clean_host, "port": clean_port, "msg": ssh_msg}
    return {"success": True, "connected": True, "ssh_connected": True, "transport_mode": mode, "is_high_speed": ssh_manager.is_high_speed, "serial_port": ssh_manager.serial_port, "host": clean_host, "port": clean_port, "msg": ssh_msg}


def disconnect_robot_op() -> Dict[str, Any]:
    """Pause auto-reconnect window in HTTP mode."""
    network_manager.pause_auto_reconnect(15.0)
    return {"success": True, "msg": "纯 HTTP 模式无需断开 SSH 连接"}


def run_startup_check_op(robot_ip: str = "", allow_fleet_fallback: bool = True) -> Dict[str, Any]:
    """Run startup readiness inspection over HTTP :8090."""
    clean_ip = (robot_ip or "").strip()
    can_probe = bool(clean_ip) if not allow_fleet_fallback else bool(clean_ip or http_lower_bridge.active_robot_ip or http_lower_bridge.registry.get_robots())
    if can_probe:
        http_res = http_lower_bridge.startup_check(robot_ip=clean_ip, allow_fleet_fallback=allow_fleet_fallback)
        if http_res.get("connected"):
            return http_res
    return {
        "ok": True,
        "connected": False,
        "http_used": True,
        "transport": "WIFI_HTTP",
        "host": clean_ip or (http_lower_bridge.active_robot_ip if allow_fleet_fallback else ""),
        "port": http_lower_bridge.default_port,
        "username": "http",
        "latency_ms": -1.0,
        "has_license": False,
        "license_valid": False,
        "is_container_running": False,
        "is_ctrl_running": False,
        "auto_detecting": False,
        "auto_status_msg": "等待机器人 HTTP (:8090) 上线",
    }


def get_fleet_snapshot_op() -> Dict[str, Any]:
    """Read unified fleet list, identity conflicts, and mapping selection state."""
    from src.network.fleet_selection_store import get_fleet_selection_store

    store = get_fleet_selection_store()
    return {
        **http_lower_bridge.get_fleet(),
        "identity_conflicts": store.get_all_identity_conflicts(),
        "mapping_robot_id": store.get_mapping_robot_id(),
    }


def save_fleet_op(
    robots: List[Dict[str, Any]],
    selected: List[str],
    rebind_identity: Optional[Tuple[str, str]] = None,
) -> Dict[str, Any]:
    """Persist fleet endpoints and active selection targets, optionally updating bound robot_uuid."""
    res = http_lower_bridge.save_fleet(robots, selected)
    if res.get("success") and rebind_identity:
        from src.network.fleet_selection_store import get_fleet_selection_store

        rid = str(rebind_identity[0] or "").strip().upper()
        uuid_s = str(rebind_identity[1] or "").strip().lower()
        if rid and uuid_s:
            http_lower_bridge.registry.set_robot_uuid(rid, uuid_s, sync_studio_db=False, clear_duplicates=True)
            get_fleet_selection_store().set_identity_conflict(rid, None)
    return res


def confirm_fleet_identity_op(robot_id: str) -> Dict[str, Any]:
    """Confirm robot identity rebind after IP drift detection."""
    from src.network.fleet_selection_store import get_fleet_selection_store

    rid = str(robot_id or "").strip().upper()
    if not rid:
        return {"ok": False, "success": False, "msg": "缺少 robot_id"}
    return get_fleet_selection_store().confirm_rebind_identity(rid)


def get_receipts_op(limit: int = 200, robot_id: str = "", level: str = "") -> Dict[str, Any]:
    """Return recent structured command receipts filtered by robot/level."""
    from src.protocol.receipt_bus import get_receipt_bus

    safe_limit = max(1, min(2000, int(limit or 200)))
    rid = str(robot_id or "").strip().upper()
    lvl = str(level or "").strip().upper()
    return {"success": True, "receipts": get_receipt_bus().recent(limit=safe_limit, robot_id=rid, level=lvl)}


def check_win_ch341_op() -> Dict[str, Any]:
    """Check Windows host CH341 USB-serial driver installation state."""
    return {"success": True, "data": deployment_core.check_windows_ch341()}


def install_win_ch341_op() -> Dict[str, Any]:
    """Launch embedded Windows CH341 driver installer with UAC elevation."""
    return deployment_core.install_windows_ch341()


def pick_local_file_qt(
    parent: Optional[QWidget] = None,
    title: str = "选择机器人 Docker 镜像文件 (.tar / .tar.gz)",
    file_filter: str = "Docker Image (*.tar.gz *.tar *.gz *.tgz);;All (*.*)",
) -> Dict[str, Any]:
    """Open native Qt file chooser on the GUI thread without spawning PowerShell/Tkinter."""
    try:
        selected, _ = QFileDialog.getOpenFileName(parent, title, "", file_filter)
        if selected and os.path.exists(selected):
            norm_path = os.path.normpath(selected)
            size_bytes = os.path.getsize(norm_path)
            return {
                "success": True,
                "file_path": norm_path,
                "filename": os.path.basename(norm_path),
                "size_bytes": size_bytes,
                "size_gb": round(size_bytes / (1024 * 1024 * 1024), 2),
            }
        return {"success": False, "msg": "已取消选择文件"}
    except Exception as exc:
        _logger.warning("Native file dialog failed: %s", exc)
        return {"success": False, "msg": f"打开文件选择器失败: {exc}"}


def pick_local_folder_qt(
    parent: Optional[QWidget] = None,
    title: str = "选择舞蹈动作文件夹",
) -> Dict[str, Any]:
    """Open native Qt directory chooser on the GUI thread and compute folder stats."""
    try:
        selected = QFileDialog.getExistingDirectory(parent, title)
        if selected and os.path.isdir(selected):
            norm_path = os.path.normpath(selected)
            files_count = 0
            total_size = 0
            for root_dir, _, files in os.walk(norm_path):
                for fname in files:
                    total_size += os.path.getsize(os.path.join(root_dir, fname))
                    files_count += 1
            return {
                "success": True,
                "folder_path": norm_path,
                "folder_name": os.path.basename(norm_path),
                "files_count": files_count,
                "size_bytes": total_size,
                "size_mb": round(total_size / (1024 * 1024), 2),
            }
        return {"success": False, "msg": "已取消选择文件夹"}
    except Exception as exc:
        _logger.warning("Native folder dialog failed: %s", exc)
        return {"success": False, "msg": f"打开文件夹选择器失败: {exc}"}
