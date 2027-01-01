"""The one rule of an admin's start past the review rule (ADR-4463, `StartIntent`): it is live only in the memory of the
controller that read it, and only until something speaks against it; in every other case it is revoked, releases nothing
and is ended `pull_request_left` at the hub. Each test holds cells of ADR-4463's table "The life of a start and of a
release"; `test_bypass_random.py` mixes the same events."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.cistart.age import Taken
from agent_runner.ci import controller as controller_module
from agent_runner.ci.aggregate import DESCRIPTION_MAX
from agent_runner.ci.controller import HELD, LEDGER, PULL_LEFT, Controller, StartIntent
from agent_runner.ci.definition import version_of
from agent_runner.ci.github import GitHubUnavailable
from agent_runner.ci.link import LinkDown, LinkRefused, LinkUnreached

from .kit import PR_OWNER, REPO, SHA, WG
from .test_controller import DEFINITION, NEW, _statuses, _tick
from .test_controller_elsewhere import URL, LinkingGitHub
from .test_start_lifecycle import Counted, _leaves
from .test_starts_controller import (
    DRAFT,
    FOURTH,
    KEY,
    NO_ROOM,
    OTHER,
    START,
    THIRD,
    Hub,
    StartsLink,
    _end_lint,
    _ledger,
    _pass_over,
    _restarted,
    _setup,
    _started,
    _ticks,
    _unreviewed,
    outside_start,
    past_start,
    start,
)

LINT = [(7, SHA, "lint")]
LINT_ALONE = DEFINITION.replace(b'"unit", "kind": "light"', b'"unit", "kind": "heavy"')
"""`lint` is the one check of the base that runs in the CI (ADR-4552)."""


class Paged(Hub):
    """A hub whose page is full: it does not show the starts of `displaced`, which are open all the same. `clock` goes
    on beside the controller's; the clock the hub notes a start by stood still for `paused` seconds of it, and its wall
    clock is `off` seconds from it. The age of a start is the hub's own (`agent_hub.cistart.age.Taken`)."""

    def __init__(self) -> None:
        super().__init__()
        self.displaced: set[str] = set()
        self.clock = [0.0]
        self.off = self.paused = 0.0
        self.taken: dict[str, datetime] = {}
        self.ages = Taken(clock=lambda: self.clock[0] - self.paused)

    def wall(self) -> datetime:
        return datetime.fromtimestamp(1_000_000.0 + self.clock[0] + self.off, UTC)

    def takes(self, ident: str, *, ago: float = 0.0) -> dict[str, Any]:
        """An admin's start past the review rule the hub took `ago` seconds before now."""
        self.ages.note(UUID(ident), self.ages.clock() - ago)
        self.taken[ident] = self.wall() - timedelta(seconds=ago)
        return {**past_start(ident), "created_at": _iso(self.taken[ident])}

    def listed(self) -> list[dict[str, Any]]:
        rows = [row for row in super().listed() if row["id"] not in self.displaced]
        ages = {ident: self.ages.age_ms(UUID(ident), at, self.wall()) for ident, at in self.taken.items()}
        return [row | ({"age_ms": ages[row["id"]]} if row["id"] in ages else {}) for row in rows]


class Slow(StartsLink):
    """The hub answers `starts` at once, and the answer takes `delay` seconds to arrive."""

    delay = 0.0

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        answer = await super().call(op, **body)
        if op == "starts":
            assert isinstance(self.hub, Paged)
            self.hub.clock[0] += self.delay
        return answer


class Room(StartsLink):
    """No room on this device, and on another one of the workgroup only once `away` holds."""

    away = False

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op != "capacity":
            return await super().call(op, **body)
        return {"fits": True, "elsewhere": True} if self.away and "owner" in body else {"fits": False, "reason": "slot"}


@contextmanager
def _full_disk(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The ledger takes no write, and what it holds stays readable."""

    def full(**_where: Any) -> tuple[int, str]:
        raise OSError("no space left on device")

    with monkeypatch.context() as broken:
        broken.setattr(tempfile, "mkstemp", full)
        yield


def _runs_again(control: Controller, link: StartsLink, clock: list[float]) -> None:
    """Nothing is left of the revoked start, and an admin's new one runs the check once."""
    assert (control.start_intents, control.past_review, _started(link)) == ({}, {}, [])
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _started(link) == LINT


@pytest.mark.parametrize("then", ["listed again", "closed", "superseded"])
def test_a_start_displaced_from_the_page_stays_known(tmp_path: Path, then: str) -> None:
    """Review 2 of #4470, a security defect at `21c95d3e`: the controller had seen the start's head when a full page
    left the start out, and forgot it. The pull request closed and opened again, the page showed the start once more,
    and it was new to the controller, which let its check run on a bypass the closure had ended. While the page does not
    show a start, nothing is asked for it either."""
    control, link, github, clock, _logs = _setup(tmp_path, Paged(), definition=DEFINITION)
    hub, link.first[SHA], link.first[NEW] = link.hub, False, False
    assert isinstance(hub, Paged)
    github.open = [DRAFT]
    hub.starts[OTHER], link.past = past_start(), {OTHER}
    _ticks(control, clock, 2)
    hub.displaced = {OTHER}
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 3)
    assert (hub.ended, _started(link)) == ({}, [])
    if then == "listed again":
        hub.displaced = set()
        _ticks(control, clock, 4)
        assert (hub.ended[OTHER][0], _started(link)) == ("taken", LINT)
        return
    _leaves(control, github, clock, then)
    hub.displaced = set()
    _ticks(control, clock, 4)
    assert hub.ended[OTHER][:2] == ("refused", PULL_LEFT)
    _runs_again(control, link, clock)


@pytest.mark.parametrize("restart", [False, True], ids=["same controller", "controller restarted"])
@pytest.mark.parametrize("arrived", [False, True], ids=["never arrived", "answer lost"])
def test_an_uncertain_taken_ends_for_good_once_the_pull_request_left(
    tmp_path: Path, arrived: bool, restart: bool
) -> None:
    """Review 2 of #4470, a security defect at `21c95d3e`: the request `taken` never reached the hub, and the pull
    request closed. The hub refused the repeat from its own records without ending the row, the controller dropped the
    start, and both forgot the closure: opened again, the start was listed and taken anew. A `taken` the hub did record
    keeps that end and releases nothing."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    if arrived:
        link.lose = 2
    else:
        link.fail["start_end"] = [LinkDown("x")] * 2
    _ticks(control, clock, 1)
    assert (control.start_intents[OTHER].end, OTHER in link.hub.ended) == ("taken", arrived)
    before, github.open, link.hub.hidden = github.open, [], {OTHER}
    _ticks(control, clock, 2)
    if restart:
        control, clock = _restarted(tmp_path, link, github)
        _ticks(control, clock, 1)
    github.open, link.hub.hidden = before, set()
    _ticks(control, clock, 4)
    assert link.hub.ended[OTHER][:2] == (("taken", None) if arrived else ("refused", PULL_LEFT))
    _runs_again(control, link, clock)


@pytest.mark.parametrize("what", ["the answer was lost", "the release waits"])
def test_a_revocation_no_ledger_took_holds_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """Review 2 of #4470, a security defect at `21c95d3e`: the closure was only in the memory of a controller whose
    ledger took no write. The next one read the start, or its waiting release, from the old ledger as live. The ledger
    says of neither that it is live, whatever is written later."""
    control, link, github, clock, logs = _unreviewed(tmp_path)
    if what == "the release waits":
        link.fits = dict(NO_ROOM)
        assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    else:
        link.hub.starts[OTHER], link.past, link.lose = past_start(), {OTHER}, 99
        _ticks(control, clock, 1)
    with _full_disk(monkeypatch):
        _leaves(control, github, clock, "closed")
        assert "ci.ledger_unwritable error=OSError" in logs
        control, clock = _restarted(tmp_path, link, github)
        _ticks(control, clock, 2)
    link.lose, link.fits = 0, {}
    _ticks(control, clock, 4)
    assert link.hub.ended[OTHER][0] == "taken"
    _runs_again(control, link, clock)


@pytest.mark.parametrize("outside", [False, True], ids=["a hub without the word", "outside"])
def test_a_check_of_another_workgroup_asks_github_for_nothing(tmp_path: Path, outside: bool) -> None:
    """Review 2 of #4470, KONZEPT E-93: a restored order of a workgroup that no longer bears the checks can start
    nowhere, but every tick asked GitHub for the download link of the device that had room. A start of the workgroup
    that bears them now gets its link, once."""
    control, _link, _github, clock, _logs = _setup(tmp_path)
    link, github = Room(Hub()), LinkingGitHub(tmp_path / "spool")
    github.files["develop"] = LINT_ALONE
    control.link, control.github = link, github
    marks: dict[str, Any] = {"outside": True} if outside else {}  # without the word the hub is one from before it
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER, **marks), {OTHER, FOURTH}
    _ticks(control, clock, 4)
    assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [])
    link.pulls[7] = replace(PR_OWNER, wg_id=THIRD)
    control, clock = _restarted(tmp_path, link, github, LINT_ALONE)
    link.away = True
    fetched = len(github.archives)
    _ticks(control, clock, 5)
    assert (github.linked, _started(link)) == ([], [])
    assert len(github.archives) == fetched  # Review 1 of #4503: nor for the code of a check that starts nowhere
    assert "another workgroup" in _statuses(github, "agent/lint")[-1][1]
    link.hub.starts[FOURTH] = outside_start(FOURTH, wg=THIRD, **marks)
    _ticks(control, clock, 4)
    assert [body["fetch"] for body in link.ops("check")] == [{"url": URL}]
    assert (len(github.linked), len(github.archives)) == (1, fetched + 1)


@pytest.mark.parametrize("member", ["none", "before", "after"])
def test_only_a_members_order_follows_a_draft_again_after_a_restart(tmp_path: Path, member: str) -> None:
    """KONZEPT E-93: the label queued the check, and a start of ADR-4463 ordered it. Once the label went, a restarted
    controller follows the draft for a member's order of the same check, whichever came first, and never for the other
    one alone."""
    control, link, github, clock, _logs = _setup(tmp_path)
    link.first[SHA], link.beyond = False, {OTHER}
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 1)
    given = [outside_start(OTHER)]
    if member != "none":
        given.insert(0 if member == "before" else 1, start(checks=("lint",)))
    for one in given:
        link.hub.starts[one["id"]] = one
        _ticks(control, clock, 2)
        assert link.hub.ended[one["id"]][0] == "taken"
    github.open = [DRAFT]
    _ticks(control, clock, 1)
    control, clock = _restarted(tmp_path, link, github)
    _ticks(control, clock, 2)
    assert (KEY in control.heads, _started(link)) == (member != "none", [])


def test_the_ledger_keeps_whose_order_a_check_has() -> None:
    kept = controller_module.PollOnly(SHA, {"lint"}, ordered={"lint"})
    assert controller_module.poll_only_of(kept.entry(KEY)) == (KEY, kept)
    assert controller_module.poll_only_of({**kept.entry(KEY), "ordered": "lint"}) is None


def test_a_release_asks_for_the_link_only_once_it_is_spent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A released check another device has room for: while the ledger takes nothing the check cannot start, so GitHub is
    not asked. A link GitHub does not give sends nothing, so the release waits for the next tick."""
    control, _link, _github, clock, _logs = _setup(tmp_path)
    link, github = Room(Hub()), LinkingGitHub(tmp_path / "spool")
    github.files["develop"] = DEFINITION
    control.link, control.github, link.first[SHA] = link, github, False
    _ticks(control, clock, 2)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.away = True
    with _full_disk(monkeypatch):
        _ticks(control, clock, 3)
        assert (github.linked, _started(link)) == ([], [])
    github.link = GitHubUnavailable("unreachable")
    _ticks(control, clock, 1)
    asked = len(github.linked)
    assert (asked > 0, _started(link), control.past_review[KEY].runs) == (True, [], {"lint": 0})
    github.link = URL
    _ticks(control, clock, 2)
    assert ([body["fetch"] for body in link.ops("check")], len(github.linked)) == ([{"url": URL}], asked + 1)
    assert control.past_review == {}


def test_a_taken_the_hub_refuses_without_an_end_is_ended(tmp_path: Path) -> None:
    """The hub's own records do not show the head just now, so it refuses `taken` and keeps the row open: listed again
    a moment later, the start is still revoked."""
    control, link, _github, clock, logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    link.fail["start_end"] = [LinkRefused("ended")]
    _ticks(control, clock, 4)
    assert link.hub.ended[OTHER][:2] == ("refused", PULL_LEFT)
    assert "ci.start_revoked number=7 asked=taken" in logs
    _runs_again(control, link, clock)


@pytest.mark.parametrize("code", ["not_found", "request_invalid"])
def test_a_revoked_start_the_hub_does_not_find_stays_revoked(tmp_path: Path, code: str) -> None:
    """The device lost the workgroup for a while, or the hub is an older one: neither is the hub's last word on the
    row, so the start stays revoked until no hub can hold it open any more."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    link.fail["start_end"] = [LinkDown("x"), *[LinkRefused(code)] * 50]
    _ticks(control, clock, 1)
    _leaves(control, github, clock, "closed")
    _ticks(control, clock, 3)
    assert (control.start_intents[OTHER].end, _started(link)) == (PULL_LEFT, [])
    clock[0] += controller_module.BYPASS_KEEP_S
    _ticks(control, clock, 1)
    assert OTHER in control.start_intents  # still listed
    link.hub.hidden, link.fail["starts"] = {OTHER}, [LinkDown("x")]
    _ticks(control, clock, 1)
    assert OTHER in control.start_intents  # nobody could read whether it is
    _ticks(control, clock, 1)
    assert control.start_intents == {}


def test_a_definition_that_changed_and_came_back_ends_an_uncertain_start(tmp_path: Path) -> None:
    """The start was judged with the definition of then: under another one it releases nothing, also when the first one
    is back before the hub answers."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past, link.lose = past_start(), {OTHER}, 99
    _ticks(control, clock, 1)
    github.files["develop"] = DEFINITION.replace(b"make lint", b"make lint2")
    _ticks(control, clock, 2)
    github.files["develop"] = DEFINITION
    _ticks(control, clock, 2)
    link.lose = 0
    _ticks(control, clock, 4)
    assert link.hub.ended[OTHER][0] == "taken"
    _runs_again(control, link, clock)


STARTS = {"repo": KEY[0], "number": 7, "sha": SHA, "wg": WG, "version": version_of(DEFINITION)}


@pytest.mark.parametrize(
    "older",
    [
        {"starts": [{**STARTS, "id": OTHER, "names": ["lint"], "member": True, "past": True, "end": "taken"}]},
        {"past_review": [{**STARTS, "given": ["lint"], "runs": {}, "sent": {}}]},
        {"past_review": [{**STARTS, "given": [], "runs": {"lint": 0}, "sent": {}}]},
    ],
    ids=["a start whose taken was asked", "a release whose order waits", "a release of a queued run"],
)
def test_what_an_older_controller_wrote_as_live_is_revoked(tmp_path: Path, older: dict[str, Any]) -> None:
    """The ledger of a controller from before the rule cannot say that no closure was lost, so its records release
    nothing. The check of a dropped release says that the restart ended it."""
    control, link, github, clock, logs = _setup(tmp_path, definition=DEFINITION)
    link.first[SHA] = False
    pending = [{"repo": KEY[0], "number": 7, "sha": SHA, "names": ["lint"]}] if "past_review" in older else []
    ledger = {"heads": [], "cancels": {}, "orders": [], "pending": pending, **older}
    (tmp_path / "spool" / LEDGER).write_text(json.dumps(ledger), encoding="utf-8")
    link.hub.starts[OTHER] = past_start()
    link.past, link.hub.ended = {OTHER}, {OTHER: ("taken", None, "device-a")}
    _ticks(control, clock, 4)
    if pending:
        assert "ci.release_dropped number=7 checks=1 reason=restart" in logs
        assert _statuses(github, "agent/lint")[-1] == ("pending", f"{HELD}; {controller_module.RESTARTED}")
    _runs_again(control, link, clock)


def test_a_note_of_a_revoked_start_is_kept_from_the_restart_on(tmp_path: Path) -> None:
    """Whatever time an older form names, the note never ends early: how long the stop took nobody knows."""
    control, _link, _github, clock, _logs = _setup(tmp_path)
    clock[0] = 50.0
    given = {**STARTS, "id": OTHER, "names": ["lint"], "past": True, "since": 7.0}
    control._load_starts([given, {**given, "id": "x"}, {**given, "id": THIRD, "repo": "example-org/not-served"}])
    assert [(ident, intent.since, intent.revoked) for ident, intent in control.start_intents.items()] == [
        (OTHER, 50.0, True)
    ]


@pytest.mark.parametrize("hours", [2, -2])
def test_a_clock_that_jumps_never_brings_a_revoked_start_back(tmp_path: Path, hours: int) -> None:
    """Review 1 of #4503: the wall clock went two hours ahead while the end of a revoked start was still on its way. The
    note was dropped, and the same poll took the start up again as live."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    link.fail["start_end"] = [LinkDown("x")] * 5
    _ticks(control, clock, 1)
    _leaves(control, github, clock, "closed")
    control.wall = lambda: 1_000_000.0 + hours * 3600.0
    _ticks(control, clock, 5)
    assert (link.hub.ended[OTHER][:2], _started(link)) == (("refused", PULL_LEFT), [])


def _iso(wall: datetime) -> str:
    return wall.isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.mark.parametrize("restart", [False, True], ids=["same controller", "controller restarted"])
@pytest.mark.parametrize("how", ["closed", "superseded"])
@pytest.mark.parametrize("unread", ["listed", "hidden", "displaced", "the read failed"])
def test_a_head_that_left_before_its_first_sighting_ends_the_start(
    tmp_path: Path, unread: str, how: str, restart: bool
) -> None:
    """Review 1 of #4503, a security defect at `471ed865`: the pull request closed before the first poll that read the
    start, and opened again at the same head within the hour. The start was taken and its check ran without the Review
    1. It is over also when no poll of that time showed the start: the hub had it hidden, displaced, or was not read."""
    control, link, github, clock, _logs = _setup(tmp_path, Paged(), definition=DEFINITION)
    hub, link.first[SHA], link.first[NEW] = link.hub, False, False
    assert isinstance(hub, Paged)
    hub.clock = clock
    control.wall = lambda: 1_000_000.0 + clock[0]
    _ticks(control, clock, 2)
    hub.starts[OTHER], link.past = hub.takes(OTHER, ago=5.0), {OTHER}
    if unread == "hidden":
        hub.hidden = {OTHER}
    elif unread == "displaced":
        hub.displaced = {OTHER}
    elif unread == "the read failed":
        link.fail["starts"] = [LinkDown("x")] * 2
    _leaves(control, github, clock, how)
    if restart:
        at = clock[0]
        control, clock = _restarted(tmp_path, link, github)
        control.wall = lambda: 1_000_000.0 + clock[0]
        clock[0], hub.clock = at, clock
    hub.hidden = hub.displaced = set()
    _ticks(control, clock, 4)
    assert (hub.ended[OTHER][:2], _started(link)) == (("refused", PULL_LEFT), [])
    given = hub.takes(FOURTH, ago=5.0)
    assert (_pass_over(control, link, clock, given), _started(link)) == (("taken", None), LINT)


@pytest.mark.parametrize("off", [0.0, -5.0, -30.0, -119.0, -7200.0, 5.0, 30.0, 119.0, 7200.0])
def test_no_clock_of_the_device_says_how_old_a_start_is(tmp_path: Path, off: float) -> None:
    """Review 2 of #4503, a security defect at `a393e67b`: with a device clock behind the hub's, a start given before
    the closure looked younger than the closure, so it was taken once the pull request was back, and its check ran
    without the Review 1. A clock ahead refused a start given after the head was back. The hub says the age, so neither
    depends on how far the device's clock is off."""
    control, link, github, clock, _logs = _setup(tmp_path, Paged(), definition=DEFINITION)
    hub, link.first[SHA] = link.hub, False
    assert isinstance(hub, Paged)
    hub.clock = clock
    control.wall = lambda: 1_000_000.0 + clock[0] + off
    _ticks(control, clock, 2)
    hub.starts[OTHER], link.past, link.fail["starts"] = hub.takes(OTHER), {OTHER}, [LinkDown("x")] * 2
    before, github.open = github.open, []
    _ticks(control, clock, 2)
    github.open = before
    given = hub.takes(FOURTH, ago=2.0)  # the head was back for a moment, and no poll has seen it there yet
    assert (_pass_over(control, link, clock, given), hub.ended[OTHER][:2]) == (("taken", None), ("refused", PULL_LEFT))
    assert _started(link) == LINT


@pytest.mark.parametrize("back", [5.0, 15.0, 25.0, 30.0, 119.0, 3600.0])
def test_a_hub_clock_set_back_makes_no_start_younger(tmp_path: Path, back: float) -> None:
    """Review 2 of #4562, a security defect at `48174130`: a full page kept an admin's start from the controller, the
    pull request closed and opened again, and the hub's wall clock was set back in between. The age was too low by as
    much, so the start looked given after the closure, was taken, and its check ran without the Review 1. The hub counts
    the age by a clock nobody sets back. A start given after the step is taken and runs."""
    control, link, github, clock, _logs = _setup(tmp_path, Paged(), definition=DEFINITION)
    hub, link.first[SHA] = link.hub, False
    assert isinstance(hub, Paged)
    hub.clock = clock
    _ticks(control, clock, 2)
    hub.starts[OTHER], link.past, hub.displaced = hub.takes(OTHER), {OTHER}, {OTHER}
    _ticks(control, clock, 1)
    before, github.open = github.open, []
    _ticks(control, clock, 2)
    github.open, hub.off, hub.displaced = before, -back, set()
    given = hub.takes(FOURTH, ago=2.0)
    assert (_pass_over(control, link, clock, given), hub.ended[OTHER][:2]) == (("taken", None), ("refused", PULL_LEFT))
    assert _started(link) == LINT


@pytest.mark.parametrize(
    ("paused", "back"),
    [(30.0, 45.0), (0.0, 45.0), (0.0, 35.0)],
    ids=["the clock stood still", "the clock went on", "the clock went on, wall ahead of the start"],
)
def test_a_hub_that_slept_and_was_set_back_makes_no_start_younger(tmp_path: Path, paused: float, back: float) -> None:
    """Review 2 of #4658, a security defect at `17e738b9`: a full page hid the start, the hub slept for thirty seconds,
    the pull request closed and opened again meanwhile, and the hub's wall clock was then set back by 45 seconds. The
    wall clock stood behind the start and the other clock had stood still, so its ten seconds were the age: the start
    looked given after the closure, and its check ran without the Review 1. A wall clock behind the start gives no age,
    and the hub's clock goes on while it sleeps."""
    control, link, github, clock, _logs = _setup(tmp_path, Paged(), definition=DEFINITION)
    hub, link.first[SHA] = link.hub, False
    assert isinstance(hub, Paged)
    hub.clock = clock
    _ticks(control, clock, 2)
    began = clock[0]
    hub.starts[OTHER], link.past, hub.displaced = hub.takes(OTHER), {OTHER}, {OTHER}
    _ticks(control, clock, 1)
    before, github.open = github.open, []
    _ticks(control, clock, 1)  # the closure, ten seconds after the start
    github.open, hub.displaced = before, set()
    clock[0], hub.paused, hub.off = began + 40.0, paused, -back
    _ticks(control, clock, 3)
    assert (hub.ended[OTHER][:2], _started(link)) == (("refused", PULL_LEFT), [])
    assert _pass_over(control, link, clock, hub.takes(FOURTH, ago=2.0)) == ("taken", None)
    assert _started(link) == LINT


def test_a_start_a_hub_that_began_again_no_longer_places_is_over(tmp_path: Path) -> None:
    """What the hub noted went with its process: the start has no age, so it is over, and a new one runs the check."""
    control, link, _github, clock, _logs = _setup(tmp_path, Paged(), definition=DEFINITION)
    hub, link.first[SHA] = link.hub, False
    assert isinstance(hub, Paged)
    hub.clock = clock
    _ticks(control, clock, 2)
    given = hub.takes(OTHER)
    hub.ages = Taken(clock=lambda: clock[0])
    assert _pass_over(control, link, clock, given) == ("refused", PULL_LEFT)
    assert _pass_over(control, link, clock, hub.takes(FOURTH)) == ("taken", None)
    assert _started(link) == LINT


def _undecided(tmp_path: Path) -> tuple[Controller, StartsLink, Any, Counted, list[float]]:
    """The label `ci` queued the check, an admin's start alone ordered it, and it ended in an error while the runner
    named no retry schedule. The label went, and the controller started again: the poll does not follow the draft."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 2)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.fail["retry"] = [LinkDown("x")] * 500
    _ticks(control, clock, 1)
    _end_lint(link, "error", reason="vm_lost")
    _ticks(control, clock, 1)
    assert _statuses(github, "agent/lint")[-1] == ("pending", "ended (vm_lost), waiting for the retry schedule")
    github.open = [DRAFT]
    control, clock = _restarted(tmp_path, link, github)
    counted = control.github = Counted(github)
    return control, link, github, counted, clock


def _waiting(tmp_path: Path) -> list[str]:
    return [entry["name"] for entry in _ledger(tmp_path).get("ended", []) if "pending" in entry]


@pytest.mark.parametrize("schedule", ["known again", "stays away"])
def test_a_retry_decision_of_a_draft_not_followed_ends_its_check(tmp_path: Path, schedule: str) -> None:
    """Review 2 of #4562 at `48174130`: nobody decided the retry any more, so the status stayed `pending` for ever. It
    ends from the ledger, once the schedule is known or after the time every such decision waits, and no fact is read at
    GitHub for it (KONZEPT E-93). The check is not run again, though the schedule names its reason: only a new start
    does that."""
    control, link, github, counted, clock = _undecided(tmp_path)
    _ticks(control, clock, 2)
    assert (_statuses(github, "agent/lint")[-1][0], _waiting(tmp_path)) == ("pending", ["lint"])
    if schedule == "known again":
        del link.fail["retry"]
        link.schedule = {"attempts": 3, "backoff_s": [0], "reasons": ["vm_lost"]}
    else:
        clock[0] += controller_module.UNJUDGED_KEEP_S
    _ticks(control, clock, 3)
    state, text = _statuses(github, "agent/lint")[-1]
    assert (state, "vm_lost" in text, _waiting(tmp_path)) == ("error", True, [])
    assert _statuses(github, "agent/ci")[-1] == ("error", "not passed: lint (error)")
    assert (KEY in control.heads, counted.reads["definition"], _started(link)) == (False, 0, LINT)
    posted = len(github.statuses)
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 3)
    assert ("agent/lint", "error") in {(context, state) for _sha, context, state, *_rest in github.statuses[posted:]}
    assert _statuses(github, "agent/lint")[-1][0] == "error"
    assert _started(link) == LINT  # the label runs a check that ended no second time
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _started(link) == LINT * 2
    assert len({body["key"] for body in link.ops("check")}) == 2


def test_a_retry_decision_github_did_not_hear_of_outlives_a_restart(tmp_path: Path) -> None:
    """The decision is over once GitHub took the statuses: one it refused stays in the ledger for the next start."""
    control, link, github, _counted, clock = _undecided(tmp_path)
    del link.fail["retry"]
    github.fail["status"] = ["server_error"] * 500
    _ticks(control, clock, 3)
    assert _waiting(tmp_path) == ["lint"]
    control, clock = _restarted(tmp_path, link, github)
    del github.fail["status"]
    _ticks(control, clock, 3)
    assert (_statuses(github, "agent/lint")[-1][0], _waiting(tmp_path)) == ("error", [])


def test_an_answer_that_took_long_makes_no_start_younger(tmp_path: Path) -> None:
    """The age is the one of the moment the hub answered. The controller counts it from the moment it asked: counted
    from the arrival, a slow answer would move a start given before the closure behind it."""
    control, _link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    hub = Paged()
    link = control.link = Slow(hub)
    hub.clock, link.first[SHA] = clock, False
    _ticks(control, clock, 2)
    hub.starts[OTHER], link.past, link.fail["starts"] = hub.takes(OTHER), {OTHER}, [LinkDown("x")] * 2
    before, github.open = github.open, []
    _ticks(control, clock, 2)
    github.open, link.delay = before, 60.0
    _ticks(control, clock, 4)
    assert (hub.ended[OTHER][:2], _started(link)) == (("refused", PULL_LEFT), [])


@pytest.mark.parametrize(
    "said",
    [None, "nonsense", True, -1, 3_600_000],
    ids=["an older hub or runner", "no number", "no age", "younger than now", "before the controller began"],
)
def test_a_start_the_controller_cannot_place_after_its_first_poll_is_over(tmp_path: Path, said: Any) -> None:
    """What happened to the head before this controller ran, or while its predecessor could not write, nobody can say.
    Review 1 of #4503 asks for the same as after every restart: the start is over, and a new one runs the check. The
    same holds while the hub or the runner is one from before the age."""
    control, link, _github, clock, _logs = _unreviewed(tmp_path)
    assert _pass_over(control, link, clock, {**past_start(), "age_ms": said}) == ("refused", PULL_LEFT)
    _runs_again(control, link, clock)


@pytest.mark.parametrize("age_ms", [30_000, 500, 1], ids=["half a minute", "half a second", "a millisecond"])
def test_what_a_controller_saw_leave_and_could_not_write_is_over_for_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, age_ms: int
) -> None:
    """The start was never in a ledger, and the closure neither: the next controller finds the head as it was. No age
    is too small for that: a start given a millisecond before the pull request left is as little known to the next
    controller as one given half a minute before."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    given = {**past_start(), "age_ms": age_ms}
    with _full_disk(monkeypatch):
        link.hub.starts[OTHER], link.past, link.fail["starts"] = given, {OTHER}, [LinkDown("x")] * 2
        _leaves(control, github, clock, "closed")
    control, clock = _restarted(tmp_path, link, github)
    _ticks(control, clock, 3)
    assert (link.hub.ended[OTHER][:2], _started(link)) == (("refused", PULL_LEFT), [])
    _runs_again(control, link, clock)


def test_a_crash_after_the_hub_took_the_start_says_so(tmp_path: Path) -> None:
    """Review 1 of #4503: the hub confirmed `taken`, and the controller died before its next ledger. The hub shows the
    start as taken and nothing runs, and the status said only that the check waits for its Review 1. It names the
    restart and the command, in full."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)  # a member's: the check waits for its Review 1
    link.hub.starts[OTHER], link.past, link.lose = past_start(), {OTHER}, 1
    _ticks(control, clock, 1)
    assert link.hub.ended[OTHER][0] == "taken"
    control, clock = _restarted(tmp_path, link, github)
    _ticks(control, clock, 3)
    shown = _statuses(github, "agent/lint")[-1]
    assert shown == ("pending", f"{HELD}; {controller_module.RESTARTED}")
    assert "restart" in shown[1]
    assert "pr ci-start --past-review" in shown[1]
    assert controller_module.STAMP_LEN + len(shown[1]) <= DESCRIPTION_MAX
    _runs_again(control, link, clock)


def test_the_status_names_the_restart_once(tmp_path: Path) -> None:
    """Review 2 of #4503: the restart is named with the first run of the check that comes back, and a later run of it
    does not name it again."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 3)  # a member's: the check waits for its Review 1
    link.hub.starts[OTHER], link.past, link.lose = past_start(), {OTHER}, 1
    _ticks(control, clock, 1)
    control, clock = _restarted(tmp_path, link, github)
    _ticks(control, clock, 3)
    assert _statuses(github, "agent/lint")[-1] == ("pending", f"{HELD}; {controller_module.RESTARTED}")
    github.files["develop"] = DEFINITION.replace(b"make lint", b"make lint2")
    _ticks(control, clock, 3)
    assert _statuses(github, "agent/lint")[-1] == ("pending", HELD)


@pytest.mark.parametrize("why", ["no link", "never left"])
def test_a_release_given_back_keeps_what_was_unsure_before(tmp_path: Path, why: str) -> None:
    """Review 1 of #4503: an earlier `check` of the key had no answer, so one may run under it. The release spent on the
    same key came back, and with it the check counted as never asked for."""
    control, _link, _github, clock, _logs = _setup(tmp_path)
    link, github = Room(Hub()), LinkingGitHub(tmp_path / "spool")
    github.files["develop"] = DEFINITION
    control.link, control.github, link.first[SHA] = link, github, False
    _ticks(control, clock, 2)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    [run] = [run for run in control.heads[KEY].runs if run.check.name == "lint"]
    run.unsure, link.away, github.link = True, True, GitHubUnavailable("unreachable") if why == "no link" else URL
    link.fail["check"] = [LinkUnreached("ConnectionRefusedError")] * 5
    _tick(control)
    assert (run.unsure, control.past_review[KEY].runs, link.ops("joined")) == (True, {"lint": 0}, [])


def test_a_full_memory_never_forgets_a_revocation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(controller_module, "ORDERS_SEEN_MAX", 2)
    control = _setup(tmp_path)[0]
    plain = StartIntent(REPO.lower(), 7, SHA, ("lint",), member=True)
    past = replace(plain, past=True, wg=WG)
    for ident, intent in ((START, past), (OTHER, plain), (THIRD, plain)):
        control._keep(ident, intent)
    assert list(control.start_intents) == [START, THIRD]
    control._keep(FOURTH, past)
    control._keep(OTHER, plain)  # not taken up: the hub lists it again on the next poll
    assert list(control.start_intents) == [START, FOURTH]


def test_a_ledger_whose_name_may_not_have_reached_the_disk_is_written_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The write failed after the new file had its name: the same state is written once more, not taken as saved."""
    control = _setup(tmp_path)[0]
    sync, failing = os.fsync, [True]

    def synced(descriptor: int) -> None:
        if stat.S_ISDIR(os.fstat(descriptor).st_mode) and failing.pop():
            raise OSError("no answer")
        sync(descriptor)

    monkeypatch.setattr(os, "fsync", synced)
    assert not control._save_ledger()
    failing.append(False)
    assert control._save_ledger()
    assert (failing, control._save_ledger()) == ([], True)
    assert _ledger(tmp_path)["heads"] == []
