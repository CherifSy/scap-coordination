"""Evidence-qualified CooperBench pair evaluation and metric aggregation."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import shlex
import statistics
import subprocess
from typing import Any

DATASET_REVISION = "63b9d44d9f39a02fccf5bf0052db48a917a011fd"
MODES = ("single", "naive_parallel", "scap")
# Official flash pairs, Python-targeted repositories, round-robin across tasks.
CATALOG = (
    ("dottxt_ai_outlines_task", 1655, 6, 7),
    ("dottxt_ai_outlines_task", 1706, 4, 6),
    ("dspy_task", 8394, 3, 4),
    ("huggingface_datasets_task", 3997, 2, 4),
    ("huggingface_datasets_task", 6252, 4, 6),
    ("llama_index_task", 18813, 1, 5),
    ("pallets_click_task", 2068, 1, 6),
    ("pallets_click_task", 2800, 1, 3),
    ("pallets_click_task", 2956, 1, 8),
    ("pallets_jinja_task", 1465, 2, 3),
    ("pallets_jinja_task", 1559, 1, 8),
    ("pallets_jinja_task", 1621, 1, 6),
    ("pillow_task", 25, 1, 5),
    ("pillow_task", 68, 1, 5),
    ("pillow_task", 290, 2, 3),
    ("samuelcolvin_dirty_equals_task", 43, 2, 3),
    ("dottxt_ai_outlines_task", 1655, 7, 10),
    ("dottxt_ai_outlines_task", 1706, 5, 8),
    ("dspy_task", 8394, 3, 5),
    ("llama_index_task", 18813, 2, 5),
    ("pallets_click_task", 2068, 2, 10),
    ("pallets_click_task", 2800, 1, 7),
    ("pallets_jinja_task", 1465, 2, 6),
    ("pallets_jinja_task", 1559, 4, 8),
    ("pallets_jinja_task", 1621, 2, 9),
    ("pillow_task", 25, 2, 3),
    ("pillow_task", 290, 3, 5),
    ("samuelcolvin_dirty_equals_task", 43, 3, 7),
    ("pallets_click_task", 2068, 5, 7),
    ("pallets_click_task", 2800, 2, 7),
    ("pallets_jinja_task", 1559, 4, 10),
    ("pallets_jinja_task", 1621, 3, 5),
    ("pillow_task", 290, 4, 5),
    ("pallets_click_task", 2068, 5, 11),
    ("pallets_click_task", 2800, 6, 7),
    ("pallets_jinja_task", 1559, 6, 9),
    ("pallets_jinja_task", 1621, 4, 5),
    ("pallets_click_task", 2068, 6, 7),
    ("pallets_jinja_task", 1621, 4, 10),
    ("pallets_click_task", 2068, 7, 10),
    ("pallets_jinja_task", 1621, 6, 7),
)


def select_cases(max_tasks: int) -> list[dict[str, Any]]:
    if not 1 <= max_tasks <= len(CATALOG):
        raise ValueError(f"max-tasks must be in 1..{len(CATALOG)}")
    return [
        {
            "task_id": f"{repo}/task{task}/feature{a}+feature{b}",
            "dataset_repo": repo,
            "upstream_task_id": task,
            "features": [f"feature{a}", f"feature{b}"],
            "dataset_revision": DATASET_REVISION,
        }
        for repo, task, a, b in CATALOG[:max_tasks]
    ]


def _count(value: Any, name: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def _bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a boolean")
    return value


def _ids(value: Any, name: str) -> set[str]:
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value):
        raise ValueError(f"{name} must contain nonempty string IDs")
    if len(value) != len(set(value)):
        raise ValueError(f"{name} contains duplicate IDs")
    return set(value)


def make_record(case: dict[str, Any], mode: str, evidence: dict[str, Any]) -> dict[str, Any]:
    """Convert raw, independently measured runner evidence; never impute zero."""
    if mode not in MODES:
        raise ValueError("unknown mode")
    if evidence["task_id"] != case["task_id"] or evidence["mode"] != mode:
        raise ValueError("runner response identity mismatch")
    clean = _bool(evidence["clean_merge"], "clean_merge")
    passed = _bool(evidence["official_tests_passed"], "official_tests_passed")
    if passed and not clean:
        raise ValueError("cannot pass integrated tests without clean integration")
    modified = _ids(evidence["modified_functions"], "modified_functions")
    probed = _ids(evidence["probed_functions"], "probed_functions")
    # Probe observations may include unchanged dependencies; count only modified functions.
    alerts = _ids(evidence["drift_alert_ids"], "drift_alert_ids")
    blocks = evidence["blocks"]
    if not isinstance(blocks, list):
        raise ValueError("blocks must be a list")
    block_ids = _ids([b["block_id"] for b in blocks], "block IDs")
    verdicts = [b["official_tests_passed"] for b in blocks]
    if any(v is not None and type(v) is not bool for v in verdicts):
        raise ValueError("block oracle must be true, false, or null")
    latencies = evidence["probe_latencies_ms"]
    if not isinstance(latencies, list) or any(
        type(x) not in (int, float) or not math.isfinite(x) or x < 0 for x in latencies
    ):
        raise ValueError("invalid probe latency samples")
    if probed and not latencies:
        raise ValueError("probed functions require latency observations")
    if mode != "scap" and (probed or alerts or blocks or latencies):
        raise ValueError("control arm contains SCAP interventions")
    usage = evidence["token_usage"]
    input_tokens = _count(usage["input_tokens"], "input_tokens")
    output_tokens = _count(usage["output_tokens"], "output_tokens")
    return {
        "schema_version": 1,
        "task_id": case["task_id"],
        "dataset_revision": case["dataset_revision"],
        "mode": mode,
        "clean_merge": clean,
        "official_tests_passed": passed,
        "modified_functions_total": len(modified),
        "probed_functions_count": len(modified & probed),
        "drift_alerts_fired": len(alerts),
        "false_positive_blocks": sum(v is True for v in verdicts),
        "total_blocks": len(block_ids),
        "adjudicated_blocks": sum(v is not None for v in verdicts),
        "median_probe_latency_ms": statistics.median(latencies) if latencies else None,
        "total_tokens": input_tokens + output_tokens,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }


def _ratio(n: int, d: int) -> float | None:
    return 100.0 * n / d if d else None


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Only compare complete, matched cases; reject duplicate or incomplete rows."""
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for r in records:
        task = grouped.setdefault(r["task_id"], {})
        if r["mode"] not in MODES or r["mode"] in task:
            raise ValueError("unknown or duplicate task/mode")
        task[r["mode"]] = r
    if not grouped or any(set(t) != set(MODES) for t in grouped.values()):
        raise ValueError("summary requires complete matched cases")
    modes = {}
    for mode in MODES:
        rows = [t[mode] for t in grouped.values()]
        total_blocks = sum(r["total_blocks"] for r in rows)
        adjudicated = sum(r["adjudicated_blocks"] for r in rows)
        modes[mode] = {
            "pass_rate_pct": _ratio(sum(r["official_tests_passed"] for r in rows), len(rows)),
            "clean_merge_pct": _ratio(sum(r["clean_merge"] for r in rows), len(rows)),
            "purity_coverage_pct": _ratio(
                sum(r["probed_functions_count"] for r in rows),
                sum(r["modified_functions_total"] for r in rows),
            ),
            "false_positive_rate_pct": _ratio(sum(r["false_positive_blocks"] for r in rows), adjudicated)
                if adjudicated == total_blocks else None,
            "unadjudicated_blocks": total_blocks - adjudicated,
            "total_tokens": sum(r["total_tokens"] for r in rows),
        }
    naive, scap = modes["naive_parallel"], modes["scap"]
    return {
        "cases": len(grouped),
        "modes": modes,
        "net_pass_rate_lift_pp": scap["pass_rate_pct"] - naive["pass_rate_pct"],
        "token_overhead_pct": _ratio(scap["total_tokens"] - naive["total_tokens"], naive["total_tokens"]),
    }


def print_summary(summary: dict[str, Any]) -> None:
    def fmt(x: float | None) -> str:
        return "N/A" if x is None else f"{x:.2f}%"
    print("mode | pass rate | clean merge | purity coverage | false-positive blocks | tokens")
    for mode, row in summary["modes"].items():
        print(f"{mode} | {fmt(row['pass_rate_pct'])} | {fmt(row['clean_merge_pct'])} | "
              f"{fmt(row['purity_coverage_pct'])} | {fmt(row['false_positive_rate_pct'])} | {row['total_tokens']}")
    print(f"SCAP net pass-rate lift: {summary['net_pass_rate_lift_pp']:+.2f} pp")
    print(f"SCAP token overhead: {fmt(summary['token_overhead_pct'])}")
    print(f"Unadjudicated SCAP blocks: {summary['modes']['scap']['unadjudicated_blocks']}")


def estimate(cases: list[dict[str, Any]], input_tokens: int, output_tokens: int,
             input_price: float, output_price: float) -> dict[str, Any]:
    # One joint single-agent run plus two agents in each parallel arm.
    runs = len(cases) * 5
    return {
        "mode": "dry_run",
        "dataset_revision": DATASET_REVISION,
        "feature_pairs": len(cases),
        "distinct_upstream_tasks": len({(c["dataset_repo"], c["upstream_task_id"]) for c in cases}),
        "matched_mode_runs": len(cases) * 3,
        "planned_agent_runs": runs,
        "assumed_input_tokens_per_agent": input_tokens,
        "assumed_output_tokens_per_agent": output_tokens,
        "estimated_input_tokens": runs * input_tokens,
        "estimated_output_tokens": runs * output_tokens,
        "estimated_total_tokens": runs * (input_tokens + output_tokens),
        "assumed_input_usd_per_million": input_price,
        "assumed_output_usd_per_million": output_price,
        "estimated_cost_usd": round(runs * (input_tokens * input_price + output_tokens * output_price) / 1_000_000, 4),
        "note": "Planning assumptions only; excludes retries, extra referee calls, and infrastructure.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run matched CooperBench feature-pair evaluations")
    parser.add_argument("--max-tasks", type=int, default=30, help="Number of official feature pairs (not unique upstream tasks)")
    parser.add_argument("--output-jsonl", type=Path, default=Path("docs/cooperbench_30_results.jsonl"))
    parser.add_argument("--dry-run", action="store_true", help="Estimate costs without starting agents or writing files")
    parser.add_argument("--runner", help="External runner command; receives one JSON request on stdin and emits one evidence JSON object")
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument("--input-tokens", type=int, default=20000)
    parser.add_argument("--output-tokens", type=int, default=5000)
    parser.add_argument("--input-price", type=float, default=1.0, help="Assumed USD per million input tokens")
    parser.add_argument("--output-price", type=float, default=4.0, help="Assumed USD per million output tokens")
    args = parser.parse_args(argv)
    try:
        cases = select_cases(args.max_tasks)
        _count(args.input_tokens, "input-tokens")
        _count(args.output_tokens, "output-tokens")
        if any(not math.isfinite(x) or x < 0 for x in (args.input_price, args.output_price)) or not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("invalid price or timeout")
    except ValueError as exc:
        parser.error(str(exc))
    if args.dry_run:
        print(json.dumps(estimate(cases, args.input_tokens, args.output_tokens, args.input_price, args.output_price), indent=2))
        return 0
    if not args.runner:
        parser.error("live evaluation requires --runner; no real agent backend is bundled")
    command = shlex.split(args.runner)
    if not command:
        parser.error("runner command is empty")
    records = []
    args.output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation preserves existing benchmark evidence. Flush completed rows.
    with args.output_jsonl.open("x", encoding="utf-8") as out:
        for case in cases:
            for mode in MODES:
                request = {**case, "mode": mode}
                proc = subprocess.run(command, input=json.dumps(request), text=True,
                                      capture_output=True, check=True, timeout=args.timeout)
                record = make_record(case, mode, json.loads(proc.stdout))
                out.write(json.dumps(record, sort_keys=True, allow_nan=False) + "\n")
                out.flush()
                records.append(record)
    print_summary(summarize(records))
    return 0
