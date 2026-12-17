# @file: backend/ssh_client.py
# @brief: SSH 与 SFTP 机器人通信、命令流式执行与大文件进度上传管理
# @exports: SSHManager, ssh_manager

import os
import time
import socket
import threading
import logging
from typing import Callable, Optional, Tuple, Dict, Any

from src.network.network_constants import WIRED_DEFAULT_ROBOT_IP

try:
    import paramiko
except ImportError:
    paramiko = None

logger = logging.getLogger("SSHManager")


class SSHManager:
    """SSH & SFTP 管理类，负责与机器人进行通信与文件传输"""

    def __init__(self):
        self.host = WIRED_DEFAULT_ROBOT_IP
        self.port = 22
        # 默认内置出厂维护凭据（用户可在部署向导与运维重刷弹窗中按单机修改）
        self.username = "unitree"
        self.password = "123"
        self.transport_mode = "tcp"  # "tcp" | "lora_serial"
        self.serial_port = ""
        self.client: Optional[paramiko.SSHClient] = None
        self._lora_link: Any = None
        self._lora_stream: Any = None
        self._is_connected = False
        self._lock = threading.Lock()
        self._cmd_lock = threading.RLock()
        self._connect_gen = 0
        self.cancel_upload_flag = False

        # 进度追踪
        self.upload_progress = {
            "is_uploading": False,
            "filename": "",
            "transferred_bytes": 0,
            "total_bytes": 0,
            "percent": 0.0,
            "speed_mbps": 0.0,
            "eta_seconds": 0,
            "status": "idle",  # idle, uploading, completed, error, canceled
            "error_msg": "",
        }

    @property
    def is_high_speed(self) -> bool:
        """仅当通过有线或 Wi-Fi TCP 建立 SSH 时允许高带宽 SFTP 镜像传输。"""
        return self.is_connected() and self.transport_mode != "lora_serial"

    def get_channel_info(self) -> Dict[str, Any]:
        """返回当前 SSH 会话的传输通道摘要。"""
        connected = self.is_connected()
        return {
            "connected": connected,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "transport_mode": self.transport_mode if connected else "",
            "serial_port": self.serial_port if connected else "",
            "is_high_speed": connected and self.transport_mode != "lora_serial",
        }

    def set_credentials(
        self,
        host: str = WIRED_DEFAULT_ROBOT_IP,
        port: int = 22,
        username: str = "unitree",
        password: str = "123",
        transport_mode: str = "tcp",
        serial_port: str = "",
    ):
        new_host = (host or WIRED_DEFAULT_ROBOT_IP).strip()
        new_port = int(port or 22)
        new_user = (username or "").strip()
        new_mode = "lora_serial" if str(transport_mode or "").strip() == "lora_serial" else "tcp"
        new_serial = str(serial_port or "").strip()
        old_handles: Tuple[Any, Any, Any] = (None, None, None)
        with self._lock:
            changed = (
                (new_host != self.host)
                or (new_port != self.port)
                or (new_user != self.username)
                or (password != self.password)
                or (new_mode != self.transport_mode)
                or (new_serial != self.serial_port)
            )
            need_disconnect = changed and (self._is_connected or self.client is not None)
            if need_disconnect:
                self._connect_gen += 1
                old_handles = self._cleanup_active_session_locked()
            self.host = new_host
            self.port = new_port
            self.username = new_user
            self.password = password
            self.transport_mode = new_mode
            self.serial_port = new_serial
        if any(x is not None for x in old_handles):
            self._close_handles(*old_handles)

    def connect(self, timeout: float = 4.0) -> Tuple[bool, str]:
        """建立 SSH 连接（不持锁执行阻塞握手，防止关闭向导时卡死 GUI 线程）"""
        stale_handles: Tuple[Any, Any, Any] = (None, None, None)
        with self._lock:
            if self._is_connected and self.client:
                try:
                    transport = self.client.get_transport()
                    if transport and transport.is_active():
                        return True, "已连接"
                except Exception:
                    pass
                stale_handles = self._cleanup_active_session_locked()

            if paramiko is None:
                need_close = any(x is not None for x in stale_handles)
                stale_out = stale_handles
                stale_handles = (None, None, None)
            else:
                need_close = False
                stale_out = (None, None, None)
            if paramiko is not None and (not self.username or not self.password):
                missing_creds = True
            else:
                missing_creds = False

            gen = self._connect_gen
            host, port, user, pw = self.host, self.port, self.username, self.password
            mode, serial_port = self.transport_mode, self.serial_port

        if need_close:
            self._close_handles(*stale_out)
            return False, "Python 环境缺少 paramiko 库，请安装 paramiko"
        if any(x is not None for x in stale_handles):
            self._close_handles(*stale_handles)
        if paramiko is None:
            return False, "Python 环境缺少 paramiko 库，请安装 paramiko"
        if missing_creds:
            return False, "未配置 SSH 用户名或密码，请先填写机器人连接凭据"

        if mode == "lora_serial":
            try:
                from backend.drivers.ch32_lora_bridge import open_lora_ssh_client
                client, link, stream, used_port = open_lora_ssh_client(
                    serial_port=serial_port, target_ip=host, target_port=port, username=user, password=pw,
                )
                replaced: Tuple[Any, Any, Any] = (None, None, None)
                with self._lock:
                    if self._connect_gen != gen:
                        cancelled = True
                    else:
                        cancelled = False
                        replaced = self._cleanup_active_session_locked()
                        self.client = client
                        self._lora_link = link
                        self._lora_stream = stream
                        self.serial_port = used_port
                        self._is_connected = True
                if cancelled:
                    self._close_handles(client, link, stream)
                    return False, "SSH 连接已取消"
                if any(x is not None for x in replaced):
                    self._close_handles(*replaced)
                logger.info(f"成功通过 CH32 LoRa ({used_port}) 建立 SSH -> {host}:{port}")
                return True, f"CH32 LoRa ({used_port}) 已连接至 {host}:{port}"
            except Exception as e:
                with self._lock:
                    if self._connect_gen == gen:
                        self._is_connected = False
                return False, f"LoRa SSH 连接失败: {e}"

        last_err = ""
        for attempt in range(2):
            try:
                client = paramiko.SSHClient()
                client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                client.connect(
                    hostname=host, port=port, username=user, password=pw,
                    timeout=max(timeout, 4.0), banner_timeout=15.0, auth_timeout=15.0,
                    look_for_keys=False, allow_agent=False,
                )
                replaced: Tuple[Any, Any, Any] = (None, None, None)
                with self._lock:
                    if self._connect_gen != gen:
                        cancelled = True
                    else:
                        cancelled = False
                        replaced = self._cleanup_active_session_locked()
                        self.client = client
                        self._lora_link = None
                        self._lora_stream = None
                        self._is_connected = True
                if cancelled:
                    self._close_handles(client, None, None)
                    return False, "SSH 连接已取消"
                if any(x is not None for x in replaced):
                    self._close_handles(*replaced)
                logger.info(f"成功连接至机器人 {host}")
                return True, f"成功连接至 {host}"
            except socket.timeout:
                with self._lock:
                    if self._connect_gen == gen:
                        self._is_connected = False
                return False, f"连接超时：无法访问 {host}:{port}，请检查网线与网段"
            except paramiko.AuthenticationException:
                with self._lock:
                    if self._connect_gen == gen:
                        self._is_connected = False
                return False, f"认证失败：用户名或密码错误 ({user})"
            except Exception as e:
                last_err = str(e)
                time.sleep(0.3)

        with self._lock:
            if self._connect_gen == gen:
                self._is_connected = False
        return False, f"连接失败: {last_err}"

    def _cleanup_active_session_locked(self) -> Tuple[Any, Any, Any]:
        old_client, old_link, old_stream = self.client, self._lora_link, self._lora_stream
        self.client = None
        self._lora_link = None
        self._lora_stream = None
        self._is_connected = False
        return old_client, old_link, old_stream

    @staticmethod
    def _close_handles(client: Any, link: Any, stream: Any) -> None:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if link is not None or stream is not None:
            try:
                from backend.drivers.ch32_lora_bridge import close_lora_ssh_session
                close_lora_ssh_session(link, stream)
            except Exception:
                pass

    def disconnect(self):
        """断开连接并重置为默认 TCP 模式，防止 lora_serial 状态泄漏至有线调用方。"""
        with self._lock:
            self._connect_gen += 1
            old_client, old_link, old_stream = self._cleanup_active_session_locked()
            self.transport_mode = "tcp"
            self.serial_port = ""
        try:
            from backend.drivers.ch32_lora_bridge import abort_inflight_lora_ssh
            abort_inflight_lora_ssh()
        except Exception:
            pass
        self._close_handles(old_client, old_link, old_stream)
        logger.info("SSH 连接已断开")

    def is_connected(self) -> bool:
        client = self.client
        if not self._is_connected or client is None:
            return False
        try:
            transport = client.get_transport()
            if transport and transport.is_active():
                return True
        except Exception:
            pass
        old = (None, None, None)
        with self._lock:
            if self.client is client:
                old = self._cleanup_active_session_locked()
        self._close_handles(*old)
        return False

    def test_latency(self) -> float:
        """测试与机器人的连接延迟 (ms)。上传期间直接返回低延迟占位，禁止建立新 TCP 连接干扰上传"""
        if self.upload_progress.get("is_uploading"):
            return 0.5
        if not self.is_connected():
            return -1.0
        if self.transport_mode == "lora_serial":
            return 120.0
        try:
            start = time.perf_counter()
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(1.0)
            res = s.connect_ex((self.host, self.port))
            s.close()
            if res == 0:
                return round((time.perf_counter() - start) * 1000, 1)
        except Exception:
            pass
        return 1.0

    def execute_command(self, command: str, sudo: bool = False, timeout: float = 30.0) -> Tuple[int, str, str]:
        """
        执行单条命令并同步返回 (exit_code, stdout_str, stderr_str)
        """
        if not self.is_connected():
            conn_ok, msg = self.connect(timeout=2.0)
            if not conn_ok:
                return -1, "", f"未连接至机器人: {msg}"

        try:
            client = self.client
            if client is None:
                return -1, "", "未连接至机器人"
            cmd = command
            if sudo:
                escaped_command = command.replace("'", "'\\''")
                escaped_pw = self.password.replace("'", "'\\''")
                cmd = f"echo '{escaped_pw}' | sudo -S -p '' bash -c '{escaped_command}'"

            with self._cmd_lock:
                stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
                out_str = stdout.read().decode("utf-8", errors="replace")
                err_str = stderr.read().decode("utf-8", errors="replace")
                exit_code = stdout.channel.recv_exit_status()
                return exit_code, out_str, err_str
        except Exception as e:
            logger.error(f"执行命令 '{command}' 异常: {e}")
            return -1, "", str(e)

    def execute_command_stream(self, command: str, callback: Callable[[str, bool], None], sudo: bool = False, timeout: float = 600.0) -> int:
        """
        流式执行命令，实时回调输出 (line, is_stderr)
        """
        if not self.is_connected():
            conn_ok, msg = self.connect()
            if not conn_ok:
                callback(f"[ERROR] 连接机器人失败: {msg}\n", True)
                return -1

        try:
            cmd = command
            if sudo:
                escaped_command = command.replace("'", "'\\''")
                escaped_pw = self.password.replace("'", "'\\''")
                cmd = f"echo '{escaped_pw}' | sudo -S -p '' bash -c '{escaped_command}'"

            stdin, stdout, stderr = self.client.exec_command(cmd, get_pty=True, timeout=timeout)

            # 读取输出
            while True:
                line = stdout.readline()
                if not line:
                    break
                callback(line, False)

            exit_code = stdout.channel.recv_exit_status()
            return exit_code
        except Exception as e:
            callback(f"[EXCEPTION] 命令执行异常: {str(e)}\n", True)
            return -1

    def upload_file(self, local_path: str, remote_path: str, progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None) -> Tuple[bool, str]:
        """
        通过独立 SFTP 会话上传本地文件至机器人，彻底避免与主命令/心跳通道竞争导致 Socket 10054
        """
        self.cancel_upload_flag = False

        if not os.path.exists(local_path):
            err_msg = f"本地文件不存在: {local_path}"
            self.upload_progress["status"] = "error"
            self.upload_progress["error_msg"] = err_msg
            self.upload_progress["is_uploading"] = False
            return False, err_msg

        total_bytes = os.path.getsize(local_path)
        filename = os.path.basename(local_path)

        if not self.is_connected():
            conn_ok, msg = self.connect()
            if not conn_ok:
                err_msg = f"连接未就绪: {msg}"
                self.upload_progress["status"] = "error"
                self.upload_progress["error_msg"] = err_msg
                self.upload_progress["is_uploading"] = False
                return False, err_msg

        if not self.is_high_speed:
            err_msg = "当前通过 LoRa 串口 SSH 无线连接（速率约 85 B/s），禁止传输大型镜像；请先在向导配置 Wi-Fi 或接入有线网线后上传"
            self.upload_progress["status"] = "error"
            self.upload_progress["error_msg"] = err_msg
            self.upload_progress["is_uploading"] = False
            return False, err_msg

        start_time = time.time()
        last_time = start_time
        last_bytes = 0

        self.upload_progress.update({
            "is_uploading": True,
            "filename": filename,
            "transferred_bytes": 0,
            "total_bytes": total_bytes,
            "percent": 0.0,
            "speed_mbps": 0.0,
            "eta_seconds": 0,
            "status": "uploading",
            "error_msg": "",
        })

        def _sftp_callback(transferred: int, total: int):
            nonlocal last_time, last_bytes
            now = time.time()
            dt = now - last_time
            if dt >= 0.25 or transferred >= total:
                dbytes = transferred - last_bytes
                speed = (dbytes / (1024 * 1024)) / dt if dt > 0 else 0.0
                percent = round((transferred / total) * 100.0, 1) if total > 0 else 0.0
                remaining_bytes = total - transferred
                eta = int(remaining_bytes / (speed * 1024 * 1024)) if speed > 0 else 0

                self.upload_progress.update({
                    "is_uploading": True,
                    "filename": filename,
                    "transferred_bytes": transferred,
                    "total_bytes": total,
                    "percent": percent,
                    "speed_mbps": round(speed, 2),
                    "eta_seconds": eta,
                    "status": "uploading",
                    "error_msg": "",
                })
                last_time = now
                last_bytes = transferred
                if progress_callback:
                    progress_callback(self.upload_progress)

        # 0. 暂停后台网络自愈重连，防止上传过程产生并发探测与 OpenSSH 队列争抢
        try:
            from .network_manager import network_manager
            network_manager.pause_auto_reconnect(3600.0)
        except Exception:
            pass

        upload_client = None
        sftp = None
        try:
            # 1. 确保远端父目录存在并授予完全写入权限（特别是 /home/ubuntu）
            remote_dir = os.path.dirname(remote_path).replace("\\", "/")
            if remote_dir and remote_dir != "/":
                self.execute_command(f"mkdir -p '{remote_dir}' && chmod 777 '{remote_dir}'", sudo=True)

            # 2. 远端存储空间前置检查 (预留 200MB 安全裕量)
            code_df, df_out, _ = self.execute_command(f"df -k '{remote_dir or '/tmp'}' | tail -n 1")
            if code_df == 0 and df_out.strip():
                parts = df_out.strip().split()
                if len(parts) >= 4:
                    try:
                        avail_kb = int(parts[3])
                        avail_bytes = avail_kb * 1024
                        if avail_bytes < total_bytes + 200 * 1024 * 1024:
                            err_space = f"机器人远端存储空间不足 (可用: {round(avail_bytes/(1024*1024*1024), 2)} GB, 需: {round(total_bytes/(1024*1024*1024), 2)} GB)"
                            logger.error(err_space)
                            self.upload_progress["status"] = "error"
                            self.upload_progress["error_msg"] = err_space
                            self.upload_progress["is_uploading"] = False
                            return False, err_space
                    except Exception:
                        pass

            # 3. 建立 100% 独立的专属 SFTP 客户端与传输通道，与主命令心跳彻底解耦
            for attempt in range(3):
                try:
                    upload_client = paramiko.SSHClient()
                    upload_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                    upload_client.connect(
                        hostname=self.host,
                        port=self.port,
                        username=self.username,
                        password=self.password,
                        timeout=25.0,
                        banner_timeout=25.0,
                        auth_timeout=25.0,
                        look_for_keys=False,
                        allow_agent=False
                    )
                    up_transport = upload_client.get_transport()
                    if up_transport:
                        up_transport.set_keepalive(15)
                        try:
                            # 优化 TCP 栈：禁用 Nagle 算法，减少小包延迟
                            up_transport.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                            # 放大发送/接收缓冲区至 2MB
                            up_transport.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2 * 1024 * 1024)
                            up_transport.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 * 1024 * 1024)
                        except Exception:
                            pass
                    sftp = upload_client.open_sftp()
                    logger.info(f"[SFTP-DEDICATED] 独立上传通道已就绪 (keepalive=15s, TCP_NODELAY=on, sndbuf=2MB)，开始传输 {filename} ...")
                    break
                except Exception as ex_conn:
                    logger.warning(f"独立 SFTP 通道建立尝试 {attempt+1}/3 失败: {ex_conn}")
                    if attempt < 2:
                        time.sleep(1.5)
                    else:
                        raise ex_conn



            # 4. 检查如果远端已存在完全一致大小的文件，可直接跳过重复传输
            try:
                rstat = sftp.stat(remote_path)
                if rstat.st_size == total_bytes:
                    logger.info(f"远端已存在完全同名且大小一致的文件 ({round(total_bytes/(1024*1024), 2)} MB)，跳过重复传输")
                    self.upload_progress.update({
                        "transferred_bytes": total_bytes,
                        "percent": 100.0,
                        "speed_mbps": 0.0,
                        "eta_seconds": 0,
                        "status": "completed",
                        "is_uploading": False,
                    })
                    if progress_callback:
                        progress_callback(self.upload_progress)
                    return True, f"文件已在远端存在且大小完整: {remote_path}"
            except Exception:
                pass

            # 5. 采用 32KB 分块 + 64 队列滑动窗口流控 (维持 2MB 在途队列)
            # 嵌入式 ARM sftp-server 缓冲有限，超过 2MB 在途积压时服务端会主动断连 (EOFError)
            chunk_size = 32 * 1024
            max_in_flight = 64
            transferred = 0
            with open(local_path, "rb") as fl:
                with sftp.file(remote_path, "wb") as fr:
                    fr.set_pipelined(True)
                    while True:
                        if self.cancel_upload_flag:
                            logger.info(f"用户已取消 SFTP 上传任务: {remote_path}")
                            self.upload_progress.update({
                                "status": "canceled",
                                "error_msg": "上传已由用户手动取消",
                                "is_uploading": False
                            })
                            # 异步清理残缺文件
                            threading.Thread(target=lambda: self.execute_command(f"rm -f '{remote_path}'", sudo=True), daemon=True).start()
                            return False, "上传已由用户手动取消"

                        chunk = fl.read(chunk_size)
                        if not chunk:
                            break
                        fr.write(chunk)
                        transferred += len(chunk)

                        # 滑动窗口流控：维持在途未确认请求 <= max_in_flight
                        while len(fr._reqs) > max_in_flight:
                            req = fr._reqs.popleft()
                            sftp._read_response(req)

                        _sftp_callback(transferred, total_bytes)

            self.upload_progress["status"] = "completed"
            self.upload_progress["percent"] = 100.0
            self.upload_progress["is_uploading"] = False
            if progress_callback:
                progress_callback(self.upload_progress)
            return True, f"文件成功上传至 {remote_path}"
        except Exception as e:
            err_details = f"{type(e).__name__}: {str(e)}" if str(e) else repr(e)
            err_msg = f"SFTP 上传失败: {err_details}"
            logger.error(err_msg)
            self.upload_progress["status"] = "error"
            self.upload_progress["error_msg"] = err_msg
            self.upload_progress["is_uploading"] = False
            return False, err_msg
        finally:
            try:
                from .network_manager import network_manager
                network_manager.pause_auto_reconnect(1.0)
            except Exception:
                pass
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass
            if upload_client:
                try:
                    upload_client.close()
                except Exception:
                    pass

    def cancel_upload(self) -> Dict[str, Any]:
        """取消当前的 SFTP 上传"""
        self.cancel_upload_flag = True
        self.upload_progress["is_uploading"] = False
        self.upload_progress["status"] = "canceled"
        self.upload_progress["error_msg"] = "上传已取消"
        logger.info("已触发 SFTP 上传任务取消指令")
        return {"success": True, "msg": "已触发取消上传"}

    def write_remote_text_file(self, content: str, remote_path: str, sudo: bool = True) -> Tuple[bool, str]:
        """向远程写入文本文件"""
        import shlex
        client = self.client
        if not self.is_connected() or client is None:
            return False, "未连接至机器人"

        temp_remote = f"/tmp/_vsis_tmp_{int(time.time()*1000)}.tmp"
        sftp = None
        try:
            sftp = client.open_sftp()
            with sftp.file(temp_remote, "w") as f:
                f.write(content)
            remote_dir = os.path.dirname(remote_path).replace("\\", "/")
            if remote_dir:
                self.execute_command(f"mkdir -p {shlex.quote(remote_dir)}", sudo=True)
            code, out, err = self.execute_command(
                f"cp {shlex.quote(temp_remote)} {shlex.quote(remote_path)} && rm -f {shlex.quote(temp_remote)}",
                sudo=sudo,
            )
            if code == 0:
                return True, "文件写入成功"
            return False, f"写入失败: {err}"
        except Exception as e:
            return False, f"写入文件异常: {str(e)}"
        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass

    def read_remote_text_file(self, remote_path: str) -> Tuple[bool, str]:
        """读取远程文本文件"""
        import shlex
        if not self.is_connected():
            return False, "未连接至机器人"
        code, out, err = self.execute_command(f"cat {shlex.quote(remote_path)}", sudo=False)
        if code == 0:
            return True, out
        return False, err


# 全局单例
ssh_manager = SSHManager()
