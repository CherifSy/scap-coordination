"""Unit tests for the 4-pillar SCAP coordination runtime."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from coordination_lab.runtime import (
    Arbiter,
    ArbiterRuling,
    AssumptionStatus,
    CASConflictError,
    Contract,
    ContractDelta,
    DiffBus,
    LeaseConflictError,
    LeaseMode,
    SCAPProtocol,
    StateGraph,
    TrajectoryLogger,
    VerifiedFact,
)
from coordination_lab.runtime.models import RulingDecision


class TestStateGraphAndProtocol(unittest.TestCase):
    def setUp(self) -> None:
        self.state = StateGraph(":memory:")
        self.bus = DiffBus()
        self.arbiter = Arbiter()
        self.traj = TrajectoryLogger("ep_test")
        self.proto = SCAPProtocol(self.state, self.bus, self.arbiter, self.traj)

    def tearDown(self) -> None:
        self.state.close()
        self.bus.close()
        self.traj.close()

    def test_optimistic_cas_rejects_stale_version_write(self) -> None:
        self.state.create_contract("api.user", {"fields": ["id", "name"]}, owner_agent="agent_a")
        self.state.acquire_lease("api.user", "agent_a", LeaseMode.EXCLUSIVE)
        updated, _ = self.state.update_contract_cas(
            "api.user",
            expected_version=1,
            new_spec={"fields": ["id", "name", "email"]},
            updater_agent="agent_a",
            reason="Add email field",
        )
        self.assertEqual(updated.version, 2)

        with self.assertRaises(CASConflictError):
            self.state.update_contract_cas(
                "api.user",
                expected_version=1,
                new_spec={"fields": ["id", "stale"]},
                updater_agent="agent_a",
                reason="Stale overwrite",
            )

    def test_lease_exclusivity_shared_reads_and_expiry(self) -> None:
        self.state.create_contract("db.schema", {"v": 1}, owner_agent="lead")
        # Multiple READ leases allowed
        self.state.acquire_lease("db.schema", "reader_1", LeaseMode.READ, ttl_seconds=5.0)
        self.state.acquire_lease("db.schema", "reader_2", LeaseMode.READ, ttl_seconds=5.0)

        # EXCLUSIVE blocked by READ lease
        with self.assertRaises(LeaseConflictError):
            self.state.acquire_lease("db.schema", "writer_1", LeaseMode.EXCLUSIVE, ttl_seconds=5.0)

        self.state.release_lease("db.schema", "reader_1")
        self.state.release_lease("db.schema", "reader_2")

        # Short exclusive lease expires cleanly
        self.state.acquire_lease("db.schema", "writer_1", LeaseMode.EXCLUSIVE, ttl_seconds=0.05)
        with self.assertRaises(LeaseConflictError):
            self.state.acquire_lease("db.schema", "writer_2", LeaseMode.EXCLUSIVE, ttl_seconds=5.0)

        time.sleep(0.08)
        lease = self.state.acquire_lease("db.schema", "writer_2", LeaseMode.EXCLUSIVE, ttl_seconds=5.0)
        self.assertEqual(lease.holder_agent, "writer_2")

    def test_cascading_assumption_invalidation_and_agent_interrupt(self) -> None:
        self.state.create_contract("rpc.order", {"amount_type": "float"}, owner_agent="producer")
        # Consumer registers assumption pinned to v1
        res = self.proto.declare_assumption(
            agent_id="consumer",
            contract_id="rpc.order",
            expected_version=1,
            premise="amount_type is float",
        )
        self.assertTrue(res.ok)

        # Producer commits v2 with verified evidence
        fact_res = self.proto.publish_fact(
            agent_id="producer",
            subject="rpc.order",
            claim={"amount_type": "int_cents"},
            evidence_command="pytest test_rounding.py",
            evidence_output="FAILED float rounding drift; int_cents passes 100/100",
        )
        self.assertTrue(fact_res.ok)
        self.assertTrue(self.proto.claim_lease("producer", "rpc.order", LeaseMode.EXCLUSIVE).ok)

        commit = self.proto.commit_contract_delta(
            ContractDelta(
                contract_id="rpc.order",
                expected_version=1,
                proposed_spec={"amount_type": "int_cents"},
                author_agent="producer",
                rationale="Eliminate float rounding bug",
                evidence_fact_ids=(fact_res.data.fact_id,),
            )
        )
        self.assertTrue(commit.ok)
        self.assertEqual(commit.data.version, 2)

        # Consumer assumption is now deterministically invalidated and delivered on sync_agent
        assumptions = self.state.get_agent_assumptions("consumer", AssumptionStatus.INVALIDATED)
        self.assertEqual(len(assumptions), 1)
        events = self.proto.sync_agent("consumer")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].new_version, 2)
        self.assertIn("consumer", events[0].affected_agents)

        # Cursor advanced: second poll returns empty
        self.assertEqual(self.proto.sync_agent("consumer"), [])

        # Late registration pinned to stale v1 immediately fails
        stale_asmp = self.proto.declare_assumption("late_worker", "rpc.order", 1, "assumes float")
        self.assertFalse(stale_asmp.ok)

    def test_diff_bus_rejects_unverified_prose_and_deduplicates_dead_ends(self) -> None:
        bad = self.proto.publish_fact(
            agent_id="agent_x",
            subject="auth",
            claim={"token": "opaque"},
            evidence_command="",
            evidence_output="I think it's opaque",
        )
        self.assertFalse(bad.ok)

        d1 = self.proto.publish_dead_end("agent_a", "search", "cfg_alpha", "OOM at 512MB")
        d2 = self.proto.publish_dead_end("agent_b", "search", "cfg_alpha", "duplicate")
        self.assertEqual(d1.data.dead_end_id, d2.data.dead_end_id)
        self.assertTrue(self.bus.is_dead_end("search", "cfg_alpha"))

    def test_tier_a_arbiter_rejects_invalid_spec_and_tampered_evidence(self) -> None:
        def check_schema(spec: dict, _all: dict[str, Contract]) -> tuple[bool, str]:
            if "required_fields" not in spec or "id" not in spec["required_fields"]:
                return False, "Missing mandatory 'id' in required_fields"
            return True, "Schema invariant satisfied"

        self.arbiter.register_validator("schema_check", check_schema)
        self.state.create_contract(
            "schema.event",
            {"required_fields": ["id"]},
            owner_agent="a1",
            validator_name="schema_check",
        )
        self.proto.claim_lease("a1", "schema.event", LeaseMode.EXCLUSIVE)

        bad_commit = self.proto.commit_contract_delta(
            ContractDelta(
                contract_id="schema.event",
                expected_version=1,
                proposed_spec={"required_fields": ["timestamp"]},
                author_agent="a1",
                rationale="Drop id field",
            )
        )
        self.assertFalse(bad_commit.ok)
        self.assertEqual(bad_commit.ruling.decision, RulingDecision.REJECTED)
        # Live contract remains intact at v1
        self.assertEqual(self.state.get_contract("schema.event").version, 1)

        # Tampered hash check
        tampered = VerifiedFact(
            fact_id="fact_bad",
            agent_id="a1",
            subject="schema.event",
            claim={"ok": True},
            evidence_command="pytest",
            evidence_output="1 passed",
            evidence_hash="0000000000000000",
        )
        ruling = self.arbiter.evaluate_contract_delta(
            delta=ContractDelta("schema.event", 1, {"required_fields": ["id", "ts"]}, "a1", "valid"),
            live_contract=self.state.get_contract("schema.event"),
            all_contracts={"schema.event": self.state.get_contract("schema.event")},
            supporting_facts=[tampered],
        )
        self.assertEqual(ruling.decision, RulingDecision.REJECTED)

    def test_tier_b_isolated_arbiter_firewall_and_evidence_resolution(self) -> None:
        observed_packets: list[dict] = []

        def spy_arbiter(packet: dict) -> ArbiterRuling:
            observed_packets.append(packet)
            self.assertNotIn("chat_history", packet)
            self.assertNotIn("kv_cache", packet)
            self.assertEqual(packet["isolation_guarantee"], "no_worker_chat_or_shared_kv_included")
            return ArbiterRuling(
                tier="tier_b_isolated",
                decision=RulingDecision.APPROVED,
                reason="Challenger has verified evidence",
                winning_spec=packet["challenger_spec"],
            )

        arb = Arbiter(tier_b_fn=spy_arbiter)
        proto = SCAPProtocol(self.state, self.bus, arb, self.traj)
        self.state.create_contract("design.cache", {"ttl": 60}, owner_agent="target")

        f_challenger = proto.publish_fact(
            "challenger",
            "design.cache",
            {"ttl": 10},
            "bench_cache --ttl 10",
            "stale_read_rate=0.0%",
        ).data

        res = proto.escalate_conflict(
            contract_id="design.cache",
            challenger_agent="challenger",
            target_agent="target",
            challenger_spec={"ttl": 10},
            target_spec={"ttl": 60},
            challenger_fact_ids=[f_challenger.fact_id],
            target_fact_ids=[],
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.data, {"ttl": 10})
        self.assertEqual(len(observed_packets), 1)

    def test_trajectory_jsonl_and_dpo_pair_export(self) -> None:
        self.state.create_contract("cfg.net", {"port": 8080}, owner_agent="a1")
        # Negative event: missing lease
        r_fail = self.proto.commit_contract_delta(
            ContractDelta("cfg.net", 1, {"port": 9090}, "a1", "no lease", evidence_fact_ids=())
        )
        self.assertFalse(r_fail.ok)

        # Positive recovery: publish fact + claim lease + commit cleanly
        fact = self.proto.publish_fact("a1", "cfg.net", {"port": 9090}, "ss -ltn", "9090 free").data
        self.proto.claim_lease("a1", "cfg.net", LeaseMode.EXCLUSIVE)
        r_ok = self.proto.commit_contract_delta(
            ContractDelta("cfg.net", 1, {"port": 9090}, "a1", "verified port", evidence_fact_ids=(fact.fact_id,))
        )
        self.assertTrue(r_ok.ok)

        pairs = self.traj.export_dpo_pairs()
        self.assertGreaterEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["rejected"]["outcome"], "arbiter_rejected")
        self.assertEqual(pairs[0]["chosen"]["outcome"], "clean_commit")

        with tempfile.TemporaryDirectory() as tmp:
            out_path = self.traj.write_jsonl(Path(tmp) / "traj.jsonl")
            lines = out_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertGreaterEqual(len(lines), 3)
            parsed = json.loads(lines[0])
            self.assertEqual(parsed["episode_id"], "ep_test")


if __name__ == "__main__":
    unittest.main()
