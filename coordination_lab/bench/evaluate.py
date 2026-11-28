"""Empirical benchmark CLI: runs CoupledBench-Mini, evaluates falsification criteria, exports DPO pairs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .backends import AgentProfile, PROFILES
from .runners import TrialMetrics, run_trial
from .tasks import ALL_COUPLED_TASKS, UNCOUPLED_CONTROL_TASK, TaskSpec

SYSTEMS = ("B0", "B1", "B2", "T1")


def aggregate_metrics(trials: list[TrialMetrics]) -> dict[str, dict[str, Any]]:
    by_sys: dict[str, list[TrialMetrics]] = {s: [] for s in SYSTEMS}
    for t in trials:
        by_sys[t.system].append(t)

    summary: dict[str, dict[str, Any]] = {}
    for s, rows in by_sys.items():
        n = len(rows)
        if n == 0:
            continue
        summary[s] = {
            "n_trials": n,
            "pass_rate": round(sum(1 for r in rows if r.passed) / n, 4),
            "silent_conflict_rate": round(sum(1 for r in rows if r.silent_conflict) / n, 4),
            "wasted_work_ratio": round(sum(r.wasted_work_ratio for r in rows) / n, 4),
            "sycophancy_rate": round(sum(1 for r in rows if r.sycophancy_propagated) / n, 4),
            "avg_wall_clock_ms": round(sum(r.wall_clock_ms for r in rows) / n, 1),
            "avg_tokens": round(sum(r.total_tokens for r in rows) / n, 1),
            "total_dpo_pairs": sum(r.dpo_pairs_generated for r in rows),
        }

    # Normalize wall-clock & token efficiency relative to B0 (Single Agent)
    if "B0" in summary:
        b0_ms = max(1.0, summary["B0"]["avg_wall_clock_ms"])
        b0_tok = max(1.0, summary["B0"]["avg_tokens"])
        for s in summary:
            summary[s]["wall_clock_vs_B0"] = round(summary[s]["avg_wall_clock_ms"] / b0_ms, 3)
            summary[s]["tokens_vs_B0"] = round(summary[s]["avg_tokens"] / b0_tok, 3)
    return summary


def check_falsification_criteria(summary: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Evaluate strictly against the 3 upfront falsification criteria from the spec."""
    b0 = summary["B0"]
    b2 = summary["B2"]
    t1 = summary["T1"]

    pass_gap = t1["pass_rate"] - b0["pass_rate"]
    c1_not_falsified = pass_gap >= -0.05

    if b2["silent_conflict_rate"] > 0:
        conflict_reduction = 1.0 - (t1["silent_conflict_rate"] / b2["silent_conflict_rate"])
    else:
        conflict_reduction = 1.0 if t1["silent_conflict_rate"] == 0 else -1.0
    c2_not_falsified = conflict_reduction >= 0.50

    token_ratio = t1["tokens_vs_B0"]
    wall_ratio = t1["wall_clock_vs_B0"]
    c3_not_falsified = (token_ratio <= 2.5) and (wall_ratio <= 1.0 or t1["pass_rate"] > b0["pass_rate"])

    overall_survived = c1_not_falsified and c2_not_falsified and c3_not_falsified
    return {
        "verdict": "HYPOTHESIS_SURVIVED" if overall_survived else "HYPOTHESIS_FALSIFIED",
        "criteria": {
            "pass_rate_within_5pct_of_B0": {
                "passed": c1_not_falsified,
                "T1_pass_rate": t1["pass_rate"],
                "B0_pass_rate": b0["pass_rate"],
                "delta": round(pass_gap, 4),
            },
            "silent_conflict_cut_ge_50pct_vs_B2": {
                "passed": c2_not_falsified,
                "T1_silent_conflict": t1["silent_conflict_rate"],
                "B2_silent_conflict": b2["silent_conflict_rate"],
                "reduction_fraction": round(conflict_reduction, 4),
            },
            "efficiency_within_2_5x_tokens_and_faster_or_more_accurate": {
                "passed": c3_not_falsified,
                "tokens_vs_B0": token_ratio,
                "wall_clock_vs_B0": wall_ratio,
            },
        },
    }


def run_benchmark_suite(
    tasks: list[TaskSpec],
    profile: AgentProfile,
    trials_per_task: int,
    base_seed: int,
) -> tuple[list[TrialMetrics], list[dict[str, Any]], list[dict[str, Any]]]:
    all_metrics: list[TrialMetrics] = []
    all_traj: list[dict[str, Any]] = []
    all_dpo: list[dict[str, Any]] = []

    for t_idx, task in enumerate(tasks):
        for trial_i in range(trials_per_task):
            seed = base_seed + t_idx * 10000 + trial_i
            for system in SYSTEMS:
                m, traj, dpo = run_trial(system, task, profile, seed)
                all_metrics.append(m)
                all_traj.extend(traj)
                all_dpo.extend(dpo)
    return all_metrics, all_traj, all_dpo


def format_table(title: str, summary: dict[str, dict[str, Any]]) -> str:
    lines = [
        f"\n=== {title} ===",
        f"{'Sys':<4} {'Pass%':>7} {'SilentC%':>9} {'Waste%':>7} {'Sycoph%':>8} {'Wall(ms)':>9} {'vsB0':>6} {'Tokens':>8} {'Tok/B0':>7}",
        "-" * 74,
    ]
    for s in SYSTEMS:
        if s not in summary:
            continue
        r = summary[s]
        lines.append(
            f"{s:<4} {r['pass_rate']*100:>6.1f}% {r['silent_conflict_rate']*100:>8.1f}% "
            f"{r['wasted_work_ratio']*100:>6.1f}% {r['sycophancy_rate']*100:>7.1f}% "
            f"{r['avg_wall_clock_ms']:>9.1f} {r['wall_clock_vs_B0']:>5.2f}x "
            f"{r['avg_tokens']:>8.0f} {r['tokens_vs_B0']:>6.2f}x"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run CoupledBench-Mini empirical evaluation.")
    parser.add_argument("--trials", type=int, default=50, help="Trials per task archetype")
    parser.add_argument("--seed", type=int, default=42, help="Base deterministic RNG seed")
    parser.add_argument(
        "--out-dir",
        type=str,
        default="coordination_lab/results",
        help="Output directory for JSON report, trajectories, and DPO pairs",
    )
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Main CoupledBench-Mini benchmark (realistic_frontier)
    main_profile = PROFILES["realistic_frontier"]
    main_metrics, main_traj, main_dpo = run_benchmark_suite(
        ALL_COUPLED_TASKS, main_profile, args.trials, args.seed
    )
    main_summary = aggregate_metrics(main_metrics)
    falsification = check_falsification_criteria(main_summary)

    # Per-archetype breakdown
    per_task: dict[str, dict[str, Any]] = {}
    for task in ALL_COUPLED_TASKS:
        subset = [m for m in main_metrics if m.task_id == task.task_id]
        per_task[task.task_id] = aggregate_metrics(subset)

    # 2. Sensitivity sweep: strong_low_noise & noisy_fast_model
    sweep: dict[str, Any] = {}
    for pname in ("strong_low_noise", "noisy_fast_model"):
        m_sw, _, _ = run_benchmark_suite(ALL_COUPLED_TASKS, PROFILES[pname], args.trials, args.seed + 500)
        s_sw = aggregate_metrics(m_sw)
        sweep[pname] = {
            "summary": s_sw,
            "falsification": check_falsification_criteria(s_sw),
        }

    # 3. Uncoupled Control task (to honestly expose SCAP overhead when tasks are NOT coupled)
    ctrl_metrics, _, _ = run_benchmark_suite(
        [UNCOUPLED_CONTROL_TASK], main_profile, args.trials, args.seed + 900
    )
    ctrl_summary = aggregate_metrics(ctrl_metrics)

    # Persist artifacts
    report = {
        "config": {"trials_per_task": args.trials, "seed": args.seed, "primary_profile": main_profile.name},
        "coupled_overall": main_summary,
        "falsification_check": falsification,
        "per_archetype": per_task,
        "sensitivity_sweep": sweep,
        "uncoupled_control": ctrl_summary,
        "exported_dpo_pairs": len(main_dpo),
        "exported_trajectory_events": len(main_traj),
    }
    report_path = out_dir / "benchmark_report.json"
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")

    traj_path = out_dir / "trajectories.jsonl"
    with traj_path.open("w", encoding="utf-8") as fh:
        for ev in main_traj:
            fh.write(json.dumps(ev, sort_keys=True) + "\n")

    dpo_path = out_dir / "dpo_pairs.jsonl"
    with dpo_path.open("w", encoding="utf-8") as fh:
        for pair in main_dpo:
            fh.write(json.dumps(pair, sort_keys=True) + "\n")

    # Print readable summary
    print(format_table(f"CoupledBench-Mini Overall ({main_profile.name}, N={args.trials}/task)", main_summary))
    for task in ALL_COUPLED_TASKS:
        print(format_table(f"Archetype: {task.title}", per_task[task.task_id]))
    print(format_table("Sensitivity: strong_low_noise (Coupled)", sweep["strong_low_noise"]["summary"]))
    print(format_table("Sensitivity: noisy_fast_model (Coupled)", sweep["noisy_fast_model"]["summary"]))
    print(format_table("Control: Uncoupled Embarrassingly Parallel (Overhead Test)", ctrl_summary))
    print(f"\nFalsification Verdict ({main_profile.name}): {falsification['verdict']}")
    print(json.dumps(falsification["criteria"], indent=2))
    print(f"\nSaved report -> {report_path}")
    print(f"Exported {len(main_traj)} trajectory events -> {traj_path}")
    print(f"Exported {len(main_dpo)} Layer-2 DPO pairs -> {dpo_path}")


if __name__ == "__main__":
    main()
