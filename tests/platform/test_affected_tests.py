"""The tests a merge touches (HOT-43, `scripts/affected_tests.py`, `make platform-test-affected`): after a merge of the
base into a branch the merge lane runs these first and the full suite only before the merge into the base. Red on the
old state: there was no such selection, every develop merge into a branch was followed by the full suite."""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from tests.platform import timing_guard

REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = "tests/platform/migrations"
IMAGES = "tests/platform/images"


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


def test_paths_map_to_the_tests_of_their_package(tmp_path: Path) -> None:
    root = tree(tmp_path)
    top = "tests/platform/test_hygiene.py"
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()

    def selects(*paths: str) -> list[str]:
        found: list[str] = SCRIPT.affected(list(paths), root)
        return found

    assert selects() == [top]
    # any file of a package: the package's tests (its registries reach every area), and the tests that read every
    # source file of the package (no `SELECT *` in the hub and runner; the agent tool's third-party imports)
    runner = [IMAGES, MIGRATIONS, "tests/platform/runner", top]
    assert selects("src/agent_runner/github/watch.py") == runner
    assert selects("src/agent_runner/cli.py", "src/agent_runner/data.json") == runner
    assert selects("src/agent_hub/db/migrations/0001_x.sql") == ["tests/platform/hub", MIGRATIONS, top]
    assert selects("src/agent_doubles/x.py") == ["tests/platform/doubles", top]
    assert selects("src/agent_cli/cli.py") == [IMAGES, top]  # a legacy module: no tests of its own
    assert selects("tests/platform/runner/github/kit.py") == ["tests/platform/runner/github", top]
    # a helper directory without tests: the nearest directory above it with tests
    assert selects("tests/platform/runner/github/fakes/x.py") == ["tests/platform/runner/github", top]
    assert selects("tests/platform/gone/test_x.py") == ["tests/platform"]
    # a top-level test selects itself, a deleted one nothing; the shared setup at the top selects everything
    assert selects("tests/platform/test_hygiene.py", "tests/platform/test_gone.py") == [top]
    for shared in ("tests/platform/conftest.py", "tests/platform/pytest.ini", "tests/platform/threadcheck.py"):
        assert selects(shared) == ["tests/platform"]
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
    assert selects("src/agent_runner/vm/x.py", "src/agent_runner/github/y.py") == runner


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
    assert capsys.readouterr().out.split() == [
        "tests/platform/hub",
        "tests/platform/migrations",
        "tests/platform/test_hygiene.py",
    ]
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
    assert SCRIPT.module_of("scripts/x.py") == "x"
    assert SCRIPT.module_of("scripts/probes/probelib/stats.py") == "probelib.stats"
    assert SCRIPT.module_of("deploy/monitoring/agent_monitoring/sample.py") == "agent_monitoring.sample"
    assert SCRIPT.module_of("deploy/other/x.py") is None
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
        "src/__init__.py": "",  # no module of its own
        "src/agent_guest/attach.py": "import agent_runner.terminal.requests\n",  # a cycle is followed once
        "src/agent_runner/terminal/requests.py": "from agent_guest.attach import KEY\n",
        "src/agent_runner/terminal/__init__.py": "",
        "src/agent_hub/x.py": "import json\n",
        "src/agent_cli/cli.py": "",
        "tests/platform/runner/terminal/test_requests.py": "from agent_runner.terminal import requests\n",
        "tests/platform/hub/stream/kit.py": "import agent_runner.terminal.requests\n",
        "tests/platform/hub/stream/test_e2e.py": "from . import kit\nimport agent_runner.terminal.requests\n",
        "tests/platform/guest/test_attach.py": "from agent_guest import attach\n",
        "tests/test_legacy.py": "from agent_runner.terminal import requests\nimport agent_cli.cli\n",
        "tests/platform/guest_linux/test_x.py": "",
        "tests/node_modules/x/y.py": "import agent_guest.attach\n",  # never read: no test
        "tests/platform/hub/billing/test_prices.py": 'PRICES = ROOT / "docs/platform/billing/prices.json"\n',
        "tests/platform/hub/core/test_static.py": 'SCREENS = ROOT / "web" / "src" / "ui" / "screens"\n',
        "tests/platform/hub/core/test_parts.py": 'PART = "web" / "src" / "ui" / "parts"\n',
        "src/agent_cli/names.json": '{"name": "docs/platform/billing/prices.json"}\n',  # no platform package
        "tests/platform/hub/cited/test_cited.py": '"""Cites docs/platform/billing/prices.json only."""\n',
        "tests/platform/guest/test_schema.py": 'CONTRACTS = ROOT / "contracts"\n',
        "tests/platform/guest_linux/test_reads.py": 'DATA = ROOT / "docs/platform/linux/data.json"\n',
        "src/agent_guest/sandbox/selftest.py": "",
        "src/agent_hub/registry.py": "",  # loads the areas by their names: whatever uses it uses every area
        "src/agent_runner/github/signing.py": "",
        "src/agent_doubles/model/scenario.py": "",  # loads scenarios/*.json by a resource name, never by a path
        "src/agent_doubles/model/scenarios/hello.json": "{}",
        "tests/platform/atk/test_catalog.py": "from agent_doubles.model import scenario\n",
        "scripts/probes/probelib/__init__.py": "",
        "scripts/probes/probelib/github_identity.py": "from agent_runner.github import signing\n",
        "tests/platform/probes/test_github_identity.py": "from probelib import github_identity\n",
        "src/agent_hub/area/routes.py": "",
        "tests/platform/tool/realhub/support.py": "from agent_hub import registry\n",
        "tests/platform/tool/realhub/test_pulls.py": "from . import support\n",
        "tests/platform/guest/metrics/test_m.py": "",
        "tests/platform/guest/metrics/fixtures/dev": "",
        "tests/platform/runner/metrics/conftest.py": 'FIXTURES = HERE.parents[2] / "guest" / "metrics" / "fixtures"\n',
        "tests/platform/runner/metrics/test_sampler.py": "",
        "tests/platform/runner/vm/conftest.py": "",
        "tests/platform/runner/vm/test_vm.py": "",
        "tests/platform/runner/vm/fixtures/list.jsonl": "",
        "tests/platform/runner/usage/harness.py": "from tests.platform.runner.vm import conftest\n",
        "tests/platform/runner/usage/test_usage.py": "from . import harness\n",
        "src/agent_doubles/probe.py": 'NAME = "agent_guest.sandbox.selftest"\n',
        "tests/platform/atk/test_probe.py": "from agent_doubles import probe\n",
        "src/agent_runner/crypto/ORIGIN.json": '{"files": [{"source": "src/agent_hub/crypto/aead.py"}]}\n',
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_a_changed_module_selects_every_test_that_uses_it(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    assert SCRIPT.dependents(["src/agent_guest/attach.py"], root) == {
        "src/agent_guest/attach.py",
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
        IMAGES,
        "tests/platform/runner",
        "tests/platform/test_hygiene.py",
    ]
    # a legacy module: the platform tests that use or read it, no more
    assert SCRIPT.affected(["src/agent_cli/cli.py"], root) == [IMAGES, "tests/platform/test_hygiene.py"]
    # a module loaded by its name: the tests of the source module that names it
    assert "tests/platform/atk" in SCRIPT.affected(["src/agent_guest/sandbox/selftest.py"], root)


def test_the_plan_of_a_pull_request(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    found = SCRIPT.plan(["src/agent_guest/attach.py"], root)
    assert found == {
        "targets": [
            "tests/platform/guest",
            "tests/platform/hub/stream",
            IMAGES,
            "tests/platform/runner",
            "tests/platform/test_hygiene.py",
        ],
        "shards": 1,
        "cover": ["src/agent_guest/attach.py"],
        "guest_linux": True,
    }
    docs = SCRIPT.plan(["docs/platform/x.md"], root)
    assert (docs["targets"], docs["guest_linux"]) == (["tests/platform/test_hygiene.py"], False)
    # the Linux guest tests: for the contracts they check against, and when a selected test of theirs reads a change
    assert SCRIPT.plan(["contracts/guest/journal/x.json"], root)["guest_linux"] is True
    assert SCRIPT.plan(["docs/platform/linux/data.json"], root)["guest_linux"] is True
    everything = SCRIPT.plan(["pyproject.toml"], root)
    assert (everything["targets"], everything["shards"], everything["guest_linux"]) == (
        ["tests/platform"], SCRIPT.whole_suite_shards(root), True,
    )  # fmt: skip
    unknown = SCRIPT.plan(None, root)
    whole = SCRIPT.whole_suite_shards(root)
    assert unknown == {"targets": ["tests/platform"], "shards": whole, "cover": [], "guest_linux": True}


def test_a_module_a_changed_test_gates_gets_the_tests_a_change_of_it_would_get(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    (root / "tests/platform/guest/test_selftest.py").write_text("from agent_guest.sandbox import selftest\n")
    (root / "tests/platform/hub/test_routes.py").write_text("from agent_hub.area import routes\n")
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    # loaded by its name elsewhere (`agent_doubles.probe` names it): the tests of that module too
    assert "tests/platform/atk" in SCRIPT.affected(["tests/platform/guest/test_selftest.py"], root)
    # an area its package's registry loads by its name: the tests that use the registry too
    assert "tests/platform/tool/realhub" in SCRIPT.affected(["tests/platform/hub/test_routes.py"], root)


def test_a_change_the_selection_cannot_classify_runs_everything(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    # fail closed: a workflow, a build file, a file of no known kind, also next to a change it could narrow - all
    # shards of the whole suite, the guest tests and the whole gate
    for unknown in (
        ".github/workflows/platform-runner.yml",
        "Makefile",
        ".coveragerc-platform",
        "new/thing.bin",
        "scripts/pytest_shard.py",  # the shard plugin every shard loads
        "scripts/affected_tests.py",  # the selection itself
        "scripts/ci_plan.py",
    ):
        for paths in ([unknown], ["src/agent_guest/attach.py", unknown]):
            assert SCRIPT.plan(paths, root) == {
                "targets": ["tests/platform"],
                "shards": SCRIPT.whole_suite_shards(root),
                "cover": [],  # the whole gate
                "guest_linux": True,
            }, paths


def test_many_test_files_get_more_shards(tmp_path: Path) -> None:
    root = tree(tmp_path)
    # without a table every file counts the shard plugin's default: one file more than a shard holds needs a second
    for index in range(int(SCRIPT.SHARD_SECONDS // SCRIPT.SHARD_PLUGIN.DEFAULT_SECONDS) + 1):
        (root / "tests/platform/hub" / f"test_{index}.py").write_text("")
    SCRIPT.importers.cache_clear()
    assert SCRIPT.plan(["src/agent_hub/x.py"], root)["shards"] == 2
    # the whole suite too: new files raise its count by themselves, no constant to bump
    assert SCRIPT.plan(None, root)["shards"] == SCRIPT.whole_suite_shards(root) == 2


def test_the_shards_of_a_pull_request_follow_the_measured_seconds(tmp_path: Path) -> None:
    root = tree(tmp_path)
    (root / "tests/platform/hub/test_long.py").write_text("")
    (root / "tests/platform/hub/test_short.py").write_text("")
    # one measured file of two and a half shards: three pieces of its tests in three shards (PYTEST_SHARD_SPLIT), the
    # other file beside one of them
    table = {"files": {"hub/test_long.py": SCRIPT.SHARD_SECONDS * 2.5, "hub/test_short.py": 1.0}}
    SCRIPT.SHARD_PLUGIN.write_seconds(root / SCRIPT.TESTS / SCRIPT.SHARD_TABLE, table["files"])
    SCRIPT.importers.cache_clear()
    assert SCRIPT.plan(["src/agent_hub/x.py"], root)["shards"] == 3
    found = SCRIPT._test_files(root, ["tests/platform/hub/test_long.py", "tests/platform/absent"])
    assert found == ["hub/test_long.py"]
    # the log of `plan` names the file dealt out in pieces, and only that one
    [note] = SCRIPT.budget_notes(["tests/platform/hub"], root)
    assert note.startswith("tests/platform/hub/test_long.py holds ")
    assert "its tests run in 3 pieces" in note
    assert SCRIPT.budget_notes(["tests/platform/hub/test_short.py"], root) == []


def test_the_fewest_shards_that_keep_each_within_the_limit() -> None:
    limit = SCRIPT.SHARD_SECONDS
    assert SCRIPT.shard_count([], {}) == 1
    assert SCRIPT.shard_count(["a.py"], {"a.py": limit}) == 1
    assert SCRIPT.shard_count(["a.py", "b.py"], {"a.py": limit, "b.py": 0.1}) == 2
    assert SCRIPT.shard_count(["a.py", "b.py", "c.py"], {"a.py": limit / 2, "b.py": limit / 2, "c.py": limit}) == 2
    # a file above the limit, whole (the parts of the jobs `realhub` and `timing`): a part of its own, nothing joins it
    big = {"a.py": limit + 1, "b.py": limit + 1, "c.py": 0.1}
    assert SCRIPT.oversized(list(big), big) == ["a.py", "b.py"]
    assert SCRIPT.shard_count(["a.py"], big) == 1
    assert SCRIPT.shard_count(list(big), big) == 3
    assert not SCRIPT.fits(list(big), 2, big)
    # the shards (`split`): such a file in pieces of at most the limit, and no shard above it, also not alone
    assert SCRIPT.SHARD_PLUGIN.pieces(limit, limit) == 1
    assert SCRIPT.SHARD_PLUGIN.pieces(limit + 1, limit) == 2
    assert SCRIPT.SHARD_PLUGIN.pieces(limit * 3, limit) == 3
    assert SCRIPT.shard_count(["a.py"], big, split=True) == 2
    assert not SCRIPT.fits(["a.py"], 1, big, split=True)
    assert not SCRIPT.fits(list(big), 3, big, split=True)  # a piece of a.py and one of b.py would share a shard
    assert SCRIPT.shard_count(list(big), big, split=True) == 4
    # without a file above the limit `split` changes nothing
    small = {"a.py": limit / 2, "b.py": limit / 2, "c.py": limit}
    assert SCRIPT.shard_count(list(small), small, split=True) == SCRIPT.shard_count(list(small), small) == 2
    # beyond the most shards a run gets: capped, and the count does not fit (`budget_notes` names it)
    files = [f"t{index}.py" for index in range(SCRIPT.MAX_SHARDS + 1)]
    capped = dict.fromkeys(files, limit)
    assert SCRIPT.shard_count(files, capped) == SCRIPT.MAX_SHARDS
    assert not SCRIPT.fits(files, SCRIPT.MAX_SHARDS, capped)
    assert SCRIPT.MAX_SHARDS <= 256  # GitHub's most jobs of one matrix


def test_the_shard_count_never_skips_a_count_that_fits() -> None:
    """Review 2 of #2201 at 16fd001e: `fits` with `split` tolerates `SPLIT_TOLERANCE` above the limit, and the bound
    `shard_count` starts at uses the same tolerated limit, so at the boundary it returns the fewest count that fits."""
    limit = SCRIPT.SHARD_SECONDS
    boundary = {"a.py": 100.0, "b.py": limit - 100.0 + 1e-8}
    assert sum(boundary.values()) > limit
    assert SCRIPT.fits(list(boundary), 1, boundary, split=True)
    assert SCRIPT.shard_count(list(boundary), boundary, split=True) == 1
    # 517 files of 0.1 s and one of 128.3 s: their float sum is just above 180
    many = {f"t{index}.py": 0.1 for index in range(517)} | {"big.py": 128.3}
    assert sum(many.values()) > limit
    assert SCRIPT.fits(list(many), 1, many, split=True)
    assert SCRIPT.shard_count(list(many), many, split=True) == 1
    # beyond the tolerance: two shards, and the bound without `split` stays the exact limit
    over = {"a.py": 100.0, "b.py": limit - 100.0 + 1e-3}
    assert not SCRIPT.fits(list(over), 1, over, split=True)
    assert SCRIPT.shard_count(list(over), over, split=True) == 2
    assert not SCRIPT.fits(list(boundary), 1, boundary)
    assert SCRIPT.shard_count(list(boundary), boundary) == 2


def test_the_shard_count_counts_with_seconds_of_any_size() -> None:
    """Review 2 of #2201 at 16fd001e: two files of `1e308` overflowed the bound of `shard_count` (`math.ceil` of
    infinity), and `pieces` built a count beyond every shard; both are capped, so the plan ends at `MAX_SHARDS`, which
    `budget_notes` names. The table and the reports refuse such seconds (`pytest_shard.MAX_SECONDS`)."""
    huge = {"a.py": 1e308, "b.py": 1e308}
    assert SCRIPT.shard_count(list(huge), huge, split=True) == SCRIPT.MAX_SHARDS
    assert not SCRIPT.fits(list(huge), SCRIPT.MAX_SHARDS, huge, split=True)
    assert SCRIPT.shard_count(list(huge), huge) == 2  # whole: a part of its own each
    assert SCRIPT.SHARD_PLUGIN.pieces(1e30, SCRIPT.SHARD_SECONDS) == SCRIPT.SHARD_PLUGIN.MAX_PIECES
    # the most a table holds plans without the cap: 480 pieces of 180
    assert SCRIPT.SHARD_PLUGIN.pieces(SCRIPT.SHARD_PLUGIN.MAX_SECONDS, SCRIPT.SHARD_SECONDS) == 480


def test_a_suite_beyond_the_most_shards_is_named(tmp_path: Path) -> None:
    root = tree(tmp_path)
    names = [f"hub/test_{index}.py" for index in range(SCRIPT.MAX_SHARDS + 1)]
    for name in names:
        (root / "tests/platform" / name).write_text("")
    table = {"files": dict.fromkeys(names, SCRIPT.SHARD_SECONDS)}
    SCRIPT.SHARD_PLUGIN.write_seconds(root / SCRIPT.TESTS / SCRIPT.SHARD_TABLE, table["files"])
    assert SCRIPT.whole_suite_shards(root) == SCRIPT.MAX_SHARDS
    assert [note for note in SCRIPT.budget_notes([SCRIPT.TESTS], root) if "MAX_SHARDS" in note]


def test_the_whole_suite_gets_the_fewest_shards_its_measured_seconds_allow() -> None:
    """The whole suite runs in the fewest shards that keep each within `SHARD_SECONDS`: every test file of
    `tests/platform` as the shard plugin deals them out, a file the committed table lacks at the plugin's default,
    computed on every run (`whole_suite_shards`), so a new test file raises the count instead of crowding the shards.
    A pinned count went stale: on 14 December 388 files the table lacked put 28 shards at up to 672 worker-seconds, and
    every shard of the manual run 49248094058 on develop ran out of its 9 minutes. The files of the job `realhub` are
    no shard's (`_shard_files`). A file above `SHARD_SECONDS` runs in pieces of its tests (`pytest_shard.deal`, the
    workflow's `PYTEST_SHARD_SPLIT`), so no shard holds more, also not one with a single file."""
    files = SCRIPT._shard_files(REPO_ROOT, [SCRIPT.TESTS])
    seconds = SCRIPT._seconds(REPO_ROOT)
    count = SCRIPT.whole_suite_shards(REPO_ROOT)
    assert count == SCRIPT.shard_count(files, seconds, split=True)
    # every test file goes to its shards, as many as its pieces, and every shard of the matrix exists
    dealt = SCRIPT.SHARD_PLUGIN.deal(files, count, seconds, SCRIPT.SHARD_SECONDS)
    assert sorted(dealt) == sorted(set(files))
    assert {shard for shards in dealt.values() for shard in shards} <= set(range(1, count + 1))
    for name, shards in dealt.items():
        assert len(shards) == SCRIPT.SHARD_PLUGIN.pieces(SCRIPT._measured(name, seconds), SCRIPT.SHARD_SECONDS)
    loads = [0.0] * count
    for name, shards in dealt.items():
        for shard in shards:
            loads[shard - 1] += SCRIPT._measured(name, seconds) / len(shards)
    assert 1 <= count <= SCRIPT.MAX_SHARDS
    if count < SCRIPT.MAX_SHARDS:  # the fewest that fit: one fewer does not
        assert SCRIPT.fits(files, count, seconds, split=True)
        assert max(loads) <= SCRIPT.SHARD_SECONDS * (1 + 1e-9)
        assert count == 1 or not SCRIPT.fits(files, count - 1, seconds, split=True)
        # files beyond the room the count leaves raise it
        total = sum(SCRIPT._measured(name, seconds) for name in set(files))
        room = count * SCRIPT.SHARD_SECONDS - total
        added = [f"new/test_{index}.py" for index in range(int(room // SCRIPT.SHARD_PLUGIN.DEFAULT_SECONDS) + 1)]
        assert SCRIPT.shard_count([*files, *added], seconds, split=True) > count
    # the job `runner` starts `SHARD_WORKERS` workers and splits the files above `SHARD_SECONDS` as `plan` counts them
    workflow = (REPO_ROOT / ".github/workflows/platform-runner.yml").read_text(encoding="utf-8")
    assert re.findall(r"-p pytest_shard -n (\d+)\s+--ignore=tests/platform/tool/realhub", workflow) == [
        str(SCRIPT.SHARD_WORKERS)
    ]
    env = yaml.safe_load(workflow)["jobs"]["runner"]["env"]
    assert float(env[SCRIPT.SHARD_PLUGIN.SPLIT_VARIABLE]) == SCRIPT.SHARD_SECONDS
    # The bounds below were measured with four workers per shard: a shard's time follows the worker-seconds each worker
    # holds, so they are checked for a shard of four workers holding as much per worker as one of `SHARD_WORKERS`
    # (`four`), at most 360 / 4 per worker. The heaviest shard of the plan, a piece of a split file included, keeps
    # them.
    per_worker = SCRIPT.SHARD_SECONDS / SCRIPT.SHARD_WORKERS
    assert per_worker <= 360 / 4
    four = 4 * per_worker
    assert 4 * max(loads) / SCRIPT.SHARD_WORKERS <= four * (1 + 1e-9)
    # 10 % below the 360 s of tests estimated on 8 December, by the fit and by the plain ratio of that day
    assert max(112 + 0.313 * four, 0.442 * four) <= 0.9 * 360
    # within the 390 s of tests a 9-minute job leaves after 2.5 minutes of setup, also on the slowest runner of
    # 9 December (0.745 s per worker-second: 467 s for 627 worker-seconds of the table renewed that day)
    assert 0.745 * four <= 390
    # 5 % below the 9 minutes also on the runners of 14 December (run 49291998056: about 1.0 s per worker-second, 465 s
    # for 96 % of a shard of 484, after up to 144 s of setup), where 484 worker-seconds per shard ran out of time
    assert 144 + 1.0 * four <= 0.95 * 540


def test_the_timing_parts_deal_their_files_by_measured_seconds(tmp_path: Path) -> None:
    """Only the files with a test marked `timing` (a decorator or a module mark), dealt out by the timing table in the
    fewest parts that keep each within `TIMING_SECONDS`; a selection without such a file has no part."""
    tests = tmp_path / "tests/platform"
    (tests / "hub").mkdir(parents=True)
    files = {
        "hub/test_slow.py": "@pytest.mark.timing\ndef test_a(): ...\n",
        "hub/test_module.py": "pytestmark = [pytest.mark.timing]\n",
        "test_half.py": "@pytest.mark.timing\ndef test_b(): ...\n",
        "test_plain.py": "def test_c(): ...\n",
    }
    for name, text in files.items():
        (tests / name).write_text(text)
    assert SCRIPT.timing_files(tmp_path, ["tests/platform"]) == [
        "hub/test_module.py",
        "hub/test_slow.py",
        "test_half.py",
    ]
    limit = SCRIPT.TIMING_SECONDS
    measured = {"hub/test_slow.py": limit, "hub/test_module.py": limit / 2, "test_half.py": limit / 2}
    SCRIPT.SHARD_PLUGIN.write_seconds(tests / SCRIPT.TIMING_TABLE, measured)
    assert SCRIPT.timing_parts(tmp_path, ["tests/platform"]) == [
        ["tests/platform/hub/test_slow.py"],
        ["tests/platform/hub/test_module.py", "tests/platform/test_half.py"],
    ]
    assert SCRIPT.timing_parts(tmp_path, ["tests/platform/test_plain.py"]) == []


def test_the_timing_parts_of_this_repository_keep_their_budget() -> None:
    """Every file of this repository with a test marked `timing` runs in exactly one part, each part within
    `TIMING_SECONDS` of the committed timing table (a file above it alone), and the table names no other file."""
    root = SCRIPT.REPO_ROOT
    files = SCRIPT.timing_files(root, [SCRIPT.TESTS])
    parts = SCRIPT.timing_parts(root, [SCRIPT.TESTS])
    assert sorted(path for part in parts for path in part) == [f"{SCRIPT.TESTS}/{name}" for name in files]
    seconds = SCRIPT.SHARD_PLUGIN.load_seconds(root / SCRIPT.TESTS / SCRIPT.TIMING_TABLE)
    assert set(seconds) <= set(files)
    for part in parts:
        names = [path.removeprefix(f"{SCRIPT.TESTS}/") for path in part]
        load = sum(seconds.get(name, SCRIPT.SHARD_PLUGIN.DEFAULT_SECONDS) for name in names)
        assert load <= SCRIPT.TIMING_SECONDS or len(names) == 1, (part, load)


def test_the_realhub_parts_of_this_repository_keep_their_budget() -> None:
    """Every test file of tests/platform/tool/realhub runs in exactly one part of the job `realhub`, each part within
    `REALHUB_SECONDS` of the shard table for its two workers - no file holds more, so no part exceeds it - and none of
    them in a shard: the whole suite's shard count is the one of every other test file."""
    root = SCRIPT.REPO_ROOT
    every = SCRIPT._test_files(root, [SCRIPT.TESTS])
    realhub = sorted(name for name in every if name.startswith(SCRIPT.SHARD_PLUGIN.REALHUB))
    assert realhub
    parts = SCRIPT.realhub_parts(root, [SCRIPT.TESTS])
    assert sorted(path for part in parts for path in part) == [f"{SCRIPT.TESTS}/{name}" for name in realhub]
    seconds = SCRIPT._seconds(root)
    for part in parts:
        names = [path.removeprefix(f"{SCRIPT.TESTS}/") for path in part]
        load = sum(SCRIPT._measured(name, seconds) for name in names)
        assert load <= SCRIPT.REALHUB_SECONDS, (part, load)
    assert SCRIPT.oversized(realhub, seconds, SCRIPT.REALHUB_SECONDS) == []
    assert SCRIPT._shard_files(root, [SCRIPT.TESTS]) == [name for name in every if name not in realhub]
    shard_files = SCRIPT._shard_files(root, [SCRIPT.TESTS])
    assert SCRIPT.whole_suite_shards(root) == SCRIPT.shard_count(shard_files, seconds, split=True)


def test_a_selection_without_realhub_files_has_no_realhub_part(tmp_path: Path) -> None:
    (tmp_path / "tests/platform/tool").mkdir(parents=True)
    (tmp_path / "tests/platform/tool/test_tool.py").write_text("def test_a(): ...\n")
    assert SCRIPT.realhub_parts(tmp_path, ["tests/platform"]) == []


GUARDED_TREE_CONFTEST = f"""
import sys
sys.path.insert(0, {str(REPO_ROOT)!r})
from tests.platform import timing_guard


def pytest_collection_modifyitems(config, items):
    timing_guard.check(config, items)
"""
"""The conftest of a throwaway `tests/platform` tree: the guard of the platform suites, as `tests/platform/conftest.py`
calls it, over the tree's own collection."""

MISSED_FORMS = {
    "test_from_import.py": "from pytest import mark\n\n\n@mark.timing\ndef test_a():\n    pass\n",
    "test_param.py": (
        "import pytest\n\n\n"
        "@pytest.mark.parametrize('n', [pytest.param(1, marks=pytest.mark.timing)])\ndef test_b(n):\n    pass\n"
    ),
    "test_alias.py": "import pytest\n\nslow = pytest.mark.timing\n\n\n@slow\ndef test_c():\n    pass\n",
    "test_added.py": "def test_d():\n    pass\n",
    "timed_test.py": "import pytest\n\n\n@pytest.mark.timing\ndef test_e():\n    pass\n",
}
"""Tests marked `timing` that the plan of the job `timing` misses: in forms the text of the mark (`TIMING_MARK`) misses
- `test_added.py` gets its mark from the tree's conftest (`add_marker`) - and, with a mark the text finds, in a file
`timed_test.py`, which pytest collects (`*_test.py`, a default of `python_files`) but the plan's search for test files
(`test_*.py`) does not."""


FOUND_FORM = "import pytest\n\n\n@pytest.mark.timing\ndef test_a():\n    pass\n"
"""A test marked `timing` as the text of the mark finds it."""


COLLECT = [sys.executable, "-m", "pytest", "-c", "tests/platform/pytest.ini", "--collect-only", "-q"]


def _collect(tree: Path) -> subprocess.CompletedProcess[str]:
    """Collect the throwaway tree as CI collects the platform suites (`-c tests/platform/pytest.ini`)."""
    return subprocess.run(
        [*COLLECT, "-p", "no:cacheprovider"],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
    )


def _guarded_tree(root: Path, files: dict[str, str], conftest: str = "") -> Path:
    tests = root / "tests/platform"
    tests.mkdir(parents=True)
    (tests / "pytest.ini").write_text("[pytest]\nmarkers =\n    timing: a wall-clock bound\n")
    (tests / "conftest.py").write_text(GUARDED_TREE_CONFTEST + conftest)
    for name, text in files.items():
        (tests / name).write_text(text)
    return root


SKIPPING_TREE_CONFTEST = f"""
import sys
sys.path.insert(0, {str(REPO_ROOT)!r})
from tests.platform import timing_guard


def pytest_collection_modifyitems(config, items):
    timing_guard.skip_time_bounds(config, items)
"""
"""The conftest of a throwaway tree: the skip of the tests marked `timing`, as both suites' conftests call it."""

OVER_THE_BOUND = (
    "import pytest\n\n\n"
    "@pytest.mark.timing\ndef test_over_the_bound():\n    assert False, 'took longer than its bound'\n\n\n"
    "def test_of_the_software():\n    pass\n"
)
"""A test marked `timing` whose bound is broken, beside a test of the software."""


def _run_skipping_tree(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    root.mkdir(parents=True)
    (root / "pytest.ini").write_text("[pytest]\nmarkers =\n    timing: a wall-clock bound\n")
    (root / "conftest.py").write_text(SKIPPING_TREE_CONFTEST)
    (root / "test_bounds.py").write_text(OVER_THE_BOUND)
    (root / "response_times_recorder.py").write_text('"""Stands for the recorder of a measuring run."""\n')
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-c", "pytest.ini", "-p", "no:cacheprovider", "-rs", *extra],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_timing_test_is_skipped_outside_a_measuring_run_and_judged_in_one(tmp_path: Path) -> None:
    """A test of the software never fails for a time over a bound (docs/a38.md, ADR-3753): a test marked `timing` is
    skipped with the reason, also when `-m timing` selects it, and runs only in a measuring run of the response times,
    which loads the recorder (`scripts/measure_response_time.py`, `-p response_times_recorder`)."""
    plain = _run_skipping_tree(tmp_path / "plain")
    assert plain.returncode == 0, plain.stdout + plain.stderr
    assert "1 passed, 1 skipped" in plain.stdout, plain.stdout
    assert timing_guard.SKIPPED[:40] in plain.stdout, plain.stdout
    selected = _run_skipping_tree(tmp_path / "selected", "-m", "timing")
    assert selected.returncode == 0, selected.stdout + selected.stderr
    assert "1 skipped, 1 deselected" in selected.stdout, selected.stdout
    measuring = _run_skipping_tree(tmp_path / "measuring", "-p", timing_guard.MEASURING_PLUGIN)
    assert measuring.returncode == pytest.ExitCode.TESTS_FAILED, measuring.stdout + measuring.stderr
    assert "took longer than its bound" in measuring.stdout


def test_a_timing_test_whose_mark_the_plan_misses_stops_the_collection(tmp_path: Path) -> None:
    """A test marked `timing` in a form `timing_files` does not find would run in no job: the shards leave out every
    test marked `timing`, the job `timing` collects only the files of the plan. The guard of the platform suites
    (`tests/platform/timing_guard.py`) compares pytest's own marker with the plan and stops the collection naming each
    such test; a mark the plan finds collects as before."""
    found = _collect(_guarded_tree(tmp_path / "found", {"test_found.py": FOUND_FORM}))
    assert found.returncode == 0, found.stdout + found.stderr
    added = (
        "\n\ndef pytest_itemcollected(item):\n"
        "    if item.path.name == 'test_added.py':\n"
        "        import pytest\n"
        "        item.add_marker(pytest.mark.timing)\n"
    )
    missed = _collect(_guarded_tree(tmp_path / "missed", MISSED_FORMS, added))
    assert missed.returncode == pytest.ExitCode.USAGE_ERROR, missed.stdout + missed.stderr
    lost = (
        "test_from_import.py::test_a",
        "test_param.py::test_b[1]",
        "test_alias.py::test_c",
        "test_added.py::test_d",
        "timed_test.py::test_e",
    )
    for test in lost:
        assert test in missed.stderr, missed.stderr


def test_every_timing_part_stays_below_six_minutes() -> None:
    """A part of `TIMING_SECONDS` with the longest setup seen stays below `TIMING_PART_MINUTES` (6 of the job's 9), and
    no file of the committed timing table alone holds more, so no part of this repository needs more."""
    assert SCRIPT.TIMING_SECONDS + SCRIPT.TIMING_SETUP_SECONDS < SCRIPT.TIMING_PART_MINUTES * 60
    root = SCRIPT.REPO_ROOT
    seconds = SCRIPT.SHARD_PLUGIN.load_seconds(root / SCRIPT.TESTS / SCRIPT.TIMING_TABLE)
    assert SCRIPT.oversized(SCRIPT.timing_files(root, [SCRIPT.TESTS]), seconds, SCRIPT.TIMING_SECONDS) == []


def test_a_test_that_reads_a_changed_file_by_its_path_is_selected(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    top = "tests/platform/test_hygiene.py"
    # a path in a string; a docstring that only cites it reads nothing
    assert SCRIPT.affected(["docs/platform/billing/prices.json"], root) == ["tests/platform/hub/billing", top]
    # a path joined from parts names every file below it, also when it starts with a string
    assert SCRIPT.affected(["web/src/ui/screens/Task.tsx"], root) == ["tests/platform/hub/core", top]
    assert SCRIPT.affected(["web/src/ui/parts/Part.tsx"], root) == ["tests/platform/hub/core", top]
    # a directory read as a whole by its bare name
    assert "tests/platform/guest" in SCRIPT.affected(["contracts/requests/x.json"], root)
    # a data file of a package that names the changed file: that package's tests
    assert "tests/platform/runner" in SCRIPT.affected(["src/agent_hub/crypto/aead.py"], root)
    # too general a prefix names nothing (`docs/platform` alone is no read of a document)
    assert SCRIPT.affected(["docs/platform/KONZEPT.md"], root) == [top]
    assert SCRIPT._strings("def (:\n") == "def (:\n"  # a module that does not parse is read as text


def test_a_partial_run_gates_the_modules_it_changed_and_those_of_its_changed_tests(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    assert SCRIPT.plan(["tests/platform/guest/test_attach.py", "tests/platform/gone/x.py"], root)["cover"] == []
    assert SCRIPT._cover(["tests/platform/guest/test_attach.py", "src/agent_hub/x.py", "docs/x.md"], root) == [
        "src/agent_guest/attach.py",
        "src/agent_hub/x.py",
    ]
    (root / "src/agent_guest/__init__.py").write_text("")
    (root / "tests/platform/guest/test_pkg.py").write_text("import agent_guest\n")
    assert SCRIPT._cover(["tests/platform/guest/test_pkg.py"], root) == ["src/agent_guest/__init__.py"]
    # an import names its module, not the packages above it (whose `__init__.py` every test of the package runs); a
    # name defined in a module names that module; a name outside the gated sources gates nothing
    (root / "tests/platform/runner/terminal/test_names.py").write_text(
        "from agent_runner.terminal import requests\nfrom agent_guest.attach import KEY\nimport json\n"
        "from agent_cli import cli\nfrom agent_nowhere import thing\n"
    )
    assert SCRIPT._tested(["tests/platform/runner/terminal/test_names.py"], root) == [
        "src/agent_guest/attach.py",
        "src/agent_runner/terminal/requests.py",
    ]
    narrow = SCRIPT.plan(["tests/platform/runner/terminal/test_names.py"], root)
    assert narrow["targets"] != ["tests/platform"]


def test_a_renamed_module_counts_with_its_old_path(tmp_path: Path) -> None:
    root = tmp_path

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    (root / "src/agent_hub").mkdir(parents=True)
    (root / "src/agent_hub/old.py").write_text("VALUE = 1\n" * 20)
    git("init", "-q")
    git("add", ".")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "a")
    git("mv", "src/agent_hub/old.py", "src/agent_hub/new.py")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b")
    assert SCRIPT.changed("HEAD~1", root) == ["src/agent_hub/new.py", "src/agent_hub/old.py"]


def test_a_change_reaches_the_tests_of_registries_data_and_gated_modules(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    # an area the registry loads by its name: the tests that build the whole hub
    assert "tests/platform/tool/realhub" in SCRIPT.affected(["src/agent_hub/area/routes.py"], root)
    # test data read from another directory by a path relative to the reader
    assert "tests/platform/runner/metrics" in SCRIPT.affected(["tests/platform/guest/metrics/fixtures/dev"], root)
    # test data read through a harness that another directory imports
    assert "tests/platform/runner/usage" in SCRIPT.affected(["tests/platform/runner/vm/fixtures/list.jsonl"], root)
    # a changed test gates the modules it imports, so their tests run too
    assert "tests/platform/runner" in SCRIPT.affected(["tests/platform/hub/stream/kit.py"], root)


def test_code_outside_src_on_its_own_root_links_a_change_to_its_tests(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    # src -> scripts/probes/probelib -> the probe tests
    assert "tests/platform/probes" in SCRIPT.affected(["src/agent_runner/github/signing.py"], root)
    # a changed probe test gates the module of the probe library it imports, not the package above it
    assert SCRIPT._cover(["tests/platform/probes/test_github_identity.py"], root) == [
        "scripts/probes/probelib/github_identity.py",
    ]


def test_a_data_file_of_a_package_reaches_the_tests_of_the_modules_that_load_it(tmp_path: Path) -> None:
    root = tree(tmp_path)
    _graph(root)
    SCRIPT.importers.cache_clear()
    SCRIPT._readers.cache_clear()
    assert "tests/platform/atk" in SCRIPT.affected(["src/agent_doubles/model/scenarios/hello.json"], root)
    assert SCRIPT.affected(["src/agent_gone/x.json"], root) == ["tests/platform"]  # an unknown package: everything
