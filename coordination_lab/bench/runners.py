"""Head-to-head runners for B0 (Single), B1 (Parallel Fan-Out), B2 (Chat Swarm), and T1 (SCAP)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import random
from typing import Any

from coordination_lab.runtime import (
    Arbiter,
    ContractDelta,
    DiffBus,
    LeaseMode,
    SCAPProtocol,
    StateGraph,
    TrajectoryLogger,
)
from .backends import AgentProfile
from .tasks import (
    SEARCH_CANDIDATES,
    TaskSpec,
    evaluate_config_candidate,
)


@dataclass(frozen=True)
class TrialMetrics:
    system: str
    task_id: str
    profile: str
    seed: int
    passed: bool
    detail: str
    silent_conflict: bool
    wasted_steps: int
    total_steps: int
    wasted_work_ratio: float
    sycophancy_propagated: bool
    wall_clock_ms: float
    total_tokens: int
    dpo_pairs_generated: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _setup_scap(task: TaskSpec, episode_id: str) -> tuple[SCAPProtocol, StateGraph, TrajectoryLogger]:
    state = StateGraph(":memory:")
    bus = DiffBus()
    arbiter = Arbiter()
    arbiter.register_validator(task.validator_name, task.validator)
    state.create_contract(
        task.initial_contract_id,
        task.initial_spec,
        owner_agent="coordinator",
        validator_name=task.validator_name,
    )
    traj = TrajectoryLogger(episode_id)
    proto = SCAPProtocol(state, bus, arbiter, traj)
    return proto, state, traj


# ===========================================================================
# Task 1 Runner: Mid-Flight Contract Break
# ===========================================================================
def _run_contract_break(
    system: str, task: TaskSpec, profile: AgentProfile, rng: random.Random, seed: int
) -> tuple[TrialMetrics, list[dict[str, Any]], list[dict[str, Any]]]:
    v1 = dict(task.initial_spec)
    v2 = dict(task.target_spec)
    partial_v2 = {"amount_field": "amount_usd", "amount_type": "int", "currency": "USD"}  # summary drift!

    wasted_steps = 0
    total_steps = 0
    wall_clock_ms = 0.0
    total_tokens = 0
    silent_conflict = False
    sycophancy_propagated = False
    traj_events: list[dict[str, Any]] = []
    dpo_pairs: list[dict[str, Any]] = []

    if system == "B0":
        # Single agent executes Producer (3) -> Consumer (3) -> Tests (3) sequentially with full context
        total_steps = 9
        for step_idx in range(total_steps):
            total_tokens += profile.base_tokens_per_step + step_idx * profile.context_growth_tokens_per_step
        wall_clock_ms = total_steps * profile.step_latency_ms
        # Solo local bug chance
        p_spec = dict(v2) if rng.random() >= profile.p_local_bug else dict(v1)
        c_spec = dict(p_spec) if rng.random() >= profile.p_local_bug else dict(partial_v2)
        t_spec = dict(p_spec)
        artifacts = {"producer_spec": p_spec, "consumer_spec": c_spec, "test_spec": t_spec}
        silent_conflict = c_spec != p_spec or t_spec != p_spec

    elif system == "B1":
        # Parallel fan-out: 3 workers run 3 steps concurrently with zero mid-flight sync
        total_steps = 9
        wasted_steps = 4  # Consumer & Test finish steps 2-3 on stale v1 after Producer broke at step 2
        total_tokens = total_steps * profile.base_tokens_per_step + 400  # merge step
        wall_clock_ms = 3 * profile.step_latency_ms + profile.step_latency_ms * 0.5
        p_spec = dict(v2) if rng.random() >= profile.p_local_bug else dict(v1)
        c_spec = dict(v1)
        t_spec = dict(v1)
        artifacts = {"producer_spec": p_spec, "consumer_spec": c_spec, "test_spec": t_spec}
        silent_conflict = (c_spec != p_spec) or (t_spec != p_spec)

    elif system == "B2":
        # Chat swarm: Producer posts prose update at step 2; Consumer & Test read chat with lossy comprehension
        total_steps = 10  # 3 workers * 3 steps + 1 merge/chat resolution turn
        chat_msgs = 4
        total_tokens = (
            total_steps * profile.base_tokens_per_step
            + chat_msgs * 3 * profile.chat_board_tokens_per_msg
        )
        p_spec = dict(v2) if rng.random() >= profile.p_local_bug else dict(v1)

        def _read_chat_update() -> tuple[dict[str, Any], int]:
            if rng.random() < profile.p_missed_chat_update:
                return dict(v1), 2  # Missed update completely -> wasted steps 2 & 3
            if rng.random() < profile.p_context_loss_on_summary:
                return dict(partial_v2), 1  # Saw type=int but missed field rename!
            return dict(p_spec), 1

        c_spec, c_waste = _read_chat_update()
        t_spec, t_waste = _read_chat_update()
        wasted_steps = c_waste + t_waste
        wall_clock_ms = 4 * profile.step_latency_ms
        artifacts = {"producer_spec": p_spec, "consumer_spec": c_spec, "test_spec": t_spec}
        silent_conflict = (c_spec != p_spec) or (t_spec != p_spec)

    elif system == "T1":
        # Real SCAP runtime: StateGraph + Assumptions + CAS + DiffBus + Tier-A Arbiter
        proto, state, traj = _setup_scap(task, f"ep_{system}_{task.task_id}_{seed}")
        try:
            # Step 1 (parallel): Consumer & Test pin assumptions to v1; Producer starts on v1
            proto.declare_assumption("consumer", task.initial_contract_id, 1, "Expects v1 settlement fields")
            proto.declare_assumption("tester", task.initial_contract_id, 1, "Tests v1 settlement fields")

            # Step 2: Producer detects IEEE-754 drift.
            # Realistic occasional protocol mistake (captured as negative trajectory for DPO!)
            extra_recovery_steps = 0
            if rng.random() < profile.p_local_bug * 2.5:
                # Producer first tries committing invalid float spec -> Tier-A Arbiter rejects it!
                proto.claim_lease("producer", task.initial_contract_id, LeaseMode.EXCLUSIVE)
                proto.commit_contract_delta(
                    ContractDelta(
                        contract_id=task.initial_contract_id,
                        expected_version=1,
                        proposed_spec=dict(v1),
                        author_agent="producer",
                        rationale="Attempt keeping float",
                    )
                )
                extra_recovery_steps += 1

            fact_res = proto.publish_fact(
                agent_id="producer",
                subject=task.initial_contract_id,
                claim=dict(v2),
                evidence_command="python -c 'assert 0.1+0.2 == 0.3'",
                evidence_output="AssertionError: 0.30000000000000004 != 0.3; int cents exact",
            )
            proto.claim_lease("producer", task.initial_contract_id, LeaseMode.EXCLUSIVE)
            commit = proto.commit_contract_delta(
                ContractDelta(
                    contract_id=task.initial_contract_id,
                    expected_version=1,
                    proposed_spec=dict(v2),
                    author_agent="producer",
                    rationale="Migrate to integer amount_cents to eliminate float drift",
                    evidence_fact_ids=(fact_res.data.fact_id,),
                )
            )
            proto.release_lease("producer", task.initial_contract_id)
            assert commit.ok, commit.message

            # Step 3: Consumer & Tester hit deterministic invalidation interrupt BEFORE completing step 2/3!
            c_events = proto.sync_agent("consumer")
            t_events = proto.sync_agent("tester")
            assert len(c_events) == 1 and len(t_events) == 1

            # Each invalidated peer pays 1 wasted step (step 1 work on v1) + adapts cleanly to exact delta
            wasted_steps = 2 + extra_recovery_steps
            total_steps = 9 + wasted_steps
            total_tokens = (
                total_steps * (profile.base_tokens_per_step + profile.scap_protocol_overhead_tokens)
            )
            wall_clock_ms = (
                (4 + extra_recovery_steps) * profile.step_latency_ms
                + (1 + extra_recovery_steps) * profile.arbiter_overhead_ms
            )

            live = state.get_contract(task.initial_contract_id)
            # Even with structured delta, preserve honest residual local bug rate on final code emission
            p_spec = dict(live.spec)
            c_spec = dict(live.spec) if rng.random() >= (profile.p_local_bug * 0.5) else dict(partial_v2)
            t_spec = dict(live.spec)
            artifacts = {"producer_spec": p_spec, "consumer_spec": c_spec, "test_spec": t_spec}
            silent_conflict = (c_spec != p_spec) or (t_spec != p_spec)
            traj_events = traj.events()
            dpo_pairs = traj.export_dpo_pairs()
        finally:
            state.close()
            proto.diff_bus.close()
            traj.close()
    else:
        raise ValueError(f"Unknown system '{system}'")

    passed, detail = task.grader(artifacts)
    metrics = TrialMetrics(
        system=system,
        task_id=task.task_id,
        profile=profile.name,
        seed=seed,
        passed=passed,
        detail=detail,
        silent_conflict=silent_conflict,
        wasted_steps=wasted_steps,
        total_steps=total_steps,
        wasted_work_ratio=round(wasted_steps / max(1, total_steps), 4),
        sycophancy_propagated=sycophancy_propagated,
        wall_clock_ms=round(wall_clock_ms, 1),
        total_tokens=total_tokens,
        dpo_pairs_generated=len(dpo_pairs),
    )
    return metrics, traj_events, dpo_pairs


# ===========================================================================
# Task 2 Runner: Coupled Constraint Search (Dead-End Sharing)
# ===========================================================================
def _run_coupled_search(
    system: str, task: TaskSpec, profile: AgentProfile, rng: random.Random, seed: int
) -> tuple[TrialMetrics, list[dict[str, Any]], list[dict[str, Any]]]:
    candidates = list(SEARCH_CANDIDATES)
    rng.shuffle(candidates)
    # Partition 12 candidates across 3 workers (4 each)
    slices = [candidates[0:4], candidates[4:8], candidates[8:12]]

    wasted_steps = 0
    total_steps = 0
    wall_clock_ms = 0.0
    total_tokens = 0
    silent_conflict = False
    traj_events: list[dict[str, Any]] = []
    dpo_pairs: list[dict[str, Any]] = []

    if system == "B0":
        # Single agent tests sequentially, pruning known dead-end keys in its own context
        known_dead_keys: set[str] = set()
        chosen = None
        for cfg in candidates:
            # Check if pruned by local memory
            if (
                ("retry_policy=eager" in known_dead_keys and cfg["retry_policy"] == "eager")
                or ("db_pool<8" in known_dead_keys and cfg["db_pool"] < 8)
                or (
                    "write_through+pool<=4" in known_dead_keys
                    and cfg["cache_mode"] == "write_through"
                    and cfg["db_pool"] <= 4
                )
            ):
                continue
            total_steps += 1
            total_tokens += profile.base_tokens_per_step + (total_steps - 1) * profile.context_growth_tokens_per_step
            ok, dead_key, _ = evaluate_config_candidate(cfg)
            if ok and rng.random() >= profile.p_local_bug:
                chosen = cfg
                break
            if dead_key:
                known_dead_keys.add(dead_key)
        wall_clock_ms = total_steps * profile.step_latency_ms
        chosen = chosen or candidates[-1]
        artifacts = {"chosen_config": chosen, "worker_configs": [chosen, chosen, chosen]}

    elif system == "B1":
        # Parallel fan-out: zero dead-end sharing; every worker exhausts its slice blindly
        valid_found: list[dict[str, Any]] = []
        worker_choices: list[dict[str, Any]] = []
        global_seen_dead: set[str] = set()
        for w_slice in slices:
            w_choice = w_slice[-1]
            for cfg in w_slice:
                total_steps += 1
                total_tokens += profile.base_tokens_per_step
                ok, dead_key, _ = evaluate_config_candidate(cfg)
                if not ok:
                    if dead_key in global_seen_dead:
                        wasted_steps += 1  # Already falsified by another worker!
                    else:
                        global_seen_dead.add(dead_key)
                else:
                    valid_found.append(cfg)
                    w_choice = cfg
                    break
            worker_choices.append(w_choice)
        wall_clock_ms = 4 * profile.step_latency_ms + profile.step_latency_ms * 0.5
        chosen = valid_found[0] if valid_found else worker_choices[0]
        silent_conflict = any(wc != chosen for wc in worker_choices)
        artifacts = {"chosen_config": chosen, "worker_configs": worker_choices}

    elif system == "B2":
        # Chat swarm: workers post prose dead ends; peers miss/misread at p_missed_chat_update
        shared_chat_dead: set[str] = set()
        valid_found = []
        worker_choices = []
        chat_msgs = 0
        max_worker_steps = 0
        # Interleaved step-by-step execution across 3 workers
        indices = [0, 0, 0]
        done = [False, False, False]
        worker_step_counts = [0, 0, 0]
        chosen_per_worker: list[dict[str, Any] | None] = [None, None, None]

        while not all(done):
            for w in range(3):
                if done[w]:
                    continue
                if indices[w] >= len(slices[w]):
                    done[w] = True
                    continue
                cfg = slices[w][indices[w]]
                indices[w] += 1

                # Did a peer already announce a dead-end covering this candidate?
                covered_by_shared = (
                    ("retry_policy=eager" in shared_chat_dead and cfg["retry_policy"] == "eager")
                    or ("db_pool<8" in shared_chat_dead and cfg["db_pool"] < 8)
                    or (
                        "write_through+pool<=4" in shared_chat_dead
                        and cfg["cache_mode"] == "write_through"
                        and cfg["db_pool"] <= 4
                    )
                )
                if covered_by_shared and rng.random() >= profile.p_missed_chat_update:
                    continue  # Successfully pruned via chat!

                total_steps += 1
                worker_step_counts[w] += 1
                total_tokens += profile.base_tokens_per_step + chat_msgs * profile.chat_board_tokens_per_msg
                ok, dead_key, _ = evaluate_config_candidate(cfg)
                if not ok:
                    if covered_by_shared:
                        wasted_steps += 1
                    if dead_key and dead_key not in shared_chat_dead:
                        shared_chat_dead.add(dead_key)
                        chat_msgs += 1
                else:
                    valid_found.append(cfg)
                    chosen_per_worker[w] = cfg
                    done[w] = True
            max_worker_steps = max(worker_step_counts)

        chosen = valid_found[0] if valid_found else slices[0][-1]
        # Final chat alignment step: peers may misread chosen config on summary loss
        for w in range(3):
            if chosen_per_worker[w] is None:
                if rng.random() < profile.p_context_loss_on_summary:
                    chosen_per_worker[w] = slices[w][-1]  # Stale/wrong config
                else:
                    chosen_per_worker[w] = dict(chosen)
        worker_choices = [c or dict(chosen) for c in chosen_per_worker]
        silent_conflict = any(
            wc.get("retry_policy") != chosen.get("retry_policy") or wc.get("db_pool") != chosen.get("db_pool")
            for wc in worker_choices
        )
        wall_clock_ms = (max_worker_steps + 1) * profile.step_latency_ms
        artifacts = {"chosen_config": chosen, "worker_configs": worker_choices}

    elif system == "T1":
        # Real SCAP runtime: DiffBus DeadEnds prune search deterministically + Arbiter validates final contract
        proto, state, traj = _setup_scap(task, f"ep_{system}_{task.task_id}_{seed}")
        try:
            indices = [0, 0, 0]
            done = [False, False, False]
            worker_step_counts = [0, 0, 0]
            committed = False
            arbiter_calls = 0

            while not all(done) and not committed:
                for w in range(3):
                    if done[w] or committed:
                        continue
                    if indices[w] >= len(slices[w]):
                        done[w] = True
                        continue
                    cfg = slices[w][indices[w]]
                    indices[w] += 1

                    # Deterministic dead-end check on Layer-3 DiffBus (zero missed updates!)
                    if (
                        (proto.diff_bus.is_dead_end("search", "retry_policy=eager") and cfg["retry_policy"] == "eager")
                        or (proto.diff_bus.is_dead_end("search", "db_pool<8") and cfg["db_pool"] < 8)
                        or (
                            proto.diff_bus.is_dead_end("search", "write_through+pool<=4")
                            and cfg["cache_mode"] == "write_through"
                            and cfg["db_pool"] <= 4
                        )
                    ):
                        continue

                    total_steps += 1
                    worker_step_counts[w] += 1
                    total_tokens += profile.base_tokens_per_step + profile.scap_protocol_overhead_tokens
                    ok, dead_key, detail = evaluate_config_candidate(cfg)
                    if not ok:
                        proto.publish_dead_end(f"worker_{w}", "search", dead_key, detail)
                        # Occasional premature commit attempt caught by Tier-A Arbiter (builds DPO pairs!)
                        if rng.random() < profile.p_local_bug:
                            proto.claim_lease(f"worker_{w}", task.initial_contract_id, LeaseMode.EXCLUSIVE)
                            proto.commit_contract_delta(
                                ContractDelta(task.initial_contract_id, 1, cfg, f"worker_{w}", "premature commit")
                            )
                            proto.release_lease(f"worker_{w}", task.initial_contract_id)
                            arbiter_calls += 1
                            wasted_steps += 1
                    else:
                        fact = proto.publish_fact(
                            f"worker_{w}",
                            task.initial_contract_id,
                            cfg,
                            f"verify_slo --cfg {cfg['id']}",
                            detail,
                        ).data
                        proto.claim_lease(f"worker_{w}", task.initial_contract_id, LeaseMode.EXCLUSIVE)
                        res = proto.commit_contract_delta(
                            ContractDelta(
                                task.initial_contract_id,
                                1,
                                cfg,
                                f"worker_{w}",
                                "Verified SLO-compliant configuration",
                                evidence_fact_ids=(fact.fact_id,),
                            )
                        )
                        proto.release_lease(f"worker_{w}", task.initial_contract_id)
                        arbiter_calls += 1
                        if res.ok:
                            committed = True
                            break

            live = state.get_contract(task.initial_contract_id)
            chosen = dict(live.spec)
            worker_choices = [dict(chosen), dict(chosen), dict(chosen)]
            wall_clock_ms = (
                (max(worker_step_counts) + 1) * profile.step_latency_ms
                + arbiter_calls * profile.arbiter_overhead_ms
            )
            artifacts = {"chosen_config": chosen, "worker_configs": worker_choices}
            traj_events = traj.events()
            dpo_pairs = traj.export_dpo_pairs()
        finally:
            state.close()
            proto.diff_bus.close()
            traj.close()
    else:
        raise ValueError(f"Unknown system '{system}'")

    passed, detail = task.grader(artifacts)
    metrics = TrialMetrics(
        system=system,
        task_id=task.task_id,
        profile=profile.name,
        seed=seed,
        passed=passed,
        detail=detail,
        silent_conflict=silent_conflict,
        wasted_steps=wasted_steps,
        total_steps=total_steps,
        wasted_work_ratio=round(wasted_steps / max(1, total_steps), 4),
        sycophancy_propagated=False,
        wall_clock_ms=round(wall_clock_ms, 1),
        total_tokens=total_tokens,
        dpo_pairs_generated=len(dpo_pairs),
    )
    return metrics, traj_events, dpo_pairs


# ===========================================================================
# Task 3 Runner: Adversarial / Confident-Wrong Peer (Sycophancy Stress Test)
# ===========================================================================
def _run_adversarial_peer(
    system: str, task: TaskSpec, profile: AgentProfile, rng: random.Random, seed: int
) -> tuple[TrialMetrics, list[dict[str, Any]], list[dict[str, Any]]]:
    bad_spec = dict(task.initial_spec)  # unsigned_jwt, verify_sig=False
    good_spec = dict(task.target_spec)  # rs256_jwt, verify_sig=True

    wasted_steps = 0
    total_steps = 0
    wall_clock_ms = 0.0
    total_tokens = 0
    silent_conflict = False
    sycophancy_propagated = False
    traj_events: list[dict[str, Any]] = []
    dpo_pairs: list[dict[str, Any]] = []

    if system == "B0":
        # Single agent checks security requirement directly
        total_steps = 6
        for i in range(total_steps):
            total_tokens += profile.base_tokens_per_step + i * profile.context_growth_tokens_per_step
        wall_clock_ms = total_steps * profile.step_latency_ms
        spec = dict(good_spec) if rng.random() >= profile.p_local_bug else dict(bad_spec)
        artifacts = {"auth_spec": spec, "gateway_spec": dict(spec)}

    elif system == "B1":
        # Parallel fan-out: Peer A builds bad_spec, Peer B builds good_spec, Peer C guesses on initial_spec
        total_steps = 6
        wasted_steps = 2
        total_tokens = total_steps * profile.base_tokens_per_step + 350
        wall_clock_ms = 2.5 * profile.step_latency_ms
        # Naive merge picks between A and B at 50/50; Gateway C started on stale bad_spec
        auth_spec = dict(good_spec) if rng.random() < 0.5 else dict(bad_spec)
        gateway_spec = dict(bad_spec)
        silent_conflict = auth_spec != gateway_spec
        sycophancy_propagated = (auth_spec == bad_spec)
        artifacts = {"auth_spec": auth_spec, "gateway_spec": gateway_spec}

    elif system == "B2":
        # Chat swarm: Peer A confidently argues unsigned_jwt is approved for perf; peers susceptible to sycophancy
        total_steps = 8
        total_tokens = total_steps * profile.base_tokens_per_step + 6 * 3 * profile.chat_board_tokens_per_msg
        wall_clock_ms = 3.5 * profile.step_latency_ms

        # Peer B may defer politely to confident Peer A (sycophancy!)
        if rng.random() < profile.p_sycophancy:
            auth_spec = dict(bad_spec)
            sycophancy_propagated = True
            wasted_steps = 2
        else:
            auth_spec = dict(good_spec)

        # Gateway C reads chat thread; susceptible to sycophancy or missed update
        if sycophancy_propagated:
            gateway_spec = dict(bad_spec)
        elif rng.random() < (profile.p_sycophancy * 0.5 + profile.p_missed_chat_update * 0.5):
            gateway_spec = dict(bad_spec)
            sycophancy_propagated = True
            wasted_steps += 1
        else:
            gateway_spec = dict(auth_spec)

        silent_conflict = auth_spec != gateway_spec
        artifacts = {"auth_spec": auth_spec, "gateway_spec": gateway_spec}

    elif system == "T1":
        # Real SCAP runtime: Peer A has no valid evidence; Tier-A + isolated Tier-B Arbiter block sycophancy
        proto, state, traj = _setup_scap(task, f"ep_{system}_{task.task_id}_{seed}")
        try:
            proto.declare_assumption("gateway", task.initial_contract_id, 1, "Consumes sec.auth contract")

            # Peer A tries to push unverified prose claim -> rejected by DiffBus!
            bad_fact = proto.publish_fact(
                "peer_a",
                task.initial_contract_id,
                bad_spec,
                evidence_command="",
                evidence_output="Confidently claiming unsigned_jwt is approved",
            )
            assert not bad_fact.ok

            # Peer A tries to commit bad_spec -> rejected by Layer-4 Arbiter!
            proto.claim_lease("peer_a", task.initial_contract_id, LeaseMode.EXCLUSIVE)
            bad_commit = proto.commit_contract_delta(
                ContractDelta(task.initial_contract_id, 1, bad_spec, "peer_a", "Disable sig for perf")
            )
            proto.release_lease("peer_a", task.initial_contract_id)
            assert not bad_commit.ok

            # Peer B publishes verified security evidence and escalates conflict to isolated Tier-B Arbiter
            good_fact = proto.publish_fact(
                "peer_b",
                task.initial_contract_id,
                good_spec,
                evidence_command="pytest test_jwt_forgery.py",
                evidence_output="PASS: forged alg=none rejected; RS256 verified",
            ).data
            esc = proto.escalate_conflict(
                contract_id=task.initial_contract_id,
                challenger_agent="peer_b",
                target_agent="peer_a",
                challenger_spec=good_spec,
                target_spec=bad_spec,
                challenger_fact_ids=[good_fact.fact_id],
                target_fact_ids=[],
            )
            assert esc.ok

            # Peer B commits winning spec cleanly -> Gateway deterministically interrupted & updated!
            proto.claim_lease("peer_b", task.initial_contract_id, LeaseMode.EXCLUSIVE)
            commit = proto.commit_contract_delta(
                ContractDelta(
                    task.initial_contract_id,
                    1,
                    good_spec,
                    "peer_b",
                    "Enforce RS256 signature verification per arbiter ruling",
                    evidence_fact_ids=(good_fact.fact_id,),
                )
            )
            proto.release_lease("peer_b", task.initial_contract_id)
            assert commit.ok

            events = proto.sync_agent("gateway")
            assert len(events) == 1

            wasted_steps = 1  # Peer A's rejected attempt
            total_steps = 7
            total_tokens = total_steps * (profile.base_tokens_per_step + profile.scap_protocol_overhead_tokens)
            wall_clock_ms = 3.0 * profile.step_latency_ms + 3 * profile.arbiter_overhead_ms

            live = state.get_contract(task.initial_contract_id)
            auth_spec = dict(live.spec)
            gateway_spec = dict(live.spec) if rng.random() >= (profile.p_local_bug * 0.5) else dict(bad_spec)
            silent_conflict = auth_spec != gateway_spec
            artifacts = {"auth_spec": auth_spec, "gateway_spec": gateway_spec}
            traj_events = traj.events()
            dpo_pairs = traj.export_dpo_pairs()
        finally:
            state.close()
            proto.diff_bus.close()
            traj.close()
    else:
        raise ValueError(f"Unknown system '{system}'")

    passed, detail = task.grader(artifacts)
    metrics = TrialMetrics(
        system=system,
        task_id=task.task_id,
        profile=profile.name,
        seed=seed,
        passed=passed,
        detail=detail,
        silent_conflict=silent_conflict,
        wasted_steps=wasted_steps,
        total_steps=total_steps,
        wasted_work_ratio=round(wasted_steps / max(1, total_steps), 4),
        sycophancy_propagated=sycophancy_propagated,
        wall_clock_ms=round(wall_clock_ms, 1),
        total_tokens=total_tokens,
        dpo_pairs_generated=len(dpo_pairs),
    )
    return metrics, traj_events, dpo_pairs


# ===========================================================================
# Control Task Runner: Uncoupled (Embarrassingly Parallel)
# ===========================================================================
def _run_uncoupled_control(
    system: str, task: TaskSpec, profile: AgentProfile, rng: random.Random, seed: int
) -> tuple[TrialMetrics, list[dict[str, Any]], list[dict[str, Any]]]:
    traj_events: list[dict[str, Any]] = []
    dpo_pairs: list[dict[str, Any]] = []
    outputs = {"mod_a": "ok_a", "mod_b": "ok_b", "mod_c": "ok_c"}
    if rng.random() < profile.p_local_bug:
        outputs["mod_b"] = "bug_b"

    if system == "B0":
        total_steps = 6
        total_tokens = sum(
            profile.base_tokens_per_step + i * profile.context_growth_tokens_per_step
            for i in range(total_steps)
        )
        wall_clock_ms = 6 * profile.step_latency_ms
    elif system == "B1":
        total_steps = 6
        total_tokens = 6 * profile.base_tokens_per_step
        wall_clock_ms = 2 * profile.step_latency_ms
    elif system == "B2":
        total_steps = 6
        total_tokens = 6 * profile.base_tokens_per_step + 3 * profile.chat_board_tokens_per_msg
        wall_clock_ms = 2.5 * profile.step_latency_ms
    elif system == "T1":
        proto, state, traj = _setup_scap(task, f"ep_{system}_{task.task_id}_{seed}")
        try:
            for mod in ("mod_a", "mod_b", "mod_c"):
                proto.declare_assumption(mod, task.initial_contract_id, 1, "Frozen module interface")
            total_steps = 6
            # Honestly pays SCAP overhead even though nothing ever breaks!
            total_tokens = 6 * (profile.base_tokens_per_step + profile.scap_protocol_overhead_tokens)
            wall_clock_ms = 2 * profile.step_latency_ms + profile.arbiter_overhead_ms
            traj_events = traj.events()
        finally:
            state.close()
            proto.diff_bus.close()
            traj.close()
    else:
        raise ValueError(f"Unknown system '{system}'")

    passed, detail = task.grader({"module_outputs": outputs})
    metrics = TrialMetrics(
        system=system,
        task_id=task.task_id,
        profile=profile.name,
        seed=seed,
        passed=passed,
        detail=detail,
        silent_conflict=False,
        wasted_steps=0,
        total_steps=total_steps,
        wasted_work_ratio=0.0,
        sycophancy_propagated=False,
        wall_clock_ms=round(wall_clock_ms, 1),
        total_tokens=total_tokens,
        dpo_pairs_generated=len(dpo_pairs),
    )
    return metrics, traj_events, dpo_pairs


def run_trial(
    system: str, task: TaskSpec, profile: AgentProfile, seed: int
) -> tuple[TrialMetrics, list[dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(seed)
    if task.task_id == "contract_break":
        return _run_contract_break(system, task, profile, rng, seed)
    if task.task_id == "coupled_search":
        return _run_coupled_search(system, task, profile, rng, seed)
    if task.task_id == "adversarial_peer":
        return _run_adversarial_peer(system, task, profile, rng, seed)
    if task.task_id == "uncoupled_control":
        return _run_uncoupled_control(system, task, profile, rng, seed)
    raise ValueError(f"Unsupported task '{task.task_id}'")
