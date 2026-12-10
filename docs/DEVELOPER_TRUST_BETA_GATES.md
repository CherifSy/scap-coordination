# SCAP developer trust and beta acceptance contract

Status: Proposed release gates, not implemented or validated. Baseline: cbfbf5e4d7e38892725f4355be012d02f7fdafda.
Release hold: CI-000 blocked (runner_id=0, no steps); PR #1 and #2 remain draft and unverified. No merge, release tag, publication, deployment or production integration before applicable gates and separate approval.

## Product boundary
Behavioral Compatibility Verification. SCAP is a cooperative local reliability engine; verified enforcement requires authenticated, isolated, mandatory mediation. Preserve SQLite WAL and empty core dependencies. Python-first beta, no account/API key/cloud requirement for local checks. Explicitly report unsupported languages and unobserved behavior. No exhaustive correctness or regulatory certification claim.

## Seven mandatory developer trust gates

All quantitative budgets are proposed, not measured. Record exact revision, OS, Python, hardware, repo size, changed files, cold/warm cache and raw timings. UNKNOWN/SKIPPED/BLOCKED never count as PASS.

| ID | Requirement | Acceptance target and regression specification |
|---|---|---|
| DX-01 | Fast, bounded checks | Warm static hook p95 <=200 ms; static check p95 <=10 s on declared fixture up to 1,000 tracked Python files and 10 modified files. >=30 warm and >=10 cold observations, SCAP-off vs on. Measure installation separately; test cache invalidation, cancellation, deadline and concurrent edits. No heavy runtime work in ordinary hooks. |
| DX-02 | No unjustified blocking | Default warn; explicit block only for independently confirmed trusted invariant violations. Zero unexpected blocks on benign deterministic fixtures; target <1% false-positive block rate on independent representative adjudication. Test refactors, intended changes, unavailable probes and genuine violations. Report numerator/denominator, uncertainty interval and unknowns. |
| DX-03 | Zero compulsory contract authoring | Fresh repo without tests or SCAP config yields useful static impact report. Infer candidates with provenance, invalidate stale observations, support reviewed overrides. Test adds, renames, deletes and repeat runs. Candidate inference never becomes trusted policy automatically. |
| DX-04 | No untrusted host execution | Static-only at every ingress; explicit opt-in for execution. Untrusted/CI probes require verified OS isolation, pinned image, non-root, read-only workspace, no network, no credentials/socket, no-new-privileges, resource bounds and complete timeout cleanup. Sentinel outside workspace unchanged; no host fallback if isolation unavailable. Static scan must not import project code. |
| DX-05 | Actionable truthful findings | Stable ID, symbol/path, revisions, verdict, confidence, provenance, caller paths or explicit unknown, next step; before/after and reproducible input when safe/applicable. Compare text/JSON, redact secrets, escape untrusted output, differentiate static impact and measured behavior. |
| DX-06 | Reversible configuration | Zero unrelated semantic config changes; backups before edits, atomic writes, idempotent init, uninstall owned entries only. Test existing Claude/Cursor/Gemini/MCP configs, reserved-key collision, malformed JSON, unsupported schema, concurrent edit, permissions failure, outside-root symlink, repeated init and uninstall/reinstall. No global edits by default. Preserve user modifications and state unless deletion explicitly requested. |
| DX-07 | Low noise | Default top five actionable groups, stable dedup/ranking, totals/omissions, full JSON or all-findings flag. Test 100+ findings with critical violations, uncertainty, duplicated callers. Confirm high-impact violation cannot disappear; suppress unchanged refactors as violations. |

### Five-state compatibility model
- COMPATIBLE_ON_OBSERVED_CASES: selected trusted checks hold, scope explicitly limited.
- BEHAVIOR_CHANGED: reproducible difference without proven incompatibility; warn.
- CONTRACT_VIOLATION: trusted invariant or independently verified downstream assertion fails; block only under explicit policy.
- INDETERMINATE: insufficient data, unsupported analysis, timeout, nondeterminism, failed execution or missing isolation. Warn locally; protected CI may separately fail infrastructure/coverage without pretending a violation occurred.
- APPROVED_CHANGE: authorized revision/policy-bound exception; preserve original observation and approval evidence.

AST/LLM guesses alone cannot block. A range of 0..1000 accepts both 200 and 800; prove discount inversion using a trusted downstream checkout assertion. A hash alone is not proof of truth.

## Product value ladder
Free: local coordination, static checks, basic differential execution, safe sandbox, basic caller evidence, reversible setup, basic CI verification and authenticated mode. Never paywall fundamental safety. Managed PR bot, history, team reporting, organizational policy and evidence management are paid candidates, not validated prices.

| Stage | Developer value | Evidence to collect |
|---|---|---|
| Try | Useful behavioral difference on real diff | Unassisted install success, time to first actionable result |
| Return | Reliable downstream impact | Repeat usage, independently adjudicated precision, actionability |
| Team | Automated PR verification | Opt-in workflow adoption, review time, CI overhead |
| Pay | Expensive regressions prevented | Independently confirmed avoided regression, measured rework, paid pilot |
| Enterprise | Organization-wide behavioral intelligence | Multi-repo controls, access, retention, evidence exports and buyer validation |

No default telemetry. Explicit opt-in for minimal metrics only. Never upload source, secrets, patient data or raw fixtures without separate authorization. Cost avoidance and willingness to pay require evidence, not inferred enthusiasm.

## Internal design partners: controlled dogfooding
Start with isolated copies of owned repositories and synthetic fixtures; no production hooks, credentials, patient/customer records, live payments, real engineering approvals or deployment. Resolve exact base/head before each experiment; compare identical cases with SCAP off/on and a trusted grader. Existing tests remain authoritative. No modification of partner repos is authorized by this document.

| Product | Proposed initial case | Independent oracle and negative control |
|---|---|---|
| Attestio | Authorization decision / receipt-binding behavior | Unauthorized synthetic operation remains denied; unchanged authorized case passes; no enforcement bypass claim |
| Amara | Quantity estimate or unit conversion | Known synthetic calculation with exact units and expected result; equivalent refactor unchanged |
| Orry | Verification / receipt status semantics | Valid synthetic receipt accepted, inconsistent evidence rejected, missing evidence indeterminate |
| FatouHealth | Booking, follow-up or approved-information boundary | Mock calendar and synthetic patient; duplicate booking prevented, no medical advice or patient data |
| PennyPear | Basket total / fee comparison | Fixture-only expected totals and currency; no order or payment execution |

Recommended sequence: Attestio and Amara first (Python fit), Orry after interface inspection; FatouHealth and PennyPear only for supported components, with TS/JS runtime cases deferred until supported. Exact repo paths, revisions, language coverage and test availability must be inspected before selecting cases.

For every run record: product, base/head SHA, fixture and grader digest, mode, SCAP-off baseline, SCAP-on result, verdict, expected verdict, modified/probed counts, elapsed ms, false positives/negatives, skipped/unknown, developer feedback, cleanup and rollback. Separate seeded synthetic regression from naturally occurring bug. No claim of production savings from synthetic runs. Preserve counterexamples locally; sanitize before sharing. Internal usage is not external buyer validation.

## Release order
Track 1: CI-000 -> SEC-001 -> CORE-002 -> DIFF-003 + UX-003 -> verified v0.4.0 beta. All applicable VIGIL P0/P1 issues remediated or explicitly evidence-qualified and approved for beta scope; strict full unittest suite, adversarial negative controls, wheel/sdist inspection, installed CLI smoke and DX gates. No tag until separate approval. Unsupported scope disclosed.
Track 2: caller graph, stateful replay, managed PR gate, representative benchmarks, signed attestations, TypeScript/Terraform and enterprise features based on developer evidence. Do not make 100-case research benchmark or enterprise dashboard a beta prerequisite unless necessary to substantiate a safety gate. First external target: 20–50 consenting developers; measure actual activation and retention.

## Status ledger
CI-000 BLOCKED. DX-01 through DX-07 NOT_RUN. Internal pilots PROPOSED. Pricing UNVALIDATED. No release or production deployment authorized.

## Daily developer adoption
See [DAILY_DEVELOPER_WORKFLOW.md](DAILY_DEVELOPER_WORKFLOW.md) for the three-mode workflow, daily acceptance gates, opt-in integrations and dogfooding/retention protocol. These requirements supplement DX-01–07 without expanding the mandatory beta scope to unvalidated languages or enterprise features.
