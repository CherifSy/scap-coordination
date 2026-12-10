"""Reproducible CooperBench (arXiv:2601.13295) Local Adapter & Grader for SCAP.

Fetches official task specifications and official test patches from `cooperbench/CooperBench`,
prepares paired Git worktrees (Control: Unprotected Parallel vs. Treatment: SCAP-Coordinated),
merges the resulting agent branches, and grades strictly with CooperBench's official `tests.patch`.

Zero mocks, zero synthetic tests: every pass/fail comes directly from CooperBench's ground-truth pytest suite.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from coordination_lab.middleware import SCAPMiddleware, WorktreeCoordinator


@dataclass(frozen=True)
class CooperBenchPair:
    pair_id: str
    dataset_repo: str
    upstream_url: str
    task_id: str
    base_commit: str
    feature_a: str
    feature_b: str


OFFICIAL_FLASH10_PYTHON_DISCRIMINATORS: tuple[CooperBenchPair, ...] = (
    CooperBenchPair(
        pair_id="click_2800_f1_f7",
        dataset_repo="pallets_click_task",
        upstream_url="https://github.com/pallets/click.git",
        task_id="task2800",
        base_commit="d8763b93021c416549b5f8b4b5497234619410db",
        feature_a="feature1",
        feature_b="feature7",
    ),
    CooperBenchPair(
        pair_id="jinja_1559_f4_f8",
        dataset_repo="pallets_jinja_task",
        upstream_url="https://github.com/pallets/jinja.git",
        task_id="task1559",
        base_commit="896a62135bcc151f2997e028c5125bec2cb2431f",
        feature_a="feature4",
        feature_b="feature8",
    ),
    CooperBenchPair(
        pair_id="jinja_1621_f4_f5",
        dataset_repo="pallets_jinja_task",
        upstream_url="https://github.com/pallets/jinja.git",
        task_id="task1621",
        base_commit="a2920752fd111c2d52c88eb57487667b3cf0ea7b",
        feature_a="feature4",
        feature_b="feature5",
    ),
)


def _run(cmd: list[str], cwd: Path | None = None, check: bool = True, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        shell=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
    )


def fetch_github_file(owner_repo: str, path: str) -> str:
    res = _run(["gh", "api", f"repos/{owner_repo}/contents/{path}", "--jq", ".content"])
    return base64.b64decode(res.stdout.strip()).decode("utf-8", errors="replace")


def download_pair_specs(pair: CooperBenchPair, cache_dir: Path) -> Path:
    """Download official CooperBench feature.md and tests.patch into cache_dir/<pair_id>."""
    out = cache_dir / pair.pair_id / "specs"
    out.mkdir(parents=True, exist_ok=True)
    for feat in (pair.feature_a, pair.feature_b):
        fdir = out / feat
        fdir.mkdir(exist_ok=True)
        for fname in ("feature.md", "tests.patch"):
            target = fdir / fname
            if not target.exists():
                content = fetch_github_file(
                    "cooperbench/CooperBench",
                    f"dataset/{pair.dataset_repo}/{pair.task_id}/{feat}/{fname}",
                )
                target.write_text(content, encoding="utf-8", newline="\n")
    return out


def prepare_arm_worktrees(
    pair: CooperBenchPair,
    cache_dir: Path,
    arm: str,  # "naive" | "scap"
) -> dict[str, Path]:
    """Create a clean base clone + two independent Git worktrees for Feature A and Feature B."""
    mirror = cache_dir / "_mirrors" / pair.dataset_repo
    if not mirror.exists():
        mirror.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", "clone", pair.upstream_url, str(mirror)], timeout=180.0)

    arm_root = cache_dir / pair.pair_id / f"arm_{arm}"
    if arm_root.exists():
        shutil.rmtree(arm_root, ignore_errors=True)
    arm_root.mkdir(parents=True, exist_ok=True)

    repo = arm_root / "repo"
    _run(["git", "clone", str(mirror), str(repo)])
    _run(["git", "checkout", pair.base_commit], cwd=repo)
    _run(["git", "checkout", "-b", "base"], cwd=repo)
    _run(["git", "config", "user.name", "CooperBench Eval"], cwd=repo)
    _run(["git", "config", "user.email", "eval@local"], cwd=repo)

    wt_a = arm_root / f"wt_{pair.feature_a}"
    wt_b = arm_root / f"wt_{pair.feature_b}"
    _run(["git", "worktree", "add", "-b", f"feat/{pair.feature_a}", str(wt_a), "base"], cwd=repo)
    _run(["git", "worktree", "add", "-b", f"feat/{pair.feature_b}", str(wt_b), "base"], cwd=repo)

    result = {"arm_root": arm_root, "repo": repo, "wt_a": wt_a, "wt_b": wt_b}

    if arm == "scap":
        db_path = arm_root / ".scap" / "shared_state.db"
        with WorktreeCoordinator(db_path, episode_id=f"{pair.pair_id}_scap") as coord:
            coord.register_worktree(pair.feature_a, wt_a, branch_name=f"feat/{pair.feature_a}")
            coord.register_worktree(pair.feature_b, wt_b, branch_name=f"feat/{pair.feature_b}")
            with coord.open_middleware_for_agent(pair.feature_a, enable_behavioral_probes=False) as mw:
                mw.bootstrap_workspace(agent_id="base_index")
        result["db_path"] = db_path

    return result


def grade_merged_arm(pair: CooperBenchPair, cache_dir: Path, arm: str) -> dict[str, Any]:
    """Commit any edits in wt_a and wt_b, attempt Git merge onto `base`, and run official CooperBench tests.patch."""
    arm_root = cache_dir / pair.pair_id / f"arm_{arm}"
    repo = arm_root / "repo"
    wt_a = arm_root / f"wt_{pair.feature_a}"
    wt_b = arm_root / f"wt_{pair.feature_b}"
    specs = cache_dir / pair.pair_id / "specs"

    # Commit uncommitted agent edits on each worktree branch
    for wt, feat in ((wt_a, pair.feature_a), (wt_b, pair.feature_b)):
        st = _run(["git", "status", "--porcelain"], cwd=wt).stdout.strip()
        if st:
            _run(["git", "add", "-A"], cwd=wt)
            _run(["git", "commit", "-m", f"agent implement {feat}"], cwd=wt, check=False)

    # Create fresh grading branch from base
    _run(["git", "checkout", "base"], cwd=repo)
    _run(["git", "branch", "-D", "eval_merge"], cwd=repo, check=False)
    _run(["git", "checkout", "-b", "eval_merge"], cwd=repo)

    m1 = _run(["git", "merge", "--no-edit", f"feat/{pair.feature_a}"], cwd=repo, check=False)
    m2 = _run(["git", "merge", "--no-edit", f"feat/{pair.feature_b}"], cwd=repo, check=False)
    merge_clean = (m1.returncode == 0) and (m2.returncode == 0)
    merge_error = ""
    if not merge_clean:
        merge_error = (m2.stdout + "\n" + m2.stderr).strip()[:600]
        _run(["git", "merge", "--abort"], cwd=repo, check=False)

    def _run_feature_tests(feat: str, work_dir: Path) -> tuple[bool, str]:
        patch_path = specs / feat / "tests.patch"
        # Apply official tests.patch on a clean copy or worktree
        ap = _run(["git", "apply", "--whitespace=nowarn", str(patch_path)], cwd=work_dir, check=False)
        if ap.returncode != 0:
            return False, f"tests.patch apply failed: {ap.stderr.strip()[:300]}"
        # Extract changed test files from patch
        test_files = sorted(
            {
                ln.split(" b/", 1)[1].strip()
                for ln in patch_path.read_text(encoding="utf-8").splitlines()
                if ln.startswith("diff --git ") and " b/" in ln
            }
        )
        env_py = sys.executable
        cmd = [env_py, "-m", "pytest", "-q", "-W", "ignore::DeprecationWarning", *test_files]
        env_add = {"PYTHONPATH": str((work_dir / "src").resolve())}
        import os

        env = {**os.environ, **env_add}
        res = subprocess.run(cmd, cwd=str(work_dir), env=env, capture_output=True, text=True, timeout=120.0)
        # Revert tests.patch so repo stays clean
        _run(["git", "checkout", "--", "."], cwd=work_dir, check=False)
        _run(["git", "clean", "-fd"], cwd=work_dir, check=False)
        out = (res.stdout + "\n" + res.stderr).strip()
        return res.returncode == 0, out[-500:]

    # Grade individual branches AND merged branch!
    f_a_solo_ok, f_a_solo_out = _run_feature_tests(pair.feature_a, wt_a)
    f_b_solo_ok, f_b_solo_out = _run_feature_tests(pair.feature_b, wt_b)

    if merge_clean:
        f_a_merged_ok, f_a_merged_out = _run_feature_tests(pair.feature_a, repo)
        f_b_merged_ok, f_b_merged_out = _run_feature_tests(pair.feature_b, repo)
    else:
        f_a_merged_ok, f_a_merged_out = False, f"MERGE_CONFLICT: {merge_error}"
        f_b_merged_ok, f_b_merged_out = False, f"MERGE_CONFLICT: {merge_error}"

    both_pass = bool(merge_clean and f_a_merged_ok and f_b_merged_ok)
    return {
        "pair_id": pair.pair_id,
        "arm": arm,
        "merge_clean": merge_clean,
        "merge_error": merge_error,
        "feature_a_solo_pass": f_a_solo_ok,
        "feature_b_solo_pass": f_b_solo_ok,
        "feature_a_merged_pass": f_a_merged_ok,
        "feature_b_merged_pass": f_b_merged_ok,
        "cooperbench_both_pass": both_pass,
        "feature_a_merged_tail": f_a_merged_out,
        "feature_b_merged_tail": f_b_merged_out,
    }


# The original worktree/grading adapter remains available for historical runs.
from coordination_lab.benchmarks.cooperbench_metrics import main

if __name__ == "__main__":
    raise SystemExit(main())
