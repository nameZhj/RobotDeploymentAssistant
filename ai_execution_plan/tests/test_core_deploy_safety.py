# @file: ai_execution_plan/tests/test_core_deploy_safety.py
# @brief: Deterministic tests preventing container mimic_deploy overwrite and enforcing real g1_ctrl_vsis liveness.

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
LOWER_DIR = str(REPO_ROOT / "lower_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from backend import deployment_core as dc_mod
from backend.drivers import ch341_manager, commands as cmd_mod


class _StubSsh:
    def __init__(self, ps_out: str = "", sec_log: str = "", lora_log: str = "", has_license: bool = False) -> None:
        self.ps_out, self.sec_log, self.lora_log, self.has_license = ps_out, sec_log, lora_log, has_license
        self.cmds: list[str] = []
        self.writes: list[tuple[str, str]] = []
        self.host, self.port, self.username, self.password = "127.0.0.1", 22, "unitree", "123"
        self.is_high_speed = True
        self.client = None

    def is_connected(self) -> bool: return True

    def execute_command(self, cmd: str, **_k):
        self.cmds.append(cmd)
        if "test -s /home/ubuntu/vsis_mimic_deploy/license.json" in cmd: return (0 if self.has_license else 1), "", ""
        if "docker ps --filter name=^vsis_g1$" in cmd: return 0, "vsis_g1 Up", ""
        if "docker inspect -f '{{.State.Running}}'" in cmd: return 0, "true", ""
        if "ps -eo pid=,stat=,args=" in cmd: return 0, self.ps_out, ""
        if "cat /home/ubuntu/vsis_mimic_deploy/log/sec_run.log" in cmd: return 0, self.sec_log, ""
        if "cat /home/ubuntu/vsis_mimic_deploy/log/lora_recv.log" in cmd: return 0, self.lora_log, ""
        return 0, "", ""

    def execute_command_stream(self, cmd: str, cb=None, **_k) -> int:
        self.cmds.append(cmd)
        if cb: cb("ok\n", False)
        return 0

    def write_remote_text_file(self, content: str, path: str, **_k):
        self.writes.append((path, content))
        return True, "ok"


class TestDeploySafetyAndLiveness(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_mgr = dc_mod.ssh_manager
        self._orig_check = dc_mod.DeploymentCore.check_and_fix_robot_environment
        self._orig_lower = dc_mod.DeploymentCore.deploy_lower_runtime
        self._orig_udev = ch341_manager.setup_udev_and_permissions

    def tearDown(self) -> None:
        dc_mod.ssh_manager = self._orig_mgr
        dc_mod.DeploymentCore.check_and_fix_robot_environment = self._orig_check
        dc_mod.DeploymentCore.deploy_lower_runtime = self._orig_lower
        ch341_manager.setup_udev_and_permissions = self._orig_udev

    def test_start_container_syncs_config_only_never_full_dir(self) -> None:
        stub = _StubSsh(has_license=False)
        dc_mod.ssh_manager = stub
        dc_mod.DeploymentCore.check_and_fix_robot_environment = lambda _self, _cb=None: {"success": True}
        dc_mod.DeploymentCore.deploy_lower_runtime = lambda _self, _cb=None: (True, "ok")
        orig_start = dc_mod.DeploymentCore.start_robot_processes
        orig_sleep = dc_mod.time.sleep
        start_calls: list[str] = []
        dc_mod.DeploymentCore.start_robot_processes = lambda _self, _cb=None: (start_calls.append("start") or (True, "ok"))
        dc_mod.time.sleep = lambda _s: None
        try:
            ok, msg = dc_mod.DeploymentCore().start_container("vsis_dancer_cpu:2.7r", lambda *_a: None)
        finally:
            dc_mod.time.sleep = orig_sleep
            dc_mod.DeploymentCore.start_robot_processes = orig_start
        self.assertTrue(ok, msg)
        self.assertEqual(start_calls, [])
        joined = "\n".join(stub.cmds)
        self.assertNotIn("docker cp /home/ubuntu/vsis_mimic_deploy/.", joined)
        self.assertIn("/tmp/.vsis_redeploy_cfg", joined)
        self.assertLess(joined.index("mkdir -p /tmp/.vsis_redeploy_cfg"), joined.index("docker rm -f vsis_g1"))
        self.assertIn("rm -rf /tmp/.vsis_redeploy_cfg", joined)
        self.assertIn("docker cp /etc/machine-id", joined)
        self.assertIn("lora_robot_id.txt", joined)
        self.assertIn("license.json", joined)

    def test_start_container_auto_starts_ctrl_when_license_preserved(self) -> None:
        stub = _StubSsh(has_license=True)
        dc_mod.ssh_manager = stub
        dc_mod.DeploymentCore.check_and_fix_robot_environment = lambda _self, _cb=None: {"success": True}
        dc_mod.DeploymentCore.deploy_lower_runtime = lambda _self, _cb=None: (True, "ok")
        orig_start, orig_sleep = dc_mod.DeploymentCore.start_robot_processes, dc_mod.time.sleep
        dc_mod.time.sleep = lambda _s: None
        try:
            dc_mod.DeploymentCore.start_robot_processes = lambda _self, _cb=None: (False, "Unsupported VSIS version: 2")
            ok_fail, msg_fail = dc_mod.DeploymentCore().start_container("vsis_dancer_cpu:2.7r", lambda *_a: None)
            self.assertFalse(ok_fail)
            self.assertIn("Unsupported VSIS version: 2", msg_fail)
            dc_mod.DeploymentCore.start_robot_processes = lambda _self, _cb=None: (True, "ok")
            ok_pass, _ = dc_mod.DeploymentCore().start_container("vsis_dancer_cpu:2.7r", lambda *_a: None)
            self.assertTrue(ok_pass)
        finally:
            dc_mod.time.sleep, dc_mod.DeploymentCore.start_robot_processes = orig_sleep, orig_start

    def test_ch341_helpers_never_overwrite_run_bg_or_full_dir(self) -> None:
        self.assertNotIn("docker cp /home/ubuntu/vsis_mimic_deploy/.", cmd_mod.RUN_BG_SYNC_AND_CHMOD_CMD)
        stub = _StubSsh()
        mgr = type(ch341_manager)()
        self.assertTrue(mgr.disable_usb_reset(stub))
        self.assertTrue(mgr.patch_and_recompile_lora_serial(stub))
        self.assertTrue(mgr.deploy_run_bg_script(stub))
        self.assertEqual(stub.writes, [])
        self.assertFalse(any("docker cp /home/ubuntu/vsis_mimic_deploy/." in c for c in stub.cmds))

    def test_has_live_process_filters_zombies_and_wrappers(self) -> None:
        ps = "\n".join([
            "101 Z [g1_ctrl_vsis] <defunct>",
            "102 S grep g1_ctrl_vsis",
            "103 S bash -c pkill -f g1_ctrl_vsis",
            "104 Sl ./g1_ctrl_vsis --run",
        ])
        self.assertTrue(dc_mod._has_live_process(ps, "g1_ctrl_vsis"))
        only_dead = "\n".join(ps.splitlines()[:3])
        self.assertFalse(dc_mod._has_live_process(only_dead, "g1_ctrl_vsis"))

    def test_start_robot_processes_fails_on_vsis_v2_exit_even_if_lora_alive(self) -> None:
        stub = _StubSsh(
            ps_out="201 S ./lora_recv_group eth0 /dev/ttyCH341USB0 A 0\n202 Z [g1_ctrl_vsis] <defunct>",
            sec_log="[FAILED] read header: RL_Mimic_CMU_05_05.vsis, reason: Unsupported VSIS version: 2\nVSIS 加载失败: Unsupported VSIS version: 2",
        )
        dc_mod.ssh_manager = stub
        ch341_manager.setup_udev_and_permissions = lambda *_a: True
        ok, msg = dc_mod.DeploymentCore().start_robot_processes(
            lambda *_a: None, max_wait_seconds=0.1, poll_interval=0.01, min_stable_seconds=0.05,
        )
        self.assertFalse(ok)
        self.assertIn("Unsupported VSIS version: 2", msg)

    def test_lower_verify_ctrl_startup_detects_crash_and_alive(self) -> None:
        code = "\n".join([
            "from pathlib import Path",
            "from src.commands.autostart_helper import verify_ctrl_startup",
            "def crash_sh(cmd, _t):",
            "    if 'ps -eo' in cmd: return 0, '10 Z [g1_ctrl_vsis] <defunct>', ''",
            "    return 0, 'Unsupported VSIS version: 2', ''",
            "ok1, msg1 = verify_ctrl_startup(crash_sh, Path('/tmp/x'), wait_s=0.05, poll_interval=0.01)",
            "assert (not ok1) and 'Unsupported VSIS version: 2' in msg1, (ok1, msg1)",
            "def alive_sh(cmd, _t):",
            "    if 'ps -eo' in cmd: return 0, '11 Sl /home/ubuntu/vsis_mimic_deploy/g1_ctrl_vsis', ''",
            "    return 0, '[LICENSE] signature verify success', ''",
            "ok2, msg2 = verify_ctrl_startup(alive_sh, Path('/tmp/x'), wait_s=0.05, poll_interval=0.01)",
            "assert ok2, (ok2, msg2)",
            "print('LOWER_LIVENESS_OK')",
        ])
        proc = subprocess.run([sys.executable, "-c", code], cwd=LOWER_DIR, capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("LOWER_LIVENESS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
