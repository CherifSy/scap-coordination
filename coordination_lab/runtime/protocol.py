"""Layer 2 (Phase 1): Schema-enforced Coordination Protocol uniting L1, L3, L4, and Logging."""

from __future__ import annotations

from dataclasses import dataclass
import uuid
from typing import Any

from .arbiter import Arbiter
from .diff_bus import DiffBus, UnverifiedFactError
from .models import (
    ArbiterRuling,
    Assumption,
    ConflictReport,
    Contract,
    ContractDelta,
    DeadEnd,
    InvalidationEvent,
    Lease,
    LeaseMode,
    RulingDecision,
    VerifiedFact,
)
from .state_graph import CASConflictError, LeaseConflictError, StateGraph
from .trajectory import TrajectoryLogger


@dataclass(frozen=True)
class ProtocolActionResult:
    ok: bool
    message: str
    data: Any = None
    ruling: ArbiterRuling | None = None
    invalidations: tuple[InvalidationEvent, ...] = ()


class SCAPProtocol:
    """Single boundary gateway through which all worker agents coordinate.

    Enforces:
    - Automatic invalidation check before every mutating or read step.
    - Mandatory exclusive lease + optimistic CAS + Layer-4 Arbiter check on Contract commits.
    - Mandatory evidence hashes on Layer-3 VerifiedFacts.
    - Automatic Layer-2 trajectory recording for future team-outcome DPO/RL training.
    """

    def __init__(
        self,
        state_graph: StateGraph,
        diff_bus: DiffBus,
        arbiter: Arbiter,
        trajectory: TrajectoryLogger,
    ) -> None:
        self.state = state_graph
        self.diff_bus = diff_bus
        self.arbiter = arbiter
        self.trajectory = trajectory

    def sync_agent(self, agent_id: str) -> list[InvalidationEvent]:
        """Interrupt/notify an agent with any invalidated assumptions before its next step."""
        events = self.state.poll_invalidations(agent_id, advance_cursor=True)
        for ev in events:
            self.trajectory.record(
                agent_id=agent_id,
                action="sync_invalidation",
                outcome="early_invalidation_ack",
                reward_signal=+0.5,
                payload={"contract_id": ev.contract_id, "new_version": ev.new_version, "reason": ev.reason},
            )
        return events

    def claim_lease(
        self,
        agent_id: str,
        resource_key: str,
        mode: LeaseMode = LeaseMode.EXCLUSIVE,
        ttl_seconds: float = 30.0,
    ) -> ProtocolActionResult:
        try:
            lease: Lease = self.state.acquire_lease(resource_key, agent_id, mode=mode, ttl_seconds=ttl_seconds)
            self.trajectory.record(
                agent_id=agent_id,
                action="claim_lease",
                outcome="lease_acquired",
                reward_signal=+0.1,
                payload={"contract_id": resource_key, "mode": mode.value},
            )
            return ProtocolActionResult(ok=True, message="Lease acquired.", data=lease)
        except LeaseConflictError as exc:
            self.trajectory.record(
                agent_id=agent_id,
                action="claim_lease",
                outcome="lease_violation",
                reward_signal=-0.5,
                payload={"contract_id": resource_key, "error": str(exc)},
            )
            return ProtocolActionResult(ok=False, message=str(exc))

    def release_lease(self, agent_id: str, resource_key: str) -> None:
        self.state.release_lease(resource_key, agent_id)

    def declare_assumption(
        self,
        agent_id: str,
        contract_id: str,
        expected_version: int,
        premise: str,
    ) -> ProtocolActionResult:
        assumption: Assumption = self.state.register_assumption(
            agent_id=agent_id,
            contract_id=contract_id,
            expected_version=expected_version,
            premise=premise,
        )
        ok = assumption.status.value == "active"
        self.trajectory.record(
            agent_id=agent_id,
            action="declare_assumption",
            outcome="assumption_active" if ok else "stale_assumption_registered",
            reward_signal=+0.2 if ok else -0.6,
            payload={
                "contract_id": contract_id,
                "expected_version": expected_version,
                "status": assumption.status.value,
            },
        )
        return ProtocolActionResult(
            ok=ok,
            message="Assumption active." if ok else assumption.invalidation_reason,
            data=assumption,
        )

    def publish_fact(
        self,
        agent_id: str,
        subject: str,
        claim: dict[str, Any],
        evidence_command: str,
        evidence_output: str,
        verified_by_runtime: bool = False,
    ) -> ProtocolActionResult:
        try:
            fact: VerifiedFact = self.diff_bus.publish_fact(
                agent_id=agent_id,
                subject=subject,
                claim=claim,
                evidence_command=evidence_command,
                evidence_output=evidence_output,
                verified_by_runtime=verified_by_runtime,
            )
            self.trajectory.record(
                agent_id=agent_id,
                action="publish_fact",
                outcome="verified_fact_published",
                reward_signal=+0.4,
                payload={
                    "subject": subject,
                    "fact_id": fact.fact_id,
                    "evidence_hash": fact.evidence_hash,
                    "verified_by_runtime": verified_by_runtime,
                },
            )
            return ProtocolActionResult(ok=True, message="VerifiedFact published.", data=fact)
        except UnverifiedFactError as exc:
            self.trajectory.record(
                agent_id=agent_id,
                action="publish_fact",
                outcome="unverified_fact_rejected",
                reward_signal=-1.0,
                payload={"subject": subject, "error": str(exc)},
            )
            return ProtocolActionResult(ok=False, message=str(exc))

    def publish_dead_end(
        self,
        agent_id: str,
        scope: str,
        hypothesis_key: str,
        falsifying_evidence: str,
    ) -> ProtocolActionResult:
        dead_end: DeadEnd = self.diff_bus.publish_dead_end(
            agent_id=agent_id,
            scope=scope,
            hypothesis_key=hypothesis_key,
            falsifying_evidence=falsifying_evidence,
        )
        self.trajectory.record(
            agent_id=agent_id,
            action="publish_dead_end",
            outcome="dead_end_shared",
            reward_signal=+0.5,
            payload={"scope": scope, "hypothesis_key": hypothesis_key},
        )
        return ProtocolActionResult(ok=True, message="DeadEnd recorded.", data=dead_end)

    def commit_contract_delta(self, delta: ContractDelta) -> ProtocolActionResult:
        """Gate a contract mutation through L4 Arbiter + L1 Lease/CAS + Invalidation Bus."""
        live_contract = self.state.get_contract(delta.contract_id)
        if live_contract is None:
            return ProtocolActionResult(ok=False, message=f"Unknown contract '{delta.contract_id}'.")

        supporting_facts = []
        for fid in delta.evidence_fact_ids:
            f = self.diff_bus.get_fact(fid)
            if f is None:
                self.trajectory.record(
                    agent_id=delta.author_agent,
                    action="commit_contract_delta",
                    outcome="missing_evidence_rejected",
                    reward_signal=-0.8,
                    payload={"contract_id": delta.contract_id, "missing_fact_id": fid},
                )
                return ProtocolActionResult(ok=False, message=f"Referenced fact '{fid}' not found.")
            supporting_facts.append(f)

        all_contracts = {c.contract_id: c for c in self.state.list_contracts()}
        ruling = self.arbiter.evaluate_contract_delta(
            delta=delta,
            live_contract=live_contract,
            all_contracts=all_contracts,
            supporting_facts=supporting_facts,
        )
        if ruling.decision != RulingDecision.APPROVED:
            self.trajectory.record(
                agent_id=delta.author_agent,
                action="commit_contract_delta",
                outcome="arbiter_rejected",
                reward_signal=-1.0,
                payload={
                    "contract_id": delta.contract_id,
                    "reason": ruling.reason,
                    "proposed_spec": delta.proposed_spec,
                },
            )
            return ProtocolActionResult(ok=False, message=ruling.reason, ruling=ruling)

        try:
            updated, event = self.state.update_contract_cas(
                contract_id=delta.contract_id,
                expected_version=delta.expected_version,
                new_spec=delta.proposed_spec,
                updater_agent=delta.author_agent,
                reason=delta.rationale,
                require_exclusive_lease=True,
            )
        except (CASConflictError, LeaseConflictError) as exc:
            outcome = "cas_conflict" if isinstance(exc, CASConflictError) else "lease_violation"
            self.trajectory.record(
                agent_id=delta.author_agent,
                action="commit_contract_delta",
                outcome=outcome,
                reward_signal=-0.8,
                payload={"contract_id": delta.contract_id, "error": str(exc)},
            )
            return ProtocolActionResult(ok=False, message=str(exc), ruling=ruling)

        self.trajectory.record(
            agent_id=delta.author_agent,
            action="commit_contract_delta",
            outcome="clean_commit",
            reward_signal=+1.0,
            payload={
                "contract_id": updated.contract_id,
                "new_version": updated.version,
                "invalidated_agents": list(event.affected_agents) if event else [],
            },
        )
        return ProtocolActionResult(
            ok=True,
            message=f"Committed '{updated.contract_id}' v{updated.version}.",
            data=updated,
            ruling=ruling,
            invalidations=(event,) if event else (),
        )

    def escalate_conflict(
        self,
        contract_id: str,
        challenger_agent: str,
        target_agent: str,
        challenger_spec: dict[str, Any],
        target_spec: dict[str, Any],
        challenger_fact_ids: list[str],
        target_fact_ids: list[str],
    ) -> ProtocolActionResult:
        """Invoke Layer-4 isolated arbitration on a disputed specification."""
        live_contract = self.state.get_contract(contract_id)
        if live_contract is None:
            return ProtocolActionResult(ok=False, message=f"Unknown contract '{contract_id}'.")

        c_facts = tuple(f for fid in challenger_fact_ids if (f := self.diff_bus.get_fact(fid)) is not None)
        t_facts = tuple(f for fid in target_fact_ids if (f := self.diff_bus.get_fact(fid)) is not None)
        report = ConflictReport(
            conflict_id=f"conf_{uuid.uuid4().hex[:8]}",
            contract_id=contract_id,
            challenger_agent=challenger_agent,
            target_agent=target_agent,
            challenger_spec=challenger_spec,
            target_spec=target_spec,
            challenger_evidence=c_facts,
            target_evidence=t_facts,
        )
        ruling = self.arbiter.arbitrate_conflict(report, live_contract)
        self.trajectory.record(
            agent_id=challenger_agent,
            action="escalate_conflict",
            outcome=f"arbiter_{ruling.decision.value}",
            reward_signal=+0.8 if ruling.decision == RulingDecision.APPROVED else -0.2,
            payload={"contract_id": contract_id, "tier": ruling.tier, "reason": ruling.reason},
        )
        return ProtocolActionResult(
            ok=ruling.decision == RulingDecision.APPROVED,
            message=ruling.reason,
            data=ruling.winning_spec,
            ruling=ruling,
        )
