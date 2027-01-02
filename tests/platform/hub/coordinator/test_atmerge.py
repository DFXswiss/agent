"""U-HUB-coordinator: how a check of the platform's CI controller stood at a merge (`agent_hub.coordinator.atmerge`)
beside the live decision (`agent_hub.automerge.hubfacts`) over the same entries: what the rows prove is exactly its
answer, and what they no longer prove is never another one."""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import atmerge, light
from agent_hub.crypto.encoding import format_time
from agent_hub.dfx_app import display

REPO, HEAD, DIGEST = "invented-org/invented-core", "b" * 40, "c" * 12
MERGED = datetime(2026, 12, 1, 10, tzinfo=UTC)
PASSED = MERGED - timedelta(minutes=5)
"""When the facts that say that everything passed were built."""
HEAVY = frozenset({"agent/heavy"})
NAMES = (light.STATUS, "agent/checks", "agent/heavy", hubfacts.MIGRATIONS)
LATER = MERGED + timedelta(minutes=2)
Lists = tuple[list[dict[str, Any]], list[dict[str, Any]]]


@dataclass(frozen=True)
class Entry:
    """A status or check run of one name at a head: its state, when it was posted, ended or, unfinished, began, and who
    wrote it: the controller (`own`), another account or App (`other`), or the workflow of GitHub `a` or `b`."""

    form: str
    state: str
    at: datetime
    who: str

    @property
    def app(self) -> tuple[int, str]:
        own, slug = display.app()
        return {"own": (own, slug), "other": (own + 1, "invented-app")}.get(self.who, (15368, "github-actions"))

    @property
    def began(self) -> datetime:
        return self.at if self.state == "pending" else self.at - timedelta(minutes=1)

    @property
    def login(self) -> str:
        return str(light.controller()) if self.who == "own" else "dev-one"


def drawn(source: random.Random, *, states: tuple[str, ...], most: int = 5) -> list[Entry]:
    """Up to `most` entries in order of time, half a minute apart at least, the last one before `PASSED`."""
    found: list[Entry] = []
    at = PASSED - timedelta(minutes=30)
    for _ in range(source.randint(0, most)):
        at += timedelta(seconds=source.choice([30, 90, 240]))
        form = source.choice(["status", "check_run"])
        who = source.choice(["own", "own", "other"] if form == "status" else ["own", "own", "other", "a", "b"])
        state = source.choice(["success", "success", "failure", "pending"] if form == "status" else states)
        found.append(Entry(form, state, at, who))
    return found


class _GitHub:
    """GitHub's answers about a head with the entries: each under the number of its place, of the check runs the newest
    one of each App and workflow as the latest."""

    def __init__(self, name: str, entries: list[Entry]) -> None:
        placed = list(enumerate(entries, start=1))
        self.statuses = [
            {
                "id": number,
                "context": name,
                "state": one.state,
                "description": f"[{DIGEST}] Invented",
                "creator": {"login": one.login},
                "created_at": format_time(one.at),
            }
            for number, one in reversed(placed)
            if one.form == "status"
        ]
        self.runs = {
            number: {
                "id": number,
                "name": name,
                "status": "queued" if one.state == "pending" else "completed",
                "conclusion": None if one.state == "pending" else one.state,
                "started_at": format_time(one.began),
                "completed_at": None if one.state == "pending" else format_time(one.at),
                "external_id": DIGEST,
                "app": dict(zip(("id", "slug"), one.app, strict=True)),
            }
            for number, one in placed
            if one.form == "check_run"
        }
        self.latest = {one.who: number for number, one in placed if one.form == "check_run"}

    async def items(self, _path: str, **_query: Any) -> list[dict[str, Any]]:
        return [self.runs[number] for number in self.latest.values()]

    async def get(self, path: str, _query: dict[str, Any]) -> Any:
        if path.endswith("/status"):
            return {"statuses": self.statuses[:1], "total_count": len(self.statuses[:1])}
        return self.statuses if path.endswith("/statuses") else {"check_runs": list(self.runs.values())}


async def _lists(read: _GitHub) -> tuple[Lists | None, hubfacts.Aggregate | None]:
    listed = await hubfacts.check_lists(read, REPO, HEAD)
    return await hubfacts.judged_lists(read, REPO, HEAD, DIGEST, listed, heavy=HEAVY)


def passes(name: str, entries: list[Entry]) -> bool:
    """What the live decision says of a head whose checks of the name are these entries."""
    lists, aggregate = asyncio.run(_lists(_GitHub(name, entries)))
    assert lists is not None
    counted = name != light.STATUS or (aggregate is not None and aggregate.state == "success")
    return counted and checks.checks_state(*lists) in ("success", "none")


def _rows(name: str, entries: list[Entry]) -> list[atmerge.Row]:
    """What the hub keeps of them, everything of it known."""
    rows = []
    for number, one in enumerate(entries, start=1):
        said, run = None if one.state == "pending" else one.state, one.form == "check_run"
        app, slug = one.app if run else (None, None)
        workflow = one.who if run and one.who in ("a", "b") else ""
        known = (one.began if run else None, one.at, number, one.at, None, None if run else one.login)
        rows.append(atmerge.Row(one.form, name, said, *known, app, slug, workflow))
    return rows


@pytest.fixture(autouse=True)
def _platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(light, "PLATFORM", {REPO: ("checks",)})


STATES = ("success", "success", "failure", "cancelled", "neutral", "skipped", "pending")


def test_what_the_rows_prove_is_what_the_live_decision_says() -> None:
    """Invented heads whose every row is complete: no answer is missing, and each is the live one."""
    source, answers = random.Random(5727), set[tuple[str, bool]]()
    for _ in range(1500):
        name, entries = source.choice(NAMES), drawn(source, states=STATES)
        found = atmerge.verdict(REPO, name, _rows(name, entries), MERGED, passed=PASSED, heavy=HEAVY)
        live = passes(name, entries)
        assert found is not None, (name, entries)
        assert (found != atmerge.FAILURE) is live, (name, entries)
        answers.add((name, live))
    # a red run of another App is a check of the head under every name, also that of a heavy one
    assert answers == {(name, live) for name in NAMES for live in (True, False)}


def _forgotten(source: random.Random, row: atmerge.Row) -> atmerge.Row:
    """The row without something the hub may not have kept: whose it is, when a run began, or how it stood before."""
    if row.kind == "status":
        return row._replace(login=source.choice([None, "no login"]))
    lost = source.choice(["owner", "start", "state"])
    if lost == "owner":
        return row._replace(app=None, slug=None, workflow="")
    if lost == "start":
        return row._replace(started=None)
    if row.conclusion is not None:
        return row
    return row._replace(conclusion="success", at=LATER, received=LATER, started=source.choice([None, row.started]))


def test_what_the_rows_no_longer_prove_is_unknown_and_never_another_answer() -> None:
    """The same heads with one or two rows that lost something, some without the facts: the live answer or none."""
    source, answers = random.Random(2757), set[bool | None]()
    for _ in range(1500):
        name, entries = source.choice(NAMES), drawn(source, states=STATES, most=4)
        rows = _rows(name, entries)
        for place in source.sample(range(len(rows)), min(len(rows), source.randint(1, 2))):
            rows[place] = _forgotten(source, rows[place])
        facts = source.random() < 0.7
        found = atmerge.verdict(
            REPO, name, rows, MERGED, passed=PASSED if facts else None, heavy=HEAVY if facts else None
        )
        if found is not None:
            assert (found != atmerge.FAILURE) is passes(name, entries), (name, entries, rows, facts)
        answers.add(None if found is None else found != atmerge.FAILURE)
    assert answers == {True, False, None}


def test_more_ways_than_are_tried_are_unknown_but_no_green_one_is_none() -> None:
    """Statuses nobody can be named for: beyond `MOST` ways the check is unknown, unless none of them passed."""
    at = MERGED - timedelta(minutes=20)
    for state, judged in (("success", None), ("failure", atmerge.FAILURE)):
        posted = [Entry("status", state, at + timedelta(seconds=number), "own") for number in range(12)]
        rows = [row._replace(login=None) for row in _rows(light.STATUS, posted)]
        assert atmerge.verdict(REPO, light.STATUS, rows, MERGED, passed=PASSED, heavy=HEAVY) == judged


def _run(number: int, state: str | None, at: datetime, **changes: Any) -> atmerge.Row:
    """A check run `agent/checks` of another App in the mirror, known at once; `changes`: other fields of the row."""
    app, slug = Entry("check_run", "", at, "other").app
    row = atmerge.Row("check_run", "agent/checks", state, None, at, number, at, None, None, app, slug, "")
    return row._replace(**changes)


def _verdict(rows: list[atmerge.Row]) -> str | None:
    return atmerge.verdict(REPO, "agent/checks", rows, MERGED, passed=PASSED, heavy=HEAVY)


def test_a_large_ambiguous_name_is_unknown_before_any_way_of_it_is_built(monkeypatch: pytest.MonkeyPatch) -> None:
    """2,000 runs of GitHub whose workflow nobody knows, green and red in turns: each may be of 2,000 workflows, so
    four million ways. Red before: each was built."""

    def built(*_known: Any) -> Any:
        raise AssertionError("a way was built")

    monkeypatch.setattr(atmerge, "_way", built)
    at, states = MERGED - timedelta(hours=2), ("success", "failure")
    app: dict[str, Any] = {"app": 15368, "slug": "github-actions"}
    assert _verdict([_run(number, states[number % 2], at, **app) for number in range(1, 2001)]) is None


@pytest.mark.parametrize(
    ("mirrored", "seconds", "judged"),
    [
        # either may be the newer one
        ("success", 0, None),
        ("failure", 0, None),
        ("success", -1, atmerge.SUCCESS),
        ("success", 1, atmerge.FAILURE),
    ],
)
def test_two_statuses_of_one_second_stood_in_either_order(mirrored: str, seconds: int, judged: str | None) -> None:
    """The controller's status in the mirror and the hub's own row of the other state, whose ID says nothing. Red
    before: the own one of the same second was always the newer one."""
    at = MERGED - timedelta(minutes=20)
    [known] = _rows("agent/checks", [Entry("status", mirrored, at, "own")])
    own = at + timedelta(seconds=seconds)
    other = "failure" if mirrored == "success" else "success"
    kept = known._replace(conclusion=other, at=own, number=2**60, received=own, since=own, login=None)
    assert _verdict([known, kept]) == judged


@pytest.mark.parametrize(("start", "judged"), [(True, atmerge.SUCCESS), (False, None)])
def test_an_unfinished_run_without_a_known_start_may_have_begun_at_any_time(start: bool, judged: str | None) -> None:
    """The controller's newer green status outlived its queued run if that one began more than a minute before. Red
    before: the time the run was read stood for its start."""
    at = MERGED - timedelta(minutes=20)
    queued = Entry("check_run", "pending", at, "own")
    run, status = _rows("agent/checks", [queued, Entry("status", "success", at + timedelta(minutes=5), "own")])
    assert _verdict([run if start else run._replace(started=None), status]) == judged


END = MERGED - timedelta(minutes=20)
"""When the run of `test_a_run_of_which_the_hub_knows_more_than_its_end` ended green."""
NEXT = END + timedelta(minutes=5)
OPENED = END + timedelta(microseconds=1)
"""The time the hub gives a run it read unfinished after that end."""


@pytest.mark.parametrize(
    ("later", "foreign", "own"),
    [
        # known as unfinished before the merge
        ({"conclusion": None, "at": OPENED, "received": NEXT}, atmerge.FAILURE, atmerge.FAILURE),
        # known as unfinished only after it: when it was opened again says its start alone
        ({"conclusion": None, "at": OPENED, "received": LATER}, None, None),
        # the controller may open a run later than the start it names
        ({"conclusion": None, "at": NEXT, "received": LATER, "started": NEXT}, atmerge.FAILURE, None),
        ({"conclusion": None, "at": LATER, "received": LATER, "started": LATER}, atmerge.SUCCESS, atmerge.SUCCESS),
        # it ended a second time
        ({"conclusion": "success", "at": LATER, "received": LATER, "started": NEXT}, atmerge.FAILURE, None),
        ({"conclusion": "success", "at": LATER, "received": LATER}, None, None),
        # an older state
        ({"conclusion": None, "at": END - timedelta(minutes=1), "received": LATER}, atmerge.SUCCESS, atmerge.SUCCESS),
    ],
)
def test_a_run_of_which_the_hub_knows_more_than_its_end(
    later: dict[str, Any], foreign: str | None, own: str | None
) -> None:
    """The mirror keeps its green end of 20 minutes before the merge, the hub's own row of the same ID says `later`.
    Red before: the end counted in every case."""
    for who, judged in (("other", foreign), ("own", own)):
        app, slug = Entry("check_run", "success", END, who).app
        ended = _run(8, "success", END, app=app, slug=slug)
        assert _verdict([ended, ended._replace(**later, since=END)]) == judged, who


@pytest.mark.parametrize("state", ["success", "failure"])
@pytest.mark.parametrize("last", ["the end", "the queued one"])
@pytest.mark.parametrize("who", ["other", "own"])
@pytest.mark.parametrize("queued", ["mirror", "own row"])
def test_a_later_time_of_a_queued_run_alone_does_not_prove_that_it_was_opened_again(
    queued: str, who: str, last: str, state: str
) -> None:
    """One source keeps the end of the run, the other one the run queued with the later time of its check suite, and the
    hub read either of the two last, both before the merge. So both ways are judged, and a red end fails in each. Red
    before: the queued row counted as proof, so a green run failed."""
    app, slug = Entry("check_run", state, END, who).app
    first, second = NEXT + timedelta(minutes=1), NEXT + timedelta(minutes=2)
    read, seen = (second, first) if last == "the end" else (first, second)
    ended = _run(8, state, END, received=read, app=app, slug=slug)
    waits = _run(8, None, NEXT, received=seen, app=app, slug=slug)
    if queued == "mirror":
        ended = ended._replace(since=END)
    else:
        waits = waits._replace(since=END)
    assert _verdict([ended, waits]) == (None if state == "success" else atmerge.FAILURE)


@pytest.mark.parametrize("who", ["other", "own"])
@pytest.mark.parametrize("proof", [{"at": OPENED, "since": END}, {"at": NEXT, "started": NEXT, "since": END}])
def test_a_run_opened_again_is_unfinished_whichever_row_the_hub_read_last(proof: dict[str, Any], who: str) -> None:
    """The hub's own time of a run opened again, or a start after the end, is the proof the time of a suite is not."""
    app, slug = Entry("check_run", "success", END, who).app
    for read, seen in ((1, 2), (2, 1)):
        ended = _run(8, "success", END, received=NEXT + timedelta(minutes=read), app=app, slug=slug)
        again = _run(8, None, NEXT, received=NEXT + timedelta(minutes=seen), app=app, slug=slug)
        assert _verdict([ended, again._replace(**proof)]) == atmerge.FAILURE, (read, seen)


@pytest.mark.parametrize(("entries", "judged"), [(True, None), (False, atmerge.FAILURE)])
def test_without_the_identity_of_the_app_only_a_missing_aggregate_is_known(
    monkeypatch: pytest.MonkeyPatch, entries: bool, judged: str | None
) -> None:
    monkeypatch.setattr(light, "controller", lambda: None)
    rows = _rows(light.STATUS, [Entry("status", "success", PASSED, "own")] if entries else [])
    assert atmerge.verdict(REPO, light.STATUS, rows, MERGED, passed=PASSED, heavy=HEAVY) == judged
