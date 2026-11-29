"""Layer 3 (Phase 1): SQLite-backed Typed State Diff Bus with BEGIN IMMEDIATE & runtime-verified tagging."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import uuid
from typing import Any, Iterator

from .models import DeadEnd, VerifiedFact, compute_evidence_hash, now_ts


class UnverifiedFactError(ValueError):
    """Raised when an agent attempts to publish a claim without verifiable evidence."""


class DiffBus:
    """Persistent structured memory bus replacing lossy prose chat between workers."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=15.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    @contextmanager
    def _write_tx(self) -> Iterator[None]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                yield
                self._conn.execute("COMMIT;")
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA busy_timeout=15000;")
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("BEGIN IMMEDIATE;")
            try:
                self._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS verified_facts (
                        fact_id TEXT PRIMARY KEY,
                        agent_id TEXT NOT NULL,
                        subject TEXT NOT NULL,
                        claim_json TEXT NOT NULL,
                        evidence_command TEXT NOT NULL,
                        evidence_output TEXT NOT NULL,
                        evidence_hash TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        verified_by_runtime INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                # Backwards-compatible migration for existing DBs
                cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(verified_facts)").fetchall()}
                if "verified_by_runtime" not in cols:
                    self._conn.execute(
                        "ALTER TABLE verified_facts ADD COLUMN verified_by_runtime INTEGER NOT NULL DEFAULT 0;"
                    )
                self._conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS dead_ends (
                        scope TEXT NOT NULL,
                        hypothesis_key TEXT NOT NULL,
                        dead_end_id TEXT NOT NULL,
                        agent_id TEXT NOT NULL,
                        falsifying_evidence TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        PRIMARY KEY (scope, hypothesis_key)
                    );
                    """
                )
                self._conn.execute("COMMIT;")
            except Exception:
                self._conn.execute("ROLLBACK;")
                raise

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def publish_fact(
        self,
        agent_id: str,
        subject: str,
        claim: dict[str, Any],
        evidence_command: str,
        evidence_output: str,
        verified_by_runtime: bool = False,
    ) -> VerifiedFact:
        if not evidence_command.strip() or not evidence_output.strip():
            raise UnverifiedFactError(
                "DiffBus rejects unverified prose: evidence_command and evidence_output are mandatory."
            )
        fact_id = f"fact_{uuid.uuid4().hex[:10]}"
        fact = VerifiedFact.create(
            fact_id=fact_id,
            agent_id=agent_id,
            subject=subject,
            claim=dict(claim),
            evidence_command=evidence_command,
            evidence_output=evidence_output,
            verified_by_runtime=verified_by_runtime,
        )
        with self._write_tx():
            self._conn.execute(
                """
                INSERT INTO verified_facts (
                    fact_id, agent_id, subject, claim_json,
                    evidence_command, evidence_output, evidence_hash, created_at, verified_by_runtime
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fact.fact_id,
                    fact.agent_id,
                    fact.subject,
                    json.dumps(fact.claim, sort_keys=True),
                    fact.evidence_command,
                    fact.evidence_output,
                    fact.evidence_hash,
                    fact.created_at,
                    1 if fact.verified_by_runtime else 0,
                ),
            )
        return fact

    def verify_fact_integrity(self, fact: VerifiedFact) -> bool:
        expected = compute_evidence_hash(fact.evidence_command, fact.evidence_output)
        return fact.evidence_hash == expected

    def _row_to_fact(self, r: sqlite3.Row) -> VerifiedFact:
        return VerifiedFact(
            fact_id=r["fact_id"],
            agent_id=r["agent_id"],
            subject=r["subject"],
            claim=json.loads(r["claim_json"]),
            evidence_command=r["evidence_command"],
            evidence_output=r["evidence_output"],
            evidence_hash=r["evidence_hash"],
            created_at=r["created_at"],
            verified_by_runtime=bool(r["verified_by_runtime"]),
        )

    def get_fact(self, fact_id: str) -> VerifiedFact | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM verified_facts WHERE fact_id = ?", (fact_id,)
            ).fetchone()
        return self._row_to_fact(row) if row is not None else None

    def get_facts(self, subject: str | None = None) -> list[VerifiedFact]:
        with self._lock:
            if subject is None:
                rows = self._conn.execute(
                    "SELECT * FROM verified_facts ORDER BY created_at ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM verified_facts WHERE subject = ? ORDER BY created_at ASC",
                    (subject,),
                ).fetchall()
        return [self._row_to_fact(r) for r in rows]

    def publish_dead_end(
        self,
        agent_id: str,
        scope: str,
        hypothesis_key: str,
        falsifying_evidence: str,
    ) -> DeadEnd:
        if not falsifying_evidence.strip():
            raise ValueError("DeadEnd requires non-empty falsifying_evidence.")
        ts = now_ts()
        dead_end_id = f"dead_{uuid.uuid4().hex[:10]}"
        with self._write_tx():
            self._conn.execute(
                """
                INSERT OR IGNORE INTO dead_ends (
                    scope, hypothesis_key, dead_end_id, agent_id, falsifying_evidence, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (scope, hypothesis_key, dead_end_id, agent_id, falsifying_evidence, ts),
            )
            row = self._conn.execute(
                "SELECT * FROM dead_ends WHERE scope = ? AND hypothesis_key = ?",
                (scope, hypothesis_key),
            ).fetchone()
        return DeadEnd(
            dead_end_id=row["dead_end_id"],
            agent_id=row["agent_id"],
            scope=row["scope"],
            hypothesis_key=row["hypothesis_key"],
            falsifying_evidence=row["falsifying_evidence"],
            created_at=row["created_at"],
        )

    def is_dead_end(self, scope: str, hypothesis_key: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM dead_ends WHERE scope = ? AND hypothesis_key = ?",
                (scope, hypothesis_key),
            ).fetchone()
        return row is not None

    def list_dead_ends(self, scope: str | None = None) -> list[DeadEnd]:
        with self._lock:
            if scope is None:
                rows = self._conn.execute(
                    "SELECT * FROM dead_ends ORDER BY created_at ASC"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM dead_ends WHERE scope = ? ORDER BY created_at ASC",
                    (scope,),
                ).fetchall()
        return [
            DeadEnd(
                dead_end_id=r["dead_end_id"],
                agent_id=r["agent_id"],
                scope=r["scope"],
                hypothesis_key=r["hypothesis_key"],
                falsifying_evidence=r["falsifying_evidence"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def build_handoff_snapshot(self, subject: str | None = None, scope: str | None = None) -> dict[str, Any]:
        return {
            "verified_facts": [f.to_dict() for f in self.get_facts(subject=subject)],
            "dead_ends": [d.to_dict() for d in self.list_dead_ends(scope=scope)],
        }
