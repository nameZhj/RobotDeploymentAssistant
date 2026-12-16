# @file: ai_execution_plan/tests/test_contract_http_core.py
# @brief: Upper <-> Lower live loopback HTTP contract tests for health and task-chain endpoints.

from __future__ import annotations

import pathlib
import sys
import unittest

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


if __name__ == "__main__":
    unittest.main()
