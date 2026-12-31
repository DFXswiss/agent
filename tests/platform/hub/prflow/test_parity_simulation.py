"""U-HUB-prflow parity (simulation): the comparison against the planner itself (`agent_hub.prflow.parity`,
`agent_hub.prflow.plan`, ADR-1661 section 6 step 3).

`World` plays one invented pull request for hours: its heads, reviews, light runs, conflicts, waits, holds and cycles
happen at random times, once a pass the real assessor (`facts.assessment_of`) and the real `plan.plan` decide and
their intents and statuses are kept as the store keeps them, and another path carries out each of them - a while after
the planner recorded it, or on its own within the pass before. In some worlds the hub itself carries out the starts,
re-runs, cancels and Readies instead, up to ten minutes after their record: a write that no longer holds is stale, one
that fails is recorded again, and one GitHub took in part is completed by the next. A pull request is closed for seconds
or for an hour, a head is left more than once and now and then returned to, it may wait for a person and for an earlier
pull request at once, and some light runs belong to a second pull request as well. So every history here is one of a
planner and a path that decide the same, and for all of them, for a repository with its own re-run and for one whose
retries are a person's:

- none of its cases is `unexplained`, but a write that failed and what GitHub took of it;
- a start GitHub refused the hub stays one difference, also where another path starts the light checks at the head after
  it; only a later start of the hub's own explains it;
- without the coordinator's rows no order it did not give is explained by a wait;
- without one of its intents nothing agrees in that intent's place, and without a fact nothing agrees for it;
- every intent is one case, and the days it is cut into have together the cases of the whole, each once;
- none is `unexplained` either where the mirror says no run, or where the planner's statuses are interrupted
  (`_interrupted`): once in a while a pass has no assessment, or names what allows the same steps otherwise;
- a day judged with the statuses the job reads for it has the cases it has with all of them, also where the runs of a
  head end long after it was left (`_late`).

In a second world the other path never carries out one kind of step (`World.idle`). None of its intents agrees, and one
is explained only where the pull request moved on or a status that refuses the step really ended its time (`_lapsed`).
The merge is no such end of a Review 2: in the first world it is then given after the merge.

In the worlds of `COORDINATED` the orders come from a coordinator that keeps its rows (`Coordinated`): it answers within
a pass, waits now and then for a reason it names, its mode may be off for a while, and it may hand the pull request
back; GitHub refuses some starts of the hub, the mirror keeps no event of the runs of the first hours, and some heads
add nothing to their base.
"""

from __future__ import annotations

import heapq
import random
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.automerge.rules import checks
from agent_hub.coordinator import light
from agent_hub.prflow import facts, parity, parity_store, parity_waits, plan, routes
from agent_hub.prflow.events import View
from agent_hub.prflow.parity import Change, History, Intent, Review, Run
from agent_hub.prflow.parity_waits import Drive, Link, Row, Standing
from agent_hub.prflow.runs import CLOCKS, RED
from tests.platform.hub.automerge.test_conditions import PASSING

AT = datetime.fromisoformat("2026-11-20T10:00:00.000+00:00")
FILES = (".github/workflows/one.yml", ".github/workflows/two.yml")
REPOS = ("a/b", "dfxswiss/agent")
"""A repository with its own re-run, and one whose retries are a person's."""
CHAIN = routes.Chain.of(("develop", "staging", "main"))
APP, PERSON = "invented-app[bot]", "dev-one"
SEEDS = (*range(40), 58, 73, 220)
"""The first ones, two in which a cancel is answered - by the hub's own write and by another path -, and one in which
the kept rows do not say whose a run was."""
COORDINATED = range(1000, 1040)
"""The worlds of `Coordinated`."""
HOURS = 8
"""How long things happen at random; then what still waits is let go and the pull request is brought to its end."""
MORE = 6
"""The hours after them in which it ends at the latest."""
JOBS = parity.ORDERS
WRITES = (*parity.RUN_KINDS, "ready")
"""What the hub carries out itself in the worlds where it writes."""
IDLE = (*parity.ORDERS, "ready", "merge_request")
"""The kinds the other path never carries out in one world each."""
ALIKE = {"review1_missing": "review1_invalid", "review2_missing": "review2_invalid"}
"""Statuses that allow the same steps."""
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)


class World:
    """One pull request, what happens to it and the rows the hub keeps of it."""

    def __init__(self, seed: int, repo: str, idle: str = "") -> None:
        self.idle = idle
        self.random, self.repo, self.person = random.Random(seed), repo, light.manual_retry(repo)
        self.now, self.end = AT, AT + timedelta(hours=HOURS)
        self.queue: list[tuple[datetime, int, Callable[[], None]]] = []
        self.number, self.head, self.left = 1, f"{1:040x}", list[str]()
        self.state, self.cycle, self.draft = "open", 0, True
        self.held = self.conflict = self.waiting = self.earlier = False
        self.admin = self.random.random() < 0.9
        self.keys: dict[str, tuple[str, str, datetime, dict[str, str]]] = {}
        self.did: set[tuple[str, str, str]] = set()
        self.runs: dict[tuple[int, int], Run] = {}
        self.fate: dict[tuple[int, int], str] = {}
        self.red: set[tuple[int, int]] = set()
        self.rows = False
        self.intents: list[Intent] = []
        self.changes: list[Change] = []
        self.reviews: list[Review] = []
        self.jobs: list[tuple[str, str, datetime]] = []
        self.actors: list[tuple[bool, datetime, str | None]] = []
        self.requests: list[tuple[str, str]] = []
        self.lifted: list[tuple[str, datetime]] = []
        self.merged_by: str | None = None
        self.unfit: set[str] = set()
        """The light workflows that were not green when it was merged."""
        self.writes = self.random.random() < 0.4
        self.linked = self.random.random() < 0.3
        self.torn: dict[tuple[str, int], datetime] = {}
        """When the hub first claimed a start GitHub took in part, by its head and open cycle."""

    # --- the clock
    def later(self, low: float, high: float, call: Callable[[], None]) -> None:
        """`call` between `low` and `high` seconds from now."""
        at = self.now + timedelta(seconds=self.random.uniform(low, high))
        heapq.heappush(self.queue, (at, len(self.queue) + self.random.randrange(1 << 30), call))

    def play(self) -> History:
        self.later(0, 60, self.look)
        self.heavy()
        for hours, call in ((5, self.push), (5, self.clash), (6, self.wait), (5, self.hold), (9, self.close)):
            self.often(hours, call)
        self.often(6, self.again)
        self.often(6, self.follow_up)
        self.often(8, self.away)
        self.later(HOURS * 3600, HOURS * 3600, self.release)
        while self.queue and self.now < self.end + timedelta(hours=MORE) and self.state != "merged":
            self.now, _, call = heapq.heappop(self.queue)
            call()
        return self.history()

    def often(self, hours: float, call: Callable[[], None]) -> None:
        """`call` again and again, about every `hours`, until the end."""

        def happen() -> None:
            if self.now < self.end:
                call()
                self.often(hours, call)

        self.later(0, 2 * hours * 3600, happen)

    # --- what happens to the pull request
    def push(self) -> None:
        if self.state != "open":
            return
        self.number += 1
        old, self.head = self.head, f"{self.number:040x}"
        self.left.append(old)
        self.changes.append(Change("head", self.now, old, self.head))
        if self.conflict:
            self.conflict = False
            self.changes.append(Change("mergeable", self.now, "conflict", "clean"))
        self.heavy()
        if not self.person and self.random.random() < 0.3:
            self.start(dispatched=False)

    def heavy(self) -> None:
        """Now and then the head touches a heavy run without a row, which may come without a new head."""
        self.rows = self.random.random() < 0.25
        if self.rows and self.random.random() < 0.6:
            self.later(60, 3 * 3600, lambda head=self.head: self.entered(head))  # type: ignore[misc]

    def entered(self, head: str) -> None:
        if head == self.head and self.rows:
            self.rows = False
            self.moved()

    def clash(self) -> None:
        if self.state == "open" and not self.conflict:
            self.conflict = True
            self.changes.append(Change("mergeable", self.now, "clean", "conflict"))
            if self.random.random() < 0.4:  # the base moves on and the conflict is gone
                self.later(5, 3 * 3600, self.agreeable)

    def agreeable(self) -> None:
        if self.conflict:
            self.conflict = False
            self.changes.append(Change("mergeable", self.now, "conflict", "clean"))
            self.moved()

    def wait(self) -> None:
        if not self.waiting:
            self.waiting = True
            self.later(5, 2 * 3600, self.lift)

    def lift(self) -> None:
        if self.waiting:
            self.waiting = False
            self.lifted.append((parity.PERSON, self.now))
            self.moved()

    def follow_up(self) -> None:
        """Its text names an earlier pull request that is still open."""
        if not self.earlier:
            self.earlier = True
            self.later(5, 2 * 3600, self.earlier_done)

    def earlier_done(self) -> None:
        if self.earlier:
            self.earlier = False
            self.lifted.append((parity.EARLIER, self.now))
            self.moved()

    def away(self) -> None:
        """The head is left for a short while and comes back with its rows."""
        if self.state == "open" and not self.conflict:
            old, rows = self.head, self.rows
            self.push()
            self.later(5, 240, lambda new=self.head: self.back(new, old, rows))  # type: ignore[misc]

    def back(self, new: str, old: str, rows: bool) -> None:
        if self.head == new and self.state == "open":
            self.left.append(new)
            self.changes.append(Change("head", self.now, new, old))
            self.head, self.rows = old, rows
            self.moved()

    def hold(self) -> None:
        """A person returns the pull request to draft, and takes it out again later."""
        if self.state == "open" and not self.draft:
            self.held = True
            self.turn(True, PERSON)
            self.later(5, 2 * 3600, self.unhold)

    def unhold(self) -> None:
        if self.held and self.state == "open":
            self.held = False
            self.turn(False, PERSON)

    def turn(self, into: bool, who: str) -> None:
        self.draft = into
        self.changes.append(Change("draft", self.now, str(not into).lower(), str(into).lower()))
        self.actors.append((into, self.now, who))
        self.moved()

    def close(self) -> None:
        if self.state == "open":
            self.state = "closed"
            self.changes.append(Change("closed", self.now, "open", "closed"))
            self.later(5, self.random.choice((50, 3600)), self.reopen)

    def reopen(self) -> None:
        if self.state == "closed":
            self.state = "open"
            self.cycle += 1
            self.changes.append(Change("reopened", self.now, "closed", "open"))
            self.moved()

    def release(self) -> None:
        for let_go in (self.reopen, self.agreeable, self.lift, self.earlier_done, self.unhold):
            let_go()
        if not self.admin:
            self.later(3600, 7200, self.merge)

    # --- the light runs
    def clocked(self, apart: float = 10) -> datetime:
        """GitHub's time of what the hub learns now."""
        return self.now - timedelta(seconds=self.random.uniform(0, apart))

    def start(self, *, dispatched: bool = True, files: tuple[str, ...] = FILES) -> None:
        for file in files:
            # a run of two pull requests is none the hub writes to, and of some the kept rows do not say whose they are
            own = self.random.choice((True, True, True, False, None)) if self.linked else True
            made = self.clocked(4.9)
            run = Run(self.head, len(self.runs) + 1, 1, file, "", None, dispatched, made, self.now, own, own)
            self.begin(run)

    def begin(self, run: Run) -> None:
        run = replace(run, status="in_progress", conclusion=None, ended=self.now)
        self.runs[run.id, run.attempt] = run
        end = self.random.choices(("success", "failure", "timed_out"), (70, 20, 10))[0]
        self.fate[run.id, run.attempt] = end
        if end in RED and self.random.random() < 0.5:  # a job of it is red before the run has ended
            self.later(30, 600, lambda: self.redden(run))
        self.later(60, 1500, lambda: self.finish(run))

    def redden(self, run: Run) -> None:
        if self.runs[run.id, run.attempt].conclusion is None:
            self.red.add((run.id, run.attempt))
            self.moved()

    def finish(self, run: Run, conclusion: str | None = None) -> None:
        if self.runs[run.id, run.attempt].status == "completed":
            return
        end = conclusion or self.fate[run.id, run.attempt]
        self.runs[run.id, run.attempt] = replace(run, status="completed", conclusion=end, ended=self.clocked())
        self.moved()

    def newest(self) -> list[Run]:
        """What GitHub shows of the head: the run made last of each workflow, at its latest attempt."""
        own = [run for run in self.runs.values() if run.head == self.head]
        latest = {run.id: run for run in sorted(own, key=lambda run: run.attempt)}
        made = sorted(latest.values(), key=lambda run: (run.created_at or AT, run.id))  # each has its creation here
        last = {run.file: run for run in made}
        return [last[file] for file in FILES if file in last]

    def again(self) -> None:
        """Somebody re-runs a workflow that had ended well."""
        for run in self.newest()[:1]:
            if run.conclusion == "success" and self.state == "open":
                self.begin(replace(run, attempt=run.attempt + 1))

    # --- the assessor and the planner
    def review(self, run: int) -> str:
        found = [r.result for r in self.reviews if r.head == self.head and r.run == run]
        return facts._review({"no_defect": "clean", "defects": "defects"}.get(found[-1] if found else ""))

    def assessed(self) -> plan.Assessment:
        runs = self.newest()
        failed = [run for run in runs if run.conclusion in RED or (run.id, run.attempt) in self.red]
        red = bool(failed)
        passed = len(runs) == len(FILES) and all(run.conclusion == "success" for run in runs)
        light_checks = "success" if passed else "failure" if red else "pending"
        kept: dict[str, Any] = {checks.ROWS: "failure" if self.rows else "success"}
        # nobody cancels a run here, so the triage names every red one; that the planner waits for the end of one still
        # going (`going`) has its own tests (`test_plan.py`, `test_facts.py`)
        kept["triage"] = {"rerun": [[run.id, run.attempt] for run in failed], "going": False}
        if self.rows:
            kept[checks.LIGHT_ALONE] = {"red": red, "checks": light_checks}
        given: dict[str, Any] = {
            "draft": self.draft,
            "draft_hold": "held" if self.held else "none",
            "review1": self.review(1),
            "review2": self.review(2),
            "checks": "failure" if self.rows else light_checks,
            "red_checks": red or self.rows,
            "light_missing": len(runs) < len(FILES),
            "mergeable": not self.conflict,
            "waits_for": self.waiting,
            "earlier_open": self.earlier,
            "from_admin": self.admin,
        }
        found = replace(PASSING, head_sha=self.head, **given)
        return facts.assessment_of(found, self.now, review2_after=self.person, kept=kept)

    def planned(self, done: plan.Done, assessment: plan.Assessment | None) -> plan.Plan:
        view = View(
            *(self.repo, 7, self.head, "develop", "feature", self.state),
            draft=self.draft,
            fork=False,
            labels=(),
            at=self.now,
            previous_head=self.left[-1] if self.left else None,
            conflict=self.conflict,
            cycle=self.cycle,
            left=tuple(dict.fromkeys(head for head in self.left if head != self.head)),
        )
        return plan.plan(view, assessment, CHAIN, done, now=self.now, budget=100)

    def done(self) -> plan.Done:
        """What the store reads of the recorded intents (`store.read_done`, in the shadow)."""
        own = [row for row in self.keys.values() if row[1] == self.head]
        starts = [at for kind, _, at, detail in own if kind in parity.STARTS and detail["cycle"] == str(self.cycle)]
        turns = [(kind, at) for kind, _, at, _ in own if kind in ("ready", "draft_hold")]
        last, since = turns[-1] if turns else (None, AT)
        texts = [detail["description"] for kind, _, _, detail in own if kind == "status"]
        return plan.Done(
            keys=frozenset(self.keys),
            dispatched_at=max(starts, default=None),
            recovered=any(kind == "ci_recover" and detail["cycle"] == str(self.cycle) for kind, _, _, detail in own),
            rerun_at=max((at for kind, _, at, _ in own if kind == "ci_rerun"), default=None),
            transitions=len(turns),
            last_transition=None if last is None else "ready" if last == "ready" else "draft_hold",
            transition_shown=any(c.kind == "draft" and c.at > since for c in self.changes),
            status=texts[-1] if texts else None,
            status_writes=len(texts),
        )

    def look(self) -> None:
        """A pass of the planner; now and then the facts of the head are read again and it has no assessment."""
        assessment = None if self.random.random() < 0.03 else self.assessed()
        for intent in self.planned(self.done(), assessment).intents:
            detail = {"cycle": "0", **intent.detail}
            self.keys[intent.key] = (intent.kind, intent.head_sha, self.now, detail)
            self.intents.append(Intent(intent.kind, intent.head_sha, self.now, detail=detail))
            if intent.kind == self.idle:
                continue
            if self.writes and intent.kind in WRITES:
                place = len(self.intents) - 1
                self.later(1, 600, lambda place=place, key=intent.key: self.write(place, key))  # type: ignore[misc]
            elif intent.kind == "ci_cancel":
                self.later(1, 50, lambda head=intent.head_sha: self.cancel(head))  # type: ignore[misc]
            elif intent.kind not in parity.NO_FACT:
                high = self.soon(intent.kind)
                self.later(1, high, lambda kind=intent.kind: self.follow(kind, self.head))  # type: ignore[misc]
        self.later(60, 60, self.look)

    def soon(self, kind: str) -> float:
        """How long after the planner's record the other path carries the step out at the latest, in seconds."""
        return 300 if kind in parity.STARTS else 900

    # --- the hub's own writes
    def write(self, place: int, key: str) -> None:
        """Carry out the intent at `place` as `prflow.live` does; one whose write is lost is planned again."""
        intent = self.intents[place]
        kind, here = intent.kind, intent.head == self.head and self.state == "open"
        if here and kind == "ci_rerun" and any(run.conclusion is None for run in self.newest()):
            self.later(60, 60, lambda: self.write(place, key))
            return
        cycle = kind not in parity.STARTS or intent.detail["cycle"] == str(self.cycle)
        holds = not here if kind == "ci_cancel" else here and cycle and kind in self.wanted()
        lost = "stale" if not holds else self.random.choices(("", "refused:unsent_throttled"), (90, 10))[0]
        partly = not lost and kind in parity.STARTS and self.random.random() < 0.2
        outcome = lost or ("refused:again_partly" if partly else "done")
        mode = "hub" if kind == "ready" else "live"
        claimed = None if lost == "stale" else self.now
        self.intents[place] = replace(intent, mode=mode, outcomes=frozenset({outcome}), claimed=claimed)
        if outcome != "done":
            del self.keys[key]
        if partly:
            self.restart(FILES[:1])
            self.torn.setdefault((self.head, self.cycle), self.now)
        elif kind in parity.STARTS and not lost:
            self.restart(FILES)
        elif kind == "ci_cancel" and not lost:
            self.cancel(intent.head)
        elif not lost:
            self.did.add((kind, self.head, ""))
            self.act(kind)

    def restart(self, files: tuple[str, ...]) -> None:
        """Start those of `files` that have no run since the first attempt GitHub took in part (`live._restarted`)."""
        since = self.torn.get((self.head, self.cycle), self.now) - CLOCKS
        own = [run for run in self.runs.values() if run.head == self.head and run.dispatched]
        begun = {run.file for run in own if run.created_at is not None and run.created_at >= since}
        self.start(files=tuple(file for file in files if file not in begun))

    # --- the other path
    def wanted(self) -> set[str]:
        """The steps the state of the pull request asks for right now, whatever was recorded; a fix also while the
        planner still waits for a re-run that is red again, a re-run only once no run is going."""
        found = self.assessed()
        kinds = {intent.kind for intent in self.planned(plan.Done(), found).intents}
        if any(run.conclusion is None for run in self.newest()):
            kinds.discard("ci_rerun")
        if any(run.attempt > 1 for run in self.newest()) or ("ci_rerun", self.head, "") in self.did:
            kinds = kinds - {"ci_rerun"} | {intent.kind for intent in self.planned(self.long(), found).intents}
        else:
            # a run that goes on longer than the planner waits holds the re-run, but not the fix
            asked = self.done().rerun_at
            if asked is not None and self.now - asked >= parity.RERUN_WAIT:
                late = self.planned(self.long(), found).intents
                kinds |= {intent.kind for intent in late if intent.kind == "fix_checks"}
        return {str(kind) for kind in kinds}

    def long(self) -> plan.Done:
        """What the planner knows of a head whose re-run had its time, and of nothing else."""
        key = plan.intent_key(self.repo, 7, self.head, "ci_rerun")
        return plan.Done(keys=frozenset({key}), rerun_at=self.now - timedelta(hours=1))

    def moved(self) -> None:
        """Something changed: now and then the other path acts on it before the planner's next pass."""
        if self.random.random() < 0.4:
            self.later(0, 55, self.early)

    def early(self) -> None:
        for kind in sorted(self.wanted() - {"ci_cancel", "status", self.idle, *(WRITES if self.writes else ())}):
            self.follow(kind, self.head, again=False)

    def follow(self, kind: str, head: str, *, again: bool = True) -> None:
        """Carry out the step once, as soon as the state asks for it, while the pull request is at the head."""
        run = "" if kind != "fix_review" else "1" if self.review(1) == "defects" else "2"
        if kind == "fix_checks" and self.rows and self.assessed().light == "passed":
            run = plan.HEAVY_ROWS
        step = (kind, head, str(self.cycle) if kind in parity.STARTS else run)
        if step in self.did or head != self.head or self.state == "merged":
            return
        if self.state != "open" or kind not in self.wanted():
            if again:
                self.later(60, 60, lambda: self.follow(kind, head))
            return
        self.did.add(step)
        self.act(kind)

    def act(self, kind: str) -> None:
        if kind in JOBS:
            self.jobs.append((kind, self.head, self.now))
        if kind in ("review_1", "review_2"):
            self.later(60, 1200, lambda head=self.head: self.reviewed(int(kind[-1]), head))  # type: ignore[misc]
        elif kind in JOBS:
            self.later(30, 1800, lambda head=self.head: self.push() if head == self.head else None)  # type: ignore[misc]
        elif kind in parity.STARTS:
            self.start()
        elif kind == "ci_rerun":
            for run in self.newest():
                if run.conclusion in RED and self.owned(run.rerunnable):
                    self.begin(replace(run, attempt=run.attempt + 1))
        elif kind == "ready":
            self.turn(False, APP)
        elif kind == "merge_request":
            self.merge(origin="auto_merge")

    def reviewed(self, run: int, head: str) -> None:
        if self.state == "merged" and run == 1:
            return
        result = self.random.choices(("no_defect", "defects", "invalid"), (75, 15, 10))[0]
        self.reviews.append(Review(run, head, self.now, result))
        if head == self.head and result == "invalid" and self.state == "open":
            self.later(30, 90, lambda: self.ordered_again(run, head))
        self.moved()

    def ordered_again(self, run: int, head: str) -> None:
        """An invalid review is ordered once more: the planner has its one record of it already."""
        if head == self.head and self.state == "open":
            self.jobs.append((f"review_{run}", head, self.now))
            self.later(60, 1200, lambda: self.reviewed(run, head))

    def owned(self, known: bool | None) -> bool:
        """The run is the pull request's own, also where the kept rows do not say it."""
        return self.random.random() < 0.5 if known is None else known

    def cancel(self, head: str) -> None:
        if head != self.head or self.state != "open":
            for run in [run for run in self.runs.values() if run.head == head and not run.dispatched]:
                if self.owned(run.cancellable):
                    self.finish(run, "cancelled")

    def merge(self, origin: str | None = None) -> None:
        if self.state != "open":
            return
        self.state = "merged"
        self.unfit = {*FILES} - {run.file for run in self.newest() if run.conclusion == "success"}
        self.changes.append(Change("merged", self.now, "open", "merged"))
        self.merged_by = APP if origin else PERSON
        if origin:
            self.requests.append((origin, self.head))
        step = ("review_2", self.head, "")
        planned = any((intent.kind, intent.head) == step[:2] for intent in self.intents)
        if planned and step not in self.did and self.idle != "review_2" and self.gives_late():
            self.now += timedelta(seconds=self.random.uniform(0, 3600))
            self.did.add(step)
            self.act("review_2")

    def gives_late(self) -> bool:
        """The Review 2 the planner ordered before the merge is given after it (ADR-1153)."""
        return True

    def drive(self) -> Drive:
        """A coordinator that drove the pull request all along."""
        return Drive((Standing(parity.EVER, "observe"),))

    def history(self) -> History:
        return History(
            head=self.head,
            intents=tuple(self.intents),
            changes=tuple(self.changes),
            reviews=tuple(self.reviews),
            jobs=tuple(self.jobs),
            drives=(self.drive(),),
            runs=tuple(self.runs.values()),
            light=FILES,
            person_retries=self.person,
            actors=tuple(self.actors),
            merged_by=self.merged_by,
            merged_at=next((change.at for change in self.changes if change.kind == "merged"), None),
            requests=tuple(self.requests),
            lifted=tuple(self.lifted),
        )


class Coordinated(World):
    """A world whose orders a coordinator gives that keeps its rows as `coordinator.store` does."""

    def __init__(self, seed: int, repo: str) -> None:
        super().__init__(seed, repo)
        self.rows_kept: list[Row] = [Row(AT, "observe")]
        self.waits: tuple[str, str] | None = None
        """The step and reason of the wait that stands."""
        self.driven = True
        self.empty: set[str] = set()
        """The heads that add nothing to their base."""
        self.dark = AT + timedelta(hours=self.random.choice((0, 0, 3)))
        """Until when the mirror keeps no event of a run."""
        self.again_at: set[tuple[str, datetime]] = set()
        """The refused starts, by head and record, after which another path started the light checks at that head."""

    def play(self) -> History:
        self.often(2, self.stall)
        if self.random.random() < 0.3:
            self.later(3600, HOURS * 3600, self.hand_back)
        self.often(6, self.pause)
        return super().play()

    def push(self) -> None:
        old = self.head
        super().push()
        if self.head != old:
            self.later(0, 60, lambda head=self.head: self.lets_go(head))  # type: ignore[misc]
        if self.random.random() < 0.15:
            self.empty.add(self.head)

    def back(self, new: str, old: str, rows: bool) -> None:
        super().back(new, old, rows)
        if self.head == old:
            self.later(0, 60, lambda: self.lets_go(old))

    def lets_go(self, head: str) -> None:
        """The first pass at a new head: the job of the head before ends with a row, a wait without one goes on."""
        stood = self.drive().at(self.now)
        if self.head != head or self.waits is None or stood is None or stood.own is None or stood.head == head:
            return
        if self.waits[0] == "conflict" and not self.conflict:
            self.waits = None
        self.rows_kept.append(Row(self.now, "observe"))
        if self.waits is not None:
            self.waits = "observe", self.waits[1]
            self.rows_kept.append(Row(self.now, *self.waits))

    def assessed(self) -> plan.Assessment:
        return replace(super().assessed(), unchanged=self.head in self.empty)

    # --- the coordinator
    def stall(self) -> None:
        """The coordinator waits for a while, in one of the steps and for one of the reasons of its table."""
        if not self.driven or self.waits is not None:
            return
        reasons = [reason for reason, (held, _) in parity_waits.FORBIDS.items() if held.orders - {parity_waits.OWN}]
        reason = self.random.choice(sorted(reasons))
        steps = {"person_asked": "asked", "session_asked": "asked", "auto_fix": "conflict", "conflict_list": "conflict"}
        at = steps.get(reason, "observe")
        self.waits = at, reason
        self.rows_kept.append(Row(self.now, at, reason))
        self.later(5, 5 * 3600, lambda waits=self.waits: self.go_on(waits))  # type: ignore[misc]

    def go_on(self, waits: tuple[str, str]) -> None:
        """The wait is over; the coordinator writes its next row with its next job or wait."""
        if self.waits == waits:
            self.waits = None

    def hand_back(self) -> None:
        self.driven, self.waits = False, None
        self.rows_kept.append(Row(self.now, "handed_back", "not_named", number=7))

    def pause(self) -> None:
        """The mode of the task is off for a while; then the coordinator decides anew."""
        if self.driven:
            self.driven, self.waits = False, None
            self.rows_kept.append(Row(self.now, parity_waits.OFF))
            self.later(5, 2 * 3600, self.resume)

    def resume(self) -> None:
        if self.rows_kept[-1].step == parity_waits.OFF:
            self.driven = True
            self.rows_kept.append(Row(self.now, "observe"))

    def gives(self, kind: str) -> bool:
        """The coordinator gives the order now: it drives the pull request, and no wait holds it for sure or by what no
        row says."""
        if not self.driven or self.waits is None:
            return self.driven
        step, reason = self.waits
        return Standing(self.now, step, reason).held(kind, self.head) is False

    def gives_late(self) -> bool:
        return self.driven

    def ordered(self, kind: str) -> None:
        at = {"fix_review": "fixing", "fix_checks": "fixing"}.get(kind, kind)
        self.waits = None
        self.rows_kept.append(Row(self.now, at, None, kind, self.head))
        self.later(1, 50, lambda head=self.head: self.taken(at, head))  # type: ignore[misc]

    def taken(self, at: str, head: str) -> None:
        """A session gets the job, if it is still the newest row and the head is the same."""
        last = self.rows_kept[-1]
        if last.job is not None and last.head == head == self.head:
            self.rows_kept.append(Row(self.now, at))

    def follow(self, kind: str, head: str, *, again: bool = True) -> None:
        """An order comes within a pass of the coordinator, unless one of its waits holds it."""
        if kind in JOBS and not self.gives(kind):
            if again and self.state != "merged" and head == self.head:
                self.later(50, 60, lambda: self.follow(kind, head))
            return
        super().follow(kind, head, again=again)

    def act(self, kind: str) -> None:
        if kind in JOBS:
            self.ordered(kind)
        super().act(kind)

    def ordered_again(self, run: int, head: str) -> None:
        if self.gives(f"review_{run}"):
            if head == self.head and self.state == "open":
                self.ordered(f"review_{run}")
            super().ordered_again(run, head)

    def soon(self, kind: str) -> float:
        return 50 if kind in JOBS else super().soon(kind)

    def drive(self) -> Drive:
        heads = {self.head, *self.left}
        return Drive.of(self.rows_kept, 7, heads, (Link(7, AT - timedelta(hours=1)),))

    # --- the starts GitHub refuses, and the runs without an event
    def write(self, place: int, key: str) -> None:
        intent = self.intents[place]
        here = intent.head == self.head and self.state == "open" and intent.detail["cycle"] == str(self.cycle)
        if intent.kind == "ci_dispatch" and here and intent.kind in self.wanted() and self.random.random() < 0.3:
            refused = replace(intent, mode="live", outcomes=frozenset({"refused:github_403"}), claimed=self.now)
            self.intents[place] = refused
            if self.random.random() < 0.7:  # another path starts the light checks at the head
                self.later(90, 200, lambda: self.start_again(refused, self.cycle))
            return
        super().write(place, key)

    def start_again(self, refused: Intent, cycle: int) -> None:
        if (self.head, self.state, self.cycle) == (refused.head, "open", cycle) and not self.newest():
            self.start()
            self.again_at.add((refused.head, refused.recorded))

    def history(self) -> History:
        found = super().history()
        runs = [
            replace(run, dispatched=None) if run.created_at is not None and run.created_at < self.dark else run
            for run in found.runs or ()
        ]
        return replace(found, runs=tuple(runs))


def _world(seed: int, repo: str) -> World:
    return Coordinated(seed, repo) if seed in COORDINATED else World(seed, repo)


def _cases(history: History) -> list[parity.Case]:
    """The cases but those of the last hour, whose intents had no time to be followed (`parity_store.SETTLE`)."""
    return parity.judge(history, AT - timedelta(days=1), AT + timedelta(hours=HOURS + MORE - 1))


def _merged_in_time(history: History) -> bool:
    return any(c.kind == "merged" and c.at < AT + timedelta(hours=HOURS + MORE - 1) for c in history.changes)


def _agreed(cases: list[parity.Case]) -> Counter[str]:
    return Counter(case.kind for case in cases if case.result == "agree")


def _expected(world: World, case: parity.Case) -> bool:
    """A difference of the hub's own write: one that failed, and what GitHub took of a start it took in part; and a
    person's merge while the light checks were not green."""
    if case.cause == parity.MERGED_NOT_GREEN:
        return bool(world.unfit) and world.merged_by == PERSON
    torn = case.kind in parity.STARTS and any(head == case.head for head, _ in world.torn)
    return case.cause == "write_failed" or torn


def _saw(history: History, head: str, at: datetime) -> str:
    """The planner's newest status of the head by then that says something."""
    seen = [i for i in history.intents if i.kind == "status" and i.head == head and i.recorded <= at]
    said = [i for i in seen if i.detail["description"] != plan.PENDING]
    return max(said, key=lambda i: i.recorded).detail["description"] if said else ""


def _passed_over(history: History, case: parity.Case) -> bool:
    """The case is explained by the departure although its step, the only one of its kind at the head, was followed in
    the same stay: by a job, a pass before the planner's record at most, or by the hub's own Ready. A fix ordered once
    the planner saw the other of its two states, a red check or missing rows, is of another step."""
    planned = [i for i in history.intents if (i.kind, i.head) == (case.kind, case.head)]
    if case.cause != "head_left" or len(planned) != 1:
        return False
    if case.kind == "ready" and "done" in planned[0].outcomes:
        since = planned[0].sent
        facts = [c.at for c in history.changes if (c.kind, c.new) == ("draft", "false")]
    else:
        since = planned[0].recorded - parity.PASS
        facts = [at for kind, head, at in history.jobs if (kind, head) == (case.kind, case.head)]
    if case.kind == "fix_checks":
        saw = _saw(history, case.head, case.at)
        facts = [at for at in facts if at < case.at or _saw(history, case.head, at) == saw]
    moves = [c.at for c in history.changes if c.kind in ("head", "closed", "reopened", "merged")]
    return any(
        at >= since and not any(min(at, planned[0].sent) < move <= max(at, planned[0].sent) for move in moves)
        for at in facts
    )


def _in_days(history: History) -> list[parity.Case]:
    """The cases of the history cut into days of a few hours, each with the statuses the job reads for it."""
    found: list[parity.Case] = []
    for hours in range(-3, HOURS + MORE - 1, 3):
        since = AT + timedelta(hours=hours)
        until = min(since + timedelta(hours=3), AT + timedelta(hours=HOURS + MORE - 1))
        other = replace(history, intents=tuple(i for i in history.intents if i.kind != "status"))
        heads = parity_store.touched(other, since - parity.LEFT_WITHIN)
        read = tuple(i for i in history.intents if i.kind != "status" or i.head in heads)
        cases = parity.judge(replace(history, intents=read), since, until)
        whole = parity.judge(history, since, until)
        assert cases == whole, _told(history, [*(set(cases) ^ set(whole))])
        found += cases
    return found


def _late(history: History) -> History:
    """The history without the cancels the planner recorded, where every run of a head that was left ended cancelled
    three hours after that."""
    runs = []
    for run in history.runs or ():
        left = parity._left(history, run.head, run.made.by)
        ended = run.ended if left is None else left + 3 * HOUR
        gone = run if left is None else replace(run, conclusion="cancelled", status="completed")
        runs.append(replace(gone, ended=ended))
    return replace(history, runs=tuple(runs), intents=tuple(i for i in history.intents if i.kind != "ci_cancel"))


def _interrupted(history: History, chance: random.Random) -> History:
    """The history of a planner that every 20 to 50 minutes a status stood had no assessment of the head for one pass,
    or named the status otherwise (`ALIKE`): never in a pass that recorded a step."""
    more: list[Intent] = []
    steps = {(i.head, i.recorded) for i in history.intents if i.kind != "status"}
    moves = [c.at for c in history.changes if c.kind in ("head", "closed", "merged")]
    for head in dict.fromkeys(i.head for i in history.intents if i.kind == "status"):
        own = [i for i in history.intents if (i.kind, i.head) == ("status", head)]
        seen = sorted((i.recorded, i.detail["description"]) for i in own)
        for n, (at, text) in enumerate(seen):
            ends = [seen[n + 1][0] if n + 1 < len(seen) else AT + timedelta(hours=HOURS + MORE)]
            end = min([*ends, *(move for move in moves if move > at)])
            while (at := at + chance.randrange(20, 50) * MINUTE) + 2 * MINUTE < end:
                if (head, at) not in steps:
                    other = chance.choice((plan.PENDING, ALIKE.get(text, plan.PENDING)))
                    for when, said in ((at, other), (at + MINUTE, text)):
                        more.append(Intent("status", head, when, detail={"description": said}))
    return replace(history, intents=(*history.intents, *more))


def _ending(intent: Intent) -> tuple[str, ...]:
    """The changes that end the time of the intent; a Review 2 may follow the merge."""
    return ("head", "closed") if intent.kind == "review_2" else ("head", "closed", "merged")


def _departed(history: History, intent: Intent) -> datetime | None:
    """When the pull request left the head of the intent or ended, or returned to draft before its merge."""
    ends = [c.at for c in history.changes if c.kind in _ending(intent) and c.at > intent.recorded]
    if intent.kind == "merge_request":
        ends += [c.at for c in history.changes if (c.kind, c.new) == ("draft", "true") and c.at > intent.recorded]
    return min(ends, default=None)


def _lapsed(history: History, intent: Intent) -> bool:
    """A status that refuses the step ended its time within the hour the intent could run, and the step was not allowed
    again for more than an hour until the next refusal or the departure. Told from the statuses one by one."""
    moves = [c.at for c in history.changes if c.kind in _ending(intent)]
    left = min((at for at in moves if at > intent.recorded), default=None)
    own = [i for i in history.intents if (i.kind, i.head) == ("status", intent.head)]
    rows = _saw(history, intent.head, intent.recorded) == plan.HEAVY_ROWS
    refused = False
    allowed: datetime | None = None
    for at, text in sorted((i.recorded, i.detail["description"]) for i in own):
        if at <= intent.recorded or (left is not None and at >= left):
            continue
        said = parity.PLANNED[intent.kind].get("held" if text.startswith("held:") else text, parity.NOTHING)
        if said == parity.NOTHING or (intent.kind == "ready" and text in parity.READIED):
            continue
        if said == parity.FORBIDS or (intent.kind == "fix_checks" and (text == plan.HEAVY_ROWS) != rows):
            if (not refused and at - intent.recorded > HOUR) or (allowed is not None and at - allowed > HOUR):
                return False
            refused, allowed = True, None
        elif refused and allowed is None:
            allowed = at
    return refused and (allowed is None or (left is not None and left - allowed <= HOUR))


def idled(seed: int, repo: str) -> Counter[tuple[str, str, str]]:
    """The cases of the kind nobody carried out in a history, whose statuses are interrupted as well."""
    kind = IDLE[seed % len(IDLE)]
    whole = World(seed, repo, idle=kind).play()
    found = Counter[tuple[str, str, str]]()
    for history in (whole, _interrupted(whole, random.Random(seed))):
        planned = {(i.head, i.recorded): i for i in history.intents if i.kind == kind}
        cases = [case for case in _cases(history) if case.kind == kind]
        for case in cases:
            assert case.result != "agree", _told(history, [case])
            intent = planned.get((case.head, case.at))
            if intent is None:
                continue
            if case.cause == "head_left":
                left = _departed(history, intent)
                within = left is not None and left <= intent.expires
                assert within, _told(history, [case])
            elif case.cause in ("state_ended", "nothing_followed"):
                assert (case.cause == "state_ended") is _lapsed(history, intent), _told(history, [case])
            else:
                assert case.result != "explained", _told(history, [case])
        found += parity.counted(cases)
    return found


def _without_a_fact(history: History) -> list[tuple[str, str, History]]:
    """The history without the facts of a step at a head, by the kind of the step and the head."""
    found = []
    runs = history.runs or ()
    for kind, head in dict.fromkeys((i.kind, i.head) for i in history.intents if i.kind not in parity.NO_FACT):
        if kind in JOBS:
            jobs = tuple(job for job in history.jobs if job[:2] != (kind, head))
            reviews = tuple(r for r in history.reviews if (f"review_{r.run}", r.head) != (kind, head))
            less = replace(history, jobs=jobs, reviews=reviews)
        elif kind == "ci_cancel":
            less = replace(history, runs=tuple(r for r in runs if r.head != head or r.conclusion != "cancelled"))
        elif kind == "ci_rerun":
            less = replace(history, runs=tuple(r for r in runs if r.head != head or r.attempt == 1))
        elif kind in parity.STARTS:  # one workflow of the two
            less = replace(history, runs=tuple(r for r in runs if (r.head, r.file) != (head, FILES[0])))
        else:
            into = "true" if kind == "draft_hold" else "false"
            gone = ("draft", into) if kind != "merge_request" else ("merged", "merged")
            less = replace(history, changes=tuple(c for c in history.changes if (c.kind, c.new) != gone))
        found.append((kind, head, less))
    return found


def _coordinated(world: Coordinated, history: History, cases: list[parity.Case]) -> None:
    """What the coordinator's rows, another path's start and an unknown origin may say, and no more."""
    by = {(case.head, case.at): case for case in cases if case.kind == "ci_dispatch"}
    begun = [by[key] for key in world.again_at if key in by]
    wrong = [case for case in begun if case.cause != "write_failed"]
    assert not wrong, _told(history, wrong)
    own = {(i.head, i.detail["cycle"]) for i in history.intents if i.kind in parity.STARTS and "done" in i.outcomes}
    refused = {(i.head, i.recorded): i.detail["cycle"] for i in history.intents if i.kind in parity.STARTS}
    alone = [c for c in cases if c.cause == "start_repeated" and (c.head, refused[c.head, c.at]) not in own]
    assert not alone, _told(history, alone)
    # a coordinator that drove the pull request and named no wait explains nothing
    bare = _cases(replace(history, drives=(World.drive(world),)))
    orders = [case for case in bare if case.kind in parity.ORDERS]
    assert not {c.cause for c in orders} & {"coordinator_waited", "no_coordinator", parity_waits.NOT_SAID}
    waited = {(case.kind, case.head, case.at) for case in cases if case.cause == "coordinator_waited"}
    left = [case for case in bare if (case.kind, case.head, case.at) in waited and case.cause != "nothing_followed"]
    assert not left, _told(history, left)
    # the rows say nothing of an order that was followed, nor of any other step
    same = [Counter((c.kind, c.head, c.at) for c in found if c.result == "agree") for found in (cases, bare)]
    assert same[0] == same[1]
    known = history.runs or ()
    if all(run.dispatched is not None for run in known):
        assert "event_not_kept" not in {case.cause for case in cases}


def played(seed: int, repo: str) -> tuple[Counter[tuple[str, str, str]], Counter[tuple[str, str, str]]]:
    """The cases of a history whose every intent was followed, and what became of the agreements without their
    intents."""
    world = _world(seed, repo)
    history = world.play()
    cases = _cases(history)
    wrong = [case for case in cases if case.result == "unexplained" and not _expected(world, case)]
    assert not wrong, _told(history, wrong)
    never = {*FILES} - {run.file for run in history.runs or () if run.head == history.head}
    if world.unfit & never and _merged_in_time(history):
        assert [case.cause for case in cases if case.kind == "merge_request"][-1:] == [parity.MERGED_NOT_GREEN]
    if isinstance(world, Coordinated):
        _coordinated(world, history, cases)
    over = [case for case in cases if _passed_over(history, case)]
    assert not over, _told(history, over)
    known = Counter((case.kind, case.head, case.at) for case in cases)
    last = AT + timedelta(hours=HOURS + MORE - 1)
    twice = [i for i in history.intents if i.recorded < last and known[i.kind, i.head, i.recorded] != 1]
    assert not twice, _told(history, twice)
    split = [case for case in _in_days(history) if case.kind != "status"]
    apart = Counter(split) - Counter(cases) + (Counter(c for c in cases if c.kind != "status") - Counter(split))
    assert not apart, _told(history, list(apart))
    _in_days(_late(history))
    # compared again, a day keeps its result when nothing is newer, and else no difference that stood goes away
    begin, end = AT - timedelta(days=9), AT + timedelta(days=9)
    assert parity.judge_again(history, begin, end, end) == parity.judge(history, begin, end)
    halfway = parity.judge_again(history, begin, end, AT + timedelta(hours=HOURS / 2))
    at_once = parity.judge(history, begin, end)
    places = {(case.kind, case.head, case.at) for case in at_once}
    # a difference whose event has another place by now stays where it was
    moved = [case for case in halfway if (case.kind, case.head, case.at) not in places]
    assert {(case.result, case.cause) for case in moved} <= {("not_judged", "seen_later")}, _told(history, moved)
    own = [case for case in halfway if case not in moved]
    changed = [(old, new) for old, new in zip(at_once, own, strict=True) if old != new]
    assert all(new == replace(old, result="not_judged", cause="seen_later") for old, new in changed)
    assert {old.result for old, _ in changed} <= {"agree", "explained"}
    for other in (_interrupted(history, random.Random(seed)), replace(history, runs=None)):
        wrong = [case for case in _cases(other) if case.result == "unexplained" and not _expected(world, case)]
        assert not wrong, _told(other, wrong)
    for kind, head, rest in _without_a_fact(history):
        still = [case for case in _cases(rest) if (case.kind, case.head, case.result) == (kind, head, "agree")]
        assert not still, _told(rest, still)
    agreed, lost = _agreed(cases), Counter[tuple[str, str, str]]()
    met = {(case.kind, case.head, case.at) for case in cases if case.result == "agree"}
    for intent in history.intents:
        if intent.kind in parity.NO_FACT:
            continue
        without = _cases(replace(history, intents=tuple(i for i in history.intents if i is not intent)))
        less = (intent.kind, intent.head, intent.recorded) in met
        # a start GitHub took in part says since when the one that completed it counts
        left = agreed[intent.kind] - less - (intent.kind in parity.STARTS and "refused:again_partly" in intent.outcomes)
        assert left <= _agreed(without)[intent.kind] <= agreed[intent.kind] - less, _told(history, [intent])
        if less:
            lost += parity.counted(c for c in without if c.kind == intent.kind) - parity.counted(cases)
    return parity.counted(cases), lost


def _told(history: History, about: list[Any]) -> str:
    """The rows of the heads of `about`, in minutes, for a failure."""
    heads = {row.head for row in about}
    rows = [
        (i.recorded, "intent", i.kind, " ".join([i.detail.get("description", ""), *i.outcomes, str(i.claimed or "")]))
        for i in history.intents
        if i.head in heads
    ]
    rows += [(c.at, "change", c.kind, f"{c.old} {c.new}") for c in history.changes]
    rows += [(r.at, "review", str(r.run), r.result) for r in history.reviews if r.head in heads]
    rows += [(at, "job", kind, "") for kind, head, at in history.jobs if head in heads]
    rows += [
        (r.ended, "run", f"{r.id}.{r.attempt}", f"{r.conclusion} {r.created_at} {r.dispatched} {r.rerunnable}")
        for r in history.runs or ()
        if r.head in heads
    ]
    rows += [(at, "lifted", hold, "") for hold, at in history.lifted]
    shown = [f"{(at - AT).total_seconds() / 60:.2f} {' '.join(more)}" for at, *more in sorted(rows)]
    return "\n".join([*(str(row) for row in about), *shown])


@pytest.mark.parametrize("repo", REPOS)
@pytest.mark.parametrize("seed", [*SEEDS, *COORDINATED])
def test_a_history_that_was_followed_has_no_difference_and_no_intent_stands_for_another(seed: int, repo: str) -> None:
    played(seed, repo)


def test_an_intent_nobody_followed_is_explained_only_by_what_ended_its_state() -> None:
    """Of every kind some are explained by a refusal, and some are not though their state had been refused."""
    # in the last two a refusal ends the time of a Review 1
    seeds = (*SEEDS, 217, 378)
    found = sum((idled(seed, repo) for repo in REPOS for seed in seeds), Counter[tuple[str, str, str]]())
    assert {kind for kind, _, cause in found if cause == "nothing_followed"} == set(IDLE)
    assert {kind for kind, _, cause in found if cause == "state_ended"} >= {"review_1", "review_2"}


def test_the_simulation_reaches_what_it_is_for() -> None:
    """Every kind but the hold agrees somewhere, and a dropped intent shows as a difference somewhere."""
    found, lost = Counter[tuple[str, str, str]](), Counter[tuple[str, str, str]]()
    for repo in REPOS:
        for seed in SEEDS:
            cases, without = played(seed, repo)
            found += cases
            lost += without
    kinds = set(parity.KINDS) - set(parity.NO_FACT) - {"draft_hold"}
    assert {kind for kind, result, _ in found if result == "agree"} | {"ci_recover"} == kinds
    assert {kind for kind, _, cause in found if cause == "own_write"} >= set(WRITES) - {"ci_recover"}
    causes = {cause for _, _, cause in found}
    assert {"stale", "write_failed", "run_shared", "owner_not_kept", "person_merge", "merged_not_green"} <= causes
    assert {kind for kind, result, _ in lost if result == "unexplained"} >= {"review_1", "review_2", "ci_dispatch"}


def test_the_simulation_of_the_coordinator_reaches_what_it_is_for() -> None:
    """Its waits, a hand-back, a refused start with and without a later one, and runs without an event."""
    found = Counter[tuple[str, str, str]]()
    for repo in REPOS:
        for seed in COORDINATED:
            found += played(seed, repo)[0]
    causes = {cause for _, _, cause in found}
    assert causes >= {"coordinator_waited", "no_coordinator", "start_repeated", "write_failed", "event_not_kept"}
    assert {kind for kind, _, cause in found if cause == "coordinator_waited"} >= {"review_2", "fix_checks"}
    # a Review 1 is planned with the new head, and of a wait from before it no row says that it went on
    assert "review_1" in {kind for kind, _, cause in found if cause == parity_waits.NOT_SAID}
    assert {kind for kind, result, _ in found if result == "agree"} >= set(JOBS)
