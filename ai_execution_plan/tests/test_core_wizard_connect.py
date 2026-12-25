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

from backend import deployment_core as dc_mod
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
        self.assertEqual(res["channel_label"], "LingBridge")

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
        self.assertIn("未检测到可用 LingBridge 串口", res["msg"])


class _StubDockerSsh:
    def __init__(self) -> None:
        self.stream_cmds: list[str] = []

    def is_connected(self) -> bool:
        return True

    def execute_command(self, cmd: str, sudo: bool = False, timeout: float = 30.0):
        if "ls -lh" in cmd:
            return 0, "-rw-r--r-- 1 ubuntu ubuntu 3.2G vsis_g1_flat.tar\n", ""
        if "docker images" in cmd:
            return 0, "vsis_dancer_cpu:2.7r\t3.2GB\tJust now\n", ""
        return 0, "", ""

    def execute_command_stream(self, cmd: str, callback, sudo: bool = False, timeout: float = 600.0) -> int:
        self.stream_cmds.append(cmd)
        callback("Loaded image: vsis_dancer_cpu:2.7r\n", False)
        return 0


class TestDockerDeployCommands(unittest.TestCase):
    def test_docker_import_and_run_commands_match_new_spec(self) -> None:
        imp_cmd = dc_mod.build_docker_import_cmd()
        self.assertTrue(imp_cmd.startswith("docker import "))
        self.assertTrue(imp_cmd.endswith("- vsis_dancer_cpu:2.7r"))
        self.assertEqual(len(dc_mod.DOCKER_IMPORT_CHANGES), 17)
        for ch in dc_mod.DOCKER_IMPORT_CHANGES:
            self.assertIn(ch, imp_cmd)
        self.assertIn('ENTRYPOINT ["/docker_config/entrypoint.sh"]', imp_cmd)
        self.assertIn('CMD ["/usr/sbin/sshd","-D"]', imp_cmd)
        self.assertIn("ENV SSH_PORT=300", imp_cmd)
        self.assertIn("ENV DBUS_SYSTEM_BUS_ADDRESS=unix:path=/host/run/dbus/system_bus_socket", imp_cmd)

        run_cmd = dc_mod.build_docker_run_cmd()
        for token in (
            "--restart=on-failure", "--name vsis_g1", "--network=host", "--shm-size=8192m",
            "--privileged", "--cap-add=SYS_PTRACE", "--cap-add=NET_ADMIN", "--device /dev/:/dev/",
            "-v /tmp/.X11-unix:/tmp/.X11-unix:rw", "-v /tmp:/tmp/", "-v /run/udev/:/run/udev/",
            "-v /etc/localtime:/etc/localtime:ro", "-v /etc/timezone:/etc/timezone:ro", "vsis_dancer_cpu:2.7r",
        ):
            self.assertIn(token, run_cmd)
        self.assertNotIn("--restart=unless-stopped", run_cmd)
        self.assertNotIn("-v /dev:/dev", run_cmd)

    def test_load_docker_image_uses_docker_import_for_flat_tar(self) -> None:
        orig_mgr = dc_mod.ssh_manager
        stub = _StubDockerSsh()
        dc_mod.ssh_manager = stub
        logs: list[str] = []
        try:
            core = dc_mod.DeploymentCore()
            ok, msg = core.load_docker_image("/home/ubuntu/vsis_g1_flat.tar", lambda ln, _e=False: logs.append(ln))
            self.assertTrue(ok, msg)
            self.assertEqual(core.last_loaded_image, "vsis_dancer_cpu:2.7r")
            self.assertEqual(len(stub.stream_cmds), 1)
            self.assertIn('cat "$SRC" | docker import', stub.stream_cmds[0])
            self.assertIn("- vsis_dancer_cpu:2.7r", stub.stream_cmds[0])
        finally:
            dc_mod.ssh_manager = orig_mgr


if __name__ == "__main__":
    unittest.main()
