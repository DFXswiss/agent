"""The end of a measuring run (ADR-2852): the job `measuring.publish` writes the commit and the pull request of each
run whose results are entered (`writer`), with a text from a template (`text`). No model and no session takes part.

A run belongs to the open pull request of the branch, when there is one: that then holds the changed rows of every run
it was written for, the newest sound one per row (`changes`), so a night that did not finish a row does not take back
the result of the night before. Only the newest `RUNS` count: an older result no longer serves a release (72 hours). A
run that renews a few rows before they are too old (`agent_hub.measuring.renewal`) comes beside them.

The hub reads its rows and keeps the end each in a transaction of its own, and asks GitHub outside of every transaction
(ADR-1191 section 3). A pass that fails is repeated by the next one; `GIVE_UP` after its last VM a run fails with the
reason, so that it never holds a later start. A reason that no wait changes ends it at once (`_ends`).

A row somebody renews on develop while the pull request is open puts it into conflict in a repository whose list has no
entries (ADR-3245), and then a person could not merge it before the next night. So the same job writes the commit of
that run anew on the newest develop as soon as GitHub reports the conflict (`_refresh`), where develop's newer row
stays. It does so only while the hub's own commit is the head of the open pull request, never onto somebody else's, for
a run younger than `SERVES`, and one process asks GitHub about one run at most every `AGAIN` (`ASKED`). The conflict and
the head it comes from are what the central synchronization read, and the run keeps what tells the hub's own heads
(`store.refreshed`).

A refresh that broke off is finished by a later pass, also when the conflict is gone by then. The run keeps the text of
the new commit before the branch moves to it, and until GitHub took this text it is open. The later pass sends exactly
that commit and that text (`writer.Repository.finish`) and reads nothing at GitHub: the head and the pull request are
what the central synchronization read, and what changed on develop or in its lists since changes no word of the text.
Which rows the new commit does not hold counts only once GitHub moved the branch to it, whichever pass that was
(`store.on_branch`): until then the pull request holds the rows of the commit before. The same holds for the commit of a
new run, which belongs to the open pull request from that moment on, also when its text never arrives and the run fails.
The provider looks up in the hub's record by itself, before each of the two writes, that exactly this commit and this
pull request are open (`dfx_app.pending`).

Two passes may refresh the same pull request at once, as while one hub takes over from another. Each writes a commit of
its own, but the run keeps only the first (`store.refreshed`), and the other pass ends before it moves the branch. A
new commit goes the same way as one that broke off, so the provider refuses the text of a pass that was overtaken before
it asked the record. In the short moment between that look and the request an older text can still leave, and arrive
after the newest one. The hub does not keep the texts of pull requests and reads none at GitHub to find out (E-93). So
it sends every text, also that of a new run, once more: that send is due `AGAIN` after GitHub took the text
(`store.told`), and a later pass makes it as it finishes a refresh that broke off. By then no older request is under
way, and the newest text stays, whatever became of the overtaken pass.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.pending import NEWEST, OPEN, OWN, SERVES, SERVING
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.dfx_app.results import BASE
from agent_hub.measuring import night, rules, store, text, writer
from agent_hub.measuring.rows import Ignored, with_ignore
from agent_hub.pulls import lists
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.measuring")
GIVE_UP = timedelta(hours=6)
FINAL = frozenset({writer.NOTHING_CHANGED, "commit_unverified", "body_refused"})
"""The codes a further pass would only get again."""
NO_WRITER = frozenset({"not_configured", "environment_refused"})
"""The codes of a hub without DFX Agent's App: for good outside production, where no real credential exists (point 9),
but in production also those of a hub that has just started."""
RUNS = 5
SUPERSEDED = "refresh_superseded"
"""The code of a pass that lost against another one of the same refresh (`store.refreshed`)."""
AGAIN = timedelta(minutes=10)
"""The least time between two looks of one process at GitHub for the same conflict (`_refresh`), and from which a text
is due to be sent once more: far more than a request to GitHub can last (`dfx_app.provider.TIMEOUT_SECONDS`). A pass
that comes later does both later."""
ASKED: dict[UUID, datetime] = {}
"""When this process last looked at the conflict of a run."""
ROUNDED_MS = 1.0
"""Less than this a repository's script may round a duration it enters."""
_RUN = (
    "SELECT m.id, m.org_id, m.repo_id, r.full_name, m.head, m.night IS NOT NULL, m.created_at,"
    " (SELECT max(j.ended_at) FROM hub.measuring_job j WHERE j.run_id = m.id), m.commit_sha, m.number"
)
_FROM = " FROM hub.measuring_run m JOIN hub.core_repo r ON r.id = m.repo_id"
_RUNS = f"{_RUN}{_FROM} WHERE m.ended_at IS NULL AND m.state = %s ORDER BY m.created_at, m.id"
_IN_CONFLICT = (
    "(p.head_sha = m.commit_sha AND p.mergeable = 'conflict' AND p.mergeable_current"
    " AND p.mergeable_head_sha = p.head_sha)"
)
_CONFLICTS = (
    f"{_RUN}, CASE WHEN {OPEN} THEN m.open_text END, {_IN_CONFLICT} IS TRUE{_FROM}"
    " JOIN hub.core_pull p ON p.repo_id = m.repo_id AND p.number = m.number"
    f" WHERE m.state = 'done' AND {SERVING} AND {OWN} AND ({_IN_CONFLICT} OR {OPEN}) AND {NEWEST}"
    " ORDER BY m.created_at DESC, m.id DESC"
)
"""The newest run of each open pull request from the branch into develop whose head is the run's commit and in conflict,
or whose kept text is to be sent, because its refresh broke off or once more (`OPEN`, which asks for the time now in
both places); its head is then that commit or still the one before it. All of it
is what the central synchronization read, so a pull request somebody pointed at another branch is not refreshed. A text
of another commit than the run's is none: an earlier version of the hub keeps none."""
_OF_PULL = (
    "SELECT id FROM (SELECT id, created_at, count(*) FILTER (WHERE num_nonnulls(night, started_by) = 1)"
    " OVER (ORDER BY created_at DESC, id DESC) AS whole FROM hub.measuring_run"
    " WHERE org_id = %s AND repo_id = %s AND number = %s AND id <> %s) m WHERE whole <= %s"
    " ORDER BY created_at DESC, id DESC"
)
"""The earlier runs of a pull request. One of a few rows (`agent_hub.measuring.renewal`) counts for nothing here, so it
never pushes the rows of a whole one out."""
_PUSHED_OUT = (
    "SELECT DISTINCT r.list, r.entry FROM (SELECT id, ended_at, count(*) FILTER (WHERE num_nonnulls(night, started_by)"
    " = 1) OVER (ORDER BY created_at DESC, id DESC) AS whole FROM hub.measuring_run"
    " WHERE org_id = %s AND repo_id = %s AND number = %s AND id <> %s) m"
    " JOIN hub.measuring_row r ON r.run_id = m.id AND r.was IS NOT NULL AND r.at > %s"
    " WHERE m.whole > %s AND m.ended_at > %s"
)
"""The rows with a new line in the earlier runs of a pull request that `_OF_PULL` no longer takes, while that result is
new enough for `carried`; a run ends after each of its results."""
_HELD = "l.state, l.at, l.duration, l.result, l.ignored_until, l.ignored_unreadable, l.maximum"
_DEVELOP = (
    " LEFT JOIN hub.core_list_row l ON l.repo_id = %s AND l.branch = %s AND l.list = r.list AND l.entry = r.entry"
    " AND l.gone_at IS NULL"
)
"""The row of develop's list with its entries (ADR-3245), as the hub read it last (`_develop`)."""
_CHANGES = (
    "SELECT r.list, r.entry, r.was, r.becomes, r.verdict, r.milliseconds, r.run_id, m.created_at, c.blob_sha,"
    f" g.entry IS NOT NULL, {_HELD}"
    f" FROM hub.measuring_row r JOIN hub.measuring_run m ON m.id = r.run_id{_DEVELOP}"
    " LEFT JOIN hub.core_list_row g ON g.repo_id = m.repo_id AND g.branch = %s AND g.list = r.list"
    " AND g.entry = r.entry AND g.gone_at IS NOT NULL"
    " LEFT JOIN hub.core_list c ON c.repo_id = m.repo_id AND c.branch = %s AND c.list = r.list"
    " WHERE r.run_id = ANY(%s) AND r.was IS NOT NULL"
    " ORDER BY r.list, r.entry, m.created_at DESC, m.id DESC"
)
"""The changed lines of some runs with the rows of develop's lists, whether the row left its list there (the hub keeps
such a row with `gone_at`), and the mark of the files these are from. The reader writes all of it in one transaction
(`lists.write`), so what one statement sees of them belongs together."""
_CARRIED = (
    f"SELECT r.list, r.entry, r.was, r.becomes, r.verdict, r.milliseconds, m.created_at,"
    f" CASE WHEN p.state IS DISTINCT FROM 'merged' THEN m.number END, m.number, {_HELD}"
    " FROM hub.measuring_run m JOIN hub.measuring_row r ON r.run_id = m.id AND r.was IS NOT NULL AND r.at > %s"
    f" JOIN unnest(%s::text[], %s::text[]) AS d(list, entry) ON d.list = r.list AND d.entry = r.entry{_DEVELOP}"
    " LEFT JOIN hub.core_pull p ON p.repo_id = m.repo_id AND p.number = m.number"
    " WHERE m.org_id = %s AND m.repo_id = %s AND m.number IS NOT NULL"
    " AND CASE WHEN p.number IS NULL THEN m.ended_at > %s"
    " WHEN p.state = 'open' THEN p.base = 'develop' ELSE p.merged_at > %s END"
)
"""The lines of the runs that have a pull request (`store.on_branch`), whatever became of its text."""
_LEFT_OUT = (
    "SELECT DISTINCT ON (m.number) m.number, m.left_out FROM hub.measuring_run m"
    " WHERE m.org_id = %s AND m.repo_id = %s AND m.number = ANY(%s)"
    " ORDER BY m.number, m.created_at DESC, m.id DESC"
)
"""What the commit at the head of each of some pull requests does not hold, of all its runs: the last run wrote it. A
run has the number once GitHub has its commit there (`store.on_branch`)."""
_ROWS = (
    "SELECT r.list, r.entry, r.verdict, r.milliseconds, r.was, r.becomes, COALESCE(j.state = 'done', false),"
    " CASE WHEN r.report IS NULL THEN (SELECT m.reason FROM hub.measuring_job m WHERE m.id = r.job_id)"
    " ELSE j.reason END,"
    f" {_HELD} FROM hub.measuring_row r LEFT JOIN hub.measuring_job j ON j.id = r.enter_job_id{_DEVELOP}"
    " WHERE r.run_id = %s ORDER BY r.list, r.entry"
)
_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
"""Every statement of the transaction sees the same state of the database."""
Connection = store.Connection
LeftOut = store.LeftOut
Entry = tuple[str, str]
"""A row by its list and its name."""


@dataclass(frozen=True)
class Changes:
    """The changed lines of a pull request with a run (`changes`). `lines` are the sound ones by the path of their file,
    of each row the newest; `earlier` the rows of those an earlier run brought; `ignored` by its list the ignores
    `sound` judged the lines by, with the rows that left it: the writer holds the line it enters against the same ones
    (`rows.carry`). `rows` are all rows these runs have a new line for, also those without a sound one: another list of
    develop may make a line sound that was not when the commit was written."""

    lines: Mapping[str, Sequence[store.Change]]
    earlier: Collection[Entry]
    ignored: Mapping[str, Ignored]
    rows: Collection[Entry]


@dataclass(frozen=True)
class Run:
    """A run that waits for its pull request, or has it (`number`); `ended_at` is the end of its last VM, `commit` what
    an earlier pass wrote for it. `text` is the text of this commit while it is to be sent (`store.refreshed`,
    `store.told`), and `conflict` whether GitHub reports the commit in conflict."""

    id: UUID
    org_id: UUID
    repo_id: UUID
    full_name: str | None
    head: str
    night: bool
    created_at: datetime
    ended_at: datetime
    commit: str | None = None
    number: int | None = None
    text: str | None = None
    conflict: bool = False


def _limit(row: lists.Row) -> float:
    """The maximum in ms the row is judged by (`rules.limit`, whose default is `list_entries.DEFAULT_MAX_MS`)."""
    return rules.limit(row)


def _over(row: lists.Row | None) -> float | None:
    """The duration of the row when it is over its maximum, else None."""
    if row is None or row.duration is None:
        return None
    return row.duration if row.duration > _limit(row) else None


def _good(row: lists.Row | None) -> bool:
    """`rules.good`, the one judgement `rows.carry` uses as well."""
    return rules.good(row)


def _develop(entry: str, held: Sequence[Any]) -> lists.Row | None:
    """The row of develop's list from the columns `_HELD`, None when the hub has none."""
    state, at, duration, result, until, unreadable, limit = held
    if state is None:
        return None
    return lists.Row(entry, state, at, duration, None, result, until, unreadable, limit)


def _before(row: lists.Row, now: lists.Row | None) -> bool:
    """Whether develop's row is the one from before this run: an older one than the run entered (`now`)."""
    return row.at is not None and now is not None and now.at is not None and row.at < now.at


def _ignored(row: lists.Row) -> tuple[datetime | None, bool]:
    return row.ignored_until, row.ignored_unreadable


def _ignore(before: lists.Row, after: lists.Row, develop: lists.Row | None) -> bool:
    """Whether the line treats the ignore of its row as every repository's scripts do: a good result ends it, and so
    does any other one once the row has left the overrun it was given for (`_dropped`); else that one keeps it as it
    was. A measuring run neither sets nor extends one. As it was is what develop's list says with its entries, because
    one may set an ignore or take it back beside the line of the file (ADR-3245). Where develop has this run already,
    or a newer one, the line of the file may say it as well. A script that carries the ignore of an overrun the row has
    left is sound too: the hub takes it off the line (`_without_ended`)."""
    if rules.good(after):
        return _ignored(after) == (None, False)
    if _dropped(before, after, develop):
        return True
    if develop is None:
        return _ignored(after) == _ignored(before)
    if _ignored(after) == _ignored(develop):
        return True
    if develop.at is None or _before(develop, after):
        return _set_meanwhile(before, after, develop)
    return _ignored(after) == _ignored(before)


def _dropped(before: lists.Row, after: lists.Row, develop: lists.Row | None) -> bool:
    """Whether the line has no ignore because the one of its row holds nothing any more: the row had left the overrun it
    was given for (`rules.has_left`), or it is a time that is not after the row's own run, which ends an older ignore
    (`rows.carry`). The row is develop's while that is the one from before this run, else the line as it was."""
    newer = develop is not None and develop.at is not None and not _before(develop, after)
    row = before if develop is None or newer else develop
    came = row.at is not None and row.ignored_until is not None and row.ignored_until <= row.at
    return _ignored(after) == (None, False) and (came or rules.has_left(row))


def _set_meanwhile(before: lists.Row, after: lists.Row, develop: lists.Row) -> bool:
    """Whether the ignores differ because somebody set or extended the one of develop since the commit the run measured.
    The line then has an earlier end or none, and it stays sound: it keeps no row ignored any longer, and an ignore an
    entry set stays beside it. A line without one loses the ignore only where it stands in the file; the file may also
    hold an older one that an entry took back before somebody set the new one."""
    if after.ignored_unreadable or develop.ignored_until is None:
        return False
    if after.ignored_until is None:
        return _ignored(before) != _ignored(develop)
    return after.ignored_until <= develop.ignored_until


def _faster(verdict: str | None, milliseconds: float | None, value: float) -> bool:
    """Whether the VM was not slower than `value`, a duration over the maximum of its row: by the duration it reported,
    and only by its verdict when it reported none."""
    return verdict == "pass" if milliseconds is None else milliseconds <= value


def returned(
    change: store.Change,
    verdict: str | None,
    milliseconds: float | None,
    begun: datetime,
    develop: lists.Row | None = None,
) -> bool:
    """Whether the line gives a row nobody measured its value of production back (ADR-2852 point 18), which a script
    does before it enters a result the VM measured faster. Nobody measured a row whose line in the file holds no run, or
    whose row in develop's list with its entries (`develop`) holds none: the line of a row that left the list and came
    back may still have its run from before (ADR-3245 point 3). The hub reads no values of production here and knows the
    line by what no result of the run can be: a duration over its maximum from before the run began (`begun`), with a VM
    that was not slower. Such a line only makes a row worse than its VM found it, so it hides nothing."""
    if change.list != lists.TIMES:
        return False
    before, after = lists.row_of(change.list, change.was), lists.row_of(change.list, change.becomes)
    if before is None or after is None or after.at is None or (value := _over(after)) is None:
        return False
    if lists.NEVER not in (before.state, None if develop is None else develop.state):
        return False
    return after.at < begun and _faster(verdict, milliseconds, value)


def _fixed(name: str, line: str) -> tuple[str, ...] | None:
    """The columns of a line that only a person sets (`Form.fixed`), as they are written there: none for a line without
    them, None for one the hub cannot read."""
    found = lists.written(line)
    return None if found is None else found[len(lists.FORMS[name].header) :]


def _as_set(change: store.Change) -> bool:
    """Whether the line keeps the maximum of its row and its reason as a person wrote them: no measuring run changes,
    adds or drops one, or writes one in another way, because the scripts of some repositories read no maximum in quotes.
    A line from before these columns may get them empty, as a script writes them that knows them."""
    if not lists.FORMS[change.list].fixed:
        return True
    before, after = _fixed(change.list, change.was), _fixed(change.list, change.becomes)
    if before is None or after is None:
        return False
    return before == after or not (before or any(after))


def _reported(after: lists.Row | None, milliseconds: float | None) -> bool:
    """Whether the row holds the duration the VM reported."""
    if after is None or after.duration is None or milliseconds is None:
        return False
    return abs(after.duration - milliseconds) < ROUNDED_MS


def sound(
    change: store.Change,
    verdict: str | None,
    milliseconds: float | None,
    develop: lists.Row | None = None,
    begun: datetime | None = None,
) -> bool:
    """Whether a changed line is the assigned row, before and after, with the result the VM that measured it reported,
    the maximum it had (`_as_set`) and the ignore that follows from it and from `develop`, the row of develop's list:
    another VM enters the lines, and the pull request takes no line that says anything else but a value of production
    the row takes back (`returned`, for the run that began at `begun`). An endpoint without a reported duration is
    compared by its verdict. The writer holds the line it enters against the same ignore of develop once more
    (`rows.carry`), because `was` is what the VM says of the line there, and against the maximum there (`judged`). The
    header of a list is no row."""
    if lists.header(change.list, change.was) is not None:
        return False
    before, after = lists.row_of(change.list, change.was), lists.row_of(change.list, change.becomes)
    if before is None or after is None or after.state != lists.RUN or {before.entry, after.entry} != {change.entry}:
        return False
    if not _as_set(change):
        return False
    if change.list == lists.TESTS:
        same = after.result == verdict
    elif milliseconds is None:
        same = rules.good(after) == (verdict == "pass")
    else:
        same = _reported(after, milliseconds)
    back = begun is not None and returned(change, verdict, milliseconds, begun, develop)
    return (same or back) and _ignore(before, after, develop)


def judged(
    change: store.Change,
    verdict: str | None,
    milliseconds: float | None,
    begun: datetime,
    develop: lists.Row | None,
) -> store.Change:
    """The sound change with the duration the maximum of the line the list gets is held against (`store.Change.judged`,
    `rows.carry`): the one the VM reported, which a script may have rounded in the line. A value of production the row
    takes back (`returned`) is over every maximum it may enter below, also when the VM reported the same duration. An
    endpoint without a reported duration is within every one or over it, as its verdict says."""
    if change.list != lists.TIMES:
        return change
    if returned(change, verdict, milliseconds, begun, develop):
        return replace(change, judged=math.inf)
    if milliseconds is None:
        return replace(change, judged=0.0 if verdict == "pass" else math.inf)
    return replace(change, judged=milliseconds)


def _without_ended(change: store.Change, develop: lists.Row | None) -> store.Change:
    """The change without the ignore a repository's script carried onto a new overrun, when the row on develop has left
    the one it was given for (`rules.has_left`). The row there is that of the list with its entries, the line as it was
    where the hub holds none."""
    after = lists.row_of(change.list, change.becomes)
    if after is None or after.ignored_until is None or rules.good(after):
        return change
    if not rules.has_left(lists.row_of(change.list, change.was) if develop is None else develop):
        return change
    line = with_ignore(change.list, change.becomes, "")
    return change if line is None else replace(change, becomes=line)


def _prior(develop: lists.Row | None, was: lists.Row | None, now: lists.Row | None) -> lists.Row | None:
    """The row from before the run: develop's with its entries while it is older than what the run entered (`now`), else
    the line as it was. Either is judged by the maximum the entered line has: the hub may have read develop's row before
    somebody changed it."""
    prior = develop if develop is not None and _before(develop, now) else was
    return prior if prior is None or now is None else replace(prior, maximum=now.maximum)


def _ms(value: float | None) -> str:
    return "" if value is None else f"{value:.1f} ms"


def facts(
    run: Run,
    rows: Sequence[Sequence[Any]],
    earlier: int,
    refused: Mapping[Entry, str] | None = None,
    written: Mapping[Entry, str] | None = None,
    *,
    newer: Collection[Entry] = (),
) -> text.Facts:
    """What the text says of the rows of `_ROWS`. A row counts by what its VM found once the repository's script entered
    it; one the script left alone holds a slow value of production or of the volume scenes, one it gave its value of
    production back (`returned`) holds that one, and any other one it did not enter was not finished. Before the run a
    row was what develop's list said with its entries, which may be newer than its line in the file (ADR-3245); that
    line decides where the list holds this run already, or a newer one. The rows of `refused`, whose line the list did
    not take (`rows.Carried`), are not finished either, also one of an earlier run of the same pull request; it holds
    what the text says of each, or nothing. `written` are the lines the lists got: somebody may have changed a maximum
    on develop while the run went on, and a response time counts by the one beside it there, not by the one the VM
    saw. The line of a row of `newer`, which somebody renewed on develop, is not entered: the row counts for nothing
    here, and the text names it apart (`text.body`)."""
    out, lines = refused or {}, written or {}
    good: dict[str, int] = dict.fromkeys(lists.LISTS, 0)
    bad: dict[str, list[text.Row]] = {name: [] for name in lists.LISTS}
    worse, unfinished, kept = [], [], []
    for name, entry, verdict, milliseconds, was, becomes, entered, why, *held in rows:
        develop = _develop(entry, held)
        change = None if was is None else store.Change(name, entry, was, becomes)
        if change is not None and (
            (name, entry) in out or not sound(change, verdict, milliseconds, develop, run.created_at)
        ):
            unfinished.append(text.Row(entry, out.get((name, entry), "")))
            continue
        if change is not None and (name, entry) in newer:
            continue
        now = None if change is None else lists.row_of(name, lines.get((name, entry), becomes))
        if change is None or returned(change, verdict, milliseconds, run.created_at, develop):
            value = _over(develop if change is None else now) if name == lists.TIMES else None
            if entered and value is not None and _faster(verdict, milliseconds, value):
                kept.append(text.Row(entry, f"kept {_ms(value)}, test VM {_ms(milliseconds) or 'faster'}"))
            else:
                reasons = text.WHY if verdict is None else text.WHY_ENTER  # `why` is that of the job `_ROWS` names
                unfinished.append(text.Row(entry, out.get((name, entry)) or reasons.get(why, "")))
            continue
        # a duration by the maximum of its row, whatever the verdict beside it says; `sound` compared both otherwise
        if rules.good(now):
            good[name] += 1
            continue
        row = text.Row(entry, _ms(now.duration if now is not None else milliseconds) if name == lists.TIMES else "")
        bad[name].append(row)
        if rules.good(_prior(develop, lists.row_of(name, was), now)):
            worse.append(row)
    own = {(name, entry) for name, entry, *_ in rows}
    unfinished += [text.Row(one[1], out[one]) for one in sorted(set(out) - own)]
    return text.Facts(
        head=run.head,
        started_at=run.created_at,
        ended_at=run.ended_at,
        green=good[lists.TESTS],
        red=bad[lists.TESTS],
        fast=good[lists.TIMES],
        slow=bad[lists.TIMES],
        worse=worse,
        unfinished=unfinished,
        kept=kept,
        earlier=earlier,
    )


def changes(connection: Connection, run: Run, number: int | None) -> Changes:
    """The changed lines of the pull request `number` with this run (module docstring)."""
    of_pull = connection.execute(_OF_PULL, (run.org_id, run.repo_id, number, run.id, RUNS - 1)).fetchall()
    runs = [run.id, *(row[0] for row in of_pull)]
    rows = connection.execute(_CHANGES, (run.repo_id, BASE, BASE, BASE, runs)).fetchall()
    paths = {spec.list: spec.path for spec in lists.specs(run.full_name, (BASE,))}
    found: dict[str, list[store.Change]] = {}
    taken: set[Entry] = set()
    earlier: set[Entry] = set()
    marks: dict[str, str | None] = {}
    until: dict[str, dict[str, datetime]] = {}
    left: dict[str, set[str]] = {}
    # of each row the newest first
    for name, entry, was, becomes, verdict, milliseconds, run_id, begun, mark, gone, *held in rows:
        change = store.Change(name, entry, was, becomes)
        row = (change.list, change.entry)
        develop = _develop(entry, held)
        marks[name] = mark
        if gone:
            left.setdefault(name, set()).add(entry)
        # one of an overrun the row has left holds no later one, so the line that replaces it may end it (`rows.carry`)
        if develop is not None and develop.ignored_until is not None and not rules.has_left(develop):
            until.setdefault(name, {})[entry] = develop.ignored_until
        if row not in taken and sound(change, verdict, milliseconds, develop, begun):
            taken.add(row)
            line = judged(change, verdict, milliseconds, begun, develop)
            found.setdefault(paths[change.list], []).append(_without_ended(line, develop))
            if run_id != run.id:
                earlier.add(row)
    known = {name: Ignored(mark, until.get(name, {}), frozenset(left.get(name, ()))) for name, mark in marks.items()}
    return Changes(found, earlier, known, {(row[0], row[1]) for row in rows})


def _pushed_out(connection: Connection, run: Run, number: int | None, now: datetime) -> set[Entry]:
    """The rows only the commit before may hold, because their run is no longer one of the newest `RUNS` of the pull
    request `number` (`_PUSHED_OUT`)."""
    since = now - SERVES
    asked = (run.org_id, run.repo_id, number, run.id, since, RUNS - 1, since)
    return {(name, entry) for name, entry in connection.execute(_PUSHED_OUT, asked).fetchall()}


def carried(
    connection: Connection,
    org_id: UUID,
    repo_id: UUID,
    entries: Collection[Entry],
    *,
    since: datetime,
    merged: datetime,
) -> dict[Entry, int | None]:
    """Those of these rows whose result from after `since` stands in an open pull request of a measuring run, with its
    number, or only in one that was merged after `merged`, whose rows the hub may not have read yet, with None. A pull
    request the hub does not know yet counts as open while its run ended after `merged`. A line that stays out carries
    nothing: neither one that is not `sound`, nor one the commit at the head of its pull request does not hold
    (`_left_out`)."""
    names, rows = [name for name, _entry in entries], [entry for _name, entry in entries]
    asked = (since, names, rows, repo_id, BASE, org_id, repo_id, merged, merged)
    lines = connection.execute(_CARRIED, asked).fetchall()
    out = _left_out(connection, org_id, repo_id, {line[8] for line in lines})
    found: dict[Entry, int | None] = {}
    for name, entry, was, becomes, verdict, milliseconds, begun, number, pull, *held in lines:
        if (name, entry) in out.get(pull, ()):
            continue
        if sound(store.Change(name, entry, was, becomes), verdict, milliseconds, _develop(entry, held), begun):
            found[name, entry] = number or found.get((name, entry))
    return found


def _left_out(
    connection: Connection, org_id: UUID, repo_id: UUID, numbers: Collection[int | None]
) -> dict[int, set[Entry]]:
    """The rows the commit at the head of each of these pull requests does not hold although a run of it has a new line
    for them (`store.published`, `store.on_branch`). An earlier version of the hub kept none, and then none is
    known."""
    asked = [number for number in numbers if number is not None]
    if not asked:
        return {}
    found = connection.execute(_LEFT_OUT, (org_id, repo_id, asked)).fetchall()
    return {number: {(name, entry) for name, rows in (kept or {}).items() for entry in rows} for number, kept in found}


def _repository(run: Run) -> writer.Repository:
    if run.full_name is None:
        raise writer.NotWritten("repository_unknown")
    found: writer.Repository = writer.WRITER[0].repository(str(run.org_id), run.full_name)
    return found


def _title(run: Run) -> str:
    return text.title(run.head, run.night, run.created_at)


def _write(
    context: Any,
    run: Run,
    repository: writer.Repository,
    standing: writer.Standing,
    keep: Callable[[str, str, LeftOut], None],
    *,
    refreshes: int | None = None,
    moved: Callable[[str], None] | None = None,
) -> tuple[writer.Written, LeftOut]:
    """Write the commit and the pull request of the run onto what GitHub has (`standing`), and the rows the commit does
    not hold although a run of the pull request has a new line for them: those whose line is not `sound`, those no list
    took, those that are newer on develop, and those of the runs that no longer count (`_pushed_out`). `keep`, which
    takes these rows too, `refreshes` and `moved` are as in `writer.Proposal`. The lines and the counts of the text are
    read from one snapshot, so both judge a line by the same row of develop."""
    with transaction(context.pool) as connection:
        connection.execute(_SNAPSHOT)
        changed = changes(connection, run, standing.number)
        pushed_out = _pushed_out(connection, run, standing.number, context.clock())
        rows = connection.execute(_ROWS, (run.repo_id, BASE, run.id)).fetchall()
    if not changed.lines:
        raise writer.NotWritten(writer.NOTHING_CHANGED)

    left: dict[str, list[str]] = {}

    def words(outcome: writer.Outcome) -> tuple[str, str]:
        out = {(one.list, one.entry): "" for one in outcome.refused}
        out |= {(one.list, one.entry): text.UNREADABLE for one in outcome.unreadable}
        out |= {(one.list, one.entry): text.GONE for one in outcome.gone}
        out |= {(one.list, one.entry): text.MOVED for one in outcome.moved}
        written = {(one.list, one.entry): one.becomes for one in outcome.entered}
        for name, entry in sorted({*changed.rows, *pushed_out} - written.keys()):
            left.setdefault(name, []).append(entry)
        newer = {(changed.lines[path][0].list, entry) for path, some in outcome.newer.items() for entry in some}
        said = facts(run, rows, len(written.keys() & set(changed.earlier)), out, written, newer=newer)
        return _title(run), text.body(said, [entry for entries in outcome.newer.values() for entry in entries])

    def kept(commit: str, said: str) -> None:
        keep(commit, said, left)  # the writer asked for the text before (`writer.Text`)

    proposal = writer.Proposal(
        text.message(run.head), words, run.commit, kept, run.ended_at, refreshes, changed.ignored, moved
    )
    return repository.write(standing, changed.lines, proposal), left


def _on_branch(context: Any, run: Run, commit: str, number: int) -> None:
    """GitHub has this commit at the head of the branch of the open pull request `number`: when it is that of the run,
    the pull request holds its rows from now on (`store.on_branch`), and the same transaction stores the rows that need
    a person anew."""
    from agent_hub.measuring import renewal  # noqa: PLC0415 - the renewal asks this module what a pull request carries

    effects, now = Effects(), context.clock()
    with transaction(context.pool) as connection:
        if store.on_branch(connection, run.id, commit, number):
            renewal.keep(connection, run.org_id, now, effects=effects)
    effects.flush()


def _standing(context: Any, run: Run, repository: writer.Repository) -> writer.Standing:
    """What GitHub has before the write. The branch may have a commit of this run whose move an earlier pass did not
    hear of (`_on_branch`)."""
    standing = repository.standing()
    if standing.branch is not None and standing.number is not None:
        _on_branch(context, run, standing.branch, standing.number)
    return standing


def _publish(context: Any, run: Run) -> tuple[writer.Written, LeftOut]:
    repository = _repository(run)
    standing = _standing(context, run, repository)

    def keep(commit: str, _text: str, left: LeftOut) -> None:
        with transaction(context.pool) as connection:
            store.wrote(connection, run.id, commit, left)

    def moved(commit: str) -> None:
        if standing.number is not None:  # else `store.published` names the pull request the hub opens for the commit
            _on_branch(context, run, commit, standing.number)

    return _write(context, run, repository, standing, keep, moved=moved)


def _last_look(context: Any, run: Run) -> None:
    """The run ends without its text: look once more whether the branch has its commit (`_standing`)."""
    try:
        _standing(context, run, _repository(run))
    except (writer.NotWritten, DfxAppError) as error:
        LOG.warning("measuring.publish run=%s head_unknown=%s", run.id, error.code)
    except Exception:  # the run ends all the same
        LOG.exception("measuring.publish run=%s: the head of the branch is unknown", run.id)


def _told(context: Any, run: Run, commit: str) -> None:
    now = context.clock()
    with transaction(context.pool) as connection:
        store.told(connection, run.id, commit, now, now + AGAIN)


def _refresh(context: Any, run: Run) -> bool:
    """Send the kept text of the run's own open pull request, of a refresh that broke off or once more, and write the
    commit of the run anew on the newest develop when that commit is in conflict (module docstring). False when nothing
    is to do: the pull request is merged, closed or has another head by now."""
    number = run.number
    if number is None:  # `_CONFLICTS` finds none such
        return False

    def moved(commit: str) -> None:
        _on_branch(context, run, commit, number)

    repository = _repository(run)
    if run.text is not None and run.commit is not None:
        repository.finish(number, run.commit, _title(run), run.text, moved=moved)
        _told(context, run, run.commit)
        if not run.conflict:
            return True
    standing = repository.standing()
    head = standing.branch
    if head is None or head != run.commit or standing.number != number:
        return False

    def keep(commit: str, said: str, left: LeftOut) -> None:
        with transaction(context.pool) as connection:
            if not store.refreshed(connection, run.id, commit, said, follows=head, base=standing.base, left_out=left):
                raise writer.NotWritten(SUPERSEDED)  # before the branch moves, so the commit of the other pass stays

    # a commit in conflict is never the one to write, so the writer does not read it to compare (`Proposal.commit`)
    anew = replace(run, commit=None)
    written, _left = _write(context, anew, repository, standing, keep, refreshes=number, moved=moved)
    _told(context, run, written.commit)
    return True


def _refresh_conflicts(context: Any) -> None:
    """Refresh each open pull request GitHub reports in conflict, finish each refresh that broke off and send each text
    once more (`_refresh`). A failure holds nothing: this process looks again after `AGAIN` at the earliest, and the
    next night writes the pull request anyway."""
    now = context.clock()
    with transaction(context.pool) as connection:
        found = [Run(*row) for row in connection.execute(_CONFLICTS, (now, now - SERVES, now)).fetchall()]
    for old in [ident for ident, at in ASKED.items() if now - at >= AGAIN]:
        del ASKED[old]
    for run in found:
        if run.id in ASKED:
            continue
        ASKED[run.id] = now
        try:
            done = _refresh(context, run)
        except (writer.NotWritten, DfxAppError) as error:
            LOG.warning("measuring.publish run=%s pr=%s not_refreshed=%s", run.id, run.number, error.code)
        except Exception:  # one pull request's failure never holds the others
            LOG.exception("measuring.publish run=%s pr=%s: the refresh failed", run.id, run.number)
        else:
            LOG.info("measuring.publish run=%s pr=%s refreshed=%s", run.id, run.number, done)


def _reason(code: str) -> str:
    """The code as the reason of a run."""
    return ("github_" + re.sub(r"[^a-z0-9_]", "_", code.lower()))[:64]


def _ends(context: Any, run: Run, code: str, now: datetime) -> bool:
    """Whether the run ends with this code, or waits for the next pass."""
    alone = code in NO_WRITER and context.config.features.environment != night.ENVIRONMENT
    return code in FINAL or alone or now - run.ended_at >= GIVE_UP


def publish_waiting(context: Any) -> int:
    """One pass of the job `measuring.publish` (module docstring); the number of runs that ended. The transaction that
    ends one stores the rows that need a person anew (`renewal.keep`)."""
    from agent_hub.measuring import renewal  # noqa: PLC0415 - the renewal asks this module what a pull request carries

    with transaction(context.pool) as connection:
        found = [Run(*row) for row in connection.execute(_RUNS, (rules.PUBLISHING,)).fetchall()]
    count = 0
    effects = Effects()
    for run in found:
        try:
            written, left = _publish(context, run)
        except (writer.NotWritten, DfxAppError) as error:
            code = error.code
        except Exception:  # one run's failure never holds the others
            LOG.exception("measuring.publish run=%s failed", run.id)
            code = "failed"
        else:
            now = context.clock()
            with transaction(context.pool) as connection:
                count += store.published(
                    connection,
                    run.id,
                    written.commit,
                    written.number,
                    now,
                    text=written.text,
                    again=now + AGAIN,
                    left_out=left,
                )
                renewal.keep(connection, run.org_id, now, effects=effects)
            effects.flush()
            signals.emit(rules.MOVED, run_id=run.id)
            LOG.info("measuring.publish run=%s pr=%d commit=%s", run.id, written.number, written.commit)
            continue
        LOG.warning("measuring.publish run=%s not_written=%s", run.id, code)
        now = context.clock()
        if _ends(context, run, code, now):
            if code not in FINAL | NO_WRITER:  # with these GitHub answered each move, or was not asked
                _last_look(context, run)
            with transaction(context.pool) as connection:
                reason = code if code == writer.NOTHING_CHANGED else _reason(code)
                count += store.unpublished(connection, run.id, reason, now)
                renewal.keep(connection, run.org_id, now, effects=effects)
            effects.flush()
            signals.emit(rules.MOVED, run_id=run.id)
    _refresh_conflicts(context)
    return count
