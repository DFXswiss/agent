"""U-HUB-package-data: every file the hub reads next to its modules is in the installed distribution.

A data file below `src/agent_hub` that `[tool.setuptools.package-data]` of `pyproject.toml` does not name is missing
from the built wheel and from the image: the hub then fails where it reads it, as the start with the one App's settings
failed on `agent_hub/dfx_app/dfx_app.json` (`FileNotFoundError`, ADR-1759). The test reads the source tree and the
patterns only; the built wheel itself is checked in the pull request that added this test.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "src" / "agent_hub"


def _patterns() -> list[str]:
    tables = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["setuptools"]["package-data"]
    return list(tables["agent_hub"])


def _data_files() -> set[str]:
    return {
        path.relative_to(PACKAGE).as_posix()
        for path in PACKAGE.rglob("*")
        if path.is_file() and path.suffix not in {".py", ".pyc"} and "__pycache__" not in path.parts
    }


def test_every_data_file_of_the_hub_is_package_data() -> None:
    shipped = {path.relative_to(PACKAGE).as_posix() for pattern in _patterns() for path in PACKAGE.glob(pattern)}
    assert sorted(_data_files() - shipped) == []


def test_the_identity_of_the_one_app_is_package_data() -> None:
    """The file of the production failure, named on its own so a rewrite of the patterns cannot lose it."""
    assert "dfx_app/dfx_app.json" in _patterns()
    assert (PACKAGE / "dfx_app" / "dfx_app.json").is_file()
