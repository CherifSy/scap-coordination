# Ready-to-Use Launch Posts for `scap-coordination`

All posts below stick strictly to verified results from the repo — including our official Stanford/SAP **CooperBench** evaluation ([`COOPERBENCH_EVAL_REPORT.md`](COOPERBENCH_EVAL_REPORT.md)) — and include honest limits (no hype).

---

## 1. X / Twitter Thread

**Post 1 (Hook):**
Most "multi-agent coding tools" just give parallel agents a group chat.

Stanford & SAP Labs' **CooperBench** proved why that fails: 2 AI agents working together perform ~30% worse than 1 agent alone.

So I tested my open-source guardrail (`scap-coordination`) head-to-head on CooperBench's official Python discriminator tasks:
- Clean Git merges: **67% → 100%**
- Official combined pass rate: **33% → 67% (2x)**

**Post 2 (Real live catch on `pallets/click`):**
On official CooperBench `pallets/click` task2800 (`feature1` + `feature7`):
- **Without SCAP:** BOTH agents passed CooperBench's tests solo — then crashed with a merge conflict in `shell_completion.py`. Combined score: **FAIL**.
- **With SCAP:** SCAP locked `shell_completion.py`, bumped `Context` (`v1 -> v2`), and **blocked `feature1` at finish**.
- `feature1` inspected `feature7`, refactored to `ExitStack`, and merged cleanly: **86/86 official tests PASS**.

**Post 3 (Beyond merge conflicts — Silent Behavioral Drift):**
SCAP also catches bugs even when Git merges cleanly and `mypy`/`tsc` stay green:
- Same function signature (`calculate_discount(price_cents: int, tier: str) -> int`)
- Agent A flipped it from returning the discount (`200`) to returning the final price (`800`)
- Agent B still subtracted it -> customers silently billed **$2.00 instead of $8.00**
- SCAP's optional isolated behavioral probes + cross-branch merge gates catch the output flip mid-flight (`200 -> 800`).

**Post 4 (Honest limits + link):**
Honest boundaries (no cherry-picking):
- On CooperBench Pair 3 (`pallets/jinja` task1621), both arms merged cleanly and BOTH missed the same single-agent spec edge case. SCAP fixes **coordination & drift failures**, not single-agent spec bugs.
- On simple independent tasks, skip SCAP — plain parallel is faster.

Zero external dependencies (Python + SQLite). Interactive localhost control panel + MCP + Claude Code hooks:
https://github.com/CherifSy/scap-coordination

---

## 2. Hacker News (`Show HN`)

**Title:**
`Show HN: SCAP – Zero-dependency MCP/hook guardrails for AI coding agents (CooperBench eval)`

**Body:**
Hi HN,

I built `scap-coordination` (https://github.com/CherifSy/scap-coordination), a zero-dependency Python MCP server, automatic PreToolUse/PostToolUse/Stop hook layer, Git worktree merge gate, and localhost control panel for teams running multiple AI coding agents concurrently.

The problem: Stanford/SAP's **CooperBench** (`arXiv:2601.13295`) and Harvard/Anthropic's *"Aligning AI Teams"* both show that parallel coding agents degrade when editing coupled code — and adding group chat doesn't fix it.

I ran a reproducible head-to-head A/B evaluation across all 3 official pure-Python discriminator pairs in CooperBench's `subsets/flash_10.json` (`pallets/click` task2800, `pallets/jinja` task1559, `pallets/jinja` task1621 — 12 real independent agent runs, graded strictly with CooperBench's unmodified `tests.patch`; full report in `docs/COOPERBENCH_EVAL_REPORT.md`):

- **Clean Git Merge Rate:** 2/3 (66.7%) unprotected -> **3/3 (100%)** with SCAP
- **Official Combined Pass Rate:** 1/3 (33.3%) unprotected -> **2/3 (66.7%)** with SCAP
- On `pallets/click` task2800, both unprotected agents passed solo tests yet failed at merge in `shell_completion.py`. Under SCAP, a file lease serialized the concurrent edit and `pre-complete` blocked `feature1` when `Context` bumped `v1 -> v2`, prompting `feature1` to refactor to `contextlib.ExitStack` for a 0-conflict merge (**41/41 + 45/45 official tests passing**).
- **Honest miss:** On `pallets/jinja` task1621, both arms merged cleanly (SCAP prevented concurrent write races via lease), and both missed the exact same single-agent spec edge case (`test_priority_invalid_tuple_ignored`). SCAP solves multi-agent coordination/drift failures, not single-agent spec bugs.

How it works (zero cloud, pure Python 3.10+ + SQLite WAL):
- **SQLite WAL StateGraph (`BEGIN IMMEDIATE` + CAS):** Versioned symbol contracts, exclusive/read leases, and deterministic invalidation events.
- **Multi-language extractors:** Python AST, TypeScript/JS/ESM (`.ts/.tsx/.js/.jsx/.mjs/.cjs`), JSON Schema, and Terraform `.tf` modules.
- **Opt-in isolated behavioral probes:** Catches same-signature silent behavioral drift (e.g., `200 -> 800` return flip) in a secret-stripped `python -I` subprocess with a double-run determinism guard.
- **Localhost interactive control panel (`scap-ui`):** Multi-repo switcher, instant SQLite rule search, read-only `git merge-tree` branch overlap checker, and 1-click unblock/release controls (CSRF-protected, `127.0.0.1` only).

Try the 1-command demo (`pip install -e ".[dev]" && scap-demo`) or launch the visual demo (`scap-ui --demo`). Would love candid critique on where static contract tracking breaks on real monorepos.

---

## 3. LinkedIn Post

Everyone is spinning up multiple AI coding agents in parallel right now — Claude Code, Codex, Gemini — until merge day, when every agent's local tests are green and the combined codebase breaks.

Stanford & SAP Labs' **CooperBench** just quantified this "Curse of Coordination": two AI coding agents working together perform ~30% worse than one agent working alone.

I built an open-source, zero-cloud fix (**SCAP Coordination**) and tested it head-to-head on CooperBench's official Python discriminator tasks (`pallets/click` and `pallets/jinja`, 12 real agent runs graded by CooperBench's own official test patches):
- **Clean merge rate:** 66.7% → **100%**
- **Official combined pass rate:** 33.3% → **66.7% (2x)**
- On `pallets/click`, both unprotected agents passed alone and still hit a merge conflict; with SCAP, an automatic contract-change block prompted the agent to refactor to `ExitStack` and pass **86/86 official tests** with zero conflicts.

Runs 100% locally on Python + SQLite with MCP, Claude Code hooks, Git worktree merge gates, and a localhost control panel — supporting Python, TypeScript/ESM, JSON Schema, and Terraform.

Full CooperBench report + repo: https://github.com/CherifSy/scap-coordination
