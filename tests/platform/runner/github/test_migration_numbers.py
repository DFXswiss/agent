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
    assert seven is not None
    assert (seven.findings, seven.added, seven.free, seven.ids) == (
        (Finding("hub", "changed", "0002_hub2.sql"), Finding("hub", "gap", "0060_x.sql", 53)),
        (("runner", 49), ("hub", 60)),
        {"runner": 49, "hub": 53},
        frozenset(),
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


# -- series with IDs (ADR-504 section 6) -----------------------------------------------------------------------------

ID = 20261203101530
IDS = frozenset({"runner", "hub"})
ID_BASE = {
    "runner": [*BASE["runner"], f"{ID}_runner_on_base.sql"],
    "hub": [*BASE["hub"], f"{ID + 100}_hub_on_base.sql"],
}
"""The baseline numbers and one ID in each series; the highest ID of the base is `ID + 100` (hub)."""
BLOB = "a" * 40


def test_the_declaration_of_ids_names_declared_series() -> None:
    assert mn.parse_ids(b'{"series": ["runner", "hub"]}', SERIES) == IDS
    assert mn.parse_ids(b'{"series": []}', SERIES) == frozenset()
    for raw, pointer in [
        (b"x" * (mn.MAX_DECLARATION_BYTES + 1), ""),
        (b"not json", ""),
        (b'{"series": ["hub"], "more": 1}', ""),
        (b'{"series": "hub"}', "/series"),
        (b'{"series": ["a", "b", "c", "d", "e", "f", "g", "h", "i"]}', "/series"),
        (b'{"series": ["web"]}', "/series/0"),
        (b'{"series": ["hub", 1]}', "/series/1"),
        (b'{"series": ["hub", "hub"]}', "/series/1"),
    ]:
        with pytest.raises(SeriesError) as caught:
            mn.parse_ids(raw, SERIES)
        assert (caught.value.pointer, caught.value.path) == (pointer, mn.IDS_PATH)
        assert str(caught.value).startswith(".agent/migration-ids.json invalid at ")


def test_in_a_series_with_ids_numbers_and_bad_names_are_name_findings_with_suggested_ids() -> None:
    changes = [
        added(RUNNER, "0049_numbered.sql"),
        added(RUNNER, "2026120310153_short.sql"),
        added(HUB, f"{ID + 200}_fine.sql"),
    ]
    found = assess(SERIES, ID_BASE, changes, ids=IDS)
    assert found.findings == (
        Finding("runner", "name", "0049_numbered.sql", ID + 201),
        Finding("runner", "name", "2026120310153_short.sql", ID + 202),
    )
    assert (found.added, found.files, found.free, found.ceiling) == (
        (("hub", ID + 200),),
        (f"{ID + 200}_fine.sql",),
        {},
        ID + 200,
    )
    assert describe(found, (), "develop") == (
        "failure",
        f"not mergeable: runner 0049_numbered.sql has no ID, run scripts/new_migration.py --convert, use {ID + 201}"
        " (+1 more)",
    )
    # a name that is neither a number nor an ID gets no advice to convert
    short = assess(SERIES, ID_BASE, [added(RUNNER, "2026120310153_short.sql")], ids=IDS)
    assert describe(short, (), "develop")[1] == (
        f"not mergeable: runner 2026120310153_short.sql is not <id>_<name>.sql, use {ID + 101}"
    )
    # a series the declaration of IDs does not name keeps the numbers
    mixed = assess(SERIES, ID_BASE, [added(RUNNER, "0049_numbered.sql"), added(HUB, "0053_x.sql")], ids={"runner"})
    assert mixed.findings == (Finding("runner", "name", "0049_numbered.sql", ID + 1),)
    assert (mixed.added, mixed.free) == ((("hub", 53),), {"hub": 53})


def test_an_id_is_unique_across_every_series_with_ids() -> None:
    changes = [
        added(RUNNER, f"{ID + 100}_same_as_hub_on_base.sql"),  # the hub of the base has it
        added(HUB, f"{ID}_same_as_runner_on_base.sql"),  # the runner of the base has it
        added(RUNNER, f"{ID + 300}_first.sql"),
        added(HUB, f"{ID + 300}_second.sql"),  # the pull request's runner file took it first
        added(HUB, f"{ID + 400}_fine.sql"),
    ]
    found = assess(SERIES, ID_BASE, changes, ids=IDS)
    assert found.findings == (
        Finding("runner", "duplicate", f"{ID + 100}_same_as_hub_on_base.sql", ID + 401),
        Finding("hub", "duplicate", f"{ID}_same_as_runner_on_base.sql", ID + 402),
        Finding("hub", "duplicate", f"{ID + 300}_second.sql", ID + 403),
    )
    assert found.added == (("runner", ID + 300), ("hub", ID + 400))
    assert describe(found, (), "develop")[1] == (
        f"not mergeable: runner {ID + 100} is used twice, use {ID + 401} (+2 more)"
    )


def test_a_late_id_is_no_finding_and_the_status_says_so() -> None:
    changes = [added(HUB, f"{ID + 50}_late.sql"), added(RUNNER, f"{ID + 1}_not_late.sql")]
    found = assess(SERIES, ID_BASE, changes, ids=IDS)
    assert not found.blocked
    assert found.late == (("hub", ID + 50, ID + 100),)
    assert describe(found, (), "develop") == (
        "success",
        f"runner {ID + 1}, hub {ID + 50} free on develop; applies after {ID + 100} on existing databases",
    )
    assert body_of(found, ())["added"] == [
        {"series": "runner", "version": ID + 1},
        {"series": "hub", "version": ID + 50, "late": True},
    ]


@pytest.mark.parametrize(
    ("text", "holds"),
    [
        (b"-- requires: 0052_hub52\nSELECT 1;\n", True),  # a number of the base
        (f"-- requires: {ID + 100}_hub_on_base\n".encode(), True),  # an ID of the base
        (f"-- requires: {ID + 150}_mine\n".encode(), True),  # a migration of the pull request
        (b"SELECT 1;\n-- requires: 0099_x\n", True),  # below the header: not a requirement
        (b"-- requires: 0053_missing\n", False),
        (f"-- requires: {ID}_runner_on_base\n".encode(), False),  # another series
        (f"-- requires: {ID + 250}_newer\n".encode(), False),  # not older
        (f"-- requires: {ID + 200}_self\n".encode(), False),
        (b"-- requires: 0001_hub1 0002_hub2\n", False),  # malformed
        (b"-- caf\xe9\n", False),  # no UTF-8
        (mn.TOO_LARGE, False),
    ],
)
def test_requirements_of_a_new_migration(text: bytes, holds: bool) -> None:
    path = f"{HUB.dir}/{ID + 200}_self.sql"
    changes = [
        Change(path, "added", sha=BLOB),
        added(HUB, f"{ID + 150}_mine.sql"),
        added(HUB, f"{ID + 250}_newer.sql"),
    ]
    found = assess(SERIES, ID_BASE, changes, ids=IDS, texts={path: text})
    expected = () if holds else (Finding("hub", "requires", f"{ID + 200}_self.sql"),)
    assert found.findings == expected
    if not holds:
        assert body_of(found, ())["findings"][0]["free"] is None
        assert describe(found, (), "develop")[1] == (
            f"not mergeable: hub a requirement of {ID + 200}_self.sql does not hold"
        )
    # a text the caller did not read is not judged
    assert not assess(SERIES, ID_BASE, changes, ids=IDS).blocked


def test_the_lower_pull_request_number_keeps_a_shared_id() -> None:
    first = assess(SERIES, ID_BASE, [added(RUNNER, f"{ID + 500}_a.sql")], ids=IDS)
    second = assess(SERIES, ID_BASE, [added(HUB, f"{ID + 500}_b.sql"), added(HUB, f"{ID + 600}_c.sql")], ids=IDS)
    third = assess(SERIES, ID_BASE, [added(HUB, f"{ID + 900}_d.sql")], ids=IDS)
    others_of_second = [(7, first), (12, third)]
    assert mn.against(7, first, [(9, second), (12, third)]) is first  # the lowest number is not blocked
    judged = mn.against(9, second, others_of_second)
    assert judged.findings == (Finding("hub", "duplicate", f"{ID + 500}_b.sql", ID + 901),)
    assert (judged.added, judged.files, judged.ceiling) == ((("hub", ID + 600),), (f"{ID + 600}_c.sql",), ID + 900)
    assert mn.against(9, second, [(12, third)]) is second  # no lower number shares it
    # overlaps name the pull requests with the same ID in any series
    assert overlaps(first, [(9, second), (12, third)]) == (Overlap(9, "hub", ID + 500),)
    assert describe(first, overlaps(first, [(9, second)]), "develop") == (
        "success",
        f"runner {ID + 500} free; #9 adds the same ID and restamps",
    )
    assert describe(judged, (), "develop")[0] == "failure"
    # without IDs nothing changes
    plain = assess(SERIES, BASE, [added(RUNNER, "0049_a.sql")])
    assert mn.against(9, plain, [(7, plain)]) is plain
    # a late ID that the tie-break removes is no longer late
    late = assess(SERIES, ID_BASE, [added(HUB, f"{ID + 50}_late.sql")], ids=IDS)
    assert late.late
    other = assess(SERIES, ID_BASE, [added(RUNNER, f"{ID + 50}_x.sql")], ids=IDS)
    assert mn.against(9, late, [(8, other)]).late == ()


def test_a_migration_with_a_broken_requirement_also_gets_the_duplicate_of_the_tie_break() -> None:
    changes = [Change(f"{HUB.dir}/{ID + 500}_b.sql", "added", sha=BLOB)]
    own = assess(SERIES, ID_BASE, changes, ids=IDS, texts={changes[0].path: b"-- requires: 0099_missing\n"})
    lower = assess(SERIES, ID_BASE, [added(RUNNER, f"{ID + 500}_a.sql")], ids=IDS)
    assert mn.against(9, own, [(7, lower)]).findings == (
        Finding("hub", "duplicate", f"{ID + 500}_b.sql", ID + 501),
        Finding("hub", "requires", f"{ID + 500}_b.sql"),
    )


def test_the_texts_to_read_are_new_ids_of_series_with_ids() -> None:
    changes = [
        Change(f"{HUB.dir}/{ID + 1}_a.sql", "added", sha=BLOB),
        Change(f"{HUB.dir}/{ID + 2}_b.sql", "renamed", f"{HUB.dir}/0099_b.sql", BLOB),
        Change(f"{HUB.dir}/{ID + 3}_c.sql", "added"),  # no blob named
        Change(f"{HUB.dir}/{ID + 4}_d.sql", "modified", sha=BLOB),
        Change(f"{HUB.dir}/0053_e.sql", "added", sha=BLOB),
        Change(f"{RUNNER.dir}/{ID + 5}_f.sql", "added", sha=BLOB),  # not a series with IDs here
        Change("README.md", "added", sha=BLOB),
    ]
    assert mn.to_read(SERIES, {"hub"}, changes) == tuple(changes[:2])


def _id_double() -> CiGitHub:
    double = _double()
    double.files[(REPO, "develop", mn.IDS_PATH)] = b'{"series": ["runner", "hub"]}'
    double.directories[(REPO, "develop", RUNNER.dir)] = ID_BASE["runner"]
    double.directories[(REPO, "develop", HUB.dir)] = ID_BASE["hub"]
    double.pull_files[(REPO, 7)] = [
        {"filename": f"{HUB.dir}/{ID + 200}_x.sql", "status": "added", "sha": BLOB},
        {"filename": f"{RUNNER.dir}/{ID + 300}_y.sql", "status": "added", "sha": "not a sha"},
    ]
    double.blobs[(REPO, BLOB)] = b"-- requires: 0099_missing\n"
    return double


def test_the_reader_reads_the_ids_and_the_texts_of_new_migrations() -> None:
    double = _id_double()

    async def act(client: GitHubClient) -> Assessment | None:
        return await Reader(client).check(REPO, 7, "develop")

    found = _run(double, act)
    assert found is not None
    assert found.ids == IDS
    assert found.findings == (Finding("hub", "requires", f"{ID + 200}_x.sql"),)
    assert ("GET", f"/repos/{REPO}/git/blobs/{BLOB}") in double.journal
    double.files[(REPO, "develop", mn.IDS_PATH)] = b'{"series": ["web"]}'
    with pytest.raises(SeriesError):
        _run(double, act)


def test_a_blob_read() -> None:
    double = _id_double()

    async def blob(client: GitHubClient) -> bytes:
        return await mn.read_blob(client, REPO, BLOB)

    assert _run(double, blob) == b"-- requires: 0099_missing\n"
    double.faults["blobs"] = [(200, {"size": mn.MAX_BLOB_BYTES + 1, "encoding": "base64", "content": ""})]
    assert _run(double, blob) == mn.TOO_LARGE
    double.faults["blobs"] = [(200, {"encoding": "utf-8"}), (200, "not json")]
    for _ in range(2):
        with pytest.raises(GitHubError):
            _run(double, blob)
    # a migration far above the limit is never read in full: no read fails on every poll
    huge = "c" * 40
    double.blobs[(REPO, huge)] = b"x" * (mn.MAX_BLOB_ANSWER_BYTES * 3)

    async def large(client: GitHubClient) -> bytes:
        return await mn.read_blob(client, REPO, huge)

    assert _run(double, large) == mn.TOO_LARGE

    async def unknown(client: GitHubClient) -> bytes:
        return await mn.read_blob(client, REPO, "b" * 40)

    with pytest.raises(GitHubError) as caught:
        _run(double, unknown)
    assert caught.value.kind == "not_found"

    async def ids(client: GitHubClient) -> frozenset[str]:
        return await mn.read_ids(client, REPO, "main", SERIES)

    assert _run(double, ids) == frozenset()  # main names no series with IDs
