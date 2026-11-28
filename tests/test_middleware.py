"""Unit & integration tests for automatic AST contract discovery and SCAP middleware hooks."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from coordination_lab.middleware import SCAPMiddleware, analyze_python_file
from coordination_lab.real_tasks.payment_service_template import create_payment_service_workspace


class TestSCAPMiddleware(unittest.TestCase):
    def test_ast_extractor_finds_dataclass_fields_and_cross_file_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            create_payment_service_workspace(Path(tmp) / "payment_service")
            models_a = analyze_python_file(Path(tmp) / "payment_service" / "models.py", tmp)
            self.assertEqual(models_a.syntax_error, "")
            self.assertEqual(len(models_a.exports), 1)
            sr = models_a.exports[0]
            self.assertEqual(sr.symbol_name, "SettlementRecord")
            field_names = [f["name"] for f in sr.spec["fields"]]
            self.assertEqual(field_names, ["tx_id", "amount_usd", "currency"])

            consumer_a = analyze_python_file(Path(tmp) / "payment_service" / "consumer.py", tmp)
            dep_ids = [d.target_contract_id for d in consumer_a.dependencies]
            self.assertIn("sym:payment_service/models.py::SettlementRecord", dep_ids)

    def test_zero_manual_sync_auto_invalidation_and_stop_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_root = Path(tmp)
            create_payment_service_workspace(ws_root / "payment_service")
            db = ws_root / ".scap" / "state.db"

            with SCAPMiddleware(db, ws_root) as mw:
                seeded = mw.bootstrap_workspace()
                self.assertGreaterEqual(len(seeded), 4)

                # Consumer edits consumer.py WITHOUT manually declaring any assumption!
                v1_consumer = (
                    "from typing import Iterable\n"
                    "from .models import SettlementRecord\n\n"
                    "def aggregate_batch(records: Iterable[SettlementRecord]) -> dict:\n"
                    "    items = list(records)\n"
                    "    return {'count': len(items), 'currency': 'USD', "
                    "'total_amount': sum(r.amount_usd for r in items), 'unit': 'usd'}\n"
                )
                res_c = mw.guarded_write_file("consumer", "payment_service/consumer.py", v1_consumer)
                self.assertEqual(res_c.decision, "allow")
                # Middleware auto-subscribed consumer to SettlementRecord@v1!
                self.assertIn("sym:payment_service/models.py::SettlementRecord@v1", res_c.auto_registered_assumptions)

                # Producer edits models.py, changing amount_usd: float -> amount_cents: int
                v2_models = (
                    "from dataclasses import dataclass\n\n"
                    "@dataclass(frozen=True)\n"
                    "class SettlementRecord:\n"
                    "    tx_id: str\n"
                    "    amount_cents: int\n"
                    "    currency: str = 'USD'\n"
                )
                res_p = mw.guarded_write_file("producer", "payment_service/models.py", v2_models)
                self.assertEqual(res_p.decision, "allow")
                # Middleware auto-detected AST signature change & fired invalidation to consumer!
                self.assertEqual(len(res_p.invalidations), 1)
                self.assertIn("consumer", res_p.invalidations[0]["affected_agents"])

                # Consumer tries to finish (pre_complete) -> AUTOMATICALLY BLOCKED with exact AST diff!
                stop_blocked = mw.pre_complete("consumer")
                self.assertEqual(stop_blocked.decision, "block")
                self.assertEqual(len(stop_blocked.invalidations), 1)
                new_fields = [f["name"] for f in stop_blocked.invalidations[0]["delta_payload"]["new_spec"]["fields"]]
                self.assertIn("amount_cents", new_fields)

                # Consumer adapts consumer.py to v2 -> pre_edit clears, post_edit refreshes v2 assumption!
                v2_consumer = (
                    "from typing import Iterable\n"
                    "from .models import SettlementRecord\n\n"
                    "def aggregate_batch(records: Iterable[SettlementRecord]) -> dict:\n"
                    "    items = list(records)\n"
                    "    return {'count': len(items), 'currency': 'USD', "
                    "'total_amount': sum(r.amount_cents for r in items), 'unit': 'cents'}\n"
                )
                res_c2 = mw.guarded_write_file("consumer", "payment_service/consumer.py", v2_consumer)
                self.assertEqual(res_c2.decision, "allow")
                self.assertIn("sym:payment_service/models.py::SettlementRecord@v2", res_c2.auto_registered_assumptions)

                # Now consumer is cleanly allowed to finish!
                stop_ok = mw.pre_complete("consumer")
                self.assertEqual(stop_ok.decision, "allow")

    def test_lease_blocks_concurrent_edit_and_upstream_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_root = Path(tmp)
            create_payment_service_workspace(ws_root / "payment_service")
            db = ws_root / ".scap" / "state.db"

            with SCAPMiddleware(db, ws_root) as mw:
                mw.bootstrap_workspace()
                # Consumer reads/edits consumer.py so middleware knows it depends on models.py
                mw.pre_edit("consumer", "payment_service/consumer.py")
                mw.post_edit("consumer", "payment_service/consumer.py")

                # Producer starts editing models.py (holds exclusive lease)
                p_pre = mw.pre_edit("producer", "payment_service/models.py")
                self.assertEqual(p_pre.decision, "allow")

                # Another agent trying to edit models.py is BLOCKED by lease
                intruder = mw.pre_edit("intruder", "payment_service/models.py")
                self.assertEqual(intruder.decision, "block")

                # Consumer trying to finish while Producer holds lease on upstream models.py is BLOCKED!
                c_stop = mw.pre_complete("consumer")
                self.assertEqual(c_stop.decision, "block")
                self.assertEqual(len(c_stop.active_blocking_leases), 1)

                # Once Producer finishes post_edit (no contract break), Consumer can complete cleanly
                mw.post_edit("producer", "payment_service/models.py")
                self.assertEqual(mw.pre_complete("consumer").decision, "allow")

    def test_harness_hook_cli_json_stdin_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_root = Path(tmp)
            create_payment_service_workspace(ws_root / "payment_service")
            db = str(ws_root / ".scap" / "state.db")

            # Bootstrap via CLI
            p0 = subprocess.run(
                [sys.executable, "-m", "coordination_lab.middleware.hook_cli", "--db", db, "--workspace", tmp, "bootstrap"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p0.returncode, 0)

            # Simulate Claude Code / Antigravity PreToolUse JSON payload on stdin
            payload = json.dumps({"tool_name": "edit_file", "tool_input": {"file_path": "payment_service/models.py"}})
            p1 = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "coordination_lab.middleware.hook_cli",
                    "--db",
                    db,
                    "--workspace",
                    tmp,
                    "harness-hook",
                    "--event",
                    "PreToolUse",
                    "--agent",
                    "producer",
                ],
                input=payload,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p1.returncode, 0)
            self.assertEqual(json.loads(p1.stdout)["decision"], "allow")

            # Second agent attempting PreToolUse on same leased file exits 2 (BLOCK)
            p2 = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "coordination_lab.middleware.hook_cli",
                    "--db",
                    db,
                    "--workspace",
                    tmp,
                    "harness-hook",
                    "--event",
                    "PreToolUse",
                    "--agent",
                    "peer",
                ],
                input=payload,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p2.returncode, 2)
            self.assertEqual(json.loads(p2.stdout)["decision"], "block")


if __name__ == "__main__":
    unittest.main()
