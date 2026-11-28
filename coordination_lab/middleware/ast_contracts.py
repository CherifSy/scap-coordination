"""Automatic Python AST contract & cross-file dependency extractor (zero external deps).

Eliminates manual contract declarations:
- Extracts canonical public signatures for classes (fields + methods) and functions.
- Resolves local relative/package imports (`from .models import SettlementRecord`) into
  explicit `(target_rel_path, symbol_name)` dependency edges.
"""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class SymbolSignature:
    contract_id: str  # e.g. "sym:payment_service/models.py::SettlementRecord"
    rel_path: str
    symbol_name: str
    kind: str  # "class" | "function"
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


def _extract_fn_signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    args: list[dict[str, str]] = []
    for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs:
        args.append({"name": a.arg, "annotation": _unparse_safe(a.annotation)})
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
        rel = path.resolve().relative_to(workspace_root.resolve())
        return rel.as_posix()
    except ValueError:
        return path.as_posix()


def _resolve_import_target(
    importer_path: Path,
    workspace_root: Path,
    module: str | None,
    level: int,
) -> Path | None:
    """Resolve a local Python import (`from .models import X` or `from pkg.models import X`)."""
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
    if py_file.exists():
        return py_file
    init_file = candidate / "__init__.py"
    if init_file.exists():
        return init_file
    return None


def make_symbol_contract_id(rel_path: str, symbol_name: str) -> str:
    return f"sym:{rel_path}::{symbol_name}"


def analyze_python_file(file_path: str | Path, workspace_root: str | Path) -> FileContractAnalysis:
    """Parse a Python source file to extract exported symbol contracts and local symbol imports."""
    path = Path(file_path).resolve()
    root = Path(workspace_root).resolve()
    rel_path = _normalize_rel(path, root)

    if not path.exists() or path.suffix != ".py":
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

    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            cid = make_symbol_contract_id(rel_path, node.name)
            exports.append(
                SymbolSignature(
                    contract_id=cid,
                    rel_path=rel_path,
                    symbol_name=node.name,
                    kind="class",
                    spec=_extract_class_signature(node),
                )
            )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            cid = make_symbol_contract_id(rel_path, node.name)
            exports.append(
                SymbolSignature(
                    contract_id=cid,
                    rel_path=rel_path,
                    symbol_name=node.name,
                    kind="function",
                    spec=_extract_fn_signature(node),
                )
            )
        elif isinstance(node, ast.ImportFrom):
            target_file = _resolve_import_target(path, root, node.module, node.level)
            if target_file is None:
                continue
            target_rel = _normalize_rel(target_file, root)
            for alias in node.names:
                if alias.name == "*":
                    continue
                dependencies.append(
                    DependencyEdge(
                        source_rel_path=rel_path,
                        target_contract_id=make_symbol_contract_id(target_rel, alias.name),
                        target_rel_path=target_rel,
                        symbol_name=alias.name,
                    )
                )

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
