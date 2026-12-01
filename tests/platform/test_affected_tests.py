"""The tests a merge touches (HOT-43, `scripts/affected_tests.py`, `make platform-test-affected`): after a merge of the
base into a branch the merge lane runs these first and the full suite only before the merge into the base. Red on the
old state: there was no such selection, every develop merge into a branch was followed by the full suite."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("affected_tests", REPO_ROOT / "scripts" / "affected_tests.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SCRIPT = _script()


def tree(root: Path) -> Path:
    for directory in ("tests/platform/runner/github", "tests/platform/hub", "tests/platform/contracts"):
        (root / directory).mkdir(parents=True)
    (root / "tests/platform/test_hygiene.py").write_text("")
    (root / "tests/platform/runner/github/test_guest_version_use.py").write_text("guest_version.py\n")
    return root


def test_paths_map_to_the_tests_of_their_area(tmp_path: Path) -> None:
    root = tree(tmp_path)
    top = "tests/platform/test_hygiene.py"

    def selects(*paths: str) -> list[str]:
        found: list[str] = SCRIPT.affected(list(paths), root)
        return found

    assert selects() == [top]
    assert selects("src/agent_runner/github/keeper.py") == ["tests/platform/runner/github", top]
    # an area without tests of its own and a module at the top of a package: the package's tests
    assert selects("src/agent_runner/vm/pool.py", "src/agent_runner/cli.py") == ["tests/platform/runner", top]
    assert selects("src/agent_hub/tasks/x.py") == ["tests/platform/hub", top]
    assert selects("tests/platform/runner/github/kit.py") == ["tests/platform/runner/github", top]
    assert selects("tests/platform/gone/test_x.py") == ["tests/platform"]
    # a top-level test selects itself, a deleted one nothing - never the whole suite
    assert selects("tests/platform/test_hygiene.py", "tests/platform/test_gone.py") == [top]
    assert selects("contracts/guest/x.json") == [
        "tests/platform/contracts",
        "tests/platform/guest/test_contract_version.py",
        top,
    ]
    assert selects("scripts/guest_version.py") == ["tests/platform/runner/github/test_guest_version_use.py", top]
    assert selects("scripts/unknown.py") == ["tests/platform"]
    assert selects("docs/platform/adr/README.md", "web/src/x.ts", "e2e/platform/x.py") == [top]
    assert selects("pyproject.toml") == ["tests/platform"]
    # a target inside another is left out
    assert selects("src/agent_runner/vm/x.py", "src/agent_runner/github/y.py") == ["tests/platform/runner", top]


def test_the_command_reads_the_merge_from_git(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tree(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q")
    git("add", ".")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "a")
    (root / "src/agent_hub").mkdir(parents=True)
    (root / "src/agent_hub/x/y.py").parent.mkdir()
    (root / "src/agent_hub/x/y.py").write_text("")
    git("add", ".")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b")
    assert SCRIPT.main([], root) == 0
    assert capsys.readouterr().out.split() == ["tests/platform/hub", "tests/platform/test_hygiene.py"]
    assert SCRIPT.main(["no-such-revision"], root) == 0  # an unknown revision: everything
    assert capsys.readouterr().out.split() == ["tests/platform"]
    assert SCRIPT.changed("HEAD", tmp_path / "missing") is None  # no checkout there


def test_the_repository_itself_selects_this_test() -> None:
    assert "tests/platform/test_affected_tests.py" in SCRIPT.affected([], REPO_ROOT)
