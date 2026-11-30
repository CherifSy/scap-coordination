"""Tests for Silent Behavioral Drift detection, TypeScript/JSON Schema extractors, and hook installer."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.middleware.extractors import analyze_source_file
from coordination_lab.middleware.install_hooks import generate_claude_hooks_config, generate_mcp_config
from coordination_lab.real_tasks.pricing_service_template import (
    create_pricing_service_workspace,
    grade_pricing_service_workspace,
)


class TestBehavioralDriftAndMultiLanguage(unittest.TestCase):
    def test_same_signature_silent_behavioral_drift_triggers_transitive_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            create_pricing_service_workspace(ws / "pricing_service")
            db = ws / ".scap" / "state.db"

            with SCAPMiddleware(db, ws, enable_behavioral_probes=True) as mw:
                seeded = mw.bootstrap_workspace()
                pricing_c = next(c for c in seeded if c["contract_id"].endswith("::calculate_discount"))
                # Verify docstring probes were auto-discovered & executed at v1
                probes = pricing_c["spec"]["behavioral_probes"]
                probe_map = {p["expr"]: p["repr"] for p in probes}
                self.assertEqual(probe_map['calculate_discount(1000, "vip")'], "200")
                self.assertEqual(probe_map['calculate_discount(1000, "standard")'], "0")

                # Checkout and Invoice agents edit their files under v1 (auto-subscribing transitively!)
                v1_checkout = (
                    "from .pricing import calculate_discount\n\n"
                    "def compute_order_total(subtotal_cents: int, tier: str) -> int:\n"
                    "    return subtotal_cents - calculate_discount(subtotal_cents, tier)\n"
                )
                v1_invoice = (
                    "from .checkout import compute_order_total\n\n"
                    "def render_invoice(subtotal_cents: int, tier: str) -> dict:\n"
                    "    final_c = compute_order_total(subtotal_cents, tier)\n"
                    "    return {'subtotal_cents': subtotal_cents, 'final_cents': final_c, "
                    "'savings_cents': subtotal_cents - final_c, 'formatted_final': f'${final_c/100:.2f}'}\n"
                )
                self.assertEqual(
                    mw.guarded_write_file("checkout", "pricing_service/checkout.py", v1_checkout).decision, "allow"
                )
                self.assertEqual(
                    mw.guarded_write_file("invoice", "pricing_service/invoice.py", v1_invoice).decision, "allow"
                )

                # Pricing Agent refactors calculate_discount with IDENTICAL signature, FLIPPED return semantics!
                v2_pricing = '''"""Pricing engine v2: returns final discounted price directly."""

from __future__ import annotations


def calculate_discount(price_cents: int, tier: str) -> int:
    """Compute final discounted price for a given price in integer cents.

    Examples:
        >>> calculate_discount(1000, "vip")
        800
        >>> calculate_discount(1000, "standard")
        1000
    """
    if tier == "vip":
        return price_cents - (price_cents // 5)
    return price_cents
'''
                res_p = mw.guarded_write_file("pricing", "pricing_service/pricing.py", v2_pricing)
                self.assertEqual(res_p.decision, "allow")
                # EVEN THOUGH AST SIGNATURE NEVER CHANGED, behavioral probe caught 200->800 & 0->1000!
                self.assertEqual(len(res_p.invalidations), 1)
                inv = res_p.invalidations[0]
                self.assertIn("SILENT_BEHAVIORAL_DRIFT", inv["reason"])
                self.assertEqual(sorted(inv["affected_agents"]), ["checkout", "invoice"])

                # Both Checkout AND transitive Invoice agent are automatically BLOCKED at pre_complete!
                blk_c = mw.pre_complete("checkout")
                blk_i = mw.pre_complete("invoice")
                self.assertEqual(blk_c.decision, "block")
                self.assertEqual(blk_i.decision, "block")
                self.assertIn("SILENT_BEHAVIORAL_DRIFT", blk_c.invalidations[0]["reason"])

                # Checkout adapts to v2 semantics (direct return, no subtraction)
                v2_checkout = (
                    "from .pricing import calculate_discount\n\n"
                    "def compute_order_total(subtotal_cents: int, tier: str) -> int:\n"
                    "    return calculate_discount(subtotal_cents, tier)\n"
                )
                self.assertEqual(
                    mw.guarded_write_file("checkout", "pricing_service/checkout.py", v2_checkout).decision, "allow"
                )
                self.assertEqual(
                    mw.guarded_write_file("invoice", "pricing_service/invoice.py", v1_invoice).decision, "allow"
                )
                self.assertEqual(mw.pre_complete("checkout").decision, "allow")
                self.assertEqual(mw.pre_complete("invoice").decision, "allow")

            passed, output = grade_pricing_service_workspace(ws)
            self.assertTrue(passed, output)

    def test_typescript_and_json_schema_contract_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "web").mkdir()
            (ws / "web" / "types.ts").write_text(
                "export interface Order {\n  id: string;\n  amountUsd: number;\n}\n",
                encoding="utf-8",
            )
            (ws / "web" / "cart.ts").write_text(
                "import { Order } from './types';\nexport function formatOrder(o: Order): string { return o.id; }\n",
                encoding="utf-8",
            )
            (ws / "web" / "order.schema.json").write_text(
                json.dumps({"title": "OrderSchema", "type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}),
                encoding="utf-8",
            )

            # Check extractors directly
            cart_a = analyze_source_file(ws / "web" / "cart.ts", ws)
            self.assertIn("sym:web/types.ts::Order", [d.target_contract_id for d in cart_a.dependencies])
            schema_a = analyze_source_file(ws / "web" / "order.schema.json", ws)
            self.assertEqual(schema_a.exports[0].contract_id, "sym:web/order.schema.json::OrderSchema")

            # Verify live middleware invalidates TS consumer when TS interface changes!
            with SCAPMiddleware(ws / ".scap" / "state.db", ws, enable_behavioral_probes=False) as mw:
                mw.bootstrap_workspace()
                mw.pre_edit("frontend_cart", "web/cart.ts")
                mw.post_edit("frontend_cart", "web/cart.ts")

                # Types agent renames amountUsd -> amountCents in types.ts
                res = mw.guarded_write_file(
                    "frontend_types",
                    "web/types.ts",
                    "export interface Order {\n  id: string;\n  amountCents: number;\n}\n",
                )
                self.assertEqual(len(res.invalidations), 1)
                self.assertIn("frontend_cart", res.invalidations[0]["affected_agents"])
                self.assertEqual(mw.pre_complete("frontend_cart").decision, "block")

    def test_esm_mjs_and_cjs_extraction_and_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "packages").mkdir()
            (ws / "packages" / "sql.mjs").write_text(
                "export function analyzeSql(sql) {\n  return { ok: true };\n}\n",
                encoding="utf-8",
            )
            (ws / "packages" / "cli.mjs").write_text(
                "import { analyzeSql } from './sql.mjs';\n\nexport async function runCli(input) {\n  return analyzeSql(input);\n}\n",
                encoding="utf-8",
            )

            cli_a = analyze_source_file(ws / "packages" / "cli.mjs", ws)
            self.assertIn("sym:packages/sql.mjs::analyzeSql", [d.target_contract_id for d in cli_a.dependencies])
            self.assertEqual(cli_a.exports[0].contract_id, "sym:packages/cli.mjs::runCli")

            with SCAPMiddleware(ws / ".scap" / "state.db", ws, enable_behavioral_probes=False) as mw:
                seeded = mw.bootstrap_workspace()
                seeded_ids = {c["contract_id"] for c in seeded}
                self.assertIn("sym:packages/sql.mjs::analyzeSql", seeded_ids)
                self.assertIn("sym:packages/cli.mjs::runCli", seeded_ids)

                mw.pre_edit("cli_agent", "packages/cli.mjs")
                mw.post_edit("cli_agent", "packages/cli.mjs")

                res = mw.guarded_write_file(
                    "sql_agent",
                    "packages/sql.mjs",
                    "export function analyzeSql(sql, opts) {\n  return { ok: true, opts };\n}\n",
                )
                self.assertEqual(len(res.invalidations), 1)
                self.assertIn("cli_agent", res.invalidations[0]["affected_agents"])
                self.assertEqual(mw.pre_complete("cli_agent").decision, "block")

    def test_hook_config_generators(self) -> None:
        claude_cfg = generate_claude_hooks_config("/tmp/state.db", "/tmp/repo")
        self.assertIn("PreToolUse", claude_cfg["hooks"])
        self.assertIn("PostToolUse", claude_cfg["hooks"])
        self.assertIn("Stop", claude_cfg["hooks"])
        mcp_cfg = generate_mcp_config("/tmp/state.db", "/tmp/repo")
        self.assertIn("scap-coordination", mcp_cfg["mcpServers"])


if __name__ == "__main__":
    unittest.main()
