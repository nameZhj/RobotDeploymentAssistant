# @file: ai_execution_plan/tests/test_core_wizard_connect.py
# @brief: Deterministic priority tests for single-button connect_wizard_auto_op (Wired > LoRa Serial > Wi-Fi).

from __future__ import annotations

import pathlib
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from src.services.wizard_auto_connect import connect_wizard_auto_op


def _ok_conn(**kw):
    return {"success": True, "connected": True, "ssh_connected": True, "host": kw["host"], "port": kw["port"], "transport_mode": kw["transport_mode"]}


class TestWizardAutoConnectPriority(unittest.TestCase):
    def test_wired_ethernet_takes_priority_without_touching_lora(self) -> None:
        calls = []
        res = connect_wizard_auto_op(
            probe_ssh_fn=lambda ip, _p, **_k: ip == "192.168.123.164",
            probe_ports_fn=lambda: calls.append("lora_probed") or [{"port": "COM6"}],
            connect_ssh_fn=lambda **kw: _ok_conn(**kw),
        )
        self.assertTrue(res["connected"])
        self.assertEqual(res["channel_label"], "有线 SSH")
        self.assertEqual(res["host"], "192.168.123.164")
        self.assertNotIn("lora_probed", calls)

    def test_wired_auto_heals_pc_nic_when_cable_up_on_wrong_subnet(self) -> None:
        state = {"healed": False}
        def _heal():
            state["healed"] = True
            return {"healed": True}
        res = connect_wizard_auto_op(
            probe_ssh_fn=lambda ip, _p, **_k: state["healed"] and ip == "192.168.123.164",
            inspect_eth_fn=lambda: {"nic_ready": False, "suggested_nic": "以太网"},
            heal_nic_fn=_heal,
            connect_ssh_fn=lambda **kw: _ok_conn(**kw),
            sleep_fn=lambda _s: None,
        )
        self.assertTrue(res["connected"])
        self.assertEqual(res["channel_label"], "有线 SSH")

    def test_falls_back_to_lora_serial_when_wired_unreachable(self) -> None:
        res = connect_wizard_auto_op(
            probe_ssh_fn=lambda *_a, **_k: False,
            inspect_eth_fn=lambda: {"nic_ready": False, "suggested_nic": ""},
            probe_ports_fn=lambda: [{"port": "COM6", "is_ch340": True}],
            connect_ssh_fn=lambda **kw: _ok_conn(**kw),
        )
        self.assertTrue(res["connected"])
        self.assertEqual(res["transport_mode"], "lora_serial")
        self.assertEqual(res["channel_label"], "LoRa 串口 SSH")

    def test_falls_back_to_wifi_when_wired_and_serial_unavailable(self) -> None:
        res = connect_wizard_auto_op(
            fallback_wifi_host="192.168.31.62",
            probe_ssh_fn=lambda ip, _p, **_k: ip == "192.168.31.62",
            inspect_eth_fn=lambda: {"nic_ready": True},
            probe_ports_fn=lambda: [],
            connect_ssh_fn=lambda **kw: _ok_conn(**kw),
        )
        self.assertTrue(res["connected"])
        self.assertEqual(res["host"], "192.168.31.62")
        self.assertEqual(res["channel_label"], "无线 Wi-Fi SSH")

    def test_explicit_wifi_host_connects_directly_without_nic_heal(self) -> None:
        heals = []
        res = connect_wizard_auto_op(
            host="192.168.31.88",
            probe_ssh_fn=lambda ip, _p, **_k: ip == "192.168.31.88",
            heal_nic_fn=lambda: heals.append(1) or {"healed": True},
            connect_ssh_fn=lambda **kw: _ok_conn(**kw),
        )
        self.assertTrue(res["connected"])
        self.assertEqual(res["host"], "192.168.31.88")
        self.assertEqual(heals, [])

    def test_all_channels_unavailable_returns_actionable_error(self) -> None:
        res = connect_wizard_auto_op(
            probe_ssh_fn=lambda *_a, **_k: False,
            inspect_eth_fn=lambda: {"nic_ready": False, "suggested_nic": ""},
            probe_ports_fn=lambda: [],
        )
        self.assertFalse(res["connected"])
        self.assertIn("未检测到可用 LoRa 串口", res["msg"])


if __name__ == "__main__":
    unittest.main()
