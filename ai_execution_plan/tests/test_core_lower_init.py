# @file: ai_execution_plan/tests/test_core_lower_init.py
# @brief: Deterministic tests for bundled lower_computer resolution, legacy cleanup, silent init, and error logging.

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
if UPPER_DIR not in sys.path:
    sys.path.insert(0, UPPER_DIR)

from backend import deployment_core as dc_mod
from src.services import base_image_pipeline as bip_mod, home_deploy_ops as hdo_mod


def _load_deploy_mod():
    spec = importlib.util.spec_from_file_location("_test_deploy_mod", str(REPO_ROOT / "scripts" / "deploy_lower_computer.py"))
    mod = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _StubSshMgr:
    def __init__(self) -> None:
        self.client = object()
        self.host, self.port, self.username, self.password = "192.168.123.164", 22, "unitree", "123"
        self.is_high_speed = True

    def is_connected(self) -> bool:
        return True


def _write_fake_deploy_script(root: Path, mode: str) -> tuple[Path, Path]:
    script_dir = root / "scripts"
    lower_dir = root / "lower_computer"
    script_dir.mkdir(parents=True, exist_ok=True)
    lower_dir.mkdir(parents=True, exist_ok=True)
    (lower_dir / "main.py").write_text("# stub\n", encoding="utf-8")
    body = {
        "ok": (
            "def deploy_over_ssh_client(ssh, pw, args=None, log_fn=None, lower_root=None, clean_legacy=False):\n"
            "    assert clean_legacy is True and lower_root is not None\n"
            "    log_fn('[0/6] verbose internal line')\n"
            "    log_fn('[4/6] lower_computer synced')\n"
            "    return 0\n"
        ),
        "fail": (
            "def deploy_over_ssh_client(ssh, pw, args=None, log_fn=None, lower_root=None, clean_legacy=False):\n"
            "    log_fn('[ERROR] REAL_ERR_DETAIL: port 8090 bind failed')\n"
            "    return 7\n"
        ),
        "exc": (
            "def deploy_over_ssh_client(ssh, pw, args=None, log_fn=None, lower_root=None, clean_legacy=False):\n"
            "    log_fn('[INFO] before boom')\n"
            "    raise RuntimeError('BOOM_INIT')\n"
        ),
    }[mode]
    script_path = script_dir / "deploy_lower_computer.py"
    script_path.write_text(body, encoding="utf-8")
    return script_path, lower_dir


class TestLowerAutoInit(unittest.TestCase):
    def test_resolve_bundle_workspace_and_meipass(self) -> None:
        script, lower_dir, _ = dc_mod.resolve_lower_deploy_bundle(module_file=str(REPO_ROOT / "upper_computer" / "backend" / "deployment_core.py"))
        self.assertEqual(script, REPO_ROOT / "scripts" / "deploy_lower_computer.py")
        self.assertEqual(lower_dir, REPO_ROOT / "lower_computer")

        with tempfile.TemporaryDirectory() as tmp:
            troot = Path(tmp)
            exp_script, exp_lower = _write_fake_deploy_script(troot, "ok")
            got_s, got_l, _ = dc_mod.resolve_lower_deploy_bundle(frozen_meipass=str(troot))
            self.assertEqual(got_s, exp_script)
            self.assertEqual(got_l, exp_lower)

    def test_deploy_lower_runtime_silent_ok_and_real_error_logs(self) -> None:
        orig_mgr = dc_mod.ssh_manager
        orig_res = dc_mod.resolve_lower_deploy_bundle
        dc_mod.ssh_manager = _StubSshMgr()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                s_ok, l_ok = _write_fake_deploy_script(Path(tmp) / "ok", "ok")
                dc_mod.resolve_lower_deploy_bundle = lambda **_k: (s_ok, l_ok, [str(s_ok)])
                emitted: list[tuple[str, bool]] = []
                ok, msg = dc_mod.DeploymentCore().deploy_lower_runtime(lambda ln, err=False: emitted.append((ln, err)))
                self.assertTrue(ok, msg)
                self.assertEqual(emitted, [("初始化主控程序\n", False)])

                s_fail, l_fail = _write_fake_deploy_script(Path(tmp) / "fail", "fail")
                dc_mod.resolve_lower_deploy_bundle = lambda **_k: (s_fail, l_fail, [str(s_fail)])
                emitted.clear()
                ok, msg = dc_mod.DeploymentCore().deploy_lower_runtime(lambda ln, err=False: emitted.append((ln, err)))
                self.assertFalse(ok)
                self.assertEqual(emitted[0], ("初始化主控程序\n", False))
                self.assertTrue(any(is_err and "REAL_ERR_DETAIL" in txt for txt, is_err in emitted))

                s_exc, l_exc = _write_fake_deploy_script(Path(tmp) / "exc", "exc")
                dc_mod.resolve_lower_deploy_bundle = lambda **_k: (s_exc, l_exc, [str(s_exc)])
                emitted.clear()
                ok, msg = dc_mod.DeploymentCore().deploy_lower_runtime(lambda ln, err=False: emitted.append((ln, err)))
                self.assertFalse(ok)
                self.assertTrue(any(is_err and "BOOM_INIT" in txt for txt, is_err in emitted))
        finally:
            dc_mod.ssh_manager = orig_mgr
            dc_mod.resolve_lower_deploy_bundle = orig_res

    def test_cleanup_legacy_preserves_forbidden_paths(self) -> None:
        mod = _load_deploy_mod()
        self.assertFalse(mod._is_safe_cleanup_dir("/home/ubuntu/vsis_mimic_deploy"))
        self.assertFalse(mod._is_safe_cleanup_dir("/opt/vsis_nav/sub"))
        self.assertFalse(mod._is_safe_cleanup_dir("/opt"))
        self.assertTrue(mod._is_safe_cleanup_dir("/opt/vsis_lower_computer"))

        host_cmds: list[str] = []
        cont_cmds: list[str] = []
        orig_ssh, orig_doc = mod._ssh_exec, mod._docker_ssh_exec
        try:
            mod._ssh_exec = lambda _s, cmd, **_k: (host_cmds.append(cmd) or 0, "HOST_RM:/opt/lower_computer\n", "")
            mod._docker_ssh_exec = lambda _s, cmd, **_k: (cont_cmds.append(cmd) or 0, "CONT_RM:/opt/vsis_lower_computer\n", "")
            args = argparse.Namespace(container="vsis_g1", install_dir="/opt/vsis_lower_computer", bridge_dir="/opt/vsis_lower_host_bridge")
            logs: list[str] = []
            mod._cleanup_legacy_lower_computer(object(), args, "123", logs.append)
        finally:
            mod._ssh_exec, mod._docker_ssh_exec = orig_ssh, orig_doc

        joined = "\n".join(host_cmds + cont_cmds)
        self.assertIn("vsis-lower-computer.service", joined)
        self.assertIn("/opt/vsis_lower_computer", joined)
        self.assertIn("rm -rf", joined)
        self.assertNotIn("/home/ubuntu/vsis_mimic_deploy", joined)
        self.assertNotIn("/opt/vsis_nav", joined)

    def test_packaging_configs_bundle_lower_computer(self) -> None:
        required = (
            "lower_computer/src", "lower_computer/main.py", "lower_computer/host_wifi_bridge.py",
            "lower_computer/start_in_container.sh", "lower_computer/ensure_container_autostart.sh",
            "scripts/deploy_lower_computer.py", "scripts/robot_auto_deploy.sh",
        )
        for rel in ("upper_computer/build.ps1", "upper_computer/build.bat", "upper_computer/ChoreoNexus.spec"):
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            for item in required:
                self.assertIn(item, text, f"{rel} missing {item}")

    def test_resolve_target_ip_and_existing_image_skip_missing_tar(self) -> None:
        orig_hdo_ssh = hdo_mod.ssh_manager
        stub = _StubSshMgr()
        stub.host = "192.168.31.34"
        hdo_mod.ssh_manager = stub
        try:
            self.assertEqual(hdo_mod._resolve_target_ip("", strict_target=True, allow_ssh=True), "192.168.31.34")
            self.assertEqual(hdo_mod._resolve_target_ip("", strict_target=True, allow_ssh=False), "")
            stub.is_high_speed = False
            self.assertEqual(hdo_mod._resolve_target_ip("", strict_target=True, allow_ssh=True), "")
        finally:
            hdo_mod.ssh_manager = orig_hdo_ssh

        stub.is_high_speed = True
        stub.execute_command = lambda cmd, **_k: (1, "", "") if "test -f" in cmd else (0, "", "")
        orig_bip_ssh, orig_dc, orig_run = bip_mod.ssh_manager, bip_mod.deployment_core, bip_mod.run_streaming_task
        events: list[str] = []

        class _StubCore:
            def list_docker_images(self):
                return {"available_images": ["vsis_dancer_cpu:2.7r"], "all_images": ["vsis_dancer_cpu:2.7r"]}

            def load_docker_image(self, *_a, **_k):
                events.append("load"); return False, "should skip"

            def start_container(self, img, _cb):
                events.append(f"start:{img}"); return True, "ok"

        bip_mod.ssh_manager, bip_mod.deployment_core = stub, _StubCore()
        bip_mod.run_streaming_task = lambda _n, fn, _e: ("t1", fn(lambda _m, _err=False: None))
        try:
            bip_mod.run_base_image_pipeline_stream_op(None, remote_tar_path="/home/ubuntu/vsis_g1_flat.tar", skip_upload=True, auto_start_container=True, reuse_existing_ssh=True)
            self.assertEqual(events, ["start:vsis_dancer_cpu:2.7r"])
        finally:
            bip_mod.ssh_manager, bip_mod.deployment_core, bip_mod.run_streaming_task = orig_bip_ssh, orig_dc, orig_run


if __name__ == "__main__":
    unittest.main()
