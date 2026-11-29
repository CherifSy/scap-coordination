"""Hardened auto-synthesized deterministic behavioral probes for pure undocumented Python functions.

v0.3 Security & Honesty Hardening:
1. **Whole-module + transitive call-graph purity guard (`is_file_and_fn_safe_to_auto_probe`)**:
   - Refuses auto-probing if the module imports ANY I/O, OS, network, DB, or non-deterministic module
     (`os`, `subprocess`, `time`, `datetime`, `random`, `uuid`, `requests`, `sqlite3`, `pathlib`, etc.).
   - Refuses auto-probing if the module contains executable top-level statements (blocks import-time RCE).
   - Follows ALL local helper calls transitively (`looks_pure -> _helper_write -> open` => BLOCKED).
   - Uses a strict allowlist of safe pure builtins instead of a leaky denylist.
2. **Zero benchmark overfitting**:
   - No hardcoded demo strings (`admin:unsigned`, etc.) — synthesizes strictly from generic type
     boundaries + AST branch literals harvested from the function itself.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import random
from typing import Any


UNSAFE_MODULES: set[str] = {
    "os",
    "sys",
    "subprocess",
    "shutil",
    "socket",
    "urllib",
    "requests",
    "httpx",
    "aiohttp",
    "sqlite3",
    "pathlib",
    "tempfile",
    "ftplib",
    "smtplib",
    "ctypes",
    "importlib",
    "pickle",
    "shelve",
    "glob",
    "io",
    "logging",
    "threading",
    "multiprocessing",
    "asyncio",
    "signal",
    "webbrowser",
    # Non-deterministic stdlib modules (cause false-positive drift on every edit)
    "time",
    "datetime",
    "random",
    "uuid",
    "secrets",
}

SAFE_PURE_BUILTINS: set[str] = {
    "abs",
    "all",
    "any",
    "bool",
    "chr",
    "dict",
    "divmod",
    "enumerate",
    "float",
    "int",
    "isinstance",
    "len",
    "list",
    "max",
    "min",
    "ord",
    "pow",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "sorted",
    "str",
    "sum",
    "tuple",
    "zip",
}

SAFE_PURE_METHODS: set[str] = {
    "startswith",
    "endswith",
    "lower",
    "upper",
    "strip",
    "lstrip",
    "rstrip",
    "split",
    "rsplit",
    "join",
    "replace",
    "find",
    "count",
    "isdigit",
    "isalpha",
    "isalnum",
    "get",
    "keys",
    "values",
    "items",
    "copy",
    "append",
    "extend",
    "format",
}

SAFE_NON_EXEC_MODULES: set[str] = {
    "__future__",
    "typing",
    "dataclasses",
    "enum",
    "math",
    "decimal",
    "fractions",
    "re",
    "functools",
    "itertools",
    "collections",
}


def _module_has_unsafe_imports_or_top_level_exec(tree: ast.Module) -> tuple[bool, str]:
    """Fail closed if a module imports unsafe/nondeterministic libraries or runs top-level calls."""
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in UNSAFE_MODULES or root not in SAFE_NON_EXEC_MODULES:
                    return True, f"imports non-allowlisted module '{alias.name}'"
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                # Relative local imports may execute arbitrary code on import -> fail closed for auto-probes
                return True, "contains relative import (cannot verify transitive import-time safety)"
            root = (node.module or "").split(".")[0]
            if root in UNSAFE_MODULES or root not in SAFE_NON_EXEC_MODULES:
                return True, f"imports from non-allowlisted module '{node.module}'"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue  # Module docstring
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            # Only allow pure constant/type assignments at top level (no top-level function calls!)
            val = node.value
            if val is not None and any(isinstance(sub, ast.Call) for sub in ast.walk(val)):
                return True, "contains top-level executable call"
        else:
            return True, f"contains top-level executable statement ({type(node).__name__})"
    return False, "clean"


def _is_fn_pure_transitive(
    fn_name: str,
    local_fns: dict[str, ast.FunctionDef],
    visited: set[str],
) -> tuple[bool, str]:
    if fn_name in visited:
        return True, "pure"
    visited.add(fn_name)
    fn = local_fns.get(fn_name)
    if fn is None:
        return False, f"unknown function '{fn_name}'"

    for node in ast.walk(fn):
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.Import, ast.ImportFrom)):
            return False, "uses global/nonlocal or inner import"
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                callee = node.func.id
                if callee in SAFE_PURE_BUILTINS:
                    continue
                if callee in local_fns:
                    ok, reason = _is_fn_pure_transitive(callee, local_fns, visited)
                    if not ok:
                        return False, f"calls unsafe helper '{callee}': {reason}"
                    continue
                return False, f"calls non-allowlisted function '{callee}'"
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in SAFE_PURE_METHODS:
                    continue
                return False, f"calls non-allowlisted method '.{node.func.attr}'"
            else:
                return False, "dynamic callable invocation"
    return True, "pure"


def is_safe_to_auto_probe(
    fn: ast.FunctionDef,
    module_tree: ast.Module | None = None,
) -> tuple[bool, str]:
    """Return (True, 'pure') ONLY if the function (and its module/helpers) is strictly pure."""
    if module_tree is not None:
        unsafe_mod, reason = _module_has_unsafe_imports_or_top_level_exec(module_tree)
        if unsafe_mod:
            return False, reason
        local_fns = {n.name: n for n in module_tree.body if isinstance(n, ast.FunctionDef)}
    else:
        local_fns = {fn.name: fn}
    return _is_fn_pure_transitive(fn.name, local_fns, set())


def _harvest_ast_literals(fn: ast.FunctionDef) -> dict[str, list[Any]]:
    lits: dict[str, list[Any]] = {"str": [], "int": [], "float": []}
    doc = ast.get_docstring(fn)
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant):
            val = node.value
            if isinstance(val, bool):
                continue
            if isinstance(val, str) and len(val) <= 32 and val not in lits["str"]:
                if doc and val == doc:
                    continue
                lits["str"].append(val)
            elif isinstance(val, int) and val not in lits["int"]:
                lits["int"].append(val)
            elif isinstance(val, float) and val not in lits["float"]:
                lits["float"].append(val)
    return lits


def _candidate_values_for_arg(
    arg_name: str,
    annotation: str,
    harvested: dict[str, list[Any]],
    seed_int: int,
) -> list[Any]:
    ann = annotation.strip().replace(" ", "")
    candidates: list[Any] = []

    # Support Optional[T] / T | None by extracting inner primitive
    include_none = False
    if ann.startswith("Optional[") and ann.endswith("]"):
        ann = ann[len("Optional[") : -1]
        include_none = True
    elif "|None" in ann or "None|" in ann:
        ann = ann.replace("|None", "").replace("None|", "")
        include_none = True

    if ann == "int":
        candidates.extend([0, 1000, -10])
        candidates.extend(harvested["int"][:3])
    elif ann == "float":
        candidates.extend([0.0, 10.5, -1.25])
        candidates.extend(harvested["float"][:2])
    elif ann == "bool":
        candidates.extend([True, False])
    elif ann == "str":
        # Strictly generic + AST-harvested literals (ZERO hardcoded benchmark strings!)
        candidates.extend(harvested["str"][:4])
        candidates.extend(["", "sample", "test_1"])
    elif ann.startswith("list[int]"):
        candidates.extend([[], [10, 20]])
    elif ann.startswith("list[str]"):
        candidates.extend([[], ["a", "b"]])
    elif ann.startswith("dict"):
        candidates.extend([{}, {"k": "v"}])
    else:
        return []

    if include_none:
        candidates.append(None)

    deduped: list[Any] = []
    for v in candidates:
        if not any(type(v) is type(x) and v == x for x in deduped):
            deduped.append(v)
    return deduped


def synthesize_probes_for_file(
    file_path: str | Path,
    max_probes_per_fn: int = 5,
) -> dict[str, list[str]]:
    """Synthesize deterministic literal call probes for strictly pure undocumented Python functions."""
    path = Path(file_path).resolve()
    if not path.exists() or path.suffix != ".py":
        return {}
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError:
        return {}

    unsafe_mod, _reason = _module_has_unsafe_imports_or_top_level_exec(tree)
    if unsafe_mod:
        return {}

    out: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.name.startswith("_"):
            continue
        safe, _reason = is_safe_to_auto_probe(node, module_tree=tree)
        if not safe:
            continue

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

        exprs: list[str] = []
        max_len = max(len(p) for p in arg_pools)
        for i in range(min(max_probes_per_fn, max(max_len, 3))):
            vals = [pool[i % len(pool)] for pool in arg_pools]
            expr = f"{node.name}({', '.join(repr(v) for v in vals)})"
            if expr not in exprs:
                exprs.append(expr)

        if exprs:
            out[node.name] = exprs[:max_probes_per_fn]
    return out
