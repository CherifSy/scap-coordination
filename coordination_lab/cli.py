"""SCAP Command-Line Interface for real multi-process agents sharing one `.scap/state.db`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from coordination_lab.runtime import ContractDelta, LeaseMode, SCAPWorkspace


def _emit(payload: dict[str, Any], ok: bool = True) -> int:
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if ok else 2


def _parse_kv_value(raw: str) -> Any:
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def _parse_json_or_kv(raw_json: str | None, kv_pairs: list[str] | None) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if raw_json:
        if raw_json.startswith("@"):
            data.update(json.loads(Path(raw_json[1:]).read_text(encoding="utf-8")))
        else:
            data.update(json.loads(raw_json))
    for item in kv_pairs or []:
        if "=" not in item:
            raise ValueError(f"Expected key=value pair, got '{item}'")
        k, v = item.split("=", 1)
        data[k.strip()] = _parse_kv_value(v.strip())
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scap", description="SCAP multi-agent coordination CLI")
    parser.add_argument("--db", required=True, help="Path to shared SQLite WAL state DB (e.g., .scap/state.db)")
    parser.add_argument("--workspace", default=".", help="Workspace root directory for real command checks")
    parser.add_argument("--episode", default="live_session", help="Episode identifier for trajectory logging")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init-contract
    p_init = sub.add_parser("init-contract", help="Create initial versioned contract (v1)")
    p_init.add_argument("--agent", required=True)
    p_init.add_argument("--contract", required=True)
    p_init.add_argument("--spec-json", default=None)
    p_init.add_argument("--spec-kv", action="append", default=[], help="Shell-safe key=value pairs")
    p_init.add_argument("--validator-name", default="")

    # sync
    p_sync = sub.add_parser("sync", help="Poll unread invalidations + live contracts + verified facts + dead ends")
    p_sync.add_argument("--agent", required=True)

    # claim-lease
    p_lease = sub.add_parser("claim-lease", help="Acquire exclusive or shared read lease on resource/contract")
    p_lease.add_argument("--agent", required=True)
    p_lease.add_argument("--resource", required=True)
    p_lease.add_argument("--mode", choices=["exclusive", "read"], default="exclusive")
    p_lease.add_argument("--ttl", type=float, default=120.0)

    # release-lease
    p_rel = sub.add_parser("release-lease", help="Release lease on resource/contract")
    p_rel.add_argument("--agent", required=True)
    p_rel.add_argument("--resource", required=True)

    # declare-assumption
    p_asmp = sub.add_parser("declare-assumption", help="Pin agent work to a contract version")
    p_asmp.add_argument("--agent", required=True)
    p_asmp.add_argument("--contract", required=True)
    p_asmp.add_argument("--version", type=int, required=True)
    p_asmp.add_argument("--premise", required=True)

    # verify-and-publish-fact
    p_fact = sub.add_parser(
        "verify-and-publish-fact",
        help="Run a real command safely and publish its hashed output as a VerifiedFact",
    )
    p_fact.add_argument("--agent", required=True)
    p_fact.add_argument("--subject", required=True)
    p_fact.add_argument("--claim-json", default=None)
    p_fact.add_argument("--claim-kv", action="append", default=[], help="Shell-safe key=value pairs")
    p_fact.add_argument("--cwd", default=None)
    p_fact.add_argument("command", nargs=argparse.REMAINDER, help="Command tokens after --")

    # publish-dead-end
    p_dead = sub.add_parser("publish-dead-end", help="Record a falsified hypothesis so peers skip it")
    p_dead.add_argument("--agent", required=True)
    p_dead.add_argument("--scope", required=True)
    p_dead.add_argument("--key", required=True)
    p_dead.add_argument("--evidence", required=True)

    # commit-delta
    p_commit = sub.add_parser(
        "commit-delta",
        help="Validate and atomically bump a contract via CAS, firing deterministic invalidations",
    )
    p_commit.add_argument("--agent", required=True)
    p_commit.add_argument("--contract", required=True)
    p_commit.add_argument("--expected-version", type=int, required=True)
    p_commit.add_argument("--spec-json", default=None)
    p_commit.add_argument("--spec-kv", action="append", default=[], help="Shell-safe key=value pairs")
    p_commit.add_argument("--rationale", required=True)
    p_commit.add_argument("--fact-ids", default="")
    p_commit.add_argument("--validator-cwd", default=None)
    p_commit.add_argument("validator_cmd", nargs=argparse.REMAINDER, help="Optional Tier-A command after --")

    # escalate-conflict
    p_esc = sub.add_parser("escalate-conflict", help="Run context-isolated Tier-B arbitration")
    p_esc.add_argument("--contract", required=True)
    p_esc.add_argument("--challenger", required=True)
    p_esc.add_argument("--target", required=True)
    p_esc.add_argument("--challenger-spec-json", default=None)
    p_esc.add_argument("--challenger-spec-kv", action="append", default=[])
    p_esc.add_argument("--target-spec-json", default=None)
    p_esc.add_argument("--target-spec-kv", action="append", default=[])
    p_esc.add_argument("--challenger-facts", default="")
    p_esc.add_argument("--target-facts", default="")

    # status
    sub.add_parser("status", help="Dump full team coordination state")

    # export-dpo
    p_dpo = sub.add_parser("export-dpo", help="Export Layer-2 DPO (chosen/rejected) preference pairs to JSONL")
    p_dpo.add_argument("--out", required=True)

    args = parser.parse_args(argv)

    with SCAPWorkspace(db_path=args.db, workspace_root=args.workspace, episode_id=args.episode) as ws:
        if args.cmd == "init-contract":
            spec = _parse_json_or_kv(args.spec_json, args.spec_kv)
            existing = ws.state.get_contract(args.contract)
            if existing is not None:
                return _emit({"ok": True, "already_exists": True, "contract": existing.to_dict()})
            c = ws.state.create_contract(args.contract, spec, owner_agent=args.agent, validator_name=args.validator_name)
            return _emit({"ok": True, "contract": c.to_dict()})

        if args.cmd == "sync":
            invalidations = ws.protocol.sync_agent(args.agent)
            return _emit(
                {
                    "ok": True,
                    "agent": args.agent,
                    "invalidations": [e.to_dict() for e in invalidations],
                    "contracts": [c.to_dict() for c in ws.state.list_contracts()],
                    "active_leases": [l.to_dict() for l in ws.state.list_active_leases()],
                    "verified_facts": [f.to_dict() for f in ws.diff_bus.get_facts()],
                    "dead_ends": [d.to_dict() for d in ws.diff_bus.list_dead_ends()],
                }
            )

        if args.cmd == "claim-lease":
            mode = LeaseMode(args.mode)
            res = ws.protocol.claim_lease(args.agent, args.resource, mode=mode, ttl_seconds=args.ttl)
            return _emit(
                {"ok": res.ok, "message": res.message, "lease": res.data.to_dict() if res.data else None},
                ok=res.ok,
            )

        if args.cmd == "release-lease":
            ws.protocol.release_lease(args.agent, args.resource)
            return _emit({"ok": True, "released": args.resource, "agent": args.agent})

        if args.cmd == "declare-assumption":
            res = ws.protocol.declare_assumption(args.agent, args.contract, args.version, args.premise)
            return _emit(
                {"ok": res.ok, "message": res.message, "assumption": res.data.to_dict() if res.data else None},
                ok=res.ok,
            )

        if args.cmd == "verify-and-publish-fact":
            cmd_tokens = [t for t in args.command if t != "--"]
            if not cmd_tokens:
                return _emit({"ok": False, "message": "Provide a command after -- to generate verified evidence."}, ok=False)
            claim = _parse_json_or_kv(args.claim_json, args.claim_kv)
            result = ws.run_and_publish_fact(
                agent_id=args.agent,
                subject=args.subject,
                claim=claim,
                argv=cmd_tokens,
                cwd=args.cwd or args.workspace,
            )
            return _emit(result, ok=result["ok"])

        if args.cmd == "publish-dead-end":
            res = ws.protocol.publish_dead_end(args.agent, args.scope, args.key, args.evidence)
            return _emit({"ok": res.ok, "dead_end": res.data.to_dict() if res.data else None}, ok=res.ok)

        if args.cmd == "commit-delta":
            spec = _parse_json_or_kv(args.spec_json, args.spec_kv)
            fact_ids = tuple(f.strip() for f in args.fact_ids.split(",") if f.strip())
            val_tokens = [t for t in args.validator_cmd if t != "--"]
            live_c = ws.state.get_contract(args.contract)
            if live_c is None:
                return _emit({"ok": False, "message": f"Unknown contract '{args.contract}'."}, ok=False)
            if val_tokens:
                vname = live_c.validator_name or f"cli_val_{args.contract}"
                ws.register_command_validator(vname, val_tokens, cwd=args.validator_cwd or args.workspace)
                if not live_c.validator_name:
                    # Attach validator name in-memory check via direct registration
                    with ws.state._lock, ws.state._conn:  # noqa: SLF001
                        ws.state._conn.execute(  # noqa: SLF001
                            "UPDATE contracts SET validator_name = ? WHERE contract_id = ?",
                            (vname, args.contract),
                        )

            res = ws.protocol.commit_contract_delta(
                ContractDelta(
                    contract_id=args.contract,
                    expected_version=args.expected_version,
                    proposed_spec=spec,
                    author_agent=args.agent,
                    rationale=args.rationale,
                    evidence_fact_ids=fact_ids,
                )
            )
            return _emit(
                {
                    "ok": res.ok,
                    "message": res.message,
                    "contract": res.data.to_dict() if res.data else None,
                    "ruling": res.ruling.to_dict() if res.ruling else None,
                    "invalidations": [e.to_dict() for e in res.invalidations],
                },
                ok=res.ok,
            )

        if args.cmd == "escalate-conflict":
            c_facts = [f.strip() for f in args.challenger_facts.split(",") if f.strip()]
            t_facts = [f.strip() for f in args.target_facts.split(",") if f.strip()]
            res = ws.protocol.escalate_conflict(
                contract_id=args.contract,
                challenger_agent=args.challenger,
                target_agent=args.target,
                challenger_spec=_parse_json_or_kv(args.challenger_spec_json, args.challenger_spec_kv),
                target_spec=_parse_json_or_kv(args.target_spec_json, args.target_spec_kv),
                challenger_fact_ids=c_facts,
                target_fact_ids=t_facts,
            )
            return _emit(
                {
                    "ok": res.ok,
                    "message": res.message,
                    "winning_spec": res.data,
                    "ruling": res.ruling.to_dict() if res.ruling else None,
                },
                ok=res.ok,
            )

        if args.cmd == "status":
            return _emit(ws.status_snapshot())

        if args.cmd == "export-dpo":
            pairs = ws.trajectory.export_dpo_pairs(all_episodes=True)
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("w", encoding="utf-8") as fh:
                for p in pairs:
                    fh.write(json.dumps(p, sort_keys=True) + "\n")
            return _emit({"ok": True, "exported_pairs": len(pairs), "out": str(out_path)})

    return 1


if __name__ == "__main__":
    sys.exit(main())
