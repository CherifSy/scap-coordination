"""Automatic SCAP middleware: AST symbol contract discovery + pre/post-edit & stop hooks."""

from .ast_contracts import FileContractAnalysis, SymbolSignature, analyze_python_file
from .hooks import HookDecision, SCAPMiddleware

__all__ = [
    "FileContractAnalysis",
    "HookDecision",
    "SCAPMiddleware",
    "SymbolSignature",
    "analyze_python_file",
]
