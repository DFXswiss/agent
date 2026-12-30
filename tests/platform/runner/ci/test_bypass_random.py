"""Random courses of the CI start against one rule (ADR-4463, "The life of a start and of a release"): whatever is
lost, late, broken or restarted, a check of a head without its Review 1 begins only by a live, unspent start an admin
gave past the review rule for exactly this head, check and workgroup.

`World` drives the controller beside the runner's real area (`Launches`) and `Rows`, the hub's start endpoints with
their own clock, mirror of the pull requests and page. The courses are seeded and of fixed length, so a
red one is red again. After every step the world asserts:

- a check of an unreviewed head began only by a start past the review rule that the hub recorded `taken`, that no check
  spent before and that no poll of this controller had seen leave;
- a check of a reviewed head never ran on the account of a workgroup nobody ordered it for;
- a download link was asked of GitHub exactly as often as a check was sent with one (KONZEPT E-93);
- the calls that read facts at GitHub are at most those of the same course without the starts ADR-4463 admitted.

At the end, with everything healthy again, no revoked start is open at the hub, and an admin's new start runs its check.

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
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.ci import controller as controller_module
from agent_runner.ci.area import Check, Owner
from agent_runner.ci.controller import LEDGER, Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkDown, LinkRefused, LinkUnreached
from agent_runner.ci.repos import Repository

from .kit import ORG, PR_SESSION, PR_TASK, SHA, WG
from .test_controller import NEW, _tick
from .test_controller_elsewhere import LinkingGitHub
from .test_start_lifecycle import TRANSFERS, AreaLink, Counted
from .test_starts_controller import MIXED, THIRD, Crash, Hub, _setup, outside_start, past_start, rerun, start

HEAVY = "lint"
"""The heavy check of `MIXED`."""
OPEN_S = 3600.0
"""How long the hub keeps a start open (`agent_hub.cistart.store.OPEN_FOR_S`)."""
CHANGED = MIXED.replace(b"make lint", b"make lint2")
"""Another definition of the same checks."""
STEPS = 45


class Rows(Hub):
    """The hub's starts as `agent_hub.cistart.store` keeps them: only an open row of the last hour whose head is the
    open one of the hub's own mirror is listed and ended; every other one reads a derived state, which ends nothing, and
    only `pull_request_left` ends it whatever the mirror says (`END_LEFT`)."""

    def __init__(self, world: World) -> None:
        super().__init__()
        self.world = world
        self.created: dict[str, float] = {}
        self.current: str | None = SHA
        self.crowded = False

    def add(self, given: dict[str, Any]) -> None:
        self.starts[given["id"]] = given
        self.created[given["id"]] = self.world.now

    def expired(self, ident: str) -> bool:
        return self.world.now - self.created[ident] >= OPEN_S

    def listed(self) -> list[dict[str, Any]]:
        rows = [row for row in super().listed() if row["head_sha"] == self.current and not self.expired(row["id"])]
        # a full page shows none of the starts past the review rule: older ones of the same kind stand before them
        return [row for row in rows if not (self.crowded and row["id"] in self.world.link.past)]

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
        world.dies(op, "after")
        if way == "deaf":
            raise LinkDown("ConnectionResetError")
        if op == "starts":
            world.page = {str(found["id"]) for found in answer["past_review"]}
        return answer


class WorldGitHub(LinkingGitHub):
    """GitHub, which tells the world what each poll saw."""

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
        self.page: set[str] = set()
        self.noted: set[str] = set()
        self.seen: set[str] = set()
        self.revoked: set[str] = set()
        self.link = WorldLink(self, tmp_path / "spool")
        reasons = ["runner_restarted"]
        self.link.schedule = {
            "attempts": 3,
            "backoff_s": [30],
            "reasons": reasons,
            "heavy": {"attempts": 2, "reasons": reasons},
        }
        self.reviewed = {SHA} if theme.reviewed else set()
        self.link.first = {SHA: theme.reviewed, NEW: False}
        self.github = WorldGitHub(self, tmp_path / "spool")
        self.github.files["develop"] = MIXED
        self.counted = Counted(self.github)
        self.control = self.begin()

    # -- the controller's process -------------------------------------------------------------------------------------

    def begin(self) -> Controller:
        control = _setup(self.tmp_path)[0]
        control.link, control.github = self.link, self.counted
        control.clock = control.wall = lambda: self.now
        self.link.pulls[7] = Owner(ORG, self.bearer, PR_TASK, PR_SESSION)
        return control

    def restart(self) -> None:
        """A start whose note never reached the ledger is unknown to the next process, and so is what this one saw of
        it: it was never asked for either, since `taken` is asked only once the ledger holds the note."""
        path = self.tmp_path / "spool" / LEDGER
        held = json.loads(path.read_text(encoding="utf-8")).get("starts", []) if path.exists() else []
        lost = self.noted - {entry["id"] for entry in held} - self.taken
        for known in (self.noted, self.seen, self.revoked):
            known.difference_update(lost)
        self.control = self.begin()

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
        """What one poll learns: a start on the page is noted, its head in the list is seen, its head gone is a closure
        or a push, which revokes the start for good."""
        head = next((pull.head_sha for pull in pulls), None)
        self.noted |= self.page
        for ident in self.noted:
            if self.link.hub.starts[ident]["head_sha"] == head:
                self.seen.add(ident)
            elif ident in self.seen:
                self.revoked.add(ident)
        self.page = set()

    def launch(self, found: Check) -> None:
        """The area begins an execution (`Area._start`), whose task waits for a VM: a cancel ends it."""
        found.task = Waiting(found, self)  # type: ignore[assignment]
        self.link.launched.append(found.key)
        sha, name, wg = found.key.split("@")[1].split("/")[0], found.spec.name, found.owner.wg_id
        hub = self.link.hub
        orders = {
            ident: row
            for ident, row in hub.starts.items()
            if ident in self.taken and row["head_sha"] == sha
            if name in row["checks"] or (name == HEAVY and not row["checks"])
        }
        if sha in self.reviewed:
            if name == HEAVY and not any(row.get("wg_id", wg) == wg or self.anywhere(row) for row in orders.values()):
                self.faults.append(f"{found.key} runs for {wg}, which no start names")
            return
        releases = {
            ident
            for ident, row in orders.items()
            if ident in self.link.past and row["wg_id"] == wg
            if ident not in self.revoked and (ident, name) not in self.spent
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
        with contextlib.suppress(Crash):
            for _ in range(1 + int(share * 10) % 3):
                _tick(self.control)
                self.now += 10.0
        if name in ("restart", "crash", "bearer"):
            self.dying = None
            self.restart()

    def as_pull(self, sha: str) -> Pull:
        return Pull(7, sha, "develop", draft=True, labels=("ci",) if self.labelled else ())

    def give(self, made: dict[str, Any], *, kind: str) -> None:
        """A start the hub took; the course without the starts of ADR-4463 leaves out the ones it admitted."""
        if kind != "ordinary" and not self.admitted:
            return
        if self.pull is None:
            return  # refused by the hub: the pull request is not open
        hub = self.link.hub
        assert isinstance(hub, Rows)
        hub.add({**made, "head_sha": self.pull})
        {"past": self.link.past, "beyond": self.link.beyond, "ordinary": set[str]()}[kind].add(made["id"])

    def ident(self) -> str:
        self.count += 1
        return f"01940000-0000-7000-8000-{self.count:012d}"

    def do_tick(self, _share: float) -> None:
        """Nothing happens."""

    def do_past(self, share: float) -> None:
        names = () if share > 0.9 else (HEAVY, "unit") if share > 0.75 else (HEAVY,)
        wg = THIRD if self.theme.foreign and share < 0.15 else self.bearer
        self.give(past_start(self.ident(), checks=names, wg=wg), kind="past")

    def do_member(self, _share: float) -> None:
        ident = self.ident()
        if self.theme.outside:
            self.give(outside_start(ident, checks=(HEAVY,), wg=self.bearer, outside=True), kind="beyond")
        else:
            self.give(start(ident, checks=(HEAVY,)), kind="ordinary")

    def do_rerun(self, _share: float) -> None:
        ident = self.ident()
        if self.theme.outside:
            self.give(outside_start(ident, wg=self.bearer, rerun=True, outside=True), kind="beyond")
        else:
            self.give(rerun(ident, wg=self.bearer), kind="ordinary")

    def do_admin(self, share: float) -> None:
        wg = THIRD if self.theme.foreign and share < 0.5 else self.bearer
        given = outside_start(self.ident(), checks=(HEAVY,), wg=wg, by_admin=True, outside=self.theme.outside)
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

    def do_crowd(self, _share: float) -> None:
        self.link.hub.crowded = True  # type: ignore[attr-defined]

    def do_uncrowd(self, _share: float) -> None:
        self.link.hub.crowded = False  # type: ignore[attr-defined]

    def do_mute(self, _share: float) -> None:
        self.ways["start_end"] = "mute"

    def do_deafen(self, _share: float) -> None:
        self.ways["start_end"] = "deaf"

    def do_hear(self, _share: float) -> None:
        self.ways.pop("start_end", None)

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
        op = ("check", "joined", "start_end")[int(share * 100) % 3]
        self.dying = (op, "before" if share < 0.5 else "after")

    def do_runner(self, _share: float) -> None:
        self.link.restart()

    def do_finish(self, _share: float) -> None:
        """Every running check fails: one that passed would answer a later start without running."""
        self.link.area.finish("failed")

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
        self.github.files["develop"] = CHANGED if self.github.files["develop"] == MIXED else MIXED

    def do_review(self, _share: float) -> None:
        if self.pull is not None:
            self.reviewed.add(self.pull)
            self.link.first[self.pull] = True

    def do_wait(self, share: float) -> None:
        self.now += 4000.0 * share

    # -- the end -----------------------------------------------------------------------------------------------------

    def settle(self) -> None:
        """Everything is healthy again. No start the controller saw leave stays open, and a new start of an admin runs
        its check: what was revoked never holds a later order."""
        for name in ("hear", "find", "mend", "uncrowd", "room", "label", "open", "mirror", "finish"):
            self.step(name, 0.1)
            self.check()
        for _ in range(3):
            self.step("finish", 0.2)
            self.check()
        hub = self.link.hub
        assert isinstance(hub, Rows)
        assert [ident for ident in self.revoked if ident not in hub.ended and not hub.expired(ident)] == [], self.course
        before = sum(f"/{HEAVY}" in key for key in self.link.launched)
        self.step("past", 0.52)
        self.step("tick", 0.2)
        self.check()
        assert sum(f"/{HEAVY}" in key for key in self.link.launched) == before + 1, self.course


@dataclass(frozen=True)
class Theme:
    """`script`: the events in their order; `noise`: the ones that may stand between them; `outside`: the pull request
    is outside the core repositories; `foreign`: some starts are of a workgroup that does not bear the checks."""

    script: tuple[str, ...]
    noise: tuple[str, ...]
    reviewed: bool = False
    outside: bool = False
    foreign: bool = False

    def course(self, seed: random.Random) -> list[tuple[str, float]]:
        """`STEPS` events at most: the script once or twice, seldom without one of its events, noise between them."""
        names: list[str] = []
        while len(names) < STEPS and (self.script or not names):
            for name in self.script or ("tick",) * STEPS:
                names += [seed.choice(self.noise)] * (seed.random() < (0.35 if self.script else 1.0))
                names += [name] * (bool(self.script) and seed.random() < 0.95)
        return [(name, seed.random()) for name in names[:STEPS]]


EVERYTHING = tuple(sorted(name.removeprefix("do_") for name in vars(World) if name.startswith("do_")))
QUIET = ("tick", "member", "finish", "rerun")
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
    "another workgroup bears the checks": Theme(
        ("noroom", "member", "bearer", "elsewhere", "tick", "room", "finish"), ("tick", "admin"), True, True, True
    ),
    "everything": Theme((), (*EVERYTHING, "past", "past", "past", "tick", "close", "open", "label"), foreign=True),
    "everything, outside": Theme(
        (), (*EVERYTHING, "past", "past", "admin", "member", "tick", "open", "label"), outside=True, foreign=True
    ),
}
SEEDS = {True: range(8), False: range(30)}
"""The seeds of a theme with a script, and of one without."""


@pytest.mark.parametrize(
    ("theme", "seed"), [(name, seed) for name, theme in THEMES.items() for seed in SEEDS[bool(theme.script)]]
)
def test_no_course_of_events_runs_a_check_nobody_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, theme: str, seed: int
) -> None:
    make = tempfile.mkstemp
    reads: dict[bool, list[Counter[str]]] = {}
    for admitted in (False, True):
        (tmp_path / str(admitted)).mkdir()
        world = World(tmp_path / str(admitted), THEMES[theme], admitted=admitted)
        broken = SimpleNamespace(mkstemp=lambda world=world, **where: world.mkstemp(make, **where))
        monkeypatch.setattr(controller_module, "tempfile", broken)
        reads[admitted] = []
        for place, (name, share) in enumerate(THEMES[theme].course(random.Random(f"{theme} {seed}"))):
            world.step(name, share)
            world.check()
            facts = Counter({call: n for call, n in world.counted.reads.items() if call not in TRANSFERS})
            reads[admitted].append(facts)
            if admitted:
                # no fact the same course does not read without them
                assert facts - reads[False][place] == Counter(), world.course
        if admitted:
            world.settle()
