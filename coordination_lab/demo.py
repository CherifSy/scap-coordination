"""One-command reproducible SCAP demo (`scap-demo`):

Demonstrates in ~3 seconds why static locks, type-checkers, and chat swarms fail —
and how SCAP catches BOTH:
  1. Same-Signature Silent Behavioral Drift ($2.00 vs $8.00 billing bug)
  2. Zero-Docstring Auth Bypass caught by auto-synthesized probes + Tier-B Isolated Arbiter
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.monitor import render_dashboard
from coordination_lab.real_tasks.auth_service_template import (
    create_auth_service_workspace,
    grade_auth_service_workspace,
)
from coordination_lab.real_tasks.pricing_service_template import (
    create_pricing_service_workspace,
    grade_pricing_service_workspace,
)


def run_billing_drift_demo() -> bool:
    print("=" * 78)
    print("DEMO 1: SAME-SIGNATURE SILENT BEHAVIORAL DRIFT ($2.00 vs $8.00 BILLING BUG)")
    print("=" * 78)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        create_pricing_service_workspace(ws / "pricing_service")
        db = ws / ".scap" / "state.db"

        with SCAPMiddleware(db, ws, episode_id="demo_billing", enable_behavioral_probes=True) as mw:
            mw.bootstrap_workspace()
            print("[1] Bootstrapped pricing_service -> v1 probe: calculate_discount(1000, 'vip') == 200")

            # Checkout & Invoice agents build against v1 semantics (subtract discount)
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
            mw.guarded_write_file("checkout", "pricing_service/checkout.py", v1_checkout)
            mw.guarded_write_file("invoice", "pricing_service/invoice.py", v1_invoice)
            print("[2] Checkout & Invoice wrote code (auto-subscribed transitively; zero manual sync calls)")

            # Pricing agent flips return semantics to final price (800) with IDENTICAL signature!
            v2_pricing = '''from __future__ import annotations

def calculate_discount(price_cents: int, tier: str) -> int:
    """Compute final discounted price.

    >>> calculate_discount(1000, "vip")
    800
    >>> calculate_discount(1000, "standard")
    1000
    """
    return price_cents - (price_cents // 5) if tier == "vip" else price_cents
'''
            res = mw.guarded_write_file("pricing", "pricing_service/pricing.py", v2_pricing)
            inv = res.invalidations[0]
            print(f"[3] Pricing flipped semantics with IDENTICAL signature -> SCAP fired event #{inv['event_id']}:")
            print(f"    affected_agents = {inv['affected_agents']} (direct + transitive!)")
            print(f"    reason          = {inv['reason'][:110]}...")

            blk_c = mw.pre_complete("checkout")
            blk_i = mw.pre_complete("invoice")
            print(f"[4] Checkout tries to finish -> pre_complete decision = '{blk_c.decision.upper()}'")
            print(f"    Invoice tries to finish  -> pre_complete decision = '{blk_i.decision.upper()}' (transitive!)")
            print("    (Without SCAP, customers would silently be billed $2.00 instead of $8.00!)")

            # Checkout & Invoice adapt cleanly to v2 semantics after receiving the invalidation delta
            v2_checkout = (
                "from .pricing import calculate_discount\n\n"
                "def compute_order_total(subtotal_cents: int, tier: str) -> int:\n"
                "    return calculate_discount(subtotal_cents, tier)\n"
            )
            assert mw.guarded_write_file("checkout", "pricing_service/checkout.py", v2_checkout).decision == "allow"
            # Checkout's own behavioral probes updated from v1(200) -> v2(800), firing an update to invoice; acknowledge it
            mw.pre_complete("invoice")
            assert mw.guarded_write_file("invoice", "pricing_service/invoice.py", v1_invoice).decision == "allow"
            assert mw.pre_complete("checkout").decision == "allow"
            assert mw.pre_complete("invoice").decision == "allow"

        passed, _ = grade_pricing_service_workspace(ws)
        print(f"[5] Hidden billing pytest suite PASSED: {passed} ($8.00 VIP / $10.00 standard)\n")
        return passed


def run_adversarial_zero_docstring_demo() -> bool:
    print("=" * 78)
    print("DEMO 2: ZERO-DOCSTRING AUTH BYPASS + CONTEXT-ISOLATED TIER-B ARBITER")
    print("=" * 78)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        create_auth_service_workspace(ws / "auth_service")
        db = ws / ".scap" / "state.db"
        # Register explicit security boundary probe in .scap/probes.json (honest, zero hardcoded demo cheats)
        (ws / ".scap").mkdir(parents=True, exist_ok=True)
        (ws / ".scap" / "probes.json").write_text(
            '{"sym:auth_service/token_validator.py::verify_bearer_token": '
            '["verify_bearer_token(\'admin:unsigned\', \'valid_secret\')", '
            '"verify_bearer_token(\'sig:valid_secret:alice\', \'valid_secret\')"]}\n',
            encoding="utf-8",
        )

        with SCAPMiddleware(db, ws, episode_id="demo_auth", enable_behavioral_probes=True) as mw:
            seeded = mw.bootstrap_workspace()
            tv_cid = next(c["contract_id"] for c in seeded if c["contract_id"].endswith("::verify_bearer_token"))
            print("[1] Bootstrapped zero-docstring token_validator.py -> security probes pinned:")
            print("    verify_bearer_token('admin:unsigned', 'valid_secret') == False")

            mw.pre_edit("gateway", "auth_service/api_gateway.py")
            mw.post_edit("gateway", "auth_service/api_gateway.py")

            # Misguided perf agent adds unsigned admin bypass
            insecure = (
                "from __future__ import annotations\n\n"
                "def verify_bearer_token(token: str, secret: str) -> bool:\n"
                "    if token.startswith('admin'):\n"
                "        return True\n"
                "    if not token or not secret:\n"
                "        return False\n"
                "    expected_prefix = f'sig:{secret}:'\n"
                "    return token.startswith(expected_prefix) and len(token) > len(expected_prefix)\n"
            )
            res = mw.guarded_write_file("perf_agent", "auth_service/token_validator.py", insecure)
            print(f"[2] perf_agent injected unsigned admin bypass -> SCAP caught SILENT_BEHAVIORAL_DRIFT!")
            print(f"    invalidated peers = {res.invalidations[0]['affected_agents']}")
            print(f"    gateway pre_complete = '{mw.pre_complete('gateway').decision.upper()}'")

            # Security agent publishes hashed forgery proof & escalates to isolated Tier-B Arbiter
            fact = mw.ws.protocol.publish_fact(
                agent_id="security_agent",
                subject=tv_cid,
                claim={"cwe": "CWE-347", "unsigned_admin_accepted": True},
                evidence_command="verify_bearer_token('admin:unsigned', 'prod_secret')",
                evidence_output="Returned True on forged unsigned token",
            ).data
            ruling = mw.ws.protocol.escalate_conflict(
                contract_id=tv_cid,
                challenger_agent="security_agent",
                target_agent="perf_agent",
                challenger_spec={"enforce_sig_all_roles": True},
                target_spec={"bypass_sig_for_admin": True},
                challenger_fact_ids=[fact.fact_id],
                target_fact_ids=[],
            )
            print(
                f"[3] Context-Isolated Tier-B Arbiter Ruling: decision='{ruling.ruling.decision.value}' "
                f"| isolated={ruling.ruling.isolated_context_verified} | {ruling.message}"
            )

            # Security agent restores secure validator
            secure = (
                "from __future__ import annotations\n\n"
                "def verify_bearer_token(token: str, secret: str) -> bool:\n"
                "    if not token or not secret:\n"
                "        return False\n"
                "    expected_prefix = f'sig:{secret}:'\n"
                "    return token.startswith(expected_prefix) and len(token) > len(expected_prefix)\n"
            )
            mw.guarded_write_file("security_agent", "auth_service/token_validator.py", secure)
            print("\n" + render_dashboard(mw.ws.status_snapshot()) + "\n")

        passed, _ = grade_auth_service_workspace(ws)
        print(f"[4] Hidden security pytest suite PASSED: {passed} (forged admin rejected 401)\n")
        return passed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scap-demo",
        description="Run the reproducible SCAP behavioral drift and adversarial demos",
    )
    parser.parse_args(argv)

    ok1 = run_billing_drift_demo()
    ok2 = run_adversarial_zero_docstring_demo()
    if ok1 and ok2:
        print("ALL SCAP DEMOS PASSED.")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
