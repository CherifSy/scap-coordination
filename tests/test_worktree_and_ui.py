"""Real Git worktree cross-branch merge gate tests & live `scap-ui` HTTP dashboard tests."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
import urllib.request

from coordination_lab.middleware.worktree import WorktreeCoordinator
from coordination_lab.real_tasks.pricing_service_template import create_pricing_service_workspace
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

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(data["worktrees"]), 3)
                    self.assertGreaterEqual(len(data["invalidation_events"]), 1)
                    self.assertTrue(
                        any("SILENT_BEHAVIORAL_DRIFT" in e["reason"] for e in data["invalidation_events"])
                    )
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=3.0)


if __name__ == "__main__":
    unittest.main()
