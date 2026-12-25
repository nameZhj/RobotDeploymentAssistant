# @file: backend/drivers/ch32_lora_bridge.py
# @brief: CH32 Ethernet-over-LoRa serial SSH(:22) and HTTP(:8090) bridge
# @exports: filter_valid_lora_ports, probe_ch340_ports, LoraSocket, compact_paramiko_transport, open_lora_ssh_client, close_lora_ssh_session, abort_inflight_lora_ssh, is_ch32_ssh_active, request_lora_http_json
"""
CH32 LoRa USB 无线桥接模块：
通过 E22-900T22U + CH340 (9600bps 8N1) 与机器人端 CH32 (192.168.123.60) 建立 LRMP 流通道：
- 一键部署向导阶段：open_lora_ssh_client() 代理 TCP -> 192.168.123.164:22（SSH 协议需要 prime_banner()）
- 运维与调试中心：request_lora_http_json() 代理 TCP -> 192.168.123.164:8090（0 SSH，HTTP 请求先发送）
"""
from __future__ import annotations

import json
import logging
import re
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.drivers.lora_link import (
    LinkError,
    LoraLink,
    SerialTransport,
    resolve_serial_port,
)

logger = logging.getLogger("CH32LoraBridge")

_CH32_LOCK = threading.Lock()
_SSH_STATE_LOCK = threading.Lock()
_ACTIVE_SSH_PORT = ""
_INFLIGHT_SSH_LINK: Optional[LoraLink] = None
# CH32 MiniTcp keeps client-initiated closes in TIME_WAIT for 2000ms (MINI_TCP_TIME_WAIT_MS);
# track active-close cooldown so back-to-back LoRa HTTP calls do not have OPEN silently dropped.
_ACTIVE_CLOSE_UNTIL = 0.0
_FIRMWARE_TIME_WAIT_S = 2.15


def abort_inflight_lora_ssh() -> None:
    """中断正在握手中的 LoRa SSH 链路，避免用户关闭向导后等待超时。"""
    with _SSH_STATE_LOCK:
        link = _INFLIGHT_SSH_LINK
    if link is not None:
        try:
            link.cancel_stream()
        except Exception:
            pass


def is_ch32_ssh_active() -> bool:
    """检查当前是否持有活跃的 LoRa SSH 通道（避免 HTTP 探测打断部署会话）。"""
    with _SSH_STATE_LOCK:
        return bool(_ACTIVE_SSH_PORT)


def _set_active_ssh_port(port: str) -> None:
    with _SSH_STATE_LOCK:
        global _ACTIVE_SSH_PORT
        _ACTIVE_SSH_PORT = str(port or "").strip()


_CH34X_PIDS = {0x7523, 0x5523, 0x7522, 0x55D4}
_USB_UART_VIDS = {0x1A86, 0x10C4, 0x0403, 0x067B}
_IGNORED_PORT_KEYWORDS = (
    "bluetooth", "bthenum", "virtual", "eltima", "vsbc",
    "com0com", "vspd", "acpi\\", "pnp0501", "intel(r) active management", "amt", "modem",
)


def filter_valid_lora_ports(raw_ports: Any) -> List[Dict[str, Any]]:
    """Filter raw pyserial port descriptors to valid physical USB-UART/CH340 adapters (CH340 first)."""
    items: List[Dict[str, Any]] = []
    for p in (raw_ports or []):
        dev = str(getattr(p, "device", "") or "").strip()
        desc = str(getattr(p, "description", "") or "").strip()
        hwid = str(getattr(p, "hwid", "") or "").strip()
        vid = getattr(p, "vid", None)
        pid = getattr(p, "pid", None)
        text = f"{desc} {hwid}".lower()
        if not dev or any(k in text for k in _IGNORED_PORT_KEYWORDS):
            continue
        is_ch340 = bool(vid == 0x1A86 and pid in _CH34X_PIDS)
        has_usb_id = (vid is not None and pid is not None) or ("usb vid:pid=" in text)
        is_usb_uart = is_ch340 or (vid in _USB_UART_VIDS) or (
            has_usb_id and any(k in text for k in ("ch34", "usb-serial", "cp210", "ftdi", "pl2303", "uart", "serial"))
        )
        if not is_usb_uart:
            continue
        items.append({"port": dev, "description": desc, "hwid": hwid, "is_ch340": is_ch340, "is_usb_uart": True})

    def _port_sort_key(item: Dict[str, Any]) -> Tuple[bool, bool, int, str]:
        m = re.search(r"(\d+)$", item["port"])
        return (not item["is_ch340"], not item["is_usb_uart"], int(m.group(1)) if m else 9999, item["port"])

    items.sort(key=_port_sort_key)
    return items


def probe_ch340_ports() -> List[Dict[str, Any]]:
    """枚举本机有效 USB-UART 串口，优先返回 CH340 (VID=1A86)，过滤主板 COM1 与虚拟/蓝牙串口。"""
    try:
        from serial.tools import list_ports
        return filter_valid_lora_ports(list_ports.comports())
    except Exception as e:
        logger.debug("枚举串口设备异常: %s", e)
        return []


def _pick_serial_port(requested: str = "") -> str:
    req = str(requested or "").strip()
    if req:
        return req
    try:
        return resolve_serial_port(None)
    except Exception:
        ports = probe_ch340_ports()
        usb_uarts = [p["port"] for p in ports if p.get("is_usb_uart")]
        if len(usb_uarts) == 1:
            return usb_uarts[0]
        if usb_uarts:
            raise LinkError(f"检测到多个 USB 串口 ({', '.join(usb_uarts)})，请明确选择 LingBridge 串口")
        raise LinkError("未检测到 LingBridge 串口 (VID:PID=1A86:7523)")


def _release_conflicting_serial(port: str) -> None:
    """若 legacy serial_manager 占用了同一串口，先无静默字节释放它（禁发 ALL|STOP）。"""
    try:
        from backend.serial_manager import serial_manager
        if serial_manager.is_connected():
            cur = str(getattr(serial_manager, "current_port", "") or "").strip()
            if not port or cur.upper() == port.strip().upper():
                serial_manager.disconnect(safety_stop=False)
                time.sleep(0.1)
    except Exception:
        pass


class LoraSocket:
    """向 Paramiko 或轻量 HTTP 客户端暴露标准 socket 语义。"""

    def __init__(self, link: LoraLink, on_close: Optional[Callable[[], None]] = None):
        self.link = link
        self._on_close = on_close
        self.timeout: Optional[float] = None
        self._closed = False
        self.buffer = bytearray()

    def prime_banner(self, wait_timeout: float = 90.0) -> bytes:
        """SSH (:22) 建连专用：等待服务端先发送 SSH-2.0 banner 后再交由 Paramiko 握手。"""
        deadline = time.monotonic() + max(5.0, float(wait_timeout))
        while b"\n" not in self.buffer:
            if self._closed:
                raise EOFError("LingBridge 会话已取消")
            if time.monotonic() >= deadline:
                raise TimeoutError("等待机器人 SSH banner 超时 (LingBridge)")
            data = self.link.recv(timeout=0.2)
            if data == b"":
                raise EOFError("机器人在返回 SSH 标识前断开了连接")
            if data:
                self.buffer.extend(data)
                if len(self.buffer) > 8192:
                    raise ValueError("SSH 标识过长，协议异常")
        return bytes(self.buffer)

    def settimeout(self, value: Optional[float]) -> None:
        self.timeout = value

    def gettimeout(self) -> Optional[float]:
        return self.timeout

    def send(self, data: bytes) -> int:
        if self._closed:
            return 0
        try:
            return self.link.send(bytes(data))
        except LinkError:
            if self._closed:
                raise EOFError("LingBridge 会话已取消") from None
            raise

    def sendall(self, data: bytes) -> None:
        view = memoryview(bytes(data))
        offset = 0
        while offset < len(view):
            sent = self.send(view[offset:].tobytes())
            if sent <= 0:
                raise EOFError("LingBridge 发送返回 0 字节")
            offset += sent

    def recv(self, size: int) -> bytes:
        if self.buffer:
            chunk = bytes(self.buffer[:size])
            del self.buffer[:size]
            return chunk
        if self._closed:
            return b""
        try:
            data = self.link.recv(max_bytes=size, timeout=self.timeout)
        except LinkError:
            if self._closed:
                return b""
            raise
        if data is None:
            raise socket.timeout("LingBridge recv timed out")
        return data

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self.link.close()
            finally:
                if self._on_close is not None:
                    try:
                        self._on_close()
                    except Exception:
                        pass

    def cancel(self) -> None:
        self._closed = True
        try:
            self.link.cancel_stream()
        finally:
            if self._on_close is not None:
                try:
                    self._on_close()
                except Exception:
                    pass


def _filter_pref(wanted: Tuple[str, ...], supported: Tuple[str, ...]) -> Tuple[str, ...]:
    matched = tuple(x for x in wanted if x in supported)
    return matched if matched else supported


def compact_paramiko_transport(sock, **kwargs):
    """精简 Paramiko 握手套件并延迟 zlib@openssh.com 压缩至认证后，适配 9600bps LoRa。"""
    import paramiko

    class _DelayedCompressionTransport(paramiko.Transport):
        def use_compression(self, compress: bool = True):
            self.get_security_options().compression = (
                ("zlib@openssh.com", "none") if compress else ("none",)
            )

    transport = _DelayedCompressionTransport(sock, **kwargs)
    transport.handshake_timeout = 180.0
    options = transport.get_security_options()
    base = paramiko.Transport
    options.kex = _filter_pref(("curve25519-sha256@libssh.org", "curve25519-sha256"), getattr(base, "_preferred_kex", options.kex))
    options.key_types = _filter_pref(("ssh-ed25519", "ecdsa-sha2-nistp256"), getattr(base, "_preferred_keys", options.key_types))
    options.ciphers = _filter_pref(("aes128-ctr",), getattr(base, "_preferred_ciphers", options.ciphers))
    options.digests = _filter_pref(("hmac-sha2-256-etm@openssh.com", "hmac-sha2-256"), getattr(base, "_preferred_macs", options.digests))
    transport.use_compression(True)
    return transport


def open_lora_ssh_client(
    serial_port: str = "",
    target_ip: str = "192.168.123.164",
    target_port: int = 22,
    username: str = "unitree",
    password: str = "123",
    rto: float = 2.0,
    retries: int = 5,
    fast_link: bool = True,
) -> Tuple[Any, LoraLink, LoraSocket, str]:
    """通过 CH32 LoRa 串口建立 Paramiko SSHClient（仅限部署向导）。"""
    import paramiko

    port = _pick_serial_port(serial_port)
    if not _CH32_LOCK.acquire(timeout=6.0):
        raise LinkError("LingBridge 串口当前正忙，请稍候重试")

    transport: Optional[SerialTransport] = None
    link: Optional[LoraLink] = None
    stream: Optional[LoraSocket] = None
    client: Optional[paramiko.SSHClient] = None
    try:
        cooldown_rem = _ACTIVE_CLOSE_UNTIL - time.monotonic()
        if cooldown_rem > 0.0:
            time.sleep(min(cooldown_rem, 2.5))
        _release_conflicting_serial(port)
        transport = SerialTransport.open(port, 9600)
        link = LoraLink(
            transport,
            rto=rto,
            max_retries=retries,
            data_yield=1.5,
            fast_link=fast_link,
        )
        with _SSH_STATE_LOCK:
            global _INFLIGHT_SSH_LINK
            _INFLIGHT_SSH_LINK = link
        link.handshake(timeout=20.0)
        link.open_target(target_ip, int(target_port), timeout=25.0)
        stream = LoraSocket(link, on_close=lambda: _set_active_ssh_port(""))
        stream.prime_banner(wait_timeout=60.0)

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        client.connect(
            target_ip,
            port=int(target_port),
            username=username,
            password=password,
            sock=stream,
            allow_agent=False,
            look_for_keys=False,
            compress=True,
            banner_timeout=90,
            auth_timeout=180,
            channel_timeout=180,
            transport_factory=compact_paramiko_transport,
        )
        tr = client.get_transport()
        if tr:
            tr.set_keepalive(30)
        _set_active_ssh_port(port)
        return client, link, stream, port
    except Exception:
        if stream is not None:
            try:
                stream.cancel()
            except Exception:
                pass
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if link is not None:
            try:
                link.close(send_close=False)
            except Exception:
                pass
        elif transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        _set_active_ssh_port("")
        raise
    finally:
        with _SSH_STATE_LOCK:
            if _INFLIGHT_SSH_LINK is link:
                _INFLIGHT_SSH_LINK = None
        _CH32_LOCK.release()


def close_lora_ssh_session(link: Optional[LoraLink], stream: Optional[LoraSocket]) -> None:
    """安全关闭 LoRa SSH 链路并解除全局串口占用标记（先释放物理串口再解锁占用标记）。"""
    global _ACTIVE_CLOSE_UNTIL
    try:
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        if link is not None:
            try:
                link.close()
            except Exception:
                pass
        if link is not None or stream is not None:
            _ACTIVE_CLOSE_UNTIL = max(_ACTIVE_CLOSE_UNTIL, time.monotonic() + _FIRMWARE_TIME_WAIT_S)
    finally:
        _set_active_ssh_port("")


def _parse_chunked_complete(raw_body: bytes) -> Optional[bytes]:
    """Incrementally parse HTTP/1.1 chunked body; return decoded bytes only when complete terminating 0-chunk is present."""
    out = bytearray()
    idx = 0
    n = len(raw_body)
    while True:
        crlf = raw_body.find(b"\r\n", idx)
        if crlf < 0:
            return None
        size_token = raw_body[idx:crlf].split(b";", 1)[0].strip()
        try:
            chunk_len = int(size_token, 16)
        except ValueError:
            return None
        idx = crlf + 2
        if chunk_len == 0:
            # Consume optional trailers until empty line (\r\n)
            if raw_body[idx : idx + 2] == b"\r\n":
                return bytes(out)
            end_trailers = raw_body.find(b"\r\n\r\n", idx)
            return bytes(out) if end_trailers >= 0 else None
        if idx + chunk_len + 2 > n:
            return None
        out.extend(raw_body[idx : idx + chunk_len])
        idx += chunk_len + 2


def _parse_http_head(buf: bytes) -> Optional[Tuple[int, Optional[int], bool, bytes]]:
    sep = buf.find(b"\r\n\r\n")
    if sep < 0:
        return None
    head_text = buf[:sep].decode("latin1", errors="replace")
    body = buf[sep + 4 :]
    lines = head_text.split("\r\n")
    if not lines:
        return None
    parts = lines[0].split(" ", 2)
    try:
        status_code = int(parts[1])
    except Exception:
        status_code = 0

    content_length: Optional[int] = None
    is_chunked = False
    for line in lines[1:]:
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        kl, vl = k.strip().lower(), v.strip().lower()
        if kl == "content-length":
            try:
                content_length = int(vl)
            except ValueError:
                pass
        elif kl == "transfer-encoding" and "chunked" in vl:
            is_chunked = True
    return status_code, content_length, is_chunked, body


def _http_response_complete(buf: bytes) -> Optional[Tuple[int, bytes]]:
    meta = _parse_http_head(buf)
    if meta is None:
        return None
    status_code, content_length, is_chunked, body = meta
    if status_code in (204, 304):
        return status_code, b""
    if is_chunked:
        decoded = _parse_chunked_complete(body)
        return (status_code, decoded) if decoded is not None else None
    if content_length is not None:
        return (status_code, body[:content_length]) if len(body) >= content_length else None
    return None


def request_lora_http_json(
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    serial_port: str = "",
    target_ip: str = "192.168.123.164",
    target_port: int = 8090,
    timeout_s: float = 45.0,
    rto: float = 2.0,
    retries: int = 5,
) -> Tuple[bool, int, Any, str]:
    """
    通过 CH32 LoRa 单次 TCP 代理向机器人下位机 :8090 发起 HTTP/1.1 JSON 请求（0 SSH）。
    返回: (ok, status_code, parsed_json_or_none, error_msg)
    """
    if is_ch32_ssh_active():
        return False, 0, None, "LingBridge 串口当前正由部署向导 SSH 占用，请先关闭部署向导或改用有线/Wi-Fi"

    try:
        port = _pick_serial_port(serial_port)
    except Exception as exc:
        return False, 0, None, str(exc)

    wait_lock_s = min(float(timeout_s), 8.0)
    if not _CH32_LOCK.acquire(timeout=wait_lock_s):
        return False, 0, None, "LingBridge 串口通道忙碌，请稍候重试"

    global _ACTIVE_CLOSE_UNTIL
    transport: Optional[SerialTransport] = None
    link: Optional[LoraLink] = None
    stream_opened = False
    peer_eof = False
    deadline = time.monotonic() + max(10.0, float(timeout_s))
    try:
        cooldown_rem = _ACTIVE_CLOSE_UNTIL - time.monotonic()
        if cooldown_rem > 0.0:
            time.sleep(min(cooldown_rem, max(0.0, deadline - time.monotonic())))
        _release_conflicting_serial(port)
        transport = SerialTransport.open(port, 9600)
        link = LoraLink(transport, rto=rto, max_retries=retries, data_yield=1.5, fast_link=True)
        link.handshake(timeout=min(15.0, max(5.0, deadline - time.monotonic())))
        link.open_target(target_ip, int(target_port), timeout=min(20.0, max(5.0, deadline - time.monotonic())))
        stream_opened = True

        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
        req_lines = [
            f"{method.upper()} {path} HTTP/1.1",
            f"Host: {target_ip}:{target_port}",
            "Connection: close",
            "Accept: application/json",
        ]
        if payload is not None:
            req_lines.append("Content-Type: application/json")
            req_lines.append(f"Content-Length: {len(body_bytes)}")
        raw_req = ("\r\n".join(req_lines) + "\r\n\r\n").encode("ascii") + body_bytes

        rem_send = deadline - time.monotonic()
        if rem_send <= 0:
            return False, 0, None, "LingBridge HTTP 请求建连耗时过长，已超时"
        link.send(raw_req, timeout=rem_send)

        rx_buf = bytearray()
        parsed_res: Optional[Tuple[int, bytes]] = None
        while time.monotonic() < deadline:
            rem = min(1.0, max(0.05, deadline - time.monotonic()))
            chunk = link.recv(max_bytes=4096, timeout=rem)
            if chunk is None:
                continue
            if chunk == b"":
                peer_eof = True
                break
            rx_buf.extend(chunk)
            parsed_res = _http_response_complete(bytes(rx_buf))
            if parsed_res is not None:
                break

        # Because we sent Connection: close, give the server/CH32 a brief window (~1.6s:
        # 0.1s ACK guard + ~0.5s ACK RF + ~0.5s CLOSE RF) to complete passive TCP close
        # (CLOSE_WAIT -> LAST_ACK -> CLOSED, 0ms TIME_WAIT).
        if parsed_res is not None and not peer_eof:
            eof_deadline = min(deadline, time.monotonic() + 1.6)
            while time.monotonic() < eof_deadline:
                try:
                    tail = link.recv(max_bytes=256, timeout=min(0.2, max(0.05, eof_deadline - time.monotonic())))
                except Exception:
                    break
                if tail == b"":
                    peer_eof = True
                    break

        if parsed_res is None:
            meta = _parse_http_head(bytes(rx_buf))
            if meta is None:
                return False, 0, None, f"LingBridge HTTP 等待响应超时 ({path})"
            status_code, content_length, is_chunked, raw_body = meta
            if not peer_eof:
                return False, status_code, None, f"LingBridge HTTP 响应未完整接收即超时 ({path})"
            if is_chunked:
                decoded = _parse_chunked_complete(raw_body)
                if decoded is None:
                    return False, status_code, None, f"LingBridge HTTP chunked 响应被截断 ({path})"
                raw_body = decoded
            elif content_length is not None and len(raw_body) < content_length:
                return False, status_code, None, f"LingBridge HTTP 响应体不完整 ({len(raw_body)}/{content_length} B)"
        else:
            status_code, raw_body = parsed_res

        text_body = raw_body.decode("utf-8", errors="replace").strip()
        json_ok = True
        try:
            data = json.loads(text_body) if text_body else {}
        except Exception:
            json_ok = False
            data = {"raw": text_body}

        if not json_ok:
            return False, status_code, None, f"LingBridge HTTP 返回非 JSON 响应 (HTTP {status_code})"

        ok = 200 <= status_code < 300
        err_msg = "" if ok else (data.get("msg") or data.get("message") or data.get("error") or f"HTTP {status_code}") if isinstance(data, dict) else f"HTTP {status_code}"
        return ok, status_code, data, str(err_msg)
    except Exception as exc:
        return False, 0, None, f"LingBridge HTTP 请求失败: {exc}"
    finally:
        if link is not None:
            try:
                link.close(send_close=not peer_eof)
            except Exception:
                pass
            if stream_opened and not peer_eof:
                _ACTIVE_CLOSE_UNTIL = time.monotonic() + _FIRMWARE_TIME_WAIT_S
        elif transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        _CH32_LOCK.release()
