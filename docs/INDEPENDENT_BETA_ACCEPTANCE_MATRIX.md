# Independent beta acceptance matrix

This harness complements, not replaces, the DX/DAILY acceptance ledger (PR #3). No runtime or production integration changes. It is intentionally independent of the in-progress local work/beta candidate.

## Run

From the repository root, Python 3.10+ and Git installed:

    python -W error::ResourceWarning -m unittest discover -s tests -p test_scap_acceptance_matrix.py -v
    python scripts/scap_acceptance_matrix.py --output oracle-report.json

Only in a disposable appropriately isolated environment, after reviewing the installed candidate:

    python scripts/scap_acceptance_matrix.py --scap-executable /absolute/path/to/scap --warm-runs 30 --output candidate-smoke.json

On Windows supply the absolute path to the reviewed installed scap.exe. The candidate command assumes the agreed CLI check --base SHA --json interface, not verified against the unpushed candidate. If its CLI or JSON schema differs, reconcile explicitly. The report is local and is never overwritten. Git SHAs identify generated fixture revisions, not the candidate revision; retain the exact candidate commit and wheel hash independently.

## Evidence and limitations

- Four authored synthetic cases: same-signature discount inversion with independently established checkout expectation; equivalent refactor; observable behavior change without a trusted contract; unavailable dependency.
- The oracle checks authored fixture observations before running SCAP. Expected runtime verdicts are separate from the static CLI smoke check. Candidate semantic verdict is always NOT_GRADED until a reviewed candidate-specific evidence adapter independently checks it.
- CLI smoke checks exit zero, JSON object, repeated timing, worktree files (excluding .git and permitted .scap state), HEAD, staged diff, and a harmless import marker. It does not establish full config-install/uninstall correctness, sandbox confinement, process-tree termination, network blocking, false-positive rate, or production safety. A passing smoke is not semantic compatibility evidence.
- Temporary repositories and per-case HOME are convenience isolation, not security boundaries; only run a trusted candidate in a separately isolated environment. The oracle executes only authored synthetic source. Do not pass untrusted executables. Reports may contain local paths; review before sharing.
- Warm p95 is descriptive only. This small fixture does not meet the full DX performance protocol. No hosted CI status is changed and release hold remains active.

Local implementation verification (Python 3.13.5, Git 2.47.3, Linux): six harness-specific strict unit tests passed; all four independent synthetic oracles passed. Candidate smoke used fake CLIs in harness tests; actual SCAP candidate NOT_RUN, full repository suite NOT_RUN, Windows NOT_RUN, Linux sandbox adversarial verification NOT_RUN. No customer data or other product code used.
