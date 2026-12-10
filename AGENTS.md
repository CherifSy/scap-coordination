# SCAP contributor and coding-agent instructions

Read `docs/DEVELOPER_TRUST_BETA_GATES.md` and `docs/DAILY_DEVELOPER_WORKFLOW.md` before implementing or reviewing beta work. They define the product boundary, DX-01–07 and DAILY-01–07 acceptance, five-state verdicts, and safe pilot scope.

- Preserve active worktrees and existing changes. Inspect actual candidate and tests before modifying; do not overwrite another agent's work.
- Prioritize CI recovery, security and correctness, differential execution and developer experience. Keep beta scope Python-first; defer enterprise features and unsupported integrations.
- Static-only and warn-first by default. Untrusted runtime probes require verified isolation; no host fallback. Trusted independently established invariant violations alone may trigger explicit compatibility blocking. Unknown evidence is not success.
- Make everyday checks fast, automatic where opted in, actionable, low-noise, reversible, offline-capable and free of mandatory manual contracts. Preserve `dependencies = []`, SQLite WAL, user configs and existing CLI compatibility.
- Follow independent verification, exact revision tests, clean-wheel smoke and adversarial acceptance. Never disable tests to turn a run green, equate local checks with hosted CI, or treat a signed record as proof of truth. No production access, merge, release tag or publication without separate approval.
- Mark unmeasured claims and unsupported paths clearly. Retention is a post-beta measurement hypothesis, not evidence of present usage.
