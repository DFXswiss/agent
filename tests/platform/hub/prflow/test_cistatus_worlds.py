"""U-HUB-prflow ci_status (ADR-2915, `agent_hub.prflow.cistatus`, "Whose run it is"): every order of what can happen to
two pull requests that share a commit, checked against what really happened.

A world holds two pull requests, 7 on the commit `B` and 8 on `A`, that move between both. `EVENTS` are what can happen
next: a push or a return, a start of the hub that GitHub takes or that is never sent, its run on the commit the branch
is at by then (refused there when the start was for the other one), a run by hand that fails, succeeds or goes on, a
close, a write that fails, also the first one of a head, and a pause longer than `cistatus.MOVED`. Every sequence of up
to `LENGTH` of them is played, with one pass of the job after each event; then each world ends (`_end`): both close,
every start still on its way brings its run, every run ends, and the job goes on.

The truth is the world's alone: `Made.of` keeps for which commit each run was started, which no answer to the job holds.
The job reads the same facts as in the hub, through a stand-in for the database that answers its statements
(`World.execute`); `test_cistatus.py` holds the statements themselves to a real PostgreSQL. Both kinds of workflow are
played: one whose title names the commit it was started for, and one whose title says nothing."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.coordinator import light
from agent_hub.ghmirror import ci
from agent_hub.prflow import cistatus, routes
from agent_hub.prflow.cistatus import ERROR, FAILURE, PENDING, SUCCESS, Entry

LENGTH = 4
"""The events of a sequence. With more of them the last check of the test no longer holds for a workflow without a
title: here a start is never lost and nobody starts a run on a closed branch, so for some histories the world that
would explain them otherwise is missing."""
A, B = "a" * 40, "b" * 40
OTHER = {A: B, B: A}
BRANCHES = {7: "x7", 8: "x8"}
ORG, REPO_ID = UUID(int=1), UUID(int=2)
REPO = "invented-org/invented-repo"
CHAIN = {REPO: routes.Chain.of(["develop", "main"])}
BEGIN = datetime(2026, 12, 28, 12, tzinfo=UTC)
TICK = timedelta(seconds=10)
PAUSE = cistatus.MOVED + timedelta(minutes=1)
EVENTS = (
    *("push 7", "push 8", "start 7", "start 8", "unsent 7", "lands 7 red", "lands 7 green"),
    *("lands 8 red", "lands 8 green", "by hand 8 green"),
    *("by hand 7 red", "by hand 7 green", "by hand 7 goes", "by hand 8 red", "close 7", "close 8", "fail", "pause"),
)


KEPT = ("state", "description", "url", "run_id", "at", "form", "ident", "tries", "next_at")
"""What a stored entry sets, in the order of `cistatus._POSTED` after the key."""


@dataclass(frozen=True)
class Pull:
    head: str
    closed_at: datetime | None = None


@dataclass(frozen=True)
class Begun:
    """A start the hub recorded; `on_its_way` until GitHub made its run, which the hub does not know."""

    key: str
    number: int
    head: str
    at: datetime
    outcomes: tuple[str, ...]
    on_its_way: bool


@dataclass(frozen=True)
class Made:
    """A run; `of` is the commit it was started for, the truth no statement answers with."""

    id: int
    branch: str
    sha: str
    at: datetime
    conclusion: str | None
    of: str


@dataclass
class World:
    """The hub's tables, GitHub's page and what really happened. Its values never change, so a copy is shallow."""

    titled: bool
    now: datetime = BEGIN
    pulls: dict[int, Pull] = field(default_factory=lambda: {7: Pull(B), 8: Pull(A)})
    starts: list[Begun] = field(default_factory=list)
    runs: list[Made] = field(default_factory=list)
    kept: dict[str, dict[str, Any]] = field(default_factory=dict)
    shown: dict[str, Entry] = field(default_factory=dict)
    checks: dict[int, bool] = field(default_factory=dict)
    """The check runs of the App by their ID, True once one ended."""
    fails: bool = False
    failed: frozenset[str] = frozenset()
    """The commits a write failed for."""
    posted: list[tuple[str, Entry]] = field(default_factory=list)
    """What the last pass posted."""

    def copy(self) -> World:
        return replace(
            self,
            pulls=dict(self.pulls),
            starts=list(self.starts),
            runs=list(self.runs),
            kept=dict(self.kept),
            shown=dict(self.shown),
            checks=dict(self.checks),
            posted=[],
        )

    # what happens

    def happens(self, event: str) -> bool:
        """The event, False where it cannot happen or changes nothing."""
        self.now += TICK
        kind, _, rest = event.partition(" ")
        number = 8 if "8" in rest else 7
        pull = self.pulls[number]
        if kind in ("push", "start", "unsent", "by", "close") and pull.closed_at is not None:
            return False
        if kind == "push":
            self.pulls[number] = replace(pull, head=OTHER[pull.head])
        elif kind in ("start", "unsent"):
            if any(start.number == number and start.on_its_way for start in self.starts):
                return False
            sent = kind == "start"
            outcomes = ("claimed", "done" if sent else "stale")
            key = f"start {len(self.starts)}"
            self.starts.append(Begun(key, number, pull.head, self.now, outcomes, on_its_way=sent))
        elif kind == "by":
            ends = {"red": "failure", "green": "success", "goes": None}[rest.split()[-1]]
            self._made(number, pull.head, ends)
        elif kind == "lands":
            return self._lands(number, rest.split()[-1])
        elif kind == "close":
            self.pulls[number] = replace(pull, closed_at=self.now)
        elif kind == "fail":
            if self.fails:
                return False
            self.fails = True
        elif any(start.on_its_way for start in self.starts):  # GitHub makes the run of a start within `MOVED`
            return False
        else:
            self.now += PAUSE
        return True

    def _made(self, number: int, of: str, conclusion: str | None) -> None:
        made = Made(901 + len(self.runs), BRANCHES[number], self.pulls[number].head, self.now, conclusion, of)
        self.runs.append(made)

    def _lands(self, number: int, ends: str) -> bool:
        """The run of the pull request's start on its way: refused on another commit than the one it was sent for."""
        for index, start in enumerate(self.starts):
            if start.on_its_way and start.number == number:
                foreign = self.pulls[number].head != start.head
                if foreign and ends == "green":
                    return False
                self.starts[index] = replace(start, on_its_way=False)
                self._made(number, start.head, {"red": "failure", "green": "success"}.get(ends))
                return True
        return False

    def truth(self, sha: str) -> str | None:
        """How the newest run that was started for the commit ended on it; None without one."""
        for run in reversed(self.runs):
            if run.sha == run.of == sha:
                return {"failure": FAILURE, "success": SUCCESS, None: PENDING}[run.conclusion]
        return None

    def facts(self) -> tuple[Any, ...]:
        """What the hub knows: neither whether a start still is on its way nor, without a title, what a run was for."""
        starts = tuple((start.number, start.head, start.at, start.outcomes) for start in self.starts)
        runs = tuple((*(r.id, r.branch, r.sha, r.at, r.conclusion), r.of if self.titled else None) for r in self.runs)
        return (self.now, *self.pulls.items(), starts, runs, self.fails, self.failed)

    # the job's writer

    def available(self) -> bool:
        return True

    known = available

    def organizations(self) -> frozenset[str]:
        return frozenset({str(ORG)})

    def permits(self, _org: str, _repo: str) -> bool:
        return True

    def send(self, _org: str, _repo: str, ident: int | None, body: Mapping[str, Any]) -> tuple[str, int | None]:
        """GitHub shows the newest check run of the name, which never changes back once it ended."""
        sha = str(body["head_sha"])
        if self.fails:
            self.fails, self.failed = False, self.failed | {sha}
            return "held:unreachable", None
        assert ident is None or self.checks[ident] is False
        made = len(self.checks) + 1 if ident is None else ident
        assert ident is not None or sha not in self.shown or self.shown[sha].state != PENDING, "two of them wait"
        self.checks[made] = body["status"] == "completed"
        state = {end: name for name, end in cistatus.CONCLUSIONS.items()}.get(body.get("conclusion", ""), PENDING)
        entry = Entry(state, body["output"]["title"], body["details_url"])
        self.shown[sha] = entry
        self.posted.append((sha, entry))
        return "done", made

    # the job's database

    def execute(self, statement: str, params: Any = None) -> Answer:
        if statement == cistatus._POSTED:
            self._stored(params, KEPT)
            return Answer()
        if statement == cistatus._FAILED:
            self._stored(params, ("tries", "next_at"))
            return Answer()
        return Answer(self._read(statement, params))

    def _read(self, statement: str, params: Any) -> Iterable[Any]:
        if statement == cistatus._HEADS:
            return [self._head(number) for number in (7, 8) if self.pulls[number].closed_at is None]
        if statement in cistatus.BEHIND:
            return self._behind(statement, params)
        if statement == cistatus._RUNS:
            return [self._run(run) for run in self.runs if run.sha in params["heads"]]
        if statement == cistatus._TITLES:
            return [(ident, self._title(ident)) for ident in params["ids"]]
        if statement == cistatus._STRAYS:
            return self._strays(params)
        assert statement == ci.POSITION
        return [(False,)]

    def _stored(self, params: tuple[Any, ...], names: tuple[str, ...]) -> None:
        empty = {**dict.fromkeys(KEPT), "form": cistatus.CHECK_RUN}
        self.kept[params[1]] = {**(self.kept.get(params[1]) or empty), **dict(zip(names, params[5:], strict=False))}

    def _entry(self, sha: str) -> list[Any]:
        """The state, words, link and run of the kept entry, its failed writes and when it is tried again."""
        kept = self.kept.get(sha)
        if kept is None:
            return [None, None, None, None, 0, None]
        return [kept[name] for name in ("state", "description", "url", "run_id", "tries", "next_at")]

    def _form(self, sha: str) -> list[Any]:
        """How the kept entry shows, and the ID of its check run."""
        kept = self.kept.get(sha)
        return [None, None] if kept is None else [kept["form"], kept["ident"]]

    def _head(self, number: int) -> list[Any]:
        sha = self.pulls[number].head
        row = [ORG, REPO_ID, number, REPO, None, sha, "develop", BRANCHES[number], [], False, True, None, None, None]
        row += [False, 70, "invented-org"]
        newest = [start for start in self.starts if (start.number, start.head) == (number, sha)][-1:]
        row += [newest[0].at, newest[0].at, list(newest[0].outcomes)] if newest else [None, None, None]
        row += [*self._entry(sha), bool(newest), False, self._noted(sha), None, *self._form(sha)]
        return [*row, "no_defect", True, None, None, None, None, None, False]

    def _noted(self, sha: str) -> bool:
        """The kept row names a failure: here only a failed write leaves one."""
        return bool(self._entry(sha)[4])

    def _behind(self, statement: str, params: Mapping[str, Any]) -> list[list[Any]]:
        opened = {pull.head for pull in self.pulls.values() if pull.closed_at is None}
        found = []
        if statement == cistatus._LEFT:
            for sha, kept in self.kept.items():
                if kept["state"] == PENDING and kept["run_id"] is not None and kept["at"] > params["since"]:
                    found.append((kept["at"], 7, sha))
        else:
            for number, pull in self.pulls.items():
                last = self.kept.get(pull.head)
                if last is None or pull.closed_at is None or not params["at"] < pull.closed_at <= params["until"]:
                    continue
                state, tries, said = last["state"], last["tries"], last["description"] or ""
                if statement == cistatus._ENDED:
                    follows = state == PENDING or tries > 0
                else:
                    without = last["run_id"] is None or said.startswith(params["missing"])
                    follows = state == ERROR and tries == 0 and without
                if follows:
                    found.append((pull.closed_at, number, pull.head))
        rows = []
        for at, number, sha in sorted(found):
            if sha not in opened:
                *entry, tries, next_at = self._entry(sha)
                row = [ORG, REPO_ID, number, REPO, sha, ["ci.yml"], 70, "invented-org", *entry]
                rows.append([*row, tries, next_at, at, number, self._noted(sha), *self._form(sha)])
        return rows

    def _run(self, run: Made) -> tuple[Any, ...]:
        status = "in_progress" if run.conclusion is None else "completed"
        ended = (status, run.conclusion, run.at, cistatus.DISPATCHED, run.branch, run.id)
        return (70, run.sha, run.id, ".github/workflows/ci.yml", *ended, run.conclusion == "success")

    def _title(self, ident: int) -> bytes:
        run = self.runs[ident - 901]
        return f'"display_title": "{f"check for {run.of}" if self.titled else "PR CI"}", "event": "x"'.encode()

    def _strays(self, params: Mapping[str, Any]) -> Iterator[tuple[Any, ...]]:
        for ident, sha, branch, made in zip(
            *(params[name] for name in ("ids", "heads", "branches", "made")), strict=True
        ):
            for start in self.starts:
                near = made - params["moved"] <= start.at <= made + params["skew"]
                if near and start.head != sha and BRANCHES[start.number] == branch:
                    yield ident, start.key, start.at, list(start.outcomes)


class Answer(list[Any]):
    def fetchall(self) -> list[Any]:
        return self

    def fetchone(self) -> Any:
        return self[0]


@pytest.fixture(autouse=True)
def _stand_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """The job reads a world in place of the database."""

    @contextmanager
    def transaction(pool: Any) -> Iterator[Any]:
        yield pool

    monkeypatch.setattr(cistatus, "transaction", transaction)
    monkeypatch.setattr(cistatus, "_AFTER", {})
    monkeypatch.setattr(cistatus, "_DUE", {})
    monkeypatch.setattr(light, "LIGHT", {REPO: ("ci.yml",)})
    monkeypatch.setattr(cistatus.LOG, "error", lambda *_: None)
    monkeypatch.setattr(cistatus.LOG, "info", lambda *_: None)


def _pass(world: World) -> None:
    """One pass of the job. What it posts never claims an end the newest run of the commit did not have."""
    world.posted.clear()
    cistatus.run_pass(world, world.now, world, origin="https://hub.invented.example", known=CHAIN)
    for sha, entry in world.posted:
        if entry.state in (FAILURE, SUCCESS):
            assert entry.state == world.truth(sha), f"{entry} on {sha[0]}, but the run says {world.truth(sha)}"


def _open_heads_are_true(world: World) -> None:
    """The page of an open pull request never claims an end that is not that of the newest run; with a title in every
    run, it says that end whenever there is one."""
    for sha in {pull.head for pull in world.pulls.values() if pull.closed_at is None}:
        kept = world.kept.get(sha)
        if kept is None or kept["tries"]:
            continue  # its write failed and is tried again
        shown, truth = world.shown[sha].state, world.truth(sha)
        if shown in (FAILURE, SUCCESS) or (world.titled and truth is not None):
            assert shown == truth, f"the open {sha[0]} shows {shown}, its run {truth}"


def _end(world: World) -> None:
    """Both close, every start brings its run and every run ends; the job goes on. No last head waits for good then, a
    failed write is made up for, and with a title in every run an entry that waited says how the run ended."""
    waited = {sha for sha in (A, B) if sha not in world.shown or world.shown[sha].state == PENDING}
    for number in (7, 8):
        world.happens(f"close {number}")
    for number in (7, 8):
        world.now += TICK
        world._lands(number, "goes")
    world.now += cistatus.NO_RUN
    _pass(world)
    world.runs = [replace(run, conclusion=run.conclusion or "failure") for run in world.runs]
    for minutes in (1, 20):
        world.now += timedelta(minutes=minutes)
        _pass(world)
    for sha in {pull.head for pull in world.pulls.values()}:
        shown, truth = world.shown.get(sha), world.truth(sha)
        if sha in world.failed:  # with a run or without one
            assert shown is not None, f"nothing makes up for the failed write on {sha[0]}"
        if shown is None:
            continue
        assert shown.state != PENDING, f"{sha[0]} waits for good: {shown}"
        if world.titled and sha in waited and sha in world.kept and truth is not None:
            assert shown.state == truth, f"{sha[0]} ended {shown}, its run {truth}"


def _told(world: World) -> dict[str, tuple[str, str | None]]:
    """What the page of each open pull request shows beside the truth, unless its last write failed."""
    heads = {pull.head for pull in world.pulls.values() if pull.closed_at is None}
    return {sha: (world.shown[sha].state, world.truth(sha)) for sha in heads if not world.kept[sha]["tries"]}


def _played(titled: bool, length: int) -> dict[int, list[tuple[str, dict[str, tuple[str, str | None]]]]]:
    """Every sequence of up to `length` events, checked; and what each shows, by all the hub ever knew of it."""
    alike: dict[int, list[tuple[str, dict[str, tuple[str, str | None]]]]] = {}

    def play(before: World, known: int, order: str, left: int) -> None:
        for event in EVENTS if left else ():
            world, events = before.copy(), f"{order} > {event}"
            if not world.happens(event):
                continue
            try:
                _pass(world)
                _open_heads_are_true(world)
                _end(world.copy())
            except AssertionError as error:
                raise AssertionError(f"{events}: {error}") from error
            history = hash((known, world.facts()))
            alike.setdefault(history, []).append((events, _told(world)))
            play(world, history, events, left - 1)

    play(World(titled), 0, "opened", length)
    return alike


@pytest.mark.parametrize("titled", [True, False])
def test_no_order_of_events_makes_an_entry_claim_what_the_run_of_its_commit_did_not_say(titled: bool) -> None:
    alike = _played(titled, LENGTH)
    ends = {FAILURE, SUCCESS}
    told, open_ones, held = 0, 0, []
    for worlds in alike.values():
        for sha, (shown, _) in worlds[0][1].items():
            truths = {found[sha][1] for _, found in worlds}
            if len(truths) > 1:
                open_ones += 1  # the hub cannot tell these worlds apart
                assert shown not in ends
            elif truths <= ends:
                told += shown in truths
                held += [worlds[0][0]] if shown not in truths else []
    count = sum(map(len, alike.values()))
    print(f"titled={titled}: {count} orders, {len(alike)} histories for the hub; of the open heads {told} show their")
    print(
        f"  end, {open_ones} may have ended in more than one way, {len(held)} keep back an end:", *held[:6], sep="\n  "
    )
    assert count > 10_000
    assert held == []  # whatever the facts tell, the entry says
    assert (open_ones > 0) is not titled
