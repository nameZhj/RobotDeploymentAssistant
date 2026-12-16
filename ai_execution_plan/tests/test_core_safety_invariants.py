# @file: ai_execution_plan/tests/test_core_safety_invariants.py
# @brief: L3 safety invariants: mapping cancel/save navctl-stop & arbiter RELEASE, .pcd whitelist, teleop STOP, Py3.8 & AST anti-mock gates.

from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys
import textwrap
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
LOWER_DIR = str(REPO_ROOT / "lower_computer")
PLAN_DIR = str(REPO_ROOT / "ai_execution_plan")
if PLAN_DIR not in sys.path:
    sys.path.insert(0, PLAN_DIR)

from verify_deep_closure import _find_forbidden_mocks, _find_py38_runtime_hazards

_LOWER_INVARIANTS_SCRIPT = textwrap.dedent(
    """
    import json, pathlib, tempfile
    from src.api.routes import LowerComputerContext, dispatch_http_request
    from src.commands.control_arbiter import ControlAuthority
    from src.commands.teleop_order_guard import TeleopOrderGuard
    from src.config.ros_env_config import RosEnvConfig
    from src.ros_bridge.navctl_runner import NavctlResult

    MIN_PCD = (
        "# .PCD v0.7\\nVERSION 0.7\\nFIELDS x y z\\nSIZE 4 4 4\\nTYPE F F F\\n"
        "COUNT 1 1 1\\nWIDTH 1\\nHEIGHT 1\\nVIEWPOINT 0 0 0 1 0 0 0\\nPOINTS 1\\nDATA ascii\\n0 0 0\\n"
    )

    class FakeNavctl:
        def __init__(self, maps_dir):
            self.maps_dir = maps_dir
            self.calls = []
            self.active_mode = "mapping"
            self.is_busy = False
        def is_available(self): return True
        def execute(self, action, timeout_s=30.0):
            self.calls.append(action)
            if action == "finish-mapping":
                (self.maps_dir / "scans.pcd").write_text(MIN_PCD, encoding="utf-8")
            elif action == "stop":
                self.active_mode = ""
            return NavctlResult(ok=True, action=action, command=f"navctl {action}", available=True, returncode=0, stdout="", stderr="", reason="")
        def stop_if_running(self):
            return self.execute("stop").to_dict()

    with tempfile.TemporaryDirectory(prefix="rda_inv_", ignore_cleanup_errors=True) as tmp:
        cdir = pathlib.Path(tmp)
        (cdir / "github_log_config.json").write_text(json.dumps({"enabled": False}), encoding="utf-8")
        (cdir / "maps").mkdir(parents=True, exist_ok=True)
        (cdir / "secret.txt").write_text("do-not-leak", encoding="utf-8")
        nav = FakeNavctl(cdir / "maps")
        cfg = RosEnvConfig(listen_host="127.0.0.1", listen_port=0, cache_dir=cdir, maps_dir=cdir / "maps", motion_udp_enabled=False)
        ctx = LowerComputerContext(cfg=cfg, navctl=nav)
        ctx.log_reporter.stop()

        # 1. Mapping cancel must call navctl stop and release arbiter to FREE
        ctx.arbiter.evaluate_and_apply("FORWARD")
        assert ctx.arbiter.state == ControlAuthority.MANUAL
        code, payload, _ = dispatch_http_request(ctx, "POST", "/api/v1/mapping/cancel", {})
        assert code == 200 and payload.get("nav_exited") is True, (code, payload)
        assert "stop" in nav.calls and ctx.arbiter.state == ControlAuthority.FREE

        # 2. Mapping save must run finish-mapping + stop, release arbiter to FREE, and save .pcd
        nav.calls.clear()
        ctx.arbiter.evaluate_and_apply("FORWARD")
        assert ctx.arbiter.state == ControlAuthority.MANUAL
        code_sv, pay_sv, _ = dispatch_http_request(ctx, "POST", "/api/v1/mapping/save", {"map_name": "stage_ok"})
        assert code_sv == 200 and pay_sv.get("ok") is True and pay_sv.get("nav_exited") is True, (code_sv, pay_sv)
        assert "finish-mapping" in nav.calls and "stop" in nav.calls, nav.calls
        assert ctx.arbiter.state == ControlAuthority.FREE, ctx.arbiter.state
        assert pathlib.Path(pay_sv["saved_path"]).is_file(), pay_sv
        assert pay_sv["download_url"].startswith("/api/v1/slam/map.pcd?path="), pay_sv
        assert ctx.needs_relocalization is True

        # 3. .pcd download must reject path traversal & non-.pcd files (403) even when valid maps exist, while allowing saved .pcd (200)
        code_tr, _, _ = dispatch_http_request(ctx, "GET", f"/api/v1/slam/map.pcd?path={cdir / 'maps' / '..' / 'secret.txt'}")
        assert code_tr == 403, code_tr
        code_ext, _, _ = dispatch_http_request(ctx, "GET", f"/api/v1/slam/map.pcd?path={cdir / 'secret.txt'}")
        assert code_ext == 403, code_ext
        code_ok, _, _ = dispatch_http_request(ctx, "GET", pay_sv["download_url"])
        assert code_ok == 200, code_ok

        # 4. Teleop STOP barrier drops delayed stale moves, while emergency STOP always executes
        guard = TeleopOrderGuard()
        fired = []
        assert not guard.dispatch_move("s1", 5, "FORWARD", lambda: fired.append("m5"))[0]
        assert not guard.dispatch_stop("s1", 6, False, lambda: fired.append("stop6"))[0]
        assert guard.dispatch_move("s1", 5, "FORWARD", lambda: fired.append("m5_late"))[0]
        assert not guard.dispatch_stop("s1", 4, True, lambda: fired.append("estop4"))[0]
        assert fired == ["m5", "stop6", "estop4"], fired
    print("LOWER_INVARIANTS_OK")
    """
)


class TestCoreSafetyInvariants(unittest.TestCase):
    def test_lower_mapping_cancel_save_pcd_whitelist_and_teleop_stop(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = LOWER_DIR
        proc = subprocess.run(
            [sys.executable, "-c", _LOWER_INVARIANTS_SCRIPT],
            env=env, capture_output=True, text=True, timeout=20.0, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("LOWER_INVARIANTS_OK", proc.stdout)

    def test_py38_runtime_hazard_detector_catches_all_patterns(self) -> None:
        samples = (
            "def f(x: int | str) -> None: pass",
            "from __future__ import annotations\nPoints = list[tuple[float, float]]",
            "from __future__ import annotations\nPoints: TypeAlias = list[float]",
            "from __future__ import annotations\ndef f(x):\n    return isinstance(x, int | str)",
            "from __future__ import annotations\nfrom typing import cast\ndef f(x):\n    return cast(dict[str, int], x)",
            "from __future__ import annotations\nfrom typing import TypeVar\nT = TypeVar('T', bound=list[int])",
            "from __future__ import annotations\nfrom typing import NewType\nX = NewType('X', dict[str, int])",
        )
        for src in samples:
            self.assertTrue(_find_py38_runtime_hazards(ast.parse(src)), f"missed Py3.8 hazard: {src}")

    def test_ast_anti_mock_catches_real_usage_and_ignores_comments_or_strings(self) -> None:
        bad_samples = (
            "from unittest import mock\n",
            "import unittest.mock\n",
            "x = Mock()\n",
            "x = patch('a.b')\n",
            "x = mock.patch('a.b')\n",
            "def f(mocker):\n    mocker.patch('a.b')\n",
            "x.assert_called_once()\n",
        )
        for src in bad_samples:
            self.assertTrue(_find_forbidden_mocks(ast.parse(src)), f"missed forbidden mock: {src}")

        safe_src = (
            "# MagicMock and unittest.mock in comment\n"
            "msg = 'patch( and assert_called_once in string'\n"
            "client.patch('/api')\n"
            "session.patch('/api')\n"
        )
        self.assertEqual(_find_forbidden_mocks(ast.parse(safe_src)), [])


if __name__ == "__main__":
    unittest.main()
