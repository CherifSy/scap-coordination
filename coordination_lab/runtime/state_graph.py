"""Layer 1: SQLite-backed Shared Live State Graph with CAS, Leases, and Invalidation Bus."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Any

from .models import (
    Assumption,
    AssumptionStatus,
    Contract,
    InvalidationEvent,
    Lease,
    LeaseMode,
    now_ts,
)


class CASConflictError(RuntimeError):
    """Raised when a contract mutation fails Compare-And-Swap version verification."""


class LeaseConflictError(RuntimeError):
    """Raised when an agent cannot acquire or hold the required lease."""


class StateGraph:
    """Versioned shared truth store for multi-agent coordination.

    Guarantees:
    - Atomic Compare-And-Swap (CAS) on all Contract updates (stale writes fail closed).
    - Exclusive/read leases with automatic expiry cleanup.
    - Deterministic invalidation of subscribed Assumptions whenever a Contract bumps
      or an explicit falsification is recorded.
    - Per-agent unread invalidation inbox so agents interrupt stale work immediately.
    """

    def __init__(self, db_path: str | Path = ":memory:") -> None:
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
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS contracts (
                    contract_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    spec_json TEXT NOT NULL,
                    owner_agent TEXT NOT NULL,
                    validator_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS assumptions (
                    assumption_id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    contract_id TEXT NOT NULL,
                    expected_version INTEGER NOT NULL,
                    premise TEXT NOT NULL,
                    status TEXT NOT NULL,
                    invalidation_reason TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    FOREIGN KEY (contract_id) REFERENCES contracts(contract_id)
                );

                CREATE TABLE IF NOT EXISTS leases (
                    resource_key TEXT NOT NULL,
                    holder_agent TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    base_version INTEGER NOT NULL,
                    acquired_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (resource_key, holder_agent)
                );

                CREATE TABLE IF NOT EXISTS invalidation_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trigger_agent TEXT NOT NULL,
                    contract_id TEXT NOT NULL,
                    old_version INTEGER NOT NULL,
                    new_version INTEGER NOT NULL,
                    affected_agents_json TEXT NOT NULL,
                    affected_assumptions_json TEXT NOT NULL,
                    delta_json TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_event_cursors (
                    agent_id TEXT PRIMARY KEY,
                    last_seen_event_id INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------
    # Contracts (optimistic CAS)
    # ------------------------------------------------------------------
    def create_contract(
        self,
        contract_id: str,
        spec: dict[str, Any],
        owner_agent: str,
        validator_name: str = "",
    ) -> Contract:
        ts = now_ts()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO contracts (contract_id, version, spec_json, owner_agent, validator_name, status, updated_at)
                VALUES (?, 1, ?, ?, ?, 'active', ?)
                """,
                (contract_id, json.dumps(spec, sort_keys=True), owner_agent, validator_name, ts),
            )
        return Contract(
            contract_id=contract_id,
            version=1,
            spec=dict(spec),
            owner_agent=owner_agent,
            validator_name=validator_name,
            status="active",
            updated_at=ts,
        )

    def get_contract(self, contract_id: str) -> Contract | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM contracts WHERE contract_id = ?", (contract_id,)
            ).fetchone()
        if row is None:
            return None
        return Contract(
            contract_id=row["contract_id"],
            version=row["version"],
            spec=json.loads(row["spec_json"]),
            owner_agent=row["owner_agent"],
            validator_name=row["validator_name"],
            status=row["status"],
            updated_at=row["updated_at"],
        )

    def list_contracts(self) -> list[Contract]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM contracts ORDER BY contract_id").fetchall()
        return [
            Contract(
                contract_id=r["contract_id"],
                version=r["version"],
                spec=json.loads(r["spec_json"]),
                owner_agent=r["owner_agent"],
                validator_name=r["validator_name"],
                status=r["status"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]

    def update_contract_cas(
        self,
        contract_id: str,
        expected_version: int,
        new_spec: dict[str, Any],
        updater_agent: str,
        reason: str,
        require_exclusive_lease: bool = True,
    ) -> tuple[Contract, InvalidationEvent | None]:
        """Atomically update a Contract via CAS and invalidate all stale Assumptions."""
        ts = now_ts()
        with self._lock, self._conn:
            self._purge_expired_leases_unlocked(ts)
            if require_exclusive_lease:
                lease_row = self._conn.execute(
                    """
                    SELECT * FROM leases
                    WHERE resource_key = ? AND holder_agent = ? AND mode = 'exclusive' AND expires_at > ?
                    """,
                    (contract_id, updater_agent, ts),
                ).fetchone()
                if lease_row is None:
                    raise LeaseConflictError(
                        f"Agent '{updater_agent}' lacks an active exclusive lease on '{contract_id}'."
                    )

            cur_row = self._conn.execute(
                "SELECT * FROM contracts WHERE contract_id = ?", (contract_id,)
            ).fetchone()
            if cur_row is None:
                raise KeyError(f"Unknown contract '{contract_id}'.")

            current_version = int(cur_row["version"])
            if current_version != expected_version:
                raise CASConflictError(
                    f"CAS conflict on '{contract_id}': expected v{expected_version}, found v{current_version}."
                )

            old_spec = json.loads(cur_row["spec_json"])
            new_version = current_version + 1
            self._conn.execute(
                """
                UPDATE contracts
                SET version = ?, spec_json = ?, owner_agent = ?, updated_at = ?
                WHERE contract_id = ? AND version = ?
                """,
                (new_version, json.dumps(new_spec, sort_keys=True), updater_agent, ts, contract_id, expected_version),
            )

            # Deterministically invalidate every active assumption pinned to older versions
            stale_rows = self._conn.execute(
                """
                SELECT assumption_id, agent_id FROM assumptions
                WHERE contract_id = ? AND status = 'active' AND expected_version < ?
                """,
                (contract_id, new_version),
            ).fetchall()

            affected_assumptions = tuple(r["assumption_id"] for r in stale_rows)
            affected_agents = tuple(sorted({r["agent_id"] for r in stale_rows if r["agent_id"] != updater_agent}))

            if affected_assumptions:
                placeholders = ",".join("?" for _ in affected_assumptions)
                self._conn.execute(
                    f"""
                    UPDATE assumptions
                    SET status = ?, invalidation_reason = ?
                    WHERE assumption_id IN ({placeholders})
                    """,
                    (AssumptionStatus.INVALIDATED.value, reason, *affected_assumptions),
                )

            delta_payload = {"old_spec": old_spec, "new_spec": new_spec}
            cursor = self._conn.execute(
                """
                INSERT INTO invalidation_events (
                    trigger_agent, contract_id, old_version, new_version,
                    affected_agents_json, affected_assumptions_json, delta_json, reason, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    updater_agent,
                    contract_id,
                    current_version,
                    new_version,
                    json.dumps(list(affected_agents)),
                    json.dumps(list(affected_assumptions)),
                    json.dumps(delta_payload, sort_keys=True),
                    reason,
                    ts,
                ),
            )
            event_id = int(cursor.lastrowid)

            updated_contract = Contract(
                contract_id=contract_id,
                version=new_version,
                spec=dict(new_spec),
                owner_agent=updater_agent,
                validator_name=cur_row["validator_name"],
                status=cur_row["status"],
                updated_at=ts,
            )
            event = InvalidationEvent(
                event_id=event_id,
                trigger_agent=updater_agent,
                contract_id=contract_id,
                old_version=current_version,
                new_version=new_version,
                affected_agents=affected_agents,
                affected_assumptions=affected_assumptions,
                delta_payload=delta_payload,
                reason=reason,
                created_at=ts,
            )
            return updated_contract, event

    # ------------------------------------------------------------------
    # Assumptions & Subscriptions
    # ------------------------------------------------------------------
    def register_assumption(
        self,
        agent_id: str,
        contract_id: str,
        expected_version: int,
        premise: str,
    ) -> Assumption:
        """Subscribe an agent to a contract version; flags immediately if already stale."""
        ts = now_ts()
        assumption_id = f"asmp_{uuid.uuid4().hex[:10]}"
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT version FROM contracts WHERE contract_id = ?", (contract_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Unknown contract '{contract_id}'.")
            current_version = int(row["version"])
            if current_version != expected_version:
                status = AssumptionStatus.INVALIDATED
                reason = f"Already stale at registration: expected v{expected_version}, live is v{current_version}."
            else:
                status = AssumptionStatus.ACTIVE
                reason = ""

            self._conn.execute(
                """
                INSERT INTO assumptions (
                    assumption_id, agent_id, contract_id, expected_version,
                    premise, status, invalidation_reason, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (assumption_id, agent_id, contract_id, expected_version, premise, status.value, reason, ts),
            )
        return Assumption(
            assumption_id=assumption_id,
            agent_id=agent_id,
            contract_id=contract_id,
            expected_version=expected_version,
            premise=premise,
            status=status,
            invalidation_reason=reason,
            created_at=ts,
        )

    def get_agent_assumptions(
        self, agent_id: str, status: AssumptionStatus | None = None
    ) -> list[Assumption]:
        with self._lock:
            if status is None:
                rows = self._conn.execute(
                    "SELECT * FROM assumptions WHERE agent_id = ? ORDER BY created_at",
                    (agent_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM assumptions WHERE agent_id = ? AND status = ? ORDER BY created_at",
                    (agent_id, status.value),
                ).fetchall()
        return [
            Assumption(
                assumption_id=r["assumption_id"],
                agent_id=r["agent_id"],
                contract_id=r["contract_id"],
                expected_version=int(r["expected_version"]),
                premise=r["premise"],
                status=AssumptionStatus(r["status"]),
                invalidation_reason=r["invalidation_reason"],
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Leases (Exclusive & Shared Read)
    # ------------------------------------------------------------------
    def _purge_expired_leases_unlocked(self, at_ts: float) -> None:
        self._conn.execute("DELETE FROM leases WHERE expires_at <= ?", (at_ts,))

    def acquire_lease(
        self,
        resource_key: str,
        agent_id: str,
        mode: LeaseMode = LeaseMode.EXCLUSIVE,
        ttl_seconds: float = 30.0,
    ) -> Lease:
        ts = now_ts()
        expires_at = ts + ttl_seconds
        with self._lock, self._conn:
            self._purge_expired_leases_unlocked(ts)
            existing = self._conn.execute(
                "SELECT * FROM leases WHERE resource_key = ?", (resource_key,)
            ).fetchall()

            for row in existing:
                holder = row["holder_agent"]
                existing_mode = LeaseMode(row["mode"])
                if holder == agent_id:
                    continue
                if mode == LeaseMode.EXCLUSIVE or existing_mode == LeaseMode.EXCLUSIVE:
                    raise LeaseConflictError(
                        f"Resource '{resource_key}' is leased ({existing_mode.value}) by '{holder}'."
                    )

            contract_row = self._conn.execute(
                "SELECT version FROM contracts WHERE contract_id = ?", (resource_key,)
            ).fetchone()
            base_version = int(contract_row["version"]) if contract_row else 0

            self._conn.execute(
                """
                INSERT INTO leases (resource_key, holder_agent, mode, base_version, acquired_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(resource_key, holder_agent) DO UPDATE SET
                    mode = excluded.mode,
                    base_version = excluded.base_version,
                    acquired_at = excluded.acquired_at,
                    expires_at = excluded.expires_at
                """,
                (resource_key, agent_id, mode.value, base_version, ts, expires_at),
            )
        return Lease(
            resource_key=resource_key,
            holder_agent=agent_id,
            mode=mode,
            base_version=base_version,
            acquired_at=ts,
            expires_at=expires_at,
        )

    def release_lease(self, resource_key: str, agent_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM leases WHERE resource_key = ? AND holder_agent = ?",
                (resource_key, agent_id),
            )

    def list_active_leases(self) -> list[Lease]:
        ts = now_ts()
        with self._lock, self._conn:
            self._purge_expired_leases_unlocked(ts)
            rows = self._conn.execute(
                "SELECT * FROM leases ORDER BY resource_key, holder_agent"
            ).fetchall()
        return [
            Lease(
                resource_key=r["resource_key"],
                holder_agent=r["holder_agent"],
                mode=LeaseMode(r["mode"]),
                base_version=int(r["base_version"]),
                acquired_at=r["acquired_at"],
                expires_at=r["expires_at"],
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Deterministic Invalidation Bus (Per-Agent Poll / Interrupt)
    # ------------------------------------------------------------------
    def poll_invalidations(self, agent_id: str, advance_cursor: bool = True) -> list[InvalidationEvent]:
        """Return unseen invalidation events affecting this agent."""
        with self._lock, self._conn:
            cur_row = self._conn.execute(
                "SELECT last_seen_event_id FROM agent_event_cursors WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
            last_seen = int(cur_row["last_seen_event_id"]) if cur_row else 0

            rows = self._conn.execute(
                "SELECT * FROM invalidation_events WHERE event_id > ? ORDER BY event_id ASC",
                (last_seen,),
            ).fetchall()

            events: list[InvalidationEvent] = []
            max_id = last_seen
            for r in rows:
                eid = int(r["event_id"])
                if eid > max_id:
                    max_id = eid
                affected_agents = tuple(json.loads(r["affected_agents_json"]))
                if agent_id in affected_agents:
                    events.append(
                        InvalidationEvent(
                            event_id=eid,
                            trigger_agent=r["trigger_agent"],
                            contract_id=r["contract_id"],
                            old_version=int(r["old_version"]),
                            new_version=int(r["new_version"]),
                            affected_agents=affected_agents,
                            affected_assumptions=tuple(json.loads(r["affected_assumptions_json"])),
                            delta_payload=json.loads(r["delta_json"]),
                            reason=r["reason"],
                            created_at=r["created_at"],
                        )
                    )

            if advance_cursor and max_id > last_seen:
                self._conn.execute(
                    """
                    INSERT INTO agent_event_cursors (agent_id, last_seen_event_id)
                    VALUES (?, ?)
                    ON CONFLICT(agent_id) DO UPDATE SET last_seen_event_id = excluded.last_seen_event_id
                    """,
                    (agent_id, max_id),
                )
            return events

    def list_all_events(self) -> list[InvalidationEvent]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM invalidation_events ORDER BY event_id ASC"
            ).fetchall()
        return [
            InvalidationEvent(
                event_id=int(r["event_id"]),
                trigger_agent=r["trigger_agent"],
                contract_id=r["contract_id"],
                old_version=int(r["old_version"]),
                new_version=int(r["new_version"]),
                affected_agents=tuple(json.loads(r["affected_agents_json"])),
                affected_assumptions=tuple(json.loads(r["affected_assumptions_json"])),
                delta_payload=json.loads(r["delta_json"]),
                reason=r["reason"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
