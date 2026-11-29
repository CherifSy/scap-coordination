"""Tests for the SCAP live monitor dashboard CLI and package metadata."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from coordination_lab.middleware import SCAPMiddleware
from coordination_lab.monitor import render_dashboard
from coordination_lab.real_tasks.pricing_service_template import create_pricing_service_workspace


class TestPackagingAndMonitor(unittest.TestCase):
    def test_monitor_renders_contracts_leases_and_invalidations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_root = Path(tmp)
            create_pricing_service_workspace(ws_root / "pricing_service")
            db = ws_root / ".scap" / "state.db"

            with SCAPMiddleware(db, ws_root, enable_behavioral_probes=True) as mw:
                mw.bootstrap_workspace()
                mw.pre_edit("pricing", "pricing_service/pricing.py")
                snap = mw.ws.status_snapshot()

            rendered = render_dashboard(snap)
            self.assertIn("SCAP COORDINATION MONITOR", rendered)
            self.assertIn("sym:pricing_service/pricing.py::calculate_discount", rendered)
            self.assertIn("holder=pricing", rendered)
            self.assertIn("probes=2", rendered)

            # Verify CLI exit 0 on existing DB
            proc = subprocess.run(
                [sys.executable, "-m", "coordination_lab.monitor", "--db", str(db)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertIn("[ACTIVE LEASES]", proc.stdout)

    def test_monitor_returns_exit_2_on_missing_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-m", "coordination_lab.monitor", "--db", str(Path(tmp) / "missing.db")],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 2)

    def test_terraform_variable_output_and_module_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "modules" / "vpc").mkdir(parents=True)
            (ws / "modules" / "vpc" / "variables.tf").write_text(
                'variable "cidr_block" {\n  type = string\n  default = "10.0.0.0/16"\n}\n',
                encoding="utf-8",
            )
            (ws / "modules" / "vpc" / "outputs.tf").write_text(
                'output "vpc_id" {\n  value = "vpc-123"\n}\n',
                encoding="utf-8",
            )
            (ws / "main.tf").write_text(
                'module "net" {\n  source = "./modules/vpc"\n}\n',
                encoding="utf-8",
            )
            with SCAPMiddleware(ws / ".scap" / "state.db", ws, enable_behavioral_probes=False) as mw:
                mw.bootstrap_workspace()
                mw.pre_edit("app_infra", "main.tf")
                mw.post_edit("app_infra", "main.tf")
                res = mw.guarded_write_file(
                    "net_infra",
                    "modules/vpc/variables.tf",
                    'variable "cidr_block" {\n  type = string\n  default = "10.1.0.0/16"\n}\n',
                )
                self.assertEqual(len(res.invalidations), 1)
                self.assertIn("app_infra", res.invalidations[0]["affected_agents"])
                self.assertEqual(mw.pre_complete("app_infra").decision, "block")


if __name__ == "__main__":
    unittest.main()
