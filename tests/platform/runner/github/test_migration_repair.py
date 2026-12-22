"""The repair of a duplicate migration on the base (ADR-504 sections 6 and 7): `released.txt`, the check's judgement of
a repair (`migration_numbers.assess`) and its reads (the branch keeper's part left with ADR-1316 P9a). The night of
#507 and #514 (runner `0058` three times, `0058_golden_guest_changes` kept, the others and #510's files moved) is the
first case."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import httpx

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.github import migration_numbers as mn
from agent_runner.github.client import GitHubClient, RateGate
from agent_runner.github.migration_numbers import (
    REPAIR_RESULT_TEXT,
    REPAIR_TEXT,
    Change,
    Finding,
    Inputs,
    Released,
    Series,
    assess,
    describe,
    parse_released,
)

RUNNER = Series("runner", "db/runner")
HUB = Series("hub", "db/hub")
SERIES = (RUNNER, HUB)
NIGHT = [f"{n:04d}_step{n}.sql" for n in range(1, 58)] + [
    "0058_vm_cordon.sql",
    "0058_golden_guest_changes.sql",
    "0058_moved_target.sql",
    "0059_keeper_findings.sql",
    "0060_moved_target_turn_start.sql",
]
BASE = {"runner": NIGHT, "hub": ["0001_hub.sql"]}
SEED = Released({f"{n:04d}_step{n}": 48 for n in range(1, 58)}, 48)
TRUSTED = Released({**SEED.stems, "0058_golden_guest_changes": 49}, 48)
MOVES = [
    ("0058_vm_cordon.sql", "0059_vm_cordon.sql"),
    ("0058_moved_target.sql", "0060_moved_target.sql"),
    ("0059_keeper_findings.sql", "0061_keeper_findings.sql"),
    ("0060_moved_target_turn_start.sql", "0062_moved_target_turn_start.sql"),
]


def renamed(old: str, new: str, series: Series = RUNNER, changes: int | None = 0) -> Change:
    return Change(f"{series.dir}/{new}", "renamed", f"{series.dir}/{old}", "a" * 40, changes)


REPAIR = [renamed(old, new) for old, new in MOVES]


def test_released_txt_is_read_strictly() -> None:
    raw = b"# seed 48\n# a comment\n\n0001_runner 43\n  0002_x 48\n"
    assert parse_released(raw) == Released({"0001_runner": 43, "0002_x": 48}, 48)
    assert not parse_released(raw).trusted
    assert parse_released(raw + b"0003_y 49\n").trusted
    for broken in (b"", b"\xff", b"0001_runner 43\n", b"# seed 48\n0001_runner\n", b"# seed 48\n0001_runner 0\n"):
        assert parse_released(broken) == Released(), broken
    assert parse_released(b"# seed 48\n0001_a 43\n0001_a 44\n") == Released()  # a stem twice
    assert not Released().trusted


def test_the_night_of_514_while_released_txt_cannot_be_trusted() -> None:
    """Only the seed is listed: the renames stay `changed`, with the repair text, never the undo text; the numbers they
    take are judged against the base without the moved files and fit."""
    found = assess(SERIES, BASE, REPAIR, released={"runner": SEED})
    assert found.findings == tuple(Finding("runner", "changed", old, repair=REPAIR_TEXT) for old, _ in sorted(MOVES))
    assert found.repairs == frozenset({"runner"})
    assert found.added == (("runner", 59), ("runner", 60), ("runner", 61), ("runner", 62))
    assert describe(found, (), "develop") == (
        "failure",
        f"not mergeable: runner renames 0058_moved_target.sql: {REPAIR_TEXT} (+3 more)",
    )
    # without released.txt at all the same
    assert assess(SERIES, BASE, REPAIR).findings == found.findings


def test_the_night_of_514_once_released_txt_is_trusted() -> None:
    found = assess(SERIES, BASE, REPAIR, released={"runner": TRUSTED})
    assert (found.findings, found.repairs) == ((), frozenset({"runner"}))
    assert describe(found, (), "develop")[0] == "success"
    # a released file is never moved, and a numbered file keeps its bytes
    released = Released({**TRUSTED.stems, "0058_vm_cordon": 49}, 48)
    assert assess(SERIES, BASE, REPAIR, released={"runner": released}).findings == (
        Finding("runner", "changed", "0058_vm_cordon.sql"),
    )
    edited = [renamed("0058_vm_cordon.sql", "0059_vm_cordon.sql", changes=2), *REPAIR[1:]]
    assert assess(SERIES, BASE, edited, released={"runner": TRUSTED}).findings == (
        Finding("runner", "changed", "0058_vm_cordon.sql"),
    )
    # the result must be gapless: a moved file that skips a number is a gap, and no rename of the series passes
    gap = [*REPAIR[:3], renamed("0060_moved_target_turn_start.sql", "0064_moved_target_turn_start.sql")]
    assert assess(SERIES, BASE, gap, released={"runner": TRUSTED}).findings == (
        *(Finding("runner", "changed", old, repair=REPAIR_RESULT_TEXT) for old, _ in sorted(MOVES)),
        Finding("runner", "gap", "0064_moved_target_turn_start.sql", 62),
    )


def test_a_repair_that_leaves_the_duplicate_or_a_gap_never_passes() -> None:
    """Released 0001 to 0062, unreleased 0063, 0064 and 0065 twice: moving 0063 or 0064 alone to 0066 leaves 0065 twice
    and a gap, which the runner refuses to load; only moving one 0065 to 0066 repairs the series."""
    base = {
        "runner": [*(f"{n:04d}_s{n}.sql" for n in range(1, 65)), "0065_a.sql", "0065_b.sql"],
        "hub": ["0001_hub.sql"],
    }
    trusted = Released({**{f"{n:04d}_s{n}": 48 for n in range(1, 63)}, "0001_s1": 49}, 48)
    for old in ("0063_s63.sql", "0064_s64.sql"):
        found = assess(SERIES, base, [renamed(old, "0066" + old[4:])], released={"runner": trusted})
        assert found.findings == (Finding("runner", "changed", old, repair=REPAIR_RESULT_TEXT),)
        assert describe(found, (), "develop") == (
            "failure",
            f"not mergeable: runner renames {old}: {REPAIR_RESULT_TEXT}",
        )
    fixed = assess(SERIES, base, [renamed("0065_b.sql", "0066_b.sql")], released={"runner": trusted})
    assert (fixed.findings, fixed.repairs) == ((), frozenset({"runner"}))


def test_a_rename_without_a_duplicate_stays_changed() -> None:
    clean = {"runner": [f"{n:04d}_step{n}.sql" for n in range(1, 58)], "hub": ["0001_hub.sql"]}
    found = assess(SERIES, clean, [renamed("0057_step57.sql", "0058_step57.sql")], released={"runner": TRUSTED})
    assert found.findings == (Finding("runner", "changed", "0057_step57.sql"),)
    assert found.repairs == frozenset()
    assert describe(found, (), "develop")[1] == "not mergeable: runner changes 0057_step57.sql, already on develop"
    # a rename into another series is a change too, not a repair
    move = Change(f"{HUB.dir}/0002_vm_cordon.sql", "renamed", f"{RUNNER.dir}/0058_vm_cordon.sql", changes=0)
    across = assess(SERIES, BASE, [move])
    assert across.findings[0] == Finding("runner", "changed", "0058_vm_cordon.sql")


def test_a_duplicate_id_in_two_series_is_repaired_by_a_restamp() -> None:
    a, b = 20261203101530, 20261203120000
    ids = (Series("runner", RUNNER.dir, ids=True), Series("hub", HUB.dir, ids=True))
    base = {"runner": ["0001_runner.sql", f"{a}_cordon.sql"], "hub": ["0001_hub.sql", f"{a}_links.sql"]}
    # an ID repair may rewrite its `-- requires:` lines
    restamp = [replace(renamed(f"{a}_cordon.sql", f"{b}_cordon.sql", changes=3), requirements_only=True)]
    trusted = Released({"0001_runner": 48, "0002_x": 49}, 48)
    found = assess(ids, base, restamp, released={"runner": trusted})
    assert (found.findings, found.added, found.repairs) == ((), (("runner", b),), frozenset({"runner"}))
    untrusted = assess(ids, base, restamp)
    assert untrusted.findings == (Finding("runner", "changed", f"{a}_cordon.sql", repair=REPAIR_TEXT),)
    # a restamp onto the other series' ID leaves the duplicate: never a repair
    onto = [renamed(f"{a}_cordon.sql", f"{a}_cordon2.sql")]
    assert assess(ids, base, onto, released={"runner": trusted}).findings[0] == Finding(
        "runner", "changed", f"{a}_cordon.sql", repair=REPAIR_RESULT_TEXT
    )
    # no ID twice on the base: a restamp of a base file is a change
    single = {"runner": ["0001_runner.sql", f"{a}_cordon.sql"], "hub": ["0001_hub.sql"]}
    assert assess(ids, single, restamp, released={"runner": trusted}).findings == (
        Finding("runner", "changed", f"{a}_cordon.sql"),
    )


def test_an_id_twice_in_one_series_is_a_duplicate_its_repair_fixes() -> None:
    """Two merges within one poll can give one series the same ID twice (ADR-504 section 6): files are counted."""
    a, b = 20261203101530, 20261203101535
    ids = (Series("runner", RUNNER.dir, ids=True), Series("hub", HUB.dir, ids=True))
    base = {"runner": ["0001_runner.sql"], "hub": ["0001_hub.sql", f"{a}_x.sql", f"{a}_y.sql"]}
    restamp = [renamed(f"{a}_y.sql", f"{b}_y.sql", HUB)]
    trusted = Released({"0001_hub": 48, "0002_x": 49}, 48)
    found = assess(ids, base, restamp, released={"hub": trusted})
    assert (found.findings, found.repairs) == ((), frozenset({"hub"}))
    # the restamp that leaves the pair in place is no repair
    same = [renamed(f"{a}_y.sql", f"{a}_z.sql", HUB)]
    assert assess(ids, base, same, released={"hub": trusted}).findings[0] == Finding(
        "hub", "changed", f"{a}_y.sql", repair=REPAIR_RESULT_TEXT
    )


def test_a_repair_moves_no_released_file_and_nothing_before_the_duplicate() -> None:
    """A file the seed lists is released even while the file cannot be trusted; a file before the duplicate stays."""
    base = {"runner": ["0001_a.sql", "0002_b.sql", "0003_c.sql", "0003_d.sql"], "hub": ["0001_hub.sql"]}
    seed = Released({"0001_a": 48, "0002_b": 48}, 48)
    moves = [
        renamed("0002_b.sql", "0003_b.sql"),
        renamed("0003_c.sql", "0002_c.sql"),
        renamed("0003_d.sql", "0004_d.sql"),
    ]
    assert assess(SERIES, base, moves, released={"runner": seed}).findings == (
        Finding("runner", "changed", "0002_b.sql"),  # released: the undo text, never "the review decides"
        Finding("runner", "changed", "0003_c.sql", repair=REPAIR_TEXT),
        Finding("runner", "changed", "0003_d.sql", repair=REPAIR_TEXT),
    )
    trusted = Released({"0001_a": 48, "0002_b": 49}, 48)
    early = {"runner": ["0001_a.sql", "0002_b.sql", "0003_c.sql", "0004_d.sql", "0004_e.sql"], "hub": ["0001_hub.sql"]}
    shift = [renamed("0003_c.sql", "0005_c.sql"), renamed("0004_d.sql", "0003_d.sql")]
    found = assess(SERIES, early, shift, released={"runner": trusted}).findings
    assert found[0] == Finding("runner", "changed", "0003_c.sql")  # 0003 is before the duplicate 0004
    assert [item.file for item in found if item.code == "changed"] == ["0003_c.sql"]


def test_an_id_repair_may_rewrite_requirement_lines_only() -> None:
    """GitHub's patch of the restamped file: only `-- requires:` lines changed passes, any other line is a change."""
    assert mn.requirements_only("@@ -1,2 +1,2 @@\n--- requires: 20261203101530_a\n+-- requires: 20261203120000_a\n x")
    assert not mn.requirements_only("@@ -1 +1 @@\n-SELECT 1;\n+SELECT 2;")
    assert not mn.requirements_only("")
    item = {"filename": "d/b.sql", "status": "renamed", "previous_filename": "d/a.sql", "changes": 2}
    assert mn._change({**item, "patch": "@@ -1 +1 @@\n--- requires: x\n+-- requires: y"}) == Change(
        "d/b.sql", "renamed", "d/a.sql", None, 2, True
    )
    a, b = 20261203101530, 20261203120000
    ids = (Series("runner", RUNNER.dir, ids=True), Series("hub", HUB.dir, ids=True))
    base = {"runner": ["0001_runner.sql", f"{a}_cordon.sql"], "hub": ["0001_hub.sql", f"{a}_links.sql"]}
    trusted = Released({"0001_runner": 48, "0002_x": 49}, 48)
    rewritten = Change(f"{RUNNER.dir}/{b}_cordon.sql", "renamed", f"{RUNNER.dir}/{a}_cordon.sql", "a" * 40, 2, True)
    edited = Change(f"{RUNNER.dir}/{b}_cordon.sql", "renamed", f"{RUNNER.dir}/{a}_cordon.sql", "a" * 40, 2, False)
    assert assess(ids, base, [rewritten], released={"runner": trusted}).findings == ()
    assert assess(ids, base, [edited], released={"runner": trusted}).findings == (
        Finding("runner", "changed", f"{a}_cordon.sql"),
    )
    # a numbered file keeps its bytes (ADR-504 section 7)
    numbered = Change(f"{RUNNER.dir}/0059_vm_cordon.sql", "renamed", f"{RUNNER.dir}/0058_vm_cordon.sql", None, 2, True)
    assert assess(SERIES, BASE, [numbered, *REPAIR[1:]], released={"runner": TRUSTED}).findings == (
        Finding("runner", "changed", "0058_vm_cordon.sql"),
    )


def test_renamed_in_names_the_series_of_a_rename_within_it() -> None:
    changes = [
        *REPAIR,
        renamed("0001_hub.sql", "0001_other.sql", HUB),
        Change(f"{HUB.dir}/0002_x.sql", "renamed", "docs/0002_x.sql"),  # from outside
        Change("docs/a.md", "renamed", "docs/b.md"),
        Change(f"{HUB.dir}/0003_y.sql", "added"),
    ]
    assert mn.renamed_in(SERIES, changes) == [RUNNER, HUB]
    assert mn.renamed_in(SERIES, REPAIR) == [RUNNER]


def test_settle_hands_released_txt_to_both_passes() -> None:
    inputs = Inputs(SERIES, BASE, tuple(REPAIR), released={"runner": TRUSTED})
    assert mn.settle({5: inputs})[5].findings == ()


# -- reads at the CI GitHub double -----------------------------------------------------------------------------------

REPO = "example-org/example-repo"
TOKEN = "ghs_repair0001"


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


def test_the_reader_reads_released_txt_only_for_a_rename() -> None:
    double = CiGitHub("Iv23-test")
    double.installations[11] = Installation({REPO}, {"pull_requests": "read", "contents": "read"})
    double.tokens[TOKEN] = 11
    declaration = b'{"series": [{"name": "runner", "dir": "db/runner"}, {"name": "hub", "dir": "db/hub"}]}'
    double.files[(REPO, "develop", mn.SERIES_PATH)] = declaration
    double.directories[(REPO, "develop", RUNNER.dir)] = [*NIGHT, "released.txt"]
    double.directories[(REPO, "develop", HUB.dir)] = ["0001_hub.sql"]
    seed = "# seed 48\n" + "".join(f"{n:04d}_step{n} 48\n" for n in range(1, 58)) + "0058_golden_guest_changes 49\n"
    double.files[(REPO, "develop", f"{RUNNER.dir}/released.txt")] = seed.encode()
    double.pull_files[(REPO, 7)] = [
        {
            "filename": f"{RUNNER.dir}/{new}",
            "status": "renamed",
            "previous_filename": f"{RUNNER.dir}/{old}",
            "changes": 0,
        }
        for old, new in MOVES
    ]
    double.pull_files[(REPO, 8)] = [
        {
            "filename": f"{HUB.dir}/0002_x.sql",
            "status": "renamed",
            "previous_filename": f"{HUB.dir}/0001_hub.sql",
            "changes": 0,
            "sha": "b" * 40,
        }
    ]

    async def act(client: GitHubClient) -> Any:
        reader = mn.Reader(client)
        found: list[Inputs] = []
        for number in (7, 7, 8):
            item = await reader.inputs(REPO, number, "develop")
            assert isinstance(item, Inputs)
            found.append(item)
        missing = await mn.read_released(client, REPO, "develop", HUB.dir)
        return found, missing

    found, missing = _run(double, act)
    seven, again, eight = (assess(item.series, item.base, item.changes, released=item.released) for item in found)
    assert found[0].released == {"runner": TRUSTED}
    assert (seven.findings, seven.repairs) == ((), frozenset({"runner"}))
    assert again == seven
    assert found[2].released == {"hub": Released()}
    assert eight.findings == (Finding("hub", "changed", "0001_hub.sql"),)  # no duplicate
    assert missing == Released()
    reads = [path for method, path in double.journal if method == "GET"]
    assert reads.count(f"/repos/{REPO}/contents/{RUNNER.dir}/released.txt") == 1  # once per reader and base
