"""Hardened Automatic SCAP Middleware (v0.3): safe static default, path containment, deadlock-free."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any

from coordination_lab.runtime import (
    AssumptionStatus,
    ContractDelta,
    LeaseMode,
    SCAPWorkspace,
)
from .auto_probes import synthesize_probes_for_file
from .behavior_probe import (
    discover_docstring_probes,
    load_configured_probes,
    run_behavioral_probes,
    summarize_behavior_diff,
)
from .extractors import analyze_source_file, scan_multi_language_workspace


@dataclass(frozen=True)
class HookDecision:
    decision: str  # "allow" | "block"
    reason: str
    invalidations: list[dict[str, Any]] = field(default_factory=list)
    active_blocking_leases: list[dict[str, Any]] = field(default_factory=list)
    updated_contracts: list[dict[str, Any]] = field(default_factory=list)
    auto_registered_assumptions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SCAPMiddleware:
    """Zero-ceremony automatic coordination interceptor for real coding agents.

    v0.3 Hardening:
    - Safe static default (`enable_behavioral_probes=False`; opt-in via `True` or `--enable-probes`).
    - Strict workspace path containment (blocks `../` traversal outside `workspace_root`).
    - Supersedes assumptions for removed imports on `post_edit` (no permanent `pre_complete` deadlocks).
    - Detects deleted exported symbols on `post_edit` and invalidates peers.
    - Fails closed (`decision="block"`) if `post_edit` cannot commit a contract update.
    - Explicit `acknowledge_agent(agent_id)` to clear backwards-compatible upstream changes cleanly.
    """

    def __init__(
        self,
        db_path: str | Path,
        workspace_root: str | Path,
        episode_id: str = "middleware_session",
        lease_ttl_seconds: float = 45.0,
        enable_behavioral_probes: bool = False,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.lease_ttl_seconds = lease_ttl_seconds
        self.enable_behavioral_probes = enable_behavioral_probes
        self.ws = SCAPWorkspace(db_path=db_path, workspace_root=self.workspace_root, episode_id=episode_id)

    def close(self) -> None:
        self.ws.close()

    def __enter__(self) -> "SCAPMiddleware":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _abs_path(self, file_path: str | Path) -> Path:
        p = Path(file_path)
        resolved = p.resolve() if p.is_absolute() else (self.workspace_root / p).resolve()
        try:
            resolved.relative_to(self.workspace_root)
        except ValueError as exc:
            raise ValueError(
                f"Path traversal blocked: '{file_path}' resolves outside workspace '{self.workspace_root}'."
            ) from exc
        return resolved

    def _rel_path(self, abs_path: Path) -> str:
        return abs_path.resolve().relative_to(self.workspace_root).as_posix()

    def _enrich_symbol_spec(
        self,
        abs_path: Path,
        rel_path: str,
        contract_id: str,
        symbol_name: str,
        base_spec: dict[str, Any],
        docstring_probes: dict[str, list[str]],
        configured_probes: dict[str, list[str]],
        synthesized_probes: dict[str, list[str]],
        pinned_probe_exprs: list[str] | None = None,
    ) -> dict[str, Any]:
        spec = dict(base_spec)
        if not self.enable_behavioral_probes or abs_path.suffix != ".py":
            return spec

        explicit = list(
            dict.fromkeys(
                configured_probes.get(contract_id, [])
                + docstring_probes.get(symbol_name, [])
                + (pinned_probe_exprs or [])
            )
        )
        if explicit:
            exprs = explicit
            probe_source = "pinned_or_explicit"
        else:
            exprs = synthesized_probes.get(symbol_name, [])
            probe_source = "auto_synthesized"

        if exprs:
            observations = run_behavioral_probes(rel_path, symbol_name, exprs, self.workspace_root)
            if not observations:
                # All probes were non-deterministic -> cleanly skip pinning!
                return spec
            if probe_source == "auto_synthesized" and all(
                o.get("status") in {"not_implemented", "import_error"} for o in observations
            ):
                return spec
            # Keep only deterministic probe expressions that survived the double-run check
            stable_exprs = [o["expr"] for o in observations if o.get("expr") and not str(o["expr"]).startswith("<")]
            if stable_exprs:
                spec["probe_exprs"] = stable_exprs
                spec["behavioral_probes"] = observations
        return spec

    def bootstrap_workspace(self, agent_id: str = "middleware") -> list[dict[str, Any]]:
        seeded: list[dict[str, Any]] = []
        configured_probes = load_configured_probes(self.workspace_root)
        for analysis in scan_multi_language_workspace(self.workspace_root):
            abs_path = (self.workspace_root / analysis.rel_path).resolve()
            doc_probes = (
                discover_docstring_probes(abs_path, self.workspace_root)
                if self.enable_behavioral_probes and abs_path.suffix == ".py"
                else {}
            )
            synth_probes = (
                synthesize_probes_for_file(abs_path)
                if self.enable_behavioral_probes and abs_path.suffix == ".py"
                else {}
            )
            for sym in analysis.exports:
                existing = self.ws.state.get_contract(sym.contract_id)
                if existing is None:
                    enriched = self._enrich_symbol_spec(
                        abs_path,
                        analysis.rel_path,
                        sym.contract_id,
                        sym.symbol_name,
                        sym.spec,
                        doc_probes,
                        configured_probes,
                        synth_probes,
                    )
                    c = self.ws.state.create_contract(sym.contract_id, enriched, owner_agent=agent_id, exist_ok=True)
                    seeded.append(c.to_dict())
        return seeded

    def _reconcile_dependency_assumptions(
        self,
        agent_id: str,
        abs_path: Path,
        prune_removed: bool = False,
    ) -> list[str]:
        """Auto-register transitive imports and optionally supersede assumptions for removed imports."""
        existing_active = {
            (a.contract_id, a.expected_version)
            for a in self.ws.state.get_agent_assumptions(agent_id, AssumptionStatus.ACTIVE)
        }
        configured_probes = load_configured_probes(self.workspace_root)
        registered: list[str] = []
        current_dep_cids: set[str] = set()
        visited_files: set[Path] = set()
        queue: list[Path] = [abs_path]

        while queue:
            current_path = queue.pop(0)
            if current_path in visited_files or not current_path.exists():
                continue
            visited_files.add(current_path)
            analysis = analyze_source_file(current_path, self.workspace_root)
            if analysis.syntax_error:
                continue

            for dep in analysis.dependencies:
                current_dep_cids.add(dep.target_contract_id)
                target_abs = (self.workspace_root / dep.target_rel_path).resolve()
                if target_abs.exists() and target_abs not in visited_files:
                    queue.append(target_abs)

                contract = self.ws.state.get_contract(dep.target_contract_id)
                if contract is None and target_abs.exists():
                    t_analysis = analyze_source_file(target_abs, self.workspace_root)
                    doc_probes = (
                        discover_docstring_probes(target_abs, self.workspace_root)
                        if self.enable_behavioral_probes and target_abs.suffix == ".py"
                        else {}
                    )
                    synth_probes = (
                        synthesize_probes_for_file(target_abs)
                        if self.enable_behavioral_probes and target_abs.suffix == ".py"
                        else {}
                    )
                    for sym in t_analysis.exports:
                        if self.ws.state.get_contract(sym.contract_id) is None:
                            enriched = self._enrich_symbol_spec(
                                target_abs,
                                t_analysis.rel_path,
                                sym.contract_id,
                                sym.symbol_name,
                                sym.spec,
                                doc_probes,
                                configured_probes,
                                synth_probes,
                            )
                            self.ws.state.create_contract(
                                sym.contract_id, enriched, owner_agent="middleware", exist_ok=True
                            )
                    contract = self.ws.state.get_contract(dep.target_contract_id)
                if contract is None:
                    continue
                if (contract.contract_id, contract.version) not in existing_active:
                    self.ws.protocol.declare_assumption(
                        agent_id=agent_id,
                        contract_id=contract.contract_id,
                        expected_version=contract.version,
                        premise=f"Auto-inferred import chain from {self._rel_path(abs_path)} -> {dep.target_contract_id}",
                    )
                    registered.append(f"{contract.contract_id}@v{contract.version}")
                    existing_active.add((contract.contract_id, contract.version))

        if prune_removed:
            rel_prefix = f"Auto-inferred import chain from {self._rel_path(abs_path)} -> "
            obsolete = {
                a.contract_id
                for a in self.ws.state.get_agent_assumptions(agent_id)
                if a.status in {AssumptionStatus.ACTIVE, AssumptionStatus.INVALIDATED}
                and a.premise.startswith(rel_prefix)
                and a.contract_id not in current_dep_cids
            }
            if obsolete:
                self.ws.state.supersede_agent_assumptions(
                    agent_id, obsolete, reason=f"Import removed from {self._rel_path(abs_path)}"
                )
        return registered

    def acknowledge_agent(self, agent_id: str) -> HookDecision:
        """Explicitly acknowledge upstream changes (prevents dummy-edit workarounds)."""
        refreshed = self.ws.state.acknowledge_agent_assumptions(agent_id)
        return HookDecision(
            decision="allow",
            reason=f"Acknowledged and re-synced {len(refreshed)} contract assumption(s).",
            auto_registered_assumptions=refreshed,
        )

    def pre_edit(self, agent_id: str, file_path: str | Path) -> HookDecision:
        try:
            abs_path = self._abs_path(file_path)
        except ValueError as exc:
            return HookDecision(decision="block", reason=str(exc))

        rel = self._rel_path(abs_path)
        file_lease_key = f"file:{rel}"

        # Peek unread invalidations WITHOUT advancing cursor so crashed retries cannot drop alerts!
        unread = self.ws.state.poll_invalidations(agent_id, advance_cursor=False)
        if unread:
            return HookDecision(
                decision="block",
                reason=(
                    f"BLOCKED by SCAP Middleware: {len(unread)} upstream contract(s) changed while you "
                    "were working. Inspect `invalidations`, run `scap-hook ack --agent <id>` or "
                    "`pre-complete` to acknowledge, then retry your edit."
                ),
                invalidations=[e.to_dict() for e in unread],
            )

        lease_res = self.ws.protocol.claim_lease(
            agent_id=agent_id,
            resource_key=file_lease_key,
            mode=LeaseMode.EXCLUSIVE,
            ttl_seconds=self.lease_ttl_seconds,
        )
        if not lease_res.ok:
            return HookDecision(
                decision="block",
                reason=f"BLOCKED by SCAP Lease: {lease_res.message}",
                active_blocking_leases=[l.to_dict() for l in self.ws.state.list_active_leases()],
            )

        auto_asmps = self._reconcile_dependency_assumptions(agent_id, abs_path, prune_removed=False)
        return HookDecision(
            decision="allow",
            reason=f"Lease acquired on '{file_lease_key}'.",
            auto_registered_assumptions=auto_asmps,
        )

    def post_edit(
        self,
        agent_id: str,
        file_path: str | Path,
        release_lease: bool = True,
    ) -> HookDecision:
        try:
            abs_path = self._abs_path(file_path)
        except ValueError as exc:
            return HookDecision(decision="block", reason=str(exc))

        rel = self._rel_path(abs_path)
        file_lease_key = f"file:{rel}"

        analysis = analyze_source_file(abs_path, self.workspace_root)
        if analysis.syntax_error:
            if release_lease:
                self.ws.protocol.release_lease(agent_id, file_lease_key)
            return HookDecision(
                decision="block",
                reason=f"Syntax error detected in '{rel}': {analysis.syntax_error}",
            )

        # Prune assumptions for imports removed during this edit!
        auto_asmps = self._reconcile_dependency_assumptions(agent_id, abs_path, prune_removed=True)
        configured_probes = load_configured_probes(self.workspace_root)
        doc_probes = (
            discover_docstring_probes(abs_path, self.workspace_root)
            if self.enable_behavioral_probes and abs_path.suffix == ".py"
            else {}
        )
        synth_probes = (
            synthesize_probes_for_file(abs_path)
            if self.enable_behavioral_probes and abs_path.suffix == ".py"
            else {}
        )

        updated_contracts: list[dict[str, Any]] = []
        fired_invalidations: list[dict[str, Any]] = []
        commit_errors: list[str] = []
        present_cids: set[str] = set()

        for sym in analysis.exports:
            present_cids.add(sym.contract_id)
            live = self.ws.state.get_contract(sym.contract_id)
            pinned_exprs = live.spec.get("probe_exprs", []) if live is not None else None
            enriched_spec = self._enrich_symbol_spec(
                abs_path,
                rel,
                sym.contract_id,
                sym.symbol_name,
                sym.spec,
                doc_probes,
                configured_probes,
                synth_probes,
                pinned_probe_exprs=pinned_exprs,
            )
            if live is None:
                created = self.ws.state.create_contract(
                    sym.contract_id, enriched_spec, owner_agent=agent_id, exist_ok=True
                )
                updated_contracts.append(created.to_dict())
                continue

            if json.dumps(live.spec, sort_keys=True) != json.dumps(enriched_spec, sort_keys=True):
                old_struct = {k: v for k, v in live.spec.items() if k not in {"behavioral_probes", "probe_exprs"}}
                new_struct = {k: v for k, v in enriched_spec.items() if k not in {"behavioral_probes", "probe_exprs"}}
                struct_changed = json.dumps(old_struct, sort_keys=True) != json.dumps(new_struct, sort_keys=True)
                beh_diffs = summarize_behavior_diff(
                    live.spec.get("behavioral_probes", []),
                    enriched_spec.get("behavioral_probes", []),
                )
                if struct_changed and beh_diffs:
                    drift_kind = "structural+behavioral"
                elif beh_diffs:
                    drift_kind = "SILENT_BEHAVIORAL_DRIFT"
                else:
                    drift_kind = "structural_signature"

                rationale = (
                    f"Auto-detected {drift_kind} change in {rel}::{sym.symbol_name}"
                    + (f" | behavioral_diff={json.dumps(beh_diffs, sort_keys=True)}" if beh_diffs else "")
                )

                fact_res = self.ws.protocol.publish_fact(
                    agent_id=agent_id,
                    subject=sym.contract_id,
                    claim={
                        "symbol": sym.symbol_name,
                        "file": rel,
                        "drift_kind": drift_kind,
                        "behavioral_diffs": beh_diffs,
                    },
                    evidence_command=f"scap_contract_fingerprint {rel}::{sym.symbol_name}",
                    evidence_output=json.dumps({"old": live.spec, "new": enriched_spec}, sort_keys=True),
                    verified_by_runtime=True,
                )
                lease_res = self.ws.protocol.claim_lease(
                    agent_id, sym.contract_id, LeaseMode.EXCLUSIVE, self.lease_ttl_seconds
                )
                if not lease_res.ok:
                    commit_errors.append(f"{sym.contract_id}: {lease_res.message}")
                    continue
                try:
                    commit = self.ws.protocol.commit_contract_delta(
                        ContractDelta(
                            contract_id=sym.contract_id,
                            expected_version=live.version,
                            proposed_spec=enriched_spec,
                            author_agent=agent_id,
                            rationale=rationale,
                            evidence_fact_ids=(fact_res.data.fact_id,),
                        )
                    )
                finally:
                    self.ws.protocol.release_lease(agent_id, sym.contract_id)

                if commit.ok and commit.data is not None:
                    updated_contracts.append(commit.data.to_dict())
                    fired_invalidations.extend(e.to_dict() for e in commit.invalidations)
                else:
                    commit_errors.append(f"{sym.contract_id}: {commit.message}")

        # Detect DELETED exported symbols that used to exist in this file!
        file_sym_prefix = f"sym:{rel}::"
        for existing_c in self.ws.state.list_contracts(prefix=file_sym_prefix):
            if existing_c.contract_id not in present_cids and existing_c.status != "deleted":
                deleted_spec = {"kind": "deleted", "previous_kind": existing_c.spec.get("kind", "unknown")}
                lease_res = self.ws.protocol.claim_lease(
                    agent_id, existing_c.contract_id, LeaseMode.EXCLUSIVE, self.lease_ttl_seconds
                )
                if lease_res.ok:
                    try:
                        updated_c, ev = self.ws.state.update_contract_cas(
                            contract_id=existing_c.contract_id,
                            expected_version=existing_c.version,
                            new_spec=deleted_spec,
                            updater_agent=agent_id,
                            reason=f"Auto-detected DELETED symbol '{existing_c.contract_id}' in '{rel}'",
                            require_exclusive_lease=True,
                            new_status="deleted",
                        )
                        updated_contracts.append(updated_c.to_dict())
                        if ev is not None:
                            fired_invalidations.append(ev.to_dict())
                    finally:
                        self.ws.protocol.release_lease(agent_id, existing_c.contract_id)

        if release_lease:
            self.ws.protocol.release_lease(agent_id, file_lease_key)

        if commit_errors:
            return HookDecision(
                decision="block",
                reason="FAIL-CLOSED: post_edit failed to commit contract update(s): " + "; ".join(commit_errors),
                updated_contracts=updated_contracts,
                invalidations=fired_invalidations,
                auto_registered_assumptions=auto_asmps,
            )

        return HookDecision(
            decision="allow",
            reason=(
                f"Post-edit contract & behavioral check complete for '{rel}': "
                f"{len(updated_contracts)} contract(s) updated, "
                f"{len(fired_invalidations)} invalidation event(s) broadcast."
            ),
            invalidations=fired_invalidations,
            updated_contracts=updated_contracts,
            auto_registered_assumptions=auto_asmps,
        )

    def pre_complete(self, agent_id: str) -> HookDecision:
        invalidations = self.ws.protocol.sync_agent(agent_id)
        if invalidations:
            return HookDecision(
                decision="block",
                reason=(
                    f"COMPLETION BLOCKED by SCAP Middleware: {len(invalidations)} upstream contract(s) "
                    "changed while you were working. Inspect `invalidations`, update your code or run "
                    "`scap-hook ack --agent <id>` if unaffected."
                ),
                invalidations=[e.to_dict() for e in invalidations],
            )

        # Ignore SUPERSEDED assumptions (e.g., removed imports) so agents never permanently deadlock!
        live_asmps = [
            a
            for a in self.ws.state.get_agent_assumptions(agent_id)
            if a.status in {AssumptionStatus.ACTIVE, AssumptionStatus.INVALIDATED}
        ]
        latest_by_contract: dict[str, tuple[int, AssumptionStatus]] = {}
        for a in live_asmps:
            prev = latest_by_contract.get(a.contract_id)
            if prev is None or a.expected_version > prev[0]:
                latest_by_contract[a.contract_id] = (a.expected_version, a.status)

        stale_deltas: list[dict[str, Any]] = []
        dep_files: set[str] = set()
        for cid, (ver, status) in latest_by_contract.items():
            if cid.startswith("sym:") and "::" in cid:
                dep_files.add(cid[len("sym:") :].split("::", 1)[0])
            live = self.ws.state.get_contract(cid)
            if live is not None and (live.version > ver or status == AssumptionStatus.INVALIDATED or live.status == "deleted"):
                stale_deltas.append(
                    {
                        "contract_id": cid,
                        "agent_version": ver,
                        "live_version": live.version,
                        "live_status": live.status,
                        "live_spec": live.spec,
                    }
                )

        if stale_deltas:
            return HookDecision(
                decision="block",
                reason=(
                    f"COMPLETION BLOCKED by SCAP Middleware: {len(stale_deltas)} dependency contract(s) "
                    "are ahead of the version you built against (or deleted). Update your file or run `ack`."
                ),
                invalidations=stale_deltas,
            )

        blocking_leases = [
            l.to_dict()
            for l in self.ws.state.list_active_leases()
            if l.holder_agent != agent_id
            and l.mode == LeaseMode.EXCLUSIVE
            and (
                (l.resource_key.startswith("file:") and l.resource_key[len("file:") :] in dep_files)
                or l.resource_key in latest_by_contract
            )
        ]
        if blocking_leases:
            return HookDecision(
                decision="block",
                reason=(
                    "COMPLETION BLOCKED by SCAP Middleware: a peer agent currently holds an active "
                    "exclusive lease on an upstream file you depend on. Wait briefly and re-check."
                ),
                active_blocking_leases=blocking_leases,
            )

        return HookDecision(
            decision="allow",
            reason="All auto-tracked structural & behavioral contracts match live state.",
        )

    def guarded_write_file(self, agent_id: str, file_path: str | Path, content: str) -> HookDecision:
        pre = self.pre_edit(agent_id, file_path)
        if pre.decision != "allow":
            return pre
        abs_path = self._abs_path(file_path)
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(content, encoding="utf-8")
        post = self.post_edit(agent_id, abs_path, release_lease=True)
        combined_asmps = list(dict.fromkeys(pre.auto_registered_assumptions + post.auto_registered_assumptions))
        return HookDecision(
            decision=post.decision,
            reason=post.reason,
            invalidations=post.invalidations,
            active_blocking_leases=post.active_blocking_leases,
            updated_contracts=post.updated_contracts,
            auto_registered_assumptions=combined_asmps,
        )
