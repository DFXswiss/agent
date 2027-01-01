"""What the stored checks of a branch's head say (ADR-4679): green, red with its causes, or nothing yet. Pure functions,
no database.

**No verdict** (`decide` answers `Wait`, `judge` None, and the state before stays): a head without a check, one with a
check or a workflow run that has not ended, and one whose checks were cancelled less than `GRACE` ago - the push that
cancelled them follows. A head whose checks all passed waits for `SETTLE` only while the hub knows of no workflow run of
it that ended; `Wait.until` says when time alone brings the verdict. A run a newer run of its name replaced does not
count (`derive.superseded_by`), so neither does one cancelled by it, nor does a check the repository's rule names as
none of the branch (`Rule.ignored`). Only once every open run has been open for `Rule.stuck`, from its own start on, a
head whose runs never ended is judged by what it has.

**The causes**, any number of them at once:

- `rows`: a row of the lists of test runs or response times expired, is missing or names a failed run. Either the check
  that judges the list failed (`list_check_failed`), or it gave no result or passed before and the rows say so
  themselves (`row_expired`): a row expires without an event of GitHub.
- `code`: a check failed that judges the code (`failed_check`). While the check of a list is red or gave no result, the
  checks that turn red with it (`Rule.carriers`) name no cause of their own, and beside another failed check they only
  repeat it.
- `infrastructure`: a run timed out or never began (`stopped_run`), or never ended (`unfinished_run`).
- `unclear`: a cancelled run nothing replaced (`cancelled`), a check GitHub calls neither failed nor passed and that no
  other cause explains (`check_error`), a failure on a commit that was green before (`passed_before`), and failing rows
  in a repository whose check names no rule explains (`rows_unjudged`). `unclear` stands wherever the stored state does
  not prove a cause.

**What a head leaves open** (`Verdict.unsure`): the kinds of cause it neither names nor rules out - the code behind a
stopped run or behind a red list, the rows of a list the hub could not read. Such a head is no proof that a commit was
free of the cause (`agent_hub.pulls.redbranch.origin`), and it closes nothing: an open cause of such a kind goes on as
it is (`Verdict.kept`), unless the head proves it over. The rows count as open as well where the head names rows of a
list the hub could not read there: it does not say that no other row of that list failed.

**When an open cause goes on** (`_Judge.follow`, `_Judge.kept`; the table is in ADR-4679, point 8). One cause of a kind
is open at a time. It is over only where the head proves it, and then another defect of its kind is a new cause with an
origin of its own; until then that one waits. For a defect of the code and a failure on a commit that was green before
(`_Judge.left`), a check that named it and

- still fails: it goes on, by the checks that still do;
- passed: that check no longer names it, and with none left it is over. Of carriers alone one that passed is enough,
  since a defect that one of them showed turns it red again (ADR-4679, point 8, names the limits);
- has no result, or fails as a carrier beside a red list: it goes on where the head has something that hides a result
  (`_Judge.hides`), and is over on a complete head, which no longer has that check.

Of the rows only those that came with the cause count, in the same way: failing or in a list the hub could not read, it
goes on; it is over where the check of their list passed or the hub read the list and none of them fails. A list whose
check named the cause without a row of it (`Rule.unread`) holds the cause open until that check passes, and the rows the
hub reads there first came with the cause. A check of a list that fails only later holds nothing open (`late_checks`),
as a late row does not; what is left of both at the end begins a cause of its own (`_Judge.leftover`). A cause no commit
brought is over as well when a row fails beside it that did not expire: a commit brought that one.
A failure on a commit that was green before goes on on the next commits too, and a check failing beside it there is a
defect of the code.

**What passed before the lists** (`Rule.lists_after_checks`): where the statuses of the lists are posted only after
earlier steps of the carriers passed, such a status proves these steps. A defect named while no such status stood
(`Cause.before_lists`) is over once they stand, also when the carriers go on failing with a list. A defect that showed
beside them may hide behind a red list, and its cause stays open until the list passes. It gives way where the carriers
fail before the lists: what stops them there is another defect.

What failed after a run was stopped may only follow from that, so it names no cause. The hub keeps no log of a run: a
runner that broke and that GitHub reports as `failure` reads as `failed_check`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import NamedTuple

from agent_hub.pulls import derive
from agent_hub.pulls.lists import LISTS, TESTS, TIMES

GREEN, RED = "green", "red"
CODE, ROWS, INFRASTRUCTURE, UNCLEAR = KINDS = ("code", "rows", "infrastructure", "unclear")
ROW_EXPIRED, UNFINISHED, CANCELLED = "row_expired", "unfinished_run", "cancelled"
"""The reasons time alone brings (the first two), and the conclusion and reason of a cancelled run."""
LIST_CHECK_FAILED = "list_check_failed"
"""The reason of rows the check of their list named."""
PASSED_BEFORE = "passed_before"
"""The reason of a failure on a commit that was green before."""
GRACE = timedelta(minutes=10)
"""How long a cancelled run waits for the push that cancelled it."""
SETTLE = timedelta(minutes=1)
"""How long all checks of a head have passed before it is green where the hub knows of no workflow run of the head: the
next job of a workflow may only begin."""
STUCK = timedelta(minutes=120)
"""How long a run may stay without a result where no rule says otherwise."""
CHECKS_MAX = 200
"""The names of red checks a red phase keeps, and each of its causes."""
BROKEN = frozenset({"timed_out", "startup_failure"})


class Check(NamedTuple):
    """A row of `hub.core_check` with the time it ended and the time it began, as far as GitHub named them."""

    kind: str
    workflow: str
    name: str
    github_id: int
    conclusion: str | None
    at: datetime | None = None
    started: datetime | None = None

    @property
    def row(self) -> derive.CheckRow:
        return derive.CheckRow(*self[:5])

    @property
    def pending(self) -> bool:
        return self.conclusion not in derive.FAILURE and self.conclusion not in derive.SUCCESS

    @property
    def passed(self) -> bool:
        return self.conclusion in derive.SUCCESS


class Entry(NamedTuple):
    """A row of a list that does not pass now; `expired_at` is when it stopped passing, None where no time says so.
    `late` marks one that did not come with the cause that names it."""

    list: str
    entry: str
    expired_at: datetime | None = None
    late: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return self.list, self.entry


@dataclass(frozen=True)
class Rule:
    """What the check names of a repository mean (`hub.core_branch_rule`)."""

    tests_check: str | None = None
    times_check: str | None = None
    list_branches: frozenset[str] = frozenset()
    carriers: frozenset[str] = frozenset()
    stuck: timedelta = STUCK
    ignored: frozenset[str] = frozenset()
    lists_after_checks: bool = False
    """The statuses of the lists are posted only once the steps of the carriers before them passed."""

    @property
    def checked(self) -> Mapping[str, str]:
        """The lists a commit status judges, by the name of that status."""
        named = ((self.tests_check, TESTS), (self.times_check, TIMES))
        return {check: name for check, name in named if check is not None}

    def list_of(self, check: Check) -> str | None:
        """The list the commit status `check` judges."""
        return self.checked.get(check.name) if check.kind == "status" else None

    def unread(self, cause: Held | Cause) -> set[str]:
        """The lists that name the cause of the rows `cause` by their check alone: the hub had not read them, or the row
        is missing there. Every list where nothing says which."""
        named = {self.checked[name] for name in cause.checks if name in self.checked}
        return named - {entry.list for entry in cause.entries} or (set() if cause.entries else set(LISTS))

    def ignores(self, *names: str) -> bool:
        """Whether one of the `names` - of a check or of its workflow - is none of the branch: the rule names it, or
        the workflow whose jobs GitHub shows as `<workflow> / <job>`."""
        return any(name == one or name.startswith(f"{one} / ") for name in names for one in self.ignored)


class Held(NamedTuple):
    """An open cause of the branch as it is stored; `checks` are the red checks that named it. `unbrought`: no commit
    brought it. `more`: it has more rows than `entries`. `here`: the newest head named or kept it before. `late_checks`:
    the checks of a list that failed beside a cause of the rows and did not come with it."""

    kind: str
    reason: str
    since: datetime
    entries: tuple[Entry, ...] = ()
    checks: tuple[str, ...] = ()
    before_lists: bool = False
    unbrought: bool = False
    more: bool = False
    here: bool = False
    late_checks: tuple[str, ...] = ()

    @property
    def defect(self) -> bool:
        """Failed checks named it, so it is over only where a head proves that (`_Judge.left`)."""
        return self.kind == CODE or self.reason == PASSED_BEFORE

    @property
    def cut(self) -> bool:
        """Some rows that came with it may not be in `entries`: the late ones are stored last."""
        return self.more and not any(entry.late for entry in self.entries)


@dataclass(frozen=True)
class Facts:
    """The stored state of a head; `entries` holds only rows of a list the hub took over for this very head, and `known`
    names those lists."""

    branch: str
    seen_at: datetime
    checks: Sequence[Check]
    running: Sequence[datetime] = ()
    """When each workflow run of the head that has not ended began, whether or not one of its checks says so."""
    ended: bool = False
    """The hub knows of a workflow run of the head that ended."""
    was_green: bool = False
    entries: Sequence[Entry] = ()
    known: frozenset[str] = frozenset()
    held: Sequence[Held] = ()
    rule: Rule | None = None


class Cause(NamedTuple):
    """A cause a head names; `before_lists`: only carriers name it, on a head without the statuses of the lists
    (`Rule.lists_after_checks`); `late_checks` as in `Held`."""

    kind: str
    reason: str
    since: datetime
    entries: tuple[Entry, ...] = ()
    checks: tuple[str, ...] = ()
    before_lists: bool = False
    late_checks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Verdict:
    """`since` is when the head turned so; `causes` in the order of `KINDS`, empty for a green head and for one that is
    red only by the open causes it leaves open (`kept`). `on` are the kinds whose open cause goes on in `causes`; any
    other cause there is new. `leftover`: the cause of the rows there is what an ended one left (`_Judge.leftover`)."""

    since: datetime
    causes: tuple[Cause, ...] = ()
    checks: tuple[str, ...] = ()
    kept: tuple[Held, ...] = ()
    unsure: frozenset[str] = field(default=frozenset(), compare=False)
    on: frozenset[str] = field(default=frozenset(), compare=False)
    leftover: bool = field(default=False, compare=False)

    @property
    def state(self) -> str:
        return RED if self.causes or self.kept else GREEN

    @property
    def kinds(self) -> list[str]:
        """The kinds of cause the head itself names."""
        return [cause.kind for cause in self.causes if not (self.leftover and cause.kind == ROWS)]


class Wait(NamedTuple):
    """There is no verdict yet; `until` is when time alone brings one, None where the end of a run does."""

    until: datetime | None = None


def counted(checks: Iterable[Check], rule: Rule | None = None) -> list[Check]:
    """The checks of a head that count: no status of the hub itself, none the rule ignores, and of each name the newest
    run."""
    ignores = (rule or Rule()).ignores
    found = [
        check
        for check in checks
        if derive.counts_as_check(check.kind, check.name) and not ignores(check.name, check.workflow)
    ]
    return [one for one in found if not any(derive.superseded_by(one.row, other.row) for other in found)]


def _names(checks: Iterable[Check]) -> tuple[str, ...]:
    return tuple(sorted({check.name for check in checks})[:CHECKS_MAX])


class _Judge:
    """One head at `now`, with its checks sorted by what became of them."""

    def __init__(self, facts: Facts, now: datetime) -> None:
        self.facts, self.now = facts, now
        self.rule = facts.rule or Rule()
        self.checks = checks = counted(facts.checks, facts.rule)
        waiting = [check for check in checks if check.pending]
        self.starts = [*(check.started or check.at or facts.seen_at for check in waiting), *facts.running]
        self.broken = [check for check in checks if check.conclusion in BROKEN]
        self.cancelled = [check for check in checks if check.conclusion == CANCELLED]
        self.stopped = [*self.broken, *self.cancelled]
        failed = [check for check in checks if check.conclusion in derive.FAILURE - BROKEN - {CANCELLED}]
        first = min((check.at for check in self.stopped if check.at is not None), default=None)
        self.own = [
            check
            for check in failed
            if not self.stopped or (check.at is not None and first is not None and check.at < first)
        ]
        self.judged = facts.branch in self.rule.list_branches
        self.statuses = {
            name: check for check in checks if self.judged and (name := self.rule.list_of(check)) is not None
        }
        self.held = {held.kind: held for held in facts.held}

    def since(self, times: Iterable[datetime | None]) -> datetime:
        """The earliest of `times`, never in the future; when the head was seen where GitHub named none."""
        return min(min((at for at in times if at is not None), default=self.facts.seen_at), self.now)

    def cause(self, kind: str, reason: str, checks: Sequence[Check], entries: Sequence[Entry] = ()) -> Cause:
        return Cause(kind, reason, self.since(check.at for check in checks), tuple(entries), _names(checks))

    # --- the lists ---

    def judged_at(self, name: str) -> datetime | None:
        """Up to when the passed check of the list `name` surely judged its rows, None where it did not pass: it judged
        them some time before it ended, so nothing says that it saw a row that expired since the head was seen. This one
        boundary opens a cause of such a row (`fails`) and closes it (`says`); with two, a row that expired between them
        would begin its cause anew at every look."""
        status = self.statuses.get(name)
        if status is None or not status.passed:
            return None
        return min(self.facts.seen_at, status.at or self.facts.seen_at)

    def fails(self, entry: Entry) -> bool:
        """Whether a failing row is a cause although no check of its list failed: it expired after the check that passed
        judged the rows (`judged_at`)."""
        if entry.list not in self.statuses:
            # the check of the list never ran: as long as nothing else fails, nothing says it will not
            return bool(self.own or self.stopped or self.starts)
        judged = self.judged_at(entry.list)
        return judged is None or (entry.expired_at is not None and entry.expired_at > judged)

    def says(self, name: str) -> bool:
        """Whether this head says of the list `name` that its rows pass: its check did, and judged them when the row of
        the open cause had expired (`judged_at`); or the hub read the list and no row of it fails, where no check judges
        it."""
        held, judged = self.held.get(ROWS), self.judged_at(name)
        since = held.since if held is not None and held.reason == ROW_EXPIRED else None
        if judged is not None and (since is None or since <= judged):
            return True
        if name not in self.facts.known or any(entry.list == name for entry in self.facts.entries):
            return False
        return name not in self.rule.checked.values()

    @property
    def open_lists(self) -> list[str]:
        """The lists this head leaves open."""
        named = {*self.rule.checked.values(), *(entry.list for entry in self.rows_held)} or set(LISTS)
        return [name for name in LISTS if name in named and not self.says(name)]

    @property
    def rows_held(self) -> tuple[Entry, ...]:
        return self.held[ROWS].entries if ROWS in self.held else ()

    @property
    def rest(self) -> tuple[Entry, ...]:
        """The rows of the open cause that may still fail here: of a list this head leaves open, and where the hub read
        it, those that do."""
        lists, known = self.open_lists, self.facts.known
        failing = {entry.key for entry in self.facts.entries}
        held = [entry for entry in self.rows_held if entry.list in lists]
        return tuple(entry for entry in held if entry.list not in known or entry.key in failing)

    def rows(self) -> Cause | None:
        """The failing rows as a cause: those of a list whose check failed, those that fail beside it (`fails`), and
        with them those of the open cause that may still fail."""
        if not self.judged:
            return None
        failed = {name: check for name, check in self.statuses.items() if check in self.own and _red(check)}
        found = [entry for entry in self.facts.entries if entry.list in failed or self.fails(entry)]
        if not failed and not found:
            return None
        named = {entry.key for entry in found}
        rest = [entry for entry in self.rest if entry.key not in named]
        if failed:
            return self.cause(ROWS, LIST_CHECK_FAILED, list(failed.values()), [*found, *rest])
        return self.expired(found, rest)

    def expired(self, found: Sequence[Entry], rest: Sequence[Entry]) -> Cause:
        """The rows `found` failing here and the `rest` of the open cause as a cause by themselves; a check that passed
        before that cause began says as little about the rest in the new one."""
        since = self.since(entry.expired_at for entry in found)
        if rest:
            since = max(since, self.held[ROWS].since)
        return Cause(ROWS, ROW_EXPIRED, since, (*found, *rest))

    def leftover(self, causes: Sequence[Cause]) -> list[Cause]:
        """The late rows and checks an open cause that ends here leaves, as a cause of their own where the head names no
        rows: it begins here, although the head itself does not name it."""
        held = self.held.get(ROWS)
        if held is None or not self.judged or any(cause.kind == ROWS for cause in causes) or not self.over(held):
            return []
        rest, checks = [entry._replace(late=False) for entry in self.rest], self.later(held)
        if not rest and not checks:
            return []
        found = self.expired((), rest)
        return [found._replace(reason=found.reason if rest else LIST_CHECK_FAILED, checks=checks)]

    # --- the causes ---

    def failures(self) -> list[Cause]:
        """The causes of the failures that follow from no stopped run, and of the rows."""
        red = [check for check in self.own if _red(check)]
        green = self.facts.was_green
        if red and self.facts.rule is None and self.facts.entries and not green:
            return [self.cause(UNCLEAR, "rows_unjudged", red, self.facts.entries)]
        rows = self.rows()
        causes = [] if rows is None else [rows]
        again = [] if green else self.again
        if again:
            causes.append(self.cause(UNCLEAR, PASSED_BEFORE, again))
        alone = [check for check in self.failing if check.name not in self.rule.carriers]
        found = [check for check in alone if check not in again] or ([] if again else self.failing)
        if found:
            kind, reason = (UNCLEAR, PASSED_BEFORE) if green else (CODE, "failed_check")
            causes.append(self.cause(kind, reason, found)._replace(before_lists=not alone and self.early))
        if self.own and not causes:
            causes.append(self.cause(UNCLEAR, "check_error", [check for check in self.own if not _red(check)] or red))
        return causes

    @property
    def red_list(self) -> bool:
        return any(check in self.own for check in self.statuses.values())

    @property
    def carried(self) -> list[Check]:
        """The failed checks that may only repeat what the check of a list says."""
        if not self.red_list:
            return []
        return [check for check in self.own if check.name in self.rule.carriers]

    @property
    def failing(self) -> list[Check]:
        """The failed checks that show a defect: no status of a list and none that may only repeat one."""
        lists, carried = self.statuses.values(), self.carried
        return [check for check in self.own if _red(check) and check not in lists and check not in carried]

    @property
    def again(self) -> list[Check]:
        """The checks that go on failing since they failed on an earlier commit that was green before."""
        held = self.held.get(UNCLEAR)
        left = self.left(held) if held is not None and held.reason == PASSED_BEFORE else ()
        return [check for check in self.failing if check.name in left]

    @property
    def hides(self) -> bool:
        """Something on the head keeps a check from its result: a stopped, open or erroneous run, or a red list that
        turned others red."""
        errors = any(not _red(check) and check not in self.statuses.values() for check in self.own)
        return bool(self.stopped or self.starts or self.carried or errors)

    @property
    def passed(self) -> set[str]:
        return {check.name for check in self.checks if check.passed}

    @property
    def listed(self) -> bool:
        """The status of every list the rule names stands on this head."""
        named = set(self.rule.checked.values())
        return bool(named) and named <= set(self.statuses)

    @property
    def early(self) -> bool:
        """The head has not got as far as the lists, where their statuses say so."""
        return self.rule.lists_after_checks and self.judged and not self.listed

    def causes(self) -> list[Cause]:
        found = self.failures()
        if self.broken:
            found.append(self.cause(INFRASTRUCTURE, "stopped_run", self.broken))
        elif self.starts:
            waiting = _names(check for check in self.checks if check.pending)
            found.append(Cause(INFRASTRUCTURE, UNFINISHED, self.since(self.starts), (), waiting))
        elif self.cancelled and not self.own:
            found.append(self.cause(UNCLEAR, CANCELLED, self.cancelled))
        return sorted(found, key=_place)

    def unsure(self, causes: Sequence[Cause]) -> frozenset[str]:
        """The kinds of cause the head leaves open beside the ones it names, and the rows also where it names some of a
        list the hub could not read."""
        kinds = {cause.kind for cause in causes}
        found: set[str] = set()
        if self.hides or UNCLEAR in kinds or (CODE in self.held and self.left(self.held[CODE])):
            found.add(CODE)
        if (self.judged and self.open_lists) or (self.facts.rule is None and self.facts.entries):
            found.add(ROWS)
        if INFRASTRUCTURE in kinds:
            found.add(UNCLEAR)
        if UNCLEAR in kinds:
            found.add(INFRASTRUCTURE)
        found -= kinds
        if any(entry.list not in self.facts.known for cause in causes for entry in cause.entries):
            found.add(ROWS)
        return frozenset(found)

    def left(self, held: Held) -> tuple[str, ...]:
        """The checks by which the defect `held` is still there or may be; none where it is over (module docstring)."""
        names = set(held.checks)
        failing = names & {check.name for check in self.failing}
        if names <= self.rule.carriers:
            # on the same head the statuses of the lists may only have come later than the checks
            proven = held.before_lists and self.listed and not held.here
            other = bool(failing) and held.kind == CODE and not held.before_lists and self.early
            if names & self.passed or proven or other:
                return ()
        return tuple(sorted(failing or (names - self.passed if self.hides or self.red_list else ())))

    def kept(self, causes: Sequence[Cause], unsure: frozenset[str]) -> tuple[Held, ...]:
        """The open causes of a kind the head does not name that go on because it does not say that they are over."""
        kinds = {cause.kind for cause in causes}
        found: list[Held] = []
        for held in self.facts.held:
            if held.kind in kinds:
                continue
            if held.defect:
                if left := self.left(held):
                    found.append(held._replace(checks=left))
            elif held.kind == ROWS and ROWS in unsure and not self.over(held):
                found.append(held._replace(entries=self.rest, checks=self.naming(held), late_checks=self.later(held)))
        return tuple(found)

    def still(self, held: Held) -> set[str]:
        """The lists by which this open cause of the rows goes on here: one with a row that came with the cause and may
        still fail, and one that names it by its check alone until that check passes. Where the hub does not know all
        rows that came with the cause, any failing row of their lists may be one of them."""
        lists = set(self.open_lists)
        found = {entry.list for entry in self.rest if not entry.late} | (self.rule.unread(held) & lists)
        if held.cut:
            found |= {entry.list for entry in held.entries} & {entry.list for entry in self.facts.entries} & lists
        return found

    def over(self, held: Held) -> bool:
        """Whether this open cause of the rows is over: the head proves that all it was named by passes."""
        return not self.still(held)

    def naming(self, held: Held) -> tuple[str, ...]:
        """The checks that named this open cause of the rows and whose list does not pass yet."""
        lists = self.still(held)
        return tuple(name for name in held.checks if self.rule.checked.get(name) in (None, *lists))

    def later(self, held: Held) -> tuple[str, ...]:
        """The checks that failed beside this open cause of the rows and did not come with it, while their list may
        still fail: by a late row, or by the check alone until it passes."""
        checked = self.rule.checked
        unread = {checked.get(name) for name in held.late_checks} - {entry.list for entry in held.entries}
        lists = (unread | {entry.list for entry in self.rest if entry.late}) & set(self.open_lists)
        return tuple(name for name in held.late_checks if name not in self.passed and checked.get(name) in lists)

    def follow(self, cause: Cause) -> tuple[Cause, bool]:
        """`cause` beside the open one of its kind, and whether that one goes on in it (module docstring)."""
        held = self.held.get(cause.kind)
        if held is None:
            return cause, False
        if cause.kind == ROWS:
            return self.follow_rows(held, cause)
        if held.defect:
            left = self.left(held)
            if not left:
                return cause, False
            # on the green commit itself no commit brought any of them
            beside = cause.checks if cause.reason == held.reason == PASSED_BEFORE else ()
            checks = tuple(sorted({*left, *beside}))[:CHECKS_MAX]
            early = held.before_lists and not self.listed
            return cause._replace(reason=held.reason, checks=checks, before_lists=early), True
        still = tuple(name for name in cause.checks if name in held.checks)
        if held.checks and cause.checks and not still:
            return cause, False
        return cause._replace(checks=still or cause.checks), True

    def follow_rows(self, held: Held, cause: Cause) -> tuple[Cause, bool]:
        """`follow` for the rows: the ones that came with the cause first, the others marked `late`. A cause that goes
        on keeps the checks that named it until their lists pass. The check of a list by which it does not go on is
        late as well (`late_checks`)."""
        came = {entry.key for entry in cause.entries}
        brought: set[tuple[str, str]] = set()
        if held.unbrought and held.entries and not held.more:
            known = {entry.key for entry in held.entries}
            brought = {entry.key for entry in cause.entries if entry.expired_at is None and entry.key not in known}
        on = not brought and not self.over(held)
        if on and not held.cut:
            first = {entry.key for entry in held.entries if not entry.late}
            unread = self.rule.unread(held) & set(self.open_lists)
            came = {entry.key for entry in cause.entries if entry.key in first or entry.list in unread}
        entries = [entry._replace(late=entry.key not in (brought or came)) for entry in cause.entries]
        own = {entry.list for entry in entries if not entry.late}
        lists = own | (self.still(held) if on else set(LISTS) - {entry.list for entry in entries})
        named = {*cause.checks, *self.later(held)}
        checks = {name for name in named if self.rule.checked.get(name) in lists}
        if on:
            checks.update(self.naming(held))
        found = cause._replace(
            reason=LIST_CHECK_FAILED if checks else ROW_EXPIRED,
            entries=tuple(sorted(entries, key=lambda entry: entry.late)),
            checks=tuple(sorted(checks)),
            late_checks=tuple(sorted(named - checks)),
        )
        return found, on

    def has(self, kind: str, names: frozenset[str], before_lists: bool) -> bool | None:
        """Whether this head has the defect of the kind `kind` that the red checks `names` showed on a later one; None
        where it says nothing about it. Of carriers alone one that passed rules it out, as in `left`, and they show it
        only where nothing else explains their failure."""
        failed: set[str] = {check.name for check in self.own if _red(check)} if kind == CODE else set()
        if not names <= self.rule.carriers:
            return False if names <= self.passed else bool(names & failed) or None
        if names & self.passed or (before_lists and self.listed):
            return False
        explained = bool(failed - self.rule.carriers) or not all(check.passed for check in self.statuses.values())
        return None if explained or before_lists != self.early else bool(names & failed) or None

    def has_rows(self, names: frozenset[str], alone: bool) -> bool | None:
        """Whether this head has the cause of the rows that a later one showed, by the checks `names` of their lists:
        all of them passed rules it out, and a failed one shows it where the cause is named by its checks `alone` -
        else another row of the list may have failed."""
        if names and names <= {check.name for check in self.statuses.values() if check.passed}:
            return False
        failed = {check.name for check in self.statuses.values() if check in self.own and _red(check)}
        return True if alone and names & failed else None


def _red(check: Check) -> bool:
    return check.conclusion == "failure"


def _place(cause: Cause) -> int:
    return KINDS.index(cause.kind)


def decide(facts: Facts, now: datetime) -> Verdict | Wait:
    """The verdict on a head at `now`, or why there is none (module docstring)."""
    head = _Judge(facts, now)
    checks = head.checks
    if not checks and not facts.running:
        return Wait()
    if head.starts and now < max(head.starts) + head.rule.stuck:
        return Wait()
    named = head.causes()
    cancelled = [cause for cause in named if cause.reason == CANCELLED and now - cause.since < GRACE]
    if cancelled:
        return Wait(cancelled[0].since + GRACE)
    followed = [head.follow(cause) for cause in named]
    causes = [cause for cause, _goes_on in followed]
    unsure = head.unsure(causes)
    kept = head.kept(causes, unsure)
    leftover = head.leftover(causes)
    causes = sorted([*causes, *leftover], key=_place)
    if causes:
        red = _names(check for check in checks if not check.passed)
        since = min([*(cause.since for cause in causes), *(held.since for held in kept)])
        on = frozenset(cause.kind for cause, goes_on in followed if goes_on)
        return Verdict(since, tuple(causes), red, kept, unsure, on, bool(leftover))
    passed_at = min(max((check.at for check in checks if check.at is not None), default=facts.seen_at), now)
    if not facts.ended and now - passed_at < SETTLE:
        return Wait(passed_at + SETTLE)
    return Verdict(min(held.since for held in kept) if kept else passed_at, kept=kept, unsure=unsure)


def judge(facts: Facts, now: datetime) -> Verdict | None:
    """The verdict on a head at `now`, None while there is none."""
    found = decide(facts, now)
    return None if isinstance(found, Wait) else found


def timeout(facts: Facts) -> datetime | None:
    """When the open runs of the head have all been open too long, which ends the wait for them (`decide`); None without
    an open run."""
    head = _Judge(facts, facts.seen_at)
    return max(head.starts) + head.rule.stuck if head.starts else None


def waited(facts: Facts, at: datetime) -> bool:
    """Whether the head waited for the time `at` alone (`Wait.until`)."""
    return decide(facts, at - timedelta(microseconds=1)) == Wait(at)


def has(facts: Facts, kind: str, names: frozenset[str], before_lists: bool) -> bool | None:
    """Whether an earlier head has a defect that a later one showed (`_Judge.has`)."""
    return _Judge(facts, facts.seen_at).has(kind, names, before_lists)


def has_rows(facts: Facts, names: frozenset[str], alone: bool) -> bool | None:
    """Whether an earlier head has the cause of the rows that a later one showed (`_Judge.has_rows`)."""
    return _Judge(facts, facts.seen_at).has_rows(names, alone)
