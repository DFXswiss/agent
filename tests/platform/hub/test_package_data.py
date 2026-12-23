"""U-HUB-package-data: every file the hub reads next to its modules is in the installed distribution.

A data file below `src/agent_hub` that `[tool.setuptools.package-data]` of `pyproject.toml` does not name is missing
from the built wheel and from the image: the hub then fails where it reads it, as the start with the one App's settings
failed on `agent_hub/dfx_app/dfx_app.json` (`FileNotFoundError`, ADR-1759). The test reads the source tree and the
patterns only, matched as setuptools matches them (a key names a package, a pattern below it, a matched directory
ships its files); the built wheel itself is checked in the pull request that added this test.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "src"
PACKAGE = SRC / "agent_hub"
NOT_SHIPPED = frozenset(
    {
        "db/migrations/released.txt",  # read from the repository by the migration check, never by the running hub
        "runner_raises/README.md",  # how to add a raise (#2096); the hub reads only the `runner_raises/*.json` files
        "static/.keep",  # keeps the empty directory in the repository
    }
)
"""Files below `src/agent_hub` that are no runtime data of the hub, so they need no package data."""


def _shipped() -> set[str]:
    tables = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["setuptools"]["package-data"]
    found: set[str] = set()
    for key, patterns in tables.items():
        if key != "agent_hub" and not key.startswith("agent_hub."):
            continue
        base = SRC.joinpath(*key.split("."))
        for pattern in patterns:
            for path in base.glob(pattern):
                matched = path.rglob("*") if path.is_dir() else [path]
                found.update(item.relative_to(PACKAGE).as_posix() for item in matched if item.is_file())
    return found


def _data_files() -> set[str]:
    return {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*")
        if path.is_file() and path.suffix not in {".py", ".pyc"} and "__pycache__" not in path.parts
    }


def test_every_data_file_of_the_hub_is_package_data() -> None:
    assert sorted(_data_files() - _shipped() - NOT_SHIPPED) == []


def test_the_identity_of_the_one_app_is_package_data() -> None:
    """The file of the production failure, named on its own so a rewrite of the patterns cannot lose it."""
    assert (PACKAGE / "dfx_app" / "dfx_app.json").is_file()
    assert "dfx_app/dfx_app.json" in _shipped()


def test_the_files_left_out_on_purpose_still_exist() -> None:
    """An entry of `NOT_SHIPPED` whose file is gone is removed with it, so the list names only real exceptions."""
    assert sorted(name for name in NOT_SHIPPED if not (PACKAGE / name).is_file()) == []
