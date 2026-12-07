"""`scripts/check_migrations.py`: the static check of the migration series, run by `make platform-lint`.

The check runs on small repositories in `tmp_path`, on copies of this repository's hub and runner series with a
duplicate put back (among them the hub pair `0079_pr_link_session` / `0079_github_app` that reached develop with
#681), and on this repository.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_migrations.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_migrations", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TOOL = _script()


def _repo(root: Path, series: dict[str, list[str]]) -> Path:
    (root / ".agent").mkdir(parents=True)
    declared = [{"name": name, "dir": f"m/{name}"} for name in series]
    (root / ".agent" / "migrations.json").write_text(json.dumps({"series": declared}), encoding="utf-8")
    for name, files in series.items():
        directory = root / "m" / name
        directory.mkdir(parents=True)
        for file in files:
            (directory / file).write_text("SELECT 1;\n", encoding="utf-8")
    return root


def test_clean_series_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _repo(tmp_path, {"hub": ["0001_a.sql", "0002_b.sql"], "runner": ["0001_r.sql", "20261203101530_x.sql"]})
    assert TOOL.problems(root) == (2, [])
    assert TOOL.main(["--root", str(root)]) == 0
    assert capsys.readouterr() == ("migrations: 2 series ok\n", "")


@pytest.mark.parametrize(
    ("files", "line"),
    [
        (["0001_a.sql", "0002_b.sql", "0002_c.sql"], "hub: duplicate: 0002_c"),
        (["0001_a.sql", "0003_c.sql"], "hub: gap: 0003_c"),
        (["0001_a.sql", "0002-b.sql"], "hub: name: 0002-b.sql"),
    ],
)
def test_a_broken_series_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str], files: list[str], line: str) -> None:
    root = _repo(tmp_path, {"hub": files, "runner": ["0001_r.sql"]})
    assert TOOL.problems(root) == (2, [line])
    assert TOOL.main(["--root", str(root)]) == 1
    assert capsys.readouterr() == ("", f"{line}\n")


@pytest.mark.parametrize(
    ("content", "line"),
    [
        (b"-- caf\xe9\nSELECT 1;\n", "runner: encoding: 0002_b.sql"),
        (b"-- requires: 0001_a, 0001_r\nSELECT 1;\n", "runner: requires: 0002_b.sql"),
        (b"-- requires: 0009_missing\nSELECT 1;\n", "runner: requires: 0002_b"),
    ],
)
def test_the_encoding_and_requirement_rules_fail(tmp_path: Path, content: bytes, line: str) -> None:
    root = _repo(tmp_path, {"hub": ["0001_a.sql"], "runner": ["0001_a.sql"]})
    (root / "m" / "runner" / "0002_b.sql").write_bytes(content)
    assert TOOL.problems(root) == (2, [line])


def test_every_broken_series_is_named(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"hub": ["0001_a.sql", "0001_b.sql"], "runner": ["0002_r.sql"]})
    assert TOOL.problems(root) == (2, ["hub: duplicate: 0001_b", "runner: gap: 0002_r"])


def test_a_missing_directory_fails(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"hub": ["0001_a.sql"]})
    shutil.rmtree(root / "m" / "hub")
    assert TOOL.problems(root) == (1, ["hub: directory m/hub is missing"])


def test_an_unreadable_file_fails(tmp_path: Path) -> None:
    """A directory named like a migration cannot be read: one line for its series, no traceback."""
    root = _repo(tmp_path, {"hub": ["0001_a.sql"], "runner": ["0001_r.sql"]})
    (root / "m" / "hub" / "0002_b.sql").mkdir()
    assert TOOL.problems(root) == (2, ["hub: unreadable: m/hub"])


@pytest.mark.parametrize(
    "text", [None, "not json", "{}", '{"series": [{"dir": "m"}]}', '{"series": 3}', '{"series": []}']
)
def test_a_missing_or_malformed_declaration_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str | None
) -> None:
    if text is not None:
        (tmp_path / ".agent").mkdir()
        (tmp_path / ".agent" / "migrations.json").write_text(text, encoding="utf-8")
    assert TOOL.problems(tmp_path) == (0, [".agent/migrations.json is missing or malformed"])
    assert TOOL.main(["--root", str(tmp_path)]) == 1
    assert capsys.readouterr().err == ".agent/migrations.json is missing or malformed\n"


def _copy_of_this_repository(root: Path) -> dict[str, Path]:
    """The declaration and every series of this repository under `root`: series name -> its copied directory."""
    shutil.copytree(REPO_ROOT / ".agent", root / ".agent")
    document = json.loads((REPO_ROOT / ".agent" / "migrations.json").read_text(encoding="utf-8"))
    copied = {}
    for item in document["series"]:
        shutil.copytree(REPO_ROOT / item["dir"], root / item["dir"])
        copied[item["name"]] = root / item["dir"]
    return copied


def test_this_repository_declares_the_hub_and_the_runner_series() -> None:
    document = json.loads((REPO_ROOT / ".agent" / "migrations.json").read_text(encoding="utf-8"))
    assert {item["name"]: item["dir"] for item in document["series"]} == {
        "hub": "src/agent_hub/db/migrations",
        "runner": "src/agent_runner/store/migrations",
    }


def test_the_duplicate_of_develop_is_found(tmp_path: Path) -> None:
    """The series of this repository with the hub duplicate 0079 put back, as develop held it after #681."""
    hub = _copy_of_this_repository(tmp_path)["hub"]
    assert (hub / "0079_pr_link_session.sql").is_file()
    (hub / "0079_github_app.sql").write_bytes((hub / "0080_github_app.sql").read_bytes())
    assert TOOL.problems(tmp_path) == (2, ["hub: duplicate: 0079_pr_link_session"])


@pytest.mark.parametrize("series", ["hub", "runner"])
def test_a_duplicate_of_the_newest_number_is_found_in_each_series(tmp_path: Path, series: str) -> None:
    """A second migration with the newest number of the series, as two pull requests merged one after the other."""
    directory = _copy_of_this_repository(tmp_path)[series]
    newest = max(path.stem for path in directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    added = f"{newest[:4]}_parallel_branch"
    (directory / f"{added}.sql").write_text("SELECT 1;\n", encoding="utf-8")
    # the loader names the second of the pair in (version, name) order
    second = sorted([newest, added])[1]
    assert TOOL.problems(tmp_path) == (2, [f"{series}: duplicate: {second}"])


def test_this_repository_passes() -> None:
    assert TOOL.problems(REPO_ROOT) == (2, [])


def test_the_script_runs_as_make_runs_it(tmp_path: Path) -> None:
    """`python scripts/check_migrations.py`, as `make platform-lint` calls it: exit code and output."""
    good = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, check=False, cwd=REPO_ROOT)
    assert (good.returncode, good.stderr) == (0, "")
    assert good.stdout.startswith("migrations: ")
    root = _repo(tmp_path, {"hub": ["0001_a.sql", "0001_b.sql"]})
    bad = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root)], capture_output=True, text=True, check=False
    )
    assert (bad.returncode, bad.stdout, bad.stderr) == (1, "", "hub: duplicate: 0001_b\n")


def test_make_platform_lint_runs_the_check() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\nplatform-lint:\n", 1)[1].split("\n\n", 1)[0]
    assert "\t$(PYTHON) scripts/check_migrations.py" in recipe.splitlines()
