"""Regression tests for evidence validation, dry-run planning and matched metrics."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from coordination_lab.benchmarks.cooperbench_metrics import (
    MODES, estimate, main, make_record, select_cases, summarize,
)


def evidence(case, mode, passed=True):
    scap = mode == "scap"
    return {
        "task_id": case["task_id"], "mode": mode,
        "clean_merge": True, "official_tests_passed": passed,
        "modified_functions": ["a.py:f", "a.py:g"],
        "probed_functions": ["a.py:f", "b.py:h"] if scap else [],
        "drift_alert_ids": ["alert-1"] if scap else [],
        "blocks": [{"block_id": "b1", "official_tests_passed": True},
                   {"block_id": "b2", "official_tests_passed": False}] if scap else [],
        "probe_latencies_ms": [1.0, 3.0] if scap else [],
        "token_usage": {"input_tokens": 120 if scap else 80, "output_tokens": 20},
    }


class CooperBenchMetricsTests(unittest.TestCase):
    def test_schema_and_exact_coverage(self):
        case = select_cases(1)[0]
        row = make_record(case, "scap", evidence(case, "scap"))
        required = {"task_id", "mode", "clean_merge", "official_tests_passed",
                    "modified_functions_total", "probed_functions_count", "drift_alerts_fired",
                    "false_positive_blocks", "median_probe_latency_ms", "total_tokens"}
        self.assertTrue(required <= row.keys())
        self.assertEqual(json.loads(json.dumps(row)), row)
        self.assertEqual(row["modified_functions_total"], 2)
        self.assertEqual(row["probed_functions_count"], 1)
        self.assertEqual(row["median_probe_latency_ms"], 2.0)
        self.assertEqual(row["false_positive_blocks"], 1)
        self.assertEqual(row["total_tokens"], 140)

    def test_matched_aggregation(self):
        case = select_cases(1)[0]
        rows = [make_record(case, m, evidence(case, m, m != "naive_parallel")) for m in MODES]
        summary = summarize(rows)
        self.assertEqual(summary["net_pass_rate_lift_pp"], 100)
        self.assertEqual(summary["token_overhead_pct"], 40)
        self.assertEqual(summary["modes"]["scap"]["purity_coverage_pct"], 50)
        self.assertEqual(summary["modes"]["scap"]["false_positive_rate_pct"], 50)
        self.assertIsNone(summary["modes"]["single"]["false_positive_rate_pct"])
        with self.assertRaises(ValueError):
            summarize(rows[:-1])
        with self.assertRaises(ValueError):
            summarize(rows + rows[:1])

    def test_unknown_oracle_and_invalid_evidence(self):
        case = select_cases(1)[0]
        e = evidence(case, "scap")
        e["blocks"][0]["official_tests_passed"] = None
        rows = [make_record(case, m, e if m == "scap" else evidence(case, m)) for m in MODES]
        self.assertIsNone(summarize(rows)["modes"]["scap"]["false_positive_rate_pct"])
        e["token_usage"]["input_tokens"] = -1
        with self.assertRaises(ValueError):
            make_record(case, "scap", e)

    def test_dry_run_no_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "results.jsonl"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main(["--dry-run", "--max-tasks", "25", "--output-jsonl", str(target)]), 0)
            plan = json.loads(stdout.getvalue())
            self.assertEqual(plan["feature_pairs"], 25)
            self.assertEqual(plan["matched_mode_runs"], 75)
            self.assertEqual(plan["planned_agent_runs"], 125)
            self.assertEqual(plan["estimated_cost_usd"], 5.0)
            self.assertFalse(target.exists())
        self.assertEqual(len({c["task_id"] for c in select_cases(30)}), 30)
