"""Typed data models for the 4-pillar SCAP coordination runtime."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import json
import time
from typing import Any


class AssumptionStatus(str, Enum):
    ACTIVE = "active"
    INVALIDATED = "invalidated"
    SUPERSEDED = "superseded"


class LeaseMode(str, Enum):
    READ = "read"
    EXCLUSIVE = "exclusive"


class RulingDecision(str, Enum):
    APPROVED = "approved"
    REJECTED = "rejected"
    NEEDS_EVIDENCE = "needs_evidence"


def now_ts() -> float:
    return time.time()


def compute_evidence_hash(command: str, output: str) -> str:
    payload = f"{command}\n---\n{output}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


@dataclass(frozen=True)
class Contract:
    """Shared versioned interface or invariant between agents."""

    contract_id: str
    version: int
    spec: dict[str, Any]
    owner_agent: str
    validator_name: str = ""
    status: str = "active"
    updated_at: float = field(default_factory=now_ts)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Assumption:
    """Explicit dependency an agent holds on a Contract or premise."""

    assumption_id: str
    agent_id: str
    contract_id: str
    expected_version: int
    premise: str
    status: AssumptionStatus = AssumptionStatus.ACTIVE
    invalidation_reason: str = ""
    created_at: float = field(default_factory=now_ts)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass(frozen=True)
class Lease:
    """Time-bounded ownership lock on a shared resource or contract scope."""

    resource_key: str
    holder_agent: str
    mode: LeaseMode
    base_version: int
    acquired_at: float
    expires_at: float

    def is_expired(self, at_ts: float | None = None) -> bool:
        t = now_ts() if at_ts is None else at_ts
        return t >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["mode"] = self.mode.value
        return d


@dataclass(frozen=True)
class InvalidationEvent:
    """Deterministic notification fired when a Contract bumps or an Assumption fails."""

    event_id: int
    trigger_agent: str
    contract_id: str
    old_version: int
    new_version: int
    affected_agents: tuple[str, ...]
    affected_assumptions: tuple[str, ...]
    delta_payload: dict[str, Any]
    reason: str
    created_at: float = field(default_factory=now_ts)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["affected_agents"] = list(self.affected_agents)
        d["affected_assumptions"] = list(self.affected_assumptions)
        return d


@dataclass(frozen=True)
class VerifiedFact:
    """Layer-3 typed fact backed by executable evidence (no unverified prose)."""

    fact_id: str
    agent_id: str
    subject: str
    claim: dict[str, Any]
    evidence_command: str
    evidence_output: str
    evidence_hash: str
    created_at: float = field(default_factory=now_ts)
    verified_by_runtime: bool = False

    @classmethod
    def create(
        cls,
        fact_id: str,
        agent_id: str,
        subject: str,
        claim: dict[str, Any],
        evidence_command: str,
        evidence_output: str,
        verified_by_runtime: bool = False,
    ) -> "VerifiedFact":
        if not evidence_command.strip() or not evidence_output.strip():
            raise ValueError("VerifiedFact requires non-empty evidence_command and evidence_output.")
        return cls(
            fact_id=fact_id,
            agent_id=agent_id,
            subject=subject,
            claim=claim,
            evidence_command=evidence_command,
            evidence_output=evidence_output,
            evidence_hash=compute_evidence_hash(evidence_command, evidence_output),
            verified_by_runtime=verified_by_runtime,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DeadEnd:
    """Layer-3 record of a falsified hypothesis so peers skip redundant exploration."""

    dead_end_id: str
    agent_id: str
    scope: str
    hypothesis_key: str
    falsifying_evidence: str
    created_at: float = field(default_factory=now_ts)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ContractDelta:
    """Layer-3 structured diff proposing a change to a shared Contract."""

    contract_id: str
    expected_version: int
    proposed_spec: dict[str, Any]
    author_agent: str
    rationale: str
    evidence_fact_ids: tuple[str, ...] = ()

    def canonical_json(self) -> str:
        return json.dumps(self.proposed_spec, sort_keys=True)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["evidence_fact_ids"] = list(self.evidence_fact_ids)
        return d


@dataclass(frozen=True)
class ConflictReport:
    """Explicitly escalated disagreement between agents for Tier-B isolated arbitration."""

    conflict_id: str
    contract_id: str
    challenger_agent: str
    target_agent: str
    challenger_spec: dict[str, Any]
    target_spec: dict[str, Any]
    challenger_evidence: tuple[VerifiedFact, ...]
    target_evidence: tuple[VerifiedFact, ...]
    created_at: float = field(default_factory=now_ts)


@dataclass(frozen=True)
class ArbiterRuling:
    """Binding output from Layer-4 deterministic check or isolated Tier-B verifier."""

    tier: str  # "tier_a_deterministic" | "tier_b_isolated"
    decision: RulingDecision
    reason: str
    winning_spec: dict[str, Any] | None = None
    check_outputs: dict[str, str] = field(default_factory=dict)
    isolated_context_verified: bool = True

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["decision"] = self.decision.value
        return d
