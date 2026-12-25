# @file: src/commands/system_ops_service.py
# @brief: Onboard system service for machine ID, license deployment, dance package hot-update, processes, and logs.
# @exports: SystemOpsService

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import time
import zipfile
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.commands.autostart_helper import inspect_container_autostart, is_process_alive, verify_ctrl_startup, write_container_autostart
from src.config.robot_config_reader import RobotConfigReader
from src.config.ros_env_config import RosEnvConfig
from src.config.shell_utils import run_shell_command

_VALID_CONTAINER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


ShellFn = Callable[[str, float], Tuple[int, str, str]]


def _default_shell(cmd: str, timeout_s: float) -> Tuple[int, str, str]:
    return run_shell_command(cmd, timeout_s)


class SystemOpsService:
    """Handles authentic onboard deployment, license, dance update, process control, and log queries over HTTP."""

    def __init__(
        self,
        cfg: RosEnvConfig,
        config_reader: RobotConfigReader,
        shell_fn: Optional[ShellFn] = None,
        host_bridge: Optional[Any] = None,
    ) -> None:
        self.cfg = cfg
        self.reader = config_reader
        self._shell = shell_fn or _default_shell
        self._bridge = host_bridge

    def run_precheck(self) -> Dict[str, Any]:
        rid = self.reader.read_robot_id()
        lic = self.reader.read_license_summary()
        reg = self.reader.read_dance_registry()
        mid = self.reader.read_machine_id_digest()
        proc = self.get_process_status()
        ch341_exists = Path("/dev/ttyCH341USB0").exists()
        deploy_ok = self.cfg.deploy_root.exists()
        g1_on = bool(proc.get("g1_ctrl_running"))
        auto_st = inspect_container_autostart()
        lower_auto_ok = bool(auto_st.get("lower_autostart_configured"))
        items = {
            "http_service": {"name": "Wi-Fi HTTP 服务", "status": "ok", "version": ":8090", "msg": "无线局域网控制通道在线", "can_fix": False},
            "g1_ctrl": {"name": "运控主程序 (g1_ctrl)", "status": "ok" if g1_on else "warning", "version": "运行中" if g1_on else "未运行", "msg": "机载运控进程状态", "can_fix": False},
            "container_autostart": {"name": "容器开机自启钩子", "status": "ok" if lower_auto_ok else "warning", "version": "已配置" if lower_auto_ok else "未配置", "msg": "/docker_config/custom_startup.sh 联合拉起校验", "can_fix": False},
            "robot_id": {"name": "机器人唯一 ID", "status": "ok" if rid["configured"] else "warning", "version": rid["robot_id"], "msg": f"来源: {rid['source']}", "can_fix": False},
            "license": {"name": "商业授权 License", "status": "ok" if lic["present"] else "warning", "version": f"{lic.get('dance_count', len(lic.get('dances', [])))} 项授权" if lic["present"] else "未部署", "msg": lic.get("customer") or lic.get("reason", ""), "can_fix": False},
            "dance_registry": {"name": "机载动作映射表", "status": "ok" if reg["available"] else "warning", "version": f"{reg['total_count']} 项", "msg": reg.get("source", ""), "can_fix": False},
            "serial_ch341": {"name": "机载 LingBridge 串口", "status": "ok" if ch341_exists else "info", "optional": True, "version": "/dev/ttyCH341USB0" if ch341_exists else "未检测到（可选）", "msg": "仅用于无线 Wi-Fi 配网通道" if ch341_exists else "未挂载 ttyCH341USB0（不影响 Wi-Fi HTTP 控制）", "can_fix": False},
            "deploy_root": {"name": "机载部署根目录", "status": "ok" if deploy_ok else "error", "version": str(self.cfg.deploy_root), "msg": "部署目录就绪" if deploy_ok else "未找到机载部署目录", "can_fix": False},
        }
        return {
            "ok": True,
            "all_passed": all(v["status"] == "ok" for v in items.values() if not v.get("optional")),
            "items": items, "robot_id": rid, "license": lic,
            "dance_registry_available": reg["available"], "dance_count": reg["total_count"],
            "machine_id": mid, "tty_ch341_present": ch341_exists, "deploy_root_exists": deploy_ok,
        }

    def configure_robot_id_and_autostart(self, robot_id: str, write_autostart: bool = True) -> Dict[str, Any]:
        clean = (robot_id or "").strip().upper()
        if not clean or clean == "ALL" or any(c in clean for c in "\r\n| "):
            return {"ok": False, "message": f"非法机器人 ID: '{robot_id}'（禁止为空或 ALL）"}
        self.cfg.robot_id_file.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.robot_id_file.write_text(f"{clean}\n", encoding="utf-8")
        auto_res = write_container_autostart() if write_autostart else inspect_container_autostart()
        return {
            "ok": True,
            "robot_id": clean,
            "robot_id_file": str(self.cfg.robot_id_file),
            "autostart_written": bool(auto_res.get("autostart_written", False)),
            "lower_autostart_configured": bool(auto_res.get("lower_autostart_configured", False)),
            "message": f"已写入机器人 ID [{clean}] 至 {self.cfg.robot_id_file}",
        }

    def deploy_license(self, license_content: str | Dict[str, Any]) -> Dict[str, Any]:
        try:
            obj = json.loads(license_content) if isinstance(license_content, str) else dict(license_content)
        except Exception as ex:
            return {"ok": False, "message": f"License JSON 解析失败: {ex}"}
        decoded = self.reader.decode_license_payload(obj) if isinstance(obj, dict) else {}
        lic_mid = str(decoded.get("machine_id") or decoded.get("machine_code") or decoded.get("hardware_id") or "").strip().lower()
        if not isinstance(obj, dict) or not lic_mid:
            return {"ok": False, "message": "License 缺少 machine_id 字段"}

        mid_info = self.reader.read_machine_id_digest()
        actual_mid = str(mid_info.get("machine_id") or mid_info.get("digest") or "").strip().lower()
        if mid_info["available"] and actual_mid and not (lic_mid.startswith(actual_mid) or actual_mid.startswith(lic_mid)):
            return {
                "ok": False,
                "message": f"机器码不匹配: 实机前缀 {actual_mid[:16]} != 授权 {lic_mid[:16]}",
            }
        self.cfg.license_file.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.license_file.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "path": str(self.cfg.license_file),
            "summary": self.reader.read_license_summary(),
            "message": "License 授权已写入机载目录",
        }

    def register_dance_alias(self, alias: str, select_key: str, action_key: str, comment: str = "") -> Dict[str, Any]:
        clean_alias = (alias or "").strip().upper()
        k1, k2 = (select_key or "").strip().upper(), (action_key or "").strip().upper()
        if not clean_alias or not k1 or not k2:
            return {"ok": False, "message": "动作别名与按键映射 [select_key, action_key] 不能为空"}
        self.cfg.lora_yaml_file.parent.mkdir(parents=True, exist_ok=True)
        existing = self.cfg.lora_yaml_file.read_text(encoding="utf-8") if self.cfg.lora_yaml_file.exists() else "dance_map:\n"
        if "dance_map:" not in existing:
            existing = existing.rstrip() + "\ndance_map:\n"
        comment_suffix = f" # {comment.strip()}" if comment.strip() else ""
        new_line = f"  {clean_alias}: [{k1}, {k2}]{comment_suffix}\n"
        lines = [ln for ln in existing.splitlines(keepends=True) if not ln.strip().startswith(f"{clean_alias}:")]
        lines.append(new_line)
        self.cfg.lora_yaml_file.write_text("".join(lines), encoding="utf-8")
        return {
            "ok": True,
            "alias": clean_alias,
            "keys": [k1, k2],
            "registry": self.reader.read_dance_registry(),
            "message": f"已注册舞蹈别名 {clean_alias}: [{k1}, {k2}]",
        }

    def deploy_dance_zip_bytes(self, zip_bytes: bytes, dest_dir: Optional[Path] = None) -> Dict[str, Any]:
        target_dir = dest_dir or (self.cfg.deploy_root / "config_vsis")
        target_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_zip = self.cfg.cache_dir / f"dance_upload_{int(time.time())}.zip"
        tmp_zip.write_bytes(zip_bytes)
        extracted: List[str] = []
        target_root = target_dir.resolve()
        try:
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                for member in zf.namelist():
                    if ".." in member or "\\" in member or member.startswith("/"):
                        continue
                    dest = (target_root / member).resolve()
                    if dest != target_root and target_root not in dest.parents:
                        continue
                    zf.extract(member, target_dir)
                    extracted.append(member)
        except Exception as ex:
            return {"ok": False, "message": f"解压动作包失败: {ex}"}
        finally:
            if tmp_zip.exists():
                tmp_zip.unlink()
        return {
            "ok": True,
            "dest_dir": str(target_dir),
            "extracted_count": len(extracted),
            "extracted_files": extracted[:50],
            "message": f"成功解压 {len(extracted)} 个动作资源文件至 {target_dir}",
        }

    def get_process_status(self) -> Dict[str, Any]:
        targets = ("g1_ctrl_vsis", "lora_recv_group", "nav_gait_bridge", "nav_web_server.py", "roscore")
        rc, out, _ = self._shell("ps -eo pid=,stat=,args= 2>/dev/null || ps -ef", 3.0)
        status_map = {name: (rc == 0 and is_process_alive(out, name)) for name in targets}
        g1_on, lora_on = status_map["g1_ctrl_vsis"], status_map["lora_recv_group"]
        return {
            "ok": True,
            "processes": status_map,
            "g1_ctrl_running": g1_on,
            "lora_recv_running": lora_on,
            "http_agent_running": True,
            "all_running": g1_on,
        }

    def get_docker_status(self) -> Dict[str, Any]:
        rc_c, out_c, _ = self._shell("docker ps -a --format '{{.Names}}|{{.Image}}|{{.Status}}'", 4.0)
        rc_i, out_i, _ = self._shell("docker images --format '{{.Repository}}:{{.Tag}}|{{.ID}}|{{.Size}}'", 4.0)
        rid = self.reader.read_robot_id()
        http_robot_id = str(rid.get("robot_id") or "").strip() if rid.get("configured") else ""
        auto_info = inspect_container_autostart()
        if rc_c != 0 and rc_i != 0 and self._bridge is not None:
            bridged = self._bridge.docker_status()
            if bridged.get("ok") or bridged.get("containers") is not None:
                bridged.update({"robot_id": http_robot_id or "A", **auto_info, "lower_http_running": True})
                return bridged
        containers: List[Dict[str, str]] = []
        if rc_c == 0 and out_c:
            for ln in out_c.splitlines():
                p = ln.split("|")
                if len(p) >= 3:
                    containers.append({"name": p[0].strip(), "image": p[1].strip(), "status": p[2].strip()})
        images: List[Dict[str, str]] = []
        if rc_i == 0 and out_i:
            for ln in out_i.splitlines():
                p = ln.split("|")
                if len(p) >= 3:
                    images.append({"name": p[0].strip(), "id": p[1].strip(), "size": p[2].strip()})
        running = [c for c in containers if c["status"].lower().startswith("up")]
        in_container_ok = (rc_c == 0 or rc_i == 0)
        return {
            "ok": True, "containers": containers, "running_containers": running, "images": images,
            "is_container_running": bool(running) if in_container_ok else True,
            "running": bool(running) if in_container_ok else True,
            "container_exists": any(c["name"] == "vsis_g1" for c in containers) if in_container_ok else True,
            "host_bridge_available": in_container_ok, "lower_http_running": True,
            "robot_id": http_robot_id or "A", **auto_info,
        }

    def control_container(self, action: str, container_name: str = "vsis_g1") -> Dict[str, Any]:
        act = (action or "").strip().lower()
        name = (container_name or "vsis_g1").strip()
        if act not in ("start", "stop", "restart"):
            return {"ok": False, "message": f"不支持的容器操作: {action}"}
        if not _VALID_CONTAINER_RE.match(name):
            return {"ok": False, "message": f"非法容器名: {container_name}"}
        if self._bridge is not None and shutil.which("docker") is None:
            return self._bridge.docker_control(act, name)
        rc, out, err_s = self._shell(f"docker {act} {name}", 15.0)
        return {
            "ok": rc == 0, "action": act, "container": name, "stdout": out, "stderr": err_s,
            "message": f"容器 {name} 执行 {act} 成功" if rc == 0 else (err_s or f"容器 {act} 失败"),
        }

    def control_processes(self, action: str) -> Dict[str, Any]:
        act = (action or "").strip().lower()
        if act == "start":
            run_bg = self.cfg.deploy_root / "run_bg.sh"
            if not run_bg.exists():
                return {"ok": False, "message": f"启动脚本不存在: {run_bg}"}
            rc, out, err_s = self._shell(f"bash {run_bg}", 10.0)
            if rc != 0:
                return {"ok": False, "action": "start", "g1_ctrl_running": False, "stdout": out, "stderr": err_s, "message": err_s or "run_bg.sh 执行失败"}
            alive, v_msg = verify_ctrl_startup(self._shell, self.cfg.deploy_root)
            return {"ok": alive, "action": "start", "g1_ctrl_running": alive, "stdout": out, "stderr": err_s, "message": v_msg}
        if act == "stop":
            rc, out, err_s = self._shell("pkill -f g1_ctrl_vsis ; pkill -f lora_recv_group", 5.0)
            return {"ok": True, "action": "stop", "returncode": rc, "stdout": out, "stderr": err_s, "message": "已发送进程停止信号"}
        if act == "restart":
            self.control_processes("stop")
            return self.control_processes("start")
        return {"ok": False, "message": f"不支持的进程操作: {action}"}

    def fetch_logs(self, log_type: str = "sec_run", lines: int = 200, container: str = "vsis_g1") -> Dict[str, Any]:
        n = max(10, min(2000, int(lines)))
        lt = (log_type or "sec_run").strip().lower()
        if lt == "container":
            cname = (container or "vsis_g1").strip()
            if not _VALID_CONTAINER_RE.match(cname):
                return {"ok": False, "log_type": lt, "target_container": cname, "lines": [], "raw_text": "", "message": f"非法容器名: {container}"}
            if self._bridge is not None and shutil.which("docker") is None:
                return self._bridge.docker_logs(cname, n)
            rc, out, err_s = self._shell(f"docker logs --tail {n} --timestamps {cname} 2>&1", 6.0)
            if rc != 0 and self._bridge is not None:
                return self._bridge.docker_logs(cname, n)
            text = out or err_s
            return {"ok": rc == 0, "log_type": lt, "target_container": cname, "lines": text.splitlines(), "raw_text": text, "message": "" if rc == 0 else err_s}
        if lt == "dmesg":
            rc, out, err_s = self._shell(f"dmesg -T 2>/dev/null | tail -n {n}", 4.0)
            text = out or err_s
            return {"ok": rc == 0, "log_type": lt, "lines": text.splitlines(), "raw_text": text, "message": "" if rc == 0 else err_s}
        if lt in ("ros_nav", "navctl"):
            sections = []
            for label, cmd in (
                ("navctl status", f"sudo -n {self.cfg.navctl_bin} status 2>&1"),
                ("rosnode list", "rosnode list 2>&1"),
                ("rostopic list", "rostopic list 2>&1"),
                ("local_nav_status", "rostopic echo -n 1 /local_nav_status 2>&1"),
            ):
                _rc, so, se = self._shell(cmd, 3.0)
                sections.append(f"=== [{label}] ===\n{so or se or '(无输出)'}")
            text = "\n\n".join(sections)
            return {"ok": True, "log_type": lt, "lines": text.splitlines()[-n:], "raw_text": text}
        log_map = {
            "sec_run": self.cfg.deploy_root / "log" / "sec_run.log",
            "g1_ctrl": self.cfg.deploy_root / "log" / "sec_run.log",
            "lora_recv": self.cfg.deploy_root / "log" / "lora_recv.log",
            "agent": self.cfg.cache_dir / "lower_computer_agent.log",
            "lower_agent": self.cfg.cache_dir / "lower_computer_agent.log",
        }
        path = log_map.get(lt, log_map["sec_run"])
        if not path.exists():
            return {"ok": False, "log_type": lt, "path": str(path), "lines": [], "raw_text": "", "message": f"日志文件不存在: {path}"}
        all_lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()[-n:]
        return {"ok": True, "log_type": lt, "path": str(path), "lines": all_lines, "raw_text": "\n".join(all_lines)}

    def clock_status(self) -> Dict[str, Any]:
        now_ms = int(time.time() * 1000)
        return {"ok": True, "utc_ms": now_ms, "monotonic_s": round(time.monotonic(), 3)}
