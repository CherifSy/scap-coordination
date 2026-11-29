"""Hardened Python AST contract & cross-file dependency extractor.

v0.3 Fixes:
- Enforces strict workspace containment (never resolves imports outside workspace_root).
- Supports `from . import models`, `import pkg.models as m`, and `from .models import *`.
- Captures function parameter defaults & decorators.
"""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SymbolSignature:
    contract_id: str
    rel_path: str
    symbol_name: str
    kind: str
    spec: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DependencyEdge:
    source_rel_path: str
    target_contract_id: str
    target_rel_path: str
    symbol_name: str


@dataclass(frozen=True)
class FileContractAnalysis:
    rel_path: str
    exports: tuple[SymbolSignature, ...]
    dependencies: tuple[DependencyEdge, ...]
    syntax_error: str = ""


def _unparse_safe(node: ast.AST | None) -> str:
    if node is None:
        return ""
    try:
        return ast.unparse(node)
    except Exception:  # noqa: BLE001
        return "<expr>"


def _is_within_workspace(path: Path, workspace_root: Path) -> bool:
    try:
        path.resolve().relative_to(workspace_root.resolve())
        return True
    except ValueError:
        return False


def _extract_fn_signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    args: list[dict[str, str]] = []
    pos_args = fn.args.posonlyargs + fn.args.args
    defaults = [None] * (len(pos_args) - len(fn.args.defaults)) + list(fn.args.defaults)
    for a, d in zip(pos_args, defaults):
        entry = {"name": a.arg, "annotation": _unparse_safe(a.annotation)}
        if d is not None:
            entry["default"] = _unparse_safe(d)
        args.append(entry)
    for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults):
        entry = {"name": a.arg, "annotation": _unparse_safe(a.annotation)}
        if d is not None:
            entry["default"] = _unparse_safe(d)
        args.append(entry)
    if fn.args.vararg:
        args.append({"name": "*" + fn.args.vararg.arg, "annotation": _unparse_safe(fn.args.vararg.annotation)})
    if fn.args.kwarg:
        args.append({"name": "**" + fn.args.kwarg.arg, "annotation": _unparse_safe(fn.args.kwarg.annotation)})
    return {
        "kind": "async_function" if isinstance(fn, ast.AsyncFunctionDef) else "function",
        "args": args,
        "returns": _unparse_safe(fn.returns),
    }


def _extract_class_signature(cls: ast.ClassDef) -> dict[str, Any]:
    fields: list[dict[str, str]] = []
    methods: dict[str, dict[str, Any]] = {}
    for stmt in cls.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            fields.append(
                {
                    "name": stmt.target.id,
                    "annotation": _unparse_safe(stmt.annotation),
                    "default": _unparse_safe(stmt.value),
                }
            )
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not stmt.name.startswith("_") or stmt.name == "__init__":
                methods[stmt.name] = _extract_fn_signature(stmt)
    return {
        "kind": "class",
        "bases": [_unparse_safe(b) for b in cls.bases],
        "decorators": [_unparse_safe(d) for d in cls.decorator_list],
        "fields": fields,
        "methods": methods,
    }


def _normalize_rel(path: Path, workspace_root: Path) -> str:
    try:
        return path.resolve().relative_to(workspace_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _resolve_import_target(
    importer_path: Path,
    workspace_root: Path,
    module: str | None,
    level: int,
) -> Path | None:
    if level > 0:
        base = importer_path.parent
        for _ in range(level - 1):
            base = base.parent
        parts = module.split(".") if module else []
        candidate = base.joinpath(*parts)
    else:
        if not module:
            return None
        parts = module.split(".")
        candidate = workspace_root.joinpath(*parts)

    py_file = candidate.with_suffix(".py")
    if py_file.is_file() and _is_within_workspace(py_file, workspace_root):
        return py_file
    init_file = candidate / "__init__.py"
    if init_file.is_file() and _is_within_workspace(init_file, workspace_root):
        return init_file
    return None


def _list_exported_names(py_file: Path) -> list[str]:
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    except (OSError, SyntaxError):
        return []
    names: list[str] = []
    for n in tree.body:
        if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_"):
            names.append(n.name)
    return names


def make_symbol_contract_id(rel_path: str, symbol_name: str) -> str:
    return f"sym:{rel_path}::{symbol_name}"


def analyze_python_file(file_path: str | Path, workspace_root: str | Path) -> FileContractAnalysis:
    path = Path(file_path).resolve()
    root = Path(workspace_root).resolve()
    rel_path = _normalize_rel(path, root)

    if not path.exists() or path.suffix != ".py" or not _is_within_workspace(path, root):
        return FileContractAnalysis(rel_path=rel_path, exports=(), dependencies=())

    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        return FileContractAnalysis(
            rel_path=rel_path,
            exports=(),
            dependencies=(),
            syntax_error=f"SyntaxError line {exc.lineno}: {exc.msg}",
        )

    exports: list[SymbolSignature] = []
    dependencies: list[DependencyEdge] = []
    seen_dep_ids: set[str] = set()

    def _add_dep(target_rel: str, sym_name: str) -> None:
        cid = make_symbol_contract_id(target_rel, sym_name)
        if cid not in seen_dep_ids:
            seen_dep_ids.add(cid)
            dependencies.append(
                DependencyEdge(
                    source_rel_path=rel_path,
                    target_contract_id=cid,
                    target_rel_path=target_rel,
                    symbol_name=sym_name,
                )
            )

    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            exports.append(
                SymbolSignature(
                    contract_id=make_symbol_contract_id(rel_path, node.name),
                    rel_path=rel_path,
                    symbol_name=node.name,
                    kind="class",
                    spec=_extract_class_signature(node),
                )
            )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            exports.append(
                SymbolSignature(
                    contract_id=make_symbol_contract_id(rel_path, node.name),
                    rel_path=rel_path,
                    symbol_name=node.name,
                    kind="function",
                    spec=_extract_fn_signature(node),
                )
            )
        elif isinstance(node, ast.Import):
            # Support `import pkg.models as m` -> subscribe to exported symbols in pkg/models.py
            for alias in node.names:
                target_file = _resolve_import_target(path, root, alias.name, 0)
                if target_file is not None:
                    t_rel = _normalize_rel(target_file, root)
                    for sym_name in _list_exported_names(target_file):
                        _add_dep(t_rel, sym_name)
        elif isinstance(node, ast.ImportFrom):
            # Handle `from . import models` (module is None, alias.name is a sibling .py file!)
            if node.module is None and node.level > 0:
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    sub_target = _resolve_import_target(path, root, alias.name, node.level)
                    if sub_target is not None:
                        t_rel = _normalize_rel(sub_target, root)
                        for sym_name in _list_exported_names(sub_target):
                            _add_dep(t_rel, sym_name)
                continue

            target_file = _resolve_import_target(path, root, node.module, node.level)
            if target_file is None:
                continue
            target_rel = _normalize_rel(target_file, root)
            for alias in node.names:
                if alias.name == "*":
                    for sym_name in _list_exported_names(target_file):
                        _add_dep(target_rel, sym_name)
                else:
                    _add_dep(target_rel, alias.name)

    return FileContractAnalysis(
        rel_path=rel_path,
        exports=tuple(exports),
        dependencies=tuple(dependencies),
    )


def scan_workspace_contracts(workspace_root: str | Path) -> list[FileContractAnalysis]:
    root = Path(workspace_root).resolve()
    results: list[FileContractAnalysis] = []
    for py_file in sorted(root.rglob("*.py")):
        rel_parts = py_file.relative_to(root).parts
        if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        results.append(analyze_python_file(py_file, root))
    return results
