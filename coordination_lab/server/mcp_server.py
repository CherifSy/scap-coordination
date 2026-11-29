"""Zero-dependency MCP (Model Context Protocol) stdio server for SCAP coordination.

Allows any real MCP-compatible AI agent (Antigravity, Claude Code, Cursor, Gemini CLI)
to connect to a shared `.scap/state.db` SQLite WAL database and coordinate via:
- Versioned contracts + CAS commits + deterministic invalidations
- Exclusive / read resource leases
- Evidence-hashed VerifiedFacts and DeadEnds
- Tier-A deterministic validation and Tier-B context-isolated arbitration
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from coordination_lab.runtime import ContractDelta, LeaseMode, SCAPWorkspace

PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "scap_create_contract",
        "description": "Register a new shared versioned contract (v1) in the live StateGraph.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "contract_id": {"type": "string"},
                "spec": {"type": "object"},
                "validator_name": {"type": "string"},
            },
            "required": ["agent_id", "contract_id", "spec"],
        },
    },
    {
        "name": "scap_sync_agent",
        "description": "Check for invalidated assumptions and fetch latest contracts, active leases, verified facts, and dead ends.",
        "inputSchema": {
            "type": "object",
            "properties": {"agent_id": {"type": "string"}},
            "required": ["agent_id"],
        },
    },
    {
        "name": "scap_claim_lease",
        "description": "Acquire an exclusive or shared read lease on a file or contract before modifying it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "resource_key": {"type": "string"},
                "mode": {"type": "string", "enum": ["exclusive", "read"]},
                "ttl_seconds": {"type": "number"},
            },
            "required": ["agent_id", "resource_key"],
        },
    },
    {
        "name": "scap_release_lease",
        "description": "Release a held lease on a file or contract.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "resource_key": {"type": "string"},
            },
            "required": ["agent_id", "resource_key"],
        },
    },
    {
        "name": "scap_declare_assumption",
        "description": "Subscribe to a specific contract version so you are automatically interrupted if it changes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "contract_id": {"type": "string"},
                "expected_version": {"type": "integer"},
                "premise": {"type": "string"},
            },
            "required": ["agent_id", "contract_id", "expected_version", "premise"],
        },
    },
    {
        "name": "scap_publish_fact",
        "description": "Publish an evidence-backed VerifiedFact (requires non-empty command and output).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "subject": {"type": "string"},
                "claim": {"type": "object"},
                "evidence_command": {"type": "string"},
                "evidence_output": {"type": "string"},
            },
            "required": ["agent_id", "subject", "claim", "evidence_command", "evidence_output"],
        },
    },
    {
        "name": "scap_publish_dead_end",
        "description": "Broadcast a falsified hypothesis so peer agents do not repeat failed work.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "scope": {"type": "string"},
                "hypothesis_key": {"type": "string"},
                "falsifying_evidence": {"type": "string"},
            },
            "required": ["agent_id", "scope", "hypothesis_key", "falsifying_evidence"],
        },
    },
    {
        "name": "scap_commit_contract_delta",
        "description": "Atomically update a shared contract via CAS + Arbiter, deterministically invalidating subscribed peers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "contract_id": {"type": "string"},
                "expected_version": {"type": "integer"},
                "proposed_spec": {"type": "object"},
                "rationale": {"type": "string"},
                "evidence_fact_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["agent_id", "contract_id", "expected_version", "proposed_spec", "rationale"],
        },
    },
    {
        "name": "scap_status",
        "description": "Return a live snapshot of all contracts, leases, verified facts, dead ends, and invalidation events.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class SCAPMCPServer:
    """Stateless JSON-RPC 2.0 handler backed by a shared multi-process SCAPWorkspace."""

    def __init__(self, db_path: str, workspace_root: str = ".", episode_id: str = "mcp_session") -> None:
        self.ws = SCAPWorkspace(db_path=db_path, workspace_root=workspace_root, episode_id=episode_id)

    def close(self) -> None:
        self.ws.close()

    def dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        # Enforce optional agent session authentication whenever registered
        if "agent_id" in args:
            self.ws.state.verify_agent_session(args["agent_id"], args.get("session_token"))

        if name == "scap_create_contract":
            existing = self.ws.state.get_contract(args["contract_id"])
            if existing is not None:
                return {"ok": True, "already_exists": True, "contract": existing.to_dict()}
            c = self.ws.state.create_contract(
                args["contract_id"],
                args["spec"],
                owner_agent=args["agent_id"],
                validator_name=args.get("validator_name", ""),
            )
            return {"ok": True, "contract": c.to_dict()}

        if name == "scap_sync_agent":
            agent_id = args["agent_id"]
            events = self.ws.protocol.sync_agent(agent_id)
            return {
                "ok": True,
                "agent_id": agent_id,
                "invalidations": [e.to_dict() for e in events],
                "contracts": [c.to_dict() for c in self.ws.state.list_contracts()],
                "active_leases": [l.to_dict() for l in self.ws.state.list_active_leases()],
                "verified_facts": [f.to_dict() for f in self.ws.diff_bus.get_facts()],
                "dead_ends": [d.to_dict() for d in self.ws.diff_bus.list_dead_ends()],
            }

        if name == "scap_claim_lease":
            res = self.ws.protocol.claim_lease(
                args["agent_id"],
                args["resource_key"],
                mode=LeaseMode(args.get("mode", "exclusive")),
                ttl_seconds=float(args.get("ttl_seconds", 120.0)),
            )
            return {"ok": res.ok, "message": res.message, "lease": res.data.to_dict() if res.data else None}

        if name == "scap_release_lease":
            self.ws.protocol.release_lease(args["agent_id"], args["resource_key"])
            return {"ok": True, "released": args["resource_key"]}

        if name == "scap_declare_assumption":
            res = self.ws.protocol.declare_assumption(
                args["agent_id"],
                args["contract_id"],
                int(args["expected_version"]),
                args["premise"],
            )
            return {"ok": res.ok, "message": res.message, "assumption": res.data.to_dict() if res.data else None}

        if name == "scap_publish_fact":
            res = self.ws.protocol.publish_fact(
                args["agent_id"],
                args["subject"],
                args["claim"],
                args["evidence_command"],
                args["evidence_output"],
            )
            return {"ok": res.ok, "message": res.message, "fact": res.data.to_dict() if res.data else None}

        if name == "scap_publish_dead_end":
            res = self.ws.protocol.publish_dead_end(
                args["agent_id"],
                args["scope"],
                args["hypothesis_key"],
                args["falsifying_evidence"],
            )
            return {"ok": res.ok, "dead_end": res.data.to_dict() if res.data else None}

        if name == "scap_commit_contract_delta":
            res = self.ws.protocol.commit_contract_delta(
                ContractDelta(
                    contract_id=args["contract_id"],
                    expected_version=int(args["expected_version"]),
                    proposed_spec=args["proposed_spec"],
                    author_agent=args["agent_id"],
                    rationale=args["rationale"],
                    evidence_fact_ids=tuple(args.get("evidence_fact_ids", [])),
                )
            )
            return {
                "ok": res.ok,
                "message": res.message,
                "contract": res.data.to_dict() if res.data else None,
                "ruling": res.ruling.to_dict() if res.ruling else None,
                "invalidations": [e.to_dict() for e in res.invalidations],
            }

        if name == "scap_status":
            return self.ws.status_snapshot()

        raise KeyError(f"Unknown MCP tool '{name}'")

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method = req.get("method", "")
        req_id = req.get("id")
        params = req.get("params") or {}

        # Notifications have no id and expect no reply
        if req_id is None and method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "scap-coordination-server", "version": "0.2.0"},
                    },
                }
            if method == "tools/list":
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": TOOL_DEFINITIONS},
                }
            if method == "tools/call":
                tool_name = params["name"]
                tool_args = params.get("arguments") or {}
                payload = self.dispatch_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, indent=2, sort_keys=True)}],
                        "isError": not payload.get("ok", True),
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc)},
            }

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                req = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
                continue
            resp = self.handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SCAP MCP coordination server over stdio")
    parser.add_argument("--db", required=True, help="Path to shared SQLite WAL database")
    parser.add_argument("--workspace", default=".", help="Workspace root")
    parser.add_argument("--episode", default="mcp_session", help="Episode ID")
    args = parser.parse_args()

    srv = SCAPMCPServer(db_path=args.db, workspace_root=args.workspace, episode_id=args.episode)
    try:
        srv.serve_stdio()
    finally:
        srv.close()


if __name__ == "__main__":
    main()
