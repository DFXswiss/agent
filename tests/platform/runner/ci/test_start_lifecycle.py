"""The whole life of an admin's release and of a hub's start in the CI controller (ADR-4463, "The life of a start and of
a release"): each test holds cells of that table, and none lets a check run that nobody with the right ordered at that
head, or run twice.

`Launches` is the runner's real area (`agent_runner.ci.area.Area`) with nothing but the launch itself replaced: it
counts the executions the area really begins, also after it forgot a check (`KEEP_S`) or was restarted. A test that only
counts distinct keys would not see a second execution of the same key."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci import controller as controller_module
from agent_runner.ci.area import Area, Check
from agent_runner.ci.controller import HELD, LEDGER, UNRELEASED, Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown, LinkRefused, LinkUnreached

from .kit import SHA
from .test_controller import DEFINITION, HEAVY_DEFINITION, NEW, _statuses
from .test_starts_controller import (
    FOURTH,
    KEY,
    MIXED,
    NO_ROOM,
    OTHER,
    START,
    THIRD,
    Hub,
    StartsLink,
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

HEAVY_ONLY = MIXED.replace(b'"kind": "light"', b'"kind": "heavy"')
"""No light check, so nothing but the regular poll itself waits for the head's archive."""
DRAFT = Pull(7, SHA, "develop", draft=True)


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


def _real(tmp_path: Path, definition: bytes = MIXED) -> tuple[Controller, AreaLink, Any, list[float], list[str]]:
    """A controller beside a real area whose head has no Review 1."""
    control, _link, github, clock, logs = _setup(tmp_path, definition=definition)
    link = AreaLink(Hub(), tmp_path / "spool")
    control.link = link
    link.first[SHA] = link.first[NEW] = False
    reasons = ["runner_restarted"]
    link.schedule = {"attempts": 3, "backoff_s": [30], "reasons": reasons, "heavy": {"attempts": 2, "reasons": reasons}}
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
        link.area._prune()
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
    assert (link.hub.ended[OTHER][0], control.start_intents[OTHER].over) == ("taken", False)
    _leaves(control, github, clock, how)
    assert control.start_intents[OTHER].over is True
    if restart:
        control, clock = _restarted(tmp_path, link, github)
    link.lose = 0
    _ticks(control, clock, 4)
    assert (control.start_intents, control.past_review, _started(link)) == ({}, {}, [])
    assert _pass_over(control, link, clock, past_start(FOURTH)) == ("taken", None)
    assert _started(link) == [(7, SHA, "lint")]


@pytest.mark.parametrize("how", ["closed", "superseded"])
def test_a_start_not_taken_yet_ends_for_good_once_the_pull_request_left(tmp_path: Path, how: str) -> None:
    """The start waits for the head's archive when the pull request leaves. The hub lists such a start no more, and
    listed it again when the pull request was back within the hour: the controller ends it at the hub, also when that
    answer is lost first."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=HEAVY_ONLY)
    link.first[SHA] = link.first[NEW] = False
    github.fail["archive"] = ["server_error"] * 4
    link.hub.starts[OTHER], link.past = past_start(), {OTHER}
    _ticks(control, clock, 3)
    assert (link.hub.ended, link.hub.waiting) == ({}, [(OTHER, "archive_not_synced")])
    link.hub.hidden, link.lose = {OTHER}, 1
    _leaves(control, github, clock, how)
    link.hub.hidden = set()
    github.fail.clear()
    _ticks(control, clock, 4)
    assert link.hub.ended == {OTHER: ("refused", "pull_request_left", "device-a")}
    assert (control.start_intents, control.past_review, _started(link)) == ({}, {}, [])


def test_a_head_the_hub_knows_before_the_controller_is_no_closure(tmp_path: Path) -> None:
    """The hub stores a start for a head this controller's list does not show yet: the start waits for the next one."""
    control, link, github, clock, _logs = _unreviewed(tmp_path)
    link.hub.starts[OTHER], link.past = past_start() | {"head_sha": NEW}, {OTHER}
    _ticks(control, clock, 2)
    assert (link.ops("start_end"), control.start_intents[OTHER].seen) == ([], False)
    github.open = [replace(github.open[0], head_sha=NEW)]
    _ticks(control, clock, 3)
    assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [(7, NEW, "lint")])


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
    "outside, every heavy one": outside_start(OTHER, checks=()),
    "outside, a rerun": outside_start(OTHER, rerun=True),
    "past review": past_start(),
    "by an admin": outside_start(OTHER, by_admin=True, wg=THIRD),
}
"""Every kind of start the hub refused before ADR-4463."""


def _reads(
    tmp_path: Path, given: dict[str, Any], case: str, definition: bytes, *, past: bool
) -> tuple[Counter[str], StartsLink]:
    """The calls at GitHub of one course of polls with the start `given`; `past`: one past the missing Review 1."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=definition)
    counted = Counted(github)
    control.github = counted
    link.first[SHA] = not past
    if "draft" in case:
        github.open = [DRAFT]
    if "no room" in case:
        link.fits = dict(NO_ROOM)
    _ticks(control, clock, 3)
    link.hub.starts[OTHER] = given
    (link.past if past else link.beyond).add(OTHER)
    _ticks(control, clock, 4)
    if "restart" in case:
        control, clock = _restarted(tmp_path, link, counted, definition)
        link.fits = {}
    _ticks(control, clock, 6)
    return counted.reads, link


@pytest.mark.parametrize("definition", [MIXED, HEAVY_DEFINITION], ids=["mixed", "heavy only"])
@pytest.mark.parametrize("case", ["draft", "followed", "followed, no room, restart", "draft, restart"])
@pytest.mark.parametrize("kind", list(ADMITTED))
def test_a_start_the_hub_refused_before_causes_no_read_of_github(
    tmp_path: Path, kind: str, case: str, definition: bytes
) -> None:
    """KONZEPT E-93, Review 2 of #4463: the same polls ask GitHub for exactly the same with the start and without it. At
    `4fd86805` the start of an unlabelled draft read the definition and fetched the archive. A draft nobody follows
    stays so, and the hub is told what the start waits for; on a followed head the check starts."""
    past = kind == "past review"
    with_it, link = _reads(tmp_path / "with", ADMITTED[kind], case, definition, past=past)
    twin = {**ADMITTED[kind], "head_sha": "f" * 40}  # of a head the pull request does not have: it starts nothing
    without, other = _reads(tmp_path / "without", twin, case, definition, past=past)
    assert (with_it, other.ops("start_end")) == (without, [])
    if "draft" in case:
        assert (_started(link), link.hub.ended) == ([], {})
        assert set(link.hub.waiting) == {(OTHER, "head_not_synced")}
        assert len(link.hub.waiting) == (2 if "restart" in case else 1)  # said once by each controller
    elif kind == "outside, a rerun":
        assert link.hub.ended[OTHER][:2] == ("refused", "unknown_check")  # no heavy check for the first time
    else:
        assert link.hub.ended[OTHER][0] == "taken"
        assert "lint" in {name for _number, _sha, name in _started(link)} or "every" in kind
        assert _started(link) != []


def test_the_regular_poll_that_follows_the_head_takes_the_start_that_waited(tmp_path: Path) -> None:
    """The label `ci` makes the poll follow the draft and bring its archive; the start goes on by itself. The report of
    what it waits for is given again only when the hub did not take it."""
    control, link, github, clock, logs = _setup(tmp_path)
    github.open = [DRAFT]
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER), {OTHER}
    link.fail["start_end"] = [LinkDown("x"), LinkRefused("hub_unavailable"), LinkRefused("request_invalid")]
    _ticks(control, clock, 6)
    assert (len(link.ops("start_end")), link.hub.waiting, _started(link)) == (3, [], [])  # an older hub: told, not kept
    assert "ci.start_waits number=7 reason=head_not_synced" in logs
    github.fail["archive"] = ["server_error"] * 2
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 3)
    assert link.hub.waiting == [(OTHER, "archive_not_synced")]
    _ticks(control, clock, 3)
    assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [(7, SHA, "lint")])
    assert control.unfollowed == {}


def test_an_ordinary_start_beside_it_follows_the_draft_as_before(tmp_path: Path) -> None:
    """A start the hub took before ADR-4463 follows its head and fetches the archive as on develop; the other one then
    finds both."""
    control, link, github, clock, _logs = _setup(tmp_path)
    github.open = [DRAFT]
    link.hub.starts[START] = start(checks=("unit",))
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER), {OTHER}
    _ticks(control, clock, 4)
    link.finish("ck-000000000001")
    _ticks(control, clock, 3)
    assert _started(link) == [(7, SHA, "unit"), (7, SHA, "lint")]


def test_the_check_of_such_a_start_waits_in_the_ledger_until_the_poll_follows_the_head(tmp_path: Path) -> None:
    """The start was taken while the head had the label, and the controller restarts after the label went: the queued
    check gives no reason to follow the draft, and runs once the poll follows it again."""
    control, link, github, clock, _logs = _setup(tmp_path)
    github.open = [replace(DRAFT, labels=("ci",))]
    link.fits = dict(NO_ROOM)
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER), {OTHER}
    _ticks(control, clock, 4)
    assert link.hub.ended[OTHER][0] == "taken"
    github.open = [DRAFT]
    control, clock = _restarted(tmp_path, link, github, HEAVY_DEFINITION)
    link.fits, fetched = {}, len(github.archives)
    _ticks(control, clock, 3)
    assert (control.heads, _started(link), len(github.archives)) == ({}, [], fetched)
    github.open = [replace(DRAFT, labels=("ci",))]
    _ticks(control, clock, 3)
    assert _started(link) == [(7, SHA, "lint")]


def test_an_admins_start_in_a_core_repository_needs_no_comparison_of_the_workgroup(tmp_path: Path) -> None:
    """The hub judged the workgroup itself, as for every member's start there."""
    control, link, _github, clock, _logs = _setup(tmp_path)
    link.hub.starts[OTHER], link.beyond = outside_start(OTHER, by_admin=True, wg=THIRD), {OTHER}
    _ticks(control, clock, 4)
    assert (link.hub.ended[OTHER][0], _started(link)) == ("taken", [(7, SHA, "lint")])


def test_the_archives_of_ended_heads_are_kept_up_to_a_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The regular poll keeps the archive of a followed head whose checks all ended, for a start that comes later; past
    the bound the oldest head loses its own, and the poll does not fetch it again while there is no room."""
    control, link, github, clock, _logs = _setup(tmp_path, definition=DEFINITION)
    github.open = [Pull(7, SHA, "develop"), Pull(8, NEW, "develop")]
    size = len(b"tar.gz of " + SHA.encode())
    monkeypatch.setattr(controller_module, "KEPT_ARCHIVES_MAX", size)
    _ticks(control, clock, 2)
    for check_id in list(link.results):
        link.finish(check_id)
    _ticks(control, clock, 3)
    assert [control.heads[(KEY[0], number)].archive is None for number in (7, 8)] == [True, False]
    assert len(github.archives) == 2
    assert sorted(path for path in (tmp_path / "spool").glob("*.tar.gz")) == [control.heads[(KEY[0], 8)].archive]
    monkeypatch.setattr(controller_module, "KEPT_ARCHIVES_MAX", 2 * size)
    _ticks(control, clock, 1)
    assert control.heads[KEY].archive is not None


def test_the_ledger_drops_a_mark_that_does_not_fit() -> None:
    kept = controller_module.PollOnly(SHA, {"lint", "!unit"}, {"lint"})
    assert controller_module.poll_only_of(kept.entry(KEY)) == (KEY, kept)
    for broken in ({"sha": "x"}, {"orders": "lint"}, {"orders": ["!!"]}, {"runs": "lint"}, {"repo": 7}):
        assert controller_module.poll_only_of({**kept.entry(KEY), **broken}) is None
    assert controller_module.poll_only_of("x") is None
