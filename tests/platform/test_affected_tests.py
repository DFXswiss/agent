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


def test_a_module_and_what_it_imports_are_read_from_its_source() -> None:
    assert SCRIPT.module_of("src/agent_guest/attach.py") == "agent_guest.attach"
    assert SCRIPT.module_of("src/agent_guest/__init__.py") == "agent_guest"
    assert SCRIPT.module_of("tests/platform/hub/kit.py") == "tests.platform.hub.kit"
    assert SCRIPT.module_of("docs/x.md") is None
    assert SCRIPT.module_of("scripts/x.py") is None
    assert SCRIPT.module_of("src/__init__.py") is None
    source = "import a.b.c\nfrom d import e\nfrom . import f\nfrom ..g import h\nfrom .. import *\n"
    assert SCRIPT.imports_of(source, "p.q.r", False) == {
        "a", "a.b", "a.b.c", "d", "d.e", "p", "p.q", "p.q.f", "p.g", "p.g.h",
    }  # fmt: skip
    assert SCRIPT.imports_of("from . import x\n", "p.q", True) == {"p", "p.q", "p.q.x"}
    assert SCRIPT.imports_of("from . import x\n", "top", False) == set()  # nothing above the top
    assert SCRIPT.imports_of("def (:\n", "p", False) == set()  # a file that does not parse


def _graph(root: Path) -> None:
    files = {
        "src/agent_guest/attach.py": "",
        "src/agent_runner/terminal/requests.py": "from agent_guest.attach import KEY\n",
        "src/agent_runner/terminal/__init__.py": "",
        "src/agent_hub/x.py": "import json\n",
        "src/agent_cli/cli.py": "",
        "tests/platform/runner/terminal/test_requests.py": "from agent_runner.terminal import requests\n",
        "tests/platform/hub/stream/kit.py": "import agent_runner.terminal.requests\n",
        "tests/platform/hub/stream/test_e2e.py": "from . import kit\n",
        "tests/platform/guest/test_attach.py": "from agent_guest import attach\n",
        "tests/test_legacy.py": "from agent_runner.terminal import requests\nimport agent_cli.cli\n",
        "tests/platform/guest_linux/test_x.py": "",
        "web/node_modules/x/y.py": "import agent_guest.attach\n",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_a_changed_module_selects_every_test_that_uses_it(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    assert SCRIPT.dependents(["src/agent_guest/attach.py"], root) == {
        "src/agent_runner/terminal/requests.py",
        "tests/platform/runner/terminal/test_requests.py",
        "tests/platform/hub/stream/kit.py",
        "tests/platform/hub/stream/test_e2e.py",
        "tests/platform/guest/test_attach.py",
        "tests/test_legacy.py",
    }
    assert SCRIPT.affected(["src/agent_guest/attach.py"], root) == [
        "tests/platform/guest",
        "tests/platform/hub/stream",
        "tests/platform/runner/terminal",
        "tests/platform/test_hygiene.py",
    ]
    # a legacy module: the platform tests that use it, no more
    assert SCRIPT.affected(["src/agent_cli/cli.py"], root) == ["tests/platform/test_hygiene.py"]


def test_the_plan_of_a_pull_request(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    found = SCRIPT.plan(["src/agent_guest/attach.py"], root)
    assert found == {
        "targets": [
            "tests/platform/guest",
            "tests/platform/hub/stream",
            "tests/platform/runner/terminal",
            "tests/platform/test_hygiene.py",
        ],
        "shards": 1,
        "cover": ["src/agent_guest/attach.py"],
        "guest_linux": True,
        "legacy": ["tests/test_legacy.py"],
        "web": False,
    }
    docs = SCRIPT.plan(["docs/platform/x.md"], root)
    assert (docs["targets"], docs["legacy"], docs["guest_linux"], docs["web"]) == (
        ["tests/platform/test_hygiene.py"], [], False, False,
    )  # fmt: skip
    assert SCRIPT.plan(["web/src/x.ts"], root)["web"] is True
    assert SCRIPT.plan(["src/agent_cli/cli.py"], root)["legacy"] == "all"
    everything = SCRIPT.plan(["pyproject.toml"], root)
    assert (everything["targets"], everything["shards"], everything["guest_linux"], everything["legacy"]) == (
        ["tests/platform"], SCRIPT.SHARDS, True, "all",
    )  # fmt: skip
    unknown = SCRIPT.plan(None, root)
    assert (unknown["targets"], unknown["shards"], unknown["web"]) == (["tests/platform"], SCRIPT.SHARDS, True)


def test_many_test_files_get_more_shards(tmp_path: Path) -> None:
    root = tree(tmp_path)
    for index in range(SCRIPT.FILES_PER_SHARD + 1):
        (root / "tests/platform/hub" / f"test_{index}.py").write_text("")
    SCRIPT.importers.cache_clear()
    assert SCRIPT.plan(["src/agent_hub/x.py"], root)["shards"] == 2


def test_the_ci_command_prints_the_plan(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tree(tmp_path)
    SCRIPT.importers.cache_clear()
    assert SCRIPT.main(["--ci", "no-such-revision"], root) == 0
    assert '"targets":["tests/platform"]' in capsys.readouterr().out
