"""Automatic SCAP middleware: AST symbol contract discovery + pre/post-edit & stop hooks."""

from .ast_contracts import FileContractAnalysis, SymbolSignature, analyze_python_file
from .hooks import HookDecision, SCAPMiddleware
from .worktree import BranchMergeCheck, WorktreeCoordinator

__all__ = [
    "BranchMergeCheck",
    "FileContractAnalysis",
    "HookDecision",
    "SCAPMiddleware",
    "SymbolSignature",
    "WorktreeCoordinator",
    "analyze_python_file",
]
