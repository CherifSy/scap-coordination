"""Real Git worktree cross-branch merge gate tests & live `scap-ui` HTTP dashboard tests."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from coordination_lab.middleware.worktree import WorktreeCoordinator
from coordination_lab.real_tasks.pricing_service_template import create_pricing_service_workspace
from coordination_lab.runtime import LeaseMode, SCAPWorkspace
from coordination_lab.web_ui import create_scap_ui_server, seed_live_demo_db


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        shell=False,
        capture_output=True,
        text=True,
        check=True,
    )


class TestWorktreeAndWebUI(unittest.TestCase):
    def test_cross_branch_git_worktree_catches_zero_text_conflict_behavioral_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            create_pricing_service_workspace(repo / "pricing_service")

            # Initialize a real Git repo on `main`
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Test Bot")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "add", "pricing_service")
            _git(repo, "commit", "-m", "initial v1 pricing service")

            # Create two separate real Git worktrees on independent branches
            wt_pricing = root / "wt_pricing"
            wt_checkout = root / "wt_checkout"
            _git(repo, "worktree", "add", "-b", "feat/pricing", str(wt_pricing))
            _git(repo, "worktree", "add", "-b", "feat/checkout", str(wt_checkout))

            shared_db = root / ".scap" / "shared_state.db"
            try:
                with WorktreeCoordinator(shared_db, episode_id="wt_test") as coord:
                    coord.register_worktree("pricing", wt_pricing, branch_name="feat/pricing")
                    coord.register_worktree("checkout", wt_checkout, branch_name="feat/checkout")
                    self.assertEqual(len(coord.list_worktrees()), 2)

                    # Bootstrap shared v1 contracts from main repo
                    with coord.open_middleware_for_agent("pricing", enable_behavioral_probes=True) as mw_init:
                        mw_init.bootstrap_workspace()

                    # Agent B on branch `feat/checkout` edits checkout.py against v1 semantics (subtract discount)
                    with coord.open_middleware_for_agent("checkout", enable_behavioral_probes=True) as mw_c:
                        v1_checkout = (
                            "from .pricing import calculate_discount\n\n"
                            "def compute_order_total(subtotal_cents: int, tier: str) -> int:\n"
                            "    return subtotal_cents - calculate_discount(subtotal_cents, tier)\n"
                        )
                        self.assertEqual(
                            mw_c.guarded_write_file("checkout", "pricing_service/checkout.py", v1_checkout).decision,
                            "allow",
                        )
                    _git(wt_checkout, "add", "pricing_service/checkout.py")
                    _git(wt_checkout, "commit", "-m", "checkout v1 subtraction logic")

                    # Agent A on branch `feat/pricing` flips calculate_discount to return final price (800) with IDENTICAL signature!
                    with coord.open_middleware_for_agent("pricing", enable_behavioral_probes=True) as mw_p:
                        v2_pricing = '''from __future__ import annotations

def calculate_discount(price_cents: int, tier: str) -> int:
    """Compute final discounted price.

    >>> calculate_discount(1000, "vip")
    800
    >>> calculate_discount(1000, "standard")
    1000
    """
    return price_cents - (price_cents // 5) if tier == "vip" else price_cents
'''
                        res_p = mw_p.guarded_write_file("pricing", "pricing_service/pricing.py", v2_pricing)
                        self.assertEqual(len(res_p.invalidations), 1)
                        self.assertIn("checkout", res_p.invalidations[0]["affected_agents"])
                    _git(wt_pricing, "add", "pricing_service/pricing.py")
                    _git(wt_pricing, "commit", "-m", "pricing v2 final price semantics")

                    # Pre-Merge Gate: Git sees ZERO text conflicts between feat/pricing and feat/checkout,
                    # YET SCAP blocks the merge with the exact cross-branch SILENT_BEHAVIORAL_DRIFT!
                    gate = coord.check_merge_gate("checkout", target_branch="feat/pricing", repo_root=repo)
                    self.assertEqual(gate.decision, "block")
                    self.assertTrue(gate.git_text_conflict_free)
                    self.assertEqual(len(gate.semantic_conflicts), 1)
                    self.assertEqual(gate.semantic_conflicts[0]["changed_on_branch"], "feat/pricing")
                    self.assertIn("SILENT_BEHAVIORAL_DRIFT", gate.semantic_conflicts[0]["reason"])
            finally:
                # Release Git worktrees cleanly before TemporaryDirectory cleanup on Windows
                subprocess.run(["git", "worktree", "remove", "--force", str(wt_pricing)], cwd=str(repo), check=False)
                subprocess.run(["git", "worktree", "remove", "--force", str(wt_checkout)], cwd=str(repo), check=False)

    def test_scap_ui_localhost_server_serves_html_and_live_json_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = seed_live_demo_db(Path(tmp))
            srv = create_scap_ui_server(db, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    html = resp.read().decode("utf-8")
                    self.assertIn("SCAP Live Agent Coordination Monitor", html)
                    # Regression check: verify inline <script> has valid JavaScript syntax (catches raw-string \n bugs!)
                    import re, shutil
                    js_match = re.search(r"<script>(.*?)</script>", html, re.S)
                    self.assertIsNotNone(js_match)
                    if shutil.which("node"):
                        js_file = Path(tmp) / "dashboard_check.js"
                        js_file.write_text(js_match.group(1), encoding="utf-8")
                        chk = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True)
                        self.assertEqual(chk.returncode, 0, msg=f"Invalid dashboard JS: {chk.stderr}")

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(data["worktrees"]), 3)
                    self.assertGreaterEqual(len(data["invalidation_events"]), 1)
                    self.assertTrue(
                        any("SILENT_BEHAVIORAL_DRIFT" in e["reason"] for e in data["invalidation_events"])
                    )
                    self.assertIn("checkout", data["blocked_agents"])

                # Search & changed-only filter
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/status?q=calculate_discount&only_changed=1", timeout=5.0
                ) as resp:
                    filtered = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(filtered["contracts"]), 1)
                    self.assertIn("calculate_discount", filtered["contracts"][0]["contract_id"])

                # Acquire a lock so we can test 1-click Release Lock
                with SCAPWorkspace(db_path=db) as ws:
                    ws.protocol.claim_lease("pricing", "file:pricing_service/pricing.py", LeaseMode.EXCLUSIVE, ttl_seconds=60)

                # CSRF gate: POST without token must be rejected with 403
                bad_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "ack_agent", "agent_id": "checkout"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=5.0)
                self.assertEqual(ctx.exception.code, 403)
                ctx.exception.close()

                # Valid CSRF token: ack_agent unblocks checkout
                tok = srv.csrf_token  # type: ignore[attr-defined]
                ack_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps({"action": "ack_agent", "agent_id": "checkout"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-SCAP-Token": tok},
                    method="POST",
                )
                with urllib.request.urlopen(ack_req, timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    ack_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(ack_data["ok"])

                # Valid CSRF token: release_lease clears lock
                rel_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/action",
                    data=json.dumps(
                        {
                            "action": "release_lease",
                            "agent_id": "pricing",
                            "resource_key": "file:pricing_service/pricing.py",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-SCAP-Token": tok},
                    method="POST",
                )
                with urllib.request.urlopen(rel_req, timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5.0) as resp:
                    after = json.loads(resp.read().decode("utf-8"))
                    self.assertNotIn("checkout", after["blocked_agents"])
                    self.assertEqual(len(after["active_leases"]), 0)
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=3.0)

    def test_scap_ui_branch_compare_detects_overlap_and_blocks_arg_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            (repo / "shared.py").write_text("x = 1\n", encoding="utf-8")
            _git(repo, "init", "-b", "main")
            _git(repo, "config", "user.name", "Test Bot")
            _git(repo, "config", "user.email", "test@example.com")
            _git(repo, "add", "shared.py")
            _git(repo, "commit", "-m", "base")

            _git(repo, "checkout", "-b", "branch-a")
            (repo / "shared.py").write_text("x = 2\n", encoding="utf-8")
            _git(repo, "add", "shared.py")
            _git(repo, "commit", "-m", "a edit")

            _git(repo, "checkout", "main")
            _git(repo, "checkout", "-b", "branch-b")
            (repo / "shared.py").write_text("x = 3\n", encoding="utf-8")
            _git(repo, "add", "shared.py")
            _git(repo, "commit", "-m", "b edit")

            db = root / "state.db"
            with SCAPWorkspace(db_path=db):
                pass

            srv = create_scap_ui_server(db, host="127.0.0.1", port=0, repo_root=repo)
            port = srv.server_address[1]
            tok = srv.csrf_token  # type: ignore[attr-defined]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                cmp_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/compare-branches",
                    data=json.dumps({"branch_a": "branch-a", "branch_b": "branch-b"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-SCAP-Token": tok},
                    method="POST",
                )
                with urllib.request.urlopen(cmp_req, timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    res = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(res["overlapping_files"], ["shared.py"])
                    self.assertFalse(res["git_text_conflict_free"])

                # Reject unknown/injected branch names
                inj_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/compare-branches",
                    data=json.dumps({"branch_a": "--help", "branch_b": "branch-b"}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-SCAP-Token": tok},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(inj_req, timeout=5.0)
                self.assertEqual(ctx.exception.code, 400)
                ctx.exception.close()
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=3.0)


if __name__ == "__main__":
    unittest.main()
