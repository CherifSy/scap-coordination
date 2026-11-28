"""20-task real-codebase live API benchmark runner with built-in budget guard & DPO export.

Usage:
    # Preview exact token & dollar estimates BEFORE spending $0.01:
    scap-live-bench --dry-run --max-tasks 5

    # Run 5 real tasks on configured provider(s) (requires GEMINI_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY):
    scap-live-bench --max-tasks 5 --provider gemini --out-dir results/live_run
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

from coordination_lab.live.llm_runner import LiveLLMClient, detect_available_provider
from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.real_tasks.auth_service_template import (
    create_auth_service_workspace,
    grade_auth_service_workspace,
)
from coordination_lab.real_tasks.payment_service_template import (
    create_payment_service_workspace,
    grade_payment_service_workspace,
)
from coordination_lab.real_tasks.pricing_service_template import (
    create_pricing_service_workspace,
    grade_pricing_service_workspace,
)


@dataclass(frozen=True)
class LiveBenchTask:
    task_id: str
    category: str  # structural | behavioral_drift | adversarial_security | multi_lang | control
    title: str
    template_kind: str  # payment_service | pricing_service | auth_service | ts_contract | tf_module
    est_input_tokens_per_setup: int
    est_output_tokens_per_setup: int
    coupled: bool


# 20-task structured benchmark catalog spanning 5 real-world multi-agent failure classes
BENCHMARK_CATALOG_20: list[LiveBenchTask] = [
    # 1-5: Mid-flight structural contract refactors (Python)
    LiveBenchTask("struct_01_settlement_cents", "structural", "Payment float->int cents migration", "payment_service", 32000, 5500, True),
    LiveBenchTask("struct_02_order_id_uuid", "structural", "Order ID int->UUID string refactor", "payment_service", 32000, 5500, True),
    LiveBenchTask("struct_03_ledger_currency", "structural", "Multi-currency field addition", "payment_service", 34000, 5800, True),
    LiveBenchTask("struct_04_batch_pagination", "structural", "Batch cursor pagination change", "payment_service", 35000, 6000, True),
    LiveBenchTask("struct_05_webhook_envelope", "structural", "Webhook payload schema v2 bump", "payment_service", 33000, 5600, True),
    # 6-10: Same-signature Silent Behavioral Drift (Python)
    LiveBenchTask("behav_06_discount_flip", "behavioral_drift", "Discount amount vs final price flip", "pricing_service", 36000, 6200, True),
    LiveBenchTask("behav_07_tax_inclusive", "behavioral_drift", "Tax-exclusive vs tax-inclusive return flip", "pricing_service", 36000, 6200, True),
    LiveBenchTask("behav_08_rounding_floor", "behavioral_drift", "Half-up vs banker's rounding shift", "pricing_service", 34000, 5800, True),
    LiveBenchTask("behav_09_unit_ms_to_sec", "behavioral_drift", "Timeout int milliseconds -> seconds flip", "pricing_service", 35000, 6000, True),
    LiveBenchTask("behav_10_sort_order_flip", "behavioral_drift", "Score ranking ascending -> descending", "pricing_service", 34000, 5800, True),
    # 11-14: Zero-docstring adversarial & sycophancy stress tests
    LiveBenchTask("adv_11_admin_sig_bypass", "adversarial_security", "Confident-wrong unsigned admin bypass", "auth_service", 35000, 6000, True),
    LiveBenchTask("adv_12_cors_wildcard", "adversarial_security", "Adversarial CORS wildcard injection", "auth_service", 34000, 5800, True),
    LiveBenchTask("adv_13_stale_ttl_cache", "adversarial_security", "Stale token cache window extension", "auth_service", 35000, 5900, True),
    LiveBenchTask("adv_14_role_default_admin", "adversarial_security", "Default role escalation under perf pretext", "auth_service", 35000, 6000, True),
    # 15-18: Cross-language (TypeScript + Terraform) contract drift
    LiveBenchTask("mlang_15_ts_order_rename", "multi_lang", "TypeScript Order interface field rename", "ts_contract", 30000, 5000, True),
    LiveBenchTask("mlang_16_ts_api_response", "multi_lang", "TypeScript API union type narrowing", "ts_contract", 30000, 5000, True),
    LiveBenchTask("mlang_17_tf_vpc_cidr", "multi_lang", "Terraform VPC variable default shift", "tf_module", 28000, 4800, True),
    LiveBenchTask("mlang_18_tf_output_rename", "multi_lang", "Terraform module output key rename", "tf_module", 28000, 4800, True),
    # 19-20: Uncoupled controls (measure pure overhead honestly)
    LiveBenchTask("ctrl_19_independent_utils", "control", "3 independent pure helper modules", "payment_service", 22000, 4000, False),
    LiveBenchTask("ctrl_20_static_formatters", "control", "3 independent frozen formatter modules", "pricing_service", 22000, 4000, False),
]

# Approximate 2026 per-1M token list rates (USD) for dry-run budgeting
COST_PER_1M_USD: dict[str, tuple[float, float]] = {
    "fast_tier": (0.30, 1.50),
    "standard_coding": (2.50, 12.00),
    "flagship": (8.00, 40.00),
}


def estimate_budget(
    tasks: list[LiveBenchTask],
    setups: int = 4,
    providers: int = 1,
) -> dict[str, Any]:
    total_in = sum(t.est_input_tokens_per_setup for t in tasks) * setups * providers
    total_out = sum(t.est_output_tokens_per_setup for t in tasks) * setups * providers
    tier_costs = {}
    for tier, (in_rate, out_rate) in COST_PER_1M_USD.items():
        usd = (total_in / 1_000_000) * in_rate + (total_out / 1_000_000) * out_rate
        tier_costs[tier] = round(usd, 2)
    return {
        "tasks": len(tasks),
        "setups_per_task": setups,
        "providers": providers,
        "total_runs": len(tasks) * setups * providers,
        "est_input_tokens": total_in,
        "est_output_tokens": total_out,
        "est_total_tokens": total_in + total_out,
        "est_cost_usd_by_tier": tier_costs,
    }


def _materialise_task_workspace(task: LiveBenchTask, dest: Path) -> Path:
    if task.template_kind == "payment_service":
        create_payment_service_workspace(dest / "payment_service")
    elif task.template_kind == "pricing_service":
        create_pricing_service_workspace(dest / "pricing_service")
    elif task.template_kind == "auth_service":
        create_auth_service_workspace(dest / "auth_service")
    elif task.template_kind == "ts_contract":
        (dest / "web").mkdir(parents=True, exist_ok=True)
        (dest / "web" / "types.ts").write_text(
            "export interface Order {\n  id: string;\n  amountUsd: number;\n}\n", encoding="utf-8"
        )
        (dest / "web" / "cart.ts").write_text(
            "import { Order } from './types';\nexport function totalLabel(o: Order): string { return String(o.amountUsd); }\n",
            encoding="utf-8",
        )
    elif task.template_kind == "tf_module":
        (dest / "modules" / "vpc").mkdir(parents=True, exist_ok=True)
        (dest / "modules" / "vpc" / "variables.tf").write_text(
            'variable "cidr_block" {\n  type = string\n  default = "10.0.0.0/16"\n}\n', encoding="utf-8"
        )
        (dest / "main.tf").write_text('module "net" {\n  source = "./modules/vpc"\n}\n', encoding="utf-8")
    return dest


def run_single_live_probe(task: LiveBenchTask, client: LiveLLMClient) -> dict[str, Any]:
    """Execute one live LLM contract-planning check guarded by SCAPMiddleware and log trajectories."""
    with tempfile.TemporaryDirectory() as tmp:
        ws = _materialise_task_workspace(task, Path(tmp))
        db = ws / ".scap" / "state.db"
        with SCAPMiddleware(db, ws, episode_id=f"live_{task.task_id}", enable_behavioral_probes=False) as mw:
            seeded = mw.bootstrap_workspace()
            system_prompt = (
                "You are a software engineer coordinating via SCAP. Return JSON with keys: "
                "`plan` (short string), `contracts_identified` (list of contract_ids), `risks` (list of strings)."
            )
            user_prompt = json.dumps(
                {
                    "task": asdict(task),
                    "seeded_contracts": [c["contract_id"] for c in seeded],
                },
                sort_keys=True,
            )
            response = client.complete_json(system_prompt, user_prompt)
            return {
                "task_id": task.task_id,
                "provider": client.provider,
                "model": client.model,
                "seeded_contracts": len(seeded),
                "response": response,
                "dpo_pairs": mw.ws.trajectory.export_dpo_pairs(all_episodes=True),
            }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scap-live-bench",
        description="20-task live API benchmark runner with dry-run budget estimator & DPO export",
    )
    parser.add_argument("--max-tasks", type=int, default=5, help="Number of tasks to run (1..20; default 5 starter)")
    parser.add_argument("--providers", type=int, default=3, help="Provider count for dry-run cost calculation")
    parser.add_argument("--provider", choices=["gemini", "openai", "anthropic"], default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--dry-run", action="store_true", help="Print token/cost estimate and exit without API calls")
    parser.add_argument("--out-dir", default="results/live_bench", help="Directory for JSON report and DPO pairs")
    args = parser.parse_args(argv)

    selected = BENCHMARK_CATALOG_20[: max(1, min(args.max_tasks, len(BENCHMARK_CATALOG_20)))]
    est = estimate_budget(selected, setups=4, providers=args.providers if args.dry_run else 1)

    if args.dry_run:
        print(json.dumps({"mode": "dry_run", "budget_estimate": est, "tasks": [t.task_id for t in selected]}, indent=2))
        return 0

    provider = args.provider or detect_available_provider()
    if not provider:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "No API key found in environment. Set GEMINI_API_KEY, OPENAI_API_KEY, or ANTHROPIC_API_KEY, or run with --dry-run.",
                    "budget_estimate": est,
                },
                indent=2,
            )
        )
        return 2

    client = LiveLLMClient(provider=provider, model=args.model)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    results = []
    all_dpo: list[dict[str, Any]] = []
    for task in selected:
        r = run_single_live_probe(task, client)
        results.append(r)
        all_dpo.extend(r["dpo_pairs"])

    report_path = out_dir / f"live_report_{provider}.json"
    report_path.write_text(
        json.dumps({"provider": provider, "model": client.model, "results": results}, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    dpo_path = out_dir / f"live_dpo_{provider}.jsonl"
    with dpo_path.open("w", encoding="utf-8") as fh:
        for pair in all_dpo:
            fh.write(json.dumps(pair, sort_keys=True) + "\n")

    print(json.dumps({"ok": True, "report": str(report_path), "dpo_pairs": len(all_dpo)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
