# @file: src/services/base_image_pipeline.py
# @brief: Shared base Docker image upload, load, container startup, and lower_computer auto-injection pipeline.
# @exports: ensure_high_speed_ssh_target, start_sftp_image_upload, run_base_image_pipeline_stream_op

from __future__ import annotations

import logging
import os
import shlex
import threading
from typing import Any, Dict, List, Tuple

from backend.deployment_core import DEFAULT_DOCKER_IMAGE, DEFAULT_REMOTE_IMAGE_TAR, deployment_core
from backend.ssh_client import ssh_manager
from src.services.home_task_stream import QtTaskStreamEmitter, run_streaming_task

_logger = logging.getLogger(__name__)
_LORA_BLOCK_MSG = "基础镜像传输与重刷禁止通过 LingBridge 执行，请先配置 Wi-Fi 或接入网线！"


def _clean_ip(robot_ip: str = "") -> str:
    raw = str(robot_ip or "").strip()
    return "" if raw.upper() in ("", "LORA", "AUTO") else raw


def ensure_high_speed_ssh_target(
    robot_ip: str = "",
    ssh_port: int = 22,
    ssh_user: str = "unitree",
    ssh_password: str = "123",
    reuse_existing: bool = False,
) -> Tuple[bool, str]:
    """Verify high-speed TCP SSH connection (explicitly blocks LoRa serial)."""
    if reuse_existing and ssh_manager.is_connected():
        if not ssh_manager.is_high_speed:
            return False, _LORA_BLOCK_MSG
        return True, f"已复用向导高速 SSH ({ssh_manager.host}:{ssh_manager.port})"

    clean_ip = _clean_ip(robot_ip)
    if not clean_ip:
        return False, "请先在「1 连接与配网」连接机器人（有线或同网段 Wi-Fi）"

    use_port = int(ssh_port or 22)
    user = str(ssh_user or ssh_manager.username or "unitree").strip()
    pw = str(ssh_password if ssh_password is not None else (ssh_manager.password or "123"))
    if not user or not pw:
        return False, "请提供有效的目标机器 SSH 用户名与密码"

    if (
        ssh_manager.is_connected()
        and ssh_manager.host == clean_ip
        and int(ssh_manager.port or 22) == use_port
        and ssh_manager.username == user
        and ssh_manager.password == pw
    ):
        if not ssh_manager.is_high_speed:
            return False, _LORA_BLOCK_MSG
        return True, f"高速 SSH 已连接 ({clean_ip}:{use_port})"

    ssh_manager.set_credentials(
        host=clean_ip,
        port=use_port,
        username=user,
        password=pw,
        transport_mode="tcp",
        serial_port="",
    )
    ok, msg = ssh_manager.connect(timeout=8.0)
    if not ok:
        return False, f"高速 SSH 连接 {clean_ip}:{use_port} 失败: {msg}"
    return True, f"高速 SSH 已连接 ({clean_ip}:{use_port})"


def start_sftp_image_upload(
    local_path: str,
    remote_path: str = "",
    robot_ip: str = "",
    ssh_port: int = 22,
    ssh_user: str = "unitree",
    ssh_password: str = "123",
    reuse_existing: bool = False,
    auto_disconnect_on_fail: bool = False,
) -> Dict[str, Any]:
    """Start async SFTP base Docker image upload over verified high-speed TCP SSH."""
    clean_local = str(local_path or "").strip().strip('"').strip("'")
    clean_remote = str(remote_path or "").strip().strip('"').strip("'")
    if not clean_local or not os.path.exists(clean_local):
        return {"success": False, "msg": f"本地镜像文件不存在: {clean_local or '未选择文件'}"}

    ok_ssh, msg = ensure_high_speed_ssh_target(
        robot_ip=robot_ip, ssh_port=ssh_port, ssh_user=ssh_user, ssh_password=ssh_password, reuse_existing=reuse_existing,
    )
    if not ok_ssh:
        return {"success": False, "msg": msg}

    filename, file_size = os.path.basename(clean_local), os.path.getsize(clean_local)
    target_remote = clean_remote or f"/home/ubuntu/{filename}"
    remote_dir = os.path.dirname(target_remote).replace("\\", "/")
    if remote_dir and remote_dir != "/":
        q_dir = shlex.quote(remote_dir)
        ssh_manager.execute_command(f"mkdir -p {q_dir} && chmod a+rwx {q_dir} 2>/dev/null", sudo=True)

    code_stat, out_stat, _ = ssh_manager.execute_command(f"stat -c %s {shlex.quote(target_remote)} 2>/dev/null", sudo=True)
    if code_stat == 0 and out_stat.strip().isdigit() and int(out_stat.strip()) == file_size:
        ssh_manager.upload_progress.update({
            "is_uploading": False, "filename": filename, "transferred_bytes": file_size,
            "total_bytes": file_size, "percent": 100.0, "speed_mbps": 0.0, "eta_seconds": 0, "status": "completed", "error_msg": "",
        })
        return {
            "success": True, "skipped": True, "remote_path": target_remote, "local_path": clean_local,
            "msg": f"远端已存在同名同大小镜像包 ({round(file_size / (1024 * 1024), 2)} MB)，已自动跳过上传！",
        }

    ssh_manager.cancel_upload_flag = False
    ssh_manager.upload_progress.update({
        "is_uploading": True, "filename": filename, "transferred_bytes": 0,
        "total_bytes": file_size, "percent": 0.0, "speed_mbps": 0.0, "eta_seconds": 0, "status": "uploading", "error_msg": "",
    })

    def _run_upload() -> None:
        ok_up, _ = ssh_manager.upload_file(clean_local, target_remote)
        if not ok_up and auto_disconnect_on_fail:
            try:
                ssh_manager.disconnect()
            except Exception:
                pass

    threading.Thread(target=_run_upload, daemon=True, name="BaseImgSftpUpload").start()
    return {"success": True, "msg": "基础镜像 SFTP 上传任务已启动", "remote_path": target_remote, "local_path": clean_local}


def _extract_image_tags(listed: Any) -> Tuple[List[str], str]:
    """Collect deduplicated Docker image tags across all_images/available_images and vsis_g1 image."""
    if not isinstance(listed, dict):
        return [], ""
    vsis_g1_img = next(
        (str(c.get("image") or "").strip() for c in (listed.get("running_containers") or [])
         if isinstance(c, dict) and str(c.get("name") or "").strip() == "vsis_g1"
         and str(c.get("image") or "").strip() and "<none>" not in str(c.get("image") or "")),
        "",
    )
    tags, seen = [], set()
    for key in ("all_images", "available_images", "images"):
        for item in listed.get(key) or []:
            if isinstance(item, dict):
                repo = str(item.get("repository") or item.get("name") or "").strip()
                tag = str(item.get("tag") or "").strip()
                ref = f"{repo}:{tag}" if (repo and tag and ":" not in repo) else str(item.get("repo_tag") or repo).strip()
            else:
                ref = str(item).strip()
            if ref and "<none>" not in ref and ref not in seen:
                seen.add(ref)
                tags.append(ref)
    return tags, vsis_g1_img


def _find_existing_onboard_image(preferred_image: str = "") -> str:
    """Return an existing onboard Docker image tag if already imported, else empty string."""
    clean = str(preferred_image or "").strip()
    try:
        tags, vsis_g1_img = _extract_image_tags(deployment_core.list_docker_images())
        if clean and clean in tags:
            return clean
        if DEFAULT_DOCKER_IMAGE in tags:
            return DEFAULT_DOCKER_IMAGE
        if vsis_g1_img:
            return vsis_g1_img
        return next((ref for ref in tags if any(k in ref.lower() for k in ("vsis_dancer", "vsis", "dancer", "rl_cu"))), "")
    except Exception:
        return ""


def _resolve_target_image(preferred_image: str) -> str:
    clean = str(preferred_image or "").strip()
    if clean:
        return clean
    last_loaded = str(getattr(deployment_core, "last_loaded_image", "") or "").strip()
    if last_loaded and "<none>" not in last_loaded:
        return last_loaded
    try:
        tags, vsis_g1_img = _extract_image_tags(deployment_core.list_docker_images())
        if DEFAULT_DOCKER_IMAGE in tags:
            return DEFAULT_DOCKER_IMAGE
        if vsis_g1_img:
            return vsis_g1_img
        hit = next((ref for ref in tags if any(k in ref.lower() for k in ("vsis", "dancer", "rl_cu"))), "")
        if hit or tags:
            return hit or tags[0]
    except Exception:
        pass
    return DEFAULT_DOCKER_IMAGE


def run_base_image_pipeline_stream_op(
    emitter: QtTaskStreamEmitter,
    remote_tar_path: str = DEFAULT_REMOTE_IMAGE_TAR,
    image_name: str = "",
    robot_ip: str = "",
    ssh_port: int = 22,
    ssh_user: str = "unitree",
    ssh_password: str = "123",
    local_tar_path: str = "",
    skip_upload: bool = True,
    auto_start_container: bool = False,
    reuse_existing_ssh: bool = False,
    auto_disconnect_ssh: bool = False,
    start_container_only: bool = False,
) -> str:
    """
    Unified high-speed pipeline shared by Deployment Wizard and Ops Center image re-flash:
    1) Optional SFTP upload -> 2) `docker load` -> 3) `vsis_g1` container start + `lower_computer :8090` auto-injection & health check.
    """
    def _worker(cb: Any) -> bool:
        try:
            ok_ssh, msg = ensure_high_speed_ssh_target(
                robot_ip=robot_ip, ssh_port=ssh_port, ssh_user=ssh_user, ssh_password=ssh_password, reuse_existing=reuse_existing_ssh,
            )
            if not ok_ssh:
                cb(f"[ERROR] {msg}\n", True)
                return False
            cb(f"[INFO] {msg}\n", False)

            skip_load = False
            selected_img = image_name
            if not start_container_only:
                if not skip_upload and local_tar_path:
                    cb(f"[INFO] 开始 SFTP 上传基础镜像 {local_tar_path} -> {remote_tar_path} ...\n", False)
                    up_ok, up_msg = ssh_manager.upload_file(local_tar_path, remote_tar_path)
                    if not up_ok:
                        cb(f"[ERROR] {up_msg}\n", True)
                        return False
                    cb(f"[SUCCESS] {up_msg}\n", False)
                elif skip_upload and auto_start_container:
                    rc_tar, _, _ = ssh_manager.execute_command(f"test -f {shlex.quote(remote_tar_path)}", sudo=True)
                    if rc_tar != 0:
                        existing_img = _find_existing_onboard_image(selected_img)
                        if existing_img:
                            cb(f"[INFO] 远端无镜像归档 ({remote_tar_path})，检测到板载镜像 {existing_img}，将重建容器 vsis_g1 并初始化主控程序\n", False)
                            selected_img, skip_load = existing_img, True
                        else:
                            chk_fn = getattr(deployment_core, "check_container_and_autostart_status", None)
                            st = chk_fn() if callable(chk_fn) else None
                            if isinstance(st, dict) and (st.get("running") or st.get("is_container_running") or st.get("container_exists")):
                                if not (st.get("running") or st.get("is_container_running")):
                                    cb(f"[INFO] 远端无镜像归档 ({remote_tar_path})，检测到已创建的容器 vsis_g1，正在启动容器...\n", False)
                                    rc_st, _, err_st = ssh_manager.execute_command("docker start vsis_g1", sudo=True, timeout=25.0)
                                    if rc_st != 0:
                                        cb(f"[ERROR] 启动容器 vsis_g1 失败: {err_st}\n", True); return False
                                else:
                                    cb(f"[INFO] 远端无镜像归档 ({remote_tar_path})，检测到容器 vsis_g1 已在运行，跳过导入并初始化主控程序\n", False)
                                dep_fn = getattr(deployment_core, "deploy_lower_runtime", None)
                                if callable(dep_fn):
                                    dep_ok, dep_msg = dep_fn(cb)
                                    if not dep_ok:
                                        cb(f"[ERROR] {dep_msg}\n", True); return False
                                ens_fn = getattr(deployment_core, "ensure_autostart_and_services", None)
                                if callable(ens_fn) and not (st.get("autostart_configured") and st.get("lower_autostart_configured")):
                                    ens_fn()
                                cb("[READY] 容器 vsis_g1 已就绪，主控程序初始化完成\n", False)
                                return True

                if not skip_load:
                    load_ok, load_msg = deployment_core.load_docker_image(
                        remote_tar_path, cb, target_image=selected_img or DEFAULT_DOCKER_IMAGE
                    )
                    if not load_ok:
                        cb(f"[ERROR] {load_msg}\n", True)
                        return False

            if auto_start_container or start_container_only:
                target_img = _resolve_target_image(selected_img)
                cb(f"[INFO] 开始启动容器 vsis_g1 -> {target_img}\n", False)
                st_ok, st_msg = deployment_core.start_container(target_img, cb)
                if not st_ok:
                    cb(f"[ERROR] {st_msg}\n", True)
                    return False
                cb(f"[READY] {st_msg}\n", False)
            return True
        except Exception as exc:
            _logger.exception("Base image pipeline exception: %s", exc)
            cb(f"[ERROR] 基础镜像流水线异常: {exc}\n", True)
            return False
        finally:
            if auto_disconnect_ssh:
                try:
                    ssh_manager.disconnect()
                except Exception:
                    pass

    task_name = "docker_start" if start_container_only else "docker_load"
    tid, _ = run_streaming_task(task_name, _worker, emitter)
    return tid
