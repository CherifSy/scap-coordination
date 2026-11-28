"""Executable Behavioral Probe Fingerprinter for catching same-signature semantic drift.

Why this matters:
Static AST parsers and type checkers (`mypy`, `tsc`, Rust) catch renamed fields and type
changes, but CANNOT catch silent behavioral drift where a function keeps the exact same
signature `(price_cents: int, tier: str) -> int` while changing its return semantics
(e.g., returning discount_amount=200 vs final_price=800).

This module:
1. Auto-discovers executable probes from Python docstrings (`>>> fn(1000, "vip")`) OR
   accepts explicit probe definitions in `.scap/probes.json`.
2. Runs each probe in a fresh, isolated Python subprocess (`shell=False`, timeout guarded).
3. Returns a canonical behavioral fingerprint (`inputs -> {value, type, error}`) that
   `SCAPMiddleware` tracks alongside the AST signature so ANY semantic shift triggers
   deterministic invalidation of downstream agents!
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any


DOCTEST_RE = re.compile(r"^\s*>>>\s*(.+)$")


def discover_docstring_probes(file_path: str | Path, workspace_root: str | Path) -> dict[str, list[str]]:
    """Extract executable probe expressions from `>>> ...` lines in top-level function docstrings.

    Returns mapping: `{symbol_name: [expr_1, expr_2, ...]}`.
    """
    path = Path(file_path).resolve()
    if not path.exists() or path.suffix != ".py":
        return {}
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return {}

    probes: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and not node.name.startswith("_"):
            doc = ast.get_docstring(node) or ""
            exprs: list[str] = []
            for line in doc.splitlines():
                m = DOCTEST_RE.match(line)
                if m:
                    expr = m.group(1).strip()
                    # Only collect simple call probes referencing this symbol
                    if expr.startswith(f"{node.name}("):
                        exprs.append(expr)
            if exprs:
                probes[node.name] = exprs
    return probes


def load_configured_probes(workspace_root: str | Path) -> dict[str, list[str]]:
    """Load optional explicit probes from `<workspace>/.scap/probes.json`.

    Format: `{"sym:pkg/file.py::fn_name": ["fn_name(1000, 'vip')", ...]}`
    """
    cfg = Path(workspace_root) / ".scap" / "probes.json"
    if not cfg.exists():
        return {}
    try:
        raw = json.loads(cfg.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): [str(e) for e in v] for k, v in raw.items() if isinstance(v, list)}
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def _module_dotted_name(rel_posix_path: str) -> str:
    no_ext = rel_posix_path[:-3] if rel_posix_path.endswith(".py") else rel_posix_path
    parts = [p for p in no_ext.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


_PROBE_RUNNER_SCRIPT = r"""
import importlib, json, sys

module_name = sys.argv[1]
symbol_name = sys.argv[2]
exprs = json.loads(sys.argv[3])

results = []
try:
    mod = importlib.import_module(module_name)
    fn = getattr(mod, symbol_name)
    ns = {symbol_name: fn}
    for expr in exprs:
        try:
            val = eval(expr, {"__builtins__": {}}, ns)
            results.append({
                "expr": expr,
                "status": "ok",
                "type": type(val).__name__,
                "repr": repr(val),
            })
        except NotImplementedError as exc:
            results.append({
                "expr": expr,
                "status": "not_implemented",
                "type": "NotImplementedError",
                "repr": str(exc),
            })
        except Exception as exc:
            results.append({
                "expr": expr,
                "status": "error",
                "type": type(exc).__name__,
                "repr": str(exc),
            })
except Exception as exc:
    results.append({
        "expr": "<import>",
        "status": "import_error",
        "type": type(exc).__name__,
        "repr": str(exc),
    })

print(json.dumps(results, sort_keys=True))
"""


def run_behavioral_probes(
    rel_posix_path: str,
    symbol_name: str,
    exprs: list[str],
    workspace_root: str | Path,
    timeout_seconds: float = 10.0,
) -> list[dict[str, Any]]:
    """Execute behavioral probes in an isolated subprocess and return deterministic observations."""
    if not exprs:
        return []
    root = Path(workspace_root).resolve()
    mod_name = _module_dotted_name(rel_posix_path)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PROBE_RUNNER_SCRIPT, mod_name, symbol_name, json.dumps(exprs)],
            cwd=str(root),
            env=env,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [{"expr": e, "status": "timeout", "type": "TimeoutExpired", "repr": f">{timeout_seconds}s"} for e in exprs]

    if proc.returncode != 0 or not proc.stdout.strip():
        err_tail = (proc.stderr or proc.stdout or "probe failed").strip()[-300:]
        return [{"expr": "<runner>", "status": "runner_error", "type": "ProcessError", "repr": err_tail}]

    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except json.JSONDecodeError:
        return [{"expr": "<runner>", "status": "decode_error", "type": "JSONDecodeError", "repr": proc.stdout[-200:]}]


def summarize_behavior_diff(old_probes: list[dict[str, Any]], new_probes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return human- and machine-readable behavioral deltas between vN and vN+1."""
    old_map = {p.get("expr"): p for p in old_probes}
    new_map = {p.get("expr"): p for p in new_probes}
    diffs: list[dict[str, Any]] = []
    for expr in sorted(set(old_map) | set(new_map)):
        o = old_map.get(expr)
        n = new_map.get(expr)
        if o != n:
            diffs.append({"expr": expr, "before": o, "after": n})
    return diffs
