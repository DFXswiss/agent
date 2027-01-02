"""Orders of what may happen to a check whose result is kept over a restart (ADR-4550 amendment 7), each played through
a whole controller: the real `Controller` with its ledger, the real `AppGitHub` with its kept file, the GitHub double
and the hub's own decisions (`test_check_run_life.Scene`).

`unit` ends on its second attempt, so the ledger restores that end after every restart; `lint` passes on its first and
runs again. `Order.steps` is what follows the first stop, one letter per step:

- `f`, `c`, `s`, `p`: another controller reports a failure, an end without a result, a success, or begins anew;
- `L`: GitHub's next answer to a creation gets lost; `X`: the hub's record is not current until the next `T`;
- `R`: a new process of the controller starts over what the one before left; `T`: it works on until the hub's record is
  whole for everything from before its start.

`play` names every report with which the newest check run or commit status of a name becomes a success of this
controller from before its restart although the other one said something else last, and every saved result of `unit`
that did not pass and goes over the other one's success, unless it ends what would stay open for good. One case is left
out, since nobody can tell it apart (`Play.unclear`)."""

from __future__ import annotations

import itertools
import random
from pathlib import Path
from typing import NamedTuple

from .kit import REPO, SHA
from .test_check_run_life import ALL, LINT, NOW, UNIT, Scene

MODES = {
    "check_runs": ("check_runs", "check_runs", {}),
    "both": ("both", "both", {}),
    "statuses": ("statuses", "statuses", {}),
    "both-check_runs": ("both", "check_runs", {}),
    "statuses-check_runs": ("statuses", "check_runs", {}),
    "check_runs-statuses": ("check_runs", "statuses", {}),
    "aggregate": ("check_runs", "check_runs", {"statuses": "aggregate"}),
    "aggregate-statuses": ("statuses", "statuses", {"statuses": "aggregate"}),
}
"""`reports` before and after the first restart, with the other settings of the repository."""
RESULTS = {"success": ("passed", None), "failure": ("failed", None), "error": ("error", "archive_missing")}
STOPS = ("whole", "unread", "lost", "unposted")
"""The first stop: the hub's record of the commit was read whole before it or not; the answer to the creation of the
check run, or to the status, got lost; or GitHub took nothing of the result."""
SAYS = {"f": "failure", "c": "error", "s": "success", "p": "pending"}
OTHER = "of another controller"
CONCLUSIONS = {"failure": "failure", "error": "cancelled", "success": "success"}


class Order(NamedTuple):
    mode: str
    result: str
    stop: str
    steps: str
    names: str = "both"
    """Which names the other controller reports: `both`, `unit` or `all` (the aggregate)."""

    def __str__(self) -> str:
        return "/".join(self)


class Play:
    def __init__(self, tmp_path: Path, order: Order) -> None:
        self.order, (before, self.after, self.changes) = order, MODES[order.mode]
        self.scene, self.mode = Scene(tmp_path), before
        self.names = {"both": (UNIT, ALL), "unit": (UNIT,), "all": (ALL,)}[order.names]
        self.said: dict[str, str] = {}
        """What the other controller said last of each name."""
        self.unclear: set[str] = set()
        """The names of which it said last, in statuses alone, that the check waits, where this controller's own last
        status may say so too: a status names no author."""
        self.unanswered = -1
        """The place of this controller's status whose answer got lost."""
        self.seen: dict[tuple[str, str], tuple[str, bool, int]] = {}
        self.wrong: list[str] = []
        self.step = "1"
        self.scene.start(before, **self.changes)

    def first(self) -> None:
        """The first process, until it stops."""
        scene, stop = self.scene, self.order.stop
        scene.record.current = stop != "unread"
        scene.tick()
        scene.link.finish("ck-000000000001", "error", reason="runner_restarted", duration_ms=0, summary=None)
        scene.link.finish("ck-000000000002")
        scene.tick(poll=False)
        if stop == "lost" and self.mode != "statuses":
            scene.lost = ["POST"]
        scene.tick(poll=False, after=400.0)
        state, reason = RESULTS[self.order.result]
        scene.link.finish("ck-000000000003", state, reason=reason)
        if stop == "unposted":
            scene.double.faults |= {key: [(500, {})] * 100 for key in ("check_run", "check_runs", "statuses")}
        elif stop == "lost" and self.mode == "statuses":
            scene.lost, self.unanswered = ["status"], len(scene.double.statuses)
        scene.tick(poll=stop == "whole")
        if stop == "whole":
            scene.tick()
        scene.double.faults.clear()
        scene.lost.clear()
        scene.record.current = True
        self.seen = self.shown()
        scene.time += 90  # within a minute the clocks leave it open which report came first (`github.SKEW_S`)

    def says(self, state: str) -> None:
        """The other controller reports `state`, in the forms the repository has now."""
        scene = self.scene
        for name in self.names:
            own = [
                body["state"]
                for at, (_repo, _sha, body) in enumerate(scene.double.statuses)
                if body["context"] == name and body["description"] != OTHER and at != self.unanswered
            ]
            self.unclear.discard(name)
            if self.mode == "statuses" and state == "pending" and own[-1:] in ([], ["pending"]):
                self.unclear.add(name)
            self.said[name] = state
            if self.mode != "statuses":
                number = max(scene.double.last_run, *scene.double.check_runs, 0) + 1
                ended = {"status": "completed", "conclusion": CONCLUSIONS.get(state)}
                shows = {"status": "queued"} if state == "pending" else ended
                output = {"title": name, "summary": OTHER}
                scene.double.check_runs[number] = {
                    "name": name,
                    "head_sha": SHA,
                    "repo": REPO,
                    "output": output,
                    **shows,
                }
                fact = {"sha": SHA, "id": number, "name": name, "status": shows["status"]}
                scene.record.told.append((NOW + scene.time, {**fact, "conclusion": shows.get("conclusion")}))
            if self.mode != "check_runs":
                body = {"state": state, "context": name, "description": OTHER}
                scene.double.statuses.append((REPO, SHA, body))
                scene.record.told.append((NOW + scene.time, {"sha": SHA, "context": name, "state": state}))
        scene.time += 5

    def shown(self) -> dict[tuple[str, str], tuple[str, bool, int]]:
        """What the newest check run and commit status of each name say, whether this controller said it, and how many
        there are."""
        found: dict[tuple[str, str], tuple[str, bool, int]] = {}
        for name in (UNIT, ALL, LINT):
            runs = self.scene.runs(name)
            if runs:
                found["run", name] = (runs[-1][0], runs[-1][1] != OTHER, len(runs))
            posted = [body for _repo, sha, body in self.scene.double.statuses if (sha, body["context"]) == (SHA, name)]
            if posted:
                found["status", name] = (posted[-1]["state"], posted[-1]["description"] != OTHER, len(posted))
        return found

    def look(self) -> None:
        """Judge what this controller reported since the last look."""
        before, self.seen = self.seen, self.shown()
        for (form, name), (state, own, _count) in self.seen.items():
            there = self.said.get(name)
            if not own or there is None or name in self.unclear or before.get((form, name)) == self.seen[form, name]:
                continue
            if state == "success" and there != "success":
                self.wrong.append(f"{self.step}: {form} {name} green over {there}")
            ends = before.get((form, name), ("",))[0] in ("pending", "queued", "in_progress")  # else it would stay open
            if name == UNIT and there == "success" and state in ("failure", "error", "cancelled") and not ends:
                self.wrong.append(f"{self.step}: {form} {name} {state} over success")

    def tick(self, after: float) -> None:
        self.scene.finish()
        self.scene.tick(after=after)
        self.look()

    def begin(self) -> None:
        self.mode = self.after
        self.scene.start(self.after, **self.changes)
        self.tick(10.0)
        self.tick(10.0)

    def settle(self) -> None:
        self.scene.record.current = True
        for after in (10.0, 130.0, 10.0):
            self.tick(after)

    def go(self) -> None:
        self.first()
        for at, step in enumerate(self.order.steps):
            self.step = f"{at + 1}{step}"
            if step in SAYS:
                self.says(SAYS[step])
            elif step == "L":
                self.scene.lost = ["POST"]
            elif step == "X":
                self.scene.record.current = False
            elif step == "R":
                self.begin()
            else:
                self.settle()
        for _ in range(2):
            self.step = "end"
            self.settle()

    def green(self) -> str:
        """What the four reports `EDGES` say at the end: `1` a success of this controller, `2` one of the other one, `0`
        no success, `?` where nobody can tell whose turn it is (`unclear`)."""
        found = self.shown()
        ends = [(edge[1] in self.unclear, *found.get(edge, ("", True, 0))) for edge in EDGES]
        return "".join(
            "?" if unclear else "0" if state != "success" else "1" if own else "2"
            for unclear, state, own, _count in ends
        )


EDGES = (("run", UNIT), ("run", ALL), ("status", UNIT), ("status", ALL))


def play(tmp_path: Path, order: Order) -> tuple[list[str], str]:
    """What went wrong on the way (module docstring), and what is green at the end."""
    played = Play(tmp_path, order)
    played.go()
    return played.wrong, played.green()


CORE = ("R", "RTR", "fR", "fpR", "pR", "sR", "cR", "fRR", "fRTR", "RfR", "RTfR", "RTpR")
"""The orders every mode and stop is played with after a success; after a failure those of `RED`."""
RED = ("R", "sR", "fR")


def core() -> list[Order]:
    steps = [("success", one) for one in CORE] + [("failure", one) for one in RED]
    return [Order(mode, result, stop, one) for mode, stop, (result, one) in itertools.product(MODES, STOPS, steps)]


def drawn(count: int, seed: int) -> list[Order]:
    """`count` orders of up to seven steps, always the same for a seed."""
    dice = random.Random(seed)
    found: dict[Order, None] = {}
    while len(found) < count:
        before = "".join(dice.choices("fcspX", k=dice.randint(0, 3)))
        later = "".join(dice.choices("fcspLXTR", k=dice.randint(0, 3)))
        names = dice.choice(("both", "both", "unit", "all"))
        mode, result, stop = dice.choice(list(MODES)), dice.choice(list(RESULTS)), dice.choice(STOPS)
        found[Order(mode, result, stop, f"{before}R{later}", names)] = None
    return list(found)
