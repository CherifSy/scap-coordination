"""Tests for Track 3A: 20-task live benchmark catalog, dry-run budget estimator, and DPO training pipeline."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from coordination_lab.bench.live_benchmark import BENCHMARK_CATALOG_20, estimate_budget
from coordination_lab.training.train_dpo import format_dpo_record, load_and_validate_dpo_dataset


class TestLiveBenchAndTraining(unittest.TestCase):
    def test_20_task_catalog_and_budget_estimator(self) -> None:
        self.assertEqual(len(BENCHMARK_CATALOG_20), 20)
        categories = {t.category for t in BENCHMARK_CATALOG_20}
        self.assertEqual(categories, {"structural", "behavioral_drift", "adversarial_security", "multi_lang", "control"})

        est_5 = estimate_budget(BENCHMARK_CATALOG_20[:5], setups=4, providers=3)
        est_20 = estimate_budget(BENCHMARK_CATALOG_20, setups=4, providers=3)
        self.assertEqual(est_5["total_runs"], 60)
        self.assertEqual(est_20["total_runs"], 240)
        self.assertGreater(est_20["est_cost_usd_by_tier"]["standard_coding"], est_5["est_cost_usd_by_tier"]["standard_coding"])

        # Verify CLI --dry-run exits 0 without touching any API key
        proc = subprocess.run(
            [sys.executable, "-m", "coordination_lab.bench.live_benchmark", "--dry-run", "--max-tasks", "5"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mode"], "dry_run")
        self.assertEqual(len(payload["tasks"]), 5)

    def test_dpo_training_formatter_and_dry_run_validation(self) -> None:
        sample = {
            "episode_id": "ep_1",
            "contract_id": "rpc.settlement",
            "prompt": {"agent_id": "producer", "context": "Boundary rpc.settlement", "prior_failure_type": "arbiter_rejected"},
            "chosen": {"action": "commit_contract_delta", "outcome": "clean_commit", "payload": {"version": 2}, "reward": 1.0},
            "rejected": {"action": "commit_contract_delta", "outcome": "arbiter_rejected", "payload": {"version": 1}, "reward": -1.0},
        }
        rec = format_dpo_record(sample)
        self.assertIn("rpc.settlement", rec["prompt"])
        self.assertIn("clean_commit", rec["chosen"])
        self.assertIn("arbiter_rejected", rec["rejected"])

        with tempfile.TemporaryDirectory() as tmp:
            ds_file = Path(tmp) / "pairs.jsonl"
            ds_file.write_text(json.dumps(sample) + "\n", encoding="utf-8")
            loaded = load_and_validate_dpo_dataset(ds_file)
            self.assertEqual(len(loaded), 1)

            proc = subprocess.run(
                [sys.executable, "-m", "coordination_lab.training.train_dpo", "--dataset", str(ds_file), "--dry-run"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0)
            out = json.loads(proc.stdout)
            self.assertTrue(out["ok"])
            self.assertEqual(out["valid_pairs"], 1)


if __name__ == "__main__":
    unittest.main()
