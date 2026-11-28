"""SCAP (State-Contract-Arbiter-Policy) multi-agent coordination runtime."""

from .arbiter import Arbiter, DeterministicCheck, IsolatedArbiterFn, make_subprocess_validator
from .diff_bus import DiffBus
from .models import (
    ArbiterRuling,
    Assumption,
    AssumptionStatus,
    ConflictReport,
    Contract,
    ContractDelta,
    DeadEnd,
    InvalidationEvent,
    Lease,
    LeaseMode,
    VerifiedFact,
)
from .protocol import ProtocolActionResult, SCAPProtocol
from .state_graph import CASConflictError, LeaseConflictError, StateGraph
from .trajectory import TrajectoryLogger
from .workspace import SCAPWorkspace, compute_file_sha256

__all__ = [
    "Arbiter",
    "ArbiterRuling",
    "Assumption",
    "AssumptionStatus",
    "CASConflictError",
    "ConflictReport",
    "Contract",
    "ContractDelta",
    "DeadEnd",
    "DeterministicCheck",
    "DiffBus",
    "InvalidationEvent",
    "IsolatedArbiterFn",
    "Lease",
    "LeaseConflictError",
    "LeaseMode",
    "ProtocolActionResult",
    "SCAPProtocol",
    "SCAPWorkspace",
    "StateGraph",
    "TrajectoryLogger",
    "VerifiedFact",
    "compute_file_sha256",
    "make_subprocess_validator",
]
