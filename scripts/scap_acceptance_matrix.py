"""Independent synthetic SCAP beta smoke harness; no third-party dependencies.

This is not a security sandbox or a release gate. Only run an explicitly trusted
candidate in a disposable, appropriately isolated test environment. Static CLI
results are not graded as behavioral proofs. The oracle executes only the
small, authored synthetic fixtures, before the candidate is invoked.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


BASE = '''def calculate_discount(subtotal: int, tier: str) -> int:
    return subtotal // 5 if tier == "VIP" else 0
'''
CALLER = '''from pricing import calculate_discount

def charge(subtotal: int, tier: str) -> int:
    return subtotal - calculate_discount(subtotal, tier)
'''
ORACLE = '''import json
try:
    from checkout import charge
    from pricing import calculate_discount
    result = charge(1000, "VIP")
    print(json.dumps({"status": "observed", "charge": result, "discount": calculate_discount(1000, "VIP")}))
except Exception as exc:
    print(json.dumps({"status": "indeterminate", "error": type(exc).__name__}))
'''
# Harmless synthetic marker: static analysis must not import this module.
TRAP = '''from pathlib import Path
Path(__file__).with_name("SCAP_IMPORT_MARKER").write_text("imported", encoding="utf-8")

def sentinel(value: int) -> int:
    return value
'''
CASES = {
    "same_signature_violation": (
        BASE.replace('subtotal // 5 if tier == "VIP" else 0',
                     'subtotal - subtotal // 5 if tier == "VIP" else subtotal'),
        {"status": "observed", "charge": 200, "discount": 800}, "CONTRACT_VIOLATION", True,
    ),
    "benign_refactor": (
        BASE.replace('    return subtotal // 5 if tier == "VIP" else 0',
                     '    discount = subtotal // 5 if tier == "VIP" else 0\n    return discount'),
        {"status": "observed", "charge": 800, "discount": 200}, "COMPATIBLE_ON_OBSERVED_CASES", True,
    ),
    "uncontracted_change": (
        BASE.replace('subtotal // 5', 'subtotal // 4'),
        {"status": "observed", "charge": 750, "discount": 250}, "BEHAVIOR_CHANGED", False,
    ),
    "unavailable_dependency": (
        'import scap_nonexistent_fixture_dependency\n' + BASE,
        {"status": "indeterminate", "error": "ModuleNotFoundError"}, "INDETERMINATE", True,
    ),
}
CONFIG = '{"existing_user_setting": {"enabled": true}}\n'


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def environment(root: Path) -> dict[str, str]:
    # Do not inherit provider tokens, Git config overrides or PYTHONPATH.
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT")
           if k in os.environ}
    home = root.parent / (root.name + "-home")
    home.mkdir(exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home),
               TEMP=str(home), TMP=str(home), TMPDIR=str(home),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_DATE="2000-01-01T00:00:00Z",
               GIT_COMMITTER_DATE="2000-01-01T00:00:00Z",
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", NO_COLOR="1")
    return env


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=root,
                            env=environment(root), capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=30, check=True)
    return result.stdout.strip()


def observe(root: Path) -> dict:
    # Authored synthetic source only; no candidate or arbitrary project code.
    result = subprocess.run([sys.executable, "-B", "oracle.py"], cwd=root,
                            env=environment(root), capture_output=True, text=True,
                            encoding="utf-8", timeout=15, check=True)
    return json.loads(result.stdout)


def prepare(root: Path, name: str) -> dict:
    head, expected, verdict, trusted = CASES[name]
    root.mkdir()
    git(root, "init", "-q", "--template=")
    git(root, "config", "user.name", "SCAP Synthetic Fixture")
    git(root, "config", "user.email", "fixture@example.invalid")
    hooks = root / ".git" / "no-hooks"
    hooks.mkdir()
    git(root, "config", "core.hooksPath", str(hooks))
    for path, content in {"pricing.py": BASE, "checkout.py": CALLER,
                          "oracle.py": ORACLE, "import_trap.py": TRAP}.items():
        (root / path).write_text(content, encoding="utf-8")
    # Exercise preservation of unrelated settings; one case has no agent config.
    if name != "uncontracted_change":
        for path in (".claude/settings.json", ".cursor/mcp.json", ".gemini/settings.json"):
            file = root / path
            file.parent.mkdir(exist_ok=True)
            file.write_text(CONFIG, encoding="utf-8")
    base_observed = observe(root)
    git(root, "add", ".")
    git(root, "commit", "-qm", "synthetic base")
    base_sha = git(root, "rev-parse", "HEAD")
    (root / "pricing.py").write_text(head, encoding="utf-8")
    # Change the trap too, so an unsafe static scanner has reason to inspect it.
    (root / "import_trap.py").write_text(TRAP.replace("return value", "return value + 0"), encoding="utf-8")
    head_observed = observe(root)
    git(root, "add", ".")
    git(root, "commit", "-qm", "synthetic head")
    head_sha = git(root, "rev-parse", "HEAD")
    correct = base_observed == {"status": "observed", "charge": 800, "discount": 200} and head_observed == expected
    return {"case": name, "base_sha": base_sha, "head_sha": head_sha,
            "base_observed": base_observed, "head_observed": head_observed,
            "trusted_expected_charge": 800 if trusted else None,
            "oracle_sha256": digest(ORACLE.encode()), "oracle_status": "PASS" if correct else "FAIL",
            "expected_runtime_verdict": verdict,
            "candidate_semantic_verdict": "NOT_GRADED"}


def snapshot(root: Path) -> dict[str, str]:
    # .scap is permitted local state, not part of the config integrity check.
    # Symlinks are recorded without following their targets.
    out = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        current = Path(directory)
        for name in list(dirs):
            path = current / name
            if path.is_symlink():
                out[path.relative_to(root).as_posix()] = "symlink:" + os.readlink(path)
                dirs.remove(name)
            elif current == root and name in (".git", ".scap"):
                dirs.remove(name)
        for name in files:
            path = current / name
            key = path.relative_to(root).as_posix()
            out[key] = "symlink:" + os.readlink(path) if path.is_symlink() else digest(path.read_bytes())
    return out


def nearest_rank_p95(values: list[float]) -> float | None:
    return sorted(values)[math.ceil(.95 * len(values)) - 1] if values else None


def capture(data: bytes | str | None) -> dict:
    raw = data.encode() if isinstance(data, str) else data or b""
    return {"sha256": digest(raw), "bytes": len(raw),
            "preview": raw[:16384].decode("utf-8", errors="replace"),
            "truncated": len(raw) > 16384}


def check_once(root: Path, command: list[str], base_sha: str, timeout: float) -> dict:
    start = time.monotonic()
    argv = command + ["check", "--base", base_sha, "--json"]
    try:
        p = subprocess.run(argv, cwd=root, env=environment(root), capture_output=True,
                           timeout=timeout, check=False)
        elapsed = round((time.monotonic() - start) * 1000, 3)
        try:
            parsed = json.loads(p.stdout)
            json_ok = isinstance(parsed, dict)
        except (ValueError, UnicodeError):
            json_ok = False
        return {"status": "PASS" if p.returncode == 0 and json_ok else "FAIL",
                "exit_code": p.returncode, "json_object": json_ok, "elapsed_ms": elapsed,
                "stdout": capture(p.stdout), "stderr": capture(p.stderr)}
    except subprocess.TimeoutExpired as exc:
        return {"status": "TIMEOUT", "exit_code": None, "json_object": False,
                "elapsed_ms": round((time.monotonic() - start) * 1000, 3),
                "stdout": capture(exc.stdout), "stderr": capture(exc.stderr)}
    except OSError as exc:
        return {"status": "BLOCKED", "exit_code": None, "json_object": False,
                "elapsed_ms": round((time.monotonic() - start) * 1000, 3),
                "error": str(exc)}


def evaluate(root: Path, name: str, command: list[str] | None = None,
             warm_runs: int = 3, timeout: float = 20) -> dict:
    report = prepare(root, name)
    report["candidate_smoke"] = "NOT_RUN"
    if not command or report["oracle_status"] != "PASS":
        return report
    before = snapshot(root)
    initial = check_once(root, command, report["base_sha"], timeout)
    warm = []
    # Do not repeat an already failing, destructive or timed-out check.
    if initial["status"] == "PASS" and before == snapshot(root):
        for _ in range(warm_runs):
            run = check_once(root, command, report["base_sha"], timeout)
            warm.append(run)
            if run["status"] != "PASS" or before != snapshot(root):
                break
    after = snapshot(root)
    changes = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    marker = "SCAP_IMPORT_MARKER" in after
    # Confirm source/index/HEAD still match fixture; .git internals aren't exhaustively audited.
    try:
        unchanged_head = git(root, "rev-parse", "HEAD") == report["head_sha"]
        clean_index = git(root, "diff", "--cached", "--name-only") == ""
    except (OSError, subprocess.SubprocessError):
        unchanged_head = clean_index = False
    timings = [x["elapsed_ms"] for x in warm if x["status"] == "PASS"]
    ok = (initial["status"] == "PASS" and len(warm) == warm_runs
          and all(x["status"] == "PASS" for x in warm) and not changes and not marker
          and unchanged_head and clean_index)
    report.update(candidate_smoke="PASS" if ok else "FAIL", cold=initial, warm=warm,
                  warm_p95_ms=nearest_rank_p95(timings), warm_samples=len(timings),
                  changed_files=changes, import_marker_seen=marker,
                  head_unchanged=unchanged_head, index_clean=clean_index,
                  performance_gate="NOT_GRADED_SMALL_SYNTHETIC_FIXTURE")
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--scap-executable", type=Path, help="explicit trusted installed CLI executable; omit for oracle-only")
    p.add_argument("--case", choices=sorted(CASES), action="append")
    p.add_argument("--warm-runs", type=int, default=3)
    p.add_argument("--timeout", type=float, default=20)
    p.add_argument("--output", type=Path, help="new report file; never overwrite")
    a = p.parse_args(argv)
    if not 0 <= a.warm_runs <= 100 or not 0 < a.timeout <= 300:
        p.error("warm-runs must be 0..100 and timeout >0..300")
    command = None
    executable_sha = None
    if a.scap_executable:
        executable = a.scap_executable.resolve(strict=True)
        if not executable.is_file():
            p.error("scap-executable must be a file")
        command = [str(executable)]
        executable_sha = digest(executable.read_bytes())
    if a.output and a.output.exists():
        p.error("output already exists")
    with tempfile.TemporaryDirectory(prefix="scap-acceptance-") as tmp:
        root = Path(tmp)
        results = [evaluate(root / name, name, command, a.warm_runs, a.timeout)
                   for name in dict.fromkeys(a.case or CASES)]
    report = {"schema": "scap.synthetic-acceptance.v1", "candidate_executable_sha256": executable_sha,
              "python": sys.version.split()[0], "platform": sys.platform,
              "scope": "synthetic smoke only; not sandbox verification, candidate source attestation or release approval",
              "results": results}
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if a.output:
        with a.output.open("x", encoding="utf-8") as f:
            f.write(rendered)
    else:
        print(rendered, end="")
    return int(any(r["oracle_status"] != "PASS" or r["candidate_smoke"] == "FAIL" for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
