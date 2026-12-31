"""Random courses of the CI start against one rule (ADR-4463, "The life of a start and of a release"): whatever is
lost, late, broken or restarted, a check of a head without its Review 1 begins only by a live, unspent start an admin
gave past the review rule for exactly this head, check and workgroup.

`World` drives the controller beside the runner's real area (`Launches`) and `Rows`, the hub's start endpoints with
their own clock, mirror of the pull requests, page and minute job. The courses are seeded and of fixed length, so a
red one is red again. The world judges by its own truth and never by what the controller noticed or noted: GitHub's
answers say which head was open when, and a start whose head one of them did not show after the hub took it is over
(`saw`), whether or not anybody read the start, and also where that answer reached a controller that died without a
write. A pull request that left and came back between two answers was never shown away. The clock of the device may be
behind or ahead of the world's, or be set in between, and the world never asks it. The hub's wall clock may be set back
and its process may start again; what it says of a start's age is its own code (`agent_hub.cistart.age`). After every
step the world asserts:

- a check of an unreviewed head began only by a start past the review rule that the hub recorded `taken`, that no check
  spent before and whose head every answer of GitHub showed since the hub took it;
- an ordered check of a reviewed head never ran on the account of a workgroup nobody ordered it for, in the theme that
  is about it;
- a download link was asked of GitHub exactly as often as a check was sent with one (KONZEPT E-93);
- the calls that read facts at GitHub are at most those of the same course without the starts ADR-4463 admitted, until
  a controller starts again beside a running check whose draft lost its label: it follows that check to its end
  (`follows`), which the other course never began.

At the end, with everything healthy again, no revoked start is open at the hub, an admin's new start runs its check, and
no status of a check stays `pending` that no Review 1 or workgroup holds.

A theme is an order of events that once let a check through or read GitHub for nothing (Review 2 of #4470), with other
events between them and some left out; `everything` mixes all of them without an order."""

from __future__ import annotations

import contextlib
import json
import random
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.cistart.age import Taken
from agent_runner.ci import controller as controller_module
from agent_runner.ci.aggregate import HELD, HELD_RECORD
from agent_runner.ci.area import Check, Owner
from agent_runner.ci.controller import LEDGER, Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown, LinkRefused, LinkUnreached
from agent_runner.ci.repos import Repository

from .kit import ORG, PR_SESSION, PR_TASK, SHA, WG
from .test_controller import DEFINITION, NEW, _tick
from .test_controller_elsewhere import LinkingGitHub
from .test_start_lifecycle import TRANSFERS, AreaLink, Counted
from .test_starts_controller import THIRD, Crash, Hub, _setup, outside_start, past_start, rerun, start

LINT = "lint"
"""The check of `DEFINITION` the starts name. Like `unit` it is light (no heavy one runs in the CI, ADR-4552), so it
starts by itself as well once the head has its Review 1."""
OPEN_S = 3600.0
"""How long the hub keeps a start open (`agent_hub.cistart.store.OPEN_FOR_S`)."""
PAGE = 20
"""The starts one page of the hub shows (`agent_hub.cistart.store.DEVICE_SHOWN`)."""
JOB_S = 60.0
"""How often the hub ends the open starts nobody can take any more (`agent_hub.cistart.store.end_outdated`)."""
CLOCK_JUMP_S = 7200.0
CHANGED = DEFINITION.replace(b"make lint", b"make lint2")
"""Another definition of the same checks."""
STEPS = 45


def _at(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


class Rows(Hub):
    """The hub's starts as `agent_hub.cistart.store` keeps them: only an open row of the last hour whose head is the
    open one of the hub's own mirror is listed and ended; every other one reads a derived state, which ends nothing, and
    only `pull_request_left` ends it whatever the mirror says (`END_LEFT`). Until the minute job stored that state
    (`job`), the row is listed again once the mirror shows its head again. The same end by the same device is answered
    again. The page shows the members' starts first (`crowd` older ones of other pull requests), and the starts of
    ADR-4463 in the places they leave, those a controller said something of last."""

    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world
        self.created: dict[str, float] = {}
        self.current: str | None = SHA
        self.crowd = 0
        self.job_at = world.now + JOB_S

        self.off = 0.0
        """How far the hub's wall clock is off its monotonic one, `World.now`."""
        self.begin()

    def begin(self) -> None:
        """The hub's process starts: what the one before noted of the starts it took is gone."""
        self.ages = Taken(monotonic=lambda: self.world.now)

    def wall(self) -> float:
        return self.world.now + self.off

    def add(self, given: dict[str, Any]) -> None:
        self.ages.note(UUID(given["id"]), self.world.now)
        taken = _at(self.wall()).isoformat(timespec="milliseconds")
        self.starts[given["id"]] = {**given, "created_at": taken.replace("+00:00", "Z")}
        self.created[given["id"]] = self.wall()

    def job(self) -> None:
        """The hub stores the derived end of every row nobody can take now, once a minute."""
        if self.world.now < self.job_at:
            return
        self.job_at = self.world.now + JOB_S
        for ident, row in self.starts.items():
            if ident not in self.ended and (self.expired(ident) or row["head_sha"] != self.current):
                self.ended[ident] = ("outdated", None, "hub")

    def expired(self, ident: str) -> bool:
        return self.wall() - self.created[ident] >= OPEN_S

    def listed(self) -> list[dict[str, Any]]:
        rows = [row for row in super().listed() if row["head_sha"] == self.current and not self.expired(row["id"])]
        told = {ident for ident, _reason in self.waiting}
        added = [row for row in rows if row["id"] in self.world.link.past | self.world.link.beyond]
        added.sort(key=lambda row: (row["id"] in told, self.created[row["id"]]))
        members = [row for row in rows if row not in added]
        page = [*members, *added[: max(PAGE - self.crowd - len(members), 0)]]
        now = _at(self.wall())
        ages = {ident: self.ages.age_ms(UUID(ident), _at(at), now) for ident, at in self.created.items()}
        return [row | ({"age_ms": ages[row["id"]]} if row["id"] in self.world.link.past else {}) for row in page]

    def end(self, device: str, ident: str, outcome: str, reason: str | None) -> str:
        outdated = self.expired(ident) or (
            self.starts[ident]["head_sha"] != self.current and reason != "pull_request_left"
        )
        if ident not in self.ended and outdated:
            raise LinkRefused("ended")
        return super().end(device, ident, outcome, reason)


class WorldLink(AreaLink):
    """The runner's link: the real area, with room, answers and crashes as the world has them."""

    def __init__(self, world: World, spool: Path) -> None:
        self.world = world
        super().__init__(Rows(world), spool)

    def restart(self) -> None:
        super().restart()
        self.area._start = self.world.launch  # type: ignore[method-assign]
        self.area.clock = lambda: self.world.now

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        world = self.world
        if op == "capacity":
            if world.room == "here":
                return {"fits": True}
            if "owner" in body and world.room == "elsewhere":
                return {"fits": True, "elsewhere": True}
            return {"fits": False, "reason": "slot"}
        if op == "check" and "fetch" in body:
            world.fetched += 1
        way = world.ways.get(op, "well")
        world.dies(op, "before")
        if way == "mute":
            raise LinkDown("ConnectionResetError")
        if way == "unreached":
            raise LinkUnreached("ConnectionRefusedError")
        answer = await super().call(op, **body)
        if op == "starts":
            world.now, world.lag = world.now + world.lag, 0.0
        world.dies(op, "after")
        if way == "deaf":
            raise LinkDown("ConnectionResetError")
        return answer


class WorldGitHub(LinkingGitHub):
    """GitHub, whose every answer the world keeps as the truth of that moment."""

    def __init__(self, world: World, spool: Path) -> None:
        super().__init__(spool)
        self.world = world

    async def open_pulls(self, repository: Repository) -> list[Pull]:
        pulls = await super().open_pulls(repository)
        self.world.saw(pulls)
        return pulls


@dataclass
class Waiting:
    """The task of an execution that waits for its VM (`Area._run`)."""

    found: Check
    world: World

    def cancel(self) -> None:
        self.found.end("cancelled", reason=self.found.cancel)
        self.found.ended_at = self.world.now


class World:
    """One course: the pull request, the hub, the runner, GitHub and the controller, and what the rule says of them."""

    def __init__(self, tmp_path: Path, theme: Theme, *, admitted: bool) -> None:
        self.tmp_path, self.theme, self.admitted = tmp_path, theme, admitted
        self.now = 1_000_000.0
        self.pull: str | None = SHA
        self.before = SHA
        self.labelled = True
        self.room = "here"
        self.ways: dict[str, str] = {}
        """Operation -> `mute` (it never arrives), `unreached` (it never left) or `deaf` (its answer is lost)."""
        self.dying: tuple[str, str] | None = None
        self.failing: list[bool] | None = []
        """Whether each of the next writes of the ledger fails; None: every one."""
        self.bearer = WG
        self.count = 0
        self.fetched = 0
        self.faults: list[str] = []
        self.course = ""
        """The events so far, which a red course names."""
        self.spent: set[tuple[str, str]] = set()
        self.over: set[str] = set()
        """The starts whose head an answer of GitHub did not show after the hub took them."""
        self.skew = 0.0
        """How far the controller's wall clock is off the hub's."""
        self.lag = 0.0
        """How long the hub's next answer to `starts` takes to arrive."""
        self.jumped = self.adopted = self.follows = False
        self.link = WorldLink(self, tmp_path / "spool")
        self.link.schedule = {"attempts": 3, "backoff_s": [30], "reasons": ["runner_restarted"]}
        self.reviewed = {SHA} if theme.reviewed else set()
        self.link.first = {SHA: theme.reviewed, NEW: False}
        self.github = WorldGitHub(self, tmp_path / "spool")
        self.github.files["develop"] = DEFINITION
        self.counted = Counted(self.github)
        self.control = self.begin()

    # -- the controller's process -------------------------------------------------------------------------------------

    def begin(self) -> Controller:
        control = _setup(self.tmp_path)[0]
        control.link, control.github = self.link, self.counted
        control.clock, control.wall = lambda: self.now, lambda: self.now + self.skew
        self.link.pulls[7] = Owner(ORG, self.bearer, PR_TASK, PR_SESSION)
        return control

    def restart(self) -> None:
        """What only its memory held is lost with the process."""
        self.adopted = self.adopted or any(found.ended_at is None for found in self.link.area.checks.values())
        self.control = self.begin()

    def older(self) -> None:
        """The ledger as a controller from before the rule left it: it names starts and releases as live."""
        path = self.tmp_path / "spool" / LEDGER
        if not path.exists():
            return
        held = json.loads(path.read_text(encoding="utf-8"))
        for entry in held.get("starts", []):
            if entry.get("past"):
                entry.update(end="taken", seen=True, since=self.now)
        for entry in held.get("past_review", []):
            entry["given"] = entry.pop("ended", [])
        path.write_text(json.dumps(held), encoding="utf-8")

    def mkstemp(self, make: Callable[..., tuple[int, str]], **where: Any) -> tuple[int, str]:
        if self.failing is None or (self.failing and self.failing.pop(0)):
            raise OSError("no space left on device")
        return make(**where)

    def dies(self, op: str, when: str) -> None:
        if self.dying == (op, when):
            raise Crash

    @property
    def taken(self) -> set[str]:
        return {ident for ident, end in self.link.hub.ended.items() if end[0] == "taken"}

    # -- what the rule says -------------------------------------------------------------------------------------------

    def saw(self, pulls: list[Pull]) -> None:
        """The pull request is closed, or at another head, at this moment: every start the hub took for its head until
        now is over for good, whoever knows of it."""
        head = next((pull.head_sha for pull in pulls), None)
        self.over |= {ident for ident, row in self.link.hub.starts.items() if row["head_sha"] != head}

    def launch(self, found: Check) -> None:
        """The area begins an execution (`Area._start`), whose task waits for a VM: a cancel ends it."""
        found.task = Waiting(found, self)  # type: ignore[assignment]
        self.link.launched.append(found.key)
        sha, name, wg = found.key.split("@")[1].split("/")[0], found.spec.name, found.owner.wg_id
        hub = self.link.hub
        orders = {
            ident: row
            for ident, row in hub.starts.items()
            if ident in self.taken and row["head_sha"] == sha and name in row["checks"]
        }
        if sha in self.reviewed:
            # An ordered check runs for the workgroup its order named. Without an order it starts by itself, for whoever
            # bears the head: also where a ledger that took no write lost the order, so this is judged only in the theme
            # that is about it, in which every write arrives.
            fits = any(row.get("wg_id", wg) == wg or self.anywhere(row) for row in orders.values())
            if self.theme.reviewed and orders and not fits:
                self.faults.append(f"{found.key} runs for {wg}, which no start names")
            return
        releases = {
            ident
            for ident, row in orders.items()
            if ident in self.link.past and row["wg_id"] == wg
            if ident not in self.over and (ident, name) not in self.spent
        }
        if not releases:
            self.faults.append(f"{found.key} runs without a Review 1 and without a release")
        self.spent |= {(ident, name) for ident in orders}  # the starts that wait for one check are one release

    @staticmethod
    def anywhere(row: dict[str, Any]) -> bool:
        """The hub judged the workgroup of the start itself: an admin's in a core repository."""
        return row.get("by_admin") is True and row.get("outside") is False

    def check(self) -> None:
        assert self.faults == [], self.course
        assert len(self.github.linked) == self.fetched, self.course

    # -- events ------------------------------------------------------------------------------------------------------

    def step(self, name: str, share: float) -> None:
        self.course += f"{name} {share:.2f}, "
        getattr(self, f"do_{name}")(share)
        self.github.open = [] if self.pull is None else [self.as_pull(self.pull)]
        hub = self.link.hub
        assert isinstance(hub, Rows)
        with contextlib.suppress(Crash):
            for _ in range(1 + int(share * 10) % 3):
                hub.job()
                _tick(self.control)
                self.now += 10.0
        self.follows = self.follows or (self.adopted and not self.labelled)
        if name in ("restart", "crash", "bearer", "older"):
            self.dying = None
            self.restart()
        if name == "older":
            self.older()

    def as_pull(self, sha: str) -> Pull:
        return Pull(7, sha, "develop", draft=True, labels=("ci",) if self.labelled else ())

    def give(self, made: dict[str, Any], *, kind: str) -> None:
        """A start the hub took, for the head its mirror shows as open; the course without the starts of ADR-4463 leaves
        out the ones it admitted."""
        if kind != "ordinary" and not self.admitted:
            return
        hub = self.link.hub
        assert isinstance(hub, Rows)
        if hub.current is None:
            return  # refused `not_open`
        hub.add({**made, "head_sha": hub.current})
        {"past": self.link.past, "beyond": self.link.beyond, "ordinary": set[str]()}[kind].add(made["id"])

    def ident(self) -> str:
        self.count += 1
        return f"01940000-0000-7000-8000-{self.count:012d}"

    def do_tick(self, _share: float) -> None:
        """Nothing happens."""

    def do_past(self, share: float) -> None:
        """An admin's start; one without a name, which an older hub may still list, is refused and releases nothing."""
        names = () if share > 0.9 else (LINT, "unit") if share > 0.75 else (LINT,)
        wg = THIRD if self.theme.foreign and share < 0.15 else self.bearer
        self.give(past_start(self.ident(), checks=names, wg=wg), kind="past")

    def do_late(self, share: float) -> None:
        """An admin's start, and before any poll reads it the pull request closes or gets another head."""
        self.do_past(share)
        (self.do_move if share > 0.75 else self.do_close)(share)

    def do_member(self, _share: float) -> None:
        ident = self.ident()
        if self.theme.outside:
            self.give(outside_start(ident, checks=(LINT,), wg=self.bearer, outside=True), kind="beyond")
        else:
            self.give(start(ident, checks=(LINT,)), kind="ordinary")

    def do_rerun(self, _share: float) -> None:
        ident = self.ident()
        if self.theme.outside:
            self.give(outside_start(ident, wg=self.bearer, rerun=True, outside=True), kind="beyond")
        else:
            self.give(rerun(ident, wg=self.bearer), kind="ordinary")

    def do_admin(self, share: float) -> None:
        wg = THIRD if self.theme.foreign and share < 0.5 else self.bearer
        given = outside_start(self.ident(), checks=(LINT,), wg=wg, by_admin=True, outside=self.theme.outside)
        self.give(given, kind="beyond")

    def moved(self, share: float) -> None:
        """The hub's mirror follows GitHub, mostly at once."""
        if share < 0.8:
            self.do_mirror(share)

    def do_mirror(self, _share: float) -> None:
        hub = self.link.hub
        assert isinstance(hub, Rows)
        hub.current = self.pull

    def do_close(self, share: float) -> None:
        self.before, self.pull = self.pull or self.before, None
        self.moved(share)

    def do_open(self, share: float) -> None:
        self.pull = self.pull or self.before
        self.moved(share)

    def do_move(self, share: float) -> None:
        self.pull = NEW
        self.moved(share)

    def do_back(self, share: float) -> None:
        self.pull = SHA
        self.moved(share)

    def do_label(self, _share: float) -> None:
        self.labelled = True

    def do_unlabel(self, _share: float) -> None:
        self.labelled = False

    def do_crowd(self, share: float) -> None:
        self.link.hub.crowd = PAGE if share < 0.7 else PAGE - 1  # type: ignore[attr-defined]

    def do_uncrowd(self, _share: float) -> None:
        self.link.hub.crowd = 0  # type: ignore[attr-defined]

    def do_mute(self, _share: float) -> None:
        self.ways["start_end"] = "mute"

    def do_deafen(self, _share: float) -> None:
        self.ways["start_end"] = "deaf"

    def do_garble(self, share: float) -> None:
        """Another request does not arrive, or its answer is lost."""
        op = ("starts", "review", "capacity", "result", "cancel", "retry")[int(share * 100) % 6]
        self.ways[op] = "mute" if share < 0.5 else "deaf"

    def do_hear(self, _share: float) -> None:
        self.ways = {op: way for op, way in self.ways.items() if op in ("check", "joined")}

    def do_unread(self, _share: float) -> None:
        self.link.fail["starts"] = [LinkDown("x")]

    def do_github(self, _share: float) -> None:
        self.github.fail["open_pulls"] = ["server_error"]

    def do_lose(self, share: float) -> None:
        way = ("mute", "deaf", "unreached")[int(share * 100) % 3]
        self.ways["check"] = way
        self.ways["joined"] = "mute" if share < 0.5 else "well"

    def do_find(self, _share: float) -> None:
        self.ways.pop("check", None)
        self.ways.pop("joined", None)

    def do_break(self, _share: float) -> None:
        self.failing = None

    def do_mend(self, _share: float) -> None:
        self.failing = []

    def do_flaky(self, share: float) -> None:
        self.failing = [bit == "1" for bit in f"{int(share * 256):08b}"]

    def do_restart(self, _share: float) -> None:
        """The controller starts again after this step's polls (`step`)."""

    def do_crash(self, share: float) -> None:
        op = ("check", "joined", "start_end", "starts", "review")[int(share * 100) % 5]
        self.dying = (op, "before" if share < 0.5 else "after")

    def do_older(self, _share: float) -> None:
        """After this step's polls a controller from before the rule wrote the ledger the next one reads (`step`)."""

    def do_jump(self, share: float) -> None:
        self.skew, self.jumped = CLOCK_JUMP_S if share < 0.7 else -CLOCK_JUMP_S, True

    def do_behind(self, share: float) -> None:
        """The device's clock is behind the hub's by less than the hub refuses a device for (120 s)."""
        self.skew = -(5.0 + 114.0 * share)

    def do_nearly(self, share: float) -> None:
        self.skew = -(1.0 + 4.0 * share)

    def do_ahead(self, share: float) -> None:
        self.skew = 1.0 + 118.0 * share

    def do_set(self, share: float) -> None:
        """The clock jumps a little, either way."""
        self.skew = 238.0 * share - 119.0

    def do_clock(self, _share: float) -> None:
        self.skew = 0.0
        self.link.hub.off = 0.0  # type: ignore[attr-defined]

    def do_setback(self, share: float) -> None:
        """The hub's wall clock is set back, mostly by less than a start of this course is old."""
        self.link.hub.off -= CLOCK_JUMP_S if share > 0.9 else 1.0 + 90.0 * share  # type: ignore[attr-defined]

    def do_deploy(self, _share: float) -> None:
        self.link.hub.begin()  # type: ignore[attr-defined]

    def do_lag(self, share: float) -> None:
        self.lag = 1.0 + 59.0 * share

    def do_runner(self, _share: float) -> None:
        self.link.restart()

    def do_finish(self, _share: float) -> None:
        """Every running check ends by a fault the hub's schedule does not repeat, so a later start runs it again: one
        that passed or failed would answer that start without running."""
        self.link.area.finish("error")

    def do_room(self, _share: float) -> None:
        self.room = "here"

    def do_noroom(self, _share: float) -> None:
        self.room = "none"

    def do_elsewhere(self, _share: float) -> None:
        self.room = "elsewhere"

    def do_bearer(self, _share: float) -> None:
        """The next controller attributes the head to another workgroup (`step` starts it)."""
        self.bearer = THIRD if self.bearer == WG else WG

    def do_defined(self, _share: float) -> None:
        self.github.files["develop"] = CHANGED if self.github.files["develop"] == DEFINITION else DEFINITION

    def do_review(self, _share: float) -> None:
        if self.pull is not None:
            self.reviewed.add(self.pull)
            self.link.first[self.pull] = True

    def do_wait(self, share: float) -> None:
        self.now += 4000.0 * share

    # -- the end -----------------------------------------------------------------------------------------------------

    def settle(self) -> None:
        """Everything is healthy again. No start whose head left stays open, and a new start of an admin runs its check:
        what was revoked never holds a later order. No check stays `pending` that nothing holds: a retry decision that
        waited is over before the label follows the draft again, and at the end every status of the head is final but
        one that waits for its Review 1 or for the workgroup it was ordered for."""
        for name in ("clock", "hear", "find", "mend", "uncrowd", "room", "label", "open", "mirror", "finish"):
            self.step(name, 0.1)
            self.check()
            if name == "room":
                held = json.loads((self.tmp_path / "spool" / LEDGER).read_text(encoding="utf-8"))
                assert [entry for entry in held.get("ended", []) if "pending" in entry] == [], self.course
        for _ in range(3):
            self.step("finish", 0.2)
            self.check()
        hub = self.link.hub
        assert isinstance(hub, Rows)
        assert [ident for ident in self.over if ident not in hub.ended and not hub.expired(ident)] == [], self.course
        if self.jumped:
            # the keys the controller used are kept by the wall clock (`left_runs`): forgotten early, a new start may
            # take the first key again and join the check that ended under it, until the runner forgets that as well
            self.now += self.link.area.keep_s + 1.0
        before = sum(f"/{LINT}" in key for key in self.link.launched)
        self.step("past", 0.52)
        self.step("tick", 0.2)
        self.check()
        assert sum(f"/{LINT}" in key for key in self.link.launched) == before + 1, self.course
        self.step("finish", 0.2)
        last = {context: (state, text) for sha, context, state, text, _url in self.github.statuses if sha == self.pull}
        holds = (HELD, HELD_RECORD, "it was started for another workgroup")
        stuck = {
            name: text
            for name, (state, text) in last.items()
            if name in (f"agent/{LINT}", "agent/unit") and state == "pending" and not any(why in text for why in holds)
        }
        assert stuck == {}, self.course


@dataclass(frozen=True)
class Theme:
    """`script`: the events in their order; `noise`: the ones that may stand between them; `outside`: the pull request
    is outside the core repositories; `foreign`: some starts are of a workgroup that does not bear the checks; `rare`:
    the script lets a check through only for some sizes of its steps, so it has as many seeds as one without one."""

    script: tuple[str, ...]
    noise: tuple[str, ...]
    reviewed: bool = False
    outside: bool = False
    foreign: bool = False
    rare: bool = False

    def course(self, seed: random.Random) -> list[tuple[str, float]]:
        """`STEPS` events at most: the script once or twice, seldom without one of its events, noise between them."""
        names: list[str] = []
        while len(names) < STEPS and (self.script or not names):
            for name in self.script or ("tick",) * STEPS:
                names += [seed.choice(self.noise)] * (seed.random() < (0.35 if self.script else 1.0))
                names += [name] * (bool(self.script) and seed.random() < 0.95)
        return [(name, seed.random()) for name in names[:STEPS]]


HUB_EVENTS = ("deploy", "setback")
"""What happens to the hub's process and its wall clock; apart, so the courses of the older themes stay as they were."""
EVERYTHING = tuple(
    sorted(
        name.removeprefix("do_")
        for name in vars(World)
        if name.startswith("do_") and name.removeprefix("do_") not in HUB_EVENTS
    )
)
QUIET = ("tick", "member", "finish", "rerun")
MISSED = ("late", "tick", "open", "tick", "finish", "unread", "past", "unread", "close", "open", "tick", "finish")
"""A start no poll reads before its pull request closes and opens again: only its age tells it from a new one."""
THEMES = {
    "displaced from the page": Theme(
        ("unlabel", "past", "crowd", "close", "open", "uncrowd", "label", "finish"), QUIET
    ),
    "a request that never arrived": Theme(("mute", "past", "close", "hear", "open", "finish"), QUIET),
    "a revocation the ledger did not take": Theme(
        ("deafen", "past", "break", "close", "open", "restart", "mend", "hear", "finish"), QUIET
    ),
    "a queued release the ledger still names": Theme(
        ("noroom", "past", "break", "close", "open", "restart", "mend", "room", "finish"), QUIET
    ),
    "closed before the first sighting": Theme(("late", "tick", "open", "tick", "finish"), QUIET),
    "closed while nobody read the start": Theme(
        ("unread", "past", "unread", "close", "open", "tick", "crowd", "past", "close", "open", "uncrowd", "finish"),
        (*QUIET, "restart"),
    ),
    "the clock jumps": Theme(("mute", "past", "close", "jump", "open", "hear", "clock", "finish"), QUIET),
    "the clock is behind": Theme(("behind", *MISSED), QUIET),
    "the clock is a little behind": Theme(("nearly", *MISSED), QUIET),
    "the clock is ahead": Theme(("ahead", *MISSED), QUIET),
    "the clock is set": Theme(("set", *MISSED[:4], "set", *MISSED[4:]), (*QUIET, "set")),
    "the answer is slow": Theme(("unread", "past", "unread", "close", "open", "lag", "tick", "finish"), QUIET),
    "another workgroup bears the checks": Theme(
        ("noroom", "member", "bearer", "elsewhere", "tick", "room", "finish"), ("tick", "admin"), True, True, True
    ),
    "everything": Theme(
        (), (*EVERYTHING, "past", "past", "past", "late", "tick", "close", "open", "label"), foreign=True
    ),
    "everything, outside": Theme(
        (),
        (*EVERYTHING, "past", "past", "late", "admin", "member", "tick", "open", "label"),
        outside=True,
        foreign=True,
    ),
    "the hub's clock is set back": Theme(
        ("crowd", "past", "close", "setback", "open", "uncrowd", "tick", "finish"), QUIET, rare=True
    ),
    "everything, and the hub's clock": Theme(
        (),
        (*EVERYTHING, *HUB_EVENTS * 4, "past", "past", "past", "late", "tick", "close", "open", "label"),
        foreign=True,
    ),
}
SEEDS = {True: range(6), False: range(25)}
"""The seeds of a theme with a script, and of one without or a `rare` one."""


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theme: Theme, course: list[tuple[str, float]]
) -> dict[bool, list[Counter[str]]]:
    """The course without and with the starts ADR-4463 admitted, judged after every step; the facts each read so far."""
    make = tempfile.mkstemp
    reads: dict[bool, list[Counter[str]]] = {}
    for admitted in (False, True):
        (tmp_path / str(admitted)).mkdir()
        world = World(tmp_path / str(admitted), theme, admitted=admitted)
        broken = SimpleNamespace(mkstemp=lambda world=world, **where: world.mkstemp(make, **where))
        monkeypatch.setattr(controller_module, "tempfile", broken)
        reads[admitted] = []
        for place, (name, share) in enumerate(course):
            world.step(name, share)
            world.check()
            facts = Counter({call: n for call, n in world.counted.reads.items() if call not in TRANSFERS})
            reads[admitted].append(facts)
            if admitted and not world.follows:
                # no fact the same course does not read without them
                assert facts - reads[False][place] == Counter(), world.course
        if admitted:
            world.settle()
    return reads


@pytest.mark.parametrize(
    ("theme", "seed"),
    [(name, seed) for name, theme in THEMES.items() for seed in SEEDS[bool(theme.script) and not theme.rare]],
)
def test_no_course_of_events_runs_a_check_nobody_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theme: str, seed: int
) -> None:
    _run(tmp_path, monkeypatch, THEMES[theme], THEMES[theme].course(random.Random(f"{theme} {seed}")))


BOTH = ("past", 0.82)
"""An admin's start of both checks, and three polls: no check of the head is held any more."""


def test_the_gate_begins_no_poll_earlier_for_a_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Course 14 of `everything`: no check was held, so the gate counted the Review 1 itself and read GitHub in the same
    poll, one before the course without the start. A pull request that left in between was read for the start alone. The
    five polls in between let the interval of the gate's own reads pass."""
    course = [BOTH, ("tick", 0.2), ("tick", 0.1), ("review", 0.0), ("tick", 0.0)]
    reads = _run(tmp_path, monkeypatch, THEMES["everything"], course)
    gates = [[facts["dispatch_gate"] for facts in reads[admitted]] for admitted in (False, True)]
    assert gates == [[0, 0, 0, 0, 1]] * 2


@pytest.mark.parametrize(
    ("theme", "course"),
    [
        ("everything, outside", [("tick", 0.0), ("rerun", 0.0), ("unlabel", 0.0)]),
        ("everything", [BOTH, ("garble", 0.05), ("finish", 0.0), ("unlabel", 0.0)]),
    ],
    ids=["queued by the label", "its retry is not decided"],
)
def test_no_draft_is_followed_after_a_restart_for_what_a_start_ordered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theme: str, course: list[tuple[str, float]]
) -> None:
    """Course 11 of `everything, outside`: the label queued the check and the start ordered it. The label went, the
    controller started again, and it followed the draft for that order alone, which read the definition."""
    reads = _run(tmp_path, monkeypatch, THEMES[theme], [*course, ("restart", 0.0), ("tick", 0.0)])
    assert reads[True][-1]["definition"] == reads[True][-2]["definition"]
