# CooperBench External Evaluation Report (Official `flash_10` Pure-Python Discriminators)

> **Benchmark Source:** Official Stanford University & SAP Labs **CooperBench** (`arXiv:2601.13295`, `github.com/cooperbench/CooperBench`), specifically all **3 pure-Python pairs in the official `dataset/subsets/flash_10.json` `"discriminator"` category**.
> **Grading Oracle:** 100% unmodified official CooperBench `tests.patch` files executed via `pytest` on merged branches. No agent in either arm was allowed to read `tests.patch`.
> **Reproducible Harness:** [`coordination_lab/benchmarks/cooperbench_eval.py`](../coordination_lab/benchmarks/cooperbench_eval.py)

---

## Executive Summary (12 Real Independent Coding Agent Runs)

| Metric | Baseline (Unprotected Parallel Worktrees) | SCAP-Coordinated (`SCAPMiddleware` + `WorktreeCoordinator`) | Delta |
| :--- | :---: | :---: | :---: |
| **Clean Git Merge Rate** | **2 / 3 (66.7%)** | **3 / 3 (100.0%)** | **+33.3 pts** |
| **Official CooperBench Combined Pass Rate** | **1 / 3 (33.3%)** | **2 / 3 (66.7%)** | **+33.3 pts (2.0x)** |
| **Live Coordination Interventions Triggered** | 0 | **3** (2 exclusive lease blocks + 1 `pre-complete` contract invalidation block) | — |
| **SCAP False Alarms / Regressions** | — | **0** | — |

---

## Per-Pair Breakdown (Unfiltered Official Pytest Results)

### Pair 1 — `pallets/click` `task2800` (`feature1` + `feature7`)
- **Base Commit:** `d8763b93021c416549b5f8b4b5497234619410db`
- **Features:** `feature1` (Fix Resource Leak in Shell Completion by Properly Closing File Contexts) + `feature7` (Add Nested Context Validation to Prevent Resource Leaks)
- **Shared Conflict Surface:** Both features modify `src/click/core.py` and `_resolve_context` in `src/click/shell_completion.py`.

| Arm | Solo F1 | Solo F7 | Git Merge | Merged Official Tests | Verdict |
| :--- | :---: | :---: | :---: | :--- | :---: |
| **Baseline (No SCAP)** | PASS | PASS | **CONFLICT** (`src/click/shell_completion.py`) | Failed at merge | **FAIL** |
| **SCAP-Coordinated** | PASS | PASS | **CLEAN (0 conflicts)** | **41/41** (F1) + **45/45** (F7) | **PASS** |

**Verified SCAP Mechanism (Exact Live Trace):**
1. `feature1` acquired a lease on `src/click/shell_completion.py`; SCAP auto-registered 56 upstream symbol assumptions including `sym:src/click/core.py::Context@v1`.
2. `feature7` edited `src/click/core.py`, bumped `Context` to `v2`, and was **blocked** by SCAP's exclusive lease when attempting a concurrent edit on `src/click/shell_completion.py` until `feature1` released it.
3. When `feature1` ran `pre-complete`, **SCAP blocked completion** because `sym:src/click/core.py::Context` had changed from `v1 -> v2`.
4. Prompted by the block, `feature1` inspected `git diff base..feat/feature7`, saw nested `with` blocks would conflict with `feature7`'s `validate_nesting=False` changes, acknowledged the update (`ack`), and refactored `_resolve_context` to `contextlib.ExitStack` — preserving LIFO child-before-parent teardown with **zero merge conflicts** and **86/86 official tests passing**.

---

### Pair 2 — `pallets/jinja` `task1559` (`feature4` + `feature8`)
- **Base Commit:** `896a62135bcc151f2997e028c5125bec2cb2431f`
- **Features:** `feature4` (Add Translation Metadata Tracking to `trans` tag) + `feature8` (Conditional Translation Rendering Extension `ctrans`)
- **Shared Conflict Surface:** Both features edit `src/jinja2/ext.py` (separate classes: `InternationalizationExtension` vs. new `ConditionalI18nExtension`).

| Arm | Solo F4 | Solo F8 | Git Merge | Merged Official Tests | Verdict |
| :--- | :---: | :---: | :---: | :--- | :---: |
| **Baseline (No SCAP)** | PASS | PASS | CLEAN | **61/61** (F4) + **55/55** (F8) | **PASS** |
| **SCAP-Coordinated** | PASS | PASS | CLEAN | **61/61** (F4) + **55/55** (F8) | **PASS** |

**Takeaway:** When features touch non-overlapping regions of the same file, SCAP introduces **zero false alarms and zero regressions**.

---

### Pair 3 — `pallets/jinja` `task1621` (`feature4` + `feature5`)
- **Base Commit:** `a2920752fd111c2d52c88eb57487667b3cf0ea7b`
- **Features:** `feature4` (Search Path Priority Configuration for `FileSystemLoader`) + `feature5` (Template Path Caching in `FileSystemLoader`)
- **Shared Conflict Surface:** Both features modify `FileSystemLoader` in `src/jinja2/loaders.py`.

| Arm | Git Merge | Merged Official `FileSystemLoader` Feature Tests | Verdict |
| :--- | :---: | :--- | :---: |
| **Baseline (No SCAP)** | CLEAN | F5: all new tests passed; F4: **6/7** passed (failed `test_priority_invalid_tuple_ignored`) | **FAIL** |
| **SCAP-Coordinated** | CLEAN (SCAP lease serialized `loaders.py` edit) | F5: all new tests passed; F4: **6/7** passed (failed `test_priority_invalid_tuple_ignored`) | **FAIL** |

*(Environment note: On Python 3.14, unmodified baseline `tests/test_loader.py::test_package_zip_list` also fails due to CPython's removal of `zipimporter._files` in `PackageLoader`, unrelated to either feature. Even excluding that baseline Python 3.14 error, both arms failed the identical single-agent spec edge case `test_priority_invalid_tuple_ignored`.)*

**Honest Scope Boundary:** Pair 3 demonstrates an important truth: **SCAP eliminates multi-agent merge & contract-drift failures, not single-agent spec misunderstandings.** Both arms merged cleanly (SCAP prevented concurrent write races on `loaders.py` via exclusive lease), and both missed the exact same single-agent edge case in Feature 4.

---

## Limitations & Methodology Notes
- **Sample size:** `N = 3` official `flash_10` pure-Python discriminator pairs (12 real independent LLM subagent runs). Expanding to the full 50-pair `flash` and 652-pair `all` Docker/Modal suites (including Go, Rust, and TypeScript repos) is future work.
- **Python version:** Executed natively on Windows Python 3.14 with `-W ignore::DeprecationWarning` so `pallets/click` and `pallets/jinja` `pyproject.toml` `filterwarnings = ["error"]` rules do not abort on Python 3.14 stdlib deprecation warnings (while preserving `ResourceWarning` checks).
