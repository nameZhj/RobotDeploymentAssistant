# @file: src/services/home_deploy_ops.py
# @brief: In-process Python service ops for precheck, environment repair, SFTP/Docker image management, and process control.
# @exports: run_precheck_op, run_fix_lora_stream_op, run_fix_docker_stream_op, list_images_op, list_containers_op, upload_image_sftp_op, cancel_upload_op, get_upload_progress_op, run_load_image_stream_op, get_container_status_op, run_start_container_stream_op, stop_container_op, restart_container_op, config_autostart_op, ensure_autostart_and_start_op, run_check_robot_env_stream_op, get_robot_process_status_op, start_robot_processes_op, stop_robot_processes_op

from __future__ import annotations

import logging
import os
import threading
from typing import Any, Dict, Optional

from backend.deployment_core import deployment_core
from backend.http_lower_bridge import http_lower_bridge
from backend.ssh_client import ssh_manager
from src.services.home_conn_ops import should_return_http_result
from src.services.home_task_stream import QtTaskStreamEmitter, run_streaming_task

_logger = logging.getLogger(__name__)


def _should_return(http_res: Any, robot_ip: str = "") -> bool:
    clean = (robot_ip or "").strip()
    return should_return_http_result(http_res) or bool(clean and not (ssh_manager.is_connected() and ssh_manager.host == clean))


def run_precheck_op(robot_ip: str = "") -> Dict[str, Any]:
    """Run onboard precheck via HTTP first with SSH fallback."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.precheck(robot_ip=robot_ip)
        if _should_return(http_res, robot_ip):
            return http_res
    return {"success": True, "data": deployment_core.run_environment_precheck()}


def run_fix_lora_stream_op(emitter: QtTaskStreamEmitter) -> str:
    """Start CH341/LoRa repair task streaming into emitter."""
    tid, _ = run_streaming_task("fix_lora", lambda cb: deployment_core.fix_lora_environment(cb), emitter)
    return tid


def run_fix_docker_stream_op(emitter: QtTaskStreamEmitter) -> str:
    """Start Docker repair task streaming into emitter."""
    tid, _ = run_streaming_task("fix_docker", lambda cb: deployment_core.fix_docker(cb), emitter)
    return tid


def list_images_op(robot_ip: str = "") -> Dict[str, Any]:
    """List onboard Docker images and running containers."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
        if should_return_http_result(http_res):
            if http_res.get("ok"):
                d = http_res.get("data") or {}
                imgs = d.get("images", [])
                return {
                    "success": True,
                    "http_used": True,
                    "images": imgs,
                    "available_images": imgs,
                    "all_images": imgs,
                    "running_containers": d.get("running_containers", []),
                }
            return {
                "success": False,
                "http_used": True,
                "images": [],
                "available_images": [],
                "all_images": [],
                "running_containers": [],
                "msg": http_res.get("msg", ""),
            }
    res = deployment_core.list_docker_images()
    return {
        "success": True,
        "images": res.get("available_images", []),
        "available_images": res.get("available_images", []),
        "all_images": res.get("all_images", []),
        "running_containers": res.get("running_containers", []),
    }


def list_containers_op(robot_ip: str = "") -> Dict[str, Any]:
    """List onboard Docker containers via HTTP or SSH."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
        if should_return_http_result(http_res):
            return {
                "success": bool(http_res.get("ok")),
                "http_used": True,
                "containers": (http_res.get("data") or {}).get("containers", []),
                "msg": http_res.get("msg", ""),
            }
    return {"success": True, "containers": deployment_core.list_containers()}


def upload_image_sftp_op(local_path: str, remote_path: str = "", robot_ip: str = "") -> Dict[str, Any]:
    """Upload Docker tar/tar.gz via wired SFTP, skipping if remote file size already matches."""
    clean_local = str(local_path or "").strip().strip('"').strip("'")
    clean_remote = str(remote_path or "").strip().strip('"').strip("'")
    if not clean_local or not os.path.exists(clean_local):
        return {"success": False, "msg": f"本地镜像文件不存在: {clean_local or '未选择文件'}，请检查路径"}
    clean_ip = (robot_ip or "").strip()
    if clean_ip and ssh_manager.host != clean_ip:
        ssh_manager.set_credentials(host=clean_ip, port=ssh_manager.port, username=ssh_manager.username, password=ssh_manager.password)
    if not ssh_manager.is_connected():
        conn_ok, msg = ssh_manager.connect()
        if not conn_ok:
            return {"success": False, "msg": f"未建立有线 SSH 维护连接 ({ssh_manager.host}): {msg}，Docker 镜像上传需通过有线 SSH 执行"}

    filename = os.path.basename(clean_local)
    file_size = os.path.getsize(clean_local)
    target_remote = clean_remote if clean_remote else f"/home/ubuntu/{filename}"
    remote_dir = os.path.dirname(target_remote).replace("\\", "/")
    if remote_dir and remote_dir != "/":
        ssh_manager.execute_command(f"mkdir -p '{remote_dir}' && chmod a+rwx '{remote_dir}' 2>/dev/null", sudo=True)

    code_stat, out_stat, _ = ssh_manager.execute_command(f"stat -c %s '{target_remote}' 2>/dev/null", sudo=True)
    if code_stat == 0 and out_stat.strip().isdigit() and int(out_stat.strip()) == file_size:
        _logger.info("Remote image %s (%s bytes) already exists; skipping upload.", target_remote, file_size)
        ssh_manager.upload_progress.update({
            "is_uploading": False, "filename": filename, "transferred_bytes": file_size, "total_bytes": file_size,
            "percent": 100.0, "speed_mbps": 0.0, "eta_seconds": 0, "status": "completed", "error_msg": "",
        })
        return {
            "success": True,
            "msg": f"远端已存在完全同名同大小的镜像包 ({round(file_size / (1024 * 1024), 2)} MB)，已自动跳过上传直接就绪！",
            "remote_path": target_remote, "local_path": clean_local, "skipped": True,
        }

    ssh_manager.cancel_upload_flag = False
    ssh_manager.upload_progress.update({
        "is_uploading": True, "filename": filename, "transferred_bytes": 0, "total_bytes": file_size,
        "percent": 0.0, "speed_mbps": 0.0, "eta_seconds": 0, "status": "uploading", "error_msg": "",
    })
    threading.Thread(target=lambda: ssh_manager.upload_file(clean_local, target_remote), daemon=True, name="SftpImageUpload").start()
    return {"success": True, "msg": "镜像上传任务已启动", "remote_path": target_remote, "local_path": clean_local}


def cancel_upload_op() -> Dict[str, Any]:
    """Cancel ongoing SFTP Docker image upload."""
    return ssh_manager.cancel_upload()


def get_upload_progress_op() -> Dict[str, Any]:
    """Return copy of current SFTP upload progress state."""
    return dict(ssh_manager.upload_progress)


def run_load_image_stream_op(emitter: QtTaskStreamEmitter, remote_tar_path: str = "/home/ubuntu/vsis_dancer_cpu_1.0.tar.gz") -> str:
    """Start remote `docker load` & container bootstrap streaming into emitter."""
    tid, _ = run_streaming_task("docker_load", lambda cb: deployment_core.load_docker_image(remote_tar_path, cb)[0], emitter)
    return tid


def get_container_status_op(robot_ip: str = "") -> Dict[str, Any]:
    """Query container and autostart readiness over HTTP or SSH."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
        if should_return_http_result(http_res):
            return {"success": bool(http_res.get("ok")), "http_used": True, "data": http_res.get("data", {}), "msg": http_res.get("msg", "")}
    return {"success": True, "data": deployment_core.check_container_and_autostart_status()}


def run_start_container_stream_op(emitter: QtTaskStreamEmitter, image_name: str = "rl_cu118:2.0", robot_ip: str = "") -> str:
    """Start/restart vsis_g1 container over HTTP or SSH with live log stream."""
    def _worker(cb: Any) -> bool:
        if robot_ip or http_lower_bridge.active_robot_ip:
            docker_st = http_lower_bridge.get_docker_status(robot_ip=robot_ip)
            is_running = bool(docker_st.get("ok") and (docker_st.get("data") or {}).get("is_container_running"))
            action = "restart" if is_running else "start"
            cb(f"正在通过 HTTP {'重启' if action == 'restart' else '启动'}容器 vsis_g1 ...\n", False)
            http_res = http_lower_bridge.control_container(action, container_name="vsis_g1", robot_ip=robot_ip)
            cb(f"{http_res.get('msg') or ('容器操作成功' if http_res.get('ok') else '容器操作失败')}\n", not http_res.get("ok"))
            if should_return_http_result(http_res):
                return bool(http_res.get("ok"))
        return bool(deployment_core.start_container(image_name, cb)[0])

    tid, _ = run_streaming_task("docker_start", _worker, emitter)
    return tid


def stop_container_op(container_name: str = "vsis_g1", robot_ip: str = "") -> Dict[str, Any]:
    """Stop onboard Docker container."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_container("stop", container_name=container_name, robot_ip=robot_ip)
        if should_return_http_result(http_res):
            return http_res
    ok, msg = deployment_core.stop_container(container_name)
    return {"success": ok, "msg": msg}


def restart_container_op(container_name: str = "vsis_g1", robot_ip: str = "") -> Dict[str, Any]:
    """Restart onboard Docker container."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_container("restart", container_name=container_name, robot_ip=robot_ip)
        if should_return_http_result(http_res):
            return http_res
    ok, msg = deployment_core.restart_container(container_name)
    return {"success": ok, "msg": msg}


def config_autostart_op(robot_id: str = "A", robot_ip: str = "") -> Dict[str, Any]:
    """Configure Robot ID and container autostart hook."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.set_robot_id(robot_id, robot_ip=robot_ip)
        if should_return_http_result(http_res):
            return http_res
    return deployment_core.configure_autostart_and_robot_id(robot_id)


def ensure_autostart_and_start_op(robot_ip: str = "") -> Dict[str, Any]:
    """Self-heal missing autostart hook or stopped onboard motion service over HTTP."""
    clean_ip = (robot_ip or "").strip()
    if clean_ip:
        ip, health = clean_ip, http_lower_bridge.check_health(clean_ip)
    else:
        ip, _, health = http_lower_bridge.find_online_http_endpoint(preferred_ip=robot_ip)
    if ip and health.get("online"):
        actions = []
        d_data = http_lower_bridge.get_docker_status(robot_ip=ip).get("data") or {}
        if not d_data.get("lower_autostart_configured") or not d_data.get("autostart_configured"):
            rid = str(d_data.get("robot_id") or health.get("robot_id") or "A").strip().upper()
            if http_lower_bridge.set_robot_id(rid, robot_ip=ip).get("ok"):
                actions.append("已补全容器开机自启钩子")
        proc_res = http_lower_bridge.get_processes(robot_ip=ip)
        if not proc_res.get("g1_ctrl_running") and http_lower_bridge.control_processes("start", robot_ip=ip).get("ok"):
            actions.append("已主动拉起机载运控 (run_bg.sh)")
        final_docker = http_lower_bridge.get_docker_status(robot_ip=ip).get("data") or {}
        final_proc = http_lower_bridge.get_processes(robot_ip=ip)
        return {
            "success": True, "http_used": True, "actions": actions,
            "status": {**final_docker, "running": True, "lower_http_running": True, "g1_ctrl_running": bool(final_proc.get("g1_ctrl_running"))},
            "msg": "；".join(actions) if actions else "自启配置与机载程序均已运行",
        }
    return {"success": False, "http_used": True, "actions": [], "msg": "请先确保机器人下位机 HTTP (:8090) 在线"}


def run_check_robot_env_stream_op(emitter: QtTaskStreamEmitter, robot_ip: str = "") -> str:
    """Stream onboard runtime & environment verification into emitter."""
    def _worker(cb: Any) -> bool:
        if (robot_ip or http_lower_bridge.active_robot_ip) and not (not (robot_ip or "").strip() or (ssh_manager.is_connected() and ssh_manager.host == (robot_ip or "").strip())):
            cb("正在通过 Wi-Fi HTTP 检查机器人环境...\n", False)
            http_res = http_lower_bridge.precheck(robot_ip=robot_ip)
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


def get_robot_process_status_op(robot_ip: str = "") -> Dict[str, Any]:
    """Query onboard g1_ctrl and HTTP/bridge process status."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.get_processes(robot_ip=robot_ip)
        if _should_return(http_res, robot_ip):
            return http_res
    return deployment_core.get_robot_process_status()


def start_robot_processes_op(emitter: Optional[QtTaskStreamEmitter] = None, robot_ip: str = "") -> Dict[str, Any]:
    """Start onboard processes directly via HTTP or fall back to SSH streaming."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_processes("start", robot_ip=robot_ip)
        if _should_return(http_res, robot_ip):
            return http_res
    if emitter is not None:
        tid, _ = run_streaming_task("robot_proc_start", lambda cb: deployment_core.start_robot_processes(cb)[0], emitter)
        return {"success": True, "task_id": tid}
    ok, msg = deployment_core.start_robot_processes()
    return {"success": ok, "msg": msg}


def stop_robot_processes_op(robot_ip: str = "") -> Dict[str, Any]:
    """Stop onboard motion/control processes."""
    if robot_ip or http_lower_bridge.active_robot_ip:
        http_res = http_lower_bridge.control_processes("stop", robot_ip=robot_ip)
        if _should_return(http_res, robot_ip):
            return http_res
    ok, msg = deployment_core.stop_robot_processes()
    return {"success": ok, "msg": msg}
