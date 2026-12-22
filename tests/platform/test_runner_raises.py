"""The runner version counts one file per raise (KONZEPT E-89, ADR-1299 amendment of 2026-12-22, ADR-1932).

The released raises 2 to 11 are frozen in `agent_hub.device.runner_version.RAISES` with their numbers; every later
raise is one file of `runner_raises/`, shipped by the hub and, byte for byte, by the runner. The runner version of a
release is the frozen version plus the number of files, on both sides. What fails here:

- a frozen raise that changed, or a gap in the frozen numbers;
- a raise file out of form (name, keys, kind, reason), or one the two packages do not ship alike;
- a runner version of the runner and of the hub's count that differ, or that are not the frozen version plus the files;
- a `MINIMUM` above the runner version or outside the frozen raises, and `REVIEW2_MODELS_RUNNER` outside them;
- a package that does not ship its raise files;
- an entry of a raise directory that is neither its `README.md` nor a raise file (`stray`).

That a raise file is never removed, renamed or frozen out of merge order is the guard `scripts/runner_raises.py`, which
`scripts/light_consistency.py platform` runs with develop's history (`tests/platform/test_runner_raises_guard.py`).
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from agent_hub.automerge.rules import policy
from agent_hub.device import runner_version
from agent_runner.sync import ws as runner_ws

REPO_ROOT = Path(__file__).resolve().parents[2]
HUB_DIR = REPO_ROOT / "src" / "agent_hub" / runner_version.RAISES_DIR
RUNNER_DIR = REPO_ROOT / "src" / "agent_runner" / runner_ws.RAISES_DIR
FROZEN = (
    (2, "ADR-1316", runner_version.RULE),
    (3, "ADR-1417", runner_version.RULE),
    (4, "ADR-1517", runner_version.RULE),
    (5, "ADR-1490", runner_version.RULE),
    (6, "ADR-1836", runner_version.VM),
    (7, "ADR-1882", runner_version.RULE),
    (8, "ADR-1417", runner_version.RULE),
    (9, "ADR-1892", runner_version.RULE),
    (10, "ADR-1316", runner_version.RULE),
    (11, "ADR-2054", runner_version.RULE),
)
"""The released raises as they were frozen on 2026-12-22: a freeze of a later raise file appends here, nothing else
changes."""
RULE_FILE = {"kind": "rule", "reason": "a runner of the previous version drops a new notice"}


def write(directory: Path, name: str, data: object = RULE_FILE) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_frozen_raises_are_pinned_and_gapless() -> None:
    assert [(number, found.adr, found.kind) for number, found in sorted(runner_version.RAISES.items())] == list(FROZEN)
    assert sorted(runner_version.RAISES) == list(range(2, runner_version.FROZEN_VERSION + 1))
    assert runner_version.FROZEN_VERSION == runner_ws.FROZEN_VERSION == FROZEN[-1][0]
    assert all(found.reason.strip() for found in runner_version.RAISES.values())


def test_the_runner_and_the_hub_ship_the_same_raise_files() -> None:
    """A byte copy, as `vm_packages.json`: the hub imports nothing of the runner (`test_import_boundaries.py`), so each
    package reads its own."""
    hub, runner = runner_version.raise_files(HUB_DIR), runner_version.raise_files(RUNNER_DIR)
    assert hub == runner
    assert runner_ws.raise_count(RUNNER_DIR) == len(runner)
    for name in hub:
        assert (HUB_DIR / name).read_bytes() == (RUNNER_DIR / name).read_bytes(), name
    assert (HUB_DIR / "README.md").read_bytes() == (RUNNER_DIR / "README.md").read_bytes()
    assert runner_version.raise_files() == hub  # the package data the hub reads at import is this directory
    assert runner_ws.raise_count() == len(runner)


def stray(directory: Path) -> list[str]:
    """Every entry of a raise directory but its `README.md` and the raise files: a subdirectory, a name in another case
    or with another ending, which `raise_files` would not count."""
    return sorted(
        path.relative_to(directory).as_posix()
        for path in directory.rglob("*")
        if path.is_dir()
        or path.parent != directory
        or not (path.name == "README.md" or runner_version.RAISE_NAME.fullmatch(path.name))
    )


def test_a_raise_directory_holds_nothing_else() -> None:
    assert stray(HUB_DIR) == []
    assert stray(RUNNER_DIR) == []


def test_the_scan_finds_every_stray_entry(tmp_path: Path) -> None:
    for name in ("ADR-2100.JSON", "ADR-2100", "ADR-2100.json.txt", "README.md", "PR-7.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    write(tmp_path / "sub", "ADR-2101.json")
    assert stray(tmp_path) == ["ADR-2100", "ADR-2100.JSON", "ADR-2100.json.txt", "sub", "sub/ADR-2101.json"]


def test_every_raise_file_is_in_form() -> None:
    for name in runner_version.raise_files(HUB_DIR):
        found = runner_version.read_raise(HUB_DIR / name)
        assert found.kind in (runner_version.VM, runner_version.RULE), name
        assert found.adr == name.removesuffix(".json")


def test_the_runner_version_is_the_frozen_version_plus_the_files_on_both_sides() -> None:
    assert runner_ws.FROZEN_VERSION + runner_ws.raise_count(RUNNER_DIR) == runner_ws.RUNNER_VERSION
    assert runner_version.version_of(runner_version.raise_files(HUB_DIR)) == runner_version.RELEASE_VERSION
    assert runner_version.RELEASE_VERSION == runner_ws.RUNNER_VERSION


def test_the_minimum_and_the_review2_version_point_into_the_frozen_raises() -> None:
    assert runner_version.MINIMUM <= runner_ws.RUNNER_VERSION
    assert runner_version.MINIMUM in runner_version.RAISES
    assert runner_version.RAISES[runner_version.MINIMUM].kind == runner_version.VM
    assert policy.REVIEW2_MODELS_RUNNER in runner_version.RAISES


def test_two_raise_files_count_the_same_in_either_order(tmp_path: Path) -> None:
    """Two pull requests that each add a file: whichever merges first, the release counts both."""
    first, second = tmp_path / "first", tmp_path / "second"
    write(first, "ADR-1965.json")
    write(first, "PR-2059.json")
    write(second, "PR-2059.json")
    write(second, "ADR-1965.json")
    (first / "README.md").write_text("not a raise", encoding="utf-8")
    assert runner_version.raise_files(first) == runner_version.raise_files(second) == ["ADR-1965.json", "PR-2059.json"]
    assert runner_ws.raise_count(first) == runner_ws.raise_count(second) == 2
    assert runner_version.version_of(runner_version.raise_files(first)) == runner_version.FROZEN_VERSION + 2
    assert runner_ws.FROZEN_VERSION + runner_ws.raise_count(second) == runner_ws.FROZEN_VERSION + 2


def test_a_missing_directory_holds_no_raise(tmp_path: Path) -> None:
    assert runner_version.raise_files(tmp_path / "absent") == []
    assert runner_ws.raise_count(tmp_path / "absent") == 0
    assert runner_version.version_of([]) == runner_version.FROZEN_VERSION


def test_a_raise_file_is_read_with_its_kind_and_reason(tmp_path: Path) -> None:
    found = runner_version.read_raise(write(tmp_path, "PR-2096.json", {"kind": "vm", "reason": "a new VM order"}))
    assert found == runner_version.Raise("PR-2096", runner_version.VM, "a new VM order")


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("adr-1965.json", RULE_FILE, "not ADR-<n>.json or PR-<n>.json"),
        ("ADR-0965.json", RULE_FILE, "not ADR-<n>.json or PR-<n>.json"),
        ("ADR-1965-b.json", RULE_FILE, "not ADR-<n>.json or PR-<n>.json"),
        ("ADR-1965.json", ["rule"], "exactly kind and reason"),
        ("ADR-1965.json", {**RULE_FILE, "number": 12}, "exactly kind and reason"),
        ("ADR-1965.json", {"kind": "business", "reason": "x"}, "is not vm or rule"),
        ("ADR-1965.json", {"kind": "rule", "reason": " "}, "1 to 400 characters"),
        ("ADR-1965.json", {"kind": "rule", "reason": 3}, "1 to 400 characters"),
        ("ADR-1965.json", {"kind": "rule", "reason": "x" * 401}, "1 to 400 characters"),
    ],
)
def test_a_raise_file_out_of_form_is_refused(tmp_path: Path, name: str, data: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        runner_version.read_raise(write(tmp_path, name, data))


def test_both_packages_ship_their_raise_files() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["setuptools"]
    for package in ("agent_hub", "agent_runner"):
        assert f"{runner_version.RAISES_DIR}/*.json" in data["package-data"][package], package
