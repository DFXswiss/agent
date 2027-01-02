"""The whole life of an admin's release and of a hub's start in the CI controller (ADR-4463, "The life of a start and of
a release"): each test holds cells of that table, and none lets a check run that nobody with the right ordered at that
head, or run twice.

`Launches` is the runner's real area (`agent_runner.ci.area.Area`) with nothing but the launch itself replaced: it
counts the executions the area really begins, also after it forgot a check (`KEEP_S`) or was restarted. A test that only
counts distinct keys would not see a second execution of the same key."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci import controller as controller_module
from agent_runner.ci.area import Area, Check
from agent_runner.ci.controller import HELD, LEDGER, PULL_LEFT, UNRELEASED, Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown, LinkRefused, LinkUnreached

from .kit import SHA, WG
from .test_controller import DEFINITION, NEW, _statuses
from .test_controller_elsewhere import URL, LinkingGitHub
from .test_starts_controller import (
    DRAFT,
    FIFTH,
    FOURTH,
    KEY,
    MIXED,
    NO_ROOM,
    OTHER,
    START,
    THIRD,
    Hub,
    StartsLink,
    _follow,
    _followed,
    _pass_over,
    _restarted,
    _setup,
    _started,
    _ticks,
    _unreviewed,
    outside_start,
    past_start,
    rerun,
    start,
)


@dataclass
class Launches(Area):
    """The runner's area; `launched` names the key of every execution it began."""

    launched: list[str] = field(default_factory=list)

    def _start(self, found: Check) -> None:
        self.launched.append(found.key)

    def finish(self, state: str = "failed") -> None:
        for found in self.checks.values():
            if found.ended_at is None:
                found.end(state, exit_code=1)
                found.ended_at = self.clock()


class AreaLink(StartsLink):
    """The hub's starts beside a real area: `check`, `joined`, `result` and `cancel` are the area's own."""

    def __init__(self, hub: Hub, spool: Path) -> None:
        super().__init__(hub)
        self.spool = spool
        self.now = [0.0]
        self.launched: list[str] = []
        self.restart()

    def restart(self) -> None:
        """The runner starts again: its record of every check is gone."""
        made = Launches(workvms=None, enqueue_audit=None, log=[].append, spool=self.spool)  # type: ignore[arg-type]
        made.clock = lambda: self.now[0]
        made.launched = self.launched
        self.area = made

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op not in ("check", "joined", "result", "cancel"):
            return await super().call(op, **body)
        self.calls.append((op, body))
        if self.fail.get(op):
            raise self.fail[op].pop(0)
        answer = dict(await getattr(self.area, op)(body))
        if self.lose_check and op in ("check", "joined"):
            raise LinkDown("ConnectionResetError")
        return answer


def _real(tmp_path: Path, definition: bytes = DEFINITION) -> tuple[Controller, AreaLink, Any, list[float], list[str]]:
    """A controller beside a real area whose head has no Review 1."""
    control, _link, github, clock, logs = _setup(tmp_path, definition=definition)
    link = AreaLink(Hub(), tmp_path / "spool")
    control.link = link
    link.first[SHA] = link.first[NEW] = False
    link.schedule = {"attempts": 3, "backoff_s": [30], "reasons": ["runner_restarted"]}
    _ticks(control, clock, 2)
    assert link.launched == []
    return control, link, github, clock, logs


@pytest.mark.parametrize("restart", [False, True], ids=["same controller", "controller restarted"])
@pytest.mark.parametrize("forgot", ["nothing", "the end long ago", "everything"])
def test_a_spent_release_starts_one_check_whatever_the_runner_forgot(
    tmp_path: Path, forgot: str, restart: bool
) -> None:
    """Review 2 of #4463, a security defect at `4fd86805`: the runner took the released check and its answer was lost;
    once the runner had forgotten the check - it ended over an hour ago (`KEEP_S`), or the runner restarted - the same
    key was asked for again with `check`, and the area ran the unreviewed check a second time. Now it is only asked for
    with `joined`, which starts nothing. An admin's new start is a new release and runs it once more."""
    control, link, github, clock, logs = _real(tmp_path)
    link.lose_check = True
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    assert len(link.launched) == 1
    if restart:
        control, clock = _restarted(tmp_path, link, github)
        _ticks(control, clock, 2)
    link.area.finish()
    if forgot == "the end long ago":
        link.now[0] += link.area.keep_s + 1.0
        asyncio.run(link.area._prune())
        assert link.area.checks == {}
    elif forgot == "everything":
        link.restart()
    link.lose_check = False
    _ticks(control, clock, 12)  # past the hub's retry schedule as well
    assert (len(link.launched), len(link.ops("check")), control.past_review) == (1, 1, {})
    if forgot != "nothing" and not restart:
        assert "ci.release_lost number=7 check=lint" in logs
    link.hub.starts[THIRD] = rerun(THIRD)
    _ticks(control, clock, 4)
    assert (link.hub.ended[THIRD][0], len(link.launched)) == ("taken", 1)  # a member's waits for the Review 1
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    _ticks(control, clock, 2)
    assert len(link.launched) == len(set(link.launched)) == 2


def test_a_check_that_arrives_after_the_runner_said_there_is_none_starts_nothing(tmp_path: Path) -> None:
    """The first `check` was still on its way when the runner answered `joined`: the key is closed by that answer, so
    the late one is refused, and the closed key is forgotten after `KEEP_S` like a check."""
    link = AreaLink(Hub(), tmp_path)
    (tmp_path / "head.tar.gz").write_bytes(b"x")
    spec = {"name": "lint", "command": "ruff", "cwd": ".", "cpus": 1, "timeout_seconds": 60}
    ids = dict.fromkeys(("org_id", "wg_id", "task_id", "session_id"), START)
    asked = {"owner": ids, "archive": "head.tar.gz", "check": spec, "key": "a/b#7@c/d/lint"}
    assert asyncio.run(link.area.joined({"key": asked["key"]})) == {"check_id": None}
    with pytest.raises(LinkRefused) as refused:
        asyncio.run(link.area.check(asked))
    assert (refused.value.code, link.launched) == ("key_closed", [])
    link.now[0] += link.area.keep_s + 1.0
    started = asyncio.run(link.area.check(asked))
    assert (asyncio.run(link.area.joined({"key": asked["key"]})), len(link.launched)) == (started, 1)
    for broken in ({}, {"key": 7}, {"key": "with space"}):
        with pytest.raises(LinkRefused):
            asyncio.run(link.area.joined(broken))


@pytest.mark.parametrize("then", ["the Review 1", "a new start of an admin"])
@pytest.mark.parametrize("repeats", [False, True], ids=["no retry", "the hub's retry"])
@pytest.mark.parametrize("how", ["closed", "superseded"])
def test_a_head_that_came_back_after_a_lost_release_starts_its_light_check(
    tmp_path: Path, how: str, repeats: bool, then: str
) -> None:
    """Review 1 of #4463 at `c7e3b180`: the runner answered `joined` with nothing and closed the key of a light check.
    The pull request left and came back within the hour, and the head's new run used the same key: refused `key_closed`,
    the check ended `error` although the head had its Review 1. It starts under the next key, without a new order."""
    control, link, github, clock, _logs = _real(tmp_path, MIXED)  # `unit` is its one light check
    if not repeats:
        link.schedule = None
    link.lose_check = True
    given = {**past_start(), "checks": ["unit"]}
    assert _pass_over(control, link, clock, given) == ("taken", None)
    link.restart()
    link.lose_check = False
    _ticks(control, clock, 3)
    assert (len(link.launched), len(link.area.closed), control.past_review) == (1, 1, {})
    _leaves(control, github, clock, how)
    if then == "the Review 1":
        link.first[SHA] = True
        _ticks(control, clock, 6)
    else:
        assert _pass_over(control, link, clock, {**past_start(FOURTH), "checks": ["unit"]}) == ("taken", None)
        _ticks(control, clock, 4)
    assert len(link.launched) == len(set(link.launched)) == 2
    assert all("/unit" in key for key in link.launched)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")


def test_a_release_spent_on_a_closed_key_goes_to_the_next_one(tmp_path: Path) -> None:
    """The runner refused the start, so nothing began: the release starts its one check under the next key."""
    control, link, _github, clock, logs = _real(tmp_path)
    link.hub.starts[START] = start(checks=("lint",))
    _ticks(control, clock, 2)
    head = control.heads[KEY]
    [run] = [run for run in head.runs if run.check.name == "lint"]
    assert asyncio.run(link.area.joined({"key": control._key(head, run)})) == {"check_id": None}
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    _ticks(control, clock, 3)
    assert "ci.check_refused number=7 check=lint code=key_closed" in logs
    assert (len(link.ops("check")), len(link.launched), control.past_review) == (2, 1, {})
    assert link.launched[0].endswith("/lint#1")


@pytest.mark.parametrize("code", ["unknown_op", "internal"])
def test_a_runner_that_cannot_say_starts_nothing(tmp_path: Path, code: str) -> None:
    """A runner from before `joined` refuses it: the release is lost and the check ends, held for the Review 1. Any
    other refusal is asked again."""
    control, link, _github, clock, logs = _real(tmp_path)
    link.lose_check = True
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.fail["joined"], link.lose_check = [LinkRefused(code)], False
    _ticks(control, clock, 6)
    assert (len(link.launched), len(link.ops("check")), control.past_review) == (1, 1, {})
    assert ("ci.release_lost number=7 check=lint" in logs) is (code == "unknown_op")


def test_a_start_that_never_left_keeps_its_release(tmp_path: Path) -> None:
    """The runner's socket could not be opened, so nothing was asked: the release waits and starts its check once."""
    control, link, _github, clock, _logs = _real(tmp_path)
    link.fail["check"] = [LinkUnreached("ConnectionRefusedError")] * 3
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    _ticks(control, clock, 3)
    assert (len(link.launched), link.ops("joined"), control.past_review) == (1, [], {})


def _leaves(control: Controller, github: Any, clock: list[float], how: str) -> None:
    """The pull request closes, or gets another head, and comes back with the head it had."""
    before = github.open
    github.open = [] if how == "closed" else [replace(before[0], head_sha=NEW)]
    _ticks(control, clock, 2)
    github.open = before


@pytest.mark.parametrize("restart", [False, True], ids=["same controller", "controller restarted"])
@pytest.mark.parametrize("how", ["closed", "superseded"])
def test_a_lost_answer_to_taken_releases_nothing_once_the_pull_request_left(
    tmp_path: Path, how: str, restart: bool
) -> None:
    """Review 2 of #4463, a security defect at `4fd86805`: the hub recorded `taken`, its answer was lost, and the pull
    request closed while the repeats failed too. Opened again with the same head, the hub answered the repeat and the
    controller rebuilt the release, so the check ran on a bypass the closure had ended."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past, link.lose = past_start(), {OTHER}, 9
    _ticks(control, clock, 2)
    assert (link.hub.ended[OTHER][0], control.start_intents[OTHER].end) == ("taken", "taken")
    _leaves(control, github, clock, how)
    assert OTHER not in control.start_intents or control.start_intents[OTHER].end == PULL_LEFT
    if restart:
        control, clock = _restarted(tmp_path, link, github)
    link.lose = 0
    _ticks(control, clock, 4)
    assert (control.start_intents, control.past_review, _started(link)) == ({}, {}, [])
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _started(link) == [(7, SHA, "lint")]


@pytest.mark.parametrize("how", ["closed", "superseded"])
def test_a_start_not_taken_yet_ends_for_good_once_the_pull_request_left(tmp_path: Path, how: str) -> None:
    """The start waits for the poll to follow its draft when the pull request leaves. The hub lists such a start no
    more, and listed it again when the pull request was back within the hour: the controller ends it at the hub, also
    when that answer is lost first."""
    control, link, github, clock, _logs = _setup(tmp_path)
    link.first[SHA] = link.first[NEW] = False
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    _ticks(control, clock, 3)
    assert (link.hub.ended, link.hub.waiting) == ({}, [(OTHER, "head_not_synced")])
    link.hub.hidden, link.lose = {OTHER}, 1
    _leaves(control, github, clock, how)
    link.hub.hidden = set()
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 4)
    assert link.hub.ended == {OTHER: ("refused", "pull_request_left", "device-a")}
    assert (control.start_intents, control.past_review, _started(link)) == ({}, {}, [])


def test_a_start_of_a_head_the_younger_list_does_not_show_is_over(tmp_path: Path) -> None:
    """A poll reads the starts before the pull requests, so a list without the start's head says that the head left,
    also when no poll saw it before: `taken` is never asked, and the head that comes needs a new start."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past = past_start() | {"head_sha": NEW}, {OTHER}
    _ticks(control, clock, 1)
    assert link.ops("start_end") == [{"start_id": OTHER, "outcome": "refused", "reason": PULL_LEFT}]
    github.open = [replace(github.open[0], head_sha=NEW)]
    _ticks(control, clock, 3)
    assert (link.hub.ended[OTHER][:2], _started(link)) == (("refused", PULL_LEFT), [])
    assert _pass_over(control, link, clock, past_start(FOURTH) | {"head_sha": NEW}) == ("taken", None)
    assert _started(link) == [(7, NEW, "lint")]


def test_a_spent_release_ends_with_the_pull_request(tmp_path: Path) -> None:
    """Sent, the answer lost, and then closed: opened again, nothing of the release is left, and a member's order of the
    check waits for the Review 1."""
    control, link, github, clock, _logs = _real(tmp_path)
    link.lose_check = True
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    _leaves(control, github, clock, "closed")
    link.lose_check = False
    link.hub.starts[THIRD] = start(THIRD, checks=("lint",))
    _ticks(control, clock, 5)
    assert (link.hub.ended[THIRD][0], len(link.launched), control.past_review) == ("taken", 1, {})


@pytest.mark.parametrize("crash", [False, True])
def test_taken_is_asked_only_once_the_ledger_holds_the_intent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, crash: bool
) -> None:
    """Review 2 of #4463: a controller that asked for `taken` without the intent on the disk and then died left a start
    the hub showed as taken and nobody carried out."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    with monkeypatch.context() as broken:
        broken.setattr(Controller, "ledger", property(lambda _self: tmp_path / "gone" / LEDGER))
        _ticks(control, clock, 3)
        assert (link.ops("start_end"), link.hub.ended, control.start_intents[OTHER].end) == ([], {}, None)
    if crash:
        control, clock = _restarted(tmp_path, link, github)
    _ticks(control, clock, 4)
    assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [(7, SHA, "lint")])
    assert len(link.ops("start_end")) == 1


def test_a_head_reviewed_meanwhile_needs_no_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Review 1 came while the released check waited for room: it starts by that, also while the ledger cannot be
    written, and the release is over."""
    control, link, _github, clock, _logs = _unreviewed(tmp_path)
    link.fits = dict(NO_ROOM)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    assert control.past_review[KEY].runs == {"lint": 0}
    link.fits, link.first[SHA] = {}, True
    monkeypatch.setattr(Controller, "ledger", property(lambda _self: tmp_path / "gone" / LEDGER))
    _ticks(control, clock, 1)
    assert (7, SHA, "lint") in _started(link)
    assert control.past_review == {}


def test_a_release_that_ends_while_it_waits_is_said(tmp_path: Path) -> None:
    """A member's rerun gives the waiting check a new key, which has no release: the log and the check's status say so,
    and an admin's new start takes the words back."""
    control, link, github, clock, logs = _unreviewed(tmp_path)
    link.fits = dict(NO_ROOM)
    assert _pass_over(control, link, clock, past_start()) == ("taken", None)
    link.hub.starts[THIRD] = rerun(THIRD)
    _ticks(control, clock, 4)
    assert "ci.release_dropped number=7 check=lint reason=new_key" in logs
    assert _statuses(github, "agent/lint")[-1] == ("pending", f"{HELD}; {UNRELEASED}")
    link.fits = {}
    _ticks(control, clock, 2)
    assert _started(link) == []
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _started(link) == [(7, SHA, "lint")]
    assert _statuses(github, "agent/lint")[-1] == ("pending", "running")


class Counted:
    """The app's calls at GitHub; `reads` counts every one that is no status the controller writes."""

    def __init__(self, github: Any) -> None:
        self.github = github
        self.reads: Counter[str] = Counter()

    def __getattr__(self, name: str) -> Any:
        found = getattr(self.github, name)
        if not asyncio.iscoroutinefunction(found) or name == "status":
            return found

        async def counted(*args: Any, **kwargs: Any) -> Any:
            self.reads[name] += 1
            return await found(*args, **kwargs)

        return counted


ADMITTED = {
    "outside": outside_start(OTHER),
    "outside, a rerun": outside_start(OTHER, rerun=True),
    "past review": past_start(),
    "by an admin": outside_start(OTHER, by_admin=True, outside=False, wg=THIRD),
}
"""Every kind of start the hub refused before ADR-4463."""


ORDINARY = {
    "outside": start(checks=("lint",)),
    "outside, a rerun": rerun(START),
    "past review": start(checks=("lint",)),
    "by an admin": start(checks=("lint",)),
}
"""The start of the same checks the hub took on `develop`."""
TRANSFERS = ("archive", "archive_url")
"""The calls that bring the code of the head; every other one of `Counted` reads a fact."""


def _facts(reads: Counter[str]) -> dict[str, int]:
    return {name: count for name, count in reads.items() if name not in TRANSFERS}


def _transfers(reads: Counter[str]) -> list[int]:
    return [reads[name] for name in TRANSFERS]


def _reads(
    tmp_path: Path, given: dict[str, Any], case: str, *, past: bool, added: bool = True
) -> tuple[Counter[str], StartsLink]:
    """The calls at GitHub of one course of polls with the start `given`; `past`: one past the missing Review 1;
    `added`: the hub refused it before ADR-4463. A followed head is a draft whose checks only an order starts, except
    across a restart: the poll then follows a pull request ready for review by itself."""
    followed = case == "followed"
    control, link, github, clock, _logs = _followed(tmp_path, reviewed=not past) if followed else _setup(tmp_path)
    counted = Counted(github)
    control.github = counted
    link.first[SHA] = not past
    if "no room" in case:
        github.open = [Pull(7, SHA, "develop")]
        link.fits = dict(NO_ROOM)
    _ticks(control, clock, 3)
    link.hub.starts[given["id"]] = given
    if added:
        (link.past if past else link.beyond).add(given["id"])
    _ticks(control, clock, 4)
    if "restart" in case:
        control, clock = _restarted(tmp_path, link, counted)
        link.fits = {}
    _ticks(control, clock, 6)
    return counted.reads, link


@pytest.mark.parametrize("case", ["draft", "followed", "followed, no room, restart", "draft, restart"])
@pytest.mark.parametrize("kind", list(ADMITTED))
def test_a_start_the_hub_refused_before_reads_no_fact_and_fetches_what_an_ordinary_one_does(
    tmp_path: Path, kind: str, case: str
) -> None:
    """KONZEPT E-93, Reviews of #4463: the same polls read the same facts at GitHub with the start and without it, and
    on a followed head the code of the check is fetched exactly as often as for an ordinary start. At `4fd86805` the
    start of an unlabelled draft read the definition; at `c7e3b180` the poll fetched the code of every head ahead. A
    draft nobody follows stays so, and the hub is told what the start waits for. A restart ends an admin's start past
    the review rule in every case."""
    past = kind == "past review"
    revoked = past and "restart" in case
    with_it, link = _reads(tmp_path / "with", ADMITTED[kind], case, past=past)
    twin = {**ADMITTED[kind], "head_sha": "f" * 40}  # of a head the pull request does not have: it starts nothing
    without, other = _reads(tmp_path / "without", twin, case, past=past)
    assert _facts(with_it) == _facts(without)
    assert [body["reason"] for body in other.ops("start_end")] == ([PULL_LEFT] if past else [])
    if "draft" in case:
        assert (with_it, _started(link)) == (without, [])
        assert {ident: end[:2] for ident, end in link.hub.ended.items()} == (
            {OTHER: ("refused", PULL_LEFT)} if revoked else {}
        )
        assert set(link.hub.waiting) == {(OTHER, "head_not_synced")}
        # said once by each controller that waits for it
        assert len(link.hub.waiting) == (2 if "restart" in case and not past else 1)
        return
    ordinary, usual = _reads(tmp_path / "ordinary", ORDINARY[kind], case, past=False, added=False)
    assert _transfers(with_it) == _transfers(ordinary)
    assert link.hub.ended[OTHER][:2] == usual.hub.ended[START][:2]
    assert link.hub.ended[OTHER][0] == "taken"
    if revoked:
        assert _started(link) == []  # the restart ended what waited for room
    else:
        assert "lint" in {name for _number, _sha, name in _started(link)}


@pytest.mark.parametrize("added", [False, True], ids=["ordinary", "refused before"])
def test_the_code_is_fetched_when_a_check_is_queued_and_dropped_when_all_ended(tmp_path: Path, added: bool) -> None:
    """The regular poll of a followed head whose checks ended, or that has none queued, fetches nothing ahead and keeps
    nothing on the disk, whoever may start one later; the poll that queues a check fetches the code."""
    control, link, github, clock, _logs = _followed(tmp_path)
    spool, given = tmp_path / "spool", outside_start if added else lambda ident, checks: start(ident, checks=checks)
    _ticks(control, clock, 3)
    assert (control.heads[KEY].archive, github.archives) == (None, [])
    for count, (ident, name) in enumerate(((START, "unit"), (OTHER, "lint")), 1):
        link.hub.starts[ident] = given(ident, checks=(name,))
        link.beyond |= {ident} if added else set()
        _ticks(control, clock, 2)
        assert (len(github.archives), len(list(spool.glob("*.tar.gz")))) == (count, 1)
        link.finish(f"ck-{count:012d}")
        _ticks(control, clock, 3)
        assert (len(github.archives), list(spool.glob("*.tar.gz"))) == (count, [])
    assert _started(link) == [(7, SHA, "unit"), (7, SHA, "lint")]


class Elsewhere(StartsLink):
    """No room on this device, and another device of the workgroup has some (`capacity` with the owner)."""

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op != "capacity":
            return await super().call(op, **body)
        return {"fits": True, "elsewhere": True} if "owner" in body else {"fits": False, "reason": "slot"}


@pytest.mark.parametrize("kind", [None, *(kind for kind in ADMITTED if "rerun" not in kind)])
def test_its_check_takes_the_room_of_another_device_as_an_ordinary_one_does(tmp_path: Path, kind: str | None) -> None:
    """The download link is the address of the same transfer: GitHub is asked for it only when the check goes there."""
    control, _link, _github, clock, _logs = _setup(tmp_path)
    link, github = Elsewhere(Hub()), LinkingGitHub(tmp_path / "spool")
    github.open = [DRAFT]
    control.link, control.github = link, github
    link.first[SHA] = kind != "past review"
    _follow(control, link, clock)
    given = start(OTHER, checks=("lint",)) if kind is None else {**ADMITTED[kind], "checks": ["lint"]}
    past = kind == "past review"
    link.hub.starts[OTHER] = given
    if kind is not None:
        (link.past if past else link.beyond).add(OTHER)
    _ticks(control, clock, 4)
    assert [body["fetch"] for body in link.ops("check")] == [{"url": URL}]
    assert (len(github.linked), len(github.archives)) == (1, 1)


def test_the_poll_that_follows_the_head_takes_the_start_that_waited(tmp_path: Path) -> None:
    """The label `ci` makes the poll follow the draft, and the start goes on by itself. The report of what it waits for
    is given again only when the hub did not take it. A fetch of the code that fails holds the head and with it the
    start: the next poll fetches again, and the hub is told nothing."""
    control, link, github, clock, logs = _setup(tmp_path)
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER), {OTHER}
    link.fail["start_end"] = [LinkDown("x"), LinkRefused("hub_unavailable"), LinkRefused("request_invalid")]
    _ticks(control, clock, 6)
    assert (len(link.ops("start_end")), link.hub.waiting, _started(link)) == (3, [], [])  # an older hub: told, not kept
    assert "ci.start_waits number=7 reason=head_not_synced" in logs
    github.fail["archive"] = ["server_error"] * 2
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 6)
    assert logs.count("ci.github_failed call=archive error=server_error") == 2
    assert (link.hub.ended[OTHER][0], link.hub.waiting) == ("taken", [])
    assert _started(link) == [(7, SHA, "unit"), (7, SHA, "lint")]  # the label starts both, the start none twice
    assert control.unfollowed == {}


@pytest.mark.parametrize("past", [False, True], ids=["by an admin", "past review"])
def test_a_release_waits_while_the_code_cannot_be_fetched(tmp_path: Path, past: bool) -> None:
    """The start is taken, and its order and release wait for the fetch: the check starts once."""
    control, link, github, clock, _logs = _followed(tmp_path, reviewed=not past)
    github.fail["archive"] = ["server_error"] * 3
    link.hub.starts[OTHER] = past_start() if past else outside_start(OTHER, by_admin=True)
    (link.past if past else link.beyond).add(OTHER)
    _ticks(control, clock, 3)
    assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [])
    _ticks(control, clock, 5)
    assert (_started(link), control.past_review) == ([(7, SHA, "lint")], {})


@pytest.mark.parametrize("name", ["unit", "lint"])
def test_an_ordinary_start_beside_it_follows_the_draft_as_before(tmp_path: Path, name: str) -> None:
    """A start the hub took before ADR-4463 follows its head as on develop; the other one then finds it followed. Both
    end `taken`, and a check both order runs once."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER), {OTHER}
    _ticks(control, clock, 2)
    assert link.hub.waiting == [(OTHER, "head_not_synced")]
    link.hub.starts[START] = start(checks=(name,))
    _ticks(control, clock, 4)
    link.finish("ck-000000000001")
    _ticks(control, clock, 4)
    assert [link.hub.ended[ident][0] for ident in (START, OTHER)] == ["taken", "taken"]
    assert sorted(check for _number, _sha, check in _started(link)) == sorted({name, "lint"})


def test_the_check_of_such_a_start_waits_in_the_ledger_until_the_poll_follows_the_head(tmp_path: Path) -> None:
    """The start was taken while the poll followed the draft for another one, and the controller restarts: the queued
    check gives no reason to follow the draft, and runs once the poll follows it again."""
    control, link, github, clock, _logs = _followed(tmp_path)
    link.fits = dict(NO_ROOM)
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER), {OTHER}
    _ticks(control, clock, 4)
    assert link.hub.ended[OTHER][0] == "taken"
    control, clock = _restarted(tmp_path, link, github)
    link.fits, fetched = {}, len(github.archives)
    _ticks(control, clock, 3)
    assert (control.heads, _started(link), len(github.archives)) == ({}, [], fetched)
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 3)
    assert sorted(name for _number, _sha, name in _started(link)) == ["lint", "unit"]


def test_an_admins_start_in_a_core_repository_needs_no_comparison_of_the_workgroup(tmp_path: Path) -> None:
    """The hub judged the workgroup itself, as for every member's start there, and says that it did (`outside`)."""
    control, link, _github, clock, _logs = _followed(tmp_path)
    given = outside_start(OTHER, by_admin=True, outside=False, wg=THIRD)
    link.hub.starts[OTHER], link.beyond = given, {OTHER}
    _ticks(control, clock, 4)
    assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [(7, SHA, "lint")])


@pytest.mark.parametrize("wg", [WG, THIRD], ids=["the bearer's", "another's"])
@pytest.mark.parametrize(
    "marks",
    [{"outside": True, "by_admin": False}, {"outside": True, "by_admin": True}, {"by_admin": True}],
    ids=["this hub", "both words", "a hub that does not say where"],
)
def test_an_admins_start_outside_the_core_repositories_counts_only_for_the_workgroup_that_bears_the_run(
    tmp_path: Path, marks: dict[str, Any], wg: str
) -> None:
    """Review 2 of #4470, a security defect at `21c95d3e`: the hub takes an admin's start there in the workgroup it
    believes to bear the checks, and marked it `by_admin`; the controller then dropped the workgroup, so the checks ran
    on the account of the workgroup whose session had created the pull request, which nobody had asked for."""
    control, link, _github, clock, _logs = _followed(tmp_path)
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER, wg=wg, **marks), {OTHER}
    _ticks(control, clock, 4)
    if wg == WG:
        assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [(7, SHA, "lint")])
    else:
        assert (link.hub.ended[OTHER][:2], _started(link)) == (("refused", "other_workgroup"), [])


OLDER = {"repo": KEY[0], "number": 7, "sha": SHA}
"""What a ledger names of the head."""


@pytest.mark.parametrize(
    ("mark", "bearers", "starts"),
    [({}, [], False), ({}, [["lint", WG]], True), ({"scoped": True}, [], True)],
    ids=["an older controller's", "with its workgroup", "this controller's"],
)
def test_an_order_the_ledger_keeps_of_a_start_without_a_workgroup_waits_only_with_one(
    tmp_path: Path, mark: dict[str, Any], bearers: list[list[str]], starts: bool
) -> None:
    """Review 1 of #4503, a security defect, one step after the start itself: the hub had confirmed the start of a
    controller from before the hub's word `outside`, and its order waited in the ledger without a workgroup. Only this
    controller's own entry (`scoped`) or a named workgroup lets it start; the poll follows the draft for an ordinary
    start that orders nothing."""
    control, link, _github, clock, logs = _setup(tmp_path)
    ledger: dict[str, Any] = {
        "heads": [],
        "cancels": {},
        "orders": [],
        "pending": [{**OLDER, "names": ["lint"]}],
        "poll_only": [{**OLDER, "orders": ["lint"], "runs": [], **mark}],
        "bearers": [[KEY[0], 7, SHA, bearers]] if bearers else [],
    }
    (tmp_path / "spool" / LEDGER).write_text(json.dumps(ledger), encoding="utf-8")
    link.hub.starts[FIFTH] = start(FIFTH, checks=("gone",))
    _ticks(control, clock, 6)
    assert _started(link) == ([(7, SHA, "lint")] if starts else [])
    assert ("ci.order_unproven number=7 checks=1" in logs) is (not starts)


def test_of_an_older_ledger_s_orders_only_those_without_a_workgroup_are_dropped(tmp_path: Path) -> None:
    """Review 2 of #5085: one entry of an older controller with an order a workgroup is named for and one without. Only
    the second goes, from the pending orders as well, and its check is borne by nobody until a new start."""
    control, link, _github, clock, logs = _setup(tmp_path)
    ledger: dict[str, Any] = {
        "heads": [],
        "cancels": {},
        "orders": [],
        "pending": [{**OLDER, "names": ["lint", "unit"]}],
        "poll_only": [{**OLDER, "orders": ["lint", "unit"], "runs": []}],
        "bearers": [[KEY[0], 7, SHA, [["lint", WG]]]],
    }
    (tmp_path / "spool" / LEDGER).write_text(json.dumps(ledger), encoding="utf-8")
    link.hub.starts[FIFTH] = start(FIFTH, checks=("gone",))
    _ticks(control, clock, 6)
    assert _started(link) == [(7, SHA, "lint")]
    assert "ci.order_unproven number=7 checks=1" in logs
    assert control.bearers == {KEY: (SHA, {"lint": WG, "unit": controller_module.NOBODY})}
    kept = control.poll_only.get(KEY)
    assert kept is None or "unit" not in kept.orders


def test_an_older_ledger_s_none_for_the_check_without_a_workgroup_lifts_nothing(tmp_path: Path) -> None:
    """Review 1 of #5414: where the older ledger named a workgroup for another check of the head, that controller wrote
    the check of the start without a workgroup as None. It was read as lifted and the check started; it is borne by
    nobody like every other such check."""
    control, link, _github, clock, logs = _setup(tmp_path)
    ledger: dict[str, Any] = {
        "heads": [],
        "cancels": {},
        "orders": [],
        "pending": [{**OLDER, "names": ["lint"]}],
        "poll_only": [{**OLDER, "orders": ["lint"], "runs": []}],
        "bearers": [[KEY[0], 7, SHA, [["unit", WG], ["lint", None]]]],
    }
    (tmp_path / "spool" / LEDGER).write_text(json.dumps(ledger), encoding="utf-8")
    link.hub.starts[FIFTH] = start(FIFTH, checks=("gone",))
    _ticks(control, clock, 6)
    assert _started(link) == []
    assert "ci.order_unproven number=7 checks=1" in logs
    assert control.bearers == {KEY: (SHA, {"unit": WG, "lint": controller_module.NOBODY})}


def test_the_ledger_drops_a_mark_that_does_not_fit() -> None:
    kept = controller_module.PollOnly(SHA, {"lint", "!unit"}, {"lint"})
    assert controller_module.poll_only_of(kept.entry(KEY)) == (KEY, kept)
    # an older controller kept "every heavy check" beside them, which orders nothing any more
    older = {**kept.entry(KEY), "orders": ["*", "!unit", "lint"]}
    assert controller_module.poll_only_of(older) == (KEY, kept)
    for broken in ({"sha": "x"}, {"orders": "lint"}, {"orders": ["!!"]}, {"runs": "lint"}, {"repo": 7}):
        assert controller_module.poll_only_of({**kept.entry(KEY), **broken}) is None
    assert controller_module.poll_only_of("x") is None
