"""The same pull requests without the coordinator: each main session leads its own by the rules of the platform.

It is a model for the comparison and no measurement of production. What it assumes (`ASSUMED`, named in every result):
the session does one thing at a time, in the order the results reach it, each as long as a turn of the trial with the
coordinator (`actors.Times.turn`); it knows a result at once when it is free, forgets nothing and makes no mistake; it
looks at a pull request that shows it nothing new every `LOOKS_EVERY` seconds. The hub does what it does without the
mode: it starts the light checks after a clean Review 1 and merges what is Ready. Reviews, fixes and checks take as long
as with the coordinator, by the same draws.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from typing import Any

from agent_hub.coordinator import machine
from tests.platform.trial.actors import Crew, Session, Task, Work

LOOKS_EVERY = 900.0
"""The seconds after which the session looks again at a pull request nothing was heard of."""
LIGHT = ("platform-pr-check.yml", "platform-static.yml")
ASSUMED = (
    "without the coordinator a main session does one thing at a time, in the order the results reach it",
    "without the coordinator the session forgets nothing, skips no rule and ends no turn too early",
    "without the coordinator a head that took the base in gets both reviews anew, not the reduced one",
    "without the coordinator the session opens its next pull requests beside its other work",
    f"without the coordinator the session looks at a silent pull request every {LOOKS_EVERY / 60:.0f} minutes",
)


class SelfLed(Crew):
    """The actors of a trial without the coordinator (module docstring)."""

    def __init__(self, *args: Any, **options: Any) -> None:
        super().__init__(*args, **options)
        self._todo: dict[str, deque[Work]] = {}
        self._at_work: set[str] = set()
        self._looks: dict[int, int] = {}

    def told(self, work: Work, what: str) -> None:
        """A result of `work` reaches its session, which takes it once it is free."""
        waiting = self._todo.setdefault(work.task, deque())
        if work.open and work not in waiting:
            waiting.append(work)
            self._take(self.tasks[work.task])
        self._look_later(work)

    def _look_later(self, work: Work) -> None:
        mark = self._looks[work.number] = self._looks.get(work.number, 0) + 1

        def look() -> None:
            if work.open and self._looks[work.number] == mark:
                self.told(work, "look")

        self.driver.after(LOOKS_EVERY, "look", look)

    def _take(self, task: Task) -> None:
        waiting = self._todo.get(task.id)
        session = self.main_of(task)
        if not waiting or task.id in self._at_work or session is None:  # without a session a later look finds one
            return
        if session.device.id in self.lost:  # as without a session
            return
        work = waiting.popleft()
        self._at_work.add(task.id)
        self.work_begins(session)
        session.open += 1

        def over() -> None:
            if session.state == "working" and self.offline(session, "turn", over):
                return
            self._at_work.discard(task.id)
            if session.state == "working":
                if work.open:
                    self.step(session, work)
                self.finished(session)
            self._take(task)

        self.driver.after(self.draw(f"{work.name}/turn", self.times.turn), "turn", over)

    def step(self, session: Session, work: Work) -> None:
        """The next step of `work` by the rules: a conflict, Review 1, the findings, the checks, Review 2, Ready."""
        pull = self.repo.pulls[work.number]
        if sum(work.busy.values()) > 0:
            return
        if self.repo.conflicts(pull):
            session.open += 1
            self.resolve(session, work)
            return
        head = self.repo.head_of(pull)
        newest = {one[1]: one[3] for one in work.reviewed if one[2] == head}
        if newest.get(1) is None:
            self.review(session, work, 1, head)
        elif "findings" in newest.values():
            self.fix(session, work, machine.FIX_REVIEW)
        elif (checks := self._light(head)) == "failure":
            self.fix(session, work, machine.FIX_CHECKS)
        elif checks == "success" and newest.get(2) is None:
            self.review(session, work, 2, head)
        elif checks == "success":
            self.ready(work)

    def _light(self, head: str) -> str | None:
        """What the newest light runs of the head say together; None while one runs or is missing."""
        newest = {run.file: run for run in self.repo.runs.values() if run.sha == head and run.file in LIGHT}
        said = {run.conclusion for run in newest.values()}
        if len(newest) < len(LIGHT) or None in said:
            return None
        return "success" if said == {"success"} else "failure"

    def reason(self, state: machine.State | None, work: Work, begin: datetime | None) -> str | None:
        """What a pull request waits for when its session leads it: work, the session, or the checks."""
        for kind, count in work.busy.items():
            if count > 0:
                return f"work: {kind}"
        if work in self._todo.get(work.task, ()):
            return "the session: other work first"
        if work.task in self._at_work:
            return "the session: at work"
        head = self.repo.head_of(self.repo.pulls[work.number])
        clean = {one[1] for one in work.reviewed if one[2] == head and one[3] == "clean"}
        if 1 in clean and self._light(head) is None:
            return "the light checks"
        return "the merge" if clean == {1, 2} else None
