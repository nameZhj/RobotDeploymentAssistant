# @file: ai_execution_plan/tests/test_core_image_pipeline.py
# @brief: Deterministic tests for high-speed SSH target guard and existing container/image fallback.

from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from src.services import base_image_pipeline as bip_mod


class _StubSsh:
    def __init__(self, connected: bool = True, high_speed: bool = True, host: str = "192.168.31.34") -> None:
        self._connected, self.is_high_speed, self.host = connected, high_speed, host
        self.port, self.username, self.password = 22, "unitree", "123"
        self.connect_calls: list[str] = []
        self.exec_cmds: list[str] = []

    def is_connected(self) -> bool: return self._connected
    def set_credentials(self, host: str = "", **_k) -> None: self.host = host
    def connect(self, timeout: float = 8.0):
        self.connect_calls.append(self.host); return False, "should not connect"
    def execute_command(self, cmd: str, **_k):
        self.exec_cmds.append(cmd)
        if "test -f" in cmd: return 1, "", ""
        return (0, "vsis_g1", "") if "docker start vsis_g1" in cmd else (0, "", "")


class _StubCore:
    def __init__(self, status=None, images=None, events=None) -> None:
        self._status, self._images = status, images or {}
        self.events = events if events is not None else []

    def check_container_and_autostart_status(self): return self._status
    def list_docker_images(self): return self._images
    def deploy_lower_runtime(self, cb):
        self.events.append("deploy"); cb("初始化主控程序\n", False); return True, "ok"
    def ensure_autostart_and_services(self):
        self.events.append("autostart"); return {"success": True}
    def load_docker_image(self, *_a, **_k):
        self.events.append("load"); return False, "should skip"
    def start_container(self, img, _cb):
        self.events.append(f"start:{img}"); return True, "ok"


class TestBaseImagePipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._orig = (bip_mod.ssh_manager, bip_mod.deployment_core, bip_mod.run_streaming_task)
        self.logs: list[tuple[str, bool]] = []
        self.ok_ref: list[bool] = []
        bip_mod.run_streaming_task = lambda _n, fn, _e: ("t1", self.ok_ref.append(fn(lambda m, e=False: self.logs.append((m, e)))) or self.ok_ref[-1])

    def tearDown(self) -> None:
        bip_mod.ssh_manager, bip_mod.deployment_core, bip_mod.run_streaming_task = self._orig

    def _run_skip_upload(self) -> None:
        bip_mod.run_base_image_pipeline_stream_op(
            None, remote_tar_path="/home/ubuntu/vsis_g1_flat.tar",
            skip_upload=True, auto_start_container=True, reuse_existing_ssh=True,
        )

    def test_disconnected_does_not_fallback_to_default_ip(self) -> None:
        stub = _StubSsh(connected=False, high_speed=False, host="192.168.123.164")
        bip_mod.ssh_manager = stub
        ok, msg = bip_mod.ensure_high_speed_ssh_target(robot_ip="", reuse_existing=True)
        self.assertFalse(ok)
        self.assertEqual(stub.connect_calls, [])
        self.assertIn("1 连接与配网", msg)

    def test_find_existing_image_scans_all_images_union(self) -> None:
        bip_mod.deployment_core = _StubCore(images={
            "available_images": [{"repository": "ubuntu", "tag": "22.04"}],
            "all_images": [{"repository": "ubuntu", "tag": "22.04"}, {"repository": "vsis_dancer_cpu", "tag": "2.7r"}],
        })
        self.assertEqual(bip_mod._find_existing_onboard_image(), "vsis_dancer_cpu:2.7r")

    def test_find_existing_image_uses_running_vsis_g1_image(self) -> None:
        bip_mod.deployment_core = _StubCore(images={
            "running_containers": [{"name": "vsis_g1", "image": "rl_cu118:v2"}],
            "available_images": [{"repository": "ubuntu", "tag": "22.04"}],
            "all_images": [{"repository": "rl_cu118", "tag": "v2"}],
        })
        self.assertEqual(bip_mod._find_existing_onboard_image(), "rl_cu118:v2")

    def test_missing_tar_with_running_container_inits_lower_only(self) -> None:
        stub, events = _StubSsh(), []
        bip_mod.ssh_manager = stub
        bip_mod.deployment_core = _StubCore(
            status={"running": True, "is_container_running": True, "container_exists": True, "autostart_configured": True, "lower_autostart_configured": True},
            events=events,
        )
        self._run_skip_upload()
        self.assertEqual(self.ok_ref, [True])
        self.assertEqual(events, ["deploy"])
        self.assertTrue(any("初始化主控程序" in m for m, _ in self.logs))
        self.assertFalse(any("docker start vsis_g1" in c for c in stub.exec_cmds))

    def test_missing_tar_with_stopped_container_starts_and_inits(self) -> None:
        stub, events = _StubSsh(), []
        bip_mod.ssh_manager = stub
        bip_mod.deployment_core = _StubCore(
            status={"running": False, "is_container_running": False, "container_exists": True, "autostart_configured": False, "lower_autostart_configured": False},
            events=events,
        )
        self._run_skip_upload()
        self.assertEqual(self.ok_ref, [True])
        self.assertEqual(events, ["deploy", "autostart"])
        self.assertTrue(any("docker start vsis_g1" in c for c in stub.exec_cmds))

    def test_missing_tar_rebuilds_running_container_when_onboard_image_exists(self) -> None:
        stub, events = _StubSsh(), []
        bip_mod.ssh_manager = stub
        bip_mod.deployment_core = _StubCore(
            status={"running": True, "is_container_running": True, "container_exists": True, "autostart_configured": True, "lower_autostart_configured": True},
            images={"available_images": [], "all_images": [{"repository": "vsis_dancer_cpu", "tag": "2.7r"}]},
            events=events,
        )
        self._run_skip_upload()
        self.assertEqual(self.ok_ref, [True])
        self.assertEqual(events, ["start:vsis_dancer_cpu:2.7r"])

    def test_missing_tar_without_container_uses_all_images_fallback(self) -> None:
        stub, events = _StubSsh(), []
        bip_mod.ssh_manager = stub
        bip_mod.deployment_core = _StubCore(
            status={"running": False, "is_container_running": False, "container_exists": False},
            images={
                "available_images": [{"repository": "ubuntu", "tag": "22.04"}],
                "all_images": [{"repository": "ubuntu", "tag": "22.04"}, {"repository": "vsis_dancer_cpu", "tag": "2.7r"}],
            },
            events=events,
        )
        self._run_skip_upload()
        self.assertEqual(self.ok_ref, [True])
        self.assertEqual(events, ["start:vsis_dancer_cpu:2.7r"])

    def test_lingbridge_branding_has_no_lora_in_user_messages(self) -> None:
        from src.services import home_deploy_ops as hdo_mod, ops_target_session as ots_mod
        from src.ui.home.ops_wifi_ap_list import format_transport_badge
        msgs = [
            format_transport_badge("lora_serial", {"port": "COM6"})[0],
            ots_mod.format_target_badge({"online": True, "transport": "lora_serial", "lora_port": "COM6"})[1],
            bip_mod._LORA_BLOCK_MSG,
            hdo_mod._NO_TARGET_MSG,
        ]
        for msg in msgs:
            self.assertIn("LingBridge", msg)
            self.assertNotIn("lora", msg.lower())


if __name__ == "__main__":
    unittest.main()
