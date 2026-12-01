"""Live Interactive Web Control Panel (`scap-ui`) — zero external deps, bound strictly to 127.0.0.1.

Features:
- Multi-repo switcher (watch multiple projects in one browser tab via `--extra name=db|repo`)
- Instant SQLite search + "Changed / Alerts Only" filter (scales smoothly to 5,000+ contracts)
- Interactive SVG dependency & alert map
- Real-time Drift Alerts with 1-click "Acknowledge / Unblock Agent" buttons
- Active Locks with 1-click "Release Lock" buttons
- Clickable Contract Inspector (inspect parameters, schema, behavioral probes, and dependents)
- Read-only Cross-Branch Overlap & Git Merge-Tree Checker (catches branch collisions without touching disk)
- Localhost hardening: strict Host/Origin check + per-process CSRF token + CSP + XSS-safe DOM rendering
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.middleware.worktree import WorktreeCoordinator
from coordination_lab.real_tasks.pricing_service_template import create_pricing_service_workspace
from coordination_lab.runtime import SCAPWorkspace


@dataclass(frozen=True)
class RepoTarget:
    name: str
    db_path: Path
    repo_root: Path | None = None


def _run_git_ro(repo_root: Path, *args: str, timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _list_git_branches(repo_root: Path | None) -> list[str]:
    if repo_root is None or not repo_root.is_dir():
        return []
    res = _run_git_ro(repo_root, "for-each-ref", "--sort=-committerdate", "--format=%(refname:short)", "refs/heads", "refs/remotes/origin")
    if res.returncode != 0:
        return []
    seen: list[str] = []
    for line in res.stdout.splitlines():
        b = line.strip()
        if not b or b.endswith("/HEAD") or b in seen:
            continue
        seen.append(b)
        if len(seen) >= 40:
            break
    return seen


def compare_git_branches(
    repo_root: Path,
    branch_a: str,
    branch_b: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Strictly read-only comparison of two Git branches (overlapping files, merge-tree, SCAP alerts)."""
    valid_branches = set(_list_git_branches(repo_root))
    if branch_a not in valid_branches:
        raise ValueError(f"Unknown branch '{branch_a}'")
    if branch_b not in valid_branches:
        raise ValueError(f"Unknown branch '{branch_b}'")
    if branch_a == branch_b:
        return {
            "branch_a": branch_a,
            "branch_b": branch_b,
            "ahead_a": 0,
            "ahead_b": 0,
            "files_a": [],
            "files_b": [],
            "overlapping_files": [],
            "git_text_conflict_free": True,
            "git_conflict_summary": "Same branch selected.",
            "scap_alerts": [],
        }

    base_res = _run_git_ro(repo_root, "merge-base", branch_a, branch_b)
    merge_base = base_res.stdout.strip() if base_res.returncode == 0 else ""

    counts_res = _run_git_ro(repo_root, "rev-list", "--left-right", "--count", f"{branch_a}...{branch_b}")
    ahead_a, ahead_b = 0, 0
    if counts_res.returncode == 0:
        parts = counts_res.stdout.strip().split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            ahead_a, ahead_b = int(parts[0]), int(parts[1])

    files_a: list[str] = []
    files_b: list[str] = []
    if merge_base:
        da = _run_git_ro(repo_root, "diff", "--name-only", f"{merge_base}..{branch_a}")
        db = _run_git_ro(repo_root, "diff", "--name-only", f"{merge_base}..{branch_b}")
        if da.returncode == 0:
            files_a = [x.strip() for x in da.stdout.splitlines() if x.strip()]
        if db.returncode == 0:
            files_b = [x.strip() for x in db.stdout.splitlines() if x.strip()]

    set_b = set(files_b)
    overlapping = [f for f in files_a if f in set_b]

    # Pure in-memory merge simulation (Git 2.38+ merge-tree --write-tree; never touches working tree!)
    mt = _run_git_ro(repo_root, "merge-tree", "--write-tree", branch_a, branch_b)
    conflict_free = mt.returncode == 0
    conflict_lines = [
        ln.strip()
        for ln in (mt.stdout + "\n" + mt.stderr).splitlines()
        if "CONFLICT" in ln or "conflict" in ln.lower()
    ][:12]
    conflict_summary = (
        "Git sees 0 text conflicts (warning: silent logic/contract drift can still happen!)."
        if conflict_free
        else ("\n".join(conflict_lines) or "Git detected text merge conflicts.")
    )

    # Match any SCAP invalidation alerts involving touched files
    touched_all = set(files_a) | set(files_b)
    scap_alerts: list[dict[str, Any]] = []
    if db_path and db_path.exists() and touched_all:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "invalidation_events" in tables:
                for r in conn.execute("SELECT * FROM invalidation_events ORDER BY event_id DESC LIMIT 50").fetchall():
                    cid = str(r["contract_id"])
                    if any(f in cid for f in touched_all):
                        scap_alerts.append(
                            {
                                "event_id": int(r["event_id"]),
                                "contract_id": cid,
                                "old_version": int(r["old_version"]),
                                "new_version": int(r["new_version"]),
                                "trigger_agent": r["trigger_agent"],
                                "reason": r["reason"],
                            }
                        )
        finally:
            conn.close()

    return {
        "branch_a": branch_a,
        "branch_b": branch_b,
        "merge_base": merge_base[:10] if merge_base else "",
        "ahead_a": ahead_a,
        "ahead_b": ahead_b,
        "files_a_count": len(files_a),
        "files_b_count": len(files_b),
        "overlapping_files": overlapping[:80],
        "overlapping_count": len(overlapping),
        "git_text_conflict_free": conflict_free,
        "git_conflict_summary": conflict_summary,
        "scap_alerts": scap_alerts,
    }


def _infer_repo_root(db_path: Path, conn: sqlite3.Connection, tables: set[str]) -> Path | None:
    if "worktree_lanes" in tables:
        row = conn.execute("SELECT worktree_path FROM worktree_lanes ORDER BY updated_at DESC LIMIT 1").fetchone()
        if row and row["worktree_path"]:
            p = Path(row["worktree_path"])
            if p.is_dir():
                return p
    # If db lives inside <repo>/.scap/*.db, check parent.parent
    if db_path.parent.name == ".scap" and (db_path.parent.parent / ".git").exists():
        return db_path.parent.parent
    return None


def build_ui_payload(
    db_path: str | Path,
    *,
    query: str = "",
    only_changed: bool = False,
    repo_root: Path | None = None,
    available_repos: list[str] | None = None,
    active_repo: str = "default",
) -> dict[str, Any]:
    """Read live dashboard state in a SINGLE read-only SQLite connection (zero write contention)."""
    path = Path(db_path)
    now = time.time()
    q = query.strip()
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        inferred_root = repo_root or _infer_repo_root(path, conn, tables)

        contracts_total = (
            int(conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0])
            if "contracts" in tables
            else 0
        )

        if "contracts" in tables:
            clauses: list[str] = []
            params: list[Any] = []
            if q:
                clauses.append("(contract_id LIKE ? OR owner_agent LIKE ?)")
                like = f"%{q}%"
                params.extend([like, like])
            if only_changed:
                clauses.append("version > 1")
            where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            contracts_matched = int(
                conn.execute(f"SELECT COUNT(*) FROM contracts{where_sql}", params).fetchone()[0]
            )
            rows = conn.execute(
                f"SELECT * FROM contracts{where_sql} ORDER BY version DESC, updated_at DESC, contract_id ASC LIMIT 150",
                params,
            ).fetchall()
            contracts = [
                {
                    "contract_id": r["contract_id"],
                    "version": int(r["version"]),
                    "spec": json.loads(r["spec_json"]),
                    "owner_agent": r["owner_agent"],
                    "validator_name": r["validator_name"],
                    "status": r["status"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]
        else:
            contracts_matched = 0
            contracts = []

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
            [dict(r) for r in conn.execute("SELECT * FROM assumptions WHERE status IN ('active','invalidated') ORDER BY created_at DESC LIMIT 120").fetchall()]
            if "assumptions" in tables
            else []
        )
        # Collect invalidated agents so UI can show 1-click Unblock/Acknowledge buttons
        blocked_agents = (
            [
                r["agent_id"]
                for r in conn.execute(
                    "SELECT DISTINCT agent_id FROM assumptions WHERE status = 'invalidated' ORDER BY agent_id"
                ).fetchall()
            ]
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
        "active_repo": active_repo,
        "available_repos": available_repos or [active_repo],
        "repo_root": str(inferred_root) if inferred_root else "",
        "git_branches": _list_git_branches(inferred_root),
        "contracts": contracts,
        "contracts_total": contracts_total,
        "contracts_matched": contracts_matched,
        "active_leases": leases,
        "invalidation_events": events,
        "blocked_agents": blocked_agents,
        "verified_facts": facts,
        "dead_ends": dead_ends,
        "assumptions": assumptions,
        "worktrees": worktrees,
        "dpo_pairs_count": neg_count,
        "server_time": now,
    }


DASHBOARD_HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>SCAP Live Agent Control Panel</title>
  <style>
    :root {
      --bg: #0b1020;
      --panel: #131b31;
      --panel2: #0e1529;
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
      padding: 18px 20px 36px;
    }
    header {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 16px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 12px;
    }
    h1 { margin: 0; font-size: 20px; letter-spacing: 0.3px; }
    .header-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
    .pill {
      font-size: 12px;
      padding: 5px 10px;
      border-radius: 999px;
      background: rgba(45, 212, 191, 0.14);
      color: var(--green);
      border: 1px solid rgba(45, 212, 191, 0.35);
    }
    select, input[type="text"], button {
      background: var(--panel2);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 7px;
      padding: 6px 10px;
      font-size: 13px;
    }
    button {
      cursor: pointer;
      font-weight: 600;
      transition: border-color 0.15s, background 0.15s;
    }
    button:hover { border-color: var(--blue); background: #182442; }
    button.btn-primary { background: rgba(96, 165, 250, 0.18); border-color: rgba(96, 165, 250, 0.55); color: #dbeafe; }
    button.btn-warn { background: rgba(251, 191, 36, 0.15); border-color: rgba(251, 191, 36, 0.5); color: var(--amber); padding: 3px 8px; font-size: 11px; }
    button.btn-green { background: rgba(45, 212, 191, 0.15); border-color: rgba(45, 212, 191, 0.5); color: var(--green); padding: 3px 8px; font-size: 11px; }
    .toast {
      display: none;
      margin-bottom: 12px;
      padding: 10px 14px;
      border-radius: 8px;
      font-size: 13px;
      border: 1px solid rgba(45, 212, 191, 0.45);
      background: rgba(45, 212, 191, 0.12);
      color: var(--text);
    }
    .toast.err { border-color: rgba(251, 113, 133, 0.65); background: rgba(251, 113, 133, 0.14); }
    .kpis {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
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
      grid-template-columns: 1.3fr 1fr;
      gap: 16px;
    }
    @media (max-width: 960px) { .grid { grid-template-columns: 1fr; } }
    h2 { margin: 0 0 10px 0; font-size: 13px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.8px; }
    svg { width: 100%; height: 320px; background: var(--panel2); border-radius: 8px; border: 1px solid var(--border); }
    .list { display: flex; flex-direction: column; gap: 8px; max-height: 340px; overflow-y: auto; }
    .item {
      padding: 10px 12px;
      border-radius: 8px;
      background: var(--panel2);
      border: 1px solid var(--border);
      font-size: 13px;
      line-height: 1.45;
    }
    .item.clickable { cursor: pointer; }
    .item.clickable:hover { border-color: var(--blue); }
    .item.alert { border-color: rgba(251, 113, 133, 0.7); background: rgba(251, 113, 133, 0.08); }
    .item.lock { border-color: rgba(251, 191, 36, 0.7); background: rgba(251, 191, 36, 0.08); }
    .row-between { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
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
    .toolbar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
    .toolbar input[type="text"] { flex: 1; min-width: 180px; }
    .chk-label { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); cursor: pointer; }
    .detail-box {
      margin-top: 8px;
      padding: 10px;
      border-radius: 6px;
      background: #090e1c;
      border: 1px solid #2b3c63;
      white-space: pre-wrap;
      word-break: break-word;
    }
    .bottom-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-top: 16px; }
    @media (max-width: 960px) { .bottom-grid { grid-template-columns: 1fr; } }
    .compare-bar { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 10px; }
    .compare-bar select { max-width: 280px; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>SCAP Live Agent Coordination Monitor</h1>
      <div id="db-path" class="mono">Loading database...</div>
    </div>
    <div class="header-controls">
      <label class="mono" for="repo-select">Project:</label>
      <select id="repo-select"></select>
      <span id="live-pill" class="pill">LIVE &bull; auto-refresh 2s</span>
    </div>
  </header>

  <div id="toast" class="toast"></div>

  <section class="kpis">
    <div class="card"><div class="kpi-label">Tracked Rules</div><div id="k-contracts" class="kpi-val">0</div></div>
    <div class="card"><div class="kpi-label">Active Locks</div><div id="k-leases" class="kpi-val" style="color:var(--amber)">0</div></div>
    <div class="card"><div class="kpi-label">Drift Alerts</div><div id="k-alerts" class="kpi-val" style="color:var(--red)">0</div></div>
    <div class="card"><div class="kpi-label">Git Branches</div><div id="k-branches" class="kpi-val" style="color:var(--blue)">0</div></div>
    <div class="card"><div class="kpi-label">Verified Receipts</div><div id="k-facts" class="kpi-val" style="color:var(--green)">0</div></div>
    <div class="card"><div class="kpi-label">Training Pairs</div><div id="k-dpo" class="kpi-val">0</div></div>
  </section>

  <section class="card" style="margin-bottom:16px">
    <h2>Cross-Branch Overlap &amp; Merge Checker (Read-Only Git Scan)</h2>
    <div class="compare-bar">
      <select id="branch-a"></select>
      <span class="mono">vs</span>
      <select id="branch-b"></select>
      <button id="btn-compare" class="btn-primary">Check Overlap &amp; Merge Gate</button>
      <span id="branch-hint" class="mono"></span>
    </div>
    <div id="compare-result"></div>
  </section>

  <section class="grid">
    <div class="card">
      <h2>Live Dependency &amp; Alert Map</h2>
      <svg id="graph" viewBox="0 0 720 320"></svg>
    </div>
    <div class="card">
      <div class="row-between" style="margin-bottom:8px">
        <h2 style="margin:0">Drift Alerts &amp; Blocked Agents</h2>
        <div id="blocked-actions"></div>
      </div>
      <div id="alerts-list" class="list"></div>
    </div>
  </section>

  <section class="bottom-grid">
    <div class="card">
      <div class="row-between" style="margin-bottom:8px">
        <h2 style="margin:0">Rules &amp; Behavioral Probes (Click to Inspect)</h2>
        <span id="contracts-count-badge" class="mono"></span>
      </div>
      <div class="toolbar">
        <input id="search-input" type="text" placeholder="Search file, function, or type (e.g. sql.mjs, execution)..." />
        <label class="chk-label"><input id="only-changed" type="checkbox" /> Changed only (v2+)</label>
      </div>
      <div id="contracts-list" class="list"></div>
    </div>
    <div class="card">
      <h2>Active Locks, Git Worktrees &amp; Verified Receipts</h2>
      <div id="locks-list" class="list"></div>
    </div>
  </section>

  <script>
    const SCAP_TOKEN = "__SCAP_CSRF_TOKEN__";
    let activeRepo = "";
    let selectedContractId = null;
    let lastBranchesKey = "";

    function clearEl(el) { while (el.firstChild) el.removeChild(el.firstChild); }

    function makeBadge(text, cls) {
      const span = document.createElement('span');
      span.className = 'badge ' + cls;
      span.textContent = text;
      return span;
    }

    function showToast(msg, isErr) {
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.className = isErr ? 'toast err' : 'toast';
      t.style.display = 'block';
      setTimeout(() => { t.style.display = 'none'; }, 5000);
    }

    async function postJson(url, body) {
      const res = await fetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-SCAP-Token': SCAP_TOKEN,
        },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
      return data;
    }

    async function runAction(action, params) {
      try {
        const res = await postJson('/api/action', Object.assign({ repo: activeRepo, action }, params));
        showToast(res.message || 'Action completed.', false);
        refresh();
      } catch (err) {
        showToast('Action failed: ' + err.message, true);
      }
    }

    async function runBranchCompare() {
      const ba = document.getElementById('branch-a').value;
      const bb = document.getElementById('branch-b').value;
      const out = document.getElementById('compare-result');
      clearEl(out);
      if (!ba || !bb) {
        showToast('Select two branches first.', true);
        return;
      }
      const loading = document.createElement('div');
      loading.className = 'item mono';
      loading.textContent = 'Comparing ' + ba + ' vs ' + bb + ' (read-only)...';
      out.appendChild(loading);
      try {
        const r = await postJson('/api/compare-branches', { repo: activeRepo, branch_a: ba, branch_b: bb });
        clearEl(out);
        const box = document.createElement('div');
        box.className = 'item' + ((r.overlapping_count > 0 || !r.git_text_conflict_free) ? ' alert' : '');

        box.appendChild(makeBadge(
          r.overlapping_count > 0 ? (r.overlapping_count + ' OVERLAPPING FILES') : '0 FILE OVERLAPS',
          r.overlapping_count > 0 ? 'b-red' : 'b-green'
        ));
        box.appendChild(makeBadge(
          r.git_text_conflict_free ? 'TEXT-CLEAN' : 'TEXT CONFLICTS',
          r.git_text_conflict_free ? 'b-blue' : 'b-red'
        ));

        const title = document.createElement('strong');
        title.textContent = r.branch_a + ' (+' + r.ahead_a + ' commits) vs ' + r.branch_b + ' (+' + r.ahead_b + ' commits)';
        box.appendChild(title);

        const summary = document.createElement('div');
        summary.className = 'mono';
        summary.style.marginTop = '6px';
        summary.textContent = r.git_conflict_summary;
        box.appendChild(summary);

        if (r.overlapping_files && r.overlapping_files.length) {
          const detail = document.createElement('div');
          detail.className = 'detail-box mono';
          detail.textContent = 'Files edited by BOTH branches:\n' + r.overlapping_files.map(f => '  - ' + f).join('\n');
          box.appendChild(detail);
        }
        if (r.scap_alerts && r.scap_alerts.length) {
          const al = document.createElement('div');
          al.className = 'detail-box mono';
          al.textContent = 'SCAP semantic alerts touching these files:\n' + r.scap_alerts.map(a => '  - ' + a.contract_id + ': ' + a.reason).join('\n');
          box.appendChild(al);
        }
        out.appendChild(box);
      } catch (err) {
        clearEl(out);
        showToast('Branch compare failed: ' + err.message, true);
      }
    }

    function syncBranchDropdowns(branches) {
      const key = activeRepo + '|' + (branches || []).join(',');
      if (key === lastBranchesKey) return;
      lastBranchesKey = key;
      const selA = document.getElementById('branch-a');
      const selB = document.getElementById('branch-b');
      const hint = document.getElementById('branch-hint');
      clearEl(selA);
      clearEl(selB);
      if (!branches || !branches.length) {
        hint.textContent = 'No local Git repo linked to this DB.';
        return;
      }
      hint.textContent = branches.length + ' branches ready';
      branches.forEach((b, idx) => {
        const o1 = document.createElement('option');
        o1.value = b; o1.textContent = b;
        selA.appendChild(o1);
        const o2 = document.createElement('option');
        o2.value = b; o2.textContent = b;
        if (idx === 1) o2.selected = true;
        selB.appendChild(o2);
      });
    }

    function renderGraph(data) {
      const svg = document.getElementById('graph');
      clearEl(svg);
      const ns = 'http://www.w3.org/2000/svg';

      const contracts = (data.contracts || []).slice(0, 14);
      const assumptions = data.assumptions || [];
      const agentSet = new Set();
      (data.worktrees || []).forEach(w => agentSet.add(w.agent_id));
      assumptions.forEach(a => agentSet.add(a.agent_id));
      (data.active_leases || []).forEach(l => agentSet.add(l.holder_agent));
      const agents = Array.from(agentSet).slice(0, 14);

      const branchByAgent = {};
      (data.worktrees || []).forEach(w => { branchByAgent[w.agent_id] = w.branch_name; });

      const cPos = {};
      contracts.forEach((c, i) => {
        const y = 34 + i * Math.min(42, Math.floor(265 / Math.max(1, contracts.length)));
        cPos[c.contract_id] = { x: 465, y };
      });

      const aPos = {};
      agents.forEach((ag, i) => {
        const y = 34 + i * Math.min(46, Math.floor(265 / Math.max(1, agents.length)));
        aPos[ag] = { x: 115, y };
      });

      const seenEdges = new Set();
      assumptions.forEach(a => {
        const p1 = aPos[a.agent_id];
        const p2 = cPos[a.contract_id];
        if (!p1 || !p2) return;
        const key = a.agent_id + '->' + a.contract_id + ':' + a.status;
        if (seenEdges.has(key)) return;
        seenEdges.add(key);

        const line = document.createElementNS(ns, 'line');
        line.setAttribute('x1', p1.x + 90);
        line.setAttribute('y1', p1.y);
        line.setAttribute('x2', p2.x - 10);
        line.setAttribute('y2', p2.y);
        line.setAttribute('stroke', a.status === 'invalidated' ? '#fb7185' : '#2dd4bf');
        line.setAttribute('stroke-width', a.status === 'invalidated' ? '2.5' : '1.4');
        if (a.status === 'invalidated') line.setAttribute('stroke-dasharray', '5,4');
        svg.appendChild(line);
      });

      agents.forEach(ag => {
        const p = aPos[ag];
        const g = document.createElementNS(ns, 'g');
        const rect = document.createElementNS(ns, 'rect');
        rect.setAttribute('x', p.x - 90);
        rect.setAttribute('y', p.y - 14);
        rect.setAttribute('width', 180);
        rect.setAttribute('height', 28);
        rect.setAttribute('rx', 6);
        rect.setAttribute('fill', '#182442');
        rect.setAttribute('stroke', '#60a5fa');
        g.appendChild(rect);

        const txt = document.createElementNS(ns, 'text');
        txt.setAttribute('x', p.x);
        txt.setAttribute('y', p.y + 4);
        txt.setAttribute('text-anchor', 'middle');
        txt.setAttribute('fill', '#e8eefc');
        txt.setAttribute('font-size', '11');
        const br = branchByAgent[ag] ? (' [' + branchByAgent[ag] + ']') : '';
        txt.textContent = (ag + br).slice(0, 26);
        g.appendChild(txt);
        svg.appendChild(g);
      });

      contracts.forEach(c => {
        const p = cPos[c.contract_id];
        const bumped = c.version > 1;
        const g = document.createElementNS(ns, 'g');
        const rect = document.createElementNS(ns, 'rect');
        rect.setAttribute('x', p.x - 10);
        rect.setAttribute('y', p.y - 14);
        rect.setAttribute('width', 250);
        rect.setAttribute('height', 28);
        rect.setAttribute('rx', 6);
        rect.setAttribute('fill', bumped ? 'rgba(251,113,133,0.16)' : '#182442');
        rect.setAttribute('stroke', bumped ? '#fb7185' : '#2dd4bf');
        g.appendChild(rect);

        const txt = document.createElementNS(ns, 'text');
        txt.setAttribute('x', p.x + 115);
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
        const q = document.getElementById('search-input').value || '';
        const onlyChanged = document.getElementById('only-changed').checked ? '1' : '0';
        const qs = new URLSearchParams({ q, only_changed: onlyChanged });
        if (activeRepo) qs.set('repo', activeRepo);

        const res = await fetch('/api/status?' + qs.toString());
        const data = await res.json();

        // Populate multi-repo switcher
        const repoSel = document.getElementById('repo-select');
        const repos = data.available_repos || [];
        if (repoSel.options.length !== repos.length) {
          clearEl(repoSel);
          repos.forEach(rn => {
            const opt = document.createElement('option');
            opt.value = rn;
            opt.textContent = rn;
            if (rn === data.active_repo) opt.selected = true;
            repoSel.appendChild(opt);
          });
        }
        activeRepo = data.active_repo || '';
        syncBranchDropdowns(data.git_branches || []);

        document.getElementById('db-path').textContent =
          'DB: ' + (data.db_path || '') + (data.repo_root ? ('  |  Repo: ' + data.repo_root) : '');
        document.getElementById('k-contracts').textContent = (data.contracts_total ?? (data.contracts || []).length);
        document.getElementById('k-leases').textContent = (data.active_leases || []).length;
        document.getElementById('k-alerts').textContent = (data.invalidation_events || []).length;
        document.getElementById('k-branches').textContent = (data.worktrees || []).length;
        document.getElementById('k-facts').textContent = (data.verified_facts || []).length;
        document.getElementById('k-dpo').textContent = data.dpo_pairs_count || 0;
        document.getElementById('live-pill').textContent = 'LIVE \u2022 auto-refresh 2s';

        renderGraph(data);

        // Blocked agent quick unblock buttons
        const baEl = document.getElementById('blocked-actions');
        clearEl(baEl);
        (data.blocked_agents || []).forEach(ag => {
          const btn = document.createElement('button');
          btn.className = 'btn-green';
          btn.style.marginLeft = '6px';
          btn.textContent = 'Unblock ' + ag;
          btn.onclick = () => runAction('ack_agent', { agent_id: ag });
          baEl.appendChild(btn);
        });

        // Drift alerts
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
            const top = document.createElement('div');
            top.className = 'row-between';
            const left = document.createElement('div');
            const isDrift = String(ev.reason || '').includes('SILENT_BEHAVIORAL_DRIFT');
            left.appendChild(makeBadge(isDrift ? 'SILENT DRIFT' : 'RULE CHANGED', 'b-red'));
            const title = document.createElement('strong');
            title.textContent = ev.contract_id + ' (v' + ev.old_version + ' -> v' + ev.new_version + ')';
            left.appendChild(title);
            top.appendChild(left);

            const affected = ev.affected_agents || [];
            if (affected.length) {
              const btn = document.createElement('button');
              btn.className = 'btn-green';
              btn.textContent = 'Ack All (' + affected.length + ')';
              btn.onclick = async () => {
                for (const ag of affected) {
                  await runAction('ack_agent', { agent_id: ag });
                }
              };
              top.appendChild(btn);
            }
            div.appendChild(top);

            const meta = document.createElement('div');
            meta.className = 'mono';
            meta.textContent = 'by ' + ev.trigger_agent + ' | affected: ' + JSON.stringify(affected);
            div.appendChild(meta);
            const why = document.createElement('div');
            why.textContent = String(ev.reason || '').slice(0, 240);
            div.appendChild(why);
            alertsEl.appendChild(div);
          });
        }

        // Contracts list with clickable inspector
        const matched = data.contracts_matched ?? (data.contracts || []).length;
        const shown = (data.contracts || []).length;
        document.getElementById('contracts-count-badge').textContent =
          'Showing ' + shown + ' of ' + matched + ' matching';

        const depsByCid = {};
        (data.assumptions || []).forEach(a => {
          if (!depsByCid[a.contract_id]) depsByCid[a.contract_id] = [];
          depsByCid[a.contract_id].push(a.agent_id + ' [' + a.status + ']');
        });

        const cEl = document.getElementById('contracts-list');
        clearEl(cEl);
        if (!shown) {
          const empty = document.createElement('div');
          empty.className = 'item mono';
          empty.textContent = 'No rules match your filter.';
          cEl.appendChild(empty);
        } else {
          (data.contracts || []).forEach(c => {
            const div = document.createElement('div');
            div.className = 'item clickable';
            div.onclick = () => {
              selectedContractId = (selectedContractId === c.contract_id) ? null : c.contract_id;
              refresh();
            };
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

            if (selectedContractId === c.contract_id) {
              const det = document.createElement('div');
              det.className = 'detail-box mono';
              const deps = depsByCid[c.contract_id] || [];
              det.textContent =
                'Owner: ' + c.owner_agent + ' | Status: ' + c.status + '\n' +
                'Dependents: ' + (deps.length ? deps.join(', ') : '(none registered yet)') + '\n' +
                'Spec:\n' + JSON.stringify(c.spec, null, 2);
              div.appendChild(det);
            }
            cEl.appendChild(div);
          });
        }

        // Locks, Branches, Receipts
        const lEl = document.getElementById('locks-list');
        clearEl(lEl);
        (data.active_leases || []).forEach(l => {
          const div = document.createElement('div');
          div.className = 'item lock row-between';
          const left = document.createElement('div');
          left.appendChild(makeBadge('LOCK', 'b-amber'));
          const t = document.createElement('span');
          t.textContent = l.resource_key + ' held by ' + l.holder_agent + ' (' + l.mode + ')';
          left.appendChild(t);
          div.appendChild(left);

          const btn = document.createElement('button');
          btn.className = 'btn-warn';
          btn.textContent = 'Release Lock';
          btn.onclick = () => runAction('release_lease', {
            agent_id: l.holder_agent,
            resource_key: l.resource_key,
          });
          div.appendChild(btn);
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

    document.getElementById('search-input').addEventListener('input', () => refresh());
    document.getElementById('only-changed').addEventListener('change', () => refresh());
    document.getElementById('btn-compare').addEventListener('click', () => runBranchCompare());
    document.getElementById('repo-select').addEventListener('change', (e) => {
      activeRepo = e.target.value;
      selectedContractId = null;
      lastBranchesKey = "";
      clearEl(document.getElementById('compare-result'));
      refresh();
    });

    refresh();
    setInterval(refresh, 2000);
  </script>
</body>
</html>
"""


def create_scap_ui_server(
    db_path: str | Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    repo_root: str | Path | None = None,
    extra_targets: list[RepoTarget] | None = None,
    default_name: str | None = None,
) -> ThreadingHTTPServer:
    """Create a localhost-only HTTP control panel server for SCAP."""
    resolved_db = Path(db_path).resolve()
    primary_name = default_name or resolved_db.stem or "default"
    targets: dict[str, RepoTarget] = {
        primary_name: RepoTarget(
            name=primary_name,
            db_path=resolved_db,
            repo_root=Path(repo_root).resolve() if repo_root else None,
        )
    }
    for t in extra_targets or []:
        targets[t.name] = RepoTarget(
            name=t.name,
            db_path=t.db_path.resolve(),
            repo_root=t.repo_root.resolve() if t.repo_root else None,
        )

    csrf_token = secrets.token_hex(24)
    html_bytes = DASHBOARD_HTML_TEMPLATE.replace("__SCAP_CSRF_TOKEN__", csrf_token).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _check_localhost_host(self) -> bool:
            host_hdr = (self.headers.get("Host") or "").split(":")[0].lower()
            return host_hdr in {"127.0.0.1", "localhost", ""}

        def _check_post_security(self) -> bool:
            if not self._check_localhost_host():
                return False
            origin = (self.headers.get("Origin") or "").lower()
            if origin and not (origin.startswith("http://127.0.0.1:") or origin.startswith("http://localhost:")):
                return False
            tok = self.headers.get("X-SCAP-Token") or ""
            return secrets.compare_digest(tok, csrf_token)

        def _send_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'",
            )

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            payload = json.dumps(data, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _resolve_target(self, name: str | None) -> RepoTarget:
            if name and name in targets:
                return targets[name]
            return targets[primary_name]

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_localhost_host():
                self.send_response(403)
                self.end_headers()
                return

            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self._send_security_headers()
                self.send_header("Content-Length", str(len(html_bytes)))
                self.end_headers()
                self.wfile.write(html_bytes)
                return

            if parsed.path == "/api/status":
                qs = parse_qs(parsed.query)
                req_repo = (qs.get("repo") or [""])[0]
                target = self._resolve_target(req_repo)
                query = (qs.get("q") or [""])[0]
                only_changed = (qs.get("only_changed") or ["0"])[0] in {"1", "true", "yes"}
                data = build_ui_payload(
                    target.db_path,
                    query=query,
                    only_changed=only_changed,
                    repo_root=target.repo_root,
                    available_repos=list(targets.keys()),
                    active_repo=target.name,
                )
                self._send_json(200, data)
                return

            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_post_security():
                self._send_json(403, {"error": "Forbidden: invalid localhost origin or CSRF token"})
                return

            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 65_536:
                self._send_json(400, {"error": "Invalid request body size"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(400, {"error": "Invalid JSON body"})
                return
            if not isinstance(body, dict):
                self._send_json(400, {"error": "JSON body must be an object"})
                return

            target = self._resolve_target(str(body.get("repo") or ""))

            if parsed.path == "/api/action":
                action = str(body.get("action") or "")
                with SCAPWorkspace(db_path=target.db_path) as ws:
                    if action == "ack_agent":
                        agent_id = str(body.get("agent_id") or "").strip()
                        if not agent_id:
                            self._send_json(400, {"error": "agent_id is required"})
                            return
                        refreshed = ws.state.acknowledge_agent_assumptions(agent_id)
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "agent_id": agent_id,
                                "refreshed": refreshed,
                                "message": f"Unblocked '{agent_id}' and synced {len(refreshed)} rule(s).",
                            },
                        )
                        return

                    if action == "release_lease":
                        agent_id = str(body.get("agent_id") or "").strip()
                        resource_key = str(body.get("resource_key") or "").strip()
                        if not agent_id or not resource_key:
                            self._send_json(400, {"error": "agent_id and resource_key are required"})
                            return
                        ws.protocol.release_lease(agent_id, resource_key)
                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "message": f"Released lock '{resource_key}' held by '{agent_id}'.",
                            },
                        )
                        return

                self._send_json(400, {"error": f"Unknown action '{action}'"})
                return

            if parsed.path == "/api/compare-branches":
                branch_a = str(body.get("branch_a") or "").strip()
                branch_b = str(body.get("branch_b") or "").strip()
                root = target.repo_root
                if root is None:
                    # Try inferring from DB worktree lanes
                    conn = sqlite3.connect(f"file:{target.db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
                    conn.row_factory = sqlite3.Row
                    try:
                        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                        root = _infer_repo_root(target.db_path, conn, tables)
                    finally:
                        conn.close()
                if root is None:
                    self._send_json(400, {"error": "No Git repository linked to this dashboard target."})
                    return
                try:
                    result = compare_git_branches(root, branch_a, branch_b, db_path=target.db_path)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                self._send_json(200, result)
                return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer((host, port), Handler)
    server.csrf_token = csrf_token  # type: ignore[attr-defined]
    return server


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


def _parse_extra_target(spec: str) -> RepoTarget:
    """Parse `name=db_path` or `name=db_path|repo_root`."""
    if "=" not in spec:
        raise ValueError(f"Invalid --extra '{spec}'; expected name=db_path or name=db_path|repo_root")
    name, rest = spec.split("=", 1)
    if "|" in rest:
        db_s, repo_s = rest.split("|", 1)
        return RepoTarget(name=name.strip(), db_path=Path(db_s.strip()), repo_root=Path(repo_s.strip()))
    return RepoTarget(name=name.strip(), db_path=Path(rest.strip()), repo_root=None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scap-ui", description="Live interactive control panel for SCAP")
    parser.add_argument("--db", default=None, help="Path to primary SCAP SQLite DB")
    parser.add_argument("--repo", default=None, help="Optional path to primary Git repo (read-only branch compare)")
    parser.add_argument("--name", default=None, help="Optional display name for primary project")
    parser.add_argument(
        "--extra",
        action="append",
        default=[],
        help="Add another project tab: name=db_path or name=db_path|repo_root (repeatable)",
    )
    parser.add_argument("--port", type=int, default=8765, help="Localhost port (default 8765)")
    parser.add_argument("--demo", action="store_true", help="Launch with a pre-seeded Silent Behavioral Drift demo")
    args = parser.parse_args(argv)

    tmp_ctx = None
    extra_targets: list[RepoTarget] = []
    if args.demo:
        tmp_ctx = tempfile.TemporaryDirectory()
        db_path = seed_live_demo_db(Path(tmp_ctx.name))
        repo_root = Path(tmp_ctx.name)
    else:
        if not args.db:
            print("Provide --db <path> or pass --demo to launch the visual demo.", file=sys.stderr)
            return 2
        db_path = Path(args.db)
        if not db_path.exists():
            print(f"SCAP database not found: {db_path}", file=sys.stderr)
            return 2
        repo_root = Path(args.repo) if args.repo else None
        for raw in args.extra:
            t = _parse_extra_target(raw)
            if not t.db_path.exists():
                print(f"Extra SCAP database not found: {t.db_path}", file=sys.stderr)
                return 2
            extra_targets.append(t)

    server = create_scap_ui_server(
        db_path,
        host="127.0.0.1",
        port=args.port,
        repo_root=repo_root,
        extra_targets=extra_targets,
        default_name=args.name,
    )
    actual_port = server.server_address[1]
    print(f"SCAP Live Control Panel running at http://127.0.0.1:{actual_port}  (Ctrl+C to stop)")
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
