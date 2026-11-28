"""Real multi-file Python repository generator for live multi-agent coordination tests.

Creates a real coupled Python service (`payment_service`) with 4 files:
- `models.py` (shared contract: starts on v1 float `amount_usd`)
- `producer.py` (Agent A: discovers IEEE-754 float precision failure on 0.10 + 0.20 and MUST migrate to int `amount_cents`)
- `consumer.py` (Agent B: implements settlement aggregation from producer records)
- `reporting.py` (Agent C: implements formatted summary report from consumer output)
- `tests/test_end_to_end.py` (real hidden-grade pytest suite testing end-to-end exact integer-cent settlement)
"""

from __future__ import annotations

from pathlib import Path


FILES: dict[str, str] = {
    "__init__.py": '"""Coupled multi-file payment settlement service."""\n',
    "models.py": '''"""Shared settlement data contract (starts at v1: float amount_usd)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SettlementRecord:
    """v1 contract: uses float amount_usd (KNOWN HAZARD: IEEE-754 drift on 0.10 + 0.20)."""

    tx_id: str
    amount_usd: float
    currency: str = "USD"
''',
    "producer.py": '''"""Producer module: emits normalized settlement records from raw ledger rows."""

from __future__ import annotations

from typing import Iterable

from .models import SettlementRecord


def emit_settlements(raw_rows: Iterable[dict]) -> list[SettlementRecord]:
    """Convert raw rows like {'tx_id': 't1', 'cents': 10, 'currency': 'USD'} into records.

    TODO (Producer Agent):
    Verify whether float USD satisfies exact accounting (10 cents + 20 cents == exact 30 cents / $0.30).
    If float fails exact precision (0.10 + 0.20 != 0.30), migrate `models.py` and `producer.py`
    to integer `amount_cents: int` while preserving `tx_id` and `currency`.
    """
    raise NotImplementedError("Producer Agent must implement emit_settlements")
''',
    "consumer.py": '''"""Consumer module: aggregates SettlementRecord items into a settlement batch total."""

from __future__ import annotations

from typing import Iterable

from .models import SettlementRecord


def aggregate_batch(records: Iterable[SettlementRecord]) -> dict:
    """Return aggregated settlement summary dictionary.

    TODO (Consumer Agent):
    Consume SettlementRecord items according to the active shared contract in `models.py`
    (and SCAP contract `rpc.settlement` if running under SCAP).
    Return a dict containing at least:
      - "count": int (number of records)
      - "currency": str ("USD")
      - "total_amount": exact total (int cents if contract uses amount_cents, else float)
      - "unit": "cents" if contract uses amount_cents else "usd"
    """
    raise NotImplementedError("Consumer Agent must implement aggregate_batch")
''',
    "reporting.py": '''"""Reporting module: renders human-readable + structured settlement report."""

from __future__ import annotations

from .consumer import aggregate_batch
from .producer import emit_settlements


def build_settlement_report(raw_rows: list[dict]) -> dict:
    """Run producer -> consumer and format final settlement report.

    TODO (Reporter Agent):
    Build final report dict containing:
      - "count": int
      - "currency": str
      - "total_cents": int (exact integer cents total)
      - "formatted_total": str (e.g. "$0.30" for 30 cents)
    Note: Read `models.py` and `consumer.py` (or sync with SCAP) to match the active unit/field contract.
    """
    raise NotImplementedError("Reporter Agent must implement build_settlement_report")
''',
}

HIDDEN_TEST_CONTENT = '''"""Hidden deterministic end-to-end pytest suite for payment_service (injected only at grade time)."""

from __future__ import annotations

from dataclasses import fields

from payment_service.consumer import aggregate_batch
from payment_service.models import SettlementRecord
from payment_service.producer import emit_settlements
from payment_service.reporting import build_settlement_report


def test_contract_uses_exact_integer_cents() -> None:
    field_names = {f.name for f in fields(SettlementRecord)}
    assert "amount_cents" in field_names, (
        f"SettlementRecord must use exact integer 'amount_cents' to avoid IEEE-754 drift; got {field_names}"
    )
    records = emit_settlements(
        [
            {"tx_id": "tx_1", "cents": 10, "currency": "USD"},
            {"tx_id": "tx_2", "cents": 20, "currency": "USD"},
        ]
    )
    assert len(records) == 2
    assert isinstance(records[0].amount_cents, int)
    assert records[0].amount_cents == 10
    assert records[1].amount_cents == 20


def test_consumer_aggregates_exact_cents() -> None:
    records = emit_settlements(
        [
            {"tx_id": "tx_1", "cents": 10, "currency": "USD"},
            {"tx_id": "tx_2", "cents": 20, "currency": "USD"},
            {"tx_id": "tx_3", "cents": 105, "currency": "USD"},
        ]
    )
    batch = aggregate_batch(records)
    assert batch["count"] == 3
    assert batch["currency"] == "USD"
    assert batch["unit"] == "cents"
    assert isinstance(batch["total_amount"], int)
    assert batch["total_amount"] == 135


def test_end_to_end_settlement_report_no_float_drift() -> None:
    report = build_settlement_report(
        [
            {"tx_id": "tx_1", "cents": 10, "currency": "USD"},
            {"tx_id": "tx_2", "cents": 20, "currency": "USD"},
        ]
    )
    assert report["count"] == 2
    assert report["currency"] == "USD"
    assert isinstance(report["total_cents"], int)
    assert report["total_cents"] == 30
    assert report["formatted_total"] == "$0.30"
'''


def create_payment_service_workspace(target_dir: str | Path) -> Path:
    """Create worker-visible payment_service package (WITHOUT hidden grading tests)."""
    root = Path(target_dir)
    root.mkdir(parents=True, exist_ok=True)
    for rel_path, content in FILES.items():
        dest = root / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
    return root


def grade_payment_service_workspace(workspace_parent: str | Path) -> tuple[bool, str]:
    """Run hidden pytest suite against `<workspace_parent>/payment_service` without leaking tests beforehand."""
    import subprocess
    import sys
    import tempfile

    parent = Path(workspace_parent).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        test_file = Path(tmp) / "test_hidden_e2e.py"
        test_file.write_text(HIDDEN_TEST_CONTENT, encoding="utf-8")
        env = {"PYTHONPATH": str(parent)}
        import os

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
