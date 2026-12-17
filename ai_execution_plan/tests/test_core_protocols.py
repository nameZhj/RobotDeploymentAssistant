# @file: ai_execution_plan/tests/test_core_protocols.py
# @brief: Deterministic tests for LoraLink half-duplex protocol, CH32 HTTP parser, SSH mode switch, and IPv4 guards.

from __future__ import annotations

import pathlib
import queue
import sys
from types import SimpleNamespace
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from backend.drivers.ch32_lora_bridge import _http_response_complete, _parse_chunked_complete, filter_valid_lora_ports
from backend.drivers.lora_link import (
    FAST_TURNAROUND,
    Frame,
    FrameDecoder,
    FrameType,
    LoraLink,
    cobs_decode,
    cobs_encode,
    crc16_ccitt_false,
    encode_wire,
)
from backend.g1_wifi_parser import parse_static_ipv4
from backend.network_manager import NetworkManager
from backend.ssh_client import SSHManager
from src.services.deployment_ready_check import evaluate_deployment_readiness


class _MemoryHalfPipe:
    """In-memory byte pipe matching LoraLink's Transport interface (no mocks)."""

    def __init__(self, rx_q: "queue.Queue[bytes]", tx_q: "queue.Queue[bytes]") -> None:
        self._rx = rx_q
        self._tx = tx_q
        self._closed = False

    def read(self, size: int, timeout: float = 0.05) -> bytes:
        if self._closed:
            return b""
        try:
            return self._rx.get(timeout=max(0.01, min(0.05, timeout)))
        except queue.Empty:
            return b""

    def write(self, data: bytes) -> None:
        if not self._closed:
            self._tx.put(bytes(data))

    def close(self) -> None:
        self._closed = True


class TestCoreProtocolsAndGuards(unittest.TestCase):
    def test_cobs_crc_and_fragmented_resync(self) -> None:
        self.assertEqual(crc16_ccitt_false(b"123456789"), 0x29B1)
        raw = b"\x00hello\x00world\x00"
        self.assertEqual(cobs_decode(cobs_encode(raw)), raw)

        f1 = Frame(FrameType.DATA, session=7, seq=0, ack=0, payload=b"abc")
        f2 = Frame(FrameType.ACK, session=7, seq=0, ack=3)
        corrupted = bytearray(encode_wire(f1))
        corrupted[5] ^= 0xFF
        stream = bytes(corrupted) + encode_wire(f1) + encode_wire(f2)

        errs: list[str] = []
        dec = FrameDecoder(on_error=errs.append)
        frames = []
        for idx in range(0, len(stream), 3):
            frames.extend(dec.feed(stream[idx : idx + 3]))
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0].payload, b"abc")
        self.assertEqual(frames[1].ack, 3)
        self.assertTrue(any(e in ("crc", "cobs", "protocol") for e in errs))

    def test_lora_open_ack_enforces_fast_turnaround_for_first_data(self) -> None:
        q_pc_to_mcu: "queue.Queue[bytes]" = queue.Queue()
        q_mcu_to_pc: "queue.Queue[bytes]" = queue.Queue()
        transport = _MemoryHalfPipe(q_mcu_to_pc, q_pc_to_mcu)
        now = [100.0]
        link = LoraLink(transport, rto=0.5, max_retries=2, fast_link=True, clock=lambda: now[0])
        try:
            with link._condition:
                link._establish(42)
                link._fast_mode = True
                link._pending = type("_P", (), {"operation": "OPEN", "done": False, "error": None, "result": None})()
            link._handle_frame(Frame(FrameType.OPEN_ACK, session=42, payload=b"\x00"))
            self.assertTrue(link._stream_open)
            self.assertGreaterEqual(link._poll_not_before, 100.0 + FAST_TURNAROUND)
            self.assertGreaterEqual(link._data_not_before, 100.0 + FAST_TURNAROUND)
        finally:
            link.close(send_close=False)

    def test_ch32_http_chunked_and_truncation_guards(self) -> None:
        chunked_raw = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\n{\"ok\"\r\n6\r\n:true}\r\n0\r\n\r\n"
        res = _http_response_complete(chunked_raw)
        self.assertEqual(res, (200, b'{"ok":true}'))
        self.assertIsNone(_http_response_complete(chunked_raw[:-5]))
        self.assertIsNone(_parse_chunked_complete(b"5\r\nabc"))

        cl_raw = b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\n\r\n{\"ok\":true}"
        self.assertEqual(_http_response_complete(cl_raw), (200, b'{"ok":true}'))
        self.assertIsNone(_http_response_complete(cl_raw[:-2]))

    def test_ssh_set_credentials_preserves_lora_mode_on_switch(self) -> None:
        mgr = SSHManager()
        mgr._is_connected = True
        mgr.set_credentials(
            host="192.168.123.164",
            port=22,
            username="unitree",
            password="123",
            transport_mode="lora_serial",
            serial_port="COM5",
        )
        self.assertEqual(mgr.transport_mode, "lora_serial")
        self.assertEqual(mgr.serial_port, "COM5")
        self.assertFalse(mgr._is_connected)

    def test_parse_static_ipv4_canonicalization_and_wired_subnet_block(self) -> None:
        cfg = parse_static_ipv4("192.168.31.50/24", gateway="192.168.31.1", dns=["192.168.31.1"])
        self.assertEqual(cfg.address, "192.168.31.50/24")
        self.assertEqual(cfg.gateway, "192.168.31.1")

        with self.assertRaises(ValueError):
            parse_static_ipv4("192.168.123.50/24")
        with self.assertRaises(ValueError):
            parse_static_ipv4("192.168.31.0/24")

    def test_win_subprocess_handles_non_gbk_bytes_without_readerthread_crash(self) -> None:
        self.assertEqual(NetworkManager._decode_win_output("请求管理员权限".encode("utf-8")), "请求管理员权限")
        self.assertEqual(NetworkManager._decode_win_output("请求管理员权限".encode("gbk")), "请求管理员权限")
        rc, out, _ = NetworkManager._run_win_cmd(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'ok:\\x87\\xff\\n')"],
            timeout_s=5.0,
        )
        self.assertEqual(rc, 0)
        self.assertIn("ok:", out)

    def test_evaluate_deployment_readiness_strict_gates(self) -> None:
        r0 = evaluate_deployment_readiness({"host": "", "http_online": False})
        self.assertFalse(r0["ready"])
        self.assertEqual((r0["passed_count"], r0["first_fix_step"]), (0, 1))

        base = {"host": "192.168.31.10", "http_online": True, "is_container_running": True, "robot_id": "A", "autostart_configured": False, "has_license": True, "license_valid": True, "is_ctrl_running": True}
        r1 = evaluate_deployment_readiness(base)
        self.assertFalse(r1["ready"])
        self.assertEqual((r1["passed_count"], r1["first_fix_step"]), (4, 2))

        r2 = evaluate_deployment_readiness({**base, "autostart_configured": True, "license_valid": False})
        self.assertFalse(r2["ready"])
        self.assertEqual((r2["passed_count"], r2["first_fix_step"]), (4, 3))

        r3 = evaluate_deployment_readiness({**base, "autostart_configured": True, "is_ctrl_running": False})
        self.assertFalse(r3["ready"])
        self.assertEqual(r3["first_fix_step"], 3)

        r_ok = evaluate_deployment_readiness({**base, "autostart_configured": True})
        self.assertTrue(r_ok["ready"])
        self.assertEqual((r_ok["passed_count"], r_ok["first_fix_step"]), (5, 0))

    def test_filter_valid_lora_ports_excludes_legacy_and_virtual_ports(self) -> None:
        raw = [
            SimpleNamespace(device="COM1", description="通信端口 (COM1)", hwid="ACPI\\PNP0501\\0", vid=None, pid=None),
            SimpleNamespace(device="COM2", description="ELTIMA Virtual Serial Port", hwid="VSBC\\DEVICES\\0000", vid=None, pid=None),
            SimpleNamespace(device="COM9", description="Bluetooth Link", hwid="BTHENUM\\DEV", vid=None, pid=None),
            SimpleNamespace(device="COM10", description="Intel(R) Active Management Technology - SOL", hwid="PCI\\VEN_8086", vid=0x8086, pid=0x51E0),
            SimpleNamespace(device="COM7", description="Silicon Labs CP210x", hwid="USB VID:PID=10C4:EA60", vid=0x10C4, pid=0xEA60),
            SimpleNamespace(device="COM6", description="USB-SERIAL CH340", hwid="USB VID:PID=1A86:7523", vid=0x1A86, pid=0x7523),
        ]
        self.assertEqual([p["port"] for p in filter_valid_lora_ports(raw)], ["COM6", "COM7"])


if __name__ == "__main__":
    unittest.main()
