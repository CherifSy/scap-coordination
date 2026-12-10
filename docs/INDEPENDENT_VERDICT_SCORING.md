# Independent behavioral verdict scoring

This is a companion to the independent acceptance matrix. It measures supplied, independently reviewed records; it does not execute SCAP, validate signatures, resolve evidence hashes to real artifacts, or establish evidence authenticity. A score is not a release decision.

## Workflow

1. Freeze the exact candidate revision and package artifact hash in the run ledger.
2. Before candidate execution, define a case manifest with schema `scap.verdict-manifest.v1` and a nonempty `cases` array. Each case has a unique case_id, category (pure, stateful, policy, unavailable, other), expected_verdict (one of the five compatibility states), expected_blocked (boolean), fixture_sha256 and oracle_sha256 (lowercase 64 hex). Hash the reviewed canonical fixture bundle including base/head and policy; hash the independent oracle. Never use a candidate-generated expectation.
3. Run the candidate only in an approved isolated environment. Retain actual output, configuration, exit status, candidate SHA, fixture and oracle bytes. A separate reviewer must check the result and normalize the verdict and actual compatibility blocking (not unrelated infrastructure failures).
4. Create observations with schema `scap.reviewed-verdicts.v1`, candidate_sha (exact lowercase 40- or 64-hex Git object ID), and cases. Each observation must supply case_id, matching fixture_sha256 and oracle_sha256, evidence_sha256 (actual reviewed evidence bundle digest), verdict and blocked (boolean). Omit unexecuted/unreviewed cases; they will count as NOT_RUN. Do not populate with expected results. Keep the original artifacts for independent review.
5. Run:

    python scripts/scap_score_verdicts.py --manifest manifest.json --observations reviewed.json --output score.json

Exit 0 means all manifest rows have supplied matching verdict and blocking expectations, NOT that evidence authenticity or runtime safety was proven. Exit 1 means mismatch or unassessed case; input errors exit 2. Output is exclusive-create and includes input file hashes.

Metrics report denominators, missing cases, all-case and graded-only verdict accuracy, violation detection across all expected violations, false-block rate on reviewed nonblocking cases, missed and unassessed required blocks, and category breakdowns. Null means no denominator. An unavailable case can be correctly INDETERMINATE; missing cases are not successful. Block mode can expect a block only on CONTRACT_VIOLATION; protected CI infrastructure failures are separate. Do not present graded-only rates without coverage.

## Pilot design

Use matched benign and seeded-regression variants, plus naturally occurring regressions when discovered. Start with arithmetic, policy decisions, and actual disposable SQLite state. Keep pure, policy and stateful strata separate; don't count multiple assertions on one mutation as independent tasks. Avoid placing confidential product data or source in this public repo. Use the independent product-local pilot plans and opt-in data rules.

For CooperBench, use 25–30 distinct upstream tasks where available, group repeated pairs by task, predeclare exclusions, compare single agent, naive parallel, structured team, and structured team + SCAP using matched models/budgets/seed and independent grading. The existing PR #1 catalog has fewer distinct tasks than the target; additional verified catalog and a live runner remain needed. Report absolute percentage-point lift, token cost, elapsed time, modified and probed symbols, pure vs stateful coverage and unknowns. No benchmark has been executed by this scorer.

## Validation

Linux Python 3.13.5: eight strict unit tests passed; empty-observation CLI test exited 1 as expected. These are scorer tests using synthetic records, not candidate semantic tests. Actual candidate, external benchmark, sandbox, Windows and full repository suite NOT_RUN. Existing release hold unchanged.
