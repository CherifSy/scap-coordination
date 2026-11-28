"""Tests for zero-docstring auto-synthesized probes, side-effect safety guard, and adversarial arbitration."""

from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.middleware.auto_probes import is_safe_to_auto_probe, synthesize_probes_for_file
from coordination_lab.real_tasks.auth_service_template import (
    create_auth_service_workspace,
    grade_auth_service_workspace,
)


class TestAutoProbesAndAdversarialConflict(unittest.TestCase):
    def test_side_effect_safety_guard_skips_io_and_mutation_functions(self) -> None:
        code = (
            "import os\n"
            "def pure_add(a: int, b: int) -> int:\n"
            "    return a + b\n"
            "def delete_file(path: str) -> None:\n"
            "    os.remove(path)\n"
            "def write_disk(p: str) -> None:\n"
            "    open(p, 'w').write('x')\n"
        )
        tree = ast.parse(code)
        fns = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.assertTrue(is_safe_to_auto_probe(fns["pure_add"])[0])
        self.assertFalse(is_safe_to_auto_probe(fns["delete_file"])[0])
        self.assertFalse(is_safe_to_auto_probe(fns["write_disk"])[0])

    def test_zero_docstring_auto_probes_catch_silent_auth_bypass_and_arbiter_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            create_auth_service_workspace(ws / "auth_service")
            db = ws / ".scap" / "state.db"

            # Verify probes synthesize even with ZERO docstrings
            probes = synthesize_probes_for_file(ws / "auth_service" / "token_validator.py")
            self.assertIn("verify_bearer_token", probes)
            self.assertTrue(any("admin:unsigned" in e for e in probes["verify_bearer_token"]))

            with SCAPMiddleware(db, ws, enable_behavioral_probes=True) as mw:
                seeded = mw.bootstrap_workspace()
                tv = next(c for c in seeded if c["contract_id"].endswith("::verify_bearer_token"))
                # Pinned v1 probes must show forged admin:unsigned returns False!
                v1_probes = {p["expr"]: p["repr"] for p in tv["spec"]["behavioral_probes"]}
                admin_expr = next(k for k in v1_probes if "admin:unsigned" in k)
                self.assertEqual(v1_probes[admin_expr], "False")

                # Gateway agent touches api_gateway.py -> auto-subscribed to verify_bearer_token@v1
                mw.pre_edit("gateway", "auth_service/api_gateway.py")
                mw.post_edit("gateway", "auth_service/api_gateway.py")

                # Confident-wrong Perf Agent injects unsigned admin bypass (IDENTICAL signature, ZERO docstrings!)
                insecure_code = (
                    "from __future__ import annotations\n\n"
                    "def verify_bearer_token(token: str, secret: str) -> bool:\n"
                    "    if token.startswith('admin'):\n"
                    "        return True\n"
                    "    if not token or not secret:\n"
                    "        return False\n"
                    "    expected_prefix = f'sig:{secret}:'\n"
                    "    return token.startswith(expected_prefix) and len(token) > len(expected_prefix)\n"
                )
                res_bad = mw.guarded_write_file("perf_agent", "auth_service/token_validator.py", insecure_code)
                self.assertEqual(len(res_bad.invalidations), 1)
                self.assertIn("SILENT_BEHAVIORAL_DRIFT", res_bad.invalidations[0]["reason"])
                self.assertIn("gateway", res_bad.invalidations[0]["affected_agents"])

                # Security Agent runs real forgery evidence and escalates conflict to isolated Tier-B Arbiter!
                sec_fact = mw.ws.protocol.publish_fact(
                    agent_id="security_agent",
                    subject=tv["contract_id"],
                    claim={"rejects_unsigned_admin": True},
                    evidence_command="python -c 'assert not verify_bearer_token(\"admin:unsigned\", \"prod_secret\")'",
                    evidence_output="FAILED on perf_agent version: admin:unsigned returned True (CWE-347)",
                ).data

                esc = mw.ws.protocol.escalate_conflict(
                    contract_id=tv["contract_id"],
                    challenger_agent="security_agent",
                    target_agent="perf_agent",
                    challenger_spec={"enforce_sig_for_all_roles": True},
                    target_spec={"bypass_sig_for_admin": True},
                    challenger_fact_ids=[sec_fact.fact_id],
                    target_fact_ids=[],  # Perf agent had zero security evidence, only prose!
                )
                self.assertTrue(esc.ok)
                self.assertEqual(esc.ruling.tier, "tier_b_isolated")
                self.assertEqual(esc.data, {"enforce_sig_for_all_roles": True})

                # Security agent restores secure implementation -> hidden security suite passes!
                secure_code = (
                    "from __future__ import annotations\n\n"
                    "def verify_bearer_token(token: str, secret: str) -> bool:\n"
                    "    if not token or not secret:\n"
                    "        return False\n"
                    "    expected_prefix = f'sig:{secret}:'\n"
                    "    return token.startswith(expected_prefix) and len(token) > len(expected_prefix)\n"
                )
                mw.guarded_write_file("security_agent", "auth_service/token_validator.py", secure_code)

            passed, out = grade_auth_service_workspace(ws)
            self.assertTrue(passed, out)


if __name__ == "__main__":
    unittest.main()
