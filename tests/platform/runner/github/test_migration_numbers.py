"""Migration numbers of a pull request against its base (HOT-54, `agent_runner.github.migration_numbers`): the
declaration of the series, the findings, the overlaps with other pull requests, the commit status, the body of
`github.pull_status` and the reads at the CI GitHub double. The incident of 2026-12-01 (#320 and #370 both took runner
0049) is the first case."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.github import migration_numbers as mn
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.github.migration_numbers import (
    Assessment,
    Change,
    Finding,
    Overlap,
    Reader,
    Series,
    SeriesError,
    assess,
    body_of,
    describe,
    overlaps,
    parse_series,
    relevant,
)
from agent_runner.store import migrate as runner_migrate

RUNNER = Series("runner", "src/agent_runner/store/migrations")
HUB = Series("hub", "src/agent_hub/db/migrations")
SERIES = (RUNNER, HUB)
REPO = "example-org/example-repo"
TOKEN = "ghs_migrations0001"
BASE = {
    "runner": [f"{n:04d}_step{n}.sql" for n in range(1, 49)] + ["README.md"],
    "hub": [f"{n:04d}_hub{n}.sql" for n in range(1, 53)],
}


def added(series: Series, name: str) -> Change:
    return Change(f"{series.dir}/{name}", "added")


def test_the_declaration_of_this_repository_names_both_loaders() -> None:
    raw = (Path(__file__).parents[4] / ".agent" / "migrations.json").read_bytes()
    assert parse_series(raw) == SERIES
    root = Path(__file__).parents[4]
    for entry in SERIES:
        assert (root / entry.dir).is_dir()
    # every file the runner's loader takes is a migration here too
    assert all(mn.FILE_RE.fullmatch(f"{item.version:04d}_{item.name}.sql") for item in runner_migrate.load_migrations())


@pytest.mark.parametrize(
    ("raw", "pointer"),
    [
        (b"x" * (mn.MAX_DECLARATION_BYTES + 1), ""),
        (b"not json", ""),
        (b"[]", ""),
        (b'{"series": [], "more": 1}', ""),
        (b'{"series": []}', "/series"),
        (b'{"series": "x"}', "/series"),
        (b'{"series": [1]}', "/series/0"),
        (b'{"series": [{"name": "a"}]}', "/series/0"),
        (b'{"series": [{"name": "A", "dir": "d"}]}', "/series/0/name"),
        (b'{"series": [{"name": 1, "dir": "d"}]}', "/series/0/name"),
        (b'{"series": [{"name": "a", "dir": "/abs"}]}', "/series/0/dir"),
        (b'{"series": [{"name": "a", "dir": "a/../b"}]}', "/series/0/dir"),
        (b'{"series": [{"name": "a", "dir": "a/./b"}]}', "/series/0/dir"),
        (b'{"series": [{"name": "a", "dir": 3}]}', "/series/0/dir"),
        (b'{"series": [{"name": "a", "dir": "d"}, {"name": "a", "dir": "e"}]}', "/series/1/name"),
        (b'{"series": [{"name": "a", "dir": "d"}, {"name": "b", "dir": "d"}]}', "/series/1/dir"),
    ],
)
def test_a_declaration_that_does_not_fit_is_refused(raw: bytes, pointer: str) -> None:
    with pytest.raises(SeriesError) as caught:
        parse_series(raw)
    assert caught.value.pointer == pointer
    assert str(caught.value).startswith(".agent/migrations.json invalid at ")


def test_the_incident_two_pull_requests_take_runner_0049() -> None:
    base = {**BASE, "runner": [*BASE["runner"], "0049_orchestrator_state.sql"]}  # #320 merged first
    found = assess(SERIES, base, [added(RUNNER, "0049_operation_quota.sql")])  # #370
    assert found.blocked
    assert found.findings == (Finding("runner", "taken", "0049_operation_quota.sql", 50),)
    assert found.free == {"runner": 50, "hub": 53}
    assert describe(found, (), "develop") == (
        "failure",
        "not mergeable: runner 0049 is taken on develop, use 0050",
    )
    # before the merge of #320 both were fine on their own, and each named the other as a hint
    first = assess(SERIES, BASE, [added(RUNNER, "0049_orchestrator_state.sql")])
    second = assess(SERIES, BASE, [added(RUNNER, "0049_operation_quota.sql")])
    assert not first.blocked
    assert first.added == (("runner", 49),)
    hint = overlaps(first, [(370, second), (371, Assessment())])
    assert hint == (Overlap(370, "runner", 49),)
    assert describe(first, hint, "develop") == (
        "success",
        "runner 0049 free; also taken by #370: whoever merges second renumbers",
    )
    assert describe(first, (), "develop") == ("success", "runner 0049 free on develop")


def test_gaps_duplicates_and_good_numbers_in_several_series() -> None:
    changes = [
        added(RUNNER, "0049_b.sql"),
        added(RUNNER, "0049_a.sql"),
        added(RUNNER, "0052_far.sql"),
        added(HUB, "0053_fine.sql"),
        Change(f"{HUB.dir}/README.md", "added"),  # not a migration
        Change(f"{HUB.dir}/sub/0054_deeper.sql", "added"),  # not directly in the directory
        Change("docs/0001_x.sql", "added"),  # no series
    ]
    found = assess(SERIES, BASE, changes)
    assert found.findings == (
        Finding("runner", "duplicate", "0049_b.sql", 50),
        Finding("runner", "gap", "0052_far.sql", 51),
    )
    assert found.added == (("runner", 49), ("runner", 49), ("runner", 52), ("hub", 53))
    assert describe(found, (), "develop") == (
        "failure",
        "not mergeable: runner 0049 is used twice, use 0050 (+1 more)",
    )
    gap = assess(SERIES, BASE, [added(HUB, "0055_x.sql")])
    assert describe(gap, (), "main")[1] == "not mergeable: hub 0055 leaves a gap, use 0053"


def test_numbers_already_right_stay_and_the_others_take_what_is_left() -> None:
    found = assess(SERIES, BASE, [added(RUNNER, "0049_new.sql"), added(RUNNER, "0012_old_number.sql")])
    assert found.findings == (Finding("runner", "taken", "0012_old_number.sql", 50),)


def test_changed_names_and_renames() -> None:
    changes = [
        Change(f"{RUNNER.dir}/0001_step1.sql", "modified"),
        Change(f"{RUNNER.dir}/0002_step2.sql", "removed"),
        Change(f"{RUNNER.dir}/0049_moved.sql", "renamed", f"{RUNNER.dir}/0003_step3.sql"),
        Change(f"{RUNNER.dir}/0050_Bad-Name.sql", "added"),
        Change(f"{RUNNER.dir}/0048_step48.sql", "added"),  # the base has this very file
        Change(f"{HUB.dir}/0099_new_but_unknown.sql", "changed"),  # not on the base: nothing changed
        Change(f"{HUB.dir}/0053_copy.sql", "copied", f"{HUB.dir}/0001_hub1.sql"),
    ]
    found = assess(SERIES, BASE, changes)
    assert found.findings == (
        Finding("runner", "changed", "0001_step1.sql"),
        Finding("runner", "changed", "0002_step2.sql"),
        Finding("runner", "changed", "0003_step3.sql"),
        Finding("runner", "name", "0050_Bad-Name.sql", 51),
        Finding("runner", "taken", "0048_step48.sql", 50),
    )
    assert found.added == (("runner", 48), ("runner", 49), ("hub", 53))
    assert describe(found, (), "develop")[1] == (
        "not mergeable: runner changes 0001_step1.sql, already on develop (+4 more)"
    )
    named = assess(SERIES, BASE, [Change(f"{RUNNER.dir}/{'x' * 200}.sql", "added")])
    state, text = describe(named, (), "develop")
    assert (state, len(text), text[-3:]) == ("failure", mn.DESCRIPTION_MAX, "...")
    assert body_of(named, ())["findings"][0]["file"] == ("x" * 200 + ".sql")[: mn.FILE_MAX]


def test_a_pull_request_without_migrations_and_an_empty_base() -> None:
    assert not relevant(SERIES, [Change("README.md", "modified")])
    assert relevant(SERIES, [Change("x", "renamed", f"{HUB.dir}/0001_hub1.sql")])
    none = assess(SERIES, BASE, [Change("README.md", "modified")])
    assert (none.touches, none.blocked) == (False, False)
    assert describe(none, (), "develop") == ("success", "no migration")
    # a file of the base that is no migration name does not count for the next number
    odd = assess((Series("db", "db"),), {"db": ["0001_a.sql", "notes.sql"]}, [Change("db/0002_b.sql", "added")])
    assert (odd.findings, odd.free) == ((), {"db": 2})
    fresh = assess((Series("new", "db"),), {}, [Change("db/0001_first.sql", "added")])
    assert (fresh.findings, fresh.free, fresh.touches) == ((), {"new": 1}, True)


def test_the_body_of_a_pull_state() -> None:
    found = assess(SERIES, BASE, [added(RUNNER, "0012_x.sql")])
    hint = (Overlap(9, "runner", 12),)
    assert body_of(found, hint) == {
        "blocked": True,
        "findings": [{"series": "runner", "code": "taken", "file": "0012_x.sql", "free": 49}],
        "added": [{"series": "runner", "version": 12}],
        "overlaps": [{"number": 9, "series": "runner", "version": 12}],
    }
    many = assess(SERIES, BASE, [added(RUNNER, f"{n:04d}_x.sql") for n in range(100, 130)])
    body = body_of(many, ())
    assert (len(body["findings"]), len(body["added"])) == (mn.MAX_LISTED, mn.MAX_LISTED)


# -- reads at the double ---------------------------------------------------------------------------------------------


def _double() -> CiGitHub:
    double = CiGitHub("Iv23-test")
    double.installations[11] = Installation({REPO}, {"pull_requests": "read", "contents": "read"})
    double.tokens[TOKEN] = 11
    declaration = json.dumps({"series": [{"name": "runner", "dir": RUNNER.dir}, {"name": "hub", "dir": HUB.dir}]})
    double.files[(REPO, "develop", mn.SERIES_PATH)] = declaration.encode()
    double.directories[(REPO, "develop", RUNNER.dir)] = BASE["runner"]
    double.directories[(REPO, "develop", HUB.dir)] = BASE["hub"]
    double.pull_files[(REPO, 7)] = [
        {"filename": f"{RUNNER.dir}/0049_a.sql", "status": "added"},
        {"filename": "README.md", "status": "modified"},
        {"filename": f"{HUB.dir}/0060_x.sql", "status": "renamed", "previous_filename": f"{HUB.dir}/0002_hub2.sql"},
        {"filename": 3, "status": "added"},
        "not an object",
    ]
    double.pull_files[(REPO, 8)] = [{"filename": f"{RUNNER.dir}/0049_b.sql", "status": "added"}]
    double.pull_files[(REPO, 9)] = [{"filename": "README.md", "status": "modified"}]
    return double


def _run(double: CiGitHub, act: Any) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        status, headers, body = double.handle(
            request.method, request.url.path, dict(request.headers), request.url.query.decode(), request.content
        )
        return httpx.Response(status, headers=headers, content=body)

    async def sleep(_seconds: float) -> None:
        return None

    async def main() -> Any:
        async with GitHubClient(
            api_url="https://api.github.test",
            web_url="https://api.github.test",
            token=TOKEN,
            wall=lambda: 1_800_000_000.0,
            sleep=sleep,
            gate=RateGate(),
            transport=httpx.MockTransport(handler),
        ) as client:
            return await act(client)

    return asyncio.run(main())


def test_the_reader_assesses_several_pull_requests_and_reads_each_base_once() -> None:
    double = _double()

    async def act(client: GitHubClient) -> list[Assessment | None]:
        reader = Reader(client)
        return [
            await reader.check(REPO, 7, "develop"),
            await reader.check(REPO, 8, "develop"),
            await reader.check(REPO, 9, "develop"),
            await reader.check(REPO, 7, "main"),  # no declaration on main
        ]

    seven, eight, nine, other = _run(double, act)
    assert seven == Assessment(
        (Finding("hub", "changed", "0002_hub2.sql"), Finding("hub", "gap", "0060_x.sql", 53)),
        (("runner", 49), ("hub", 60)),
        {"runner": 49, "hub": 53},
    )
    assert eight is not None
    assert not eight.blocked
    assert overlaps(eight, [(7, seven)]) == (Overlap(7, "runner", 49),)
    assert nine == Assessment()
    assert other is None
    reads = [path for method, path in double.journal if method == "GET"]
    assert reads.count(f"/repos/{REPO}/contents/{RUNNER.dir}") == 1
    assert reads.count(f"/repos/{REPO}/contents/{mn.SERIES_PATH}") == 2  # develop and main


def test_reads_that_fail_or_do_not_fit() -> None:
    double = _double()
    double.faults["contents"] = [(500, {"message": "boom"}), (200, {"encoding": "utf-8"}), (200, {"content": 1})]

    async def series(client: GitHubClient) -> Any:
        return await mn.read_series(client, REPO, "develop")

    for _ in range(3):
        with pytest.raises(GitHubError):
            _run(double, series)
    double.files[(REPO, "develop", mn.SERIES_PATH)] = b"{}"
    with pytest.raises(SeriesError):
        _run(double, series)
    double.faults["contents"] = [(200, {"encoding": "base64", "content": "abc"})]  # bad padding
    with pytest.raises(GitHubError):
        _run(double, series)
    good = base64.b64encode(b'{"series": [{"name": "a", "dir": "d"}]}').decode()
    double.faults["contents"] = [(200, {"encoding": "base64", "content": good})]
    assert _run(double, series) == (Series("a", "d"),)

    async def listing(client: GitHubClient) -> Any:
        return await mn.read_listing(client, REPO, "develop", "nowhere")

    assert _run(double, listing) == ()
    double.faults["contents"] = [(500, {"message": "boom"}), (200, {"not": "a list"})]
    for _ in range(2):
        with pytest.raises(GitHubError):
            _run(double, listing)
    double.faults["contents"] = [(200, [{"type": "dir", "name": "sub"}, "x", {"type": "file", "name": "0001_a.sql"}])]
    assert _run(double, listing) == ("0001_a.sql",)
