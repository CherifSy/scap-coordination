"""Cross-Branch / Git Worktree SCAP Coordinator.

Solves a classic multi-agent blind spot:
When Agent A edits `pricing.py` on `branch-pricing` and Agent B edits `checkout.py` on
`branch-checkout`, `git merge` reports **0 text conflicts** — even if Agent A silently
flipped `calculate_discount` from returning `200` to returning `800`!

This coordinator binds multiple isolated Git worktrees (each on its own branch) to ONE
shared central `.scap/state.db` SQLite WAL store, tracks per-branch contracts & assumptions,
and exposes a deterministic **Pre-Merge Semantic Gate** that blocks merges when any branch
relies on a stale structural or behavioral contract from another branch.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.runtime import AssumptionStatus


@dataclass(frozen=True)
class BranchMergeCheck:
    decision: str  # "allow" | "block"
    source_branch: str
    target_branch: str
    git_text_conflict_free: bool | None
    semantic_conflicts: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_git_branch(worktree_path: str | Path) -> str:
    """Safely read current Git branch name for a worktree (`shell=False`)."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(Path(worktree_path).resolve()),
            shell=False,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except OSError:
        pass
    return "detached"


def check_git_text_merge_clean(repo_root: str | Path, branch_a: str, branch_b: str) -> bool | None:
    """Use `git merge-tree --write-tree -- branch_a branch_b` (read-only, option-injection safe)."""
    if branch_a.startswith("-") or branch_b.startswith("-"):
        return None
    try:
        proc = subprocess.run(
            ["git", "merge-tree", "--write-tree", "--", branch_a, branch_b],
            cwd=str(Path(repo_root).resolve()),
            shell=False,
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
        return proc.returncode == 0
    except OSError:
        return None


class WorktreeCoordinator:
    """Coordinates multiple isolated Git worktrees/branches against one shared SCAP SQLite DB."""

    def __init__(self, shared_db_path: str | Path, episode_id: str = "worktree_session") -> None:
        self.db_path = Path(shared_db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.episode_id = episode_id
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_branch_table()

    def _init_branch_table(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA busy_timeout=10000;")
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS worktree_lanes (
                    agent_id TEXT PRIMARY KEY,
                    branch_name TEXT NOT NULL,
                    worktree_path TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    updated_at REAL NOT NULL
                );
                """
            )
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(worktree_lanes)").fetchall()}
            if "status" not in cols:
                self._conn.execute("ALTER TABLE worktree_lanes ADD COLUMN status TEXT NOT NULL DEFAULT 'active';")

    def abandon_worktree(self, agent_id: str) -> None:
        """Mark an abandoned/experimental branch lane so its changes do not block other branches."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE worktree_lanes SET status = 'abandoned', updated_at = ? WHERE agent_id = ?",
                (time.time(), agent_id),
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "WorktreeCoordinator":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def register_worktree(
        self,
        agent_id: str,
        worktree_path: str | Path,
        branch_name: str | None = None,
    ) -> dict[str, Any]:
        wt = Path(worktree_path).resolve()
        branch = branch_name or detect_git_branch(wt)
        ts = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO worktree_lanes (agent_id, branch_name, worktree_path, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    branch_name = excluded.branch_name,
                    worktree_path = excluded.worktree_path,
                    updated_at = excluded.updated_at
                """,
                (agent_id, branch, str(wt), ts),
            )
        return {"agent_id": agent_id, "branch_name": branch, "worktree_path": str(wt), "updated_at": ts}

    def list_worktrees(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM worktree_lanes ORDER BY agent_id ASC").fetchall()
        return [dict(r) for r in rows]

    def get_worktree(self, agent_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM worktree_lanes WHERE agent_id = ?", (agent_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def open_middleware_for_agent(
        self,
        agent_id: str,
        worktree_path: str | Path | None = None,
        enable_behavioral_probes: bool = True,
    ) -> SCAPMiddleware:
        """Open a SCAPMiddleware scoped to `agent_id`'s isolated worktree but backed by the shared central DB."""
        if worktree_path is not None:
            self.register_worktree(agent_id, worktree_path)
            wt_root = Path(worktree_path).resolve()
        else:
            rec = self.get_worktree(agent_id)
            if rec is None:
                raise KeyError(f"Agent '{agent_id}' has no registered worktree. Call register_worktree first.")
            wt_root = Path(rec["worktree_path"])
        return SCAPMiddleware(
            db_path=self.db_path,
            workspace_root=wt_root,
            episode_id=self.episode_id,
            enable_behavioral_probes=enable_behavioral_probes,
        )

    def check_merge_gate(
        self,
        agent_id: str,
        target_branch: str = "main",
        repo_root: str | Path | None = None,
    ) -> BranchMergeCheck:
        """Pre-Merge / Pre-PR Gate: blocks merging `agent_id`'s branch if any assumption drifted on another branch.

        Even if `git merge-tree` reports ZERO text conflicts, this gate catches silent
        cross-branch structural or behavioral breaks!
        """
        lane = self.get_worktree(agent_id)
        if lane is None:
            return BranchMergeCheck(
                decision="block",
                source_branch="unknown",
                target_branch=target_branch,
                git_text_conflict_free=None,
                reason=f"Agent '{agent_id}' has no registered worktree lane.",
            )

        src_branch = lane["branch_name"]
        git_clean = (
            check_git_text_merge_clean(repo_root or lane["worktree_path"], target_branch, src_branch)
            if src_branch != "detached"
            else None
        )

        # Inspect agent's assumptions against live central contracts (updated by OTHER branches!)
        with self.open_middleware_for_agent(agent_id, enable_behavioral_probes=False) as mw:
            all_asmps = mw.ws.state.get_agent_assumptions(agent_id)
            latest_by_contract: dict[str, tuple[int, AssumptionStatus, str]] = {}
            for a in all_asmps:
                prev = latest_by_contract.get(a.contract_id)
                if prev is None or a.expected_version > prev[0]:
                    latest_by_contract[a.contract_id] = (a.expected_version, a.status, a.invalidation_reason)

            conflicts: list[dict[str, Any]] = []
            for cid, (ver, status, reason) in latest_by_contract.items():
                live = mw.ws.state.get_contract(cid)
                if live is not None and (live.version > ver or status == AssumptionStatus.INVALIDATED):
                    owner_lane = self.get_worktree(live.owner_agent)
                    if owner_lane is not None and owner_lane.get("status") == "abandoned":
                        continue  # Never let an abandoned throwaway branch block active branches!
                    conflicts.append(
                        {
                            "contract_id": cid,
                            "branch_assumed_version": ver,
                            "live_version": live.version,
                            "changed_by_agent": live.owner_agent,
                            "changed_on_branch": owner_lane["branch_name"] if owner_lane else "unknown",
                            "reason": reason or "Upstream contract bumped on another branch",
                            "live_behavioral_probes": live.spec.get("behavioral_probes", []),
                        }
                    )

        if conflicts:
            git_note = (
                " (Git saw 0 text conflicts, but SCAP caught cross-branch semantic drift!)"
                if git_clean is True
                else ""
            )
            return BranchMergeCheck(
                decision="block",
                source_branch=src_branch,
                target_branch=target_branch,
                git_text_conflict_free=git_clean,
                semantic_conflicts=conflicts,
                reason=(
                    f"MERGE BLOCKED for branch '{src_branch}' -> '{target_branch}': "
                    f"{len(conflicts)} cross-branch contract(s) changed since this branch synced{git_note}"
                ),
            )

        return BranchMergeCheck(
            decision="allow",
            source_branch=src_branch,
            target_branch=target_branch,
            git_text_conflict_free=git_clean,
            semantic_conflicts=[],
            reason=f"Branch '{src_branch}' matches all live cross-branch contracts.",
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scap-worktree", description="Cross-branch Git worktree coordinator")
    parser.add_argument("--db", required=True, help="Central shared SCAP SQLite WAL database")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_reg = sub.add_parser("register", help="Register an agent's Git worktree lane")
    p_reg.add_argument("--agent", required=True)
    p_reg.add_argument("--path", required=True)
    p_reg.add_argument("--branch", default=None)

    sub.add_parser("list", help="List all registered worktree lanes")

    p_gate = sub.add_parser("merge-gate", help="Check if an agent's branch is semantically safe to merge")
    p_gate.add_argument("--agent", required=True)
    p_gate.add_argument("--target", default="main")
    p_gate.add_argument("--repo", default=None)

    args = parser.parse_args(argv)
    with WorktreeCoordinator(args.db) as coord:
        if args.cmd == "register":
            rec = coord.register_worktree(args.agent, args.path, args.branch)
            print(json.dumps({"ok": True, "lane": rec}, indent=2))
            return 0
        if args.cmd == "list":
            print(json.dumps({"ok": True, "lanes": coord.list_worktrees()}, indent=2))
            return 0
        if args.cmd == "merge-gate":
            res = coord.check_merge_gate(args.agent, target_branch=args.target, repo_root=args.repo)
            print(json.dumps(res.to_dict(), indent=2))
            return 0 if res.decision == "allow" else 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
