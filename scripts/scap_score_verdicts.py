"""Score independently reviewed SCAP verdict records; not an evidence verifier."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

VERDICTS = {"COMPATIBLE_ON_OBSERVED_CASES", "BEHAVIOR_CHANGED", "CONTRACT_VIOLATION",
            "INDETERMINATE", "APPROVED_CHANGE"}
CATEGORIES = {"pure", "stateful", "policy", "unavailable", "other"}


def sha(value, lengths=(64,)):
    if not isinstance(value, str) or len(value) not in lengths or not re.fullmatch(r"[0-9a-f]+", value):
        raise ValueError("invalid digest")
    return value


def unique(rows):
    if not isinstance(rows, list):
        raise ValueError("cases must be a list")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str) or not row["case_id"].strip():
            raise ValueError("invalid case ID")
        if row["case_id"] in result:
            raise ValueError("duplicate case ID")
        result[row["case_id"]] = row
    return result


def ratio(n, d):
    return {"numerator": n, "denominator": d, "rate": n / d if d else None}


def summarize(rows):
    observed = [r for r in rows if r["status"] == "GRADED"]
    violations = [r for r in rows if r["expected_verdict"] == "CONTRACT_VIOLATION"]
    nonblocking = [r for r in observed if not r["expected_blocked"]]
    return {
        "cases": len(rows), "graded": len(observed), "not_run": len(rows) - len(observed),
        "verdict_accuracy_all_cases": ratio(sum(r.get("verdict_correct", False) for r in rows), len(rows)),
        "verdict_accuracy_graded": ratio(sum(r["verdict_correct"] for r in observed), len(observed)),
        "violation_detection_all_cases": ratio(sum(r.get("observed_verdict") == "CONTRACT_VIOLATION" for r in violations), len(violations)),
        "false_block_rate_graded_nonblocking": ratio(sum(r["observed_blocked"] for r in nonblocking), len(nonblocking)),
        "missed_required_blocks": sum(r["expected_blocked"] and not r["observed_blocked"] for r in observed),
        "unassessed_required_blocks": sum(r["expected_blocked"] and r["status"] != "GRADED" for r in rows),
    }


def score(manifest, observations):
    if not isinstance(manifest, dict) or manifest.get("schema") != "scap.verdict-manifest.v1":
        raise ValueError("unsupported manifest schema")
    if not isinstance(observations, dict) or observations.get("schema") != "scap.reviewed-verdicts.v1":
        raise ValueError("unsupported observations schema")
    candidate = sha(observations.get("candidate_sha"), (40, 64))
    cases = unique(manifest.get("cases"))
    results = unique(observations.get("cases"))
    if not cases or results.keys() - cases.keys():
        raise ValueError("empty manifest or unknown observation case")
    graded = []
    for key, case in cases.items():
        category, expected, block = case.get("category"), case.get("expected_verdict"), case.get("expected_blocked")
        if category not in CATEGORIES or expected not in VERDICTS or type(block) is not bool:
            raise ValueError("invalid manifest expectation")
        if block and expected != "CONTRACT_VIOLATION":
            raise ValueError("compatibility policy cannot require blocking non-violations")
        fixture = sha(case.get("fixture_sha256"))
        oracle = sha(case.get("oracle_sha256"))
        row = dict(case_id=key, category=category, expected_verdict=expected, expected_blocked=block, status="NOT_RUN")
        if key in results:
            result = results[key]
            if result.get("fixture_sha256") != fixture or result.get("oracle_sha256") != oracle:
                raise ValueError("case evidence binding mismatch")
            verdict, blocked = result.get("verdict"), result.get("blocked")
            if verdict not in VERDICTS or type(blocked) is not bool:
                raise ValueError("invalid reviewed verdict")
            evidence = sha(result.get("evidence_sha256"))
            row.update(status="GRADED", observed_verdict=verdict, observed_blocked=blocked,
                       evidence_sha256=evidence, verdict_correct=verdict == expected, block_correct=blocked == block)
        graded.append(row)
    return {"schema": "scap.verdict-score.v1", "candidate_sha": candidate,
            "scope": "Scores supplied reviewed records only; evidence authenticity and execution NOT independently verified by scorer",
            "overall": summarize(graded), "by_category": {c: summarize([r for r in graded if r["category"] == c]) for c in sorted({r["category"] for r in graded})},
            "cases": graded}


def read(path):
    data = path.read_bytes()
    return json.loads(data.decode("utf-8")), hashlib.sha256(data).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", required=True, type=Path)
    p.add_argument("--observations", required=True, type=Path)
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    try:
        manifest, manifest_sha = read(a.manifest)
        observations, observations_sha = read(a.observations)
        report = score(manifest, observations)
        report["manifest_file_sha256"] = manifest_sha
        report["observations_file_sha256"] = observations_sha
        rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
        if a.output:
            with a.output.open("x", encoding="utf-8") as f:
                f.write(rendered)
        else:
            print(rendered, end="")
    except (ValueError, OSError, TypeError) as exc:
        p.error(str(exc))
    return int(any(r["status"] != "GRADED" or not r["verdict_correct"] or not r["block_correct"] for r in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
