"""Hardened Executable Behavioral Probe Fingerprinter (no eval, stripped env, determinism self-check).

v0.3 Security & False-Positive Fixes:
1. **Stripped subprocess environment**: NEVER copies user `os.environ` (no API keys, cloud creds,
   or tokens ever reach the probe subprocess).
2. **Zero `eval()`**: Every probe expression is AST-parsed and validated to be a single direct
   call `symbol_name(lit1, lit2, ...)` whose arguments are strictly `ast.literal_eval`-safe
   constants (blocks `fn.__globals__`, comprehensions, and arbitrary code injection).
3. **Double-run determinism self-check**: Executes every probe TWICE (`v1`, `v2`) and checks for
   object memory addresses (`0x...`). Non-deterministic outputs (`time`, `uuid`, `random`, custom
   object `repr`) are automatically marked `nondeterministic` and excluded from drift comparisons
   so harmless edits produce ZERO false alarms.
4. **Normalized exception records**: Stores only exception type (not prose messages) so improving
   error wording never causes false `SILENT_BEHAVIORAL_DRIFT`.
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


def parse_safe_literal_call(expr: str, expected_symbol: str) -> tuple[list[Any], dict[str, Any]] | None:
    """Strictly parse `expected_symbol(lit_arg1, kw=lit_val)` without `eval()`.

    Returns `(args, kwargs)` if safe, or `None` if the expression contains anything non-literal.
    """
    try:
        tree = ast.parse(expr.strip(), mode="eval")
    except SyntaxError:
        return None
    call = tree.body
    if not isinstance(call, ast.Call):
        return None
    if not isinstance(call.func, ast.Name) or call.func.id != expected_symbol:
        return None
    args: list[Any] = []
    for a in call.args:
        try:
            args.append(ast.literal_eval(a))
        except Exception:  # noqa: BLE001
            return None
    kwargs: dict[str, Any] = {}
    for kw in call.keywords:
        if kw.arg is None:
            return None
        try:
            kwargs[kw.arg] = ast.literal_eval(kw.value)
        except Exception:  # noqa: BLE001
            return None
    return args, kwargs


def discover_docstring_probes(file_path: str | Path, workspace_root: str | Path) -> dict[str, list[str]]:
    """Extract strictly literal-only `>>> fn(...)` probes from top-level function docstrings."""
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
                    if parse_safe_literal_call(expr, node.name) is not None and expr not in exprs:
                        exprs.append(expr)
            if exprs:
                probes[node.name] = exprs
    return probes


def load_configured_probes(workspace_root: str | Path) -> dict[str, list[str]]:
    """Load explicit probes from `<workspace>/.scap/probes.json`, filtering to safe literal calls."""
    cfg = Path(workspace_root) / ".scap" / "probes.json"
    if not cfg.exists():
        return {}
    try:
        raw = json.loads(cfg.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
        cleaned: dict[str, list[str]] = {}
        for k, v in raw.items():
            if not isinstance(v, list):
                continue
            sym_name = str(k).split("::")[-1]
            valid_exprs = [str(e) for e in v if parse_safe_literal_call(str(e), sym_name) is not None]
            if valid_exprs:
                cleaned[str(k)] = valid_exprs
        return cleaned
    except (OSError, json.JSONDecodeError):
        return {}


def _module_dotted_name(rel_posix_path: str) -> str:
    no_ext = rel_posix_path[:-3] if rel_posix_path.endswith(".py") else rel_posix_path
    parts = [p for p in no_ext.split("/") if p]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _minimal_clean_env(workspace_root: Path) -> dict[str, str]:
    """Build a stripped subprocess environment containing ZERO user secrets or API keys."""
    env: dict[str, str] = {
        "PYTHONPATH": str(workspace_root),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONNOUSERSITE": "1",
    }
    # Preserve only minimal OS runtime vars required for Python startup on Windows/POSIX
    for key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP"):
        val = os.environ.get(key)
        if val:
            env[key] = val
    return env


_PROBE_RUNNER_SCRIPT = r"""
import importlib, json, re, sys

workspace_root = sys.argv[1]
module_name = sys.argv[2]
symbol_name = sys.argv[3]
parsed_calls = json.loads(sys.argv[4])
sys.path.insert(0, workspace_root)
MEM_ADDR_RE = re.compile(r"at 0x[0-9a-fA-F]{4,}>")

results = []
try:
    mod = importlib.import_module(module_name)
    fn = getattr(mod, symbol_name)
    for item in parsed_calls:
        expr = item["expr"]
        args = item["args"]
        kwargs = item["kwargs"]
        try:
            v1 = fn(*args, **kwargs)
            v2 = fn(*args, **kwargs)
            r1 = repr(v1)
            r2 = repr(v2)
            if r1 != r2 or MEM_ADDR_RE.search(r1):
                results.append({
                    "expr": expr,
                    "status": "nondeterministic",
                    "type": type(v1).__name__,
                })
            else:
                results.append({
                    "expr": expr,
                    "status": "ok",
                    "type": type(v1).__name__,
                    "repr": r1,
                })
        except NotImplementedError:
            results.append({
                "expr": expr,
                "status": "not_implemented",
                "type": "NotImplementedError",
            })
        except Exception as exc:
            # Store ONLY exception class (never raw prose message) to prevent false drift on wording tweaks
            results.append({
                "expr": expr,
                "status": "error",
                "type": type(exc).__name__,
            })
except Exception as exc:
    results.append({
        "expr": "<import>",
        "status": "import_error",
        "type": type(exc).__name__,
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
    """Execute strictly literal-parsed probes in a secret-stripped subprocess with determinism checks."""
    if not exprs:
        return []

    parsed_calls: list[dict[str, Any]] = []
    for expr in exprs:
        parsed = parse_safe_literal_call(expr, symbol_name)
        if parsed is None:
            continue
        args, kwargs = parsed
        parsed_calls.append({"expr": expr, "args": args, "kwargs": kwargs})
    if not parsed_calls:
        return []

    root = Path(workspace_root).resolve()
    mod_name = _module_dotted_name(rel_posix_path)
    env = _minimal_clean_env(root)

    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _PROBE_RUNNER_SCRIPT, str(root), mod_name, symbol_name, json.dumps(parsed_calls)],
            cwd=str(root),
            env=env,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [{"expr": c["expr"], "status": "timeout", "type": "TimeoutExpired"} for c in parsed_calls]

    if proc.returncode != 0 or not proc.stdout.strip():
        return [{"expr": "<runner>", "status": "runner_error", "type": "ProcessError"}]

    try:
        raw_obs = json.loads(proc.stdout.strip().splitlines()[-1])
        # Drop non-deterministic observations so volatile values never cause false drift alarms!
        return [o for o in raw_obs if o.get("status") != "nondeterministic"]
    except json.JSONDecodeError:
        return [{"expr": "<runner>", "status": "decode_error", "type": "JSONDecodeError"}]


def summarize_behavior_diff(old_probes: list[dict[str, Any]], new_probes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    old_map = {p.get("expr"): p for p in old_probes}
    new_map = {p.get("expr"): p for p in new_probes}
    diffs: list[dict[str, Any]] = []
    for expr in sorted(set(old_map) | set(new_map)):
        o = old_map.get(expr)
        n = new_map.get(expr)
        if o != n:
            diffs.append({"expr": expr, "before": o, "after": n})
    return diffs
