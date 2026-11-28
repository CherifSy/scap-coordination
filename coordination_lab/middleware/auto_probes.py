"""Auto-synthesized deterministic behavioral probes for undocumented Python functions.

Solves the key limitation of docstring-only probes: most real production functions have
NO docstrings and NO unit tests.

How it works safely:
1. **Side-effect safety filter (`is_safe_to_auto_probe`)**: inspects the function AST and
   REFUSES to auto-probe any function that calls I/O, filesystem, network, subprocess,
   database, or global mutation APIs (`open`, `os.*`, `subprocess.*`, `Path.write_*`,
   `sqlite3`, `urllib`, `requests`, `shutil`, `socket`, etc.).
2. **AST branch-literal harvesting**: scans `if`/`elif`/comparisons inside the function
   body for concrete constants (e.g., `"vip"`, `"admin"`, `100`, `0`) so probes actually
   hit real conditional branches instead of blind random noise.
3. **Type-driven deterministic synthesis**: uses `hypothesis` strategies (seeded cleanly)
   with a deterministic fallback to build up to `max_probes` concrete call expressions
   (e.g., `verify_bearer_token('admin', 'secret')`).
4. **Pinning**: the middleware pins the v1 synthesized probe expressions inside the
   Contract spec so v2 re-executes the EXACT SAME inputs for apples-to-apples drift checks.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import random
from typing import Any


UNSAFE_CALL_NAMES: set[str] = {
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "input",
    "system",
    "popen",
    "remove",
    "unlink",
    "rmdir",
    "rmtree",
    "rename",
    "replace",
    "mkdir",
    "makedirs",
    "write_text",
    "write_bytes",
    "chmod",
    "chown",
    "connect",
    "urlopen",
    "request",
    "post",
    "put",
    "delete",
    "patch",
    "run",
    "Popen",
    "check_call",
    "check_output",
}

UNSAFE_MODULE_ROOTS: set[str] = {
    "os",
    "subprocess",
    "shutil",
    "socket",
    "urllib",
    "requests",
    "httpx",
    "sqlite3",
    "pathlib",
    "tempfile",
    "ftplib",
    "smtplib",
}


def is_safe_to_auto_probe(fn: ast.FunctionDef) -> tuple[bool, str]:
    """Return (True, 'pure') only if the function AST shows no obvious I/O or mutation side effects."""
    for node in ast.walk(fn):
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            return False, "mutates global/nonlocal state"
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in UNSAFE_CALL_NAMES:
                return False, f"calls unsafe builtin/fn '{node.func.id}'"
            if isinstance(node.func, ast.Attribute):
                if node.func.attr in UNSAFE_CALL_NAMES:
                    return False, f"calls unsafe method '.{node.func.attr}'"
                if isinstance(node.func.value, ast.Name) and node.func.value.id in UNSAFE_MODULE_ROOTS:
                    return False, f"calls unsafe module '{node.func.value.id}.{node.func.attr}'"
    return True, "pure"


def _harvest_ast_literals(fn: ast.FunctionDef) -> dict[str, list[Any]]:
    """Collect string, int, and float constants appearing in branches/comparisons of `fn`."""
    lits: dict[str, list[Any]] = {"str": [], "int": [], "float": []}
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant):
            val = node.value
            if isinstance(val, bool):
                continue
            if isinstance(val, str) and len(val) <= 32 and val not in lits["str"]:
                # Ignore docstring itself
                if ast.get_docstring(fn) and val == ast.get_docstring(fn):
                    continue
                lits["str"].append(val)
            elif isinstance(val, int) and val not in lits["int"]:
                lits["int"].append(val)
            elif isinstance(val, float) and val not in lits["float"]:
                lits["float"].append(val)
    return lits


def _hypothesis_sample_for_type(type_name: str, seed_int: int) -> Any | None:
    """Use installed `hypothesis` strategies deterministically when available."""
    try:
        from hypothesis import strategies as st  # type: ignore[import-not-found]
    except Exception:  # noqa: BLE001
        return None

    rng = random.Random(seed_int)
    strat_map = {
        "int": st.integers(min_value=-100, max_value=10000),
        "float": st.floats(min_value=-100.0, max_value=1000.0, allow_nan=False, allow_infinity=False),
        "bool": st.booleans(),
        "str": st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-:", min_size=1, max_size=12),
    }
    strat = strat_map.get(type_name)
    if strat is None:
        return None
    try:
        # Hypothesis example generation seeded via random instance
        from hypothesis.internal.conjecture.data import ConjectureData

        data = ConjectureData.for_choices([rng.randint(0, 255) for _ in range(64)])
        return data.draw(strat)
    except Exception:  # noqa: BLE001
        return None


def _candidate_values_for_arg(
    arg_name: str,
    annotation: str,
    harvested: dict[str, list[Any]],
    seed_int: int,
) -> list[Any]:
    ann = annotation.strip().replace(" ", "")
    rng = random.Random(seed_int)
    candidates: list[Any] = []

    if ann == "int" or (not ann and any(k in arg_name.lower() for k in ("cents", "count", "num", "price", "id", "qty"))):
        candidates.extend([0, 1000, -10])
        candidates.extend(harvested["int"][:3])
        hs = _hypothesis_sample_for_type("int", seed_int)
        if hs is not None:
            candidates.append(hs)
    elif ann == "float":
        candidates.extend([0.0, 10.5, -1.25])
        candidates.extend(harvested["float"][:2])
    elif ann == "bool":
        candidates.extend([True, False])
    elif ann == "str" or (not ann and any(k in arg_name.lower() for k in ("token", "tier", "name", "key", "secret", "mode"))):
        # Prioritize branch-hitting harvested string literals first!
        candidates.extend(harvested["str"][:4])
        if "token" in arg_name.lower():
            candidates.extend(["admin:unsigned", "sig:valid_secret:user1", "forged_token", ""])
        elif "secret" in arg_name.lower():
            candidates.extend(["valid_secret", "wrong_secret"])
        else:
            candidates.extend(["standard", "default", ""])
        hs = _hypothesis_sample_for_type("str", seed_int)
        if hs is not None:
            candidates.append(hs)
    elif ann.startswith("list[int]"):
        candidates.extend([[], [10, 20]])
    elif ann.startswith("list[str]"):
        candidates.extend([[], ["a", "b"]])
    elif ann.startswith("dict"):
        candidates.extend([{}, {"key": "value"}])
    else:
        # Unsupported complex object/dataclass parameter -> cannot safely synthesize primitive probe
        return []

    # Deduplicate preserving order
    deduped: list[Any] = []
    for v in candidates:
        if not any(type(v) is type(x) and v == x for x in deduped):
            deduped.append(v)
    if not deduped:
        deduped.append(rng.randint(1, 100))
    return deduped


def synthesize_probes_for_file(
    file_path: str | Path,
    max_probes_per_fn: int = 5,
) -> dict[str, list[str]]:
    """Synthesize deterministic, branch-covering call expressions for pure undocumented Python functions."""
    path = Path(file_path).resolve()
    if not path.exists() or path.suffix != ".py":
        return {}
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return {}

    out: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
            continue
        safe, _reason = is_safe_to_auto_probe(node)
        if not safe:
            continue

        # Skip functions requiring *args / **kwargs or zero args with unknown side effects
        pos_args = node.args.posonlyargs + node.args.args
        if not pos_args or node.args.kwonlyargs:
            continue

        harvested = _harvest_ast_literals(node)
        base_seed = int(hashlib.sha256(f"{path.name}::{node.name}".encode("utf-8")).hexdigest()[:8], 16)

        arg_pools: list[list[Any]] = []
        can_synthesize = True
        for idx, arg in enumerate(pos_args):
            ann = ast.unparse(arg.annotation) if arg.annotation is not None else ""
            pool = _candidate_values_for_arg(arg.arg, ann, harvested, base_seed + idx * 31)
            if not pool:
                can_synthesize = False
                break
            arg_pools.append(pool)

        if not can_synthesize:
            continue

        # Build up to `max_probes_per_fn` diverse tuples covering harvested literals & boundaries
        exprs: list[str] = []
        max_len = max(len(p) for p in arg_pools)
        for i in range(min(max_probes_per_fn, max(max_len, 3))):
            vals = [pool[i % len(pool)] for pool in arg_pools]
            arg_str = ", ".join(repr(v) for v in vals)
            expr = f"{node.name}({arg_str})"
            if expr not in exprs:
                exprs.append(expr)

        # Also explicitly add a combination pairing each harvested literal on arg 0 with arg 1..N defaults
        if arg_pools and len(exprs) < max_probes_per_fn:
            for v0 in arg_pools[0]:
                vals = [v0] + [pool[0] for pool in arg_pools[1:]]
                expr = f"{node.name}({', '.join(repr(v) for v in vals)})"
                if expr not in exprs:
                    exprs.append(expr)
                if len(exprs) >= max_probes_per_fn:
                    break

        if exprs:
            out[node.name] = exprs[:max_probes_per_fn]
    return out
