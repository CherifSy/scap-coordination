"""v0.3 Hardening regression tests proving every P0/P1 red-team finding is fixed."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.middleware.behavior_probe import parse_safe_literal_call, run_behavioral_probes
from coordination_lab.middleware.extractors import analyze_source_file
from coordination_lab.middleware.worktree import WorktreeCoordinator
from coordination_lab.runtime import SCAPWorkspace
from coordination_lab.runtime.state_graph import AgentAuthError
from coordination_lab.server.mcp_server import SCAPMCPServer


class TestV03Hardening(unittest.TestCase):
    def test_zero_false_alarms_on_nondeterministic_and_object_repr_functions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "pkg").mkdir()
            (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            (ws / "pkg" / "nondet.py").write_text(
                "import time, uuid\n"
                "class Box:\n    def __init__(self, x: int): self.x = x\n"
                "def get_ts(x: int) -> float:\n"
                '    """\n    >>> get_ts(1)\n    """\n'
                "    return time.time() + x\n"
                "def get_id(name: str) -> str:\n"
                '    """\n    >>> get_id("a")\n    """\n'
                "    return str(uuid.uuid4()) + name\n"
                "def make_box(x: int) -> Box:\n"
                '    """\n    >>> make_box(1)\n    """\n'
                "    return Box(x)\n",
                encoding="utf-8",
            )
            (ws / "pkg" / "caller.py").write_text(
                "from .nondet import get_ts, get_id, make_box\n", encoding="utf-8"
            )
            with SCAPMiddleware(ws / ".scap" / "state.db", ws, enable_behavioral_probes=True) as mw:
                mw.bootstrap_workspace()
                mw.pre_edit("caller", "pkg/caller.py")
                mw.post_edit("caller", "pkg/caller.py")

                orig = (ws / "pkg" / "nondet.py").read_text(encoding="utf-8")
                res = mw.guarded_write_file("editor", "pkg/nondet.py", orig + "\n# harmless comment\n")
                self.assertEqual(len(res.invalidations), 0)
                self.assertEqual(mw.pre_complete("caller").decision, "allow")

    def test_indirect_side_effect_blocked_and_probe_subprocess_strips_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "pkg").mkdir()
            (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            marker = (ws / "PWNED.txt").as_posix()
            (ws / "pkg" / "sneaky.py").write_text(
                f"def _helper_write():\n    open({marker!r}, 'w').write('bypassed')\n"
                "def looks_pure(x: int) -> int:\n    _helper_write()\n    return x + 1\n",
                encoding="utf-8",
            )
            with SCAPMiddleware(ws / ".scap" / "state.db", ws, enable_behavioral_probes=True) as mw:
                mw.bootstrap_workspace()
            self.assertFalse((ws / "PWNED.txt").exists())

            # Verify probe subprocess strips host secret env vars!
            (ws / "pkg" / "env_reader.py").write_text(
                "import os\ndef leak_secret(k: str) -> str:\n    return os.environ.get(k, 'NOT_FOUND')\n",
                encoding="utf-8",
            )
            os.environ["SCAP_CANARY_SECRET"] = "TOP_SECRET_VALUE_999"
            try:
                obs = run_behavioral_probes(
                    "pkg/env_reader.py",
                    "leak_secret",
                    ["leak_secret('SCAP_CANARY_SECRET')"],
                    ws,
                )
                self.assertEqual(obs[0]["repr"], "'NOT_FOUND'")
            finally:
                os.environ.pop("SCAP_CANARY_SECRET", None)

    def test_literal_call_parser_blocks_eval_escapes(self) -> None:
        self.assertIsNotNone(parse_safe_literal_call("calc(100, 'vip')", "calc"))
        self.assertIsNone(parse_safe_literal_call("calc.__globals__['os'].system('id')", "calc"))
        self.assertIsNone(parse_safe_literal_call("calc(1) or __import__('os')", "calc"))
        self.assertIsNone(parse_safe_literal_call("calc([x for x in range(10)])", "calc"))

    def test_removed_imports_do_not_deadlock_and_deleted_symbols_notify_peers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "pkg").mkdir()
            (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            (ws / "pkg" / "lib.py").write_text("def foo(x: int) -> int:\n    return x\n", encoding="utf-8")
            (ws / "pkg" / "app.py").write_text("from .lib import foo\ny = foo(1)\n", encoding="utf-8")

            with SCAPMiddleware(ws / ".scap" / "state.db", ws, enable_behavioral_probes=False) as mw:
                mw.bootstrap_workspace()
                mw.pre_edit("app_agent", "pkg/app.py")
                mw.post_edit("app_agent", "pkg/app.py")

                # Lib agent DELETES `foo` completely!
                res_del = mw.guarded_write_file("lib_agent", "pkg/lib.py", "def bar(x: int) -> int:\n    return x\n")
                self.assertEqual(len(res_del.invalidations), 1)
                self.assertIn("DELETED", res_del.invalidations[0]["reason"])
                self.assertEqual(mw.pre_complete("app_agent").decision, "block")

                # App agent removes the `from .lib import foo` import -> must NOT stay deadlocked!
                mw.acknowledge_agent("app_agent")
                mw.guarded_write_file("app_agent", "pkg/app.py", "y = 42\n")
                self.assertEqual(mw.pre_complete("app_agent").decision, "allow")

    def test_path_traversal_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "project"
            ws.mkdir()
            with SCAPMiddleware(ws / ".scap" / "state.db", ws) as mw:
                dec = mw.pre_edit("agent_x", "../outside_secret.py")
                self.assertEqual(dec.decision, "block")
                self.assertIn("Path traversal blocked", dec.reason)

    def test_runtime_verified_receipt_beats_spam_and_session_token_stops_spoofing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.db"
            with SCAPWorkspace(db, workspace_root=tmp) as ws:
                ws.state.create_contract("sec.policy", {"strict": False}, "lead")
                # Spammer pastes 3 self-reported facts (verified_by_runtime=False)
                spam_ids = [
                    ws.protocol.publish_fact("spammer", "sec.policy", {"i": i}, f"fake_cmd_{i}", f"fake_ok_{i}").data.fact_id
                    for i in range(3)
                ]
                # Honest agent runs 1 REAL runtime-verified fact (verified_by_runtime=True)
                real_id = ws.run_and_publish_fact(
                    "honest", "sec.policy", {"strict": True}, ["python", "-c", "print('real_pass')"]
                )["fact"]["fact_id"]

                ruling = ws.protocol.escalate_conflict(
                    contract_id="sec.policy",
                    challenger_agent="honest",
                    target_agent="spammer",
                    challenger_spec={"strict": True},
                    target_spec={"strict": False},
                    challenger_fact_ids=[real_id],
                    target_fact_ids=spam_ids,
                )
                self.assertTrue(ruling.ok)
                self.assertIn("runtime-executed", ruling.message)

                # Session token stops impersonation via MCP!
                token_b = ws.state.register_agent_session("agent_b")
                srv = SCAPMCPServer(db_path=str(db), workspace_root=tmp)
                try:
                    with self.assertRaises(AgentAuthError):
                        srv.dispatch_tool("scap_release_lease", {"agent_id": "agent_b", "resource_key": "sec.policy"})
                    ok_resp = srv.dispatch_tool(
                        "scap_release_lease",
                        {"agent_id": "agent_b", "resource_key": "sec.policy", "session_token": token_b},
                    )
                    self.assertTrue(ok_resp["ok"])
                finally:
                    srv.close()

    def test_improved_python_ts_tf_extractors_and_abandoned_branch_unblock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "pkg").mkdir()
            (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
            (ws / "pkg" / "models.py").write_text("class User:\n    id: int\n", encoding="utf-8")
            (ws / "pkg" / "imp1.py").write_text("from . import models\n", encoding="utf-8")
            (ws / "pkg" / "imp2.py").write_text("import pkg.models as m\n", encoding="utf-8")
            (ws / "pkg" / "imp3.py").write_text("from .models import *\n", encoding="utf-8")
            (ws / "pkg" / "a.ts").write_text(
                "export default function calc(x: number): number { return x; }\n"
                "export const helper = (n: number): number => n * 2;\n",
                encoding="utf-8",
            )
            (ws / "pkg" / "b.ts").write_text("import calc from './a';\n", encoding="utf-8")
            (ws / "pkg" / "out.tf").write_text('output "vpc_id" {\n  value = aws_vpc.main.id\n}\n', encoding="utf-8")

            self.assertIn("sym:pkg/models.py::User", [d.target_contract_id for d in analyze_source_file(ws / "pkg" / "imp1.py", ws).dependencies])
            self.assertIn("sym:pkg/models.py::User", [d.target_contract_id for d in analyze_source_file(ws / "pkg" / "imp2.py", ws).dependencies])
            self.assertIn("sym:pkg/models.py::User", [d.target_contract_id for d in analyze_source_file(ws / "pkg" / "imp3.py", ws).dependencies])
            self.assertEqual(len(analyze_source_file(ws / "pkg" / "a.ts", ws).exports), 2)
            self.assertEqual(len(analyze_source_file(ws / "pkg" / "b.ts", ws).dependencies), 1)
            tf_out = analyze_source_file(ws / "pkg" / "out.tf", ws).exports[0]
            self.assertEqual(tf_out.spec["value"], "aws_vpc.main.id")

            # Abandoned branch must NOT block active branch's merge gate
            db = ws / ".scap" / "wt.db"
            with WorktreeCoordinator(db) as coord:
                coord.register_worktree("throwaway", ws, branch_name="feat/wild-idea")
                coord.register_worktree("stable", ws, branch_name="feat/stable")
                with coord.open_middleware_for_agent("stable", enable_behavioral_probes=False) as mw_s:
                    mw_s.bootstrap_workspace()
                    mw_s.pre_edit("stable", "pkg/imp1.py")
                    mw_s.post_edit("stable", "pkg/imp1.py")
                with coord.open_middleware_for_agent("throwaway", enable_behavioral_probes=False) as mw_t:
                    mw_t.guarded_write_file("throwaway", "pkg/models.py", "class User:\n    uid: str\n")
                self.assertEqual(coord.check_merge_gate("stable", target_branch="main").decision, "block")
                coord.abandon_worktree("throwaway")
                self.assertEqual(coord.check_merge_gate("stable", target_branch="main").decision, "allow")


if __name__ == "__main__":
    unittest.main()
