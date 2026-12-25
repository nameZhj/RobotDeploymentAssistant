# @file: src/services/deployment_ready_check.py
# @brief: Single-target end-to-end deployment readiness evaluator and live HTTP/SSH verifier for Wizard Step 4.
# @exports: evaluate_deployment_readiness, verify_deployment_ready_op

from __future__ import annotations

from typing import Any, Dict, List

from backend.deployment_core import deployment_core
from backend.http_lower_bridge import http_lower_bridge
from backend.license_service import license_service
from backend.ssh_client import ssh_manager


def evaluate_deployment_readiness(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluate 5 real deployment invariants into strict ready status and jump-to-fix step hints."""
    host = str(snapshot.get("host") or "").strip()
    port = int(snapshot.get("port") or http_lower_bridge.default_port)
    lat = float(snapshot.get("latency_ms") or 0.0)
    rid = str(snapshot.get("robot_id") or "").strip()
    http_ok = bool(snapshot.get("http_online"))
    cont_ok = bool(snapshot.get("is_container_running"))
    auto_ok = bool(rid and (snapshot.get("autostart_configured") or snapshot.get("lower_autostart_configured")))
    has_lic = bool(snapshot.get("has_license"))
    lic_ok = bool(has_lic and snapshot.get("license_valid"))
    ctrl_ok = bool(snapshot.get("is_ctrl_running"))

    auto_detail = (
        f"ID={rid}，自启已配置" if auto_ok
        else (f"ID={rid}，自启未配置" if rid else "未配置机器人编号或自启")
    )
    lic_detail = "授权有效" if lic_ok else ("授权无效或机器码不匹配" if has_lic else "未部署 License")
    http_detail = f"在线 ({host}:{port}, {lat:.0f}ms)" if http_ok else str(snapshot.get("http_error") or "HTTP :8090 未连接")

    checks: List[Dict[str, Any]] = [
        {"key": "http", "name": "下位机通信 :8090", "ok": http_ok, "detail": http_detail, "fix_step": 1},
        {"key": "container", "name": "Docker 容器 vsis_g1", "ok": cont_ok, "detail": "运行中" if cont_ok else "容器未运行", "fix_step": 2},
        {"key": "autostart", "name": "机器人编号与自启", "ok": auto_ok, "detail": auto_detail, "fix_step": 2},
        {"key": "license", "name": "License 授权", "ok": lic_ok, "detail": lic_detail, "fix_step": 3},
        {"key": "ctrl", "name": "核心运控服务", "ok": ctrl_ok, "detail": "运行中" if ctrl_ok else "运控服务未运行", "fix_step": 3},
    ]
    passed_count = sum(1 for item in checks if item["ok"])
    ready = passed_count == len(checks)
    first_fix = next((int(item["fix_step"]) for item in checks if not item["ok"]), 0)
    summary = "全部 5 项校验通过，可进入控制台。" if ready else f"尚有 {len(checks) - passed_count} 项未通过，请处理后重新校验。"
    return {
        "ready": ready,
        "host": host,
        "passed_count": passed_count,
        "total_count": len(checks),
        "first_fix_step": first_fix,
        "summary": summary,
        "checks": checks,
    }


def verify_deployment_ready_op(robot_ip: str = "", allow_ssh: bool = True) -> Dict[str, Any]:
    """Query live target robot over HTTP :8090 (strict single-target, optional SSH supplement) and verify readiness."""
    clean_ip = (robot_ip or "").strip()
    if not clean_ip and allow_ssh and ssh_manager.is_connected():
        clean_ip = (ssh_manager.host or "").strip()
    if not clean_ip:
        return evaluate_deployment_readiness({"host": "", "http_online": False, "http_error": "未连接目标机器人"})

    snap: Dict[str, Any] = {"host": clean_ip, "port": http_lower_bridge.default_port}
    startup = http_lower_bridge.startup_check(robot_ip=clean_ip, allow_fleet_fallback=False)
    ssh_on_target = bool(allow_ssh and ssh_manager.is_connected() and (ssh_manager.host or "").strip() == clean_ip)

    if startup.get("connected"):
        health = http_lower_bridge.check_health(clean_ip)
        snap.update(
            {
                "http_online": True,
                "port": int(startup.get("port") or http_lower_bridge.default_port),
                "latency_ms": float(startup.get("latency_ms") or health.get("latency_ms") or 0.0),
                "robot_id": str(health.get("robot_id") or "").strip(),
                "is_container_running": bool(startup.get("is_container_running")),
                "is_ctrl_running": bool(startup.get("is_ctrl_running")),
                "has_license": bool(startup.get("has_license")),
                "license_valid": bool(startup.get("license_valid")),
                "autostart_configured": bool(startup.get("autostart_configured")),
                "lower_autostart_configured": bool(startup.get("lower_autostart_configured")),
            }
        )
        if ssh_on_target and ssh_manager.is_high_speed and (not snap["robot_id"] or not (snap["autostart_configured"] or snap["lower_autostart_configured"])):
            c_st = deployment_core.check_container_and_autostart_status()
            snap["robot_id"] = snap["robot_id"] or str(c_st.get("robot_id") or "").strip()
            snap["autostart_configured"] = snap["autostart_configured"] or bool(c_st.get("autostart_configured"))
            snap["lower_autostart_configured"] = snap["lower_autostart_configured"] or bool(c_st.get("lower_autostart_configured"))
    else:
        snap["http_online"] = False
        if ssh_on_target:
            if not ssh_manager.is_high_speed:
                snap["http_error"] = "当前为 LingBridge 连接，请先完成 Wi-Fi 配网与部署"
            else:
                c_st = deployment_core.check_container_and_autostart_status()
                l_st = license_service.check_remote_license_status()
                p_st = deployment_core.get_robot_process_status()
                snap.update(
                    {
                        "http_error": "HTTP :8090 服务未就绪",
                        "robot_id": str(c_st.get("robot_id") or l_st.get("robot_id") or "").strip(),
                        "is_container_running": bool(c_st.get("running") or l_st.get("is_container_running")),
                        "autostart_configured": bool(c_st.get("autostart_configured")),
                        "lower_autostart_configured": bool(c_st.get("lower_autostart_configured")),
                        "has_license": bool(l_st.get("has_license")),
                        "license_valid": bool(l_st.get("license_valid")),
                        "is_ctrl_running": bool(p_st.get("g1_ctrl_running")),
                    }
                )
        else:
            snap["http_error"] = f"无法连接 {clean_ip}:{snap['port']}"
    return evaluate_deployment_readiness(snap)
