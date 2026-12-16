# @file: ai_execution_plan/tests/test_contract_http_core.py
# @brief: Upper <-> Lower live loopback HTTP contract tests for health and task-chain endpoints.

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import pathlib
import socket
import sys
import threading
import unittest

from backend.network_manager import network_manager

TESTS_DIR = str(pathlib.Path(__file__).resolve().parent)
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

from conftest import LowerLoopbackHarness


class TestHttpCoreContracts(unittest.TestCase):
    _harness: LowerLoopbackHarness

    @classmethod
    def setUpClass(cls) -> None:
        cls._harness = LowerLoopbackHarness().start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._harness.stop()

    def test_health_and_task_chain_status_schema(self) -> None:
        client = self._harness.client
        port = self._harness.port

        h = client.health("127.0.0.1", port=port)
        self.assertTrue(h.ok, h.message)
        self.assertEqual(h.status_code, 200)
        for key in ("ok", "robot_id", "robot_uuid", "motion_state", "safety_locked"):
            self.assertIn(key, h.data)
        self.assertEqual(h.data["robot_id"], "T1")

        tc = client.get_task_chain_status("127.0.0.1", port=port)
        self.assertTrue(tc.ok, tc.message)
        self.assertIn("state", tc.data)

    def test_scan_probe_rejects_tun_and_non_robot_http_and_accepts_real_robot(self) -> None:
        hit = network_manager._check_ip_port("127.0.0.1", port=self._harness.port, timeout=0.6, check_ssh=False)
        self.assertIsNotNone(hit)
        assert hit is not None
        self.assertTrue(hit["has_http"])
        self.assertEqual(hit["robot_id"], "T1")
        self.assertEqual(hit["device_type"], "机器人节点")
        self.assertEqual(hit["default_hint"], "Robot T1")
        ssh_dtype, ssh_hint = network_manager._classify_scan_node(False, True, "")
        self.assertEqual((ssh_dtype, ssh_hint), ("SSH 主机", ""))
        self.assertNotIn("G1", ssh_dtype)
        self.assertNotIn("机器人", ssh_dtype)

        # 1. Bare TCP listener accepting SYN without HTTP health response (simulates Clash/TUN false positive)
        silent_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        silent_srv.bind(("127.0.0.1", 0))
        silent_srv.listen(4)
        silent_port = silent_srv.getsockname()[1]

        def _accept_and_hold() -> None:
            try:
                conn, _ = silent_srv.accept()
                conn.close()
            except OSError:
                pass

        t1 = threading.Thread(target=_accept_and_hold, daemon=True)
        t1.start()
        try:
            self.assertIsNone(network_manager._check_ip_port("127.0.0.1", port=silent_port, timeout=0.25, check_ssh=False))
        finally:
            silent_srv.close()

        # 2. Non-robot HTTP 200 JSON service must also be rejected
        class _DummyHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return
            def do_GET(self) -> None:
                body = b'{"hello":"world"}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = HTTPServer(("127.0.0.1", 0), _DummyHandler)
        t2 = threading.Thread(target=httpd.serve_forever, daemon=True)
        t2.start()
        try:
            self.assertIsNone(network_manager._check_ip_port("127.0.0.1", port=httpd.server_address[1], timeout=0.4, check_ssh=False))
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
