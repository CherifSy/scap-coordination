"""Universal Harness Hook CLI for SCAP Middleware (Claude Code / Antigravity / Git / Guarded Tools).

Supports two modes:
1. Subcommand mode (for scripts, git pre-commit, or guarded agent edits):
   - `bootstrap`
   - `pre-edit --agent A --file path/to/file.py`
   - `post-edit --agent A --file path/to/file.py`
   - `pre-complete --agent A`
   - `guarded-write --agent A --file path/to/file.py --content-file tmp.py`
2. Standard Agent Harness Hook JSON stdin mode (`harness-hook --event PreToolUse|PostToolUse|Stop --agent A`):
   Reads JSON payload from stdin, runs SCAPMiddleware automatically, prints JSON decision,
   and exits `0` (allow) or `2` (block with structured feedback to the agent).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .hooks import HookDecision, SCAPMiddleware


def _emit(dec: HookDecision) -> int:
    print(json.dumps(dec.to_dict(), indent=2, sort_keys=True))
    return 0 if dec.decision == "allow" else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scap-hook", description="Automatic SCAP middleware hook CLI")
    parser.add_argument("--db", required=True, help="Path to shared SQLite WAL state DB")
    parser.add_argument("--workspace", required=True, help="Workspace root directory")
    parser.add_argument("--episode", default="middleware_session")
    parser.add_argument(
        "--enable-probes",
        action="store_true",
        help="Opt-in: execute literal behavioral probes in a secret-stripped isolated subprocess",
    )
    parser.add_argument(
        "--no-probes",
        action="store_true",
        help="Static AST/TS/JSON-Schema/Terraform extraction only (default in v0.3)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("bootstrap", help="Auto-index all multi-language contracts in workspace")

    p_pre = sub.add_parser("pre-edit", help="Run pre-edit lease & invalidation gate")
    p_pre.add_argument("--agent", required=True)
    p_pre.add_argument("--file", required=True)

    p_post = sub.add_parser("post-edit", help="Run post-edit contract diff detector & broadcast invalidations")
    p_post.add_argument("--agent", required=True)
    p_post.add_argument("--file", required=True)
    p_post.add_argument("--keep-lease", action="store_true")

    p_stop = sub.add_parser("pre-complete", help="Stop/Done gate: block if any dependency is stale or leased")
    p_stop.add_argument("--agent", required=True)

    p_ack = sub.add_parser("ack", help="Explicitly acknowledge backwards-compatible upstream changes")
    p_ack.add_argument("--agent", required=True)

    p_gw = sub.add_parser("guarded-write", help="Atomically run pre-edit -> write file -> post-edit")
    p_gw.add_argument("--agent", required=True)
    p_gw.add_argument("--file", required=True)
    p_gw.add_argument("--content-file", required=True, help="Path to file containing new contents (or '-' for stdin)")

    p_hh = sub.add_parser("harness-hook", help="Claude Code / Antigravity JSON stdin hook adapter")
    p_hh.add_argument("--event", choices=["PreToolUse", "PostToolUse", "Stop"], required=True)
    p_hh.add_argument("--agent", required=True)

    args = parser.parse_args(argv)

    with SCAPMiddleware(
        db_path=args.db,
        workspace_root=args.workspace,
        episode_id=args.episode,
        enable_behavioral_probes=bool(args.enable_probes and not args.no_probes),
    ) as mw:
        if args.cmd == "bootstrap":
            seeded = mw.bootstrap_workspace()
            print(json.dumps({"ok": True, "seeded_contracts": len(seeded), "contracts": seeded}, indent=2, sort_keys=True))
            return 0

        if args.cmd == "pre-edit":
            return _emit(mw.pre_edit(args.agent, args.file))

        if args.cmd == "post-edit":
            return _emit(mw.post_edit(args.agent, args.file, release_lease=not args.keep_lease))

        if args.cmd == "pre-complete":
            return _emit(mw.pre_complete(args.agent))

        if args.cmd == "ack":
            return _emit(mw.acknowledge_agent(args.agent))

        if args.cmd == "guarded-write":
            if args.content_file == "-":
                content = sys.stdin.read()
            else:
                content = Path(args.content_file).read_text(encoding="utf-8")
            return _emit(mw.guarded_write_file(args.agent, args.file, content))

        if args.cmd == "harness-hook":
            raw = sys.stdin.read().strip()
            payload = json.loads(raw) if raw else {}
            tool_input = payload.get("tool_input") or payload.get("input") or {}
            target_file = tool_input.get("file_path") or tool_input.get("Path") or tool_input.get("path")
            if args.event == "Stop":
                return _emit(mw.pre_complete(args.agent))
            if not target_file:
                return _emit(HookDecision(decision="allow", reason="No file path in tool payload."))
            if args.event == "PreToolUse":
                return _emit(mw.pre_edit(args.agent, target_file))
            if args.event == "PostToolUse":
                return _emit(mw.post_edit(args.agent, target_file))

    return 1


if __name__ == "__main__":
    sys.exit(main())
