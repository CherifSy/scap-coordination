"""Integration tests for multi-process SQLite WAL persistence, CLI, subprocess Arbiter, and MCP server."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from coordination_lab.real_tasks.payment_service_template import (
    create_payment_service_workspace,
    grade_payment_service_workspace,
)
from coordination_lab.runtime import ContractDelta, LeaseMode, SCAPWorkspace
from coordination_lab.server.mcp_server import SCAPMCPServer


class TestMultiProcessCLIAndMCP(unittest.TestCase):
    def test_multi_process_cli_end_to_end_invalidation_and_dpo_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / ".scap" / "state.db")

            def run_cli(*extra: str) -> tuple[int, dict]:
                proc = subprocess.run(
                    [sys.executable, "-m", "coordination_lab.cli", "--db", db, "--workspace", tmp, *extra],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                return proc.returncode, json.loads(proc.stdout)

            # Process 1 initializes contract v1
            rc, out = run_cli(
                "init-contract",
                "--agent",
                "lead",
                "--contract",
                "rpc.settlement",
                "--spec-json",
                '{"amount_field":"amount_usd","amount_type":"float"}',
            )
            self.assertEqual(rc, 0)
            self.assertEqual(out["contract"]["version"], 1)

            # Process 2 (consumer) registers assumption on v1
            rc, out = run_cli(
                "declare-assumption",
                "--agent",
                "consumer",
                "--contract",
                "rpc.settlement",
                "--version",
                "1",
                "--premise",
                "Uses float amount_usd",
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out["ok"])

            # Process 3 (producer) tries committing WITHOUT a lease -> fails closed (exit 2) & logs negative trajectory
            rc, out = run_cli(
                "commit-delta",
                "--agent",
                "producer",
                "--contract",
                "rpc.settlement",
                "--expected-version",
                "1",
                "--spec-json",
                '{"amount_field":"amount_cents","amount_type":"int"}',
                "--rationale",
                "Migrate to int cents",
            )
            self.assertEqual(rc, 2)
            self.assertFalse(out["ok"])

            # Process 3 runs a REAL command to publish VerifiedFact, claims lease, and commits v2
            rc, fact_out = run_cli(
                "verify-and-publish-fact",
                "--agent",
                "producer",
                "--subject",
                "rpc.settlement",
                "--claim-json",
                '{"float_drift":true}',
                "--",
                sys.executable,
                "-c",
                "print(repr(0.1 + 0.2))",
            )
            self.assertEqual(rc, 0)
            fact_id = fact_out["fact"]["fact_id"]

            rc, _ = run_cli("claim-lease", "--agent", "producer", "--resource", "rpc.settlement")
            self.assertEqual(rc, 0)

            rc, commit_out = run_cli(
                "commit-delta",
                "--agent",
                "producer",
                "--contract",
                "rpc.settlement",
                "--expected-version",
                "1",
                "--spec-json",
                '{"amount_field":"amount_cents","amount_type":"int"}',
                "--rationale",
                "Fix IEEE-754 drift",
                "--fact-ids",
                fact_id,
                "--",
                sys.executable,
                "-c",
                "assert 10 + 20 == 30",
            )
            self.assertEqual(rc, 0)
            self.assertEqual(commit_out["contract"]["version"], 2)

            # Process 2 (consumer) calls sync from a SEPARATE process -> receives deterministic invalidation!
            rc, sync_out = run_cli("sync", "--agent", "consumer")
            self.assertEqual(rc, 0)
            self.assertEqual(len(sync_out["invalidations"]), 1)
            self.assertEqual(sync_out["invalidations"][0]["new_version"], 2)
            self.assertEqual(len(sync_out["verified_facts"]), 1)

            # Export Layer-2 DPO pairs from multi-process session
            dpo_file = str(Path(tmp) / "live_dpo.jsonl")
            rc, dpo_out = run_cli("export-dpo", "--out", dpo_file)
            self.assertEqual(rc, 0)
            self.assertGreaterEqual(dpo_out["exported_pairs"], 1)

    def test_subprocess_tier_a_validator_rejects_failing_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.db"
            with SCAPWorkspace(db, workspace_root=tmp) as ws:
                ws.register_command_validator("fail_test", [sys.executable, "-c", "import sys; sys.exit(1)"])
                ws.state.create_contract("code.api", {"v": 1}, "a1", validator_name="fail_test")
                ws.protocol.claim_lease("a1", "code.api", LeaseMode.EXCLUSIVE)
                res = ws.protocol.commit_contract_delta(
                    ContractDelta("code.api", 1, {"v": 2}, "a1", "Should be rejected by real subprocess")
                )
                self.assertFalse(res.ok)
                self.assertIn("EXIT 1", res.message)
                self.assertEqual(ws.state.get_contract("code.api").version, 1)

    def test_mcp_server_jsonrpc_handshake_and_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "mcp.db")
            srv = SCAPMCPServer(db_path=db, workspace_root=tmp)
            try:
                init_resp = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
                self.assertEqual(init_resp["result"]["serverInfo"]["name"], "scap-coordination-server")

                list_resp = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                names = {t["name"] for t in list_resp["result"]["tools"]}
                self.assertIn("scap_sync_agent", names)
                self.assertIn("scap_commit_contract_delta", names)

                call_resp = srv.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "scap_create_contract",
                            "arguments": {"agent_id": "a1", "contract_id": "api.v1", "spec": {"ok": True}},
                        },
                    }
                )
                self.assertFalse(call_resp["result"]["isError"])
                body = json.loads(call_resp["result"]["content"][0]["text"])
                self.assertEqual(body["contract"]["version"], 1)
            finally:
                srv.close()

    def test_payment_service_template_generates_and_fails_before_agent_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = create_payment_service_workspace(Path(tmp) / "payment_service")
            self.assertTrue((ws / "models.py").exists())
            self.assertFalse((ws / "tests").exists())  # Hidden grader must not leak into worker dir
            passed, output = grade_payment_service_workspace(tmp)
            self.assertFalse(passed)
            self.assertIn("FAILED", output)


if __name__ == "__main__":
    unittest.main()
