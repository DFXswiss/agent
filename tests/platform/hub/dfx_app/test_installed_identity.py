"""U-HUB-dfx-app (ADR-1759 sections 1 and 3): the installed hub package carries `agent_hub/dfx_app/dfx_app.json`.

`agent_hub.dfx_app.identity` loads the file next to its module, so an installed package without it fails with
FileNotFoundError as soon as the App's socket is configured (`tokens.install`). The hub image installs the distribution
from `pyproject.toml`, README, LICENSE, `src/agent_hub` and `src/agent_core` (ADR-061 section 2), so what it holds
besides the modules is decided by `[tool.setuptools.package-data]`.

- Offline, always: the installed layout is made from the package-data rules as setuptools reads them (each glob
  relative to the directory of its package, `**` recursive, files only) plus every module; every data file below
  `src/agent_hub` but the named exceptions is in it, and a separate process that finds `agent_hub` only there loads
  the identity byte for byte, App 6080269, imports the merge writer and builds the writer's token source.
- Where setuptools is present: the real wheel is built from the hub image's inputs with no package index and no build
  isolation, holds exactly the data files of that layout and loads the same way once installed.

No credential, no key, no package index and no request to GitHub: the token source has no provider and refuses.
"""

from __future__ import annotations

import glob
import importlib.util
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
IMAGE_FILES = ("pyproject.toml", "README.md", "LICENSE")
IMAGE_PACKAGES = ("agent_hub", "agent_core")
IDENTITY = "agent_hub/dfx_app/dfx_app.json"
NOT_SHIPPED = frozenset({"agent_hub/db/migrations/released.txt", "agent_hub/static/.keep"})
"""Files below `src/agent_hub` the installed hub never reads: the release list of the migrations is read from the
repository (`agent_runner`), and `.keep` only keeps the directory in Git."""

CHILD = """
import sys
from pathlib import Path
from types import SimpleNamespace

site, source = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
sys.path.insert(0, str(site))
from agent_hub.dfx_app import identity, tokens
from agent_hub.merging import github_writer
from agent_hub.merging.policy import TokenUnavailable

for module in (identity, tokens, github_writer):
    assert Path(module.__file__).resolve().is_relative_to(site), module.__file__
assert identity.PATH.resolve().is_relative_to(site), identity.PATH
assert identity.PATH.read_bytes() == source.read_bytes()
found = identity.load()
assert (found.app_id, found.slug) == (6080269, "dfx-agent"), (found.app_id, found.slug)
hub_tokens = tokens.install(SimpleNamespace(dfx_app=object(), core_repos_org="synthetic-org"))
assert isinstance(hub_tokens, tokens.HubTokens)
writer = github_writer.AppWriter(hub_tokens)
try:
    hub_tokens.token("synthetic-org/synthetic-repo", github_writer.WRITE, org="synthetic-org")
except TokenUnavailable:
    pass
else:
    raise AssertionError("a token without a provider")
print("loaded", found.app_id, found.slug, type(writer).__name__)
"""


def _shipped_data() -> set[str]:
    """The data files of the hub image's packages that `[tool.setuptools.package-data]` ships, as paths below `src`."""
    rules = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["setuptools"]["package-data"]
    found: set[str] = set()
    for package, patterns in rules.items():
        if package.split(".")[0] not in IMAGE_PACKAGES:
            continue
        directory = SRC.joinpath(*package.split("."))
        for pattern in patterns:
            for name in glob.glob(str(directory / pattern), recursive=True):
                if Path(name).is_file():
                    found.add(Path(name).relative_to(SRC).as_posix())
    return found


def _run(args: list[str], cwd: Path) -> str:
    env = {**os.environ, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INDEX": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTHONPATH", None)
    # the installed copy below pytest's tmp directory is no source of the coverage gate (`.coveragerc-platform`)
    for name in [name for name in env if name.startswith("COVERAGE_")]:
        del env[name]
    done = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, f"{' '.join(args[:4])}: {done.stdout[-2000:]}{done.stderr[-4000:]}"
    return done.stdout


def _loads(site: Path, cwd: Path) -> None:
    out = _run([sys.executable, "-c", CHILD, str(site), str(SRC / IDENTITY)], cwd)
    assert out.strip() == "loaded 6080269 dfx-agent AppWriter"


def test_the_package_data_ships_the_identity_and_every_data_file_the_hub_reads() -> None:
    shipped = _shipped_data()
    assert IDENTITY in shipped
    on_disk = {
        path.relative_to(SRC).as_posix()
        for path in (SRC / "agent_hub").rglob("*")
        if path.is_file() and path.suffix not in (".py", ".pyc") and "__pycache__" not in path.parts
    }
    assert on_disk - NOT_SHIPPED <= shipped
    assert on_disk >= NOT_SHIPPED


def test_the_installed_layout_of_the_package_data_loads_the_one_apps_identity_and_the_merge_writer(
    tmp_path: Path,
) -> None:
    site = tmp_path / "site"
    for package in IMAGE_PACKAGES:
        for module in (SRC / package).rglob("*.py"):
            target = site / module.relative_to(SRC)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(module, target)
    for name in _shipped_data():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SRC / name, site / name)
    _loads(site, tmp_path)


def test_the_built_wheel_holds_that_layout_and_loads_the_identity_when_installed(tmp_path: Path) -> None:
    if importlib.util.find_spec("setuptools") is None:
        pytest.skip("setuptools is not installed: no wheel can be built without a package index")
    context = tmp_path / "context"
    (context / "src").mkdir(parents=True)
    for name in IMAGE_FILES:
        shutil.copy2(ROOT / name, context / name)
    for package in IMAGE_PACKAGES:
        shutil.copytree(SRC / package, context / "src" / package, ignore=shutil.ignore_patterns("__pycache__"))
    wheels, site = tmp_path / "wheels", tmp_path / "site"
    _run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "-q",
            "--no-deps",
            "--no-build-isolation",
            "-w",
            str(wheels),
            str(context),
        ],
        tmp_path,
    )
    (wheel,) = wheels.glob("dfx_agent-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        data = {
            name for name in archive.namelist() if name.split("/")[0] in IMAGE_PACKAGES and not name.endswith(".py")
        }
    assert data == _shipped_data()
    _run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--target", str(site), str(wheel)], tmp_path)
    _loads(site, tmp_path)
