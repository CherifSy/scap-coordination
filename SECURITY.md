# Security Policy & Execution Boundaries

`scap-coordination` is designed to sit underneath multi-agent coding and infrastructure workflows where **untrusted or drifting peer outputs** must never silently corrupt shared state.

## Built-In Safety Controls (v0.3 Hardened)
1. **Static-by-default (`enable_behavioral_probes=False`):** Behavioral code probes never execute unless explicitly opted in (`--enable-probes`).
2. **Secret-stripped probe subprocess & zero `eval()`:** Behavioral probes run under `python -I` with a minimal stripped environment (zero user API keys, cloud credentials, or shell tokens) and strict AST literal-only call parsing (no `eval()`).
3. **Whole-module & transitive pure-function AST guard (`is_safe_to_auto_probe`):** Refuses to auto-probe any module importing I/O, OS, network, DB, or non-deterministic libraries, any module with top-level executable statements, or any function transitively calling non-allowlisted helpers.
4. **No shell injection & strict workspace containment:** All command validators use `subprocess.run(..., shell=False)` with explicit `argv`, and middleware paths are strictly contained inside `workspace_root` (blocking `../` traversal).
5. **Runtime-verified receipts & session tokens:** Tier-B arbitration prioritizes server-executed receipts (`verified_by_runtime=True`) over self-reported claims, and optional agent session tokens prevent cross-agent spoofing.
6. **Localhost-only web UI (`127.0.0.1`):** Validates `Host` headers against DNS rebinding, serves strict `CSP` + `X-Content-Type-Options: nosniff`, and uses a single read-only SQLite connection (`mode=ro`).

## Reporting a Vulnerability
Please open a private security advisory on GitHub or contact the repository maintainer directly rather than posting exploit details in a public issue.
