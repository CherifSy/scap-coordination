# Security Policy & Execution Boundaries

`scap-coordination` is designed to sit underneath multi-agent coding and infrastructure workflows where **untrusted or drifting peer outputs** must never silently corrupt shared state.

## Built-In Safety Controls
1. **No shell injection (`shell=False`):** All Tier-A deterministic command validators and `verify-and-publish-fact` executions use explicit `argv` lists with `subprocess.run(..., shell=False)` and strict timeouts.
2. **Pure-function AST guard (`is_safe_to_auto_probe`):** Automatic behavioral probe synthesis inspects a Python function's AST and refuses to auto-probe functions that call filesystem, OS, network, database, or subprocess APIs (`open`, `os.*`, `subprocess.*`, `requests`, `urllib`, `sqlite3`, `shutil`, `pathlib.Path.write_*`, etc.).
3. **Static-only mode (`--no-probes`):** When bootstrapping large or untrusted repositories where importing a module could execute top-level side effects, pass `--no-probes` to `scap-hook bootstrap` for 100% static read-only extraction (Python AST, TypeScript/JS, JSON Schema, Terraform).
4. **Context-isolated Tier-B arbitration:** Disputed changes escalated to Tier-B receive only a sanitized `IsolatedEvidencePacket` (contract spec + SHA-256 verified evidence outputs) with worker chat threads and reasoning traces stripped.
5. **Zero secret persistence:** API adapters read credentials strictly from environment variables (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) and never log or write credentials to SQLite or JSONL trajectories.

## Reporting a Vulnerability
Please open a private security advisory on GitHub or contact the repository maintainer directly rather than posting exploit details in a public issue.
