# @file: src/services/home_deploy_ops.py
# @brief: Single-target service ops for precheck, repair, SFTP/Docker image management, and process control.
# @exports: run_precheck_op, run_fix_lora_stream_op, run_fix_docker_stream_op, list_images_op, list_containers_op, cancel_upload_op, get_upload_progress_op, get_container_status_op, run_start_container_stream_op, stop_container_op, restart_container_op, config_autostart_op, ensure_autostart_and_start_op, run_check_robot_env_stream_op, get_robot_process_status_op, start_robot_processes_op, stop_robot_processes_op

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional, Tuple

from backend.deployment_core import DEFAULT_DOCKER_IMAGE, deployment_core
from backend.http_lower_bridge import http_lower_bridge
from backend.ssh_client import ssh_manager
from src.services.home_conn_ops import should_return_http_result
from src.services.home_task_stream import QtTaskStreamEmitter, run_streaming_task

_logger = logging.getLogger(__name__)
_NO_TARGET_MSG = "未连接单机 IP 目标，若当前为 LingBridge 请先在「网络管理」配网或接入网线"


def _clean_ip(robot_ip: str = "", strict_target: bool = True) -> str:
    raw = (robot_ip or "").strip()
    if raw.upper() == "LORA":
        return ""
    return raw or ("" if strict_target else (http_lower_bridge.active_robot_ip or "").strip())


def _resolve_target_ip(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> str:
    clean = _clean_ip(robot_ip, strict_target)
    if clean:
        return clean
    if allow_ssh and ssh_manager.is_connected() and ssh_manager.is_high_speed:
        return str(ssh_manager.host or "").strip()
    return ""


def _ssh_matches(clean_ip: str) -> bool:
    return bool(clean_ip and ssh_manager.is_connected() and ssh_manager.host == clean_ip)


def _should_return(http_res: Any, clean_ip: str = "", allow_ssh: bool = False) -> bool:
    return (not allow_ssh) or should_return_http_result(http_res) or bool(clean_ip and not _ssh_matches(clean_ip))


def _ensure_ssh_target(clean_ip: str) -> Tuple[bool, str]:
    if not clean_ip:
        return False, _NO_TARGET_MSG
    if _ssh_matches(clean_ip):
        return True, "SSH 已连接"
    if not (ssh_manager.username and ssh_manager.password):
        return False, f"目标 {clean_ip} 需通过有线 SSH 执行，请先在部署向导连接参数填写 SSH 用户名与密码"
    if ssh_manager.host != clean_ip or ssh_manager.transport_mode != "tcp":
        ssh_manager.set_credentials(host=clean_ip, port=int(ssh_manager.port or 22), username=ssh_manager.username, password=ssh_manager.password, transport_mode="tcp", serial_port="")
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


def run_precheck_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """Run onboard precheck via HTTP :8090 (SSH only when allow_ssh=True for Wizard)."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "connected": False, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.precheck(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip, allow_ssh):
        return http_res
    res = deployment_core.run_environment_precheck()
    if isinstance(res, dict) and res.get("error"):
        return {"success": False, "msg": str(res["error"]), "data": res}
    return {"success": True, "data": res}


def run_fix_lora_stream_op(emitter: QtTaskStreamEmitter, robot_ip: str = "") -> str:
    """Deprecated SSH CH341 fix helper retained as no-op notice."""
    return _run_target_ssh_stream("fix_lora", robot_ip, emitter, deployment_core.fix_lora_environment)


def run_fix_docker_stream_op(emitter: QtTaskStreamEmitter, robot_ip: str = "", allow_ssh: bool = False) -> str:
    """Start Docker repair task over SSH (Wizard only when allow_ssh=True)."""
    if not allow_ssh:
        tid, _ = run_streaming_task("fix_docker", lambda cb: (cb("[INFO] 运维中心采用纯 HTTP (:8090) 通信，如需修复 Docker 请接入「一键部署向导」\n", True), False)[1], emitter)
        return tid
    return _run_target_ssh_stream("fix_docker", robot_ip, emitter, deployment_core.fix_docker)


def list_images_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """List onboard Docker images and running containers for the single target."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "images": [], "available_images": [], "all_images": [], "running_containers": [], "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip, allow_ssh):
        d = (http_res.get("data") or {}) if http_res.get("ok") else {}
        imgs = d.get("images", []) if http_res.get("ok") else []
        return {"success": bool(http_res.get("ok")), "http_used": True, "images": imgs, "available_images": imgs, "all_images": imgs, "running_containers": d.get("running_containers", []) if http_res.get("ok") else [], "msg": http_res.get("msg", "")}
    res = deployment_core.list_docker_images()
    return {"success": True, "images": res.get("available_images", []), "available_images": res.get("available_images", []), "all_images": res.get("all_images", []), "running_containers": res.get("running_containers", [])}


def list_containers_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """List onboard Docker containers via HTTP or Wizard SSH."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "containers": [], "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip, allow_ssh):
        return {"success": bool(http_res.get("ok")), "http_used": True, "containers": (http_res.get("data") or {}).get("containers", []), "msg": http_res.get("msg", "")}
    return {"success": True, "containers": deployment_core.list_containers()}


def cancel_upload_op() -> Dict[str, Any]:
    """Cancel ongoing SFTP Docker image upload."""
    return ssh_manager.cancel_upload()


def get_upload_progress_op() -> Dict[str, Any]:
    """Return copy of current SFTP upload progress state."""
    return dict(ssh_manager.upload_progress)


def get_container_status_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """Query container and autostart readiness over HTTP or Wizard SSH."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "data": {}, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip, allow_ssh):
        return {"success": bool(http_res.get("ok")), "http_used": True, "data": http_res.get("data", {}), "msg": http_res.get("msg", "")}
    return {"success": True, "data": deployment_core.check_container_and_autostart_status()}


def run_start_container_stream_op(emitter: QtTaskStreamEmitter, image_name: str = DEFAULT_DOCKER_IMAGE, robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> str:
    """Start/restart vsis_g1 container over HTTP (or Wizard SSH)."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)

    def _worker(cb: Any) -> bool:
        if not clean_ip:
            cb(f"[ERROR] {_NO_TARGET_MSG}\n", True)
            return False
        docker_st = http_lower_bridge.get_docker_status(robot_ip=clean_ip)
        action = "restart" if (docker_st.get("ok") and (docker_st.get("data") or {}).get("is_container_running")) else "start"
        cb(f"正在通过 HTTP {'重启' if action == 'restart' else '启动'}容器 vsis_g1 ...\n", False)
        http_res = http_lower_bridge.control_container(action, container_name="vsis_g1", robot_ip=clean_ip)
        cb(f"{http_res.get('msg') or ('容器操作成功' if http_res.get('ok') else '容器操作失败')}\n", not http_res.get("ok"))
        if _should_return(http_res, clean_ip, allow_ssh):
            return bool(http_res.get("ok"))
        return bool(deployment_core.start_container(image_name, cb)[0])

    tid, _ = run_streaming_task("docker_start", _worker, emitter)
    return tid


def _http_or_ssh_op(robot_ip: str, strict_target: bool, http_fn: Callable[[str], Any], ssh_fn: Callable[[], Any], allow_ssh: bool = False) -> Dict[str, Any]:
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "msg": _NO_TARGET_MSG}
    http_res = http_fn(clean_ip)
    if _should_return(http_res, clean_ip, allow_ssh):
        return http_res
    res = ssh_fn()
    return res if isinstance(res, dict) else {"success": res[0], "msg": res[1]}


def stop_container_op(container_name: str = "vsis_g1", robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.control_container("stop", container_name=container_name, robot_ip=ip), lambda: deployment_core.stop_container(container_name), allow_ssh)


def restart_container_op(container_name: str = "vsis_g1", robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.control_container("restart", container_name=container_name, robot_ip=ip), lambda: deployment_core.restart_container(container_name), allow_ssh)


def config_autostart_op(robot_id: str = "A", robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.set_robot_id(robot_id, robot_ip=ip), lambda: deployment_core.configure_autostart_and_robot_id(robot_id), allow_ssh)


def ensure_autostart_and_start_op(robot_ip: str = "", allow_ssh: bool = False) -> Dict[str, Any]:
    """Self-heal missing autostart hook or stopped onboard motion service over HTTP (or Wizard SSH)."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target=True, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "http_used": True, "actions": [], "msg": _NO_TARGET_MSG}
    health = http_lower_bridge.check_health(clean_ip)
    if not health.get("online"):
        if allow_ssh and _ssh_matches(clean_ip):
            return deployment_core.ensure_autostart_and_services()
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


def run_check_robot_env_stream_op(emitter: QtTaskStreamEmitter, robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> str:
    """Stream onboard runtime & environment verification into emitter for target robot."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)

    def _worker(cb: Any) -> bool:
        if not clean_ip:
            cb(f"[ERROR] {_NO_TARGET_MSG}\n", True)
            return False
        if not allow_ssh or not _ssh_matches(clean_ip):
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


def get_robot_process_status_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """Query onboard g1_ctrl and HTTP/bridge process status on single target."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "connected": False, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.get_processes(robot_ip=clean_ip)
    if _should_return(http_res, clean_ip, allow_ssh):
        return http_res
    return deployment_core.get_robot_process_status()


def start_robot_processes_op(emitter: Optional[QtTaskStreamEmitter] = None, robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    """Start onboard processes via HTTP (or Wizard SSH)."""
    clean_ip = _resolve_target_ip(robot_ip, strict_target, allow_ssh=allow_ssh)
    if not clean_ip:
        return {"success": False, "msg": _NO_TARGET_MSG}
    http_res = http_lower_bridge.control_processes("start", robot_ip=clean_ip)
    if _should_return(http_res, clean_ip, allow_ssh):
        return http_res
    if emitter is not None:
        tid, _ = run_streaming_task("robot_proc_start", lambda cb: deployment_core.start_robot_processes(cb)[0], emitter)
        return {"success": True, "task_id": tid}
    ok, msg = deployment_core.start_robot_processes()
    return {"success": ok, "msg": msg}


def stop_robot_processes_op(robot_ip: str = "", strict_target: bool = True, allow_ssh: bool = False) -> Dict[str, Any]:
    return _http_or_ssh_op(robot_ip, strict_target, lambda ip: http_lower_bridge.control_processes("stop", robot_ip=ip), deployment_core.stop_robot_processes, allow_ssh)
