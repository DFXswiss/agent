"""The driver of the working mode `coordinator` (ADR-840): it sequences the pull request of one task.

`decide(current)` is a deterministic function of what the frame hands it (`modes.steps.Current`): the driver state
(step and counters), the time of the pass, whether the turn of the task's main session has ended, the task's pull
requests (`results.task_pulls`) and the task's records of the watched operation types. It reads nothing itself and
holds no credential; every read and write is an operation the frame requests for the task's main session.

- **The pull request** is the task's one with the highest number. Without one the driver rests (`start`) and reads
  nothing on GitHub.
- **The head** comes from the newest `github.get_pull_request` `brief` of that pull request that was requested after
  the newest `github.push` or `github.rebase` of the task finished (`_usable`); without such a read the step requests
  one and decides at the next step - none while one is on its way, and after `READS_FAILED` failed reads in a row it
  asks the person.
- **A review run** is the driver's own `subagent.request` whose purpose is `PURPOSE` (the run, the pull request, the
  first `SHORT` digits of the head), requested after the driver started (counter `epoch`); its child is the session
  of the result, its verdict the one of that child on that head in the newest `github.list_reviews`.
- **Steps** (ADR-840 section 3): `start`, `observe`, `review_1`, `review_2`, `checks`, `done`, `fixing`, `conflict`,
  `asked`, `closed`. The review steps follow their run whatever the session does; every other step acts on the
  session's work only once its turn has ended. A step that wakes the session requests the operation it hands over
  last: a fresh read, a fresh `github.list_reviews`, or `github.merge_base` alone.
- **Counters**: `epoch` (the driver's start), `since` (the start of the current wait), `rounds` (findings, red checks
  and conflicts; at more than `ROUNDS` the driver asks the person), `retries` (a review run started again after
  `REVIEW_WAIT`). Times are seconds since the epoch.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_runner.modes.steps import START, Current, Record, Step

MODE = "coordinator"
OBSERVE, REVIEW_1, REVIEW_2, CHECKS, DONE = "observe", "review_1", "review_2", "checks", "done"
FIXING, CONFLICT, ASKED, CLOSED = "fixing", "conflict", "asked", "closed"

POLL = 180.0
CLOSED_POLL = 3600.0
"""The interval of `closed`, `done` and `asked`: nothing is expected soon, a change is still seen."""
REVIEW_WAIT = 4 * 3600
FIX_WAIT = 2 * 3600
CHECKS_WAIT = 6 * 3600
ROUNDS = 10
READS_FAILED = 5
"""Failed reads of the pull request in a row after which the person is asked."""
SHORT = 12

READ = "github.get_pull_request"
REVIEWS = "github.list_reviews"
MERGE_BASE = "github.merge_base"
START_RUN = "subagent.request"
STOP_RUN = "subagent.stop"
ASK = "human.question"
PUSHES = frozenset({"github.push", "github.rebase"})
FAILED = frozenset({"rejected", "denied", "failed", "expired"})
PENDING = frozenset({"received", "accepted", "executing"})
OUTCOMES = frozenset({"passed", "rejected"})

PURPOSE = "coordinator run {run} {repo}#{number} {short}"
PURPOSE_RE = re.compile(r"^coordinator run ([12]) (\S+)#([1-9][0-9]{0,9}) ([0-9a-f]{12})$")
PROMPT = (
    "You are review run {run} of the working mode coordinator for the pull request"
    " https://github.com/{repo}/pull/{number} at head {head}. Read CONTRIBUTING.md and REVIEW.md at the base revision."
    " Review this pull request against those files and against the linked issue. Do not change any files: commit"
    " nothing and push nothing. Do one complete pass over the change at this head. Then post your review as the A38"
    ' review comment of the {ordinal} run for exactly this head (github.comment with "a38_review": true) and give'
    " review.verdict for exactly this head: passed when you found no defect, rejected otherwise with the defects in its"
    " summary. Then end your turn."
)
ORDINALS = {1: "first", 2: "second"}
QUESTION = (
    "The working mode coordinator stopped at the pull request https://github.com/{repo}/pull/{number}: {reason}."
    " Tell the session how to go on. A new push to the pull request lets the mode continue; to have the same head"
    " reviewed again, switch the mode off and on; to stop the mode, switch it off."
)
REASONS = {
    "rounds": f"{ROUNDS} rounds of findings and red checks are used up",
    "no_verdict": "a review run gave no verdict twice",
    "not_started": "a review run could not be started",
    "checks": "the checks of the head did not finish within 6 hours",
    "no_push": "no new push came within 2 hours after the session was woken",
    "no_read": f"the pull request could not be read {READS_FAILED} times in a row",
}

Request = tuple[str, Mapping[str, Any]]


@dataclass(frozen=True)
class Pull:
    repo: str
    number: int


@dataclass(frozen=True)
class Read:
    """One `github.get_pull_request` `brief` answer of the pull request."""

    head: str
    open: bool
    mergeable: bool | None
    checks: str | None
    at: datetime


@dataclass(frozen=True)
class Run:
    """One review run the driver started."""

    run: int
    short: str
    child: str | None
    failed: bool
    at: datetime


def _pull(pulls: frozenset[tuple[str, int]]) -> Pull | None:
    if not pulls:
        return None
    repo, number = max(pulls, key=lambda item: (item[1], item[0]))
    return Pull(repo, number)


def _ours(record: Record, pull: Pull) -> bool:
    params = record.params
    return str(params.get("repo", "")).lower() == pull.repo and params.get("number") == pull.number


def _reads(records: Sequence[Record], pull: Pull) -> list[Read]:
    """The succeeded `brief` reads of the pull request, newest first."""
    found = []
    for record in records:
        if record.type != READ or record.state != "succeeded" or record.params.get("brief") is not True:
            continue
        head = (record.result or {}).get("head")
        sha = head.get("sha") if isinstance(head, Mapping) else None
        if not _ours(record, pull) or not isinstance(sha, str):
            continue
        result = record.result or {}
        mergeable, checks = result.get("mergeable"), result.get("checks")
        checks_state = checks.get("state") if isinstance(checks, Mapping) else None
        found.append(
            Read(
                head=sha,
                open=result.get("state") == "open",
                mergeable=mergeable if isinstance(mergeable, bool) else None,
                checks=checks_state if isinstance(checks_state, str) else None,
                at=record.created_at,
            )
        )
    return found


def _read_states(records: Sequence[Record], pull: Pull) -> list[str]:
    """The states of the driver's `brief` reads of the pull request, newest first."""
    return [
        record.state
        for record in records
        if record.type == READ and record.params.get("brief") is True and _ours(record, pull)
    ]


def _pushed(records: Sequence[Record]) -> datetime | None:
    """When the task's newest push or rebase finished."""
    return max(
        (record.updated_at for record in records if record.type in PUSHES and record.state == "succeeded"), default=None
    )


def _usable(reads: Sequence[Read], pushed: datetime | None) -> Read | None:
    """The newest read requested after the last push finished (a read before it may show an older head)."""
    for read in reads:
        if pushed is None or read.at > pushed:
            return read
    return None


def _runs(records: Sequence[Record], pull: Pull, epoch: datetime) -> list[Run]:
    """The review runs of the pull request the driver started since `epoch`, newest first."""
    found = []
    for record in records:
        match = PURPOSE_RE.fullmatch(str(record.params.get("purpose", ""))) if record.type == START_RUN else None
        if match is None or record.created_at < epoch:
            continue
        if match[2].lower() != pull.repo or int(match[3]) != pull.number:
            continue
        child = (record.result or {}).get("session_id")
        found.append(
            Run(
                int(match[1]),
                match[4],
                child if isinstance(child, str) else None,
                record.state in FAILED,
                record.created_at,
            )
        )
    return found


def _verdict(records: Sequence[Record], pull: Pull, run: Run, head: str) -> str | None:
    """The outcome the run's child gave on `head` in the newest `github.list_reviews`, None without one."""
    for record in records:
        if record.type != REVIEWS or record.state != "succeeded" or not _ours(record, pull):
            continue
        verdicts = (record.result or {}).get("verdicts")
        for item in verdicts if isinstance(verdicts, list) else []:
            if (
                isinstance(item, Mapping)
                and run.child is not None
                and item.get("session_id") == run.child
                and item.get("head_sha") == head
                and item.get("outcome") in OUTCOMES
            ):
                return str(item["outcome"])
        return None
    return None


class _Pass:
    """One step of the driver for one pull request (module docstring)."""

    def __init__(self, current: Current, pull: Pull, at: datetime, counters: dict[str, int]) -> None:
        self.current, self.pull, self.counters = current, pull, counters
        self.now = int(at.timestamp())
        self.reads = _reads(current.records, pull)
        self.pushed = _pushed(current.records)
        self.read = _usable(self.reads, self.pushed)
        self.runs = _runs(current.records, pull, datetime.fromtimestamp(counters["epoch"], UTC))

    # -- requests

    def read_op(self) -> Request:
        return (READ, {"repo": self.pull.repo, "number": self.pull.number, "brief": True})

    def reviews_op(self) -> Request:
        return (REVIEWS, {"repo": self.pull.repo, "number": self.pull.number})

    def stop(self, run: Run | None) -> tuple[Request, ...]:
        return ((STOP_RUN, {"session_id": run.child}),) if run is not None and run.child is not None else ()

    # -- outcomes

    def go(
        self, step: str, requests: Sequence[Request], *, wake: bool = False, every: float = POLL, **changes: int
    ) -> Step:
        return Step(step, {**self.counters, **changes}, every, tuple(requests), wake)

    def stay(self, step: str, *extra: Request) -> Step:
        every = CLOSED_POLL if step in (DONE, ASKED) else POLL
        return self.go(step, (*extra, self.read_op()), every=every)

    def ask(self, reason: str, *before: Request) -> Step:
        question = QUESTION.format(repo=self.pull.repo, number=self.pull.number, reason=REASONS[reason])
        return self.go(
            ASKED, (*before, (ASK, {"question": question}), self.read_op()), every=CLOSED_POLL, since=self.now
        )

    def start_run(self, run: int, head: str, *before: Request, retries: int = 0) -> Step:
        params = {
            "purpose": PURPOSE.format(run=run, repo=self.pull.repo, number=self.pull.number, short=head[:SHORT]),
            "prompt": PROMPT.format(
                run=run, repo=self.pull.repo, number=self.pull.number, head=head, ordinal=ORDINALS[run]
            ),
        }
        step = REVIEW_1 if run == 1 else REVIEW_2
        requests = (*before, (START_RUN, params), self.read_op(), self.reviews_op())
        return self.go(step, requests, since=self.now, retries=retries)

    def round(self) -> int:
        return int(self.counters.get("rounds", 0)) + 1

    # -- facts

    def run_of(self, run: int, head: str) -> Run | None:
        return next((found for found in self.runs if found.run == run and head.startswith(found.short)), None)

    def verdict(self, run: Run, head: str) -> str | None:
        return _verdict(self.current.records, self.pull, run, head)

    def passed(self, run: int, head: str) -> bool:
        found = self.run_of(run, head)
        return found is not None and not found.failed and self.verdict(found, head) == "passed"

    def since(self) -> int:
        return int(self.counters.get("since", self.now))

    def moved(self, read: Read) -> bool:
        """The head differs from the one of the wait's start (`since`): the head of the newest read before it, or -
        when no read of that time is left - a push that finished after it."""
        start = datetime.fromtimestamp(self.since(), UTC)
        before = [found for found in self.reads if found.at <= start]
        if before:
            return read.head != before[0].head
        return self.pushed is not None and self.pushed > start

    # -- steps

    def unread(self, step: str) -> Step:
        """No read after the last push: one is requested - none while one is on its way; after `READS_FAILED` failed
        reads in a row the person is asked, and then one read an hour is tried."""
        step = OBSERVE if step == START else step
        states = _read_states(self.current.records, self.pull)
        if states and states[0] in PENDING:
            return Step(step, self.counters, POLL)
        if len(states) >= READS_FAILED and all(found in FAILED for found in states[:READS_FAILED]):
            return self.stay(ASKED) if step == ASKED else self.ask("no_read")
        every = CLOSED_POLL if step in (DONE, ASKED, CLOSED) else POLL
        return self.go(step, (self.read_op(),), every=every)

    def review(self, run: int, read: Read) -> Step:  # noqa: PLR0911 - one return per outcome of the run
        found = self.run_of(run, read.head)
        if found is None:  # a new head: this run is over
            old = next((item for item in self.runs if item.run == run), None)
            return self.go(OBSERVE, (*self.stop(old), self.read_op()))
        if found.failed:
            return self.ask("not_started")
        outcome = self.verdict(found, read.head)
        if outcome == "passed":
            if run == 1:
                return self.start_run(2, read.head, *self.stop(found))
            return self.go(CHECKS, (*self.stop(found), self.read_op()), since=self.now)
        if outcome == "rejected":
            return self.findings(self.stop(found), self.reviews_op())
        if self.now - self.since() >= REVIEW_WAIT:
            if int(self.counters.get("retries", 0)) == 0:
                return self.start_run(run, read.head, *self.stop(found), retries=1)
            return self.ask("no_verdict", *self.stop(found))
        return self.stay(REVIEW_1 if run == 1 else REVIEW_2, self.reviews_op())

    def findings(self, before: Sequence[Request], handed: Request, step: str = FIXING) -> Step:
        """A round - findings, red checks or a conflict: the session is woken with `handed`, or the person is asked."""
        rounds = self.round()
        if rounds > ROUNDS:
            self.counters["rounds"] = rounds
            return self.ask("rounds", *before)
        return self.go(step, (*before, handed), wake=True, since=self.now, rounds=rounds)

    def checks(self, read: Read) -> Step:
        if not self.passed(2, read.head):
            return self.go(OBSERVE, (self.read_op(),))
        if read.checks == "success":
            return self.go(DONE, (self.read_op(),), wake=True, every=CLOSED_POLL)
        if read.checks == "failure":
            return self.findings((), self.read_op())
        if self.now - self.since() >= CHECKS_WAIT:
            return self.ask("checks")
        return self.stay(CHECKS)

    def waiting(self, step: str, read: Read) -> Step | None:  # noqa: PLR0911 - one return per way out of the wait
        """`fixing`, `conflict` and `asked` once the turn has ended; None: go on as `observe`."""
        if self.moved(read):
            if step == ASKED:
                self.counters["rounds"] = 0
            return None
        if step == ASKED:
            return self.stay(ASKED)
        if step == CONFLICT and read.mergeable is not False:
            return None  # GitHub no longer reports the conflict
        if step == FIXING and self.passed(2, read.head):  # the checks of a reviewed head, judged again
            if read.checks == "success":
                return self.go(DONE, (self.read_op(),), wake=True, every=CLOSED_POLL)
            if read.checks != "failure":
                return self.go(CHECKS, (self.read_op(),), since=self.now)
        if self.now - self.since() >= FIX_WAIT:
            return self.ask("no_push")
        return self.stay(step)

    def observe(self, step: str, read: Read) -> Step:  # noqa: PLR0911 - one return per state of the head's runs
        if read.mergeable is False:
            merge = (MERGE_BASE, {"repo": self.pull.repo, "number": self.pull.number})
            return self.findings((), merge, CONFLICT)
        head = read.head
        for run in (1, 2):
            found = self.run_of(run, head)
            if found is None:
                previous = self.run_of(1, head) if run == 2 else None
                return self.start_run(run, head, *self.stop(previous))
            if found.failed:
                return self.ask("not_started")
            outcome = self.verdict(found, head)
            if outcome is None:  # the run goes on (a restart, or the verdict is not read yet)
                waiting_since = int(found.at.timestamp())
                return self.go(
                    REVIEW_1 if run == 1 else REVIEW_2, (self.read_op(), self.reviews_op()), since=waiting_since
                )
            if outcome == "rejected":  # the session was woken for it and ended its turn without a push
                return self.go(FIXING, (self.read_op(),), since=self.now)
        if step == DONE:
            return self.stay(DONE)
        return self.go(CHECKS, (self.read_op(),), since=self.now)


def decide(current: Current) -> Step:  # noqa: PLR0911 - one return per step of the machine
    """The next step (module docstring)."""
    at = current.at or datetime.now(UTC)
    counters = {key: int(value) for key, value in current.counters.items()}
    counters.setdefault("epoch", int(at.timestamp()))
    pull = _pull(current.pulls)
    if pull is None:
        return Step(START, counters, POLL)
    one = _Pass(current, pull, at, counters)
    read = one.read
    if read is None:
        return one.unread(current.step)
    if not read.open:
        running = next((run for run in one.runs if current.step == (REVIEW_1 if run.run == 1 else REVIEW_2)), None)
        return Step(CLOSED, counters, CLOSED_POLL, (*one.stop(running), one.read_op()))
    if current.step == CLOSED:  # reopened: the runs start again, their children were stopped at `closed`
        counters["epoch"] = one.now
        one = _Pass(current, pull, at, counters)
    step = OBSERVE if current.step in (START, CLOSED) else current.step
    if step in (REVIEW_1, REVIEW_2):
        return one.review(1 if step == REVIEW_1 else 2, read)
    if not current.turn_ended:
        return one.stay(step)
    if step == CHECKS:
        return one.checks(read)
    if step in (FIXING, CONFLICT, ASKED):
        waited = one.waiting(step, read)
        if waited is not None:
            return waited
    return one.observe(step, read)


@dataclass(frozen=True)
class CoordinatorDriver:
    """The driver of the mode `coordinator` (module docstring)."""

    reads_github: bool = True
    watches: frozenset[str] = frozenset({READ, REVIEWS, START_RUN, *PUSHES})
    pulls: bool = True

    async def step(self, current: Current) -> Step:
        return decide(current)
