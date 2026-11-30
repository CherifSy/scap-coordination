"""Live Visual Web Dashboard (`scap-ui`) — zero external deps, bound strictly to 127.0.0.1.

Shows:
- Live KPI strip (Contracts, Active Locks, Alerts, Worktree Branches, Verified Receipts, DPO Pairs)
- Interactive SVG dependency & branch map (color-coded by live version, active lock, and drift alert)
- Real-time Silent Behavioral Drift alert feed with exact before -> after probe diffs
- Built-in `--demo` mode so anyone can launch a live visual demo in 1 command
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from typing import Any

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.middleware.worktree import WorktreeCoordinator
from coordination_lab.real_tasks.pricing_service_template import create_pricing_service_workspace
from coordination_lab.runtime import SCAPWorkspace


def build_ui_payload(db_path: str | Path) -> dict[str, Any]:
    """Read live dashboard state in a SINGLE read-only SQLite connection (zero write contention)."""
    path = Path(db_path)
    now = time.time()
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        contracts_total = (
            int(conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0])
            if "contracts" in tables
            else 0
        )
        contracts = (
            [
                {
                    "contract_id": r["contract_id"],
                    "version": int(r["version"]),
                    "spec": json.loads(r["spec_json"]),
                    "owner_agent": r["owner_agent"],
                    "validator_name": r["validator_name"],
                    "status": r["status"],
                    "updated_at": r["updated_at"],
                }
                for r in conn.execute(
                    "SELECT * FROM contracts ORDER BY version DESC, updated_at DESC, contract_id ASC LIMIT 150"
                ).fetchall()
            ]
            if "contracts" in tables
            else []
        )
        leases = (
            [dict(r) for r in conn.execute("SELECT * FROM leases WHERE expires_at > ? ORDER BY resource_key", (now,)).fetchall()]
            if "leases" in tables
            else []
        )
        events = (
            [
                {
                    "event_id": int(r["event_id"]),
                    "trigger_agent": r["trigger_agent"],
                    "contract_id": r["contract_id"],
                    "old_version": int(r["old_version"]),
                    "new_version": int(r["new_version"]),
                    "affected_agents": json.loads(r["affected_agents_json"]),
                    "affected_assumptions": json.loads(r["affected_assumptions_json"]),
                    "delta_payload": json.loads(r["delta_json"]),
                    "reason": r["reason"],
                    "created_at": r["created_at"],
                }
                for r in conn.execute("SELECT * FROM invalidation_events ORDER BY event_id DESC LIMIT 50").fetchall()
            ][::-1]
            if "invalidation_events" in tables
            else []
        )
        facts = (
            [
                {
                    "fact_id": r["fact_id"],
                    "agent_id": r["agent_id"],
                    "subject": r["subject"],
                    "claim": json.loads(r["claim_json"]),
                    "evidence_command": r["evidence_command"],
                    "evidence_output": r["evidence_output"],
                    "evidence_hash": r["evidence_hash"],
                    "created_at": r["created_at"],
                }
                for r in conn.execute("SELECT * FROM verified_facts ORDER BY created_at DESC LIMIT 30").fetchall()
            ][::-1]
            if "verified_facts" in tables
            else []
        )
        dead_ends = (
            [dict(r) for r in conn.execute("SELECT * FROM dead_ends ORDER BY created_at DESC LIMIT 30").fetchall()]
            if "dead_ends" in tables
            else []
        )
        assumptions = (
            [dict(r) for r in conn.execute("SELECT * FROM assumptions WHERE status IN ('active','invalidated') ORDER BY created_at DESC LIMIT 100").fetchall()]
            if "assumptions" in tables
            else []
        )
        worktrees = (
            [dict(r) for r in conn.execute("SELECT * FROM worktree_lanes ORDER BY agent_id ASC").fetchall()]
            if "worktree_lanes" in tables
            else []
        )
        neg_count = (
            int(conn.execute("SELECT COUNT(*) FROM trajectory_events WHERE reward_signal < 0").fetchone()[0])
            if "trajectory_events" in tables
            else 0
        )
    finally:
        conn.close()

    return {
        "db_path": str(path),
        "contracts": contracts,
        "contracts_total": contracts_total,
        "active_leases": leases,
        "invalidation_events": events,
        "verified_facts": facts,
        "dead_ends": dead_ends,
        "assumptions": assumptions,
        "worktrees": worktrees,
        "dpo_pairs_count": neg_count,
        "server_time": now,
    }


DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>SCAP Live Coordination Monitor</title>
  <style>
    :root {
      --bg: #0b1020;
      --panel: #131b31;
      --border: #253252;
      --text: #e8eefc;
      --muted: #93a4c8;
      --green: #2dd4bf;
      --amber: #fbbf24;
      --red: #fb7185;
      --blue: #60a5fa;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 20px;
    }
    header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 18px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 12px;
    }
    h1 { margin: 0; font-size: 20px; letter-spacing: 0.3px; }
    .pill {
      font-size: 12px;
      padding: 4px 10px;
      border-radius: 999px;
      background: rgba(45, 212, 191, 0.14);
      color: var(--green);
      border: 1px solid rgba(45, 212, 191, 0.35);
    }
    .kpis {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }
    .card {
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px;
    }
    .kpi-label { font-size: 12px; color: var(--muted); }
    .kpi-val { font-size: 26px; font-weight: 700; margin-top: 4px; }
    .grid {
      display: grid;
      grid-template-columns: 1.35fr 1fr;
      gap: 16px;
    }
    @media (max-width: 960px) { .grid { grid-template-columns: 1fr; } }
    h2 { margin: 0 0 12px 0; font-size: 14px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.8px; }
    svg { width: 100%; height: 340px; background: #0e1529; border-radius: 8px; border: 1px solid var(--border); }
    .list { display: flex; flex-direction: column; gap: 8px; max-height: 340px; overflow-y: auto; }
    .item {
      padding: 10px 12px;
      border-radius: 8px;
      background: #0e1529;
      border: 1px solid var(--border);
      font-size: 13px;
      line-height: 1.45;
    }
    .item.alert { border-color: rgba(251, 113, 133, 0.7); background: rgba(251, 113, 133, 0.08); }
    .item.lock { border-color: rgba(251, 191, 36, 0.7); background: rgba(251, 191, 36, 0.08); }
    .badge {
      display: inline-block;
      font-size: 11px;
      font-weight: 600;
      padding: 2px 7px;
      border-radius: 6px;
      margin-right: 6px;
    }
    .b-red { background: rgba(251, 113, 133, 0.2); color: var(--red); }
    .b-green { background: rgba(45, 212, 191, 0.2); color: var(--green); }
    .b-amber { background: rgba(251, 191, 36, 0.2); color: var(--amber); }
    .b-blue { background: rgba(96, 165, 250, 0.2); color: var(--blue); }
    .mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; font-size: 12px; color: var(--muted); }
    .bottom-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-top: 16px; }
    @media (max-width: 960px) { .bottom-grid { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>SCAP Live Agent Coordination Monitor</h1>
      <div id="db-path" class="mono">Loading database...</div>
    </div>
    <span id="live-pill" class="pill">LIVE &bull; auto-refresh 1.5s</span>
  </header>

  <section class="kpis">
    <div class="card"><div class="kpi-label">Tracked Rules</div><div id="k-contracts" class="kpi-val">0</div></div>
    <div class="card"><div class="kpi-label">Active Locks</div><div id="k-leases" class="kpi-val" style="color:var(--amber)">0</div></div>
    <div class="card"><div class="kpi-label">Drift Alerts</div><div id="k-alerts" class="kpi-val" style="color:var(--red)">0</div></div>
    <div class="card"><div class="kpi-label">Git Branches</div><div id="k-branches" class="kpi-val" style="color:var(--blue)">0</div></div>
    <div class="card"><div class="kpi-label">Verified Receipts</div><div id="k-facts" class="kpi-val" style="color:var(--green)">0</div></div>
    <div class="card"><div class="kpi-label">Training Pairs</div><div id="k-dpo" class="kpi-val">0</div></div>
  </section>

  <section class="grid">
    <div class="card">
      <h2>Live Dependency &amp; Alert Map</h2>
      <svg id="graph" viewBox="0 0 720 340"></svg>
    </div>
    <div class="card">
      <h2>Drift Alerts &amp; Invalidations</h2>
      <div id="alerts-list" class="list"></div>
    </div>
  </section>

  <section class="bottom-grid">
    <div class="card">
      <h2>Contracts &amp; Behavioral Probes</h2>
      <div id="contracts-list" class="list"></div>
    </div>
    <div class="card">
      <h2>Active Locks, Git Branches &amp; Verified Receipts</h2>
      <div id="locks-list" class="list"></div>
    </div>
  </section>

  <script>
    function clearEl(el) { while (el.firstChild) el.removeChild(el.firstChild); }

    function makeBadge(text, cls) {
      const span = document.createElement('span');
      span.className = 'badge ' + cls;
      span.textContent = text;
      return span;
    }

    function renderGraph(data) {
      const svg = document.getElementById('graph');
      clearEl(svg);
      const ns = 'http://www.w3.org/2000/svg';

      const contracts = (data.contracts || []).slice(0, 20);
      const assumptions = data.assumptions || [];
      const agentSet = new Set();
      (data.worktrees || []).forEach(w => agentSet.add(w.agent_id));
      assumptions.forEach(a => agentSet.add(a.agent_id));
      (data.active_leases || []).forEach(l => agentSet.add(l.holder_agent));
      const agents = Array.from(agentSet).slice(0, 20);

      const branchByAgent = {};
      (data.worktrees || []).forEach(w => { branchByAgent[w.agent_id] = w.branch_name; });

      const cPos = {};
      contracts.forEach((c, i) => {
        const y = 48 + i * Math.min(46, Math.floor(260 / Math.max(1, contracts.length)));
        cPos[c.contract_id] = { x: 470, y };
      });

      const aPos = {};
      agents.forEach((ag, i) => {
        const y = 48 + i * Math.min(54, Math.floor(260 / Math.max(1, agents.length)));
        aPos[ag] = { x: 110, y };
      });

      // Draw dependency edges (green=active, red=invalidated!)
      const seenEdges = new Set();
      assumptions.forEach(a => {
        const p1 = aPos[a.agent_id];
        const p2 = cPos[a.contract_id];
        if (!p1 || !p2) return;
        const key = a.agent_id + '->' + a.contract_id + ':' + a.status;
        if (seenEdges.has(key)) return;
        seenEdges.add(key);

        const line = document.createElementNS(ns, 'line');
        line.setAttribute('x1', p1.x + 85);
        line.setAttribute('y1', p1.y);
        line.setAttribute('x2', p2.x - 10);
        line.setAttribute('y2', p2.y);
        line.setAttribute('stroke', a.status === 'invalidated' ? '#fb7185' : '#2dd4bf');
        line.setAttribute('stroke-width', a.status === 'invalidated' ? '2.5' : '1.6');
        if (a.status === 'invalidated') line.setAttribute('stroke-dasharray', '5,4');
        svg.appendChild(line);
      });

      // Draw Agent / Branch nodes
      agents.forEach(ag => {
        const p = aPos[ag];
        const g = document.createElementNS(ns, 'g');
        const rect = document.createElementNS(ns, 'rect');
        rect.setAttribute('x', p.x - 85);
        rect.setAttribute('y', p.y - 16);
        rect.setAttribute('width', 170);
        rect.setAttribute('height', 32);
        rect.setAttribute('rx', 7);
        rect.setAttribute('fill', '#182442');
        rect.setAttribute('stroke', '#60a5fa');
        g.appendChild(rect);

        const txt = document.createElementNS(ns, 'text');
        txt.setAttribute('x', p.x);
        txt.setAttribute('y', p.y + 4);
        txt.setAttribute('text-anchor', 'middle');
        txt.setAttribute('fill', '#e8eefc');
        txt.setAttribute('font-size', '12');
        const br = branchByAgent[ag] ? (' [' + branchByAgent[ag] + ']') : '';
        txt.textContent = (ag + br).slice(0, 24);
        g.appendChild(txt);
        svg.appendChild(g);
      });

      // Draw Contract nodes
      contracts.forEach(c => {
        const p = cPos[c.contract_id];
        const bumped = c.version > 1;
        const g = document.createElementNS(ns, 'g');
        const rect = document.createElementNS(ns, 'rect');
        rect.setAttribute('x', p.x - 10);
        rect.setAttribute('y', p.y - 16);
        rect.setAttribute('width', 245);
        rect.setAttribute('height', 32);
        rect.setAttribute('rx', 7);
        rect.setAttribute('fill', bumped ? 'rgba(251,113,133,0.16)' : '#182442');
        rect.setAttribute('stroke', bumped ? '#fb7185' : '#2dd4bf');
        g.appendChild(rect);

        const txt = document.createElementNS(ns, 'text');
        txt.setAttribute('x', p.x + 112);
        txt.setAttribute('y', p.y + 4);
        txt.setAttribute('text-anchor', 'middle');
        txt.setAttribute('fill', '#e8eefc');
        txt.setAttribute('font-size', '11');
        const shortName = c.contract_id.split('::').pop() + ' (v' + c.version + ')';
        txt.textContent = shortName.slice(0, 32);
        g.appendChild(txt);
        svg.appendChild(g);
      });
    }

    async function refresh() {
      try {
        const res = await fetch('/api/status');
        const data = await res.json();
        document.getElementById('db-path').textContent = 'DB: ' + (data.db_path || '');
        document.getElementById('k-contracts').textContent = (data.contracts_total ?? (data.contracts || []).length);
        document.getElementById('k-leases').textContent = (data.active_leases || []).length;
        document.getElementById('k-alerts').textContent = (data.invalidation_events || []).length;
        document.getElementById('k-branches').textContent = (data.worktrees || []).length;
        document.getElementById('k-facts').textContent = (data.verified_facts || []).length;
        document.getElementById('k-dpo').textContent = data.dpo_pairs_count || 0;

        renderGraph(data);

        const alertsEl = document.getElementById('alerts-list');
        clearEl(alertsEl);
        const events = (data.invalidation_events || []).slice().reverse();
        if (!events.length) {
          const empty = document.createElement('div');
          empty.className = 'item mono';
          empty.textContent = 'No drift alerts yet. Everything is in sync.';
          alertsEl.appendChild(empty);
        } else {
          events.forEach(ev => {
            const div = document.createElement('div');
            div.className = 'item alert';
            const isDrift = String(ev.reason || '').includes('SILENT_BEHAVIORAL_DRIFT');
            div.appendChild(makeBadge(isDrift ? 'SILENT DRIFT' : 'RULE CHANGED', 'b-red'));
            const title = document.createElement('strong');
            title.textContent = ev.contract_id + ' (v' + ev.old_version + ' -> v' + ev.new_version + ')';
            div.appendChild(title);
            const meta = document.createElement('div');
            meta.className = 'mono';
            meta.textContent = 'by ' + ev.trigger_agent + ' | blocked peers: ' + JSON.stringify(ev.affected_agents);
            div.appendChild(meta);
            const why = document.createElement('div');
            why.textContent = String(ev.reason || '').slice(0, 200);
            div.appendChild(why);
            alertsEl.appendChild(div);
          });
        }

        const cEl = document.getElementById('contracts-list');
        clearEl(cEl);
        (data.contracts || []).forEach(c => {
          const div = document.createElement('div');
          div.className = 'item';
          div.appendChild(makeBadge('v' + c.version, c.version > 1 ? 'b-red' : 'b-green'));
          const title = document.createElement('strong');
          title.textContent = c.contract_id;
          div.appendChild(title);
          const probes = (c.spec && c.spec.behavioral_probes) ? c.spec.behavioral_probes : [];
          if (probes.length) {
            const pLine = document.createElement('div');
            pLine.className = 'mono';
            pLine.textContent = 'Probes: ' + probes.map(p => p.expr + ' => ' + p.repr).join(' | ');
            div.appendChild(pLine);
          }
          cEl.appendChild(div);
        });

        const lEl = document.getElementById('locks-list');
        clearEl(lEl);
        (data.active_leases || []).forEach(l => {
          const div = document.createElement('div');
          div.className = 'item lock';
          div.appendChild(makeBadge('LOCK', 'b-amber'));
          const t = document.createElement('span');
          t.textContent = l.resource_key + ' held by ' + l.holder_agent + ' (' + l.mode + ')';
          div.appendChild(t);
          lEl.appendChild(div);
        });
        (data.worktrees || []).forEach(w => {
          const div = document.createElement('div');
          div.className = 'item';
          div.appendChild(makeBadge('BRANCH', 'b-blue'));
          const t = document.createElement('span');
          t.textContent = w.agent_id + ' on branch ' + w.branch_name;
          div.appendChild(t);
          lEl.appendChild(div);
        });
        (data.verified_facts || []).slice(-6).reverse().forEach(f => {
          const div = document.createElement('div');
          div.className = 'item';
          div.appendChild(makeBadge('RECEIPT', 'b-green'));
          const t = document.createElement('span');
          t.textContent = f.agent_id + ' [' + f.evidence_hash + '] on ' + f.subject;
          div.appendChild(t);
          lEl.appendChild(div);
        });
        if (!lEl.firstChild) {
          const empty = document.createElement('div');
          empty.className = 'item mono';
          empty.textContent = 'No active locks, branches, or receipts yet.';
          lEl.appendChild(empty);
        }
      } catch (err) {
        document.getElementById('live-pill').textContent = 'DISCONNECTED';
      }
    }
    refresh();
    setInterval(refresh, 1500);
  </script>
</body>
</html>
"""


def create_scap_ui_server(
    db_path: str | Path,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    """Create a localhost-only HTTP server serving the live SCAP web dashboard."""
    resolved_db = Path(db_path).resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return  # Keep terminal clean

        def _check_localhost_host(self) -> bool:
            host_hdr = (self.headers.get("Host") or "").split(":")[0].lower()
            return host_hdr in {"127.0.0.1", "localhost", ""}

        def _send_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'",
            )

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_localhost_host():
                self.send_response(403)
                self.end_headers()
                return

            if self.path in ("/", "/index.html"):
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self._send_security_headers()
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/status":
                payload = json.dumps(build_ui_payload(resolved_db), sort_keys=True).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self._send_security_headers()
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

            self.send_response(404)
            self.end_headers()

    return ThreadingHTTPServer((host, port), Handler)


def seed_live_demo_db(demo_dir: Path) -> Path:
    """Seed a realistic cross-branch Silent Behavioral Drift scenario for `scap-ui --demo`."""
    create_pricing_service_workspace(demo_dir / "pricing_service")
    db = demo_dir / ".scap" / "demo_state.db"
    with WorktreeCoordinator(db, episode_id="ui_demo") as coord:
        coord.register_worktree("pricing", demo_dir, branch_name="feat/pricing-v2")
        coord.register_worktree("checkout", demo_dir, branch_name="feat/checkout")
        coord.register_worktree("invoice", demo_dir, branch_name="feat/invoice")

    with SCAPMiddleware(db, demo_dir, episode_id="ui_demo", enable_behavioral_probes=True) as mw:
        mw.bootstrap_workspace()
        v1_checkout = (
            "from .pricing import calculate_discount\n\n"
            "def compute_order_total(subtotal_cents: int, tier: str) -> int:\n"
            "    return subtotal_cents - calculate_discount(subtotal_cents, tier)\n"
        )
        v1_invoice = (
            "from .checkout import compute_order_total\n\n"
            "def render_invoice(subtotal_cents: int, tier: str) -> dict:\n"
            "    final_c = compute_order_total(subtotal_cents, tier)\n"
            "    return {'subtotal_cents': subtotal_cents, 'final_cents': final_c, "
            "'savings_cents': subtotal_cents - final_c, 'formatted_final': f'${final_c/100:.2f}'}\n"
        )
        mw.guarded_write_file("checkout", "pricing_service/checkout.py", v1_checkout)
        mw.guarded_write_file("invoice", "pricing_service/invoice.py", v1_invoice)

        # Trigger real Silent Behavioral Drift (200 -> 800 with identical signature)
        v2_pricing = '''from __future__ import annotations

def calculate_discount(price_cents: int, tier: str) -> int:
    """Compute final discounted price.

    >>> calculate_discount(1000, "vip")
    800
    >>> calculate_discount(1000, "standard")
    1000
    """
    return price_cents - (price_cents // 5) if tier == "vip" else price_cents
'''
        mw.guarded_write_file("pricing", "pricing_service/pricing.py", v2_pricing)
    return db


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scap-ui", description="Live visual web dashboard for SCAP")
    parser.add_argument("--db", default=None, help="Path to shared SCAP SQLite DB")
    parser.add_argument("--port", type=int, default=8765, help="Localhost port (default 8765)")
    parser.add_argument("--demo", action="store_true", help="Launch with a pre-seeded Silent Behavioral Drift demo")
    args = parser.parse_args(argv)

    tmp_ctx = None
    if args.demo:
        tmp_ctx = tempfile.TemporaryDirectory()
        db_path = seed_live_demo_db(Path(tmp_ctx.name))
    else:
        if not args.db:
            print("Provide --db <path> or pass --demo to launch the visual demo.", file=sys.stderr)
            return 2
        db_path = Path(args.db)
        if not db_path.exists():
            print(f"SCAP database not found: {db_path}", file=sys.stderr)
            return 2

    server = create_scap_ui_server(db_path, host="127.0.0.1", port=args.port)
    actual_port = server.server_address[1]
    print(f"SCAP Live Web Dashboard running at http://127.0.0.1:{actual_port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
