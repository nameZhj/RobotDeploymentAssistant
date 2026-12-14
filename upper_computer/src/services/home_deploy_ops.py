# @file: src/services/home_deploy_ops.py
# @brief: Single-target service ops for precheck, repair, SFTP/Docker image management, and process control.
# @exports: run_precheck_op, run_fix_lora_stream_op, run_fix_docker_stream_op, list_images_op, list_containers_op, upload_image_sftp_op, cancel_upload_op, get_upload_progress_op, run_load_image_stream_op, get_container_status_op, run_start_container_stream_op, stop_container_op, restart_container_op, config_autostart_op, ensure_autostart_and_start_op, run_check_robot_env_stream_op, get_robot_process_status_op, start_robot_processes_op, stop_robot_processes_op

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Callable, Dict, Optional, Tuple

from backend.deployment_core import deployment_core
from backend.http_lower_bridge import http_lower_bridge
from backend.ssh_client import ssh_manager
from src.services.home_conn_ops import should_return_http_result
from src.services.home_task_stream import QtTaskStreamEmitter, run_streaming_task

_logger = logging.getLogger(__name__)
_NO_TARGET_MSG = "未连接单机 IP 目标（若当前为 LoRa 串口，请先通过「网络管理」配网或接入有线网线）"


def _clean_ip(robot_ip: str = "", strict_target: bool = True) -> str:
    raw = (robot_ip or "").strip()
    if raw.upper() == "LORA":
        return ""
    return raw or ("" if strict_target else (http_lower_bridge.active_robot_ip or "").strip())


def _ssh_matches(clean_ip: str) -> bool:
    return bool(clean_ip and ssh_manager.is_connected() and ssh_manager.host == clean_ip)


def _should_return(http_res: Any, clean_ip: str = "") -> bool:
    return should_return_http_result(http_res) or bool(clean_ip and not _ssh_matches(clean_ip))


def _ensure_ssh_target(clean_ip: str) -> Tuple[bool, str]:
    if not clean_ip:
        return False, _NO_TARGET_MSG
    if _ssh_matches(clean_ip):
        return True, "SSH 已连接"
    if not (ssh_manager.username and ssh_manager.password):
        return False, f"目标 {clean_ip} 需通过有线 SSH 执行，请先在部署向导连接参数填写 SSH 用户名与密码"
    if ssh_manager.host != clean_ip:
        ssh_manager.set_credentials(host=clean_ip, port=int(ssh_manager.port or 22), username=ssh_manager.username, password=ssh_manager.password)
    ok, msg = ssh_manager.connect()
    return (True, msg) if ok else (False, f"SSH 连接 {clean_ip} 失败: {msg}")


def _set_upload_progress(is_up: bool, fname: str, xfer: int, total: int, pct: float, status: str) -> None:
    ssh_manager.upload_progress.update({
        "is_uploading": is_up, "filename": fname, "transferred_bytes": xfer, "total_bytes": total,
        "percent": pct, "speed_mbps": 0.0, "eta_seconds": 0, "status": status, "error_msg": "",
    })


def _run_target_ssh_stream(name: str, robot_ip: str, emitter: QtTaskStreamEmitter, fn: Callable[[Any], bool]) -> str:
    clean_ip = _clean_ip(robot_ip, strict_target=True)

    def _worker(cb: Any) -> bool:
        ok_ssh, err = _ensure_ssh_target(clean_ip)
        if not ok_ssh:
            cb(f"[ERROR] {err}\n", True)
            return False
        return bool(fn(cb))

    tid, _ = run_streaming_task(name, _worker, emitter)
    return tid


def run_precheck_op(robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Run onboard precheck via HTTP first with target-verified SSH fallback."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "connected": False, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.precheck(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip):
        return http_res
    return {"success": True, "data": deployment_core.run_environment_precheck()}


def run_fix_lora_stream_op(emitter: QtTaskStreamEmitter, robot_ip: str = "") -> str:
    """Start CH341/LoRa repair task strictly bound to robot_ip over SSH."""
    return _run_target_ssh_stream("fix_lora", robot_ip, emitter, deployment_core.fix_lora_environment)


def run_fix_docker_stream_op(emitter: QtTaskStreamEmitter, robot_ip: str = "") -> str:
    """Start Docker repair task strictly bound to robot_ip over SSH."""
    return _run_target_ssh_stream("fix_docker", robot_ip, emitter, deployment_core.fix_docker)


def list_images_op(robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """List onboard Docker images and running containers for the single target."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "images": [], "available_images": [], "all_images": [], "running_containers": [], "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip):
        d = (http_res.get("data") or {}) if http_res.get("ok") else {}
        imgs = d.get("images", []) if http_res.get("ok") else []
        return {"success": bool(http_res.get("ok")), "http_used": True, "images": imgs, "available_images": imgs, "all_images": imgs, "running_containers": d.get("running_containers", []) if http_res.get("ok") else [], "msg": http_res.get("msg", "")}
    res = deployment_core.list_docker_images()
    return {"success": True, "images": res.get("available_images", []), "available_images": res.get("available_images", []), "all_images": res.get("all_images", []), "running_containers": res.get("running_containers", [])}


def list_containers_op(robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """List onboard Docker containers via HTTP or target-verified SSH."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "containers": [], "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip):
        return {"success": bool(http_res.get("ok")), "http_used": True, "containers": (http_res.get("data") or {}).get("containers", []), "msg": http_res.get("msg", "")}
    return {"success": True, "containers": deployment_core.list_containers()}


def upload_image_sftp_op(local_path: str, remote_path: str = "", robot_ip: str = "") -> Dict[str, Any]:
    """Upload Docker tar/tar.gz via wired SFTP to the single target IP."""
    clean_local = str(local_path or "").strip().strip('"').strip("'")
    clean_remote = str(remote_path or "").strip().strip('"').strip("'")
    if not clean_local or not os.path.exists(clean_local):
        return {"success": False, "msg": f"本地镜像文件不存在: {clean_local or '未选择文件'}，请检查路径"}
    clean_ip = _clean_ip(robot_ip, strict_target=True)
    ok_ssh, msg = _ensure_ssh_target(clean_ip)
    if not ok_ssh:
        return {"success": False, "msg": msg}

    filename, file_size = os.path.basename(clean_local), os.path.getsize(clean_local)
    target_remote = clean_remote or f"/home/ubuntu/{filename}"
    remote_dir = os.path.dirname(target_remote).replace("\\", "/")
    if remote_dir and remote_dir != "/":
        ssh_manager.execute_command(f"mkdir -p '{remote_dir}' && chmod a+rwx '{remote_dir}' 2>/dev/null", sudo=True)

    code_stat, out_stat, _ = ssh_manager.execute_command(f"stat -c %s '{target_remote}' 2>/dev/null", sudo=True)
    if code_stat == 0 and out_stat.strip().isdigit() and int(out_stat.strip()) == file_size:
        _logger.info("Remote image %s (%s bytes) already exists; skipping upload.", target_remote, file_size)
        _set_upload_progress(False, filename, file_size, file_size, 100.0, "completed")
        return {"success": True, "msg": f"远端已存在完全同名同大小的镜像包 ({round(file_size / (1024 * 1024), 2)} MB)，已自动跳过上传直接就绪！", "remote_path": target_remote, "local_path": clean_local, "skipped": True}

    ssh_manager.cancel_upload_flag = False
    _set_upload_progress(True, filename, 0, file_size, 0.0, "uploading")
    threading.Thread(target=lambda: ssh_manager.upload_file(clean_local, target_remote), daemon=True, name="SftpImageUpload").start()
    return {"success": True, "msg": "镜像上传任务已启动", "remote_path": target_remote, "local_path": clean_local}

def cancel_upload_op() -> Dict[str, Any]:
    """Cancel ongoing SFTP Docker image upload."""
    return ssh_manager.cancel_upload()

def get_upload_progress_op() -> Dict[str, Any]:
    """Return copy of current SFTP upload progress state."""
    return dict(ssh_manager.upload_progress)

def run_load_image_stream_op(emitter: QtTaskStreamEmitter, remote_tar_path: str = "/home/ubuntu/vsis_dancer_cpu_1.0.tar.gz", robot_ip: str = "") -> str:
    """Start remote `docker load` & container bootstrap streaming strictly on robot_ip."""
    return _run_target_ssh_stream("docker_load", robot_ip, emitter, lambda cb: deployment_core.load_docker_image(remote_tar_path, cb)[0])


def get_container_status_op(robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Query container and autostart readiness over HTTP or target-verified SSH."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "data": {}, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip):
        return {"success": bool(http_res.get("ok")), "http_used": True, "data": http_res.get("data", {}), "msg": http_res.get("msg", "")}
    return {"success": True, "data": deployment_core.check_container_and_autostart_status()}


def run_start_container_stream_op(emitter: QtTaskStreamEmitter, image_name: str = "rl_cu118:2.0", robot_ip: str = "", strict_target: bool = True) -> str:
    """Start/restart vsis_g1 container over HTTP or target-verified SSH."""
    clean_ip = _clean_ip(robot_ip, strict_target)

    def _worker(cb: Any) -> bool:
        if not clean_ip:
            cb(f"[ERROR] {_NO_TARGET_MSG}\n", True)
            return False
        docker_st = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
        action = "restart" if (docker_st.get("ok") and (docker_st.get("data") or {}).get("is_container_running")) else "start"
        cb(f"正在通过 HTTP {'重启' if action == 'restart' else '启动'}容器 vsis_g1 ...\n", False)
        http_res = http_lower_bridge.control_container(action, container_name="vsis_g1", robot_ip=clean_ip)
        cb(f"{http_res.get('msg') or ('容器操作成功' if http_res.get('ok') else '容器操作失败')}\n", not http_res.get("ok"))
        if _should_return(http_res, clean_ip):
            return bool(http_res.get("ok"))
        return bool(deployment_core.start_container(image_name, cb)[0])

    tid, _ = run_streaming_task("docker_start", _worker, emitter)
    return tid


def _http_or_ssh_op(robot_ip: str, strict_target: bool, http_fn: Callable[[str], Any], ssh_fn: Callable[[], Any]) -> Dict[str, Any]:
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "msg": _NO_TARGET_MSG}
    http_res = http_fn(clean_ip)
    if _should_return(http_res, clean_ip):
        return http_res
    res = ssh_fn()
    return res if isinstance(res, dict) else {"success": res[0], "msg": res[1]}


def stop_container_op(container_name: str = "vsis_g1", robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Stop onboard Docker container on target robot."""
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.control_container("stop", container_name=container_name, robot_ip=ip), lambda: deployment_core.stop_container(container_name))


def restart_container_op(container_name: str = "vsis_g1", robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Restart onboard Docker container on target robot."""
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.control_container("restart", container_name=container_name, robot_ip=ip), lambda: deployment_core.restart_container(container_name))


def config_autostart_op(robot_id: str = "A", robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Configure Robot ID and container autostart hook on target robot."""
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.set_robot_id(robot_id, robot_ip=ip), lambda: deployment_core.configure_autostart_and_robot_id(robot_id))


def ensure_autostart_and_start_op(robot_ip: str = "") -> Dict[str, Any]:
    """Self-heal missing autostart hook or stopped onboard motion service over HTTP."""
    clean_ip = _clean_ip(robot_ip, strict_target=True)
    if not clean_ip:
        return {"success": False, "http_used": True, "actions": [], "msg": _NO_TARGET_MSG}
    health = http_lower_bridge.check_health(clean_ip)
    if not health.get("online"):
        return {"success": False, "http_used": True, "actions": [], "msg": f"目标 {clean_ip} HTTP (:8090) 不在线"}
    actions = []
    d_data = http_lower_bridge.get_docker_status(robot_ip=clean_ip).get("data") or {}
    if not d_data.get("lower_autostart_configured") or not d_data.get("autostart_configured"):
        rid = str(d_data.get("robot_id") or health.get("robot_id") or "A").strip().upper()
        if http_lower_bridge.set_robot_id(rid, robot_ip=clean_ip).get("ok"):
            actions.append("已补全容器开机自启钩子")
    proc_res = http_lower_bridge.get_processes(robot_ip=clean_ip)
    if not proc_res.get("g1_ctrl_running") and http_lower_bridge.control_processes("start", robot_ip=clean_ip).get("ok"):
        actions.append("已主动拉起机载运控 (run_bg.sh)")
    final_docker = http_lower_bridge.get_docker_status(robot_ip=clean_ip).get("data") or {}
    final_proc = http_lower_bridge.get_processes(robot_ip=clean_ip)
    return {
        "success": True, "http_used": True, "actions": actions,
        "status": {**final_docker, "running": True, "lower_http_running": True, "g1_ctrl_running": bool(final_proc.get("g1_ctrl_running"))},
        "msg": "；".join(actions) if actions else "自启配置与机载程序均已运行",
    }


def run_check_robot_env_stream_op(emitter: QtTaskStreamEmitter, robot_ip: str = "", strict_target: bool = True) -> str:
    """Stream onboard runtime & environment verification into emitter for target robot."""
    clean_ip = _clean_ip(robot_ip, strict_target)

    def _worker(cb: Any) -> bool:
        if not clean_ip:
            cb(f"[ERROR] {_NO_TARGET_MSG}\n", True)
            return False
        if not _ssh_matches(clean_ip):
            cb(f"正在通过 HTTP ({clean_ip}) 检查机器人环境...\n", False)
            http_res = http_lower_bridge.precheck(robot_ip=clean_ip)
            for item in ((http_res.get("data") or {}).get("items") or {}).values():
                st = item.get("status", "info")
                cb(f"[{st.upper()}] {item.get('name', '')}: {item.get('version', '')} ({item.get('msg', '')})\n", st == "error")
            if not http_res.get("ok"):
                cb(f"[ERROR] {http_res.get('msg') or 'HTTP 环境检测失败'}\n", True)
            return bool(http_res.get("ok") and (http_res.get("data") or {}).get("all_passed", True))
        res = deployment_core.check_and_fix_robot_environment(cb)
        return bool(res.get("success", False) and res.get("has_valid_id", False))

    tid, _ = run_streaming_task("check_env", _worker, emitter)
    return tid


def get_robot_process_status_op(robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Query onboard g1_ctrl and HTTP/bridge process status on single target."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "connected": False, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_processes(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip):
        return http_res
    return deployment_core.get_robot_process_status()


def start_robot_processes_op(emitter: Optional[QtTaskStreamEmitter] = None, robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Start onboard processes via HTTP or target-verified SSH streaming."""
    clean_ip = _clean_ip(robot_ip, strict_target)
    if not clean_ip:
        return {"success": False, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.control_processes("start", robot_ip=clean_ip)
    if _should_return(http_res, clean_ip):
        return http_res
    if emitter is not None:
        tid, _ = run_streaming_task("robot_proc_start", lambda cb: deployment_core.start_robot_processes(cb)[0], emitter)
        return {"success": True, "task_id": tid}
    ok, msg = deployment_core.start_robot_processes()
    return {"success": ok, "msg": msg}


def stop_robot_processes_op(robot_ip: str = "", strict_target: bool = True) -> Dict[str, Any]:
    """Stop onboard motion/control processes on single target."""
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.control_processes("stop", robot_ip=ip), deployment_core.stop_robot_processes)
