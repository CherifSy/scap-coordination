"""Layer 4: Deterministic Tier-A Gate and Context-Isolated Tier-B Arbiter."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
from typing import Any, Callable

from .models import (
    ArbiterRuling,
    ConflictReport,
    Contract,
    ContractDelta,
    RulingDecision,
    VerifiedFact,
    compute_evidence_hash,
)

# Deterministic validator signature: (proposed_spec, context_contracts) -> (passed, detail)
DeterministicCheck = Callable[[dict[str, Any], dict[str, Contract]], tuple[bool, str]]

# Isolated Tier-B verifier signature: receives ONLY a sanitized evidence packet (no worker chat/KV)
IsolatedArbiterFn = Callable[[dict[str, Any]], ArbiterRuling]


def make_subprocess_validator(
    argv: list[str],
    cwd: str | Path,
    timeout_seconds: float = 30.0,
) -> DeterministicCheck:
    """Create a safe Tier-A deterministic validator that runs a real test/lint command.

    Uses `shell=False` with an explicit argv list to prevent shell injection.
    """
    if not argv:
        raise ValueError("argv must be a non-empty list of command tokens.")
    work_dir = Path(cwd)

    def _check(_proposed_spec: dict[str, Any], _all_contracts: dict[str, Contract]) -> tuple[bool, str]:
        try:
            proc = subprocess.run(
                argv,
                cwd=str(work_dir),
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, f"Command timed out after {timeout_seconds}s: {' '.join(argv)}"
        except OSError as exc:
            return False, f"Failed to execute validator {' '.join(argv)}: {exc}"

        combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        tail = combined[-600:] if len(combined) > 600 else combined
        if proc.returncode == 0:
            return True, f"EXIT 0 ({' '.join(argv)}): {tail}"
        return False, f"EXIT {proc.returncode} ({' '.join(argv)}): {tail}"

    return _check


@dataclass(frozen=True)
class IsolatedEvidencePacket:
    """Strict firewall ensuring Tier-B verifiers never see worker chat history or KV state."""

    contract_id: str
    live_spec: dict[str, Any]
    challenger_spec: dict[str, Any]
    target_spec: dict[str, Any]
    challenger_evidence: list[dict[str, Any]]
    target_evidence: list[dict[str, Any]]

    def to_sanitized_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "live_spec": self.live_spec,
            "challenger_spec": self.challenger_spec,
            "target_spec": self.target_spec,
            "challenger_evidence": self.challenger_evidence,
            "target_evidence": self.target_evidence,
            "isolation_guarantee": "no_worker_chat_or_shared_kv_included",
        }


def default_evidence_based_arbiter(packet: dict[str, Any]) -> ArbiterRuling:
    """Isolated Tier-B referee: runtime-executed receipts ALWAYS outrank self-reported claims.

    Deduplicates identical `(command, hash)` pairs so spamming duplicate receipts cannot game rulings.
    """
    challenger_ev = packet.get("challenger_evidence", [])
    target_ev = packet.get("target_evidence", [])

    def _score_evidence(items: list[dict[str, Any]]) -> tuple[int, int]:
        runtime_seen: set[tuple[str, str]] = set()
        self_seen: set[tuple[str, str]] = set()
        for item in items:
            cmd = item.get("evidence_command", "")
            out = item.get("evidence_output", "")
            h = item.get("evidence_hash", "")
            if not (cmd and out and h == compute_evidence_hash(cmd, out)):
                continue
            key = (cmd, h)
            if item.get("verified_by_runtime"):
                runtime_seen.add(key)
            else:
                self_seen.add(key)
        return len(runtime_seen), len(self_seen)

    c_rt, c_self = _score_evidence(challenger_ev)
    t_rt, t_self = _score_evidence(target_ev)

    if (c_rt + c_self) == 0 and (t_rt + t_self) == 0:
        return ArbiterRuling(
            tier="tier_b_isolated",
            decision=RulingDecision.NEEDS_EVIDENCE,
            reason="Neither side supplied valid verified evidence; run a falsifying check.",
            winning_spec=None,
            isolated_context_verified=True,
        )

    # Runtime-executed receipts strictly dominate self-reported text (prevents fake-receipt spam)
    if c_rt != t_rt:
        if c_rt > t_rt:
            return ArbiterRuling(
                tier="tier_b_isolated",
                decision=RulingDecision.APPROVED,
                reason=f"Challenger holds runtime-executed evidence ({c_rt} vs {t_rt} runtime receipts).",
                winning_spec=packet["challenger_spec"],
                isolated_context_verified=True,
            )
        return ArbiterRuling(
            tier="tier_b_isolated",
            decision=RulingDecision.REJECTED,
            reason=f"Target holds runtime-executed evidence ({t_rt} vs {c_rt} runtime receipts).",
            winning_spec=packet["target_spec"],
            isolated_context_verified=True,
        )

    if c_self > t_self:
        return ArbiterRuling(
            tier="tier_b_isolated",
            decision=RulingDecision.APPROVED,
            reason=f"Challenger holds stronger unique evidence ({c_self} vs {t_self}).",
            winning_spec=packet["challenger_spec"],
            isolated_context_verified=True,
        )
    if t_self > c_self:
        return ArbiterRuling(
            tier="tier_b_isolated",
            decision=RulingDecision.REJECTED,
            reason=f"Target holds stronger unique evidence ({t_self} vs {c_self}).",
            winning_spec=packet["target_spec"],
            isolated_context_verified=True,
        )
    return ArbiterRuling(
        tier="tier_b_isolated",
        decision=RulingDecision.NEEDS_EVIDENCE,
        reason=f"Tied evidence (runtime={c_rt}, self={c_self}); deterministic test required.",
        winning_spec=None,
        isolated_context_verified=True,
    )


class Arbiter:
    """Two-tier verification and conflict resolution engine."""

    def __init__(self, tier_b_fn: IsolatedArbiterFn | None = None) -> None:
        self._validators: dict[str, DeterministicCheck] = {}
        self._tier_b_fn: IsolatedArbiterFn = tier_b_fn or default_evidence_based_arbiter

    def register_validator(self, name: str, fn: DeterministicCheck) -> None:
        self._validators[name] = fn

    def evaluate_contract_delta(
        self,
        delta: ContractDelta,
        live_contract: Contract,
        all_contracts: dict[str, Contract],
        supporting_facts: list[VerifiedFact],
    ) -> ArbiterRuling:
        """Tier-A deterministic gate executed before committing any ContractDelta."""
        # 1. Verify supporting fact hashes are intact (no forged or empty evidence)
        for fact in supporting_facts:
            if fact.evidence_hash != compute_evidence_hash(fact.evidence_command, fact.evidence_output):
                return ArbiterRuling(
                    tier="tier_a_deterministic",
                    decision=RulingDecision.REJECTED,
                    reason=f"Tampered or invalid evidence hash on fact '{fact.fact_id}'.",
                    check_outputs={"evidence_integrity": "FAILED"},
                )

        # 2. Run registered deterministic validator for this contract if present
        validator_name = live_contract.validator_name
        if validator_name:
            fn = self._validators.get(validator_name)
            if fn is None:
                return ArbiterRuling(
                    tier="tier_a_deterministic",
                    decision=RulingDecision.REJECTED,
                    reason=f"Fail-closed: registered validator '{validator_name}' not found.",
                    check_outputs={validator_name: "MISSING_VALIDATOR"},
                )
            passed, detail = fn(delta.proposed_spec, all_contracts)
            if not passed:
                return ArbiterRuling(
                    tier="tier_a_deterministic",
                    decision=RulingDecision.REJECTED,
                    reason=f"Deterministic check '{validator_name}' failed: {detail}",
                    check_outputs={validator_name: detail},
                )
            return ArbiterRuling(
                tier="tier_a_deterministic",
                decision=RulingDecision.APPROVED,
                reason=f"Deterministic check '{validator_name}' passed.",
                winning_spec=delta.proposed_spec,
                check_outputs={validator_name: detail},
            )

        # No deterministic validator attached: require at least one verified fact
        if not supporting_facts:
            return ArbiterRuling(
                tier="tier_a_deterministic",
                decision=RulingDecision.NEEDS_EVIDENCE,
                reason="Contract has no deterministic validator; at least one VerifiedFact is required.",
                check_outputs={"evidence_required": "MISSING"},
            )
        return ArbiterRuling(
            tier="tier_a_deterministic",
            decision=RulingDecision.APPROVED,
            reason="Approved with intact VerifiedFact evidence.",
            winning_spec=delta.proposed_spec,
            check_outputs={"evidence_integrity": "OK"},
        )

    def arbitrate_conflict(self, conflict: ConflictReport, live_contract: Contract) -> ArbiterRuling:
        """Tier-B context-isolated arbitration (firewall strips all worker chat/KV context)."""
        # First check if a deterministic validator settles the dispute directly
        if live_contract.validator_name and live_contract.validator_name in self._validators:
            fn = self._validators[live_contract.validator_name]
            c_ok, c_msg = fn(conflict.challenger_spec, {live_contract.contract_id: live_contract})
            t_ok, t_msg = fn(conflict.target_spec, {live_contract.contract_id: live_contract})
            if c_ok and not t_ok:
                return ArbiterRuling(
                    tier="tier_a_deterministic",
                    decision=RulingDecision.APPROVED,
                    reason=f"Deterministic oracle settled conflict for challenger: {c_msg}",
                    winning_spec=conflict.challenger_spec,
                    check_outputs={"challenger": c_msg, "target": t_msg},
                )
            if t_ok and not c_ok:
                return ArbiterRuling(
                    tier="tier_a_deterministic",
                    decision=RulingDecision.REJECTED,
                    reason=f"Deterministic oracle settled conflict for target: {t_msg}",
                    winning_spec=conflict.target_spec,
                    check_outputs={"challenger": c_msg, "target": t_msg},
                )

        # Escalate to strictly isolated Tier-B verifier
        packet = IsolatedEvidencePacket(
            contract_id=conflict.contract_id,
            live_spec=dict(live_contract.spec),
            challenger_spec=dict(conflict.challenger_spec),
            target_spec=dict(conflict.target_spec),
            challenger_evidence=[f.to_dict() for f in conflict.challenger_evidence],
            target_evidence=[f.to_dict() for f in conflict.target_evidence],
        )
        return self._tier_b_fn(packet.to_sanitized_dict())
