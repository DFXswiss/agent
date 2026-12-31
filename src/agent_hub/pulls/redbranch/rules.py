"""What the stored checks of a branch's head say (ADR-4679): green, red with its causes, or nothing yet. Pure functions,
no database.

**No verdict** (`judge` answers None, and the state before stays): a head without a check, one with a check or a
workflow run that has not ended, one whose checks all passed less than `SETTLE` ago, and one whose checks were cancelled
less than `GRACE` ago - the push that cancelled them follows. A run a newer run of its name replaced does not count
(`derive.superseded_by`), so neither does one cancelled by it. Only after `Rule.stuck` a head whose runs never ended is
judged by what it has.

**The causes**, any number of them at once:

- `rows`: a row of the lists of test runs or response times expired, is missing or names a failed run. Either the check that judges the
  list failed (`list_check_failed`), or it did not run or passed and the rows say so themselves (`row_expired`): a row
  expires without an event of GitHub.
- `code`: a check failed that judges the code (`failed_check`). While the check of a list is red, the checks that turn
  red with it (`Rule.carriers`) name no cause of their own.
- `infrastructure`: a run timed out or never began (`stopped_run`), or never ended (`unfinished_run`).
- `unclear`: a cancelled run nothing replaced (`cancelled`), a check GitHub calls neither failed nor passed
  (`check_error`), a failure on a commit that was green before (`passed_before`), and failing rows in a repository whose
  check names no rule explains (`rows_unjudged`). `unclear` stands wherever the stored state does not prove a cause.

What failed after a run was stopped may only follow from that, so it names no cause. The hub keeps no log of a run: a
runner that broke and that GitHub reports as `failure` reads as `failed_check`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NamedTuple

from agent_hub.pulls import derive
from agent_hub.pulls.lists import TESTS, TIMES

GREEN, RED = "green", "red"
CODE, ROWS, INFRASTRUCTURE, UNCLEAR = KINDS = ("code", "rows", "infrastructure", "unclear")
GRACE = timedelta(minutes=10)
"""How long a cancelled run waits for the push that cancelled it."""
SETTLE = timedelta(minutes=1)
"""How long all checks of a head have passed before it is green: the next job of a workflow may only begin."""
STUCK = timedelta(minutes=120)
"""How long a run may stay without a result where no rule says otherwise."""
CHECKS_MAX = 50
"""The names of red checks a red phase keeps."""
BROKEN = frozenset({"timed_out", "startup_failure"})
CANCELLED = "cancelled"


class Check(NamedTuple):
    """A row of `hub.core_check` with the time it ended, as far as GitHub named one."""

    kind: str
    workflow: str
    name: str
    github_id: int
    conclusion: str | None
    at: datetime | None = None

    @property
    def row(self) -> derive.CheckRow:
        return derive.CheckRow(*self[:5])

    @property
    def pending(self) -> bool:
        return self.conclusion not in derive.FAILURE and self.conclusion not in derive.SUCCESS


class Entry(NamedTuple):
    """A row of a list that does not pass now; `expired_at` is when it stopped passing, None where no time says so."""

    list: str
    entry: str
    expired_at: datetime | None = None


@dataclass(frozen=True)
class Rule:
    """What the check names of a repository mean (`hub.core_branch_rule`)."""

    tests_check: str | None = None
    times_check: str | None = None
    list_branches: frozenset[str] = frozenset()
    carriers: frozenset[str] = frozenset()
    stuck: timedelta = STUCK

    def list_of(self, check: Check) -> str | None:
        """The list the commit status `check` judges."""
        if check.kind != "status":
            return None
        return {self.tests_check: TESTS, self.times_check: TIMES}.get(check.name)


@dataclass(frozen=True)
class Facts:
    """The stored state of a head; `entries` holds only rows of a list the hub took over for this very head."""

    branch: str
    seen_at: datetime
    checks: Sequence[Check]
    running: bool = False
    """A workflow run of the head has not ended, whether or not one of its checks says so."""
    was_green: bool = False
    entries: Sequence[Entry] = ()
    rule: Rule | None = None


class Cause(NamedTuple):
    kind: str
    reason: str
    since: datetime
    entries: tuple[Entry, ...] = ()


@dataclass(frozen=True)
class Verdict:
    """`since` is when the head turned so; `causes` in the order of `KINDS`, empty for a green head."""

    since: datetime
    causes: tuple[Cause, ...] = ()
    checks: tuple[str, ...] = ()

    @property
    def state(self) -> str:
        return RED if self.causes else GREEN

    @property
    def kinds(self) -> list[str]:
        return [cause.kind for cause in self.causes]


def counted(checks: Iterable[Check]) -> list[Check]:
    """The checks of a head that count: no status of the hub itself, and of each name the newest run."""
    found = [check for check in checks if derive.counts_as_check(check.kind, check.name)]
    return [one for one in found if not any(derive.superseded_by(one.row, other.row) for other in found)]


class _Judge:
    """One head at `now`, with its checks sorted by what became of them."""

    def __init__(self, facts: Facts, checks: Sequence[Check], now: datetime) -> None:
        self.facts, self.now = facts, now
        self.rule = facts.rule or Rule()
        self.waiting = [check for check in checks if check.pending]
        self.broken = [check for check in checks if check.conclusion in BROKEN]
        self.cancelled = [check for check in checks if check.conclusion == CANCELLED]
        failed = [check for check in checks if check.conclusion in derive.FAILURE - BROKEN - {CANCELLED}]
        stopped = [*self.broken, *self.cancelled]
        first = min((check.at for check in stopped if check.at is not None), default=None)
        self.own = [
            check
            for check in failed
            if not stopped or (check.at is not None and first is not None and check.at < first)
        ]
        self.statuses = [check for check in checks if self.rule.list_of(check) is not None]
        self.judged = facts.branch in self.rule.list_branches

    def since(self, times: Iterable[datetime | None]) -> datetime:
        """The earliest of `times`, never in the future; when the head was seen where GitHub named none."""
        return min(min((at for at in times if at is not None), default=self.facts.seen_at), self.now)

    def cause(self, kind: str, reason: str, checks: Sequence[Check], entries: Sequence[Entry] = ()) -> Cause:
        return Cause(kind, reason, self.since(check.at for check in checks), tuple(entries))

    def expired(self, since: Iterable[datetime | None] = ()) -> Cause | None:
        """The rows that stopped passing after the newest time of `since` (none: every failing row) as a cause."""
        after = max((at for at in since if at is not None), default=None)
        found = [
            entry
            for entry in self.facts.entries
            if after is None or (entry.expired_at is not None and entry.expired_at > after)
        ]
        if not found:
            return None
        return Cause(ROWS, "row_expired", self.since(entry.expired_at for entry in found), tuple(found))

    def failures(self) -> list[Cause]:
        """The causes of the failures that follow from no stopped run."""
        red = [check for check in self.own if check.conclusion == "failure"]
        if not red:
            return [self.cause(UNCLEAR, "check_error", self.own)] if self.own else []
        listed = [check for check in red if check in self.statuses] if self.judged else []
        others = [check for check in red if check not in listed]
        causes: list[Cause] = []
        if listed:
            lists = {self.rule.list_of(check) for check in listed}
            entries = [entry for entry in self.facts.entries if entry.list in lists]
            causes.append(self.cause(ROWS, "list_check_failed", listed, entries))
            others = [check for check in others if check.name not in self.rule.carriers]
        elif self.facts.rule is None and self.facts.entries:
            return [self.cause(UNCLEAR, "rows_unjudged", red, self.facts.entries)]
        elif self.judged and not self.statuses and (rows := self.expired()) is not None:
            causes.append(rows)  # the check of the lists never ran, the rows fail all the same
        if others:
            kind, reason = (UNCLEAR, "passed_before") if self.facts.was_green else (CODE, "failed_check")
            causes.append(self.cause(kind, reason, others))
        return causes

    def causes(self) -> list[Cause]:
        found = self.failures()
        if self.broken:
            found.append(self.cause(INFRASTRUCTURE, "stopped_run", self.broken))
        elif self.waiting or self.facts.running:
            found.append(Cause(INFRASTRUCTURE, "unfinished_run", self.since(())))
        elif self.cancelled and not self.own:
            found.append(self.cause(UNCLEAR, CANCELLED, self.cancelled))
        if not found and self.judged and self.statuses:  # they passed, so only a row that expired since fails
            rows = self.expired([self.facts.seen_at, *(check.at for check in self.statuses)])
            found.extend([] if rows is None else [rows])
        return sorted(found, key=lambda cause: KINDS.index(cause.kind))


def judge(facts: Facts, now: datetime) -> Verdict | None:
    """The verdict on a head at `now`, None while there is none (module docstring)."""
    checks = counted(facts.checks)
    if not checks:
        return None
    head = _Judge(facts, checks, now)
    if (head.waiting or facts.running) and now - facts.seen_at < head.rule.stuck:
        return None
    causes = head.causes()
    if [cause.reason for cause in causes] == [CANCELLED] and now - causes[0].since < GRACE:
        return None
    if not causes:
        passed_at = min(max((check.at for check in checks if check.at is not None), default=facts.seen_at), now)
        return Verdict(passed_at) if now - passed_at >= SETTLE else None
    red = {check.name for check in checks if check.conclusion not in derive.SUCCESS}
    return Verdict(min(cause.since for cause in causes), tuple(causes), tuple(sorted(red)[:CHECKS_MAX]))
