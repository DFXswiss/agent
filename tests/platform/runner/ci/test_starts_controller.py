"""The CI controller takes the hub's starts of checks (step 2b of `agent_runner.ci.controller`,
docs/platform/pull-request-records.md "The comments end"): a start the hub lists becomes an intent kept in the ledger;
once its head is followed, its names are judged with the definition the controller follows the head with and the
comment command's own rule (a named light check; a heavy one or none is refused, ADR-4552); only an end the hub
confirmed `taken` becomes the same pending command as a person's comment `/agent-ci run` and starts its checks once. An
unknown outcome keeps the intent and asks the same end again, also after a restart; of two controllers only the one
whose end the hub confirmed runs it; an intent whose end was never asked and that the hub no longer lists is dropped; an
older runner without the operation switches the reading off.

`Hub` stands for the hub's side as `agent_hub.cistart.store` keeps it - one conditional end of an open start, the same
end again by the same device answered with the same state, every other end refused - behind the runner's operations
`starts` and `start_end` (`StartsLink`)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci import controller as controller_module
from agent_runner.ci.attribution import RELEASE_BASIS
from agent_runner.ci.controller import (
    AGAIN,
    ALL_LIGHT,
    FORMER_HEAVY,
    HELD,
    LEDGER,
    LEFT_KEEP_S,
    NOBODY,
    PULL_LEFT,
    Controller,
    Exemption,
    StartIntent,
    command_of,
    exemption_of,
    start_intent_of,
)
from agent_runner.ci.definition import version_of
from agent_runner.ci.github import Commands, Order, Pull
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.repos import Repository

from .kit import REPO, SHA, WG
from .test_controller import (
    DEFINITION,
    HEAVY_DEFINITION,
    NEW,
    TICK_ORDER,
    FakeLink,
    _controller,
    _statuses,
    _tick,
)

START = "01930000-0000-7000-8000-000000000001"
OTHER = "01930000-0000-7000-8000-000000000002"
THIRD = "01930000-0000-7000-8000-000000000003"
FOURTH = "01930000-0000-7000-8000-000000000004"
FIFTH = "01930000-0000-7000-8000-000000000005"
OWN = "own"
"""The mark of a start the hub ordered itself in this file's `Hub` (`own_start`)."""
DRAFT = Pull(7, SHA, "develop", draft=True)
"""A draft without the label `ci`: only an order starts its light checks."""


@dataclass
class Hub:
    """The hub's starts (`agent_hub.cistart.store`): the listed ones and the end of each."""

    starts: dict[str, dict[str, Any]] = field(default_factory=dict)
    ended: dict[str, tuple[str, str | None, str]] = field(default_factory=dict)
    """Start ID -> `(state, reason, device)` of its one end."""
    hidden: set[str] = field(default_factory=set)
    """Open starts the hub no longer lists (its head was pushed over, its pull request closed, or it expired)."""

    unserved: list[tuple[str, str]] = field(default_factory=list)
    """`(start ID, device)` of each report of a controller that does not serve the repository."""
    waiting: list[tuple[str, str]] = field(default_factory=list)
    """`(start ID, reason)` of each report of what a start waits for (`agent_hub.cistart.store.WAITS`)."""

    def listed(self) -> list[dict[str, Any]]:
        gone = set(self.ended) | self.hidden
        return [dict(item) for ident, item in self.starts.items() if ident not in gone]

    def end(self, device: str, ident: str, outcome: str, reason: str | None) -> str:
        state = "taken" if outcome == "taken" else "refused"
        if ident not in self.starts:
            raise LinkRefused("not_found")
        if ident in self.ended:
            if self.ended[ident] == (state, reason, device):
                return state  # the same end again by the same device (a lost answer)
            raise LinkRefused("ended")
        if ident in self.hidden and reason != "pull_request_left":  # which ends a hidden one too (`END_LEFT`)
            raise LinkRefused("ended")  # `409 conflict` with the derived reason, as the runner relays it
        if reason == "repository_not_served":
            self.unserved.append((ident, device))
            return "open"  # it ends nothing (`agent_hub.cistart.store.UNSERVED`)
        if reason == "head_not_synced":
            self.waiting.append((ident, reason))
            return "open"
        self.ended[ident] = (state, reason, device)
        return state


class Crash(BaseException):
    """The controller's process dies here: nothing of it runs on, and its ledger stays as it was last written."""


class StartsLink(FakeLink):
    """The runner's CI area of one device with the hub's starts (`starts`, `start_end`)."""

    def __init__(self, hub: Hub, device: str = "device-a") -> None:
        super().__init__()
        self.hub = hub
        self.device = device
        self.unknown = False
        self.lose = 0
        """How many of the next ends the hub takes but whose answer never comes back (`LinkDown`)."""
        self.silent = 0
        """How many of the next answers do not say whose start it is (an older hub or runner)."""
        self.mixed: tuple[str, ...] | None = None
        """The names a hub from before the list `automatic` gives its own starts, which it lists among the members'."""
        self.by_session: set[str] = set()
        """The reruns a session asked for, which the hub lists apart (`session_reruns`)."""
        self.past: set[str] = set()
        """The starts an admin gave past the review rule, which the hub lists apart (`past_review`)."""
        self.beyond: set[str] = set()
        """The other starts the hub refused before ADR-4463, reruns as well, which it lists apart (`poll_only`)."""
        self.keys: dict[str, str] = {}
        """Key -> check ID: a `check` of a known key joins that check, also an ended one (`agent_runner.ci.area`)."""
        self.lose_check = False
        """The runner takes each `check`, but its answer never comes back (`LinkDown`), nor that of `joined`."""
        self.crash: str | None = None
        """The controller dies at its next `check`: `sent` before the runner has it, `taken` after."""
        self.schedule: dict[str, Any] | None = None
        """The hub's retry schedule as the runner hands it on (`retry`)."""

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op not in ("starts", "start_end"):
            return await self._other(op, body)
        self.calls.append((op, body))
        failing = self.fail.get(op)
        if failing:
            raise failing.pop(0)
        if self.unknown:
            raise LinkRefused("unknown_op")
        if op == "starts":
            listed = self.hub.listed()
            if self.mixed is not None:
                return {"starts": [{**item, "checks": list(self.mixed)} for item in listed], "automatic": None}
            automatic = [{name: item[name] for name in item if name != "checks"} for item in listed if OWN in item]
            past = [item for item in listed if item["id"] in self.past]
            polled = [
                {
                    **item,
                    **{name: item.get(name, False) for name in ("rerun", "by_admin")},
                    "outside": item.get("outside"),
                }
                for item in listed
                if item["id"] in self.beyond
            ]
            listed = [item for item in listed if item["id"] not in self.past | self.beyond]
            reruns = [item for item in listed if "wg_id" in item]
            starts = [item for item in listed if "checks" in item and item not in reruns]
            by_session = [item for item in reruns if item["id"] in self.by_session]
            reruns = [item for item in reruns if item not in by_session]
            apart = {"session_reruns": by_session, "past_review": past, "poll_only": polled}
            return {"starts": starts, "automatic": automatic, "reruns": reruns, **apart}
        state = self.hub.end(self.device, body["start_id"], body["outcome"], body["reason"])
        if self.lose:
            self.lose -= 1
            raise LinkDown("ConnectionResetError")
        if self.silent:
            self.silent -= 1
            return {"state": state, "automatic": None}
        return {"state": state, "automatic": OWN in self.hub.starts[body["start_id"]]}

    async def _other(self, op: str, body: dict[str, Any]) -> dict[str, Any]:
        """Every operation but those of the starts: a `check` of a known key joins that check, and `joined` asks for it
        alone."""
        if op == "joined":
            self.calls.append((op, body))
            if self.fail.get(op):
                raise self.fail[op].pop(0)
            if self.lose_check:
                raise LinkDown("ConnectionResetError")
            return {"check_id": self.keys.get(body["key"])}
        if op == "check" and self.crash == "sent":
            raise Crash
        if op == "check" and body["key"] in self.keys and not self.fail.get(op):
            self.calls.append((op, body))
            answer: dict[str, Any] = {"check_id": self.keys[body["key"]], "cpus": self.cores(body["check"])}
        else:
            answer = await super().call(op, **body)
        if op == "check":
            self.keys[body["key"]] = answer["check_id"]
            if self.crash == "taken":
                raise Crash
            if self.lose_check:
                raise LinkDown("ConnectionResetError")
        return {"retry": self.schedule} if op == "retry" and self.schedule is not None else answer


def start(
    ident: str = START, number: int = 7, sha: str = SHA, checks: tuple[str, ...] = ("lint", "unit")
) -> dict[str, Any]:
    return {
        "id": ident,
        "repo": REPO.lower(),
        "number": number,
        "head_sha": sha,
        "checks": list(checks),
        "created_at": "2026-12-23T18:00:00.000Z",
    }


def own_start(ident: str = START, *, named: bool = True) -> dict[str, Any]:
    """A start the hub ordered itself (ADR-3419), as the runner relays it: in `automatic` without names and in `starts`
    with the names the hub knows; `named` false: in `automatic` alone, as a hub before 2026-12-28 answers."""
    made = {**start(ident, checks=("lint", "unit")), OWN: True}
    return made if named else {name: value for name, value in made.items() if name != "checks"}


MIXED = DEFINITION.replace(b'"lint", "kind": "light"', b'"lint", "kind": "heavy"')
"""`unit` light and `lint` heavy."""


def outside_start(
    ident: str = START, *, checks: tuple[str, ...] = ("lint",), wg: str = WG, **marks: bool
) -> dict[str, Any]:
    """A start of a pull request outside the core repositories, as the runner relays it (ADR-4463): with its
    workgroup; `rerun` a rerun there, `by_admin` one an admin gave without a grant. `outside` says whether the hub calls
    it one outside; without it the hub is one from before that word."""
    return {**start(ident, checks=checks), "wg_id": wg, **marks}


def _setup(
    tmp_path: Path, hub: Hub | None = None, device: str = "device-a", definition: bytes | None = None
) -> tuple[Controller, StartsLink, Any, list[float], list[str]]:
    """Without `definition`: the two light checks of `DRAFT`, which only an order starts."""
    control, _link, github, clock, logs = _controller(tmp_path)
    link = StartsLink(hub or Hub(), device)
    control.link = link
    if definition is None:
        github.open = [DRAFT]
    github.files["develop"] = DEFINITION if definition is None else definition
    return control, link, github, clock, logs


def _follow(control: Controller, link: StartsLink, clock: list[float]) -> None:
    """Make the poll follow `DRAFT` with nothing started: a start of a check the base does not name is refused, and the
    head stays followed. A start of ADR-4463 never does that itself (`Controller._start_lacks`)."""
    link.hub.starts[FIFTH] = start(FIFTH, checks=("gone",))
    _ticks(control, clock, 2)
    assert link.hub.ended.pop(FIFTH)[:2] == ("refused", "unknown_check")
    del link.hub.starts[FIFTH]
    assert KEY in control.heads
    link.calls.clear()


def _followed(tmp_path: Path, *, reviewed: bool = True) -> tuple[Controller, StartsLink, Any, list[float], list[str]]:
    """`_setup` whose draft the poll follows already (`_follow`); `reviewed`: it has its Review 1."""
    control, link, github, clock, logs = _setup(tmp_path)
    link.first[SHA] = reviewed
    _follow(control, link, clock)
    return control, link, github, clock, logs


def _started(link: FakeLink) -> list[tuple[int, str, str]]:
    return [(body["head"]["number"], body["head"]["sha"], body["check"]["name"]) for body in link.ops("check")]


def _ticks(control: Controller, clock: list[float], count: int) -> None:
    for _ in range(count):
        _tick(control)
        clock[0] += 10.0


def _both_run(link: FakeLink) -> None:
    """The start of both checks runs each once."""
    assert _started(link) == [(7, SHA, "unit"), (7, SHA, "lint")]


def _ledger(tmp_path: Path) -> dict[str, Any]:
    return dict(json.loads((tmp_path / "spool" / LEDGER).read_text(encoding="utf-8")))


TAKEN = {"start_id": START, "outcome": "taken", "reason": None}
UNKNOWN = {"start_id": START, "outcome": "refused", "reason": "unknown_check"}


def test_a_start_becomes_an_intent_first_and_is_taken_once_its_head_is_followed(tmp_path: Path) -> None:
    control, link, _github, clock, logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    _tick(control)
    # the head was not followed when the start was read: an intent, kept in the ledger, and no end asked yet
    assert link.ops("start_end") == []
    assert control.start_intents == {START: StartIntent(REPO.lower(), 7, SHA, ("lint", "unit"), member=True)}
    kept = {"id": START, "repo": REPO.lower(), "number": 7, "sha": SHA, "names": ["lint", "unit"], "member": True}
    assert _ledger(tmp_path)["starts"] == [kept]
    clock[0] += 10.0
    _tick(control)
    assert link.ops("start_end") == [TAKEN]
    _both_run(link)
    assert "ci.start number=7 checks=2" in logs
    assert control.start_intents == {}
    assert "starts" not in _ledger(tmp_path)
    _ticks(control, clock, 3)
    assert len(link.ops("check")) == 2  # taken once, started once
    assert len(link.ops("start_end")) == 1


def test_a_named_light_check_starts_as_with_the_comment_also_on_a_draft_without_the_label(tmp_path: Path) -> None:
    """ADR-889 section 2 point 5: a named check may be light, and a draft without `ci` runs it; the unnamed light
    check does not start."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [TAKEN]
    assert _started(link) == [(7, SHA, "lint")]


@pytest.mark.parametrize("names", [("lint",), ("unit", "lint")], ids=["alone", "beside a light one"])
@pytest.mark.parametrize("how", ["ordinary", "outside", "by an admin", "past review", "rerun", "outside rerun"])
def test_a_start_or_rerun_naming_a_heavy_check_is_refused_and_starts_nothing(
    tmp_path: Path, how: str, names: tuple[str, ...]
) -> None:
    """ADR-4552: no order starts a heavy check, whoever gives it. The head waits for its Review 1, so nothing else
    starts there either, and an admin's start leaves no release behind."""
    control, link, github, clock, logs = _unreviewed(tmp_path, MIXED)
    link.hub.starts[START] = {
        "ordinary": lambda: start(checks=names),
        "outside": lambda: outside_start(checks=names),
        "by an admin": lambda: outside_start(checks=names, by_admin=True),
        "past review": lambda: past_start(START, checks=names),
        "rerun": lambda: rerun(START, checks=names),
        "outside rerun": lambda: outside_start(checks=names, rerun=True),
    }[how]()
    if how == "past review":
        link.past = {START}
    elif how not in ("ordinary", "rerun"):
        link.beyond = {START}
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [UNKNOWN]
    assert "ci.start_ended number=7 reason=unknown_check" in logs
    assert (control.start_intents, control.pending, control.past_review) == ({}, {}, {})
    assert _started(link) == []
    assert _statuses(github, "agent/lint") == []


@pytest.mark.parametrize("how", ["ordinary", "outside", "past review"])
def test_a_start_without_names_is_refused(tmp_path: Path, how: str) -> None:
    """It once meant every heavy check (ADR-4552). An older hub may still list one: it ends at once, so nobody waits for
    it, and the light checks of the draft do not start on it."""
    control, link, _github, clock, logs = _setup(tmp_path)
    made: Any = {"ordinary": start, "outside": outside_start, "past review": past_start}[how]
    link.hub.starts[START] = made(START, checks=())
    {"outside": link.beyond, "past review": link.past}.get(how, set()).add(START)
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [UNKNOWN]
    assert "ci.start_ended number=7 reason=unknown_check" in logs
    assert (control.start_intents, control.pending, _started(link)) == ({}, {}, [])


@pytest.mark.parametrize("recorded", [False, True], ids=["never recorded", "answer lost"])
def test_a_start_without_names_an_older_controller_took_starts_nothing(tmp_path: Path, recorded: bool) -> None:
    """The older controller asked `taken` for "every heavy check" and stopped before the answer: the restarted one asks
    for the refusal, which a hub that recorded `taken` already answers with `ended`; either way nothing starts."""
    control, link, _github, clock, logs = _setup(tmp_path)
    _saved_with_names(tmp_path, names=[], member=True)
    link.hub.starts[START] = start(checks=())
    if recorded:
        link.hub.ended[START] = ("taken", None, "device-a")
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [UNKNOWN]
    ended = "ci.start_refused number=7 outcome=refused code=ended"
    assert (ended if recorded else "ci.start_ended number=7 reason=unknown_check") in logs
    assert (control.start_intents, control.pending, _started(link)) == ({}, {}, [])


def test_a_name_the_definition_does_not_hold_is_refused_unknown_check(tmp_path: Path) -> None:
    control, link, _github, clock, logs = _setup(tmp_path)
    link.hub.starts[START] = start(checks=("lint", "nonexistent"))
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [UNKNOWN]
    assert _started(link) == []
    assert (REPO.lower(), 7) not in control.pending
    assert "ci.start_ended number=7 reason=unknown_check" in logs
    assert control.start_intents == {}


def test_a_start_runs_under_a_changed_definition_while_a_failure_waits(tmp_path: Path) -> None:
    """Reviews of #4148: GitHub refuses the `failure` of the old definition's check. That holds no start up: one that
    names a check only the new definition has is taken and runs."""
    control, link, github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start(checks=("unit",))
    _ticks(control, clock, 3)
    assert _started(link) == [(7, SHA, "unit")]
    link.finish("ck-000000000001", "failed")
    github.fail["status"] = ["server_error"] * 100
    _tick(control, poll=False)
    github.files["develop"] = DEFINITION.replace(b'"lint"', b'"lint-new"')
    _ticks(control, clock, 1)
    link.hub.starts[OTHER] = start(OTHER, checks=("lint-new",))
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [TAKEN, {**TAKEN, "start_id": OTHER}]
    assert _started(link) == [(7, SHA, "unit"), (7, SHA, "lint-new")]
    assert [item.state for item in control.leftovers if item.context == "agent/unit"] == ["failure"]


@pytest.mark.parametrize("named", [True, False], ids=["in both lists", "in automatic alone"])
@pytest.mark.parametrize(
    ("definition", "started"), [(MIXED, ["unit"]), (DEFINITION, ["unit", "lint"])], ids=["mixed", "light"]
)
def test_the_hub_s_own_start_runs_the_light_checks_of_the_base_and_no_heavy_one(
    tmp_path: Path, definition: bytes, started: list[str], named: bool
) -> None:
    """ADR-3419: the base's definition alone says which checks an automatic order starts, also when the order stands in
    `starts` with a name that became heavy, and it is taken once; the draft without the label `ci` shows that nothing
    else starts them."""
    control, link, github, clock, logs = _setup(tmp_path, definition=definition)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    link.hub.starts[START] = own_start(named=named)
    _ticks(control, clock, 3)
    for number in range(1, len(started) + 1):
        link.finish(f"ck-{number:012d}")
        _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN]
    assert "ci.start number=7 checks=light" in logs
    assert _started(link) == [(7, SHA, name) for name in started]


def test_the_hub_s_own_start_is_refused_where_the_base_has_no_light_check(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path, definition=HEAVY_DEFINITION)
    link.hub.starts[START] = own_start()
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [UNKNOWN]
    assert _started(link) == []


def test_a_check_made_heavy_after_the_start_was_taken_does_not_start(tmp_path: Path) -> None:
    """The answer of the hub was lost and the controller restarts under a base that made both checks heavy: the ledger
    keeps "the light checks" and no names, so the confirmed start runs none of them."""
    hub = Hub()
    hub.starts[START] = own_start()
    first, link, github, clock, _logs = _setup(tmp_path, hub, definition=DEFINITION)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    link.lose = 1
    _ticks(first, clock, 2)
    assert hub.ended == {START: ("taken", None, "device-a")}
    assert _ledger(tmp_path)["starts"][0]["names"] == [ALL_LIGHT]
    again, relink, github, clock, logs = _setup(tmp_path, hub, definition=HEAVY_DEFINITION)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _ticks(again, clock, 4)
    assert "ci.start number=7 checks=light" in logs
    assert (_started(link), _started(relink)) == ([], [])


@pytest.mark.parametrize("failed", [0, 3], ids=["read", "first reads failed"])
def test_an_order_an_older_controller_saved_with_names_starts_the_light_checks_alone(
    tmp_path: Path, failed: int
) -> None:
    """The ledger of a controller from before the list `automatic` holds the hub's own order with check names and no end
    asked; the base made `lint` heavy meanwhile. Red on the old state: the saved names stayed, so `lint` started - and,
    until the reads after the restart had to succeed first, still when those failed."""
    control, link, github, clock, logs = _setup(tmp_path, definition=MIXED)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    saved = {"id": START, "repo": REPO.lower(), "number": 7, "sha": SHA, "names": ["lint", "unit"]}
    (tmp_path / "spool").mkdir(parents=True, exist_ok=True)
    ledger = {"heads": [], "cancels": {}, "starts": [saved]}
    (tmp_path / "spool" / LEDGER).write_text(json.dumps(ledger), encoding="utf-8")
    link.hub.starts[START] = own_start()
    link.fail["starts"] = [LinkDown("x") for _read in range(failed)]
    _ticks(control, clock, failed)
    assert (link.ops("start_end"), _started(link)) == ([], [])
    _ticks(control, clock, 3)
    link.finish("ck-000000000001")
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN]
    assert "ci.start number=7 checks=light" in logs
    assert _started(link) == [(7, SHA, "unit")]


def _saved_with_names(tmp_path: Path, **more: Any) -> None:
    """The ledger of an earlier controller: a start with the names `lint` and `unit` whose `taken` was asked."""
    saved = {"id": START, "repo": REPO.lower(), "number": 7, "sha": SHA, "names": ["lint", "unit"], "end": "taken"}
    (tmp_path / "spool").mkdir(parents=True, exist_ok=True)
    ledger = {"heads": [], "cancels": {}, "starts": [{**saved, **more}]}
    (tmp_path / "spool" / LEDGER).write_text(json.dumps(ledger), encoding="utf-8")


@pytest.mark.parametrize("silent", [0, 2], ids=["said", "said later"])
@pytest.mark.parametrize(
    ("asked", "named"), [(own_start(), "light"), (start(checks=("lint", "unit")), "2")], ids=["own", "member"]
)
def test_the_answer_to_an_end_says_whose_start_an_older_controller_saved(
    tmp_path: Path, silent: int, asked: dict[str, Any], named: str
) -> None:
    """The controller from before the list `automatic` asked `taken`, the hub recorded it and the answer was lost; the
    base made `lint` heavy meanwhile. The hub no longer lists the start, so only its answer to the repeat says whether
    it ordered the start itself. As long as the answer does not say it, nothing starts and the end is asked again.
    `lint` starts for neither (ADR-4552). Red on the old state: the hub's own start ran `lint`."""
    control, link, github, clock, logs = _setup(tmp_path, definition=MIXED)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _saved_with_names(tmp_path)
    link.hub.starts[START] = asked
    link.hub.ended[START] = ("taken", None, "device-a")
    link.silent = silent
    _ticks(control, clock, silent)
    assert (len(link.ops("start_end")), _started(link)) == (silent, [])
    for number in range(1, 4):
        _ticks(control, clock, 2)
        link.finish(f"ck-{number:012d}")
    assert link.ops("start_end") == [TAKEN] * (silent + 1)
    assert f"ci.start number=7 checks={named}" in logs
    assert _started(link) == [(7, SHA, "unit")]
    assert control.start_intents == {}


def test_the_hub_s_own_start_in_both_lists_is_never_a_member_s(tmp_path: Path) -> None:
    """The controller from before the list `automatic` asked `taken` and the hub never recorded it, so the hub still
    lists the start in both lists, and a runner from before the answer's `automatic` does not say whose it is; the base
    made `lint` heavy meanwhile. Red on the old state: the entry in `starts` made it a member's, so `lint` started."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=MIXED)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _saved_with_names(tmp_path)
    link.hub.starts[START] = own_start()
    link.silent = 2
    _ticks(control, clock, 2)
    assert (link.ops("start_end"), _started(link)) == ([TAKEN] * 2, [])
    _ticks(control, clock, 2)
    link.finish("ck-000000000001")
    _ticks(control, clock, 2)
    assert _started(link) == [(7, SHA, "unit")]


def test_a_start_of_unknown_origin_whose_head_was_pushed_over_is_dropped(tmp_path: Path) -> None:
    control, link, github, clock, logs = _setup(tmp_path, definition=MIXED)
    github.open = [Pull(7, NEW, "develop", draft=True)]
    _saved_with_names(tmp_path)
    link.hub.starts[START] = own_start()
    link.hub.ended[START] = ("taken", None, "device-a")
    link.silent = 1
    _ticks(control, clock, 2)
    assert "ci.start_dropped number=7 reason=not_the_head" in logs
    assert (control.start_intents, _started(link)) == ({}, [])


def test_a_member_s_start_the_hub_listed_needs_no_word_of_the_answer(tmp_path: Path) -> None:
    """The list said that a member asked for it, and the ledger keeps that, so an older hub's answer holds nothing."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start(checks=("lint",))
    link.silent = 9
    _tick(control)
    assert _ledger(tmp_path)["starts"][0]["member"] is True
    clock[0] += 10.0
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN]
    assert _started(link) == [(7, SHA, "lint")]


@pytest.mark.parametrize(
    ("asked", "named"), [(own_start(), "light"), (start(checks=("lint", "unit")), "2")], ids=["own", "member"]
)
def test_a_list_that_does_not_tell_the_hub_s_own_starts_apart_makes_nobody_a_member(
    tmp_path: Path, asked: dict[str, Any], named: str
) -> None:
    """A hub from before the list `automatic` lists its own order with names among the members', and its answers do not
    say whose it is. Nothing starts until it does: then the start counts as what it is. Red on the old state: the
    missing list made the hub's own order a member's."""
    control, link, _github, clock, logs = _setup(tmp_path)
    link.hub.starts[START] = asked
    link.mixed, link.silent = ("lint", "unit"), 2
    _tick(control)
    assert "member" not in _ledger(tmp_path)["starts"][0]
    clock[0] += 10.0
    _ticks(control, clock, 2)
    assert (link.ops("start_end"), _started(link)) == ([TAKEN] * 2, [])
    for number in range(1, 4):
        _ticks(control, clock, 2)
        link.finish(f"ck-{number:012d}")
    assert f"ci.start number=7 checks={named}" in logs
    _both_run(link)


@pytest.mark.parametrize(
    ("own", "end", "started"), [(True, TAKEN, ["unit"]), (False, UNKNOWN, [])], ids=["the hub's own", "a member's"]
)
def test_a_renamed_check_refuses_nothing_until_it_is_known_whose_start_it_is(
    tmp_path: Path, own: bool, end: dict[str, Any], started: list[str]
) -> None:
    """A hub from before the list `automatic` lists a start with the names `old-lint` and `unit`; the base renamed the
    first since. While nothing says whose start it is, no end is asked, because a refusal would be final. After the
    hub's update its own start runs the light check alone, and a member's is refused. Red on the old state: both were
    refused at once, so the hub's own light checks did not start."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=MIXED)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    names = ("old-lint", "unit")
    link.hub.starts[START] = own_start() if own else start(checks=names)
    link.mixed = names
    _ticks(control, clock, 3)
    assert (link.ops("start_end"), set(control.start_intents), _started(link)) == ([], {START}, [])
    link.mixed = None
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [end]
    assert [name for _number, _sha, name in _started(link)] == started
    assert control.start_intents == {}


@pytest.mark.parametrize("wait", ["listed", "first read failed", "list tells nothing apart"])
def test_a_refusal_an_older_controller_judged_by_a_renamed_check_is_judged_again(tmp_path: Path, wait: str) -> None:
    """The older controller judged the hub's own start by the names it saved, and its refusal never reached the hub,
    which still lists the start. The saved refusal is not sent while nothing says whose start it is: neither while the
    read after the restart fails nor while an older hub's list tells nothing apart. Red on the old state: it was sent
    at once in every case, and no light check started."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=MIXED)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    names = ("old-lint", "unit")
    _saved_with_names(tmp_path, names=list(names), end="unknown_check")
    link.hub.starts[START] = own_start()
    link.fail["starts"] = [LinkDown("x")] if wait == "first read failed" else []
    link.mixed = names if wait == "list tells nothing apart" else None
    if wait != "listed":
        _ticks(control, clock, 1)
        assert (link.ops("start_end"), set(control.start_intents)) == ([], {START})
    link.mixed = None
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [TAKEN]
    assert _started(link) == [(7, SHA, "unit")]


def test_a_refusal_the_hub_recorded_is_not_asked_again(tmp_path: Path) -> None:
    """The hub recorded the refusal and its answer was lost: it no longer lists the start, which is dropped."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=MIXED)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _saved_with_names(tmp_path, names=["old-lint", "unit"], end="unknown_check")
    link.hub.starts[START] = own_start()
    link.hub.ended[START] = ("refused", "unknown_check", "device-a")
    _ticks(control, clock, 2)
    assert (control.start_intents, link.ops("start_end"), _started(link)) == ({}, [], [])


def test_a_renamed_check_of_a_start_the_hub_lists_no_more_is_dropped(tmp_path: Path) -> None:
    """The wait for the word whose start it is ends with the hub's expiry."""
    control, link, _github, clock, _logs = _setup(tmp_path, definition=MIXED)
    link.hub.starts[START] = own_start()
    link.mixed = ("old-lint",)
    _ticks(control, clock, 2)
    assert set(control.start_intents) == {START}
    link.hub.hidden = {START}
    _ticks(control, clock, 1)
    assert (control.start_intents, link.ops("start_end")) == ({}, [])


def test_an_unknown_outcome_keeps_the_intent_and_asks_the_same_end_again(tmp_path: Path) -> None:
    """The hub took the end but its answer was lost: nothing starts until the repeat, which the hub answers with the
    same state, and then the checks start once."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    link.lose = 1
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN]
    assert _started(link) == []
    assert (REPO.lower(), 7) not in control.pending
    assert control.start_intents[START].end == "taken"
    assert _ledger(tmp_path)["starts"][0]["end"] == "taken"
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN, TAKEN]
    _both_run(link)
    assert control.start_intents == {}


def test_a_confirmed_start_of_a_head_pushed_over_in_the_same_poll_is_dropped(tmp_path: Path) -> None:
    """The hub took the end but its answer was lost; in the next poll the pull request has a newer head and a person's
    comment command names it. The hub's confirmation of the repeat comes while the controller still follows the old
    head: the start is dropped (the poll's list names another head, the hub reads it `not_the_head`), and the newer
    head's comment command is kept and applied."""
    control, link, github, clock, logs = _setup(tmp_path)
    orders: list[Order] = []

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    link.hub.starts[START] = start()
    link.lose = 1
    _ticks(control, clock, 2)
    assert link.hub.ended == {START: ("taken", None, "device-a")}
    assert control.start_intents[START].end == "taken"
    github.open = [replace(DRAFT, head_sha=NEW)]
    orders.append(Order(1, 7, NEW, ("unit",), 2_000_100.0))
    _ticks(control, clock, 3)
    assert link.ops("start_end") == [TAKEN, TAKEN]
    assert "ci.start_dropped number=7 reason=not_the_head" in logs
    assert control.start_intents == {}
    assert _started(link) == [(7, NEW, "unit")]


def test_a_confirmed_start_of_a_closed_pull_request_is_dropped(tmp_path: Path) -> None:
    control, link, github, clock, logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    link.lose = 1
    _ticks(control, clock, 2)
    github.open = []
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN, TAKEN]
    assert "ci.start_dropped number=7 reason=not_open" in logs
    assert (_started(link), control.start_intents) == ([], {})


def test_after_a_restart_a_confirmed_start_runs_before_its_head_is_followed_also_on_a_draft(tmp_path: Path) -> None:
    """The restarted controller follows no head yet when it settles the intent of its ledger (`_starts` runs before
    `_pull`): the poll's list names the pull request at the start's head, so the hub's confirmation of the repeat
    becomes the pending command, and the head - an unlabelled draft - is followed for it, as for a comment's command."""
    hub = Hub()
    hub.starts[START] = start()
    first, link, _github, clock, _logs = _setup(tmp_path, hub)
    link.lose = 1
    _ticks(first, clock, 2)
    assert _started(link) == []
    again, relink, github, clock, logs = _setup(tmp_path, hub)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _ticks(again, clock, 3)
    assert relink.ops("start_end") == [TAKEN]
    assert "ci.start number=7 checks=2" in logs
    _both_run(relink)
    assert again.start_intents == {}


@pytest.mark.parametrize("failure", [LinkRefused("hub_unavailable"), LinkRefused("internal"), LinkDown("x")])
def test_a_failed_end_keeps_the_intent(tmp_path: Path, failure: Exception) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    link.fail["start_end"] = [failure]
    _ticks(control, clock, 2)
    assert _started(link) == []
    assert START in control.start_intents
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN, TAKEN]
    _both_run(link)


@pytest.mark.parametrize("code", ["ended", "not_found", "request_invalid"])
def test_a_refusal_drops_the_intent_and_starts_nothing(tmp_path: Path, code: str) -> None:
    """Another controller took it, it expired, its head was pushed over or its pull request closed (`ended`), the
    device lost the workgroup (`not_found`), or the runner refused the request before the hub (`request_invalid`)."""
    control, link, _github, clock, logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    link.fail["start_end"] = [LinkRefused(code)]
    _ticks(control, clock, 2)
    link.hub.hidden = {START}  # the hub lists it no more (its end was refused for one of these reasons)
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN]
    assert _started(link) == []
    assert control.start_intents == {}
    assert f"ci.start_refused number=7 outcome=taken code={code}" in logs


def test_a_restart_asks_the_end_again_and_never_takes_the_start_twice(tmp_path: Path) -> None:
    """The controller stopped after the hub took its end but before the answer came: the restarted controller finds
    the intent in the ledger, asks the same end again although the hub no longer lists the start, and the hub's answer
    to its own repeat lets the checks start once."""
    hub = Hub()
    hub.starts[START] = start()
    first, link, _github, clock, _logs = _setup(tmp_path, hub)
    link.lose = 1
    _ticks(first, clock, 2)
    assert hub.ended == {START: ("taken", None, "device-a")}
    assert _started(link) == []
    again, relink, _github, clock, logs = _setup(tmp_path, hub)
    _ticks(again, clock, 2)
    assert relink.ops("start_end") == [TAKEN]
    _both_run(relink)
    assert "ci.start number=7 checks=2" in logs
    _ticks(again, clock, 2)
    assert len(relink.ops("check")) == 2
    assert again.start_intents == {}


def test_a_restart_before_the_end_was_asked_takes_the_start_once(tmp_path: Path) -> None:
    hub = Hub()
    hub.starts[START] = start()
    first, link, _github, clock, _logs = _setup(tmp_path, hub)
    _tick(first)
    assert link.ops("start_end") == []
    again, relink, _github, clock, _logs = _setup(tmp_path, hub)
    assert again.start_intents == {}  # loaded at the first poll
    _ticks(again, clock, 3)
    assert relink.ops("start_end") == [TAKEN]
    _both_run(relink)


def test_of_two_controllers_only_the_one_the_hub_confirmed_runs_the_start(tmp_path: Path) -> None:
    """Both read the start; the second asks its end first but its answer is unknown, the first's end is confirmed,
    and the second's repeat is refused: only the first runs the checks. A third that read it too but never asked drops
    it once the hub no longer lists it."""
    hub = Hub()
    hub.starts[START] = start()
    one, one_link, _github, one_clock, _logs = _setup(tmp_path / "one", hub, "device-a")
    two, two_link, _github, two_clock, two_logs = _setup(tmp_path / "two", hub, "device-b")
    three, three_link, _github, three_clock, _logs = _setup(tmp_path / "three", hub, "device-c")
    for control, clock in ((one, one_clock), (two, two_clock), (three, three_clock)):
        _ticks(control, clock, 1)  # each reads the start as an intent and follows its head
    assert all(START in control.start_intents for control in (one, two, three))
    two_link.fail["start_end"] = [LinkRefused("hub_unavailable")]
    _ticks(two, two_clock, 1)
    assert two.start_intents[START].end == "taken"
    _ticks(one, one_clock, 2)
    _ticks(two, two_clock, 2)
    _ticks(three, three_clock, 2)
    assert hub.ended == {START: ("taken", None, "device-a")}
    _both_run(one_link)
    assert (_started(two_link), _started(three_link)) == ([], [])
    assert two_link.ops("start_end") == [TAKEN, TAKEN]
    assert three_link.ops("start_end") == []
    assert (two.start_intents, three.start_intents) == ({}, {})
    assert "ci.start_refused number=7 outcome=taken code=ended" in two_logs


def test_an_intent_the_hub_no_longer_lists_is_dropped_before_its_end_is_asked(tmp_path: Path) -> None:
    """The hub decides the head and the open pull request: a start of a head the controller does not follow waits, and
    once the hub no longer lists it (pushed over, closed, expired or ended elsewhere) it is dropped without an end."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start(sha=NEW)
    link.hub.starts[OTHER] = start(OTHER, number=99)
    _ticks(control, clock, 2)
    assert set(control.start_intents) == {START, OTHER}
    assert link.ops("start_end") == []
    link.hub.hidden = {START, OTHER}
    _ticks(control, clock, 1)
    assert control.start_intents == {}
    assert link.ops("start_end") == []
    assert _started(link) == []


def test_a_failed_read_keeps_the_intents_until_a_read_succeeds(tmp_path: Path) -> None:
    """Red on the old state: the end was asked while the read failed, so with what the ledger said of the start."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    _ticks(control, clock, 1)
    link.fail["starts"] = [LinkDown("x"), LinkRefused("hub_unavailable")]
    _ticks(control, clock, 2)
    assert (link.ops("start_end"), set(control.start_intents)) == ([], {START})
    _ticks(control, clock, 1)
    assert link.ops("start_end") == [TAKEN]
    _both_run(link)


def test_a_failed_read_does_not_hold_an_end_that_was_asked(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    link.lose = 1
    _ticks(control, clock, 2)
    assert control.start_intents[START].end == "taken"
    link.fail["starts"] = [LinkDown("x")]
    _ticks(control, clock, 1)
    assert link.ops("start_end") == [TAKEN, TAKEN]
    _ticks(control, clock, 1)
    _both_run(link)


def test_a_start_that_expired_while_the_read_failed_is_dropped(tmp_path: Path) -> None:
    """The hub's expiry bounds the wait: the first read that succeeds no longer lists the start."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start()
    _ticks(control, clock, 1)
    link.fail["starts"] = [LinkDown("x")]
    _ticks(control, clock, 1)
    link.hub.hidden = {START}
    _ticks(control, clock, 1)
    assert (control.start_intents, link.ops("start_end"), _started(link)) == ({}, [], [])


def test_a_start_that_does_not_fit_is_left_out(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts = {
        "bad-id": start("bad-id"),
        START: {**start(), "checks": "lint"},
        OTHER: {**start(OTHER), "checks": [FORMER_HEAVY]},
        START[:-1] + "3": {**start(START[:-1] + "3"), "checks": [ALL_LIGHT]},  # only a start of the hub's own says so
    }
    _ticks(control, clock, 2)
    assert control.start_intents == {}
    assert link.ops("start_end") == []


def test_the_intents_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(controller_module, "ORDERS_SEEN_MAX", 1)
    control, link, _github, _clock, _logs = _setup(tmp_path)
    link.hub.starts = {START: start(sha=NEW), OTHER: start(OTHER, sha=NEW)}
    _tick(control)
    assert set(control.start_intents) == {OTHER}  # oldest out first


def test_the_ledger_keeps_the_intents_that_fit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An intent of the ledger whose end was asked is asked again at once; one of a repository no longer served, or
    that does not fit, is left out; the loaded intents are bounded as well."""
    spool = tmp_path / "spool"
    spool.mkdir(parents=True)
    good = {"id": START, "repo": REPO.lower(), "number": 7, "sha": SHA, "names": ["lint"], "end": "taken"}
    entries = [
        good,
        {**good, "id": OTHER, "repo": "other-org/other-repo"},  # a repository no longer served
        {**good, "id": "bad"},
        "no entry",
    ]
    (spool / LEDGER).write_text(json.dumps({"heads": [], "cancels": {}, "starts": entries}), encoding="utf-8")
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 2)
    assert link.ops("start_end") == [TAKEN]
    assert _started(link) == [(7, SHA, "lint")]
    assert control.start_intents == {}
    monkeypatch.setattr(controller_module, "ORDERS_SEEN_MAX", 0)
    again, _relink, _github, _clock, _logs = _setup(tmp_path / "bounded")
    ledger = {"heads": [], "cancels": {}, "starts": [good]}
    (tmp_path / "bounded" / "spool" / LEDGER).write_text(json.dumps(ledger), encoding="utf-8")
    again._load_ledger()
    assert again.start_intents == {}


@pytest.mark.parametrize(
    ("entry", "found"),
    [
        ({"id": START, "repo": "A/B", "number": 1, "sha": SHA, "names": []}, StartIntent("a/b", 1, SHA, ())),
        (
            {"id": START, "repo": "a/b", "number": 1, "sha": SHA, "names": ["x"], "end": "unknown_check"},
            StartIntent("a/b", 1, SHA, ("x",)),  # whose start it is, nothing says: judged again
        ),
        (
            {
                "id": START,
                "repo": "a/b",
                "number": 1,
                "sha": SHA,
                "names": ["x"],
                "end": "unknown_check",
                "member": True,
            },
            StartIntent("a/b", 1, SHA, ("x",), "unknown_check", member=True),
        ),
        (
            {"id": START, "repo": "a/b", "number": 1, "sha": SHA, "names": ["x"], "end": "taken", "member": True},
            StartIntent("a/b", 1, SHA, ("x",), "taken", member=True),
        ),
        (
            {
                "id": START,
                "repo": "a/b",
                "number": 1,
                "sha": SHA,
                "names": ["x"],
                "end": "taken",
                "served": ["x", 1, "?"],
            },
            StartIntent("a/b", 1, SHA, ("x",), "taken", served=("x",)),
        ),
        (
            {"id": START, "repo": "a/b", "number": 1, "sha": SHA, "names": ["x"], "end": "taken", "served": "x"},
            StartIntent("a/b", 1, SHA, ("x",), "taken"),
        ),
        (
            {"id": START, "repo": "a/b", "number": 1, "sha": SHA, "names": [], "end": "taken"},
            StartIntent("a/b", 1, SHA, (), "unknown_check"),  # it meant every heavy check, and none runs (ADR-4552)
        ),
        ({"id": START, "repo": "a/b", "number": 1, "sha": SHA, "names": [], "end": "refused"}, None),
        (
            {"id": START, "repo": "a/b", "number": 1, "sha": SHA, "names": [ALL_LIGHT]},
            StartIntent("a/b", 1, SHA, (ALL_LIGHT,)),
        ),
        ({"id": START, "repo": "a/b", "number": 1, "sha": SHA, "names": [FORMER_HEAVY]}, None),
        ({"id": 7, "repo": "a/b", "number": 1, "sha": SHA, "names": []}, None),
        ({"id": START, "repo": "a/b", "number": 0, "sha": SHA, "names": []}, None),
        ([START], None),
    ],
)
def test_a_ledger_entry_of_a_start(entry: object, found: StartIntent | None) -> None:
    read = start_intent_of(entry)
    assert (None if read is None else read[1]) == found
    if found is not None:
        assert read is not None
        assert start_intent_of(found.entry(read[0])) == read


def test_an_older_runner_switches_the_reading_off(tmp_path: Path) -> None:
    control, link, _github, clock, logs = _setup(tmp_path)
    link.unknown = True
    _ticks(control, clock, 2)
    assert len(link.ops("starts")) == 1
    assert logs.count("ci.starts_off reason=unknown_op") == 1
    assert control.starts_on is False


def test_without_starts_the_controller_works_as_before(tmp_path: Path) -> None:
    """The hub's switch off: the runner answers no starts, and a check of a draft starts on nothing but a comment."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    _ticks(control, clock, 2)
    assert _started(link) == []
    assert link.ops("start_end") == []
    assert "starts" not in _ledger(tmp_path)


def rerun(ident: str = OTHER, *, checks: tuple[str, ...] = ("lint",), wg: str = WG) -> dict[str, Any]:
    """A member's rerun of ended checks, as the runner relays it (ADR-889, addendum of 2026-12-29)."""
    return {**start(ident, checks=checks), "wg_id": wg}


def _ended(
    tmp_path: Path, state: str, definition: bytes | None = None
) -> tuple[Controller, StartsLink, Any, list[float], list[str]]:
    """A controller whose check `lint` ran once and ended `state`."""
    control, link, github, clock, logs = _setup(tmp_path, definition=definition)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    begun = [body["check"]["name"] for body in link.ops("check")]
    link.finish(f"ck-{begun.index('lint') + 1:012x}", state)
    _ticks(control, clock, 2)
    return control, link, github, clock, logs


def _lints(link: FakeLink) -> int:
    return sum(name == "lint" for _number, _sha, name in _started(link))


@pytest.mark.parametrize("restart", [False, True], ids=["same run", "after a restart"])
@pytest.mark.parametrize("definition", [None, DEFINITION], ids=["ordered", "by itself"])
def test_a_plain_start_runs_a_cancelled_check_again_once(
    tmp_path: Path, definition: bytes | None, restart: bool
) -> None:
    """Used-up credit ends a check `cancelled` while its head is followed: its status is `error`, so a start runs it."""
    control, link, github, clock, _logs = _ended(tmp_path, "cancelled", definition)
    assert _statuses(github, "agent/lint")[-1][0] == "error"
    first = _lint_keys(link)
    _ticks(control, clock, 3)
    assert _lint_keys(link) == first  # nothing runs it again by itself
    if restart:
        control, _link, _github, clock, _more = _controller(tmp_path)
        control.link, control.github = link, github
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 4)
    assert link.hub.ended[THIRD][0] == "taken"
    assert len(set(_lint_keys(link))) == len(_lint_keys(link)) == len(first) + 1


def test_after_a_restart_a_plain_start_runs_a_light_check_cancelled_under_its_first_key(tmp_path: Path) -> None:
    """No command ordered it, so only the ledger's `cancelled` end keeps the start from joining the ended key."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    _ticks(control, clock, 3)
    begun = [body["check"]["name"] for body in link.ops("check")]
    link.finish(f"ck-{begun.index('lint') + 1:012x}", "cancelled", reason="credit_exhausted")
    _ticks(control, clock, 2)
    first = _lint_keys(link)
    again, _link, _github, clock, _more = _controller(tmp_path)
    again.link, again.github = link, github
    _ticks(again, clock, 3)
    assert _lint_keys(link) == first  # restored as ended
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(again, clock, 4)
    assert len(set(_lint_keys(link))) == len(_lint_keys(link)) == len(first) + 1


def _running(tmp_path: Path) -> tuple[Controller, StartsLink, Any, list[float]]:
    """A controller whose check `lint` runs on an order alone."""
    control, link, github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    assert len(_lint_keys(link)) == 1
    return control, link, github, clock


def _end_lint(link: StartsLink, state: str, reason: str | None = None) -> None:
    begun = [body["check"]["name"] for body in link.ops("check")]
    link.finish(f"ck-{begun.index('lint') + 1:012x}", state, reason=reason)


@pytest.mark.parametrize("restart", [False, True], ids=["same run", "after a restart"])
@pytest.mark.parametrize("answers", [True, False], ids=["answered", "no answer first"])
@pytest.mark.parametrize(("state", "runs"), [("failed", 1), ("cancelled", 2)])
def test_a_plain_start_right_after_an_unseen_end_judges_the_check_by_that_end(
    tmp_path: Path, state: str, runs: int, answers: bool, restart: bool
) -> None:
    """The runner ended the check, and the controller still shows it running when it takes the start: a cancelled check
    runs again once, where before the start was `taken` and nothing ran; one that failed needs a rerun."""
    control, link, github, clock = _running(tmp_path)
    _end_lint(link, state)
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    if restart:
        control, _link, _github, clock, _logs = _controller(tmp_path)
        control.link, control.github = link, github
    if not answers:
        link.fail["result"] = [LinkDown("x")] * 50
        _ticks(control, clock, 3)
        assert (link.hub.ended[THIRD][0], len(_lint_keys(link))) == ("taken", 1)
        del link.fail["result"]
    _ticks(control, clock, 5)
    assert link.hub.ended[THIRD][0] == "taken"
    assert len(set(_lint_keys(link))) == len(_lint_keys(link)) == runs


@pytest.mark.parametrize("answers", [True, False], ids=["answered", "no answer first"])
def test_a_plain_start_leaves_a_running_check_alone(tmp_path: Path, answers: bool) -> None:
    """It runs on, and a passed end after the start is no reason to run it again."""
    control, link, _github, clock = _running(tmp_path)
    if not answers:
        link.fail["result"] = [LinkDown("x")] * 50
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 3)
    link.fail.pop("result", None)
    _ticks(control, clock, 3)
    _end_lint(link, "passed")
    _ticks(control, clock, 3)
    assert (link.hub.ended[THIRD][0], len(_lint_keys(link)), link.ops("cancel")) == ("taken", 1, [])
    assert not control.pending


def test_an_order_of_every_light_check_waits_for_a_runner_that_does_not_answer(tmp_path: Path) -> None:
    """The check that ended unseen runs again once, and the other one runs once."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = own_start()
    _ticks(control, clock, 3)
    first = _started(link)[0][2]
    link.finish("ck-000000000001", "cancelled")
    link.fail["result"] = [LinkDown("x")] * 50
    link.hub.starts[THIRD] = own_start(THIRD)
    _ticks(control, clock, 3)
    assert link.hub.ended[THIRD][0] == "taken"
    del link.fail["result"]
    for number in range(2, 5):
        _ticks(control, clock, 2)
        if len(_started(link)) >= number:
            link.finish(f"ck-{number:012d}")
    _ticks(control, clock, 2)
    assert sorted(name for _number, _sha, name in _started(link)) == sorted([first, "lint", "unit"])


def test_an_unanswered_order_of_the_hub_s_own_starts_no_check_made_heavy_meanwhile(tmp_path: Path) -> None:
    """ADR-3419: such an order starts light checks alone, also when it waits for the runner's answer."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    github.open = [Pull(7, SHA, "develop", draft=True)]
    link.hub.starts[START] = own_start()
    _ticks(control, clock, 3)
    if _lints(link) == 0:
        link.finish("ck-000000000001")
        _ticks(control, clock, 2)
    assert _lints(link) == 1
    link.fail["result"] = [LinkDown("x")] * 50
    link.hub.starts[THIRD] = own_start(THIRD)
    _ticks(control, clock, 2)
    assert link.hub.ended[THIRD][0] == "taken"
    (_sha, names) = control.pending[(REPO.lower(), 7)]
    assert ALL_LIGHT + "lint" in names
    github.files["develop"] = MIXED
    _ticks(control, clock, 2)
    del link.fail["result"]
    _ticks(control, clock, 4)
    assert _lints(link) == 1
    assert not control.pending


def test_an_unanswered_plain_start_beside_a_rerun_starts_the_check_of_a_changed_definition(tmp_path: Path) -> None:
    """Both orders wait for the runner's answer, and under the new definition they start the check once."""
    control, link, github, clock = _running(tmp_path)
    link.fail["result"] = [LinkDown("x")] * 50
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    link.hub.starts[OTHER] = rerun()
    _ticks(control, clock, 2)
    assert (link.hub.ended[THIRD][0], link.hub.ended[OTHER][0]) == ("taken", "taken")
    assert control.pending[(REPO.lower(), 7)][1] == {"lint", "!lint"}
    github.files["develop"] = DEFINITION.replace(b'"unit"', b'"unit-new"')
    _ticks(control, clock, 2)
    del link.fail["result"]
    _ticks(control, clock, 4)
    assert _lints(link) == 2


def test_the_hub_s_own_retry_fulfils_an_unanswered_start(tmp_path: Path) -> None:
    """The start is taken while the runner does not answer, and then the schedule runs the cut check again: one run
    follows, not one more once that one was cancelled before the next poll."""
    control, link, _github, clock = _running(tmp_path)
    link.schedule = {"attempts": 3, "backoff_s": [0], "reasons": ["runner_restarted"]}
    _ticks(control, clock, 1)
    _end_lint(link, "error", reason="runner_restarted")
    link.fail["result"] = [LinkDown("x")]
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 1)
    assert link.hub.ended[THIRD][0] == "taken"
    for _ in range(3):
        _tick(control, poll=False)
        clock[0] += 10.0
    assert len(set(_lint_keys(link))) == 2
    link.finish(link.keys[_lint_keys(link)[-1]], "cancelled")
    _tick(control, poll=False)
    _ticks(control, clock, 4)
    assert len(set(_lint_keys(link))) == 2
    assert not control.pending


def test_the_retry_of_one_check_leaves_the_order_of_another_and_runs_on_a_draft(tmp_path: Path) -> None:
    """A start names two light checks while the runner does not answer: the schedule queues one again, and the pull
    request becomes a draft without the label `ci`. Both were ordered, so both run on, each once."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    link.schedule = {"attempts": 3, "backoff_s": [30], "reasons": ["vm_lost"]}
    _ticks(control, clock, 3)
    assert sorted(name for _number, _sha, name in _started(link)) == ["lint", "unit"]
    _end_lint(link, "error", reason="vm_lost")
    link.fail["result"] = [LinkDown("x")] * 50
    link.hub.starts[THIRD] = start(THIRD, checks=("lint", "unit"))
    _ticks(control, clock, 1)
    assert link.hub.ended[THIRD][0] == "taken"
    del link.fail["result"]
    _tick(control, poll=False)
    assert control.pending[(REPO.lower(), 7)][1] == {"lint", "unit", "-lint"}
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _ticks(control, clock, 6)
    assert sorted(name for _number, _sha, name in _started(link)) == ["lint", "lint", "unit"]
    assert link.ops("cancel") == []
    assert not control.pending


@pytest.mark.parametrize(
    "asked",
    [start(THIRD, checks=("lint",)), rerun(THIRD)],
    ids=["start", "rerun"],
)
@pytest.mark.parametrize("changed", [False, True], ids=["same definition", "changed definition"])
def test_a_start_is_fulfilled_by_the_queued_check_that_begins_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: dict[str, Any], changed: bool
) -> None:
    """Review 2 of #4296: a tick between two pull requests of a poll starts the queued check and sees it cancelled
    before the poll applies the waiting start. The start came before that run, so no other one follows - except under a
    changed definition of the base, where the start still orders the check."""
    control, link, github, clock, _logs = _setup(tmp_path)
    github.open = [Pull(8, NEW, "develop", draft=True), DRAFT]
    link.fits = dict.fromkeys((1, 2, 4, 8, 12, 16), False)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    assert _lints(link) == 0
    link.hub.starts[THIRD] = asked
    link.fits = {}
    ticked: list[int] = []

    async def between() -> None:
        if not ticked:
            await control.advance()
            _end_lint(link, "cancelled")
            clock[0] += 10.0
            await control.advance()
        ticked.append(1)

    monkeypatch.setattr(control, "_between", between)
    if changed:
        github.files["develop"] = DEFINITION.replace(b'"unit"', b'"unit-new"')
    _ticks(control, clock, 1)
    assert link.hub.ended[THIRD][0] == "taken"
    _ticks(control, clock, 5)
    for number in range(2, 4):
        if f"ck-{number:012x}" in link.results:
            link.finish(f"ck-{number:012x}")
            _ticks(control, clock, 2)
    assert _lints(link) == (2 if changed else 1)
    assert not control.pending


def _pushed_away(control: Controller, github: Any, clock: list[float]) -> None:
    before = github.open
    github.open = [replace(pull, head_sha=NEW) for pull in before]
    _ticks(control, clock, 2)
    github.open = before


def _defined_away(control: Controller, github: Any, clock: list[float]) -> None:
    github.files["develop"] = DEFINITION.replace(b'"unit"', b'"unit-new"')
    _ticks(control, clock, 2)
    github.files["develop"] = DEFINITION


@pytest.mark.parametrize("restart", [False, True], ids=["same run", "after a restart"])
@pytest.mark.parametrize("away", [_pushed_away, _defined_away])
@pytest.mark.parametrize(("state", "runs"), [("cancelled", 2), ("failed", 1), ("passed", 1)])
def test_a_start_after_the_head_or_definition_came_back_never_gets_the_old_error(
    tmp_path: Path, state: str, runs: int, away: Any, restart: bool
) -> None:
    """The runner keeps the end of the first key for an hour and joins it: a cancelled check runs again under the next
    key, and one that passed or failed keeps its end, as without the way back."""
    control, link, github, clock, _logs = _ended(tmp_path, state)
    away(control, github, clock)
    if restart:
        control, _link, _github, clock, _logs = _controller(tmp_path)
        control.link, control.github = link, github
    _ticks(control, clock, 2)
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 5)
    assert link.hub.ended[THIRD][0] == "taken"
    assert len(set(_lint_keys(link))) == runs


@pytest.mark.parametrize("away", [_pushed_away, _defined_away])
def test_a_success_never_turns_back_into_the_earlier_failure_when_the_head_comes_back(
    tmp_path: Path, away: Any
) -> None:
    """Failed, run again and passed, left, back: the check goes on under the key that passed."""
    control, link, github, clock, _logs = _ended(tmp_path, "failed")
    link.hub.starts[THIRD] = rerun(THIRD)
    _ticks(control, clock, 3)
    passed = _lint_keys(link)[-1]
    link.finish(link.keys[passed], "passed")
    _ticks(control, clock, 2)
    away(control, github, clock)
    _ticks(control, clock, 2)
    link.hub.starts[FOURTH] = start(FOURTH, checks=("lint",))
    _ticks(control, clock, 4)
    assert (link.hub.ended[FOURTH][0], _lint_keys(link)[-1], len(set(_lint_keys(link)))) == ("taken", passed, 2)


@pytest.mark.parametrize("restart", [False, True], ids=["same run", "after a restart"])
@pytest.mark.parametrize("away", [_pushed_away, _defined_away])
def test_a_failure_nobody_saw_before_the_head_was_left_is_not_shown_for_a_new_start(
    tmp_path: Path, away: Any, restart: bool
) -> None:
    """The runner ended the check, and the controller - or the next one, from the ledger - leaves the head before it
    read that end."""
    control, link, github, clock = _running(tmp_path)
    _end_lint(link, "failed")
    if restart:
        control, _link, _github, clock, _logs = _controller(tmp_path)
        control.link, control.github = link, github
    away(control, github, clock)
    _ticks(control, clock, 2)
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 5)
    assert link.hub.ended[THIRD][0] == "taken"
    assert len(set(_lint_keys(link))) == 2


NO_ROOM = dict.fromkeys(range(1, 65), False)


def _keys_of(link: FakeLink, sha: str) -> list[str]:
    return [key for key in _lint_keys(link) if f"@{sha}/" in key]


def _tick_between(monkeypatch: pytest.MonkeyPatch, control: Controller, link: StartsLink) -> None:
    """Room comes and one tick runs between two pull requests of the next poll, before it applies a waiting start."""
    ticked: list[int] = []

    async def between() -> None:
        if not ticked:
            link.fits = {}
            await control.advance()
        ticked.append(1)

    monkeypatch.setattr(control, "_between", between)


@pytest.mark.parametrize("asked", [start(THIRD, checks=("lint",)), rerun(THIRD)], ids=["start", "rerun"])
def test_a_start_the_runner_refuses_fulfils_no_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: dict[str, Any]
) -> None:
    """Review 1 of #4325: no run began, so the start that came before it still runs the check, once."""
    control, link, github, clock, _logs = _setup(tmp_path)
    github.open = [Pull(8, NEW, "develop", draft=True), DRAFT]
    link.fits = dict(NO_ROOM)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    link.hub.starts[THIRD] = asked
    link.fail["check"] = [LinkRefused("vm_failed")]
    _tick_between(monkeypatch, control, link)
    _ticks(control, clock, 5)
    assert link.hub.ended[THIRD][0] == "taken"
    assert len(_lint_keys(link)) == len(set(_lint_keys(link))) == 2  # the refused one and the one that runs
    assert len(link.keys) == 1
    assert not control.pending


@pytest.mark.parametrize("between", [False, True], ids=["poll first", "tick first"])
def test_a_start_of_a_check_that_waits_on_a_head_that_came_back_never_joins_the_old_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, between: bool
) -> None:
    """The light check was cancelled, the head was left and came back, and the check waits for room under its old key
    when the start comes: it takes the next one."""
    control, link, github, clock, _logs = _ended(tmp_path, "cancelled", DEFINITION)
    first = _keys_of(link, SHA)
    _pushed_away(control, github, clock)
    github.open = [Pull(8, NEW, "develop"), *github.open]
    link.fits = dict(NO_ROOM)
    _ticks(control, clock, 2)
    assert _keys_of(link, SHA) == first
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    if between:
        _tick_between(monkeypatch, control, link)
    _ticks(control, clock, 2)
    link.fits = {}
    _ticks(control, clock, 4)
    assert link.hub.ended[THIRD][0] == "taken"
    assert len(set(_keys_of(link, SHA))) == len(_keys_of(link, SHA)) == len(first) + 1


def test_a_check_that_only_waited_on_a_head_that_came_back_keeps_its_success(tmp_path: Path) -> None:
    """Failed, run again and passed, left, back without room, left, back: a plain start runs no passed check again."""
    control, link, github, clock, _logs = _ended(tmp_path, "failed", DEFINITION)
    link.hub.starts[OTHER] = rerun()
    _ticks(control, clock, 3)
    passed = _keys_of(link, SHA)
    link.finish(link.keys[passed[-1]], "passed")
    _ticks(control, clock, 2)
    _pushed_away(control, github, clock)
    link.fits = dict(NO_ROOM)
    _ticks(control, clock, 2)
    _pushed_away(control, github, clock)
    link.fits = {}
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 5)
    assert link.hub.ended[THIRD][0] == "taken"
    assert set(_keys_of(link, SHA)) == set(passed)


def test_a_check_that_ran_on_a_head_that_came_back_counts_with_its_new_end(tmp_path: Path) -> None:
    """Passed, left, back: the runner forgot the key, so the check ran afresh under it and was cancelled. After the next
    return a start runs it again."""
    control, link, github, clock, _logs = _ended(tmp_path, "passed", DEFINITION)
    _pushed_away(control, github, clock)
    link.keys.clear()
    _ticks(control, clock, 2)
    link.finish(link.keys[_keys_of(link, SHA)[-1]], "cancelled")
    _ticks(control, clock, 2)
    _pushed_away(control, github, clock)
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 5)
    assert len(set(_keys_of(link, SHA))) == 2


@pytest.mark.parametrize("restart", [False, True], ids=["same run", "after a restart"])
@pytest.mark.parametrize(
    "asked",
    [start(THIRD, checks=("lint",)), start(THIRD)],
    ids=["one check", "both checks"],
)
def test_a_start_whose_confirmation_was_lost_is_fulfilled_by_the_check_that_begins_meanwhile(
    tmp_path: Path, asked: dict[str, Any], restart: bool
) -> None:
    """The hub took the start, and its answer was lost: the check that waited begins and is cancelled before the
    end is asked again. That run is the one the start waited for."""
    control, link, github, clock, _logs = _setup(tmp_path)
    link.fits = dict(NO_ROOM)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    link.hub.starts[THIRD] = asked
    link.lose = 1
    _ticks(control, clock, 1)
    assert control.start_intents[THIRD].end == "taken"
    link.fits = {}
    for _ in range(2):
        _tick(control, poll=False)
        clock[0] += 10.0
    assert control.start_intents[THIRD].served == ("lint",)
    _end_lint(link, "cancelled")
    _tick(control, poll=False)
    if restart:
        control, _link, _github, clock, _logs = _controller(tmp_path)
        control.link, control.github = link, github
    _ticks(control, clock, 5)
    assert not control.start_intents
    assert (_lints(link), len(_started(link))) == (1, len(asked["checks"]))
    assert not control.pending


@pytest.mark.parametrize("changed", [False, True], ids=["same definition", "changed definition"])
def test_a_fulfilled_plain_start_beside_a_rerun_still_counts_under_a_changed_definition(
    tmp_path: Path, changed: bool
) -> None:
    """Review 2 of #4325: the plain start was taken, its confirmation was lost, and its check ran and failed. Then comes
    a rerun, and the base may change before the next poll: the check runs once more either way."""
    control, link, github, clock, _logs = _setup(tmp_path)
    link.fits = dict(NO_ROOM)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    link.lose = 1
    _ticks(control, clock, 1)
    link.fits = {}
    _tick(control, poll=False)
    _end_lint(link, "failed")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert control.start_intents[THIRD].served == ("lint",)
    link.hub.starts[OTHER] = rerun()
    if changed:
        github.files["develop"] = DEFINITION.replace(b'"unit"', b'"unit-new"')
    _ticks(control, clock, 5)
    assert (link.hub.ended[THIRD][0], link.hub.ended[OTHER][0]) == ("taken", "taken")
    assert len(set(_lint_keys(link))) == len(_lint_keys(link)) == 2
    assert not control.pending


@pytest.mark.parametrize("ours", [False, True], ids=["another controller's", "this controller's"])
def test_an_unconfirmed_rerun_never_changes_the_key_of_a_check(tmp_path: Path, ours: bool) -> None:
    """Review 2 of #4325: after a restart the light check waits under its first key, whose failure the runner keeps, and
    the answer to the rerun's end is lost. The check joins that end; it runs again only if this controller took it."""
    link, github = _first_end(tmp_path)
    control, _link, _github, clock, _logs = _controller(tmp_path)
    control.link, control.github = link, github
    first = set(_lint_keys(link))
    link.fits = dict(NO_ROOM)
    _ticks(control, clock, 1)
    link.hub.starts[OTHER] = rerun()
    if ours:
        link.lose = 1
    else:
        link.fail["start_end"] = [LinkDown("x")]
    _ticks(control, clock, 1)
    assert control.start_intents[OTHER].end == "taken"
    if not ours:
        link.hub.ended[OTHER] = ("taken", None, "device-b")
    link.fits = {}
    for _ in range(2):
        _tick(control, poll=False)
        clock[0] += 10.0
    assert set(_lint_keys(link)) == first
    _ticks(control, clock, 5)
    assert not control.start_intents
    assert len(set(_lint_keys(link)) - first) == int(ours)


@pytest.mark.parametrize("restart", [False, True], ids=["same run", "after a restart"])
def test_a_rerun_knows_the_run_from_before_the_pull_request_was_closed(tmp_path: Path, restart: bool) -> None:
    control, link, github, clock, _logs = _ended(tmp_path, "failed")
    github.open = []
    _ticks(control, clock, 2)
    github.open = [DRAFT]
    if restart:
        control, _link, _github, clock, _logs = _controller(tmp_path)
        control.link, control.github = link, github
    link.hub.starts[OTHER] = rerun()
    _ticks(control, clock, 5)
    assert link.hub.ended[OTHER][0] == "taken"
    assert len(set(_lint_keys(link))) == 2


@pytest.mark.parametrize(
    ("before", "names", "served", "after"),
    [
        ({ALL_LIGHT, "-lint"}, (ALL_LIGHT,), (), {ALL_LIGHT}),
        ({ALL_LIGHT, "-unit"}, ("lint",), (), {ALL_LIGHT, "-unit", "lint"}),
        ({"lint", "!lint", "-lint"}, ("lint",), (), {"lint", "!lint", "-!lint"}),
        ({"lint", "-lint"}, ("!lint",), (), {"lint", "!lint"}),
        ({"lint", "!lint", "-!lint"}, ("!lint",), (), {"lint", "!lint"}),
        ({"lint", "!lint", "-!lint"}, ("unit",), (), {"lint", "!lint", "-!lint", "unit"}),
        ({"!lint"}, ("lint",), ("lint",), {"lint", "!lint"}),
        ({"lint", "-lint"}, ("unit",), (), {"lint", "-lint", "unit"}),
        ({"gone", "-gone"}, ("lint",), (), {"gone", "-gone", "lint"}),
        ({"gone", "-gone"}, (ALL_LIGHT,), (), {"gone", ALL_LIGHT}),
        ({"gone", "!gone", "-!gone"}, (ALL_LIGHT,), (), {"gone", "!gone", "-!gone", ALL_LIGHT}),
        ({"lint", "-lint"}, ("!lint",), ("lint",), {"lint", "!lint", "-lint"}),
        ({"unit"}, ("lint",), ("lint",), {"unit", "lint", "-lint"}),
        ({"lint"}, ("lint",), ("lint",), {"lint"}),
        ({"lint"}, ("!lint",), ("lint",), {"lint", "!lint", "-!lint"}),
        ({"lint"}, ("!lint", "!unit"), ("lint",), {"lint", "!lint", "-!lint", "!unit"}),
        ({ALL_LIGHT}, ("!lint",), ("lint",), {ALL_LIGHT, "!lint", "-!lint"}),
        ({"unit"}, ("unit",), ("lint",), {"unit"}),
    ],
)
def test_a_new_order_opens_only_the_checks_it_asks_for(
    tmp_path: Path, before: set[str], names: tuple[str, ...], served: tuple[str, ...], after: set[str]
) -> None:
    """An order takes the mark of a run only from a check it asks for; a check that began after the start came is
    fulfilled, unless an order still open came after that run."""
    control, _link, _github, _clock, _logs = _setup(tmp_path)
    key = (REPO.lower(), 7)
    control.pending[key] = (SHA, set(before))
    control._add_pending(key, SHA, names, served)
    assert control.pending[key] == (SHA, after)


def test_a_check_that_fulfilled_an_order_stays_ordered_on_a_draft(tmp_path: Path) -> None:
    """The ledger holds the fulfilled order, and the check waits again without knowing it: on a draft without the label
    `ci` it still runs."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    link.fits = dict(NO_ROOM)
    _ticks(control, clock, 2)
    control.pending[(REPO.lower(), 7)] = (SHA, {"lint", "-lint"})
    github.open = [Pull(7, SHA, "develop", draft=True)]
    _ticks(control, clock, 1)
    link.fits = {}
    _ticks(control, clock, 3)
    assert [name for _number, _sha, name in _started(link)] == ["lint"]


def test_the_ledger_forgets_the_runs_of_a_left_head_and_drops_an_entry_that_does_not_fit(tmp_path: Path) -> None:
    control, _link, github, clock, _logs = _ended(tmp_path, "failed")
    _pushed_away(control, github, clock)
    _ticks(control, clock, 1)
    ((key, found),) = control.left_runs.items()
    assert (key[:3], key[4], found[:2]) == ((REPO.lower(), 7, SHA), "lint", (0, "failed"))
    good = [*key, *found]
    path = tmp_path / "spool" / LEDGER
    wrong: list[list[Any]] = [[-1, "failed", 1.0], [0, "running", 1.0], [0, ["x"], 1.0], [0, "failed"]]
    bad = [[*good[:5], *change] for change in wrong]
    path.write_text(json.dumps({**_ledger(tmp_path), "left": [*bad, "x", good]}), encoding="utf-8")
    again, _relink, _github, _clock, _logs = _controller(tmp_path)
    again._load_ledger()
    assert again.left_runs == {key: found}
    again.left_runs[key] = (0, "failed", again.wall() - LEFT_KEEP_S)
    again._save_ledger()
    assert "left" not in _ledger(tmp_path)


@pytest.mark.parametrize("asked", [start(THIRD, checks=("lint",)), rerun(THIRD)], ids=["start", "rerun"])
@pytest.mark.parametrize("restart", [False, True], ids=["same run", "after a restart"])
@pytest.mark.parametrize("ended", [True, False], ids=["ended there", "still runs"])
def test_an_order_waits_for_a_start_whose_answer_was_lost(
    tmp_path: Path, ended: bool, restart: bool, asked: dict[str, Any]
) -> None:
    """The runner took the first start, its answer was lost, and the check may have been cancelled there already:
    then the new order runs it again under its next key; one that still runs goes on alone. Also when the controller
    restarts meanwhile, which keeps that the start is open (`unsure`)."""
    control, link, github, clock, _logs = _setup(tmp_path)
    link.lose_check = True
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    (first,) = link.keys.values()
    (run,) = control.heads[(REPO.lower(), 7)].runs
    assert (run.state, run.unsure) == ("queued", True)
    if ended:
        link.finish(first, "cancelled")
    link.hub.starts[THIRD] = asked
    _ticks(control, clock, 2)
    assert link.hub.ended[THIRD][0] == "taken"
    if restart:
        control, _link, _github, clock, _logs = _controller(tmp_path)
        control.link, control.github = link, github
    link.lose_check = False
    _ticks(control, clock, 5)
    assert len(link.keys) == (2 if ended else 1)
    assert not control.pending


@pytest.mark.parametrize("definition", [None, DEFINITION], ids=["ordered", "by itself"])
@pytest.mark.parametrize("state", ["failed", "timed_out", "passed"])
def test_a_rerun_runs_an_ended_check_again_whatever_its_end(
    tmp_path: Path, state: str, definition: bytes | None
) -> None:
    """A plain start runs no check that passed or failed again; a rerun does, once and under a new key."""
    control, link, _github, clock, logs = _ended(tmp_path, state, definition)
    assert _lints(link) == 1
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 3)
    assert _lints(link) == 1
    link.hub.starts[OTHER] = rerun()
    _ticks(control, clock, 4)
    assert _lints(link) == 2
    assert link.hub.ended[OTHER][0] == "taken"
    keys = [body["key"] for body in link.ops("check") if body["check"]["name"] == "lint"]
    assert len(set(keys)) == 2
    assert "ci.rerun number=7 checks=1" in logs
    _ticks(control, clock, 3)
    assert _lints(link) == 2


def test_a_rerun_leaves_an_open_check_alone(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    link.hub.starts[OTHER] = rerun()
    _ticks(control, clock, 3)
    assert (_lints(link), link.hub.ended[OTHER][0], link.ops("cancel")) == (1, "taken", [])


def test_a_rerun_after_a_restart_runs_a_light_check_that_failed_again(tmp_path: Path) -> None:
    """The restarted controller restores the red end; the rerun it reads runs the check, a plain start would not."""
    _control, link, github, _before, _logs = _ended(tmp_path, "failed", DEFINITION)
    link.hub.starts[OTHER] = rerun()
    again, _link, _github, clock, _more = _controller(tmp_path)
    again.link, again.github = link, github
    before = _lints(link)
    _ticks(again, clock, 4)
    assert _lints(link) == before + 1


def _first_end(tmp_path: Path) -> tuple[StartsLink, Any]:
    """The light check `lint` ran by itself under its first key and failed: the ledger keeps no end of it."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    _ticks(control, clock, 3)
    begun = [body["check"]["name"] for body in link.ops("check")]
    link.finish(f"ck-{begun.index('lint') + 1:012x}", "failed")
    _ticks(control, clock, 2)
    assert not any(ended["name"] == "lint" for ended in _ledger(tmp_path).get("ended", []))
    return link, github


def _lint_keys(link: FakeLink) -> list[str]:
    return [body["key"] for body in link.ops("check") if body["check"]["name"] == "lint"]


def test_a_rerun_after_a_restart_never_takes_the_first_key_again(tmp_path: Path) -> None:
    """The runner joins an ended check of a known key, so a rerun under the first key would run nothing."""
    link, github = _first_end(tmp_path)
    link.hub.starts[OTHER] = rerun()
    again, _link, _github, clock, _more = _controller(tmp_path)
    again.link, again.github = link, github
    first = set(_lint_keys(link))
    _ticks(again, clock, 4)
    assert len(set(_lint_keys(link)) - first) == 1
    _ticks(again, clock, 3)
    assert len(set(_lint_keys(link)) - first) == 1


def test_a_rerun_waits_for_a_runner_that_does_not_answer(tmp_path: Path) -> None:
    """The check ended, but the runner answers no `result` while the rerun is taken: it runs once the answer comes."""
    link, github = _first_end(tmp_path)
    again, _link, _github, clock, _more = _controller(tmp_path)
    again.link, again.github = link, github
    first = set(_lint_keys(link))
    link.fail["result"] = [LinkDown("x")] * 50
    _ticks(again, clock, 2)
    link.hub.starts[OTHER] = rerun()
    _ticks(again, clock, 3)
    assert (link.hub.ended[OTHER][0], set(_lint_keys(link))) == ("taken", first)
    del link.fail["result"]
    _ticks(again, clock, 4)
    assert len(set(_lint_keys(link)) - first) == 1


def test_a_rerun_of_a_check_that_waits_after_a_restart_takes_the_next_key(tmp_path: Path) -> None:
    link, github = _first_end(tmp_path)
    again, _link, _github, clock, _more = _controller(tmp_path)
    again.link, again.github = link, github
    first = set(_lint_keys(link))
    link.fits = dict.fromkeys(range(1, 65), False)  # no room: the check waits under its first key
    _ticks(again, clock, 1)
    head = again.heads[(REPO.lower(), 7)]
    (run,) = [run for run in head.runs if run.check.name == "lint"]
    assert (run.state, run.check_id, run.attempt) == ("queued", None, 0)
    link.hub.starts[OTHER] = rerun()
    _ticks(again, clock, 2)
    link.fits = {}
    _ticks(again, clock, 2)
    assert set(_lint_keys(link)) - first
    assert first.isdisjoint(_lint_keys(link)[len(first) :])


def test_a_rerun_of_a_check_whose_start_got_no_answer_keeps_its_key(tmp_path: Path) -> None:
    """The runner may run the check already: the start is repeated under its key, so no second VM runs it."""
    control, link, _github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    link.fail["check"] = [LinkDown("x")] * 20
    _ticks(control, clock, 3)
    (run,) = [run for run in control.heads[(REPO.lower(), 7)].runs if run.check.name == "lint"]
    assert (run.state, run.unsure) == ("queued", True)
    link.hub.starts[OTHER] = rerun()
    _ticks(control, clock, 3)
    del link.fail["check"]
    _ticks(control, clock, 3)
    assert (link.hub.ended[OTHER][0], run.state, run.attempt) == ("taken", "running", 0)
    assert len(set(_lint_keys(link))) == 1


@pytest.mark.parametrize("ended", [True, False])
def test_a_rerun_after_a_restart_knows_the_run_of_an_ordered_check(tmp_path: Path, ended: bool) -> None:
    """The ledger names the run, whether it ended (it runs again) or is still open (it goes on)."""
    if ended:
        _control, link, github, _before, _logs = _ended(tmp_path, "failed")
    else:
        control, link, github, before, _logs = _setup(tmp_path)
        link.hub.starts[START] = start(checks=("lint",))
        _ticks(control, before, 3)
    assert _lints(link) == 1
    link.hub.starts[OTHER] = rerun()
    again, _link, _github, clock, _more = _controller(tmp_path)
    again.link, again.github = link, github
    _ticks(again, clock, 4)
    assert link.hub.ended[OTHER][0] == "taken"
    assert len(set(_lint_keys(link))) == (2 if ended else 1)


def test_a_session_s_rerun_takes_the_way_of_a_member_s(tmp_path: Path) -> None:
    """The runner relays it in the list `session_reruns`, which a controller from before `_known_run` does not read."""
    control, link, _github, clock, _logs = _ended(tmp_path, "failed")
    link.by_session.add(OTHER)
    link.hub.starts[OTHER] = rerun()
    _ticks(control, clock, 4)
    assert (_lints(link), link.hub.ended[OTHER][0]) == (2, "taken")


@pytest.mark.parametrize("release", [True, False])
def test_a_rerun_counts_only_for_the_workgroup_that_bears_the_run(tmp_path: Path, release: bool) -> None:
    """The hub cannot tell whose a release is that no task it knows leads, the controller can: another workgroup's
    rerun starts nothing and says why, whether a release rule or the task that opened the pull request bears the
    run."""
    control, link, _github, clock, _logs = _ended(tmp_path, "failed")
    head = control.heads[(REPO.lower(), 7)]
    assert head.attribution is not None
    assert not head.attribution.release
    if release:
        head.attribution = replace(head.attribution, basis=RELEASE_BASIS)
    link.hub.starts[OTHER] = rerun(wg=THIRD)
    _ticks(control, clock, 3)
    assert (link.hub.ended[OTHER][:2], _lints(link)) == (("refused", "other_workgroup"), 1)
    link.hub.starts[FOURTH] = rerun(FOURTH, wg=head.attribution.owner.wg_id)
    _ticks(control, clock, 3)
    assert (link.hub.ended[FOURTH][0], _lints(link)) == ("taken", 2)


def test_the_ledger_keeps_a_pending_name_with_its_mark() -> None:
    entry = {"repo": REPO, "number": 7, "sha": SHA}
    for name in ("lint", "!lint", "+lint", "-lint", "-!lint", ALL_LIGHT):
        assert command_of({**entry, "names": [name]}) == (REPO.lower(), 7, SHA, (name,))
    for name in ("!", "!!lint", "++", "++lint", "!+lint", "+!lint", "-", "--lint", "-+lint", "-!"):
        assert command_of({**entry, "names": [name]}) is None
    for name in (FORMER_HEAVY, "*lint", "**lint"):  # what an older controller kept for heavy checks (ADR-4552)
        assert command_of({**entry, "names": [name]}) is None


def test_the_ledger_keeps_a_rerun_and_drops_one_that_does_not_fit() -> None:
    kept = StartIntent(REPO.lower(), 7, SHA, ("!lint",), member=True, wg=WG)
    assert start_intent_of(kept.entry(OTHER)) == (OTHER, kept)
    for broken in ({"wg": None}, {"wg": "x"}, {"names": ["!"]}, {"names": ["!!lint"]}):
        assert start_intent_of({**kept.entry(OTHER), **broken}) is None


def past_start(ident: str = OTHER, *, checks: tuple[str, ...] = ("lint",), wg: str = WG) -> dict[str, Any]:
    """An admin's start past the review rule, as the runner relays it (ADR-4463): with its workgroup, its age, which is
    none whenever the controller reads it, and for a controller from before the age the time the hub took it, by the
    wall clock of `_controller` the same moment."""
    return {**start(ident, checks=checks), "wg_id": wg, "created_at": "1970-01-12T13:46:40.000Z", "age_ms": 0}


def _unreviewed(
    tmp_path: Path, definition: bytes = DEFINITION
) -> tuple[Controller, StartsLink, Any, list[float], list[str]]:
    """A controller whose head has no Review 1: every check of it waits."""
    control, link, github, clock, logs = _setup(tmp_path, definition=definition)
    link.first[SHA] = link.first[NEW] = False
    _ticks(control, clock, 2)
    assert _started(link) == []
    return control, link, github, clock, logs


def _pass_over(control: Controller, link: StartsLink, clock: list[float], given: dict[str, Any]) -> tuple[Any, ...]:
    """The admin gives the start `given`; its end after three ticks."""
    link.hub.starts[given["id"]] = given
    link.past.add(given["id"])
    _ticks(control, clock, 3)
    return link.hub.ended[given["id"]][:2]


KEY = (REPO.lower(), 7)


def _release(
    *given: str,
    runs: dict[str, int] | None = None,
    sent: dict[str, int] | None = None,
    sha: str = SHA,
    wg: str = WG,
) -> Exemption:
    return Exemption(sha, wg, version_of(DEFINITION), set(given), dict(runs or {}), dict(sent or {}))


def _restarted(
    tmp_path: Path, link: StartsLink, github: Any, definition: bytes = DEFINITION
) -> tuple[Controller, list[float]]:
    """The controller started again beside the same runner and the same GitHub; the base may have changed meanwhile."""
    again, _link, _github, clock, _logs = _setup(tmp_path)
    again.link, again.github = link, github
    github.files["develop"] = definition
    return again, clock


def test_an_admins_start_past_the_review_rule_runs_the_checks_of_a_head_without_a_review_1(tmp_path: Path) -> None:
    """ADR-4463: without the start the head is held for its Review 1; the hub's confirmed one releases the checks it
    orders of exactly that head, and a newer head waits for its own Review 1 again.

    Red on the old state: the hold stood whoever ordered the start."""
    control, link, github, clock, logs = _unreviewed(tmp_path)
    link.hub.starts[START] = start()
    _ticks(control, clock, 3)
    assert (link.hub.ended[START][0], _started(link)) == ("taken", [])  # an ordinary start waits for the review
    assert _pass_over(control, link, clock, past_start(checks=("lint", "unit"))) == ("taken", None)
    _both_run(link)
    assert f"ci.review_passed_over number=7 sha={SHA[:12]} checks=2" in logs
    assert "ci.start number=7 checks=2" in logs
    github.open = [replace(github.open[0], head_sha=NEW)]
    _ticks(control, clock, 3)
    assert [found for found in _started(link) if found[1] == NEW] == []
    assert control.past_review == {}


def test_an_admins_start_releases_only_the_checks_it_orders(tmp_path: Path) -> None:
    """Red on `1472f7b7`: the one named check lifted the hold of every queued check of the head, for good. The other
    check waits for the Review 1; a session's later rerun of the released check waits for it as well; a new start of the
    admin releases it again, and the Review 1 that comes later releases the rest."""
    control, link, _github, clock, logs = _unreviewed(tmp_path)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    assert _started(link) == [(7, SHA, "lint")]
    assert f"ci.review_passed_over number=7 sha={SHA[:12]} checks=1" in logs
    link.finish("ck-000000000001", "failed")
    _ticks(control, clock, 2)
    link.hub.starts[THIRD], link.by_session = rerun(THIRD), {THIRD}
    _ticks(control, clock, 3)
    assert (link.hub.ended[THIRD][0], _started(link)) == ("taken", [(7, SHA, "lint")])
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _started(link) == [(7, SHA, "lint")] * 2
    link.first[SHA] = True
    _ticks(control, clock, 2)
    assert _started(link) == [*[(7, SHA, "lint")] * 2, (7, SHA, "unit")]


@pytest.mark.parametrize("when", ["before the run", "while it runs"])
def test_a_restart_ends_the_release_that_waits_and_follows_the_check_that_runs(tmp_path: Path, when: str) -> None:
    """A release that was not spent lives only in the memory of the controller: the ledger names it as ended, so nothing
    starts after the restart, the status of the check says why, and an admin starts it again. A check that began is
    followed by its ID, and nothing of its release is kept."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    if when == "before the run":
        link.fits = dict(NO_ROOM)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    kept = {"repo": KEY[0], "number": 7, "sha": SHA, "wg": WG, "version": version_of(DEFINITION)}
    waits = {**kept, "given": [], "runs": {}, "sent": {}, "ended": ["lint"]}
    assert _ledger(tmp_path).get("past_review") == ([waits] if when == "before the run" else None)
    again, clock = _restarted(tmp_path, link, github)
    link.fits = {}
    _ticks(again, clock, 4)
    assert again.past_review == {}
    assert len(_lint_keys(link)) == (0 if when == "before the run" else 1)
    if when == "before the run":
        assert _statuses(github, "agent/lint")[-1] == ("pending", f"{HELD}; {controller_module.RESTARTED}")
        assert _pass_over(again, link, clock, past_start(FOURTH)) == ("taken", None)
        assert _started(link) == [(7, SHA, "lint")]
        assert _statuses(github, "agent/lint")[-1] == ("pending", "running")


@pytest.mark.parametrize("when", ["before the write", "sent", "taken"])
def test_a_crash_at_the_start_of_a_released_check_never_gives_its_release_to_a_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Red on `4a52f00a` for `taken`: the runner had the released check, the controller died before it wrote that down,
    and a member's rerun after the restart took the release along to the next key, which started without the Review 1.

    - The controller dies before the write that spends the release: the restart ends the release, and nothing starts.
    - After the write and before the runner has it (`sent`): the runner says that nothing runs or ran under the key, so
      the release is lost and nothing starts (Review 2 of #4463: a second `check` of the key is never sent).
    - After the runner took and ended it (`taken`): the runner names that check, and the rerun's own key waits for the
      Review 1."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.fits = dict(NO_ROOM)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.fits = {}
    if when == "before the write":

        def dies() -> bool:
            raise Crash

        monkeypatch.setattr(control, "_save_ledger", dies)
    else:
        link.crash = when
    with pytest.raises(Crash):
        _ticks(control, clock, 1)
    link.crash, before = None, set(_lint_keys(link))
    assert len(before) == (1 if when == "taken" else 0)
    for check_id in link.keys.values():
        link.finish(check_id, "failed")
    control, clock = _restarted(tmp_path, link, github)
    link.fits = dict(NO_ROOM)
    link.hub.starts[THIRD] = rerun(THIRD)
    _ticks(control, clock, 3)
    assert link.hub.ended[THIRD][0] == "taken"
    link.fits = {}
    _ticks(control, clock, 5)
    if when == "sent":  # the lost run ended `error`: the next order queues the check again
        link.hub.starts[FOURTH] = rerun(FOURTH)
        _ticks(control, clock, 3)
        assert link.hub.ended[FOURTH][0] == "taken"
    assert len(_lint_keys(link)) == (1 if when == "taken" else 0)
    assert control.past_review == {}
    (run,) = [run for run in control.heads[KEY].runs if run.check.name == "lint"]
    assert (run.state, control.heads[KEY].held(run)) == ("queued", True)
    first = len(set(_lint_keys(link)))
    link.first[SHA] = True  # the Review 1 releases what still waits
    _ticks(control, clock, 3)
    assert len(set(_lint_keys(link))) == first + 1


def test_a_release_the_ledger_does_not_take_starts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red on `4a52f00a`: the check went to the runner although nothing durable said that its release is spent."""
    control, link, _github, clock, logs = _unreviewed(tmp_path)
    link.fits = dict(NO_ROOM)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    kept = _ledger(tmp_path)["past_review"]
    link.fits = {}
    with monkeypatch.context() as broken:
        broken.setattr(Controller, "ledger", property(lambda _self: tmp_path / "gone" / LEDGER))
        _ticks(control, clock, 3)
        assert _lints(link) == 0
        assert control.past_review == {KEY: _release(runs={"lint": 0})}
    assert _ledger(tmp_path)["past_review"] == kept
    _ticks(control, clock, 2)
    assert (_lints(link), control.past_review) == (1, {})
    assert "past_review" not in _ledger(tmp_path)
    assert not any("ledger_invalid" in line for line in logs)


@pytest.mark.parametrize("ended", [True, False], ids=["ended there", "still runs"])
@pytest.mark.parametrize("restart", [True, False])
def test_a_released_start_without_an_answer_is_only_asked_for_under_its_key(
    tmp_path: Path, ended: bool, restart: bool
) -> None:
    """The reconcile of the same start: the answer was lost, so the runner is asked which check it has under the key
    (`joined`), also after a restart, and the check itself is sent once. A member's rerun meanwhile gets no release."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.lose_check = True
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    assert control.past_review == {KEY: _release(sent={"lint": 0})}
    if ended:
        link.finish(next(iter(link.keys.values())), "failed")
    link.hub.starts[THIRD] = rerun(THIRD)
    if restart:
        control, clock = _restarted(tmp_path, link, github)
    _ticks(control, clock, 3)
    assert control.past_review == {KEY: _release(sent={"lint": 0})}
    link.lose_check = False
    _ticks(control, clock, 5)
    assert (len(link.keys), len(_lint_keys(link)), control.past_review) == (1, 1, {})
    assert {body["key"] for body in link.ops("joined")} == set(link.keys)


@pytest.mark.parametrize("restart", ["after the end", "before the end"])
@pytest.mark.parametrize(("state", "again_by"), [("passed", "rerun"), ("failed", "rerun"), ("cancelled", "start")])
def test_a_restart_never_gives_a_finished_release_to_a_later_order(
    tmp_path: Path, state: str, again_by: str, restart: str
) -> None:
    """Red on `3b4637d6`: the ledger kept the finished check's name, and the restarted controller made the run of a
    member's later order in `_new_run`, which never dropped it, so it started without the Review 1. An admin's new start
    releases that waiting run, and the Review 1 would as well."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    if restart == "after the end":
        link.finish("ck-000000000001", state)
        _ticks(control, clock, 2)
    control, clock = _restarted(tmp_path, link, github)
    if restart == "before the end":
        _ticks(control, clock, 2)
        link.finish("ck-000000000001", state)
    _ticks(control, clock, 2)
    link.hub.starts[THIRD] = rerun(THIRD) if again_by == "rerun" else start(THIRD, checks=("lint",))
    _ticks(control, clock, 5)
    assert (link.hub.ended[THIRD][0], _lints(link)) == ("taken", 1)
    (run,) = [run for run in control.heads[KEY].runs if run.check.name == "lint"]
    assert (run.state, control.heads[KEY].held(run)) == ("queued", True)
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _lints(link) == 2


@pytest.mark.parametrize("when", ["the check waits", "the answer was lost"])
def test_a_definition_changed_during_a_restart_ends_the_release(tmp_path: Path, when: str) -> None:
    """Red on `3b4637d6`: the exempt name released the check another definition of the base gives the same name. The
    admin's start was judged with the old definition, so nothing of the new one runs without the Review 1."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    if when == "the check waits":
        link.fits = dict(NO_ROOM)
        assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    else:
        link.hub.starts[OTHER], link.past, link.lose = past_start(), {OTHER}, 1
        _ticks(control, clock, 1)
        assert control.start_intents[OTHER].version == version_of(DEFINITION)
    assert _started(link) == []
    changed = DEFINITION.replace(b'"unit"', b'"unit-new"')
    control, clock = _restarted(tmp_path, link, github, changed)
    link.fits = {}
    _ticks(control, clock, 5)
    assert link.hub.ended[OTHER][0] == "taken"
    assert (_started(link), control.past_review) == ([], {})
    link.first[SHA] = True
    _ticks(control, clock, 3)
    assert {name for _number, _sha, name in _started(link)} == {"lint", "unit-new"}


def test_a_pull_request_closed_during_a_restart_takes_the_release_along(tmp_path: Path) -> None:
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.fits = dict(NO_ROOM)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    control, clock = _restarted(tmp_path, link, github)
    opened, github.open, link.fits = github.open, [], {}
    _ticks(control, clock, 2)
    github.open = opened
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 4)
    assert (link.hub.ended[THIRD][0], _started(link), control.past_review) == ("taken", [], {})


@pytest.mark.parametrize("restart", [False, True])
def test_the_hub_s_retry_of_a_released_run_waits_for_the_review_1(tmp_path: Path, restart: bool) -> None:
    """Red on `4a52f00a`: the release moved to the retry's key. It started one check once; its repetition waits for the
    Review 1, or for a new start of the admin."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.schedule = {"attempts": 3, "backoff_s": [30], "reasons": ["runner_restarted"]}
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.finish("ck-000000000001", "error", reason="runner_restarted")
    _ticks(control, clock, 1)
    if restart:
        control, clock = _restarted(tmp_path, link, github)
    _ticks(control, clock, 6)
    assert (len(set(_lint_keys(link))), control.past_review) == (1, {})
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    _ticks(control, clock, 2)
    assert (len(set(_lint_keys(link))), control.past_review) == (2, {})


def test_an_admins_start_counts_only_for_the_workgroup_that_bears_the_run(tmp_path: Path) -> None:
    """Red on `1472f7b7`: a controller that serves several workgroups took the start of any of them."""
    control, link, _github, clock, _logs = _unreviewed(tmp_path)
    assert _pass_over(control, link, clock, past_start(wg=THIRD)) == ("refused", "other_workgroup")
    assert (_started(link), control.past_review) == ([], {})
    # also one of the ledger: the head went to a task of another workgroup since
    control.past_review[KEY] = _release("lint", runs={"unit": 0}, wg=THIRD)
    _ticks(control, clock, 2)
    assert _started(link) == []
    # the start of the workgroup that bears the run replaces it
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _started(link) == [(7, SHA, "lint")]


def test_a_release_an_older_controller_kept_for_a_heavy_check_starts_nothing(tmp_path: Path) -> None:
    """The base has heavy checks alone: the ledger's release and its order name one of them, and none runs (ADR-4552),
    neither on them nor on the Review 1."""
    control, link, _github, clock, _logs = _unreviewed(tmp_path, HEAVY_DEFINITION)
    control.past_review[KEY] = replace(_release("lint", runs={"unit": 0}), version=version_of(HEAVY_DEFINITION))
    control.pending[KEY] = (SHA, {"lint"})
    _ticks(control, clock, 3)
    link.first[SHA] = True
    _ticks(control, clock, 3)
    assert (_started(link), control.pending) == ([], {})


def test_an_admins_start_waits_while_nobody_bears_the_run(tmp_path: Path) -> None:
    """The refusal is final, so a head whose owner is not known yet refuses nothing."""
    control, _link, _github, _clock, _logs = _unreviewed(tmp_path)
    given = StartIntent(*KEY, SHA, ("lint",), member=True, wg=WG, past=True)
    head = control.heads[KEY]
    assert control._start_judged(given) == "taken"
    head.attribution = None
    assert control._start_judged(given) is None
    control.past_review[KEY] = _release("lint")
    assert control._exempt(head) is None
    assert control.past_review == {KEY: _release("lint")}


def test_the_admin_s_starts_that_wait_for_one_check_are_one_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second start waited for the next poll when the check started: that start, which the runner refused, spent the
    release of both. Only a start the admin gives afterwards runs the check."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    github.open = [Pull(8, NEW, "develop"), Pull(7, SHA, "develop")]
    link.fits = dict(NO_ROOM)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.hub.starts[THIRD] = past_start(THIRD)
    link.past.add(THIRD)
    link.fail["check"] = [LinkRefused("vm_failed")]
    _tick_between(monkeypatch, control, link)
    _ticks(control, clock, 5)
    assert link.hub.ended[THIRD][0] == "taken"
    assert (len(_lint_keys(link)), control.past_review) == (1, {})
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert len(set(_lint_keys(link))) == len(_lint_keys(link)) == 2  # the refused one and the one that runs
    assert control.past_review == {}


def _waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ordered: bool
) -> tuple[Controller, StartsLink, Any, list[float]]:
    """`lint` waits for the Review 1 already - by itself, or `ordered` by a member's start as well - on the last
    of three open pull requests, and the ticks run in the order of the service: one comes after the first pull
    request of each poll, before the poll applies the orders of this one."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    github.open = [Pull(9, "9" * 40, "develop"), Pull(8, NEW, "develop"), *github.open]
    link.first["9" * 40] = False
    if ordered:
        link.hub.starts[START] = start(checks=("lint",))
    monkeypatch.setitem(TICK_ORDER, "production", True)
    _ticks(control, clock, 3)
    (run,) = [run for run in control.heads[KEY].runs if run.check.name == "lint"]
    assert (run.state, control.heads[KEY].held(run), _started(link)) == ("queued", True, [])
    return control, link, github, clock


WAITING = {"by itself": False, "ordered before": True}


@pytest.mark.parametrize("names", [("lint",), ("lint", "unit")], ids=["one", "both"])
@pytest.mark.parametrize("kind", list(WAITING))
def test_an_admins_start_releases_a_check_that_waits_already_whatever_tick_comes_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, names: tuple[str, ...]
) -> None:
    """Review 1 of #4463, red on `9fa28bff`: the tick before the poll reached the pull request marked the order as
    fulfilled, which ended the release before it was read; the start was `taken` and the check never began, also not
    by a second start. It begins once: a member's rerun of the served check waits for the Review 1."""
    control, link, _github, clock = _waiting(tmp_path, monkeypatch, WAITING[kind])
    assert _pass_over(control, link, clock, past_start(checks=names)) == ("taken", None)
    for check_id in list(link.keys.values()):
        link.finish(check_id, "failed")
    _ticks(control, clock, 3)
    begun = [name for _number, _sha, name in _started(link)]
    assert sorted(begun) == sorted(names)
    assert {number for number, _sha, _name in _started(link)} == {7}
    for check_id in list(link.keys.values()):
        link.finish(check_id, "failed")
    _ticks(control, clock, 2)
    assert (control.past_review, control.pending) == ({}, {})
    link.hub.starts[THIRD] = rerun(THIRD)
    _ticks(control, clock, 4)
    assert (link.hub.ended[THIRD][0], _lints(link)) == ("taken", 1)
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _lints(link) == 2


@pytest.mark.parametrize("kind", list(WAITING))
def test_a_release_a_tick_could_not_spend_waits_for_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The ledger is not written on the tick that would start the waiting check: nothing begins, and the release stays
    with the run and is spent once."""
    control, link, _github, clock = _waiting(tmp_path, monkeypatch, WAITING[kind])
    save = control._save_ledger

    def fails() -> bool:
        return save() if not any(found.sent for found in control.past_review.values()) else False

    with monkeypatch.context() as broken:
        broken.setattr(control, "_save_ledger", fails)
        assert _pass_over(control, link, clock, past_start()) == ("taken", None)
        assert _started(link) == []
        assert {key: found.runs for key, found in control.past_review.items()} == {KEY: {"lint": 0}}
    _ticks(control, clock, 3)
    assert (_started(link), control.past_review) == ([(7, SHA, "lint")], {})


@pytest.mark.parametrize("kind", list(WAITING))
def test_a_start_of_another_workgroup_releases_no_waiting_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    control, link, _github, clock = _waiting(tmp_path, monkeypatch, WAITING[kind])
    assert _pass_over(control, link, clock, past_start(wg=THIRD)) == ("refused", "other_workgroup")
    assert (_started(link), control.past_review) == ([], {})


@pytest.mark.parametrize("lost", [False, True], ids=["confirmed", "answer lost"])
def test_an_admins_start_releases_the_retry_that_waits_when_it_comes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost: bool
) -> None:
    """The released check ends by a fault of the platform on the tick between the admin's new start and the poll that
    applies it, and the hub's schedule queues it again: that run is the one the new start asked for, so it takes the
    release along, once; also when the hub's answer to the start's end was lost."""
    control, link, _github, clock = _waiting(tmp_path, monkeypatch, ordered=False)
    link.schedule = {"attempts": 3, "backoff_s": [30], "reasons": ["runner_restarted"]}
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    assert _lints(link) == 1
    link.finish(next(iter(link.keys.values())), "error", reason="runner_restarted")
    link.lose = int(lost)
    assert _pass_over(control, link, clock, past_start(THIRD)) == ("taken", None)
    _ticks(control, clock, 4)
    assert (len(set(_lint_keys(link))), len(_lint_keys(link)), control.past_review) == (2, 2, {})
    link.finish(link.keys[_lint_keys(link)[-1]], "error", reason="runner_restarted")
    _ticks(control, clock, 6)
    assert len(_lint_keys(link)) == 2  # the next retry waits for the Review 1 again


def test_a_start_the_runner_refuses_spends_its_release(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _unreviewed(tmp_path)
    link.fail["check"] = [LinkRefused("vm_failed")]
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    _ticks(control, clock, 2)
    assert control.past_review == {}
    before = len(_lint_keys(link))
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 3)
    assert (link.hub.ended[THIRD][0], len(_lint_keys(link))) == ("taken", before)


def test_a_check_that_ran_already_is_not_released_for_later_orders(tmp_path: Path) -> None:
    """The start names a check that passed, so nothing runs again; the release does not wait for somebody else's
    order."""
    control, link, _github, clock, _logs = _unreviewed(tmp_path)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.finish("ck-000000000001")
    _ticks(control, clock, 2)
    assert _pass_over(control, link, clock, past_start(THIRD)) == ("taken", None)
    assert control.past_review == {}
    link.hub.starts[FOURTH] = rerun(FOURTH)
    _ticks(control, clock, 3)
    assert (link.hub.ended[FOURTH][0], _lints(link)) == ("taken", 1)


@pytest.mark.parametrize("how", ["closed", "changed definition"])
def test_a_head_that_ends_drops_what_no_waiting_order_needs(tmp_path: Path, how: str) -> None:
    """A pull request that is closed and opened again at the same head, or whose base changed its checks, starts none
    without the Review 1 on the old release."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    if how == "closed":
        opened, github.open = github.open, []
        _ticks(control, clock, 2)
        github.open = opened
    else:
        github.files["develop"] = DEFINITION.replace(b'"unit"', b'"unit-new"')
    _ticks(control, clock, 3)
    assert (control.past_review, _started(link)) == ({}, [(7, SHA, "lint")])


def test_a_head_that_ends_drops_the_release_of_a_waiting_order_too(tmp_path: Path) -> None:
    """The order may start the check again once the pull request is back, and then it waits for the Review 1."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    control.past_review[KEY] = _release("lint", runs={"unit": 0})
    control.pending[KEY] = (SHA, {"lint"})
    opened, github.open = github.open, []
    _ticks(control, clock, 2)
    assert control.past_review == {}
    github.open = opened
    _ticks(control, clock, 3)
    assert _started(link) == []


def test_two_starts_of_the_admin_add_up_and_the_oldest_release_is_dropped_past_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    control, _link, _github, _clock, _logs = _unreviewed(tmp_path)
    for names, served in ((("lint",), ()), (("lint", "unit"), ("lint",))):
        given = StartIntent(*KEY, SHA, names, member=True, wg=WG, past=True, served=served)
        control._pass_over(KEY, given, WG, version_of(DEFINITION))
    assert control.past_review == {KEY: _release("lint", "unit")}
    monkeypatch.setattr(controller_module, "ORDERS_SEEN_MAX", 1)
    other = StartIntent(KEY[0], 8, NEW, ("unit",), member=True, wg=WG, past=True)
    control._pass_over((KEY[0], 8), other, WG, version_of(DEFINITION))
    assert control.past_review == {(KEY[0], 8): _release("unit", sha=NEW)}


KEPT_FIELDS = ("repo", "sha", "wg", "version", "given", "runs", "sent", "ended")


def test_the_ledger_keeps_what_was_spent_and_drops_an_entry_that_does_not_fit() -> None:
    """What still waited is named as over, also where an older controller wrote it as `given` and `runs`, and beside the
    "every heavy check" one from before ADR-4552 kept, which costs the light ones nothing."""
    kept = _release("lint", runs={"unit": 0, "lint": 2}, sent={"unit": 1})
    spent, waited = _release(sent={"unit": 1}), {"lint", "unit"}
    entry = json.loads(json.dumps(kept.entry(KEY)))
    assert (entry["given"], entry["runs"]) == ([], {})
    assert exemption_of(entry) == (KEY, spent, waited)
    assert exemption_of({**entry, "ended": [FORMER_HEAVY, *entry["ended"]]}) == (KEY, spent, waited)
    older = {**entry, "given": ["lint", FORMER_HEAVY], "runs": {"unit": 0, "lint": 2}}
    del older["ended"]
    assert exemption_of(older) == (KEY, spent, waited)
    changes: list[dict[str, Any]] = [{name: None} for name in KEPT_FIELDS]
    changes += [{"wg": "x"}, {"version": "x"}, {"given": ["!lint"]}, {"given": [ALL_LIGHT]}, {"ended": ["!lint"]}]
    odd: tuple[object, ...] = (["lint"], {"-lint": 0}, {"lint": -1}, {"lint": "0"}, {"lint": True})
    changes += [{name: found} for name in ("runs", "sent") for found in odd]
    for broken in changes:
        assert exemption_of({**entry, **broken}) is None
    assert exemption_of([KEY[0], 7, SHA]) is None  # the form of the ledger before the checks and the workgroup


@pytest.mark.parametrize("end", [None, "taken", PULL_LEFT])
def test_the_ledger_never_says_that_an_admins_start_is_live(end: str | None) -> None:
    """The one rule of `StartIntent`: whatever the controller asked, and whatever an older one wrote, the entry reads
    as revoked, and an older controller finds the end `pull_request_left` in it, which it asks and nothing more."""
    live = StartIntent(*KEY, SHA, ("lint",), end, member=True, wg=WG, past=True, version=version_of(MIXED), since=5.0)
    revoked = StartIntent(*KEY, SHA, ("lint",), PULL_LEFT, member=True, wg=WG, past=True, poll_only=True)
    entry = json.loads(json.dumps(live.entry(OTHER)))
    assert (entry["end"], start_intent_of(entry)) == (PULL_LEFT, (OTHER, revoked))
    older = {**entry, "version": version_of(MIXED), "seen": True}
    del older["end"]
    for form in (older, {**older, "end": "taken"}, {**older, "since": 7.0}):
        assert start_intent_of(form) == (OTHER, revoked)
    for broken in ({"wg": None}, {"names": ["!lint"]}):
        assert start_intent_of({**entry, **broken}) is None


def test_the_review_1_after_an_admins_start_still_starts_the_gate(tmp_path: Path) -> None:
    """Where the comments decide, the GitHub gate starts the light checks once the Review 1 comment is there. Red on
    `1472f7b7`: the admin's start counted as the head's review, so the comment was never looked for."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    assert (_started(link), github.gates) == ([(7, SHA, "lint")], [])
    link.first[SHA] = True
    _ticks(control, clock, 3)
    assert github.gates == [(7, "develop")]


@pytest.mark.parametrize("how", ["ordinary", "past review", "rerun"])
def test_every_start_outside_the_core_repositories_counts_only_for_the_workgroup_that_bears_the_run(
    tmp_path: Path, how: str
) -> None:
    """Red on `4a52f00a` for an ordinary start: it named no workgroup, so one a writer of another workgroup ordered ran
    on the account of the session that had created the pull request. Both directions: the other workgroup's start is
    refused with its reason, the one of the workgroup that bears the run starts the check."""
    if how == "rerun":
        control, link, _github, clock, _logs = _ended(tmp_path, "failed")
    elif how == "past review":
        control, link, _github, clock, _logs = _unreviewed(tmp_path)
    else:
        control, link, _github, clock, _logs = _followed(tmp_path)
    before = _lints(link)
    for ident, wg in ((THIRD, OTHER), (FOURTH, WG)):
        made = {"ordinary": outside_start, "past review": past_start, "rerun": rerun}[how]
        link.hub.starts[ident] = made(ident, wg=wg)
        {"ordinary": link.beyond, "past review": link.past}.get(how, set()).add(ident)
        _ticks(control, clock, 4)
        if wg != WG:
            assert (link.hub.ended[ident][:2], _lints(link)) == (("refused", "other_workgroup"), before)
    assert (link.hub.ended[FOURTH][:2], _lints(link)) == (("taken", None), before + 1)
    assert control.bearers == {KEY: (SHA, {"lint": WG})}


def test_a_start_outside_the_core_repositories_waits_while_nobody_bears_the_run(tmp_path: Path) -> None:
    control, _link, _github, _clock, _logs = _followed(tmp_path)
    given = StartIntent(*KEY, SHA, ("lint",), member=True, wg=THIRD)
    head = control.heads[KEY]
    assert control._start_judged(given) == "other_workgroup"
    head.attribution = None
    assert control._start_judged(given) is None


def test_a_taken_start_never_goes_to_another_workgroup_after_a_restart(tmp_path: Path) -> None:
    """The ledger keeps the workgroup a head was started for. A head that is attributed anew to another one after the
    restart starts nothing that was ordered, until a start of that workgroup."""
    control, link, github, clock, _logs = _followed(tmp_path)
    link.fits = dict(NO_ROOM)
    link.hub.starts[START], link.beyond = outside_start(), {START}
    _ticks(control, clock, 3)
    assert link.hub.ended[START][0] == "taken"
    assert _ledger(tmp_path)["bearers"] == [[*KEY, SHA, [["lint", WG]]]]
    github.open = [Pull(7, SHA, "develop")]  # the poll follows it without an order of its own
    again, clock = _restarted(tmp_path, link, github)
    assert again.bearers == {}
    _ticks(again, clock, 1)
    assert again.bearers == {KEY: (SHA, {"lint": WG})}
    again.bearers[KEY] = (SHA, {"lint": THIRD})
    link.fits = {}
    _ticks(again, clock, 3)
    assert _lints(link) == 0
    link.hub.starts[FOURTH] = outside_start(FOURTH)
    link.beyond.add(FOURTH)
    _ticks(again, clock, 3)
    assert (link.hub.ended[FOURTH][0], _lints(link)) == ("taken", 1)


def test_a_check_an_older_controller_queued_without_a_workgroup_waits_for_a_new_start(tmp_path: Path) -> None:
    """Review 2 of #5085, a security defect: the older controller had taken a start outside the core repositories
    without its workgroup and queued the check. After the update its order was dropped, but the queued check came back
    with its head and started for whichever workgroup bore the run. It is borne by nobody now and waits, the ledger
    keeps that over a further restart, and a new start of the workgroup that bears the run starts it once."""
    # the other check is heavy here, so the head once followed has no check of its own that needs the code
    lint_alone = DEFINITION.replace(b'"unit", "kind": "light"', b'"unit", "kind": "heavy"')
    assert lint_alone != DEFINITION
    control, link, github, clock, _logs = _setup(tmp_path)
    github.files["develop"], link.first[SHA] = lint_alone, True
    _follow(control, link, clock)
    link.fits = dict(NO_ROOM)
    link.hub.starts[START], link.beyond = outside_start(), {START}
    _ticks(control, clock, 3)
    assert (link.hub.ended[START][0], _lints(link)) == ("taken", 0)
    ledger = _ledger(tmp_path)
    assert [entry["orders"] for entry in ledger["poll_only"]] == [["lint"]]
    older = {key: value for key, value in ledger.items() if key != "bearers"}
    marks = ledger["poll_only"]
    older["poll_only"] = [{key: value for key, value in entry.items() if key != "scoped"} for entry in marks]
    (tmp_path / "spool" / LEDGER).write_text(json.dumps(older), encoding="utf-8")
    github.open = [Pull(7, SHA, "develop")]  # the poll follows it without an order of its own
    link.fits = {}
    fetched = len(github.archives)
    for _start in range(2):
        again, clock = _restarted(tmp_path, link, github, lint_alone)
        _ticks(again, clock, 4)
        assert again.bearers == {KEY: (SHA, {"lint": NOBODY})}
        # nothing is fetched for a check that starts nowhere (KONZEPT E-93), from the first tick after each restart
        assert (len(github.archives), _lints(link)) == (fetched, 0)
    # it says why it waits
    [run] = [run for run in again.heads[KEY].runs if run.check.name == "lint"]
    assert run.waiting is not None
    assert (run.waiting[0], run.waiting[1].split(" since ")[0]) == (
        "owner",
        "its start named no workgroup: start the check again",
    )
    _ticks(again, clock, 4)
    assert (len(github.archives), _lints(link)) == (fetched, 0)
    # Review 2 of #5443: also while nobody is known to bear the head, where only the marker holds the fetch
    head = again.heads[KEY]
    bearer, head.attribution = head.attribution, None
    assert bearer is not None
    assert head.archive is None
    assert asyncio.run(again._fetched(head, []))
    assert (head.archive, len(github.archives)) == (None, fetched)
    head.attribution = bearer
    # and a newer order of every light check for another workgroup is what the wait names then
    again.bearers[KEY] = (SHA, {"lint": NOBODY, ALL_LIGHT: THIRD})
    run.waiting, run.wait_at = None, None
    assert again._borne_by_another(head, run)
    [told] = [queued.waiting for queued in head.runs if queued.check.name == "lint"]
    assert told is not None
    assert told[1].split(" since ")[0] == "it was started for another workgroup than the one that bears the run now"
    again.bearers[KEY] = (SHA, {"lint": NOBODY})
    run.waiting, run.wait_at = None, None
    link.hub.starts[FOURTH] = outside_start(FOURTH)
    link.beyond.add(FOURTH)
    _ticks(again, clock, 4)
    assert (link.hub.ended[FOURTH][0], _lints(link)) == ("taken", 1)
    assert again.bearers == {KEY: (SHA, {"lint": WG})}


def test_the_check_without_a_workgroup_is_the_oldest_order_and_takes_the_place_of_its_own_none(tmp_path: Path) -> None:
    """Review 1 of #5414. A name `bearers` does not hold was ordered before all it keeps: it stands first, so a later
    order of every light check without a workgroup still lifts it, where the marker put last held the check. A None the
    older controller wrote for the unscoped check itself, beside another check's workgroup, becomes the marker in its
    place, where it was read as lifted and the check started. The entry of another head is left alone (Review 2)."""
    control, _link, _github, _clock, _logs = _followed(tmp_path)
    head = control.heads[KEY]
    [lint] = [check for check in head.checks if check.name == "lint"]
    control.bearers[KEY] = (SHA, {"unit": WG, ALL_LIGHT: None})
    control._bear_nobody(KEY, SHA, {"lint"})
    assert list(control.bearers[KEY][1].items()) == [("lint", NOBODY), ("unit", WG), (ALL_LIGHT, None)]
    assert not control._bearer_changed(head, lint)
    control.bearers[KEY] = (SHA, {"unit": WG, "lint": None})
    control._bear_nobody(KEY, SHA, {"lint"})
    assert list(control.bearers[KEY][1].items()) == [("unit", WG), ("lint", NOBODY)]
    assert control._bearer_changed(head, lint)
    # an ordinary start of the check after an unscoped order to run it again leaves that order's mark in
    # `PollOnly.orders` and writes None: that None lifts, and the check starts as it did before
    control.bearers[KEY] = (SHA, {"unit": WG, "lint": None})
    control._bear_nobody(KEY, SHA, {AGAIN + "lint"})
    assert list(control.bearers[KEY][1].items()) == [("unit", WG), ("lint", None)]
    assert not control._bearer_changed(head, lint)
    control.bearers[KEY] = (SHA, {"unit": WG})
    control._bear_nobody(KEY, SHA, {AGAIN + "lint"})
    assert list(control.bearers[KEY][1].items()) == [("lint", NOBODY), ("unit", WG)]
    other = "b" * 40
    control.bearers[KEY] = (other, {"lint": WG})
    control._bear_nobody(KEY, SHA, {"lint"})
    assert control.bearers[KEY] == (other, {"lint": WG})


OLDER: dict[str, Any] = {"repo": REPO.lower(), "number": 7, "sha": SHA, "names": ["lint"], "member": True}
"""A start of ADR-4463 as the ledger of a controller from before the hub's word `outside` kept an admin's: without its
workgroup, whatever repository it was of."""


def _older(ident: str, **more: Any) -> StartIntent:
    found = start_intent_of({**OLDER, "id": ident, "poll_only": True, **more})
    assert found is not None
    assert found[1].unplaced
    return found[1]


@pytest.mark.parametrize("asked", [None, "taken"], ids=["not asked yet", "taken asked"])
@pytest.mark.parametrize("outside", [None, True], ids=["a hub without the word", "outside"])
def test_a_start_an_older_ledger_kept_without_its_workgroup_counts_for_the_one_the_hub_names(
    tmp_path: Path, asked: str | None, outside: bool | None
) -> None:
    """Review 1 of #4503, a security defect: the older controller took an admin's start outside the core repositories
    for one whose workgroup the hub had judged and wrote it without one. After the upgrade the note stood, the list was
    not read for it again, and the start ran for whichever workgroup bore the run. Both directions, as for a new one."""
    control, link, _github, clock, _logs = _followed(tmp_path)
    before = _lints(link)
    marks: dict[str, Any] = {"by_admin": True} if outside is None else {"outside": True}  # never both (ADR-4463)
    for ident, wg in ((THIRD, OTHER), (FOURTH, WG)):
        control.start_intents[ident] = _older(ident, **({} if asked is None else {"end": asked}))
        link.hub.starts[ident] = outside_start(ident, wg=wg, **marks)
        link.beyond.add(ident)
        _ticks(control, clock, 4)
        if wg != WG:
            assert (link.hub.ended[ident][:2], _lints(link)) == (("refused", "other_workgroup"), before)
    assert (link.hub.ended[FOURTH][:2], _lints(link)) == (("taken", None), before + 1)
    assert control.bearers == {KEY: (SHA, {"lint": WG})}


def test_a_start_placed_after_the_update_orders_no_check_that_began_for_it_already(tmp_path: Path) -> None:
    """Review 2 of #5085: the older controller asked `taken`, the check began for the start (`StartIntent.served`) and
    the answer was lost. Placing the start in the workgroup the hub names emptied that note with the end, so the
    confirmed start ordered the check a second time. The note stays, and the start is confirmed without a new run."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.fits = dict(NO_ROOM)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    link.lose = 1
    _ticks(control, clock, 1)
    intent = control.start_intents[THIRD]
    assert intent.end == "taken"
    link.fits = {}
    for _ in range(2):
        _tick(control, poll=False)
        clock[0] += 10.0
    assert intent.served == ("lint",)
    _end_lint(link, "cancelled")
    _tick(control, poll=False)
    # as the older controller kept it: of ADR-4463 and without its workgroup, and the hub recorded no end of it
    intent.poll_only = True
    assert intent.unplaced
    link.hub.ended.pop(THIRD, None)
    link.hub.starts[THIRD], link.beyond = outside_start(THIRD, wg=WG, by_admin=True), {THIRD}
    _ticks(control, clock, 5)
    assert THIRD not in control.start_intents
    assert (link.hub.ended[THIRD][:2], _lints(link)) == (("taken", None), 1)


def test_a_start_an_older_ledger_kept_without_its_workgroup_is_left_out_when_the_hub_names_none(
    tmp_path: Path,
) -> None:
    control, link, _github, clock, _logs = _followed(tmp_path)
    before = _lints(link)
    control.start_intents[THIRD] = _older(THIRD)
    link.hub.starts[THIRD], link.beyond = {**start(THIRD, checks=("lint",)), "by_admin": True}, {THIRD}
    _ticks(control, clock, 4)
    assert (THIRD in control.start_intents, THIRD in link.hub.ended, _lints(link)) == (False, False, before)


def test_an_admins_start_of_a_core_repository_an_older_ledger_kept_goes_on(tmp_path: Path) -> None:
    """The hub says `outside` false: it judged the workgroup itself, and the ledger says so from then on (`core`)."""
    control, link, _github, clock, _logs = _followed(tmp_path)
    before = _lints(link)
    control.start_intents[THIRD] = _older(THIRD)
    link.hub.starts[THIRD], link.beyond = outside_start(THIRD, wg=OTHER, by_admin=True, outside=False), {THIRD}
    _tick(control)
    kept = control.start_intents.get(THIRD)
    assert kept is None or (kept.core and start_intent_of(kept.entry(THIRD)) == (THIRD, kept))
    _ticks(control, clock, 4)
    assert (link.hub.ended[THIRD][:2], _lints(link)) == (("taken", None), before + 1)


def test_a_taken_start_without_its_workgroup_that_the_hub_no_longer_lists_starts_nothing(tmp_path: Path) -> None:
    """The older controller asked `taken`, the hub recorded it, and the answer was lost: the hub's answer to the repeat
    names no workgroup, so nothing says for whom the check may run. It starts nothing; a new start runs the check."""
    control, link, _github, clock, logs = _followed(tmp_path)
    before = _lints(link)
    control.start_intents[THIRD] = _older(THIRD, end="taken")
    link.hub.starts[THIRD], link.beyond = outside_start(THIRD, wg=OTHER, by_admin=True), {THIRD}
    link.hub.ended[THIRD] = ("taken", None, link.device)
    _ticks(control, clock, 4)
    assert (THIRD in control.start_intents, control.pending, _lints(link)) == (False, {}, before)
    assert "ci.start_dropped number=7 reason=workgroup_unknown" in logs
    link.hub.starts[FOURTH] = outside_start(FOURTH)
    link.beyond.add(FOURTH)
    _ticks(control, clock, 4)
    assert (link.hub.ended[FOURTH][:2], _lints(link)) == (("taken", None), before + 1)


def test_a_start_outside_the_core_repositories_without_a_workgroup_is_left_out(tmp_path: Path) -> None:
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START], link.beyond = start(checks=("lint",)), {START}
    _ticks(control, clock, 3)
    assert (control.start_intents, link.ops("start_end"), _started(link)) == ({}, [], [])


def test_the_ledger_keeps_a_start_with_its_workgroup() -> None:
    kept = StartIntent(*KEY, SHA, ("lint",), member=True, wg=WG)
    assert start_intent_of(kept.entry(OTHER)) == (OTHER, kept)
    assert start_intent_of({**kept.entry(OTHER), "wg": "x"}) is None


def test_a_start_of_one_check_never_releases_another_workgroups_order_of_a_second(tmp_path: Path) -> None:
    """Security defect of the earlier attempt: the ledger kept one workgroup per pull request. Workgroup `WG` ordered
    `lint`, the head was attributed to `THIRD` since, and `THIRD`'s start of `unit` set the pull request's workgroup, so
    `lint`, which `THIRD` never ordered, ran on its account."""
    control, link, _github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    link.first[SHA] = True
    link.fits = dict(NO_ROOM)
    link.hub.starts[START], link.beyond = outside_start(), {START}
    _ticks(control, clock, 3)
    assert control.bearers == {KEY: (SHA, {"lint": WG})}
    head = control.heads[KEY]
    assert head.attribution is not None
    owner = replace(head.attribution.owner, wg_id=THIRD)
    head.attribution = replace(head.attribution, owner=owner)
    control._bear(KEY, SHA, ("unit",), THIRD)
    lint, unit = (next(check for check in head.checks if check.name == name) for name in ("lint", "unit"))
    assert (control._bearer_changed(head, lint), control._bearer_changed(head, unit)) == (True, False)
    link.fits = {}
    _ticks(control, clock, 3)
    assert "lint" not in {name for _number, _sha, name in _started(link)}
    control._bear(KEY, SHA, ("!lint",), THIRD)  # its own order of the check releases it
    _ticks(control, clock, 3)
    assert _lints(link) == 1


def test_the_newest_order_of_a_check_names_its_workgroup(tmp_path: Path) -> None:
    control, _link, _github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    _ticks(control, clock, 2)
    head = control.heads[KEY]
    lint = next(check for check in head.checks if check.name == "lint")
    control._bear(KEY, SHA, (), None)  # a comment alone keeps nothing
    assert control.bearers == {}
    control._bear(KEY, SHA, ("lint",), THIRD)
    assert control._bearer_changed(head, lint)
    control._bear(KEY, SHA, (ALL_LIGHT,), WG)  # a later order of every light check
    assert not control._bearer_changed(head, lint)
    control._bear(KEY, SHA, ("lint",), THIRD)
    control._bear(KEY, SHA, ("lint",), None)  # a person's comment
    assert not control._bearer_changed(head, lint)
    control._bear(KEY, NEW, ("lint",), WG)  # another head starts anew
    assert control.bearers == {KEY: (NEW, {"lint": WG})}
    assert not control._bearer_changed(head, lint)
    kept = [
        [*KEY, SHA, [["lint", WG], [FORMER_HEAVY, THIRD], [ALL_LIGHT, None]]],
        [*KEY, SHA, WG],  # the form of the earlier attempt
        [*KEY, SHA, [["lint", "x"]]],
        [*KEY, SHA, [["lint"]]],
        [*KEY, "x", [["lint", WG]]],
        ["other/repo", 7, SHA, [["lint", WG]]],
        "x",
    ]
    control.bearers.clear()
    control._load_bearers(kept)
    assert control.bearers == {KEY: (SHA, {"lint": WG, ALL_LIGHT: None})}
    control.bearers.clear()
    control._load_bearers("x")
    assert control.bearers == {}


def test_the_ledger_reaches_the_disk_with_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Security defect of the earlier attempt: the file was synced, its new name was not, so a power cut could bring
    back the ledger from before a release was spent. The directory is synced after the rename; where that fails, the
    state does not count as written."""
    control, _link, _github, clock, logs = _setup(tmp_path)
    _ticks(control, clock, 1)
    done: list[str] = []
    replace_file, sync = os.replace, os.fsync

    def renamed(source: Any, target: Any) -> None:
        replace_file(source, target)
        done.append("replace")

    def synced(descriptor: int) -> None:
        done.append("directory" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file")
        sync(descriptor)

    monkeypatch.setattr(os, "replace", renamed)
    monkeypatch.setattr(os, "fsync", synced)
    control._bear(KEY, SHA, ("lint",), WG)
    assert control._save_ledger() is True
    assert done == ["file", "replace", "directory"]

    def broken(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise OSError

    monkeypatch.setattr(os, "fsync", broken)
    control._bear(KEY, SHA, ("unit",), WG)
    assert control._save_ledger() is False
    assert "ci.ledger_unwritable error=OSError" in logs


def test_a_start_of_two_checks_releases_none_already_served(tmp_path: Path) -> None:
    """Defect of the earlier attempt: an admin's start of two checks kept the release of a check whose run had begun
    since the end was asked (`StartIntent.served`), so anybody's later order found it and ran without the Review 1."""
    control, _link, _github, _clock, _logs = _unreviewed(tmp_path)
    given = StartIntent(*KEY, SHA, ("lint", "unit"), member=True, wg=WG, past=True, served=("lint",))
    control._pass_over(KEY, given, WG, control.heads[KEY].version)
    control._add_pending(KEY, SHA, ("lint", "unit"), ("lint",))
    found = control._exempt(control.heads[KEY])
    assert found is not None
    assert found.given == {"unit"}


ELSEWHERE = "example-org/not-served"


@pytest.mark.parametrize("how", ["ordinary", "past review"])
def test_a_start_of_a_repository_this_controller_does_not_serve_is_reported_once(tmp_path: Path, how: str) -> None:
    """The person reads within a poll that nothing may start, not after an hour. The hub keeps the start open for
    another controller; a report the hub did not take is given again."""
    control, link, _github, clock, logs = _setup(tmp_path)
    link.hub.starts[START] = {**outside_start(), "repo": ELSEWHERE}
    (link.beyond if how == "ordinary" else link.past).add(START)
    link.fail["start_end"] = [LinkRefused("hub_unavailable"), LinkDown("ConnectionResetError")]
    _ticks(control, clock, 2)
    assert link.hub.unserved == []
    _ticks(control, clock, 3)
    assert link.hub.unserved == [(START, "device-a")]
    assert logs.count("ci.start_unserved") == 1
    assert (control.start_intents, _started(link)) == ({}, [])
    link.hub.hidden.add(START)
    _ticks(control, clock, 1)
    assert control.unserved == set()


def test_only_the_new_lists_are_reported_as_not_served(tmp_path: Path) -> None:
    """A start of a list an older hub has as well stays unreported: that hub would refuse the report. One the hub
    refuses for good is not asked again."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[START] = {**start(checks=("lint",)), "repo": ELSEWHERE}
    link.hub.starts[OTHER] = {**outside_start(OTHER), "repo": ELSEWHERE}
    link.beyond = {OTHER}
    link.fail["start_end"] = [LinkRefused("ended")]
    _ticks(control, clock, 3)
    assert [body["start_id"] for body in link.ops("start_end")] == [OTHER]
    assert link.hub.unserved == []


def test_a_pull_request_no_session_created_ends_the_start_with_that_reason(tmp_path: Path) -> None:
    """The controller refused the head (`pull_request_not_from_agent`), so nobody bears its checks and nothing would
    ever start; an ordinary start of a core repository names no workgroup and waits as before."""
    control, _link, _github, _clock, _logs = _setup(tmp_path)
    given = StartIntent(*KEY, SHA, ("lint",), member=True, wg=WG)
    control.refused[KEY] = SHA
    assert control._start_judged(given) == "not_from_session"
    assert control._start_judged(replace(given, wg=None)) is None
    assert control._start_judged(replace(given, sha=NEW)) is None
    assert start_intent_of(replace(given, end="not_from_session").entry(OTHER)) is not None


@pytest.mark.parametrize("reason", ["other_workgroup", "not_from_session"])
def test_a_hub_that_does_not_know_a_reason_gets_the_one_it_knows(tmp_path: Path, reason: str) -> None:
    control, link, _github, clock, _logs = _followed(tmp_path)
    link.hub.starts[START], link.beyond = outside_start(wg=THIRD), {START}
    if reason == "not_from_session":
        intent = StartIntent(*KEY, SHA, ("lint",), member=True, wg=WG, end=reason)
        control.start_intents[START] = intent
    link.fail["start_end"] = [LinkRefused("request_invalid")]
    _ticks(control, clock, 4)
    assert [body["reason"] for body in link.ops("start_end")] == [reason, "unknown_check"]
    assert link.hub.ended[START][:2] == ("refused", "unknown_check")
