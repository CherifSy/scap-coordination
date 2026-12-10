"""Run all actual installed console scripts from a clean environment."""
from importlib.metadata import distribution
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile

dist = distribution("scap-coordination")
scripts = [e for e in dist.entry_points if e.group == "console_scripts"]
assert len(scripts) == 9, scripts
with tempfile.TemporaryDirectory() as tmp:
    env = {**os.environ, "HOME": tmp, "USERPROFILE": tmp, "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONWARNINGS": "error::ResourceWarning"}
    env.pop("PYTHONPATH", None)
    for script in scripts:
        assert callable(script.load()), script.name
        executable = Path(sysconfig.get_path("scripts")) / (script.name + (".exe" if os.name == "nt" else ""))
        proc = subprocess.run([str(executable), "--help"], cwd=tmp, env=env,
                              capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0 and "usage:" in proc.stdout.lower() and not proc.stderr, (script.name, proc.stdout, proc.stderr)
        assert not list(Path(tmp).iterdir()), script.name
        print(script.name, "--help: PASS")
