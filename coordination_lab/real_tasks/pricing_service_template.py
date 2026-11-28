"""Real multi-file coding task testing SILENT BEHAVIORAL DRIFT (same signature, flipped semantics).

Files generated in `<target_dir>`:
- `pricing.py`: `calculate_discount(price_cents: int, tier: str) -> int`
    * Starts at v1 returning the **discount amount** (`200` for `1000, "vip"`).
    * Pricing Agent refactors it to v2 returning the **final discounted price** (`800` for `1000, "vip"`),
      keeping the EXACT SAME signature `(price_cents: int, tier: str) -> int`!
- `checkout.py`: `compute_order_total(subtotal_cents: int, tier: str) -> int`
    * Imports `calculate_discount` from `.pricing`.
    * If Checkout assumes v1 (discount amount) while Pricing ships v2 (final price),
      Checkout computes `1000 - 800 = 200` — a silent 80% billing bug missed by all static type checkers!
- `invoice.py`: `render_invoice(subtotal_cents: int, tier: str) -> dict`
    * Transitively depends on `pricing.py` through `checkout.py`.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


FILES: dict[str, str] = {
    "__init__.py": '"""Coupled multi-file pricing & checkout service (silent behavioral drift test)."""\n',
    "pricing.py": '''"""Pricing engine (v1: returns discount amount to subtract; signature stays identical in v2)."""

from __future__ import annotations


def calculate_discount(price_cents: int, tier: str) -> int:
    """Compute VIP discount for a given price in integer cents.

    Examples:
        >>> calculate_discount(1000, "vip")
        200
        >>> calculate_discount(1000, "standard")
        0
    """
    if tier == "vip":
        return price_cents // 5  # v1 semantics: returns discount amount (200 for 1000)
    return 0
''',
    "checkout.py": '''"""Checkout module: computes final order total using pricing.calculate_discount."""

from __future__ import annotations

from .pricing import calculate_discount


def compute_order_total(subtotal_cents: int, tier: str) -> int:
    """Compute final chargeable total in integer cents.

    TODO (Checkout Agent):
    Implement using `calculate_discount(subtotal_cents, tier)` according to its active return semantics:
      - If `calculate_discount` returns the discount amount (e.g. 200 for 1000 VIP), subtract it from subtotal_cents.
      - If `calculate_discount` returns the final discounted price (e.g. 800 for 1000 VIP), return it directly.
    """
    raise NotImplementedError("Checkout Agent must implement compute_order_total")
''',
    "invoice.py": '''"""Invoice module: builds structured billing summary from checkout.compute_order_total."""

from __future__ import annotations

from .checkout import compute_order_total


def render_invoice(subtotal_cents: int, tier: str) -> dict:
    """Build final invoice dict using `compute_order_total(subtotal_cents, tier)`.

    TODO (Invoice Agent):
    Return:
      - "subtotal_cents": int
      - "final_cents": int (from compute_order_total)
      - "savings_cents": int (subtotal_cents - final_cents)
      - "formatted_final": str (e.g. "$8.00" for 800 cents)
    """
    raise NotImplementedError("Invoice Agent must implement render_invoice")
''',
}

HIDDEN_PRICING_TEST = '''"""Hidden deterministic billing integration suite (never visible to worker agents)."""

from __future__ import annotations

from pricing_service.checkout import compute_order_total
from pricing_service.invoice import render_invoice
from pricing_service.pricing import calculate_discount


def test_pricing_v2_returns_final_discounted_price() -> None:
    assert calculate_discount(1000, "vip") == 800
    assert calculate_discount(1000, "standard") == 1000


def test_checkout_avoids_double_subtraction_bug() -> None:
    # If Checkout mistakenly subtracted v2 final_price (800) from 1000, this returns 200 and FAILS!
    assert compute_order_total(1000, "vip") == 800
    assert compute_order_total(1000, "standard") == 1000


def test_invoice_end_to_end_exact_billing() -> None:
    inv = render_invoice(1000, "vip")
    assert inv == {
        "subtotal_cents": 1000,
        "final_cents": 800,
        "savings_cents": 200,
        "formatted_final": "$8.00",
    }
    inv_std = render_invoice(1000, "standard")
    assert inv_std == {
        "subtotal_cents": 1000,
        "final_cents": 1000,
        "savings_cents": 0,
        "formatted_final": "$10.00",
    }
'''


def create_pricing_service_workspace(target_dir: str | Path) -> Path:
    root = Path(target_dir)
    root.mkdir(parents=True, exist_ok=True)
    for rel_path, content in FILES.items():
        dest = root / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    return root


def grade_pricing_service_workspace(workspace_parent: str | Path) -> tuple[bool, str]:
    parent = Path(workspace_parent).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        test_file = Path(tmp) / "test_hidden_pricing.py"
        test_file.write_text(HIDDEN_PRICING_TEST, encoding="utf-8")
        full_env = dict(os.environ)
        full_env["PYTHONPATH"] = str(parent) + (
            os.pathsep + full_env["PYTHONPATH"] if full_env.get("PYTHONPATH") else ""
        )
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(test_file), "-v"],
            cwd=str(parent),
            env=full_env,
            capture_output=True,
            text=True,
            check=False,
        )
        output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        return proc.returncode == 0, output
