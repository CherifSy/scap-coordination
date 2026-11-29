"""One-command config generator for wiring SCAP hooks & MCP into real developer repos."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any


def generate_claude_hooks_config(db_path: str, workspace_root: str, agent_id_env: str = "SCAP_AGENT_ID") -> dict[str, Any]:
    """Generate cross-platform `.claude/settings.local.json` hook config (Windows + macOS + Linux safe).

    Uses Python's `os.environ.get` + PID fallback instead of POSIX-only `${VAR:-default}` and
    JSON-encodes paths to eliminate shell-quoting injection bugs.
    """
    def _hook_cmd(event: str) -> str:
        code = (
            "import os,sys; "
            "from coordination_lab.middleware.hook_cli import main; "
            f"aid=os.environ.get({agent_id_env!r}) or f'agent_{{os.getppid()}}'; "
            f"sys.exit(main(['--db',{db_path!r},'--workspace',{workspace_root!r},"
            f"'harness-hook','--event',{event!r},'--agent',aid]))"
        )
        return f'python -c "{code}"'

    return {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Edit|Write|MultiEdit",
                    "hooks": [{"type": "command", "command": _hook_cmd("PreToolUse")}],
                }
            ],
            "PostToolUse": [
                {
                    "matcher": "Edit|Write|MultiEdit",
                    "hooks": [{"type": "command", "command": _hook_cmd("PostToolUse")}],
                }
            ],
            "Stop": [
                {
                    "hooks": [{"type": "command", "command": _hook_cmd("Stop")}],
                }
            ],
        }
    }


def generate_mcp_config(db_path: str, workspace_root: str) -> dict[str, Any]:
    return {
        "mcpServers": {
            "scap-coordination": {
                "command": sys.executable,
                "args": [
                    "-m",
                    "coordination_lab.server.mcp_server",
                    "--db",
                    db_path,
                    "--workspace",
                    workspace_root,
                ],
            }
        }
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate SCAP hook & MCP configs for a target workspace")
    parser.add_argument("--workspace", required=True, help="Target repository directory")
    parser.add_argument("--db", default=None, help="Shared SQLite DB path (default: <workspace>/.scap/state.db)")
    parser.add_argument("--write", action="store_true", help="Write generated JSON configs into <workspace>/.scap/")
    args = parser.parse_args(argv)

    ws = Path(args.workspace).resolve()
    db = str(Path(args.db).resolve()) if args.db else str(ws / ".scap" / "state.db")

    bundle = {
        "claude_hooks": generate_claude_hooks_config(db, str(ws)),
        "mcp_config": generate_mcp_config(db, str(ws)),
    }
    if args.write:
        out_dir = ws / ".scap"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "claude_hooks.json").write_text(json.dumps(bundle["claude_hooks"], indent=2), encoding="utf-8")
        (out_dir / "mcp_config.json").write_text(json.dumps(bundle["mcp_config"], indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, "written_dir": str(out_dir)}, indent=2))
    else:
        print(json.dumps(bundle, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
