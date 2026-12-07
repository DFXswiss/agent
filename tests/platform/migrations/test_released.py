"""`released.txt` of every migration series and the uniqueness of IDs across series (ADR-504 sections 4, 6 and 7).

- Every series of `.agent/migrations.json` keeps `released.txt` in its directory: the first line `# seed <release>`,
  then comments and `<stem> <release>` lines, each stem once (`migration_numbers.parse_released`, the reader of the
  check and the keeper).
- A released migration is never renamed or removed: every listed stem is a file of its series. A repair of a duplicate
  on develop that moved a released file fails here.
- IDs are unique across the series that `.agent/migration-ids.json` names, apart from a pair a release shipped (both
  stems listed): the loaders see only their own series, so two files with the same ID in two series stop no loader.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from agent_runner.github.migration_numbers import ID_FILE_RE, IDS_PATH, RELEASED_NAME, Released, parse_released

ROOT = Path(__file__).resolve().parents[3]


def _series() -> dict[str, Path]:
    declared = json.loads((ROOT / ".agent" / "migrations.json").read_text(encoding="utf-8"))
    return {entry["name"]: ROOT / entry["dir"] for entry in declared["series"]}


def _with_ids() -> list[str]:
    path = ROOT / IDS_PATH
    if not path.is_file():
        return []
    names: list[str] = json.loads(path.read_text(encoding="utf-8"))["series"]
    return names


def shared_ids(series: Mapping[str, list[str]], released: Mapping[str, Released]) -> list[tuple[int, list[str]]]:
    """The IDs that more than one file of the given series has (`series`: name -> file names), with those files as
    `<series>/<file>`; a set of files that are all released is exempt."""
    files: dict[int, list[tuple[str, str]]] = {}
    for name, names in series.items():
        for file in names:
            match = ID_FILE_RE.fullmatch(file)
            if match is not None:
                files.setdefault(int(match["version"]), []).append((name, file))
    found: list[tuple[int, list[str]]] = []
    for version, owners in sorted(files.items()):
        if len(owners) < 2:
            continue
        stems = [(name, file.removesuffix(".sql")) for name, file in owners]
        if all(stem in released.get(name, Released()).stems for name, stem in stems):
            continue
        found.append((version, [f"{name}/{file}" for name, file in owners]))
    return found


@pytest.mark.parametrize("name", sorted(_series()))
def test_every_series_keeps_released_txt_with_its_seed(name: str) -> None:
    raw = (_series()[name] / RELEASED_NAME).read_bytes()
    record = parse_released(raw)
    assert record.seed is not None, f"{name}: the first line is not '# seed <release>'"
    assert record.stems, f"{name}: no migration is listed"
    lines = [line for line in raw.decode("utf-8").splitlines() if line.strip() and not line.startswith("#")]
    assert len(lines) == len(record.stems), f"{name}: a stem is listed twice or a line does not fit"


@pytest.mark.parametrize("name", sorted(_series()))
def test_a_released_migration_is_never_renamed_or_removed(name: str) -> None:
    directory = _series()[name]
    record = parse_released((directory / RELEASED_NAME).read_bytes())
    files = {path.name.removesuffix(".sql") for path in directory.glob("*.sql")}
    gone = sorted(set(record.stems) - files)
    assert gone == [], f"{name}: released migrations renamed or removed: {gone}"


def test_ids_are_unique_across_the_id_series() -> None:
    series = _series()
    names = {name: sorted(path.name for path in series[name].glob("*.sql")) for name in _with_ids()}
    released = {name: parse_released((series[name] / RELEASED_NAME).read_bytes()) for name in names}
    assert shared_ids(names, released) == []


def test_shared_ids_names_an_unreleased_pair_and_spares_a_released_one() -> None:
    a, b = 20261203101530, 20261203120000
    series = {
        "runner": [f"{a}_cordon.sql", f"{b}_quota.sql", "0001_runner.sql", "notes.txt"],
        "hub": [f"{a}_links.sql", f"{b}_quota.sql"],
    }
    released = {"runner": Released({f"{b}_quota": 50}, 48), "hub": Released({f"{b}_quota": 50}, 48)}
    assert shared_ids(series, released) == [(a, [f"runner/{a}_cordon.sql", f"hub/{a}_links.sql"])]
    assert shared_ids(series, {}) == [
        (a, [f"runner/{a}_cordon.sql", f"hub/{a}_links.sql"]),
        (b, [f"runner/{b}_quota.sql", f"hub/{b}_quota.sql"]),
    ]
