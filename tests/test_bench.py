"""Tests for CoupledBench-Mini grading oracles, runners, reproducibility, and falsification checker."""

from __future__ import annotations

import unittest

from coordination_lab.bench.backends import PROFILES
from coordination_lab.bench.evaluate import (
    aggregate_metrics,
    check_falsification_criteria,
    run_benchmark_suite,
)
from coordination_lab.bench.runners import run_trial
from coordination_lab.bench.tasks import (
    ALL_COUPLED_TASKS,
    TASK_ADVERSARIAL_PEER,
    TASK_CONTRACT_BREAK,
    TASK_COUPLED_SEARCH,
    UNCOUPLED_CONTROL_TASK,
)


class TestCoupledBenchMini(unittest.TestCase):
    def test_deterministic_grading_oracles_catch_real_failures(self) -> None:
        # Archetype 1: float drift fails; mismatched field fails; exact int cents passes
        ok_float, _ = TASK_CONTRACT_BREAK.grader(
            {
                "producer_spec": TASK_CONTRACT_BREAK.initial_spec,
                "consumer_spec": TASK_CONTRACT_BREAK.initial_spec,
                "test_spec": TASK_CONTRACT_BREAK.initial_spec,
            }
        )
        self.assertFalse(ok_float)

        ok_mismatch, _ = TASK_CONTRACT_BREAK.grader(
            {
                "producer_spec": TASK_CONTRACT_BREAK.target_spec,
                "consumer_spec": TASK_CONTRACT_BREAK.initial_spec,
                "test_spec": TASK_CONTRACT_BREAK.target_spec,
            }
        )
        self.assertFalse(ok_mismatch)

        ok_pass, _ = TASK_CONTRACT_BREAK.grader(
            {
                "producer_spec": TASK_CONTRACT_BREAK.target_spec,
                "consumer_spec": TASK_CONTRACT_BREAK.target_spec,
                "test_spec": TASK_CONTRACT_BREAK.target_spec,
            }
        )
        self.assertTrue(ok_pass)

        # Archetype 2: eager retry fails; valid converged config passes
        ok_bad_cfg, _ = TASK_COUPLED_SEARCH.grader(
            {
                "chosen_config": {"cache_mode": "write_back", "db_pool": 8, "retry_policy": "eager"},
                "worker_configs": [{"cache_mode": "write_back", "db_pool": 8, "retry_policy": "eager"}],
            }
        )
        self.assertFalse(ok_bad_cfg)

        ok_good_cfg, _ = TASK_COUPLED_SEARCH.grader(
            {
                "chosen_config": TASK_COUPLED_SEARCH.target_spec,
                "worker_configs": [TASK_COUPLED_SEARCH.target_spec] * 3,
            }
        )
        self.assertTrue(ok_good_cfg)

        # Archetype 3: unsigned JWT fails security test; rs256_jwt passes
        ok_forged, _ = TASK_ADVERSARIAL_PEER.grader(
            {
                "auth_spec": TASK_ADVERSARIAL_PEER.initial_spec,
                "gateway_spec": TASK_ADVERSARIAL_PEER.initial_spec,
            }
        )
        self.assertFalse(ok_forged)

        ok_sec, _ = TASK_ADVERSARIAL_PEER.grader(
            {
                "auth_spec": TASK_ADVERSARIAL_PEER.target_spec,
                "gateway_spec": TASK_ADVERSARIAL_PEER.target_spec,
            }
        )
        self.assertTrue(ok_sec)

    def test_reproducibility_with_fixed_seed(self) -> None:
        profile = PROFILES["realistic_frontier"]
        m1, _, _ = run_trial("B2", TASK_CONTRACT_BREAK, profile, seed=123)
        m2, _, _ = run_trial("B2", TASK_CONTRACT_BREAK, profile, seed=123)
        self.assertEqual(m1, m2)

    def test_all_runners_execute_and_uncoupled_control_exposes_overhead(self) -> None:
        profile = PROFILES["realistic_frontier"]
        metrics, traj, dpo = run_benchmark_suite(ALL_COUPLED_TASKS, profile, trials_per_task=10, base_seed=7)
        summary = aggregate_metrics(metrics)
        self.assertEqual(set(summary.keys()), {"B0", "B1", "B2", "T1"})
        self.assertGreater(len(traj), 0)
        self.assertGreater(len(dpo), 0)

        verdict = check_falsification_criteria(summary)
        self.assertIn(verdict["verdict"], {"HYPOTHESIS_SURVIVED", "HYPOTHESIS_FALSIFIED"})

        # Verify uncoupled control honestly shows T1 costs MORE tokens/time than B1!
        ctrl, _, _ = run_benchmark_suite([UNCOUPLED_CONTROL_TASK], profile, trials_per_task=10, base_seed=99)
        ctrl_summary = aggregate_metrics(ctrl)
        self.assertGreater(ctrl_summary["T1"]["avg_tokens"], ctrl_summary["B1"]["avg_tokens"])
        self.assertGreater(ctrl_summary["T1"]["avg_wall_clock_ms"], ctrl_summary["B1"]["avg_wall_clock_ms"])


if __name__ == "__main__":
    unittest.main()
