# Ready-to-Use Launch Posts for `scap-coordination`

All posts below stick strictly to verified results from the repo and include honest limits (no hype).

---

## 1. X / Twitter Thread

**Post 1 (Hook):**
Most "multi-agent coding systems" aren't coordinating. They're just running parallel agents with a group chat.

Harvard & Anthropic just showed AI teams act *less safely* than 1 agent alone — and group chats + smarter models don't fix it.

So I built an open-source fix: `scap-coordination` (MCP + automatic hooks).

**Post 2 (The $2 vs $8 bug):**
File locks and type checkers (`mypy`, `tsc`) miss the scariest multi-agent bug: **Silent Behavioral Drift**.

Example we ran live with 3 parallel agents:
- `calculate_discount(price_cents: int, tier: str) -> int` kept the exact same signature.
- Agent A flipped it from returning the discount (`200`) to returning the final price (`800`).
- Agent B still subtracted it (`1000 - 800 = 200`).
- Every local test passed. Customers got billed **$2.00 instead of $8.00**.

**Post 3 (How SCAP catches it):**
SCAP replaces agent group chats with a shared SQLite WAL truth store + automatic hooks:
- Tracks Python AST, TypeScript, JSON Schema & Terraform dependencies across multiple hops
- Runs pinned behavioral probes (even auto-synthesizing safe pure probes on functions with ZERO docstrings!)
- Blocks dependent agents from finishing with the exact diff (`200 -> 800`)
- Settles agent disagreements using a context-isolated referee (hashes of real test outputs only — zero persuasive chat)

**Post 4 (Honest limits + link):**
Honest catch: don't use SCAP on simple independent tasks (plain parallel is faster & cheaper there). Use it when concurrent agents share mutable contracts, billing rules, auth logic, or Terraform modules.

Zero core dependencies. One-command demo (`scap-demo`):
https://github.com/CherifSy/scap-coordination

---

## 2. Hacker News (`Show HN`)

**Title:**
`Show HN: SCAP – Drop-in MCP/hook guardrails that catch silent behavioral drift across AI coding agents`

**Body:**
Hi HN,

I built `scap-coordination` (https://github.com/CherifSy/scap-coordination), a zero-dependency Python MCP server and automatic PreToolUse/PostToolUse/Stop hook layer for multi-agent coding teams.

The problem I kept hitting with parallel coding agents isn't just file collisions (which git worktrees and file leases mostly solve). It's **same-signature silent behavioral drift** and **diffusion of responsibility** (recently highlighted in the Harvard/Anthropic *"Aligning AI Teams"* preprint):

1. Agent A changes `calculate_discount(price_cents: int, tier: str) -> int` from returning a discount amount (`200`) to returning the final discounted price (`800`). Same function name, same args, same types.
2. Agent B (running concurrently) builds `subtotal - calculate_discount(...)`.
3. Every agent's own unit test and type checker passes, while customers silently get billed `$2.00` instead of `$8.00`.

How SCAP handles this without forcing agents to chat in prose:
- **SQLite WAL StateGraph:** Versioned contracts with optimistic CAS, exclusive/read leases, and deterministic invalidation events.
- **Multi-language transitive tracking:** Parses Python AST, TypeScript/JS, JSON Schema, and Terraform `.tf` modules, auto-subscribing downstream agents across import hops.
- **Executable behavioral probes:** Auto-discovers docstring probes or synthesizes pinned branch-covering probes for pure undocumented Python functions (with an AST filter refusing to touch I/O/network/filesystem code). Any output flip triggers `SILENT_BEHAVIORAL_DRIFT` and blocks downstream agents at `pre-complete` with the exact `(input -> old vs new output)` diff.
- **Context-isolated Tier-B Arbiter:** When agents disagree (e.g., an adversarial/misguided agent bypassing signature verification on `admin` tokens), the referee only sees SHA-256 hashed command evidence — never worker chat.
- **DPO data export:** Conflict recoveries export directly to `(chosen, rejected)` JSONL pairs for fine-tuning.

Honest failure boundaries from our benchmark (`CoupledBench-Mini`):
- On embarrassingly parallel tasks with frozen contracts, plain parallel fan-out beats SCAP (SCAP adds ~29% token overhead for zero gain).
- On small sequential searches, a single agent beats every multi-agent setup.
- SCAP only pays off when concurrent agents touch coupled interfaces, invariants, or Terraform/API contracts.

Try the 1-command demo (`pip install -e ".[dev]" && scap-demo`). Would love critical feedback on where the AST/probe approach breaks on larger repos.

---

## 3. LinkedIn Post

Everyone is excited about spinning up 5–10 AI coding agents at once — until merge day, when every agent's local tests are green and the integrated app is silently broken.

A new Harvard & Anthropic paper (*"Aligning AI Teams"*) just confirmed why: AI teams act less safely than a single agent alone because of diffusion of responsibility — and neither smarter models nor group chats fix it. What works is a shared, strict rulebook and an independent safety referee.

I just open-sourced **SCAP Coordination** (`scap-coordination`), a drop-in MCP server and automatic hook layer built around that exact architecture:
- Tracks shared contracts across **Python, TypeScript, JSON Schema, and Terraform**
- Catches **same-signature Silent Behavioral Drift** mid-flight using isolated behavioral probes (stopping a live `$2.00` vs `$8.00` billing bug that every type checker missed)
- Blocks unverified security regressions using a context-isolated evidence referee
- Runs locally on Python + SQLite with zero external dependencies

Repo + 1-command demo: https://github.com/CherifSy/scap-coordination
