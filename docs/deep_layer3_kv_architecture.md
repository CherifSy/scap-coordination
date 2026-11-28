# Deep Layer-3 Blueprint: Shared Prefix / KV-Cache Pool with Arbiter Isolation

> **Status:** Architecture blueprint for Phase 4 (open-weights inference engines such as SGLang / vLLM).  
> **Implemented today in Phase 1–3:** Lossless structured state diffs (`DiffBus`: `VerifiedFact`, `DeadEnd`, `ContractDelta`).

---

## 1. Why Text-Only Handoffs Hit a Ceiling

Even with structured JSON diffs (`DiffBus`), workers sharing a complex codebase or reasoning tree still re-encode large overlapping context (shared specifications, contracts, verified facts, and dead-end evidence) on every turn.

With same-family open-weights models (e.g., Qwen / Llama / Gemma served on SGLang RadixAttention or vLLM Automatic Prefix Caching), we can upgrade Layer 3 from **structured text diffs** to a **Canonical Shared KV-Cache Pool** — while strictly enforcing the **Arbiter Isolation Boundary** so shared memory does not induce shared blind spots.

---

## 2. Two-Pool KV Architecture

```mermaid
flowchart LR
    SG["Layer 1: StateGraph Snapshot (vN)"] --> CANON["Canonical Prefix Serializer (Deterministic Key Order)"]
    DB["Layer 3: VerifiedFacts + DeadEnds"] --> CANON

    CANON -->|"Pinned Prefix KV Cache"| POOL_W["Worker KV Pool (Shared Across Active Workers)"]
    POOL_W --> W1["Worker A (Private Local Suffix)"]
    POOL_W --> W2["Worker B (Private Local Suffix)"]

    SG -->|"Disputed Contract Only"| FW["Arbiter Isolation Firewall"]
    DB -->|"Referenced VerifiedFacts Only"| FW
    FW -->|"Fresh Zero-Shared-History Prefix"| POOL_A["Tier-B Arbiter KV Pool (Strictly Isolated)"]
```

### Core Invariants
1. **Deterministic Canonical Serialization:** Before hashing a prefix into the shared KV pool, serialize `StateGraph` contracts, active assumptions, and `DiffBus` entries with `sort_keys=True` and canonical field ordering. Any byte-level drift breaks KV prefix reuse.
2. **Version-Keyed Eviction:** Key the worker prefix by `(episode_id, contract_state_epoch)`. When Layer 1 emits an `InvalidationEvent`, increment `contract_state_epoch` so workers automatically roll forward to the updated canonical prefix on their next turn without retaining invalidated assumptions in hot KV memory.
3. **Hard Arbiter Isolation Firewall (Anti-Groupthink):**
   - Tier-B Arbiters run against a **separate prefix namespace** (`arbiter_isolated_pool`) or with `enable_prefix_caching=False` for worker prefixes.
   - The Arbiter prompt contains **only** `IsolatedEvidencePacket` (the disputed contract, competing diffs, and raw command outputs). It **never** shares KV pages with Worker A or Worker B's scratchpad/chain-of-thought.

---

## 3. Practical Open-Weights Serving Plan (SGLang / vLLM)

1. **Worker requests:**
   - Construct system + canonical state prefix identically across all workers in the same `contract_state_epoch`.
   - Route workers through a cache-aware router (e.g., SGLang Router / vLLM prefix-affinity routing) keyed by `episode_id` so workers land on the same replica holding the warm KV radix tree.
   - Append each worker's private leased-scope work as the unshared suffix.
2. **Arbiter requests:**
   - Route to a separate model instance or isolated prefix tag (`[ARBITER_ISOLATED_EPOCH]`) with zero worker reasoning trace.
3. **Measured validation criteria before enabling in production:**
   - Prefix cache hit rate >= 70% on worker turns within the same epoch.
   - Time-to-first-token (TTFT) reduction >= 40% vs uncached workers.
   - **Zero regression** on the Sycophancy Stress Test (Archetype 3 of `CoupledBench-Mini`) compared to pure text-diff `T1`.
