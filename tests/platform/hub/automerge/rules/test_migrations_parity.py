"""Parity of the hub's reading of the migration series (`agent_hub.automerge.rules.migrations`, ADR-1316 P5) with the
device's originals (`agent_runner.github.migration_numbers.read_series`, `relevant`, and the facts
`agent_runner.github.automerge.migrations_state` and `migration_files`), as ADR-1137 section 5 does for
`pulls.a38_reviews`: the same files of the base give the same series or the same refusal, the same facts."""

from __future__ import annotations

import asyncio
import itertools
import json
from typing import Any

import pytest

from agent_hub.automerge.rules import migrations
from agent_runner.github import migration_numbers as device
from agent_runner.github.client import GitHubError
from tests.platform.hub.automerge.rules import device_original as device_automerge

from .fake_github import FakeGitHub, contents

REPO, BASE = "o/r", "develop"
HUB = {"name": "hub", "dir": "src/agent_hub/db/migrations"}
RUNNER = {"name": "runner", "dir": "src/agent_runner/store/migrations"}
DECLARATIONS: list[bytes | None] = [
    None,
    json.dumps({"series": [HUB, RUNNER]}).encode(),
    json.dumps({"series": [HUB]}).encode(),
    b"not json",
    b" " * 8193,
    json.dumps([]).encode(),
    json.dumps({"series": [], "x": 1}).encode(),
    json.dumps({"series": []}).encode(),
    json.dumps({"series": [HUB] * 9}).encode(),
    json.dumps({"series": ["x"]}).encode(),
    json.dumps({"series": [{"name": "hub"}]}).encode(),
    json.dumps({"series": [{"name": "Hub", "dir": "a"}]}).encode(),
    json.dumps({"series": [{"name": 5, "dir": "a"}]}).encode(),
    json.dumps({"series": [{"name": "hub", "dir": "a/../b"}]}).encode(),
    json.dumps({"series": [{"name": "hub", "dir": "./a"}]}).encode(),
    json.dumps({"series": [{"name": "hub", "dir": "/a"}]}).encode(),
    json.dumps({"series": [{"name": "hub", "dir": 5}]}).encode(),
    json.dumps({"series": [HUB, {"name": "hub", "dir": "b"}]}).encode(),
    json.dumps({"series": [HUB, {"name": "other", "dir": HUB["dir"]}]}).encode(),
]
IDS: list[bytes | None] = [
    None,
    json.dumps({"series": ["hub"]}).encode(),
    json.dumps({"series": ["hub", "runner"]}).encode(),
    b"not json",
    b" " * 8193,
    json.dumps({"series": ["hub"], "x": 1}).encode(),
    json.dumps({"series": []}).encode(),
    json.dumps({"series": "hub"}).encode(),
    json.dumps({"series": ["hub", "hub"]}).encode(),
    json.dumps({"series": ["unknown"]}).encode(),
    json.dumps({"series": [5]}).encode(),
]


def files(declaration: bytes | None, ids: bytes | None) -> FakeGitHub:
    answers: dict[str, Any] = {}
    if declaration is not None:
        answers[f"/repos/{REPO}/contents/{device.SERIES_PATH}"] = contents(declaration)
    if ids is not None:
        answers[f"/repos/{REPO}/contents/{device.IDS_PATH}"] = contents(ids)
    return FakeGitHub(answers=answers)


def outcome(call: Any) -> Any:
    try:
        return ("series", call())
    except (device.SeriesError, migrations.SeriesError) as error:
        return ("error", str(error), error.pointer, error.path)


@pytest.mark.parametrize(("declaration", "ids"), list(itertools.product(DECLARATIONS, IDS)))
def test_the_series_of_a_base_read_alike(declaration: bytes | None, ids: bytes | None) -> None:
    client: Any = files(declaration, ids)
    expected = outcome(lambda: asyncio.run(device.read_series(client, REPO, BASE)))
    found = outcome(lambda: migrations.series_of(declaration, ids))
    if expected[0] == "series":
        expected = ("series", [(entry.name, entry.dir, entry.ids) for entry in expected[1]])
    if found[0] == "series":
        found = ("series", [(entry.name, entry.dir, entry.ids) for entry in found[1]])
    assert found == expected


PATHS = (
    "src/agent_hub/db/migrations/0001_a.sql",
    "src/agent_hub/db/migrations/sub/0001_a.sql",
    "src/agent_hub/db/migrations/README.md",
    "src/agent_runner/store/migrations/20261215000000_b.sql",
    "docs/x.sql",
    "x.sql",
    "",
)


@pytest.mark.parametrize("declaration", DECLARATIONS)
def test_the_facts_on_the_series_agree(declaration: bytes | None) -> None:
    client: Any = files(declaration, None)
    try:
        series: tuple[migrations.Series, ...] | None = migrations.series_of(declaration, None)
    except migrations.SeriesError:
        series = None
    for size in range(3):
        for chosen in itertools.combinations(PATHS, size):
            paths = list(chosen)
            expected = asyncio.run(device_automerge.migration_files(client, REPO, BASE, paths))
            assert migrations.migration_files(series, paths) == expected, paths
            if series is not None:
                for previous in PATHS[:2]:
                    pairs = [(path, previous) for path in paths]
                    changes = [device.Change(path, "renamed", previous) for path in paths]
                    device_series = [device.Series(entry.name, entry.dir, entry.ids) for entry in series]
                    assert migrations.relevant(series, pairs) == device.relevant(device_series, changes)
    assert migrations.migration_files(series, None) == asyncio.run(
        device_automerge.migration_files(client, REPO, BASE, None)
    )
    for statuses in ([], [{"context": "agent/migrations", "state": s} for s in ("success", "pending", "error")][:2],
                     [{"context": "agent/migrations", "state": "failure"}], [{"context": "other", "state": "success"}],
                     [{"context": "agent/migrations", "state": "pending"}]):  # fmt: skip
        expected_state = asyncio.run(device_automerge.migrations_state(client, REPO, BASE, statuses))
        try:
            declared = bool(migrations.series_of(declaration, None))
        except migrations.SeriesError:
            declared = True
        assert migrations.migrations_state(declared, statuses) == expected_state


def test_a_series_that_does_not_read_counts_as_touched() -> None:
    client: Any = FakeGitHub(answers={f"/repos/{REPO}/contents/{device.SERIES_PATH}": GitHubError("unreachable")})
    expected = asyncio.run(device_automerge.migration_files(client, REPO, BASE, ["a.sql"]))
    assert migrations.migration_files(None, ["a.sql"]) == expected is True


@pytest.mark.parametrize(
    "data",
    [
        {"encoding": "base64", "content": "eyJhIjogMX0="},
        {"encoding": "base64", "content": "!!!"},
        {"encoding": "base64", "content": "abc"},
        {"encoding": "utf-8", "content": "x"},
        {"encoding": "base64", "content": 5},
        [],
    ],
)
def test_the_contents_of_a_file_decode_alike(data: Any) -> None:
    try:
        expected: Any = device._contents(data)
    except GitHubError as error:
        expected = ("error", error.kind)
    try:
        found: Any = migrations.contents(data)
    except ValueError as error:
        found = ("error", str(error))
    assert found == expected
