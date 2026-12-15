# @file: src/services/home_license_dance_ops.py
# @brief: In-process Python service ops for License verification/deployment, dance folder/zip packaging & hot update, and logs.
# @exports: get_license_status_op, get_machine_id_op, parse_and_verify_license_op, deploy_license_op, package_dance_source, run_dance_update_stream_op, fetch_logs_op

from __future__ import annotations

import logging
import os
from pathlib import Path
import time
from typing import Any, Dict, Iterable, Optional
import zipfile

from backend.dance_updater import dance_updater
from backend.deployment_core import deployment_core
from backend.http_lower_bridge import http_lower_bridge
from backend.license_service import license_service
from backend.log_diagnostics import log_diagnostics
from backend.ssh_client import ssh_manager
from src.core.paths import get_paths
from src.services.home_conn_ops import should_return_http_result
from src.services.home_task_stream import QtTaskStreamEmitter, run_streaming_task

_logger = logging.getLogger(__name__)
_REDUNDANT_TOP_DIRS = ("config_vsis", "mimic_exp2", "mimic", "dances", "secure")
_NO_TARGET_MSG = "未连接单机 IP 目标（若当前为 LoRa 串口，请先通过「网络管理」配网或接入有线网线）"


def _clean_ip(robot_ip: str = "", strict_target: bool = True) -> str:
    raw = (robot_ip or "").strip()
    if raw.upper() == "LORA":
        return ""
    if raw:
        return raw
    return "" if strict_target else (http_lower_bridge.active_robot_ip or "").strip()


def _ssh_matches(clean_ip: str) -> bool:
    return bool(clean_ip and ssh_manager.is_connected() and ssh_manager.host == clean_ip)


def _strip_redundant_top_dir(rel_path: str) -> str:
    clean = rel_path.replace("\\", "/").lstrip("/")
    parts = clean.split("/")
    if len(parts) > 1 and parts[0] in _REDUNDANT_TOP_DIRS:
        return "/".join(parts[1:])
    return clean


def get_license_status_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """Query onboard License authorization state over HTTP (or Wizard SSH)."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"connected": False, "has_license": False, "license_valid": False, "msg": _NO_TARGET_MSG, "license_data": {}}
    http_res = http_lower_bridge.get_license_status(robot_ip=clean_ip)
    if (not allow_ssh) or http_res.get("connected") or not _ssh_matches(clean_ip):
        return http_res
    return license_service.check_remote_license_status()


def get_machine_id_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """Read 64-char onboard hardware machine ID over HTTP (or Wizard SSH)."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "machine_id": "", "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_machine_id(robot_ip=clean_ip)
    if (not allow_ssh) or should_return_http_result(http_res) or not _ssh_matches(clean_ip):
        return http_res
    return deployment_core.read_machine_id()


def parse_and_verify_license_op(
    content_str: str = "",
    file_path: str = "",
    current_machine_id: str = "",
) -> Dict[str, Any]:
    """Parse and verify Ed25519/JSON license text against current machine ID."""
    text = content_str
    if not text and file_path:
        text = Path(file_path).read_text(encoding="utf-8", errors="ignore")
    parsed = license_service.parse_license_content(text)
    if not parsed.get("success"):
        _logger.error("[License 校验失败] %s", parsed.get("msg"))
        return parsed
    verified = license_service.verify_license(parsed["data"], current_machine_id)
    if not verified.get("is_match"):
        _logger.error("[License 比对未通过] %s", verified.get("msg"))
    else:
        _logger.info("[License 比对通过] 客户=%s, 舞蹈=%s", verified.get("customer"), verified.get("dance_count"))
    return {"success": True, "parsed": parsed["data"], "verification": verified}


def deploy_license_op(content_str: str = "", file_path: str = "", robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """Deploy verified license content to the single target robot over HTTP (or Wizard SSH)."""
    text = content_str
    if not text and file_path:
        text = Path(file_path).read_text(encoding="utf-8", errors="ignore")
    if not text.strip():
        return {"success": False, "msg": "License 内容为空"}
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.deploy_license(text, robot_ip=clean_ip)
    if (not allow_ssh) or should_return_http_result(http_res) or not _ssh_matches(clean_ip):
        return http_res
    return license_service.deploy_license_to_robot(text)


def package_dance_source(
    source_path: str = "",
    file_paths: Optional[Iterable[str]] = None,
) -> Optional[str]:
    """Normalize a .zip, single file, folder, or dropped file list into a temporary .zip for upload."""
    temp_dir = get_paths().http_uploads_dir
    temp_dir.mkdir(parents=True, exist_ok=True)
    clean_src = str(source_path or "").strip().strip('"').strip("'")
    if clean_src and os.path.exists(clean_src):
        if os.path.isfile(clean_src):
            if clean_src.lower().endswith(".zip"):
                return clean_src
            out_zip = str(temp_dir / f"{Path(clean_src).stem}_{int(time.time() * 1000)}.zip")
            with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.write(clean_src, os.path.basename(clean_src))
            return out_zip
        if os.path.isdir(clean_src):
            out_zip = str(temp_dir / f"dance_folder_{int(time.time() * 1000)}.zip")
            with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
                for root_dir, _, files in os.walk(clean_src):
                    for fname in files:
                        abs_f = os.path.join(root_dir, fname)
                        rel = _strip_redundant_top_dir(os.path.relpath(abs_f, clean_src))
                        zf.write(abs_f, rel)
            return out_zip

    valid_files = [p for p in (file_paths or []) if p and os.path.isfile(p)]
    if not valid_files:
        return None
    if len(valid_files) == 1 and valid_files[0].lower().endswith(".zip"):
        return valid_files[0]
    common = os.path.commonpath(valid_files) if len(valid_files) > 1 else os.path.dirname(valid_files[0])
    out_zip = str(temp_dir / f"dance_drop_{int(time.time() * 1000)}.zip")
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for abs_f in valid_files:
            rel = _strip_redundant_top_dir(os.path.relpath(abs_f, common)) if os.path.isdir(common) else os.path.basename(abs_f)
            zf.write(abs_f, rel)
    return out_zip


def run_dance_update_stream_op(
    emitter: QtTaskStreamEmitter,
    source_path: str = "",
    file_paths: Optional[Iterable[str]] = None,
    dest_path: str = "/secure/config_vsis",
    robot_ip: str = "",
    strict_target: bool = True,
    allow_ssh: bool = False,
) -> Dict[str, Any]:
    """Package and deploy dance update via pure HTTP (:8090) stream (SSH only when allow_ssh=True)."""
    clean_target = _clean_ip(robot_ip, strict_target)
    if not clean_target:
        return {"success": False, "msg": _NO_TARGET_MSG}
    temp_zip = package_dance_source(source_path=source_path, file_paths=file_paths)
    if not temp_zip or not os.path.exists(temp_zip):
        return {"success": False, "msg": "未检测到上传的动作压缩包或动作文件夹，请选择文件后重试"}

    temp_root = str(get_paths().http_uploads_dir)

    def _worker(cb: Any) -> bool:
        try:
            cb(f"[HTTP STEP 1/2] 通过 HTTP 上传并解压动作包至 {clean_target} [{os.path.basename(temp_zip)}] ...\n", False)
            http_dp = http_lower_bridge.deploy_dance_zip(temp_zip, robot_ip=clean_target)
            if http_dp.get("ok"):
                cb(f"[HTTP STEP 2/2] {http_dp.get('msg', '动作包已部署')}，正在通过 HTTP 重启机载进程...\n", False)
                http_lower_bridge.control_processes("restart", robot_ip=clean_target)
                cb("[SUCCESS] 舞蹈动作包已通过 HTTP 部署完成！\n", False)
                return True
            cb(f"[ERROR] HTTP 动作包部署失败 ({http_dp.get('msg')})\n", True)
            if not allow_ssh or not _ssh_matches(clean_target):
                return False
            cb(f"[STEP 1/2] 开始导入舞蹈动作包 [{os.path.basename(temp_zip)}] ...\n", False)
            ok_zip, msg_zip = dance_updater.deploy_zip_package(temp_zip, cb, dest_path=dest_path)
            if not ok_zip:
                cb(f"[ERROR] 动作包部署失败: {msg_zip}\n", True)
                return False
            cb("[STEP 2/2] 正在自动热重启机载运控与跳舞进程使新配置生效...\n", False)
            if dance_updater.restart_control_processes(cb):
                cb("[SUCCESS] 舞蹈动作压缩包导入、解压覆盖与跳舞程序自动热重启已完成！\n", False)
                cb("[READY] 新舞蹈动作已就绪，可随时在群控页面下发测试。\n", False)
                return True
            cb("[WARN] 机载进程重启遇到异常，请在【舞蹈与镜像管理】页面检查运行状态。\n", True)
            return False
        except Exception as exc:
            _logger.exception("Dance hot update failed: %s", exc)
            cb(f"[ERROR] 执行异常: {exc}\n", True)
            return False
        finally:
            if temp_zip.startswith(temp_root) and os.path.exists(temp_zip):
                try:
                    os.remove(temp_zip)
                except OSError as exc:
                    _logger.warning("Failed removing temp dance zip %s: %s", temp_zip, exc)

    tid, _ = run_streaming_task("dance_update", _worker, emitter)
    return {"success": True, "task_id": tid, "filename": os.path.basename(temp_zip)}


def fetch_logs_op(
    log_type: str = "container",
    container_name: str = "vsis_g1",
    lines: int = 200,
    robot_ip: str = "",
    strict_target: bool = True,
    allow_ssh: bool = False,
) -> Dict[str, Any]:
    """Fetch onboard logs and diagnostic rules via pure HTTP :8090 (SSH only when allow_ssh=True)."""
    clean_container = str(container_name or "").strip() or "vsis_g1"
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"ok": False, "success": False, "msg": _NO_TARGET_MSG, "raw_text": _NO_TARGET_MSG, "diagnostics": []}
    http_res = http_lower_bridge.fetch_logs(
        log_type=log_type,
        lines=int(lines),
        container=clean_container,
        robot_ip=clean_ip,
    )
    if (not allow_ssh) or should_return_http_result(http_res) or not _ssh_matches(clean_ip):
        if not http_res.get("ok") and not http_res.get("raw_text"):
            http_res["raw_text"] = http_res.get("msg") or "拉取日志失败"
        return http_res
    return log_diagnostics.fetch_logs(log_type, clean_container, int(lines))
