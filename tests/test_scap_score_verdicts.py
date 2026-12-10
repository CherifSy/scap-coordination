import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("scap_score_verdicts", Path(__file__).parents[1] / "scripts/scap_score_verdicts.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def fixtures():
    cases = [dict(case_id=k, category=c, expected_verdict=v, expected_blocked=b, fixture_sha256="a"*64, oracle_sha256="b"*64)
             for k, c, v, b in [("pure", "pure", "CONTRACT_VIOLATION", True), ("stateful", "stateful", "CONTRACT_VIOLATION", True), ("benign", "pure", "COMPATIBLE_ON_OBSERVED_CASES", False), ("unknown", "unavailable", "INDETERMINATE", False)]]
    observations = [dict(case_id=r["case_id"], fixture_sha256=r["fixture_sha256"], oracle_sha256=r["oracle_sha256"], evidence_sha256="c"*64, verdict=r["expected_verdict"], blocked=r["expected_blocked"]) for r in cases]
    return dict(schema="scap.verdict-manifest.v1", cases=cases), dict(schema="scap.reviewed-verdicts.v1", candidate_sha="d"*40, cases=observations)


class ScoreTests(unittest.TestCase):
    def test_correct(self):
        a, b = fixtures()
        r = m.score(a, b)
        self.assertEqual(r["overall"]["verdict_accuracy_all_cases"]["rate"], 1)
        self.assertEqual(r["by_category"]["stateful"]["graded"], 1)

    def test_missing_counts_against_coverage(self):
        a, b = fixtures()
        b["cases"].pop(1)
        r = m.score(a, b)["overall"]
        self.assertEqual(r["not_run"], 1)
        self.assertEqual(r["violation_detection_all_cases"]["rate"], .5)
        self.assertEqual(r["unassessed_required_blocks"], 1)

    def test_false_block_and_missed_block(self):
        a, b = fixtures()
        b["cases"][0]["blocked"] = False
        b["cases"][2]["blocked"] = True
        r = m.score(a, b)["overall"]
        self.assertEqual(r["missed_required_blocks"], 1)
        self.assertEqual(r["false_block_rate_graded_nonblocking"]["rate"], .5)

    def test_unavailable_not_false_success(self):
        a, b = fixtures()
        b["cases"][-1]["verdict"] = "COMPATIBLE_ON_OBSERVED_CASES"
        self.assertFalse(m.score(a, b)["cases"][-1]["verdict_correct"])

    def test_binding_and_invalid_record(self):
        a, b = fixtures()
        for field, value in [("fixture_sha256", "e"*64), ("oracle_sha256", "e"*64), ("evidence_sha256", "bad"), ("blocked", 1), ("verdict", "PASS")]:
            with self.subTest(field=field):
                bad = copy.deepcopy(b)
                bad["cases"][0][field] = value
                with self.assertRaises(ValueError):
                    m.score(a, bad)

    def test_duplicate_and_unknown(self):
        a, b = fixtures()
        b["cases"].append(b["cases"][0])
        with self.assertRaises(ValueError):
            m.score(a, b)
        b["cases"][-1] = dict(b["cases"][0], case_id="extra")
        with self.assertRaises(ValueError):
            m.score(a, b)

    def test_invalid_block_policy(self):
        a, b = fixtures()
        a["cases"][-1]["expected_blocked"] = True
        with self.assertRaises(ValueError):
            m.score(a, b)

    def test_no_observations_not_success(self):
        a, b = fixtures()
        b["cases"] = []
        r = m.score(a, b)["overall"]
        self.assertEqual(r["graded"], 0)
        self.assertIsNone(r["false_block_rate_graded_nonblocking"]["rate"])
        self.assertEqual(r["verdict_accuracy_all_cases"]["rate"], 0)


if __name__ == "__main__":
    unittest.main()
