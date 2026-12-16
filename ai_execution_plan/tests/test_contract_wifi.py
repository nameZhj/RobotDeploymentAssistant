# @file: ai_execution_plan/tests/test_contract_wifi.py
# @brief: Upper <-> Lower live loopback HTTP contract tests for Wi-Fi status, compact LoRa scan, and 4-layer guards.

from __future__ import annotations

import pathlib
import sys
import unittest

TESTS_DIR = str(pathlib.Path(__file__).resolve().parent)
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

from conftest import LowerLoopbackHarness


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


if __name__ == "__main__":
    unittest.main()
