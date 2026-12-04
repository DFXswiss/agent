"""The repair of a duplicate migration on the base (ADR-504 sections 6 and 7): `released.txt`, the check's judgement of
a repair (`migration_numbers.assess`), its reads, and the branch keeper on a repair branch (`keeper_migrations`). The
night of #507 and #514 (runner `0058` three times, `0058_golden_guest_changes` kept, the others and #510's files moved)
is the first case."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
from typing import Any

import httpx

from agent_doubles.ci.github import CiGitHub, Installation
from agent_runner.github import gitobj
from agent_runner.github import keeper_migrations as km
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


# -- the branch keeper on a repair branch ----------------------------------------------------------------------------

MODE = "100644"


def entry(text: str) -> tuple[str, str]:
    return (MODE, gitobj.blob_sha(text.encode()))


def test_own_changes_pairs_the_renames_of_migrations() -> None:
    o = {"db/runner/0058_a.sql": entry("a"), "db/runner/0059_b.sql": entry("b"), "db/runner/0060_c.sql": entry("c")}
    head = {
        "db/runner/0061_a.sql": entry("a"),  # same bytes
        "db/runner/0062_b.sql": entry("b2"),  # same name after the version
        "db/runner/0063_x.sql": entry("x"),  # new
        "db/hub/0060_c.sql": entry("c"),  # another directory: no rename
    }
    assert km.own_changes(o, head) == [
        Change("db/hub/0060_c.sql", "added", sha=entry("c")[1]),
        Change("db/runner/0060_c.sql", "removed"),
        Change("db/runner/0061_a.sql", "renamed", "db/runner/0058_a.sql", entry("a")[1], 0),
        Change("db/runner/0062_b.sql", "renamed", "db/runner/0059_b.sql", entry("b2")[1], None),
        Change("db/runner/0063_x.sql", "added", sha=entry("x")[1]),
    ]
    # two added files with the same name after the version: no guess
    two = {"db/runner/0061_b.sql": entry("1"), "db/runner/0062_b.sql": entry("2")}
    assert [change.status for change in km.own_changes({"db/runner/0059_b.sql": entry("b")}, two)] == [
        "removed",
        "added",
        "added",
    ]


def _night_trees() -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    base = {f"db/runner/{name}": entry(name) for name in NIGHT}
    base["db/hub/0001_hub.sql"] = entry("hub")
    head = dict(base)
    for old, new in MOVES:
        head[f"db/runner/{new}"] = head.pop(f"db/runner/{old}")
    return base, head, base


def test_the_keeper_renumbers_nothing_on_a_repair_branch() -> None:
    o, head, base = _night_trees()
    # meanwhile the base took 0059 once more: a new collision the session has to fix by extending its repair
    moved_base = {**base, "db/runner/0059_new.sql": entry("new")}
    plan = km.check(SERIES, o, head, moved_base, found=km.Rivals(released={"runner": SEED}))
    assert plan.assessment.repairs == frozenset({"runner"})
    assert plan.renames == ()
    told = km.note(plan, "develop", merged=False)
    assert f"runner 0058_vm_cordon.sql: {REPAIR_RESULT_TEXT}" in told  # 0059 is twice in the series again
    assert "undo the change" not in told
    assert told.endswith(
        "This branch repairs a duplicate on develop: move only unreleased migrations of the series from the duplicate"
        " on, keep the dependency order, and rewrite the references to them, also in lines on develop."
    )
    trusted = km.check(SERIES, o, head, base, found=km.Rivals(released={"runner": TRUSTED}))
    assert (trusted.assessment.findings, trusted.renames) == ((), ())
    assert km.note(trusted, "develop", merged=False) == ""


def test_the_keeper_converts_and_restamps_nothing_in_a_repaired_id_series() -> None:
    """An ID series with a duplicate ID on the base: the branch restamps the runner's file (the repair) and adds a
    numbered migration the keeper would convert elsewhere; in the repaired series it renames nothing."""
    a, b = 20261203101530, 20261203120000
    ids = (Series("runner", RUNNER.dir, ids=True), Series("hub", HUB.dir, ids=True))
    base = {
        "db/runner/0001_runner.sql": entry("r"),
        f"db/runner/{a}_cordon.sql": entry("cordon"),
        "db/hub/0001_hub.sql": entry("h"),
        f"db/hub/{a}_links.sql": entry("links"),
    }
    head = {k: v for k, v in base.items() if k != f"db/runner/{a}_cordon.sql"}
    head[f"db/runner/{b}_cordon.sql"] = entry("cordon")
    head["db/runner/0002_new.sql"] = entry("new")
    trusted = Released({"0001_runner": 48, "0002_x": 49}, 48)
    plan = km.check(ids, base, head, base, found=km.Rivals(released={"runner": trusted}), now=None)
    assert plan.assessment.repairs == frozenset({"runner"})
    assert plan.renames == ()
    assert [item.code for item in plan.assessment.findings] == ["name"]  # the numbered file is only named


class Blobs:
    """`GET /git/blobs/{sha}` of `merge_base.blob` in memory."""

    def __init__(self, *texts: bytes) -> None:
        self.blobs = {gitobj.blob_sha(text): text for text in texts}
        self.asked: list[str] = []

    async def items(self, path: str, *, max_pages: int) -> list[Any]:
        """No other open pull request."""
        self.asked.append(path)
        return []

    async def request(self, method: str, path: str, params: Any = None) -> Any:
        self.asked.append(path)
        content = self.blobs[path.rpartition("/")[2]]
        return type("Answer", (), {"data": {"encoding": "base64", "content": base64.b64encode(content).decode()}})()


def test_rivals_finds_a_restamp_that_rewrote_only_requirement_lines() -> None:
    """In an ID series the keeper reads both blobs of a rename whose bytes changed: only `-- requires:` lines changed is
    what the check reads from GitHub's patch, so the keeper's note agrees with the status."""
    a, b = 20261203101530, 20261203120000
    ids = (Series("runner", RUNNER.dir, ids=True), Series("hub", HUB.dir, ids=True))
    old, new, other = (
        b"-- requires:  0001_runner\nSELECT 1;\n",  # the line is rewritten, its requirement stays valid
        b"-- requires: 0001_runner\nSELECT 1;\n",
        b"SELECT 2;\n",
    )
    base = {
        "db/runner/0001_runner.sql": entry("r"),
        f"db/runner/{a}_cordon.sql": (MODE, gitobj.blob_sha(old)),
        "db/hub/0001_hub.sql": entry("h"),
        f"db/hub/{a}_links.sql": entry("links"),
    }
    head = {k: v for k, v in base.items() if k != f"db/runner/{a}_cordon.sql"}
    head[f"db/runner/{b}_cordon.sql"] = (MODE, gitobj.blob_sha(new))
    client: Any = Blobs(old, new, other)
    found = asyncio.run(km.rivals(client, "o/r", ids, o=base, head=head, base=base, base_ref="develop", number=3))
    assert found.rewritten == frozenset({f"db/runner/{b}_cordon.sql"})
    trusted = Released({"0001_runner": 48, "0002_x": 49}, 48)
    plan = km.check(ids, base, head, base, found=replace(found, released={"runner": trusted}))
    assert (plan.assessment.findings, plan.renames) == ((), ())
    # any other change of the bytes is a change
    head[f"db/runner/{b}_cordon.sql"] = (MODE, gitobj.blob_sha(other))
    edited = asyncio.run(km.rivals(client, "o/r", ids, o=base, head=head, base=base, base_ref="develop", number=3))
    assert edited.rewritten == frozenset()
    assert km.check(ids, base, head, base, found=replace(edited, released={"runner": trusted})).assessment.findings == (
        Finding("runner", "changed", f"{a}_cordon.sql"),
    )


def test_rivals_reads_released_txt_of_a_repaired_series() -> None:
    o, head, base = _night_trees()
    text = b"# seed 48\n0001_step1 48\n0058_golden_guest_changes 49\n"
    with_file = {**base, "db/runner/released.txt": (MODE, gitobj.blob_sha(text))}
    client: Any = Blobs(text)
    found = asyncio.run(km.rivals(client, "o/r", SERIES, o=o, head=head, base=with_file, base_ref="develop", number=3))
    assert found == km.Rivals(released={"runner": Released({"0001_step1": 48, "0058_golden_guest_changes": 49}, 48)})
    # without the file the series has no trusted record; a branch without a rename reads nothing
    bare: Any = Blobs()
    assert asyncio.run(
        km.rivals(bare, "o/r", SERIES, o=o, head=head, base=base, base_ref="develop", number=3)
    ) == km.Rivals(released={"runner": Released()})
    assert asyncio.run(km.rivals(bare, "o/r", SERIES, o=o, head=o, base=base, base_ref="d", number=3)) == km.Rivals()
    assert bare.asked == []
