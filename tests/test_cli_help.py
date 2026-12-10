"""All registered console entry points import and parse help without runtime effects."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = {
    "scap": "coordination_lab.cli",
    "scap-hook": "coordination_lab.middleware.hook_cli",
    "scap-mcp": "coordination_lab.server.mcp_server",
    "scap-install": "coordination_lab.middleware.install_hooks",
    "scap-watch": "coordination_lab.monitor",
    "scap-ui": "coordination_lab.web_ui",
    "scap-worktree": "coordination_lab.middleware.worktree",
    "scap-demo": "coordination_lab.demo",
    "scap-live-bench": "coordination_lab.bench.live_benchmark",
}
AUDITED_HELP = """
import importlib
import os
import sys
module, name, phase = sys.argv[1:]
def audit(event, args):
    if event == 'open':
        flags = args[2]
        if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            raise AssertionError('unexpected filesystem write: ' + repr(args[0]))
    if event.startswith(('socket.', 'sqlite3.', 'subprocess.')) or event in (
        'os.mkdir', 'os.remove', 'os.rename', 'os.rmdir', 'os.system', 'os.exec',
    ):
        raise AssertionError('unexpected runtime effect: ' + event)
sys.addaudithook(audit)
entry = importlib.import_module(module).main
assert callable(entry)
if phase == 'help':
    sys.argv = [name, '--help']
    try:
        result = entry()
    except SystemExit as exc:
        assert exc.code == 0, exc.code
    else:
        assert result in (0, None), result
"""


class CliHelpTests(unittest.TestCase):
    def test_all_scripts_import_and_help_without_side_effects(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1",
                   "HOME": tmp, "USERPROFILE": tmp}
            for name, module in SCRIPTS.items():
                for phase in ("import", "help"):
                    with self.subTest(script=name, phase=phase):
                        proc = subprocess.run(
                            [sys.executable, "-B", "-W", "error::ResourceWarning", "-c",
                             AUDITED_HELP, module, name, phase],
                            cwd=tmp, env=env, capture_output=True, text=True, timeout=15,
                        )
                        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                        self.assertEqual(proc.stderr, "")
                        if phase == "help":
                            self.assertIn("usage:", proc.stdout.lower())
                        else:
                            self.assertEqual(proc.stdout, "")
                        self.assertEqual(list(Path(tmp).iterdir()), [])
