# SCAP daily developer workflow and retention — engineering acceptance

Status: proposed implementation requirements; all new gates NOT_RUN. Read [developer trust and beta gates](DEVELOPER_TRUST_BETA_GATES.md) first. This supplements rather than weakens release criteria.

## Product objective
Become a useful everyday behavioral compatibility check for single developers and parallel coding agents, including repositories without AI agents. Developers should not have to remember a command after every edit, maintain contracts manually, create an account, supply a model API key, or adopt another dashboard. Do not force adoption; optional integrations and straightforward removal are fundamental. Preserve zero required core dependencies, SQLite WAL and Python-first beta.

## Three modes, one policy
| Mode | Trigger | Required behavior |
|---|---|---|
| Lightweight static | Explicitly enabled supported agent/edit hooks | Incremental changed-symbol and caller analysis, invalidate affected cached assumptions, bounded latency; never import/execute project code, no network or automatic external uploads. Warn by default. |
| On-demand | scap check / explicit developer or agent invocation | Zero-config static result first; opt-in isolated base/head differential probes, exact counterexamples, trusted assertions and affected callers; budget and cancellation. |
| Pre-merge | Explicit local check or approved CI integration | Deeper independent deterministic verification with exact base/head, isolated runners, coverage/unknowns and reproducible evidence. Block only confirmed trusted contract violations under explicit policy; protected CI can separately fail infrastructure requirements. |

No always-on daemon, global hooks, network calls or sandbox execution installed/enabled silently. Avoid scanning the full repo on each edit. Cache keys must include source revision/content, configuration and analyzer version; stale evidence cannot establish compatibility. If another agent updates a dependency, invalidate precisely rather than assume global consistency. Preserve user config on installation and removal. Honor concurrent worktrees, repo boundaries, git status and existing tooling. Only implement adapters for verified supported tool APIs; provide manual CLI fallback for unsupported clients (Codex, Claude Code, Cursor, Gemini CLI, Antigravity). Never claim universal integration.

## Minimum beta vs post-beta
Beta: static-first check with zero mandatory configuration, opt-in isolated Python differential checks, clear grouped findings, reversible init/doctor/uninstall, low latency, offline/local operation and all DX/security gates. Existing supported hooks may be hardened and made opt-in; don't delay beta for five new integrations, dashboard, continuous background daemon, hosted PR bot, TS/JS runtime, organization graph or enterprise receipts.
Post-beta: improve supported agent hooks based on dogfooding; add CI integration, richer caller graph/replay, team history, language support and managed verification according to real user feedback. Basic safety and local verification remain free.

## Daily workflow acceptance (proposed targets)
| ID | Requirement | Acceptance evidence |
|---|---|---|
| DAILY-01 | Time to first useful finding under 5 min | Fresh checkout and install with no account/key, no config; record setup and first independently useful result separately. No network after installation for offline static check. |
| DAILY-02 | Warm static hook p95 <=200 ms; scoped static check p95 <=10s | Follow DX-01 fixture/budget protocol; compare disabled/enabled, cold/warm, concurrent edits, cache invalidation and timeout. No expensive probes on edit path. |
| DAILY-03 | No unjustified blocks | Default warn; trusted independent oracle for blocking; benign/intentional/unknown cases tested. Follow DX-02, not a blanket safety guarantee. |
| DAILY-04 | Useful everyday reports | Stable finding ID, symbol, changed values if observed, caller impact/confidence, verdict, next action, top five groups and counts; full machine-readable report; no repeated identical alert spam. |
| DAILY-05 | Frictionless reversible adoption | Zero required config for static check; opt-in hooks; repeat init, doctor, uninstall and reinstall preserve unrelated settings. No mandatory manual contracts. |
| DAILY-06 | Privacy and safety | No default telemetry; no project execution in static mode; explicit isolated runtime with no host fallback. No credentials or source uploads. |
| DAILY-07 | Retention and value | Target >50% seven-day retention among consenting activated developers (hypothesis). Define activated = first useful check in real repo; retained = another useful check on days 5–7; report numerator/denominator, cohort dates, opt-outs and limitations. Do not gate initial public beta on external retention that cannot yet be measured. |

## Controlled dogfooding
SCAP itself, Attestio and Amara first; Orry, FatouHealth and PennyPear runtime experiments only after language/replay support verified. Read product-specific plans already created in their respective repos. In disposable copies, compare disabled vs enabled on matched real diffs and seeded controls; independently grade false blocks, misses, actionable findings and review/debug time. Record elapsed times, exact revisions, fixture/grader/image hashes, coverage and cleanup. No production hooks, customer data, secrets or live side effects. Use opt-in developer feedback, not mandatory telemetry. Internal adoption does not prove external demand.

## Implementation handoff
Codex: inspect actual work/beta state and existing patches before changing anything. Preserve current work and prior tested demo fix; do not restart or overwrite parallel agent work. Map existing tests to DX and DAILY gates, implement only missing beta-critical behavior, run strict suite + clean-wheel all entrypoint help and actual stdlib demo + isolated Linux negative controls, record exact SHA and artifacts. VIGIL independently reviews findings, coverage and release criteria. GitHub hosted CI remains blocked until independently resolved or an alternative release process formally approved; local pass is not hosted CI pass. No release, merge, tag, production integration or weakening tests authorized. Report NOT_RUN/BLOCKED/SKIPPED separately from PASS.
