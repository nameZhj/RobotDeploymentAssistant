# @file: ai_execution_plan/tests/conftest.py
# @brief: Shared pytest/offscreen config and isolated loopback LowerComputerHttpServer harness.

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import textwrap
from typing import Optional

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
UPPER_DIR = str(REPO_ROOT / "upper_computer")
LOWER_DIR = str(REPO_ROOT / "lower_computer")
TESTS_DIR = str(pathlib.Path(__file__).resolve().parent)
for _p in (UPPER_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src.protocol.http_keepalive_pool import get_http_keepalive_pool
from src.protocol.robot_http_client import RobotHttpClient

_HARNESS_SCRIPT = textwrap.dedent(
    """
    import json, pathlib, sys
    from src.api.http_server import LowerComputerHttpServer
    from src.api.routes import LowerComputerContext
    from src.commands.lora_wifi_agent import LoraWifiAgent
    from src.config.ros_env_config import RosEnvConfig

    cache_dir = pathlib.Path(sys.argv[1])
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "github_log_config.json").write_text(json.dumps({"enabled": False}), encoding="utf-8")
    rid_file = cache_dir / "lora_robot_id.txt"
    rid_file.write_text("T1\\n", encoding="utf-8")

    def fake_shell(cmd: str, _timeout: float):
        if "device wifi connect" in cmd or "connection up uuid" in cmd:
            if "BadSubnetAP" in cmd:
                out = "GENERAL.STATE:100 (connected)\\nGENERAL.CONNECTION:BadSubnetAP\\nIP4.ADDRESS[1]:192.168.123.88/24\\n"
                return 0, out, ""
            out = (
                "GENERAL.STATE:100 (connected)\\nGENERAL.CONNECTION:Studio5G\\n"
                "IP4.ADDRESS[1]:192.168.31.88/24\\nIP4.GATEWAY:192.168.31.1\\n"
                "WIFI.ACTIVE_FREQ:5180 MHz\\nWIFI.ACTIVE_SIGNAL:88\\n"
            )
            return 0, out, ""
        if "GENERAL.TYPE device show" in cmd:
            return 0, ("ethernet" if "eth0" in cmd else "wifi"), ""
        if "ip -4 -o addr show" in cmd:
            return 0, "2: eth0    inet 192.168.123.164/24 brd 192.168.123.255 scope global eth0", ""
        if "connection show uuid" in cmd and "802-11-wireless.ssid" in cmd:
            return 0, "", ""
        if "device wifi list" in cmd and "BSSID,CHAN,FREQ,SIGNAL,SECURITY" in cmd:
            rows = [
                "*:Studio5G:AA\\:BB\\:CC\\:DD\\:EE\\:01:36:5180 MHz:88:WPA2",
                " :Office24:AA\\:BB\\:CC\\:DD\\:EE\\:02:6:2437 MHz:72:WPA2",
                " :Guest5G:AA\\:BB\\:CC\\:DD\\:EE\\:03:149:5745 MHz:64:WPA2",
            ]
            return 0, "\\n".join(rows), ""
        if "device show" in cmd:
            out = (
                "GENERAL.STATE:100 (connected)\\nGENERAL.CONNECTION:Studio5G\\n"
                "IP4.ADDRESS[1]:192.168.31.88/24\\nIP4.GATEWAY:192.168.31.1\\n"
                "WIFI.ACTIVE_FREQ:5180 MHz\\nWIFI.ACTIVE_SIGNAL:88\\n"
            )
            return 0, out, ""
        return 0, "", ""

    cfg = RosEnvConfig(
        listen_host="127.0.0.1", listen_port=0, cache_dir=cache_dir, maps_dir=cache_dir / "maps",
        robot_id_file=rid_file, lora_yaml_file=cache_dir / "lora_recv_group.yaml", motion_udp_enabled=False,
    )
    ctx = LowerComputerContext(cfg=cfg)
    ctx.log_reporter.stop()
    ctx.lora_wifi = LoraWifiAgent(shell_fn=fake_shell)
    srv = LowerComputerHttpServer(ctx, host="127.0.0.1", port=0)
    print(f"READY:{srv.start(blocking=False)}", flush=True)
    for line in sys.stdin:
        if line.strip() == "STOP":
            break
    srv.stop()
    """
)


class LowerLoopbackHarness:
    """Manage a real LowerComputerHttpServer subprocess bound to 127.0.0.1:0."""

    def __init__(self) -> None:
        self._tmp: Optional[tempfile.TemporaryDirectory[str]] = None
        self._proc: Optional[subprocess.Popen[str]] = None
        self.port: int = 0
        self.client: RobotHttpClient = RobotHttpClient(timeout_s=5.0)

    def start(self) -> LowerLoopbackHarness:
        self._tmp = tempfile.TemporaryDirectory(prefix="rda_contract_", ignore_cleanup_errors=True)
        env = dict(os.environ)
        env["PYTHONPATH"] = LOWER_DIR
        env["PYTHONUNBUFFERED"] = "1"
        self._proc = subprocess.Popen(
            [sys.executable, "-c", _HARNESS_SCRIPT, self._tmp.name],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        assert self._proc.stdout is not None
        ready = self._proc.stdout.readline().strip()
        if not ready.startswith("READY:"):
            err = self._proc.stderr.read() if self._proc.stderr else ""
            self._proc.kill()
            raise RuntimeError(f"Lower harness failed to start: {ready!r} / {err}")
        self.port = int(ready.split(":", 1)[1])
        return self

    def stop(self) -> None:
        get_http_keepalive_pool().close_all()
        if self._proc is not None and self._proc.poll() is None:
            try:
                assert self._proc.stdin is not None
                self._proc.stdin.write("STOP\n")
                self._proc.stdin.flush()
                self._proc.wait(timeout=3.0)
            except Exception:
                self._proc.kill()
        if self._tmp is not None:
            self._tmp.cleanup()
