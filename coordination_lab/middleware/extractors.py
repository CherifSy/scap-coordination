"""Multi-language semantic contract & dependency extractors (Python, TypeScript/JS, JSON Schema)."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from .ast_contracts import (
    DependencyEdge,
    FileContractAnalysis,
    SymbolSignature,
    analyze_python_file,
    make_symbol_contract_id,
)

# TypeScript / JavaScript patterns (zero external deps)
TS_INTERFACE_RE = re.compile(
    r"export\s+interface\s+([A-Za-z_]\w*)\s*(?:extends\s+[^{]+)?\{([^}]*)\}",
    re.MULTILINE | re.DOTALL,
)
TS_TYPE_RE = re.compile(
    r"export\s+type\s+([A-Za-z_]\w*)\s*=\s*([^;]+);",
    re.MULTILINE,
)
TS_FUNC_RE = re.compile(
    r"export\s+(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*(?::\s*([^{;]+))?",
    re.MULTILINE,
)
TS_ARROW_EXPORT_RE = re.compile(
    r"export\s+const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s+)?\(([^)]*)\)\s*(?::\s*([^=]+))?\s*=>",
    re.MULTILINE,
)
TS_IMPORT_RE = re.compile(
    r"import\s+(?:type\s+)?\{([^}]+)\}\s+from\s+['\"](\.[^'\"]+)['\"]",
    re.MULTILINE,
)
TS_DEFAULT_IMPORT_RE = re.compile(
    r"import\s+(?:type\s+)?([A-Za-z_]\w*)\s+from\s+['\"](\.[^'\"]+)['\"]",
    re.MULTILINE,
)

# Terraform (.tf) contract patterns: variables, outputs (including value!), and local module calls
TF_VARIABLE_RE = re.compile(r'variable\s+"([^"]+)"\s*\{([^}]*)\}', re.MULTILINE | re.DOTALL)
TF_OUTPUT_RE = re.compile(r'output\s+"([^"]+)"\s*\{([^}]*)\}', re.MULTILINE | re.DOTALL)
TF_MODULE_RE = re.compile(r'module\s+"([^"]+)"\s*\{([^}]*)\}', re.MULTILINE | re.DOTALL)
TF_ATTR_RE = re.compile(r'^\s*(type|default|source|sensitive|value)\s*=\s*(.+)$', re.MULTILINE)


def _is_within_workspace(path: Path, workspace_root: Path) -> bool:
    try:
        path.resolve().relative_to(workspace_root.resolve())
        return True
    except ValueError:
        return False


def _normalize_rel(path: Path, workspace_root: Path) -> str:
    try:
        return path.resolve().relative_to(workspace_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _resolve_ts_import(importer: Path, rel_spec: str) -> Path | None:
    base = (importer.parent / rel_spec).resolve()
    for ext in ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        cand = Path(str(base) + ext)
        if cand.is_file():
            return cand
    for idx in ("index.ts", "index.tsx", "index.js", "index.mjs", "index.cjs"):
        cand = base / idx
        if cand.is_file():
            return cand
    return None


def analyze_typescript_file(file_path: str | Path, workspace_root: str | Path) -> FileContractAnalysis:
    path = Path(file_path).resolve()
    root = Path(workspace_root).resolve()
    rel = _normalize_rel(path, root)
    if not path.exists():
        return FileContractAnalysis(rel_path=rel, exports=(), dependencies=())

    text = path.read_text(encoding="utf-8", errors="replace")
    exports: list[SymbolSignature] = []
    deps: list[DependencyEdge] = []

    for m in TS_INTERFACE_RE.finditer(text):
        name, body = m.group(1), m.group(2)
        fields = []
        for raw_line in body.splitlines():
            line = raw_line.strip().rstrip(";,")
            if not line or line.startswith("//") or ":" not in line:
                continue
            fname, ftype = line.split(":", 1)
            fields.append({"name": fname.strip(), "type": ftype.strip()})
        exports.append(
            SymbolSignature(
                contract_id=make_symbol_contract_id(rel, name),
                rel_path=rel,
                symbol_name=name,
                kind="ts_interface",
                spec={"kind": "ts_interface", "fields": fields},
            )
        )

    for m in TS_TYPE_RE.finditer(text):
        name, definition = m.group(1), " ".join(m.group(2).split())
        exports.append(
            SymbolSignature(
                contract_id=make_symbol_contract_id(rel, name),
                rel_path=rel,
                symbol_name=name,
                kind="ts_type",
                spec={"kind": "ts_type", "definition": definition},
            )
        )

    for m in TS_FUNC_RE.finditer(text):
        name = m.group(1)
        params = [" ".join(p.split()) for p in m.group(2).split(",") if p.strip()]
        ret = " ".join((m.group(3) or "").split())
        exports.append(
            SymbolSignature(
                contract_id=make_symbol_contract_id(rel, name),
                rel_path=rel,
                symbol_name=name,
                kind="ts_function",
                spec={"kind": "ts_function", "params": params, "returns": ret},
            )
        )

    for m in TS_ARROW_EXPORT_RE.finditer(text):
        name = m.group(1)
        params = [" ".join(p.split()) for p in m.group(2).split(",") if p.strip()]
        ret = " ".join((m.group(3) or "").split())
        exports.append(
            SymbolSignature(
                contract_id=make_symbol_contract_id(rel, name),
                rel_path=rel,
                symbol_name=name,
                kind="ts_function",
                spec={"kind": "ts_function", "params": params, "returns": ret},
            )
        )

    for m in TS_IMPORT_RE.finditer(text):
        raw_syms, rel_spec = m.group(1), m.group(2)
        target = _resolve_ts_import(path, rel_spec)
        if target is None or not _is_within_workspace(target, root):
            continue
        target_rel = _normalize_rel(target, root)
        for item in raw_syms.split(","):
            sym = item.strip().split(" as ")[0].strip()
            if sym:
                deps.append(
                    DependencyEdge(
                        source_rel_path=rel,
                        target_contract_id=make_symbol_contract_id(target_rel, sym),
                        target_rel_path=target_rel,
                        symbol_name=sym,
                    )
                )

    for m in TS_DEFAULT_IMPORT_RE.finditer(text):
        sym, rel_spec = m.group(1), m.group(2)
        target = _resolve_ts_import(path, rel_spec)
        if target is None or not _is_within_workspace(target, root):
            continue
        target_rel = _normalize_rel(target, root)
        deps.append(
            DependencyEdge(
                source_rel_path=rel,
                target_contract_id=make_symbol_contract_id(target_rel, sym),
                target_rel_path=target_rel,
                symbol_name=sym,
            )
        )

    return FileContractAnalysis(rel_path=rel, exports=tuple(exports), dependencies=tuple(deps))


def analyze_json_schema_file(file_path: str | Path, workspace_root: str | Path) -> FileContractAnalysis:
    path = Path(file_path).resolve()
    root = Path(workspace_root).resolve()
    rel = _normalize_rel(path, root)
    if not path.exists():
        return FileContractAnalysis(rel_path=rel, exports=(), dependencies=())

    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return FileContractAnalysis(rel_path=rel, exports=(), dependencies=(), syntax_error=f"JSONDecodeError: {exc}")

    title = str(schema.get("title") or path.stem)
    spec: dict[str, Any] = {
        "kind": "json_schema",
        "type": schema.get("type", "object"),
        "required": sorted(schema.get("required", [])),
        "properties": {
            k: v.get("type", "any") if isinstance(v, dict) else str(v)
            for k, v in sorted((schema.get("properties") or {}).items())
        },
    }
    sym = SymbolSignature(
        contract_id=make_symbol_contract_id(rel, title),
        rel_path=rel,
        symbol_name=title,
        kind="json_schema",
        spec=spec,
    )
    return FileContractAnalysis(rel_path=rel, exports=(sym,), dependencies=())


def analyze_terraform_file(file_path: str | Path, workspace_root: str | Path) -> FileContractAnalysis:
    """Extract Terraform variable/output contracts and local module source dependencies."""
    path = Path(file_path).resolve()
    root = Path(workspace_root).resolve()
    rel = _normalize_rel(path, root)
    if not path.exists():
        return FileContractAnalysis(rel_path=rel, exports=(), dependencies=())

    text = path.read_text(encoding="utf-8", errors="replace")
    exports: list[SymbolSignature] = []
    deps: list[DependencyEdge] = []

    for m in TF_VARIABLE_RE.finditer(text):
        vname, body = m.group(1), m.group(2)
        attrs = {am.group(1): am.group(2).strip() for am in TF_ATTR_RE.finditer(body)}
        exports.append(
            SymbolSignature(
                contract_id=make_symbol_contract_id(rel, f"var.{vname}"),
                rel_path=rel,
                symbol_name=f"var.{vname}",
                kind="tf_variable",
                spec={"kind": "tf_variable", **attrs},
            )
        )

    for m in TF_OUTPUT_RE.finditer(text):
        oname, body = m.group(1), m.group(2)
        attrs = {am.group(1): am.group(2).strip() for am in TF_ATTR_RE.finditer(body)}
        exports.append(
            SymbolSignature(
                contract_id=make_symbol_contract_id(rel, f"output.{oname}"),
                rel_path=rel,
                symbol_name=f"output.{oname}",
                kind="tf_output",
                spec={"kind": "tf_output", **attrs},
            )
        )

    for m in TF_MODULE_RE.finditer(text):
        _mname, body = m.group(1), m.group(2)
        attrs = {am.group(1): am.group(2).strip().strip('"').strip("'") for am in TF_ATTR_RE.finditer(body)}
        src = attrs.get("source", "")
        if src.startswith("."):
            target_dir = (path.parent / src).resolve()
            if target_dir.is_dir() and _is_within_workspace(target_dir, root):
                for tf_file in sorted(target_dir.glob("*.tf")):
                    t_rel = _normalize_rel(tf_file, root)
                    t_text = tf_file.read_text(encoding="utf-8", errors="replace")
                    for vm in TF_VARIABLE_RE.finditer(t_text):
                        sym_name = f"var.{vm.group(1)}"
                        deps.append(
                            DependencyEdge(
                                source_rel_path=rel,
                                target_contract_id=make_symbol_contract_id(t_rel, sym_name),
                                target_rel_path=t_rel,
                                symbol_name=sym_name,
                            )
                        )
                    for om in TF_OUTPUT_RE.finditer(t_text):
                        sym_name = f"output.{om.group(1)}"
                        deps.append(
                            DependencyEdge(
                                source_rel_path=rel,
                                target_contract_id=make_symbol_contract_id(t_rel, sym_name),
                                target_rel_path=t_rel,
                                symbol_name=sym_name,
                            )
                        )

    return FileContractAnalysis(rel_path=rel, exports=tuple(exports), dependencies=tuple(deps))


JS_TS_EXTENSIONS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
SUPPORTED_EXTENSIONS = {".py", *JS_TS_EXTENSIONS, ".json", ".tf"}


def analyze_source_file(file_path: str | Path, workspace_root: str | Path) -> FileContractAnalysis:
    """Dispatch semantic contract extraction by file language."""
    p = Path(file_path)
    if p.suffix == ".py":
        return analyze_python_file(p, workspace_root)
    if p.suffix in JS_TS_EXTENSIONS:
        return analyze_typescript_file(p, workspace_root)
    if p.suffix == ".tf":
        return analyze_terraform_file(p, workspace_root)
    if p.name.endswith(".schema.json"):
        return analyze_json_schema_file(p, workspace_root)
    rel = _normalize_rel(p, Path(workspace_root))
    return FileContractAnalysis(rel_path=rel, exports=(), dependencies=())


def scan_multi_language_workspace(workspace_root: str | Path) -> list[FileContractAnalysis]:
    root = Path(workspace_root).resolve()
    out: list[FileContractAnalysis] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(root).parts
        if any(part.startswith(".") or part in {"__pycache__", "node_modules", ".terraform", "venv", ".venv"} for part in rel_parts):
            continue
        if path.suffix in {".py", *JS_TS_EXTENSIONS, ".tf"} or path.name.endswith(".schema.json"):
            out.append(analyze_source_file(path, root))
    return out
