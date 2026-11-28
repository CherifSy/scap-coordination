"""Live terminal dashboard / status monitor for SCAP coordination sessions (`scap-watch`)."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time
from typing import Any

from coordination_lab.runtime import SCAPWorkspace


def render_dashboard(snapshot: dict[str, Any], now_epoch: float | None = None) -> str:
    """Render a compact, readable multi-agent coordination status table."""
    now = time.time() if now_epoch is None else now_epoch
    contracts = snapshot.get("contracts", [])
    leases = snapshot.get("active_leases", [])
    events = snapshot.get("invalidation_events", [])
    facts = snapshot.get("verified_facts", [])
    dead_ends = snapshot.get("dead_ends", [])
    dpo_count = snapshot.get("dpo_pairs_count", 0)

    lines: list[str] = [
        "=" * 78,
        f"SCAP COORDINATION MONITOR | DB: {snapshot.get('db_path')}",
        f"Contracts: {len(contracts)} | Active Leases: {len(leases)} | "
        f"Invalidations: {len(events)} | Facts: {len(facts)} | DeadEnds: {len(dead_ends)} | DPO Pairs: {dpo_count}",
        "=" * 78,
        "",
        "[CONTRACTS]",
    ]
    if not contracts:
        lines.append("  (none)")
    else:
        for c in contracts:
            probes = c.get("spec", {}).get("behavioral_probes", [])
            probe_tag = f" | probes={len(probes)}" if probes else ""
            lines.append(
                f"  - {c['contract_id']}  v{c['version']}  (owner={c['owner_agent']}, kind={c.get('spec', {}).get('kind', 'custom')}{probe_tag})"
            )

    lines.extend(["", "[ACTIVE LEASES]"])
    if not leases:
        lines.append("  (none)")
    else:
        for l in leases:
            ttl_left = max(0.0, float(l["expires_at"]) - now)
            lines.append(
                f"  - {l['resource_key']}  holder={l['holder_agent']}  mode={l['mode']}  ttl={ttl_left:.1f}s"
            )

    lines.extend(["", "[RECENT INVALIDATION EVENTS]"])
    if not events:
        lines.append("  (none)")
    else:
        for ev in events[-8:]:
            reason = str(ev.get("reason", ""))
            if len(reason) > 90:
                reason = reason[:87] + "..."
            lines.append(
                f"  - #{ev['event_id']} {ev['contract_id']} v{ev['old_version']}->v{ev['new_version']} "
                f"by {ev['trigger_agent']} -> affected={ev['affected_agents']} | {reason}"
            )

    lines.extend(["", "[VERIFIED FACTS (RECENT)]"])
    if not facts:
        lines.append("  (none)")
    else:
        for f in facts[-5:]:
            lines.append(
                f"  - {f['fact_id']} [{f['evidence_hash']}] by {f['agent_id']} on {f['subject']}"
            )

    if dead_ends:
        lines.extend(["", "[SHARED DEAD ENDS]"])
        for d in dead_ends[-5:]:
            lines.append(f"  - ({d['scope']}) {d['hypothesis_key']} by {d['agent_id']}: {d['falsifying_evidence']}")

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scap-watch", description="Live SCAP coordination monitor")
    parser.add_argument("--db", required=True, help="Path to shared SQLite WAL state DB")
    parser.add_argument("--watch", action="store_true", help="Continuously refresh dashboard")
    parser.add_argument("--interval", type=float, default=1.5, help="Refresh interval in seconds")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"SCAP database not found yet: {db_path}", file=sys.stderr)
        return 2

    try:
        while True:
            with SCAPWorkspace(db_path=db_path) as ws:
                snap = ws.status_snapshot()
            if args.watch:
                print("\033[2J\033[H", end="")
            print(render_dashboard(snap))
            if not args.watch:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
