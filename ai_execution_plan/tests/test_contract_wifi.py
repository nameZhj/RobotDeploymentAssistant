# @file: ai_execution_plan/tests/test_contract_wifi.py
# @brief: Upper <-> Lower live loopback HTTP contract tests for Wi-Fi status, compact LoRa scan, and 4-layer guards.

from __future__ import annotations

import json
import subprocess
import sys
import unittest

from conftest import LOWER_DIR, LowerLoopbackHarness, UPPER_DIR  # noqa: E402

if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from backend import g1_wifi_service, ssh_wifi_ops  # noqa: E402
from backend.g1_wifi_parser import build_scan_cmd  # noqa: E402


class _FakeSshMgr:
    def __init__(self) -> None:
        self.transport_mode, self.host, self.port, self.serial_port = "lora_serial", "127.0.0.1", 22, "COM6"
        self.password, self.is_high_speed = "123", False
        self.calls: list[tuple[bool, str]] = []

    def is_connected(self) -> bool:
        return True

    def execute_command(self, cmd: str, sudo: bool = False, timeout: float = 30.0):
        self.calls.append((sudo, cmd))
        if "device show" in cmd:
            return 0, "wifi\n", ""
        if not sudo:
            return 0, "*:Studio5G:AA\\:11\\:22\\:33\\:44\\:01:149:5745 MHz:88:WPA2\n", ""
        return 0, (
            "*:Studio5G:AA\\:11\\:22\\:33\\:44\\:01:149:5745 MHz:88:WPA2\n"
            " :Lab_5G:AA\\:11\\:22\\:33\\:44\\:02:36:5180 MHz:72:WPA2\n"
            " :Guest24:AA\\:11\\:22\\:33\\:44\\:03:6:2437 MHz:55:WPA2\n"
        ), ""


class TestHttpWifiContracts(unittest.TestCase):
    _harness: LowerLoopbackHarness

    @classmethod
    def setUpClass(cls) -> None:
        cls._harness = LowerLoopbackHarness().start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._harness.stop()

    def test_wifi_status_and_compact_lora_scan_contract(self) -> None:
        client = self._harness.client
        port = self._harness.port

        st = client.wifi_status("127.0.0.1", ifname="wlan0", port=port)
        self.assertTrue(st.ok, st.message)
        self.assertEqual(st.data["state"]["ip_address"], "192.168.31.88")
        self.assertEqual(st.data["wired_interfaces"][0]["device"], "eth0")

        compact = client._request_json(
            "GET", "127.0.0.1", "/api/v1/wifi/scan?ifname=wlan0&rescan=no&limit=2&compact=1", port=port,
        )
        self.assertTrue(compact.ok, compact.message)
        self.assertTrue(compact.data.get("truncated"))
        self.assertEqual(len(compact.data["networks"]), 2)
        self.assertNotIn("raw_scan", compact.data)
        self.assertNotIn("bssid", compact.data["networks"][0])
        self.assertEqual(compact.data["networks"][0]["ssid"], "Studio5G")

    def test_wifi_four_layer_guards_over_real_http(self) -> None:
        client = self._harness.client
        port = self._harness.port

        wired_resp = client.wifi_connect("127.0.0.1", ssid="Studio5G", password="pw", ifname="eth0", port=port)
        self.assertFalse(wired_resp.ok)
        self.assertEqual(wired_resp.status_code, 403)
        self.assertEqual(wired_resp.data.get("error_code"), "WIRED_INTERFACE_PROTECTED")

        conflict_resp = client.wifi_connect("127.0.0.1", ssid="BadSubnetAP", password="pw", ifname="wlan0", port=port)
        self.assertFalse(conflict_resp.ok)
        self.assertEqual(conflict_resp.status_code, 400)
        self.assertEqual(conflict_resp.data.get("error_code"), "SUBNET_CONFLICT")

        ok_resp = client.wifi_connect("127.0.0.1", ssid="Studio5G", password="pw", ifname="wlan0", port=port)
        self.assertTrue(ok_resp.ok, ok_resp.message)
        self.assertEqual(ok_resp.data["state"]["ip_address"], "192.168.31.88")

    def test_lora_scan_recovers_multi_ap_and_forwards_rescan(self) -> None:
        probe = "\n".join([
            "import json",
            "from src.commands.lora_wifi_agent import LoraWifiAgent",
            "shells = []",
            "def fs(c, _t):",
            "    shells.append(c)",
            "    if 'GENERAL.TYPE' in c: return 0, 'wifi\\n', ''",
            "    if 'connection show' in c: return 0, '', ''",
            "    if '--rescan auto' in c: return 0, '*:Studio5G:AA\\\\:11:149:5745 MHz:80:WPA2\\n', ''",
            "    return 0, '*:Studio5G:AA\\\\:11:149:5745 MHz:80:WPA2\\n :Hall5G:AA\\\\:22:36:5180 MHz:70:WPA2\\n', ''",
            "res = LoraWifiAgent(shell_fn=fs).scan_networks(ifname='wlan0', rescan='auto')",
            "print(json.dumps({'ok': res['ok'], 'ssids': [n['ssid'] for n in res['networks']], 'rescan': any('device wifi rescan' in c for c in shells)}))",
        ])
        proc = subprocess.run([sys.executable, "-c", probe], cwd=LOWER_DIR, capture_output=True, text=True, check=True)
        agent_res = json.loads(proc.stdout.strip())
        self.assertTrue(agent_res["ok"])
        self.assertEqual(agent_res["ssids"], ["Studio5G", "Hall5G"])
        self.assertTrue(agent_res["rescan"])

        cmd_yes = build_scan_cmd("wlan0", rescan="yes")
        self.assertIn("device wifi rescan", cmd_yes)
        self.assertIn("CACHED=", cmd_yes)

        orig_mgr = ssh_wifi_ops.ssh_manager
        fake_mgr = _FakeSshMgr()
        ssh_wifi_ops._SCAN_IFACE_CACHE.clear()
        ssh_wifi_ops.ssh_manager = fake_mgr
        try:
            r1 = ssh_wifi_ops.ssh_scan_wifi("wlan0", rescan="yes")
            self.assertTrue(r1["ok"])
            self.assertEqual([n["ssid"] for n in r1["networks"]], ["Studio5G", "Lab_5G", "Guest24"])
            self.assertEqual([s for s, _c in fake_mgr.calls], [False, False, True])
        finally:
            ssh_wifi_ops.ssh_manager = orig_mgr
            ssh_wifi_ops._SCAN_IFACE_CACHE.clear()

        urls: list[str] = []
        orig_lora_http = g1_wifi_service.request_lora_http_json
        orig_pick = g1_wifi_service.G1WifiService._pick_active_transport
        try:
            g1_wifi_service.G1WifiService._pick_active_transport = lambda *_a, **_k: {"mode": "lora_serial", "port": "COM6"}
            g1_wifi_service.request_lora_http_json = lambda _m, path, **_k: (urls.append(path) or True, 200, {"ok": True, "networks": []}, "")
            svc = g1_wifi_service.G1WifiService()
            svc.scan_wifi(ifname="wlan0", rescan="yes", transport_mode="lora_serial")
            self.assertTrue(urls and "rescan=yes" in urls[0], f"urls={urls}")
        finally:
            g1_wifi_service.request_lora_http_json = orig_lora_http
            g1_wifi_service.G1WifiService._pick_active_transport = orig_pick


if __name__ == "__main__":
    unittest.main()
