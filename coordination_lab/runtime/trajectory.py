"""Layer 2 (Data Pipeline): Multi-process SQLite trajectory logger & DPO pair exporter."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .models import now_ts


class TrajectoryLogger:
    """Records coordination events across processes and synthesizes DPO preference pairs."""

    def __init__(self, episode_id: str, db_path: str | Path = ":memory:") -> None:
        self.episode_id = episode_id
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, timeout=10.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA busy_timeout=10000;")
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trajectory_events (
                    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    agent_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    reward_signal REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def record(
        self,
        agent_id: str,
        action: str,
        outcome: str,
        reward_signal: float,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        ts = now_ts()
        entry = {
            "episode_id": self.episode_id,
            "timestamp": ts,
            "agent_id": agent_id,
            "action": action,
            "outcome": outcome,
            "reward_signal": reward_signal,
            "payload": payload,
        }
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO trajectory_events (
                    episode_id, timestamp, agent_id, action, outcome, reward_signal, payload_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.episode_id,
                    ts,
                    agent_id,
                    action,
                    outcome,
                    reward_signal,
                    json.dumps(payload, sort_keys=True),
                ),
            )
        return entry

    def events(self, all_episodes: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if all_episodes:
                rows = self._conn.execute(
                    "SELECT * FROM trajectory_events ORDER BY seq_id ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM trajectory_events WHERE episode_id = ? ORDER BY seq_id ASC",
                    (self.episode_id,),
                ).fetchall()
        return [
            {
                "episode_id": r["episode_id"],
                "timestamp": r["timestamp"],
                "agent_id": r["agent_id"],
                "action": r["action"],
                "outcome": r["outcome"],
                "reward_signal": r["reward_signal"],
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]

    def write_jsonl(self, path: str | Path, append: bool = False, all_episodes: bool = False) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        ev_list = self.events(all_episodes=all_episodes)
        with out.open(mode, encoding="utf-8") as fh:
            for ev in ev_list:
                fh.write(json.dumps(ev, sort_keys=True) + "\n")
        return out

    def export_dpo_pairs(self, all_episodes: bool = False) -> list[dict[str, Any]]:
        """Synthesize Layer-2 DPO (prompt, chosen, rejected) preference pairs from conflict recoveries."""
        events = self.events(all_episodes=all_episodes)
        pairs: list[dict[str, Any]] = []
        negatives = [e for e in events if e["reward_signal"] < 0]
        positives = [e for e in events if e["reward_signal"] > 0]

        for neg in negatives:
            contract_id = neg["payload"].get("contract_id") or neg["payload"].get("subject") or "global"
            matching_pos = [
                p
                for p in positives
                if p["episode_id"] == neg["episode_id"]
                and p["timestamp"] >= neg["timestamp"]
                and (
                    (p["payload"].get("contract_id") or p["payload"].get("subject") or "global")
                    == contract_id
                )
            ]
            if not matching_pos:
                continue
            same_action = [p for p in matching_pos if p["action"] == neg["action"]]
            chosen = same_action[0] if same_action else matching_pos[0]
            pairs.append(
                {
                    "episode_id": neg["episode_id"],
                    "contract_id": contract_id,
                    "prompt": {
                        "agent_id": neg["agent_id"],
                        "context": f"Coordination boundary on '{contract_id}'",
                        "prior_failure_type": neg["outcome"],
                    },
                    "chosen": {
                        "action": chosen["action"],
                        "outcome": chosen["outcome"],
                        "payload": chosen["payload"],
                        "reward": chosen["reward_signal"],
                    },
                    "rejected": {
                        "action": neg["action"],
                        "outcome": neg["outcome"],
                        "payload": neg["payload"],
                        "reward": neg["reward_signal"],
                    },
                }
            )
        return pairs
