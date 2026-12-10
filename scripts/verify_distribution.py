"""Validate distribution contents before upload; Python 3.11+ build tool."""
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
import tarfile
import tomllib
import zipfile

root = Path(__file__).resolve().parents[1]
config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
assert config["project"]["dependencies"] == []
expected = {p.relative_to(root).as_posix() for p in (root / "coordination_lab").rglob("*.py")}
dist = root / "dist"
wheels = list(dist.glob("*.whl"))
sdists = list(dist.glob("*.tar.gz"))
assert len(wheels) == len(sdists) == 1, "expected exactly one wheel and sdist"

def check_names(names):
    for name in names:
        p = PurePosixPath(name)
        assert not p.is_absolute() and ".." not in p.parts, name
        assert not any(x in {".git", ".github", ".scap", ".venv", "__pycache__", ".env"} or x.startswith(".env.") for x in p.parts), name
        assert p.suffix not in {".pyc", ".db", ".sqlite", ".sqlite3", ".pem", ".key"}, name

with zipfile.ZipFile(wheels[0]) as wheel:
    names = wheel.namelist()
    check_names(names)
    assert expected <= set(names), expected - set(names)
    assert not any(n.startswith("tests/") for n in names)
    meta_path = next(n for n in names if n.endswith(".dist-info/METADATA"))
    metadata = BytesParser().parsebytes(wheel.read(meta_path))
    assert metadata["Name"] == config["project"]["name"]
    assert metadata["Version"] == config["project"]["version"]
    for requirement in metadata.get_all("Requires-Dist", []):
        assert "extra ==" in requirement, requirement
    from configparser import ConfigParser
    entries = ConfigParser()
    entries.read_string(wheel.read(next(n for n in names if n.endswith(".dist-info/entry_points.txt"))).decode())
    assert dict(entries["console_scripts"]) == config["project"]["scripts"]
    print("Wheel:", wheels[0].name, len(names), "entries; all Python modules and scripts present")

with tarfile.open(sdists[0], "r:gz") as sdist:
    members = sdist.getmembers()
    check_names([m.name for m in members])
    assert all(m.isfile() or m.isdir() for m in members), "unexpected archive entry type"
    names = {"/".join(PurePosixPath(m.name).parts[1:]) for m in members if m.isfile()}
    assert expected | {"README.md", "LICENSE", "pyproject.toml", "PKG-INFO"} <= names
    print("Sdist:", sdists[0].name, len(names), "files; required source and metadata present")
