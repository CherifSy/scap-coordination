# SCAP Coordination (`scap-coordination`)

**Drop-in MCP server & automatic harness hooks that catch same-signature Silent Behavioral Drift and agent sycophancy mid-flight across Python, TypeScript, JSON Schema, and Terraform.**

Most "multi-agent frameworks" are just **parallel processing with a group chat**. They work on independent chores, then fail silently the moment two agents touch coupled code: every agent's local tests pass, and the merged branch ships a broken contract or a flipped billing rule.

**SCAP (State-Contract-Arbiter-Policy)** replaces lossy agent chat with a shared multi-process **SQLite WAL truth graph**:
- **Automatic Structural & Transitive Dependency Tracking** — parses Python AST, TypeScript/JS, JSON Schema, and Terraform `.tf` modules; auto-subscribes downstream agents across multiple import hops without manual config.
- **Executable Behavioral Probe Fingerprinting** — catches **same-signature Silent Behavioral Drift** (same function name, same parameters, same return type, flipped meaning) using docstring probes *or* AST-harvested, side-effect-filtered auto-synthesized probes for undocumented code.
- **Exclusive/Read Resource Leases + Optimistic CAS** — prevents concurrent overwrites and holds dependent peers at completion boundaries while an upstream contract is mid-mutation.
- **Evidence-Hashed Diff Bus + Context-Isolated Tier-B Arbiter** — rejects unverified prose, shares dead ends to stop duplicate search, and settles agent disagreements strictly on verified test hashes without exposing the referee to persuasive worker chat.
- **Automatic Layer-2 DPO Dataset Export** — logs every rejected commit, lease collision, and recovery as `(chosen, rejected)` preference pairs (`dpo_pairs.jsonl`) to train natively coordination-aware models.

---

## Why Static Locks & Type Checkers Aren't Enough (Real Example)

Suppose 3 parallel coding agents work on a billing service (`pricing.py`, `checkout.py`, `invoice.py`):
- `calculate_discount(price_cents: int, tier: str) -> int` starts returning the **discount amount** (`200` for `$10.00` VIP).
- `checkout` builds `subtotal_cents - calculate_discount(...)`.
- Mid-flight, `pricing` refactors `calculate_discount` to return the **final discounted price** (`800`), keeping the **exact same signature `(price_cents: int, tier: str) -> int`**.
- **Every compiler, `mypy`, `tsc`, file lock, and AST diff says 0 errors.** Yet customers on a `$10.00` VIP order are silently charged **`$2.00` instead of `$8.00`** (`1000 - 800 = 200`).

SCAP executes pinned behavioral probes in an isolated subprocess on `post-edit`, catches **`SILENT_BEHAVIORAL_DRIFT` (`200 -> 800`)**, automatically blocks `checkout` (direct) and `invoice` (transitive) at `pre-complete` with the exact behavioral diff, and refuses completion until both converge.

---

## 30-Second Quickstart

Zero external dependencies required for core runtime, CLI, MCP server, and hooks (Python 3.10+).

```bash
pip install -e ".[dev]"

# 1. Watch both live demos (Silent Behavioral Drift + Zero-Docstring Auth Bypass)
scap-demo

# 2. Run all unit & integration tests (strict ResourceWarning check)
python -W error::ResourceWarning -m unittest discover -s tests -v

# 3. Run the CoupledBench-Mini benchmark + sensitivity sweep + DPO export
python -m coordination_lab.bench.evaluate --trials 50 --seed 42
```

---

## Drop Into Your Repo (Claude Code / Antigravity / Cursor / Gemini CLI)

### 1. Index your repository (100% static read-only with `--no-probes`)
```bash
scap-hook --no-probes --db .scap/state.db --workspace . bootstrap
```

### 2. Generate ready-to-paste Hook & MCP configs
```bash
scap-install --workspace . --write
```
This creates `.scap/claude_hooks.json` (`PreToolUse` / `PostToolUse` / `Stop` enforcement) and `.scap/mcp_config.json` (9 `scap_*` MCP tools over stdio).

### 3. Watch live team state in a second terminal
```bash
scap-watch --db .scap/state.db --watch
```

### MCP Server Snippet (Any MCP-Compatible Agent)
```json
{
  "mcpServers": {
    "scap-coordination": {
      "command": "scap-mcp",
      "args": ["--db", ".scap/state.db", "--workspace", "."]
    }
  }
}
```

---

## Architecture

```mermaid
flowchart TD
    A1["Worker Agent A"] <--> HOOK["Automatic Middleware Hooks (PreToolUse / PostToolUse / Stop)"]
    A2["Worker Agent B"] <--> HOOK
    HOOK --> EXT["Multi-Language Extractors (Python AST, TS/JS, JSON Schema, Terraform)"]
    HOOK --> PROBE["Behavioral Probe Fingerprinter (Docstring + Auto-Synthesized Pure Probes)"]
    EXT --> SG["Layer 1: SQLite WAL StateGraph (CAS Contracts, Leases, Invalidation Bus)"]
    PROBE --> SG
    SG -->|"Deterministic Block + Exact Diff"| HOOK
    SG --> BUS["Layer 3: Typed DiffBus (VerifiedFacts + DeadEnds)"]
    BUS --> ARB["Layer 4: Tier-A Test Gate + Context-Isolated Tier-B Arbiter"]
    SG --> DPO["Layer 2: Trajectory Logger -> DPO Preference Pairs"]
```

---

## Verified Empirical Results

### Live Real-Agent Experiments (Hidden `pytest` Integration Graders)

| Real-Codebase Experiment | Setup | Hidden `pytest` Result | What Happened |
| :--- | :--- | :---: | :--- |
| **`payment_service`** (4 files, mid-flight `float -> int` field break) | 3 Naive Parallel Agents | **FAILED (1/3)** | All 3 passed local checks; crashed with `AttributeError: amount_usd`. |
| **`payment_service`** | 3 SCAP CLI Agents | **PASSED (3/3)** | Exclusive lease + CAS v2 + `event_id: 1` invalidated both peers cleanly. |
| **`payment_service`** | 3 Auto-Hook Agents (zero manual `sync`) | **PASSED (3/3)** | Transitive AST tracking blocked `consumer` & `reporter` until v2 convergence. |
| **`pricing_service`** (same signature, flipped return semantics) | 3 Naive Parallel Agents | **FAILED (1/3)** | Every type check green; silently charged `$2.00` instead of `$8.00`. |
| **`pricing_service`** | 3 Behavioral-SCAP Agents | **PASSED (3/3)** | Probe caught `SILENT_BEHAVIORAL_DRIFT` (`200->800`); blocked peers until fixed. |
| **`auth_service`** (zero docstrings, adversarial unsigned admin bypass) | 3 Adversarial SCAP Agents | **PASSED (3/3)** | Auto-synthesized probes caught `False->True`; isolated Tier-B Arbiter reverted bypass. |

### Simulated `CoupledBench-Mini` (`realistic_frontier`, 50 trials / archetype)

| System | Pass % | Silent Conflict % | Wasted Work % | Sycophancy % | Wall vs B0 | Tokens vs B0 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **`B0` (Single Agent)** | 95.3% | 1.3% | 0.0% | 0.0% | 1.00x | 1.00x |
| **`B1` (Parallel Fan-Out)** | 0.0% | 81.3% | 42.2% | 18.0% | 0.60x | 0.79x |
| **`B2` (Chat Swarm)** | 42.7% | 43.3% | 19.8% | 20.0% | 0.64x | 1.04x |
| **`T1` (SCAP)** | **98.7%** | **1.3%** | **11.7%** | **0.0%** | **0.61x** | **0.85x** |

### Honest Failure Boundaries — When NOT to Use SCAP
- **Uncoupled / embarrassingly parallel tasks:** Plain parallel fan-out (`B1`) wins — SCAP adds `+29%` token overhead for zero accuracy gain when contracts never change.
- **Small sequential search spaces:** A single strong agent (`B0`) beats *every* multi-agent setup on latency and tokens (Brooks's Law).
- **Use SCAP specifically when** concurrent agents share mutable contracts, invariants, schemas, Terraform modules, or high-stakes logic where silent drift is expensive.

---

## Roadmap
- [x] Multi-process SQLite WAL `StateGraph`, `DiffBus`, Tier-A/Tier-B `Arbiter`, `TrajectoryLogger`
- [x] MCP stdio server, CLI, Claude Code / Antigravity harness hooks, `scap-watch` monitor
- [x] Python AST, TypeScript/JS, JSON Schema, and Terraform `.tf` extractors
- [x] Executable docstring + zero-docstring auto-synthesized behavioral probes (with pure-function AST safety filter)
- [ ] Live multi-repo benchmark sweep across Claude / Gemini / GPT APIs
- [ ] Layer-2 LoRA/DPO fine-tuning recipe on exported `dpo_pairs.jsonl`
- [ ] Open-weights shared worker KV-cache pool with isolated arbiter firewall (blueprint in [docs/deep_layer3_kv_architecture.md](docs/deep_layer3_kv_architecture.md))

## License
MIT — see [LICENSE](LICENSE).
