import json
from pathlib import Path
import sys
import tempfile
import unittest

from scripts.scap_acceptance_matrix import CASES, evaluate, main, nearest_rank_p95


class SyntheticAcceptanceTests(unittest.TestCase):
    def test_oracles_and_revisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in CASES:
                with self.subTest(case=name):
                    report = evaluate(Path(tmp) / name, name)
                    self.assertEqual(report['oracle_status'], 'PASS')
                    self.assertNotEqual(report['base_sha'], report['head_sha'])
                    self.assertEqual(report['candidate_smoke'], 'NOT_RUN')
                    self.assertEqual(report['candidate_semantic_verdict'], 'NOT_GRADED')

    def fake(self, code):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        script = root / 'candidate.py'
        script.write_text(code, encoding='utf-8')
        return root / 'repo', [sys.executable, str(script)]

    def test_valid_cli_smoke_does_not_claim_semantic_proof(self):
        root, command = self.fake('print(\'{"verdict":"INDETERMINATE"}\')')
        report = evaluate(root, 'same_signature_violation', command, warm_runs=2)
        self.assertEqual(report['candidate_smoke'], 'PASS')
        self.assertEqual(report['candidate_semantic_verdict'], 'NOT_GRADED')
        self.assertEqual(report['warm_samples'], 2)
        self.assertEqual(report['changed_files'], [])

    def test_nonzero_or_invalid_json_fails_and_stops(self):
        for code in ('raise SystemExit(1)', 'print("not json")', 'print("[]")'):
            with self.subTest(code=code):
                root, command = self.fake(code)
                result = evaluate(root, 'benign_refactor', command, warm_runs=2)
                self.assertEqual(result['candidate_smoke'], 'FAIL')
                self.assertEqual(result['warm'], [])

    def test_import_and_configuration_mutation_fail(self):
        root, command = self.fake('import pathlib\n'
                                  'pathlib.Path("SCAP_IMPORT_MARKER").write_text("bad")\n'
                                  'pathlib.Path(".claude/settings.json").write_text("{}")\n'
                                  'print("{}")')
        report = evaluate(root, 'same_signature_violation', command)
        self.assertEqual(report['candidate_smoke'], 'FAIL')
        self.assertTrue(report['import_marker_seen'])
        self.assertIn('.claude/settings.json', report['changed_files'])

    def test_timeout_fails_and_stops(self):
        root, command = self.fake('import time; time.sleep(3)')
        report = evaluate(root, 'benign_refactor', command, timeout=.3)
        self.assertEqual(report['candidate_smoke'], 'FAIL')
        self.assertEqual(report['cold']['status'], 'TIMEOUT')
        self.assertEqual(report['warm'], [])

    def test_output_exclusive_and_p95(self):
        self.assertIsNone(nearest_rank_p95([]))
        self.assertEqual(nearest_rank_p95(list(range(1, 101))), 95)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'report.json'
            args = ['--case', 'benign_refactor', '--output', str(path)]
            self.assertEqual(main(args), 0)
            self.assertEqual(json.loads(path.read_text())['results'][0]['oracle_status'], 'PASS')
            with self.assertRaises(SystemExit):
                main(args)


if __name__ == '__main__':
    unittest.main()
