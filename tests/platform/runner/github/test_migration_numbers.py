"""Migration numbers of a pull request against its base (HOT-54, `agent_runner.github.migration_numbers`): the
declaration of the series, the findings, the overlaps with other pull requests, the commit status, the body of
`github.pull_status` and the reads at the CI GitHub double. The incident of 2026-12-01 (#320 and #370 both took runner
0049) is the first case. Series that take IDs (ADR-504 section 6: `.agent/migration-ids.json`, the findings `name`,
`duplicate` across series and against open pull requests with a lower number, `requires`, late IDs) are at the end."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.github import gitobj, merge_base
from agent_runner.github import migration_numbers as mn
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.github.migration_numbers import (
    Assessment,
    Change,
    Finding,
    Inputs,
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
    # every file the runner's loader takes is a migration here too: numbered, or by ID since the series takes IDs
    # (`.agent/migration-ids.json`, ADR-504 section 7)
    assert all(
        mn.ANY_FILE_RE.fullmatch(f"{item.version:04d}_{item.name}.sql") for item in runner_migrate.load_migrations()
    )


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


async def _check(reader: Reader, repo: str, number: int, base_ref: str) -> Assessment | None:
    """One pull request through `Reader.inputs` and `settle`, as `pull_status` does; None without a declaration."""
    found = await reader.inputs(repo, number, base_ref)
    if found is False:
        return None
    return mn.settle({number: found if isinstance(found, Inputs) else None})[number]


def test_the_reader_assesses_several_pull_requests_and_reads_each_base_once() -> None:
    double = _double()

    async def act(client: GitHubClient) -> list[Assessment | None]:
        reader = Reader(client)
        return [
            await _check(reader, REPO, 7, "develop"),
            await _check(reader, REPO, 8, "develop"),
            await _check(reader, REPO, 9, "develop"),
            await _check(reader, REPO, 7, "main"),  # no declaration on main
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


# -- series with IDs (ADR-504 section 6) -----------------------------------------------------------------------------

RUNNER_IDS = Series("runner", RUNNER.dir, ids=True)
HUB_IDS = Series("hub", HUB.dir, ids=True)
IDS = (RUNNER_IDS, HUB_IDS)
T1, T2, T3 = 20261203101530, 20261203120000, 20261203130000
ID_BASE = {
    "runner": [*BASE["runner"], f"{T1}_cordon.sql"],
    "hub": [*BASE["hub"], f"{T2}_links.sql"],
}


def test_the_ids_file_names_declared_series() -> None:
    assert mn.parse_ids(b'{"series": ["hub"]}', SERIES) == (RUNNER, HUB_IDS)
    assert mn.parse_ids(b'{"series": ["runner", "hub"]}', SERIES) == IDS
    for raw, pointer in (
        (b"x" * (mn.MAX_DECLARATION_BYTES + 1), ""),
        (b"not json", ""),
        (b'{"series": ["hub"], "more": 1}', ""),
        (b'{"series": []}', "/series"),
        (b'{"series": "hub"}', "/series"),
        (b'{"series": ["other"]}', "/series/0"),
        (b'{"series": [1]}', "/series/0"),
        (b'{"series": ["hub", "hub"]}', "/series/1"),
    ):
        with pytest.raises(SeriesError) as caught:
            mn.parse_ids(raw, SERIES)
        assert (caught.value.pointer, caught.value.path) == (pointer, mn.IDS_PATH)
        assert str(caught.value).startswith(".agent/migration-ids.json invalid at ")


def test_a_new_id_is_free_late_or_not_unique() -> None:
    fine = assess(IDS, ID_BASE, [added(RUNNER, f"{T3}_quota.sql")])
    assert (fine.findings, fine.added, fine.late, fine.new_ids) == ((), (("runner", T3),), (), (T3,))
    assert fine.ids == frozenset({"runner", "hub"})
    assert fine.free == {"runner": T3 + 1, "hub": T3 + 1}
    assert describe(fine, (), "develop") == ("success", f"runner {T3} free on develop")
    # created before the base's newest ID of its series: late, only information
    late = assess(IDS, ID_BASE, [added(HUB, "20261203110000_early.sql")])
    assert (late.findings, late.late) == ((), (("hub", 20261203110000, T2),))
    assert describe(late, (), "develop") == (
        "success",
        f"hub 20261203110000 free on develop; applies after {T2} on existing databases",
    )
    assert body_of(late, ())["added"] == [{"series": "hub", "version": 20261203110000, "late": T2}]
    # the runner's ID on the base, taken by a new hub migration: IDs are unique across the ID series
    across = assess(IDS, ID_BASE, [added(HUB, f"{T1}_cordon.sql")])
    assert across.findings == (Finding("hub", "duplicate", f"{T1}_cordon.sql", T2 + 1),)
    assert describe(across, (), "develop") == ("failure", f"not mergeable: hub ID {T1} is not unique, use {T2 + 1}")
    # twice in the pull request (the first in series and name order keeps it)
    twice = assess(IDS, ID_BASE, [added(HUB, f"{T3}_b.sql"), added(RUNNER, f"{T3}_a.sql")])
    assert twice.findings == (Finding("hub", "duplicate", f"{T3}_b.sql", T3 + 1),)


def test_a_numbered_or_bad_name_in_an_id_series() -> None:
    found = assess(
        IDS,
        ID_BASE,
        [added(RUNNER, "0049_late_number.sql"), added(RUNNER, "Bad.sql"), added(HUB, f"{T3}_ok.sql")],
    )
    assert found.findings == (
        Finding("runner", "name", "0049_late_number.sql", T3 + 1),
        Finding("runner", "name", "Bad.sql", T3 + 2),
    )
    assert found.added == (("hub", T3),)
    assert describe(found, (), "develop")[1] == (
        "not mergeable: runner 0049_late_number.sql is not <id>_<name>.sql (scripts/new_migration.py),"
        f" use {T3 + 1} (+1 more)"
    )
    # without any ID anywhere there is no suggestion (only the time of creation makes a first ID), nor beyond 14 digits
    first = assess((RUNNER_IDS,), BASE, [added(RUNNER, "0049_x.sql")])
    assert first.findings == (Finding("runner", "name", "0049_x.sql", None),)
    assert describe(first, (), "develop")[1] == (
        "not mergeable: runner 0049_x.sql is not <id>_<name>.sql (scripts/new_migration.py)"
    )
    last = assess((RUNNER_IDS,), {"runner": ["99999999999999_last.sql"]}, [added(RUNNER, "0001_x.sql")])
    assert last.findings == (Finding("runner", "name", "0001_x.sql", None),)
    # a numbered series next to an ID series keeps its numbers
    mixed = assess((RUNNER, HUB_IDS), ID_BASE, [added(RUNNER, "0049_x.sql"), added(HUB, f"{T3}_y.sql")])
    assert (mixed.findings, mixed.free["runner"]) == ((), 49)


def test_requirements_of_new_id_migrations() -> None:
    a, b, c = f"{T3}_a.sql", f"{T3 + 1}_b.sql", f"{T3 + 2}_c.sql"
    changes = [added(RUNNER, a), added(RUNNER, b), added(RUNNER, c)]
    requires = {
        f"{RUNNER.dir}/{a}": ("0048_step48", f"{T1}_cordon"),  # on the base, older
        f"{RUNNER.dir}/{b}": (f"{T3}_a",),  # in the pull request, older
        f"{RUNNER.dir}/{c}": (f"{T3 + 1}_b", f"{T2}_links"),  # the hub's: another series
    }
    found = assess(IDS, ID_BASE, changes, requires=requires)
    assert found.findings == (Finding("runner", "requires", c, None),)
    assert describe(found, (), "develop")[1] == (
        f"not mergeable: runner {c} requires a migration that is missing or not older"
    )
    newer = assess(IDS, ID_BASE, changes, requires={f"{RUNNER.dir}/{a}": (f"{T3 + 1}_b",)})
    assert newer.findings == (Finding("runner", "requires", a, None),)
    malformed = assess(IDS, ID_BASE, changes, requires={f"{RUNNER.dir}/{b}": None})
    assert malformed.findings == (Finding("runner", "requires", b, None),)
    missing = assess(IDS, ID_BASE, changes, requires={f"{RUNNER.dir}/{b}": (f"{T3}_gone",)})
    assert missing.findings == (Finding("runner", "requires", b, None),)


def test_the_tie_break_between_open_pull_requests() -> None:
    """Two pull requests add the same ID: the one with the lower number keeps it, the other is blocked with a suggested
    ID above every ID of both."""
    mine = Inputs(IDS, ID_BASE, (added(RUNNER, f"{T3}_mine.sql"),))
    theirs = Inputs(IDS, ID_BASE, (added(HUB, f"{T3}_theirs.sql"), added(HUB, f"{T3 + 5}_more.sql")))
    other = Inputs(IDS, ID_BASE, (added(HUB, f"{T3 + 9}_alone.sql"),))
    settled = mn.settle({12: mine, 7: theirs, 30: other, 31: None})
    assert settled[7].findings == ()
    assert settled[12].findings == (Finding("runner", "duplicate", f"{T3}_mine.sql", T3 + 6),)
    assert (settled[30].findings, settled[31]) == ((), Assessment())
    seven = overlaps(settled[7], [(12, settled[12]), (30, settled[30])])
    assert seven == (Overlap(12, "runner", T3),)
    assert describe(settled[7], seven, "develop") == (
        "success",
        f"hub {T3}, hub {T3 + 5} free; also added by #12: the lowest number keeps it",
    )
    assert describe(settled[12], overlaps(settled[12], [(7, settled[7])]), "develop")[1] == (
        f"not mergeable: runner ID {T3} is not unique, use {T3 + 6}"
    )
    # a numbered overlap keeps its old text
    assert describe(assess(SERIES, BASE, [added(RUNNER, "0049_a.sql")]), (Overlap(3, "runner", 49),), "d")[1] == (
        "runner 0049 free; also taken by #3: whoever merges second renumbers"
    )


def test_reads_with_ids_at_the_double() -> None:
    double = _double()
    double.files[(REPO, "develop", mn.IDS_PATH)] = b'{"series": ["runner"]}'
    header = b"-- 20261203130000_quota: the quota\n-- requires: 0048_step48\n"
    sha = gitobj.blob_sha(header)
    double.blobs[(REPO, sha)] = header
    double.pull_files[(REPO, 10)] = [
        {"filename": f"{RUNNER.dir}/{T3}_quota.sql", "status": "added", "sha": sha},
        {"filename": f"{RUNNER.dir}/{T3 + 1}_unread.sql", "status": "added"},  # no blob: requires nothing
    ]

    async def act(client: GitHubClient) -> Any:
        reader = Reader(client)
        return (
            await mn.read_series(client, REPO, "develop"),
            await reader.inputs(REPO, 10, "develop"),
            await _check(reader, REPO, 10, "develop"),
            await _check(reader, REPO, 9, "develop"),
            await merge_base.blob(client, REPO, sha),
        )

    series, inputs, check, nine, blob = _run(double, act)
    assert series == (RUNNER_IDS, HUB)
    assert isinstance(inputs, Inputs)
    assert inputs.requires == {f"{RUNNER.dir}/{T3}_quota.sql": ("0048_step48",)}
    assert inputs.changes[0].sha == sha
    assert check == Assessment(
        (), (("runner", T3), ("runner", T3 + 1)), {"runner": T3 + 2, "hub": 53}, (), frozenset({"runner"})
    )
    assert nine == Assessment()
    assert blob == header
    double.files[(REPO, "develop", mn.IDS_PATH)] = b'{"series": ["nope"]}'

    async def series_of(client: GitHubClient) -> Any:
        return await mn.read_series(client, REPO, "develop")

    with pytest.raises(SeriesError):
        _run(double, series_of)

    async def missing(client: GitHubClient) -> Any:
        return await merge_base.blob(client, REPO, "e" * 40)

    with pytest.raises(GitHubError):
        _run(double, missing)


def test_requirements_of_a_header() -> None:
    assert mn.requirements_of(b"-- x\n-- requires: 0001_a\nSELECT 1;\n") == ("0001_a",)
    assert mn.requirements_of(b"-- requires: not a stem\n") is None
    assert mn.requirements_of(b"\xff\xfe") is None
    listed = [
        Change(f"{RUNNER.dir}/{T3}_a.sql", "added", sha="a" * 40),
        Change(f"{RUNNER.dir}/{T3}_b.sql", "modified", sha="b" * 40),  # not new
        Change(f"{RUNNER.dir}/0049_c.sql", "added", sha="c" * 40),  # no ID
        Change(f"{HUB.dir}/{T3}_d.sql", "added", sha="d" * 40),  # numbered series
        Change(f"{RUNNER.dir}/{T3}_e.sql", "renamed", f"{RUNNER.dir}/0049_e.sql", "e" * 40),
    ]
    assert [change.path for change in mn.wanted((RUNNER_IDS, HUB), listed)] == [
        f"{RUNNER.dir}/{T3}_a.sql",
        f"{RUNNER.dir}/{T3}_e.sql",
    ]
