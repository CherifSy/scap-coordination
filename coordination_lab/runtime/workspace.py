"""Unified multi-process SCAP workspace binding StateGraph, DiffBus, Arbiter, and Trajectory."""

from __future__ import annotations

import hashlib
from pathlib import Path
import shlex
import subprocess
from typing import Any

from .arbiter import Arbiter, make_subprocess_validator
from .diff_bus import DiffBus
from .protocol import SCAPProtocol
from .state_graph import StateGraph
from .trajectory import TrajectoryLogger


def compute_file_sha256(path: str | Path) -> str:
    data = Path(path).read_bytes()
    return hashlib.sha256(data).hexdigest()[:16]


class SCAPWorkspace:
    """Single entry point for real multi-process agents sharing one `.scap/state.db` file."""

    def __init__(
        self,
        db_path: str | Path,
        workspace_root: str | Path | None = None,
        episode_id: str = "live_session",
    ) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.workspace_root = Path(workspace_root) if workspace_root else self.db_path.parent
        self.episode_id = episode_id

        self.state = StateGraph(self.db_path)
        self.diff_bus = DiffBus(self.db_path)
        self.arbiter = Arbiter()
        self.trajectory = TrajectoryLogger(episode_id=episode_id, db_path=self.db_path)
        self.protocol = SCAPProtocol(self.state, self.diff_bus, self.arbiter, self.trajectory)

    def close(self) -> None:
        self.state.close()
        self.diff_bus.close()
        self.trajectory.close()

    def __enter__(self) -> "SCAPWorkspace":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def register_command_validator(
        self,
        name: str,
        argv: list[str],
        cwd: str | Path | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.arbiter.register_validator(
            name,
            make_subprocess_validator(argv, cwd=cwd or self.workspace_root, timeout_seconds=timeout_seconds),
        )

    def run_and_publish_fact(
        self,
        agent_id: str,
        subject: str,
        claim: dict[str, Any],
        argv: list[str],
        cwd: str | Path | None = None,
        timeout_seconds: float = 30.0,
    ) -> dict[str, Any]:
        """Execute a real command (`shell=False`) and publish its genuine output as a VerifiedFact."""
        work_dir = Path(cwd) if cwd else self.workspace_root
        proc = subprocess.run(
            argv,
            cwd=str(work_dir),
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        output = f"exit_code={proc.returncode}\n{(proc.stdout or '').strip()}\n{(proc.stderr or '').strip()}".strip()
        cmd_str = " ".join(shlex.quote(a) for a in argv)
        res = self.protocol.publish_fact(
            agent_id=agent_id,
            subject=subject,
            claim={**claim, "exit_code": proc.returncode},
            evidence_command=cmd_str,
            evidence_output=output,
            verified_by_runtime=True,
        )
        return {
            "ok": res.ok,
            "exit_code": proc.returncode,
            "message": res.message,
            "fact": res.data.to_dict() if res.data else None,
        }

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "db_path": str(self.db_path),
            "episode_id": self.episode_id,
            "contracts": [c.to_dict() for c in self.state.list_contracts()],
            "active_leases": [l.to_dict() for l in self.state.list_active_leases()],
            "verified_facts": [f.to_dict() for f in self.diff_bus.get_facts()],
            "dead_ends": [d.to_dict() for d in self.diff_bus.list_dead_ends()],
            "invalidation_events": [e.to_dict() for e in self.state.list_all_events()],
            "dpo_pairs_count": len(self.trajectory.export_dpo_pairs(all_episodes=True)),
        }
