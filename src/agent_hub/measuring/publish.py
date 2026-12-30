"""The end of a measuring run (ADR-2852): the job `measuring.publish` writes the commit and the pull request of each
run whose results are entered (`writer`), with a text from a template (`text`). No model and no session takes part.

A run belongs to the open pull request of the branch, when there is one: that then holds the changed rows of every run
it was written for, the newest sound one per row (`changes`), so a night that did not finish a row does not take back
the result of the night before. Only the newest `RUNS` count: an older result no longer serves a release (72 hours).

The hub reads its rows and keeps the end each in a transaction of its own, and asks GitHub outside of every transaction
(ADR-1191 section 3). A pass that fails is repeated by the next one; `GIVE_UP` after its last VM a run fails with the
reason, so that it never holds a later start. A reason that no wait changes ends it at once (`_ends`).
"""

from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.dfx_app.results import BASE
from agent_hub.http import maximum
from agent_hub.measuring import night, rules, store, text, writer
from agent_hub.pulls import lists

LOG = logging.getLogger("agent_hub.measuring")
GIVE_UP = timedelta(hours=6)
FINAL = frozenset({writer.NOTHING_CHANGED, "commit_unverified", "body_refused"})
"""The codes a further pass would only get again."""
NO_WRITER = frozenset({"not_configured", "environment_refused"})
"""The codes of a hub without DFX Agent's App: for good outside production, where no real credential exists (point 9),
but in production also those of a hub that has just started."""
RUNS = 5
ROUNDED_MS = 1.0
"""Less than this a repository's script may round a duration it enters."""
_RUNS = (
    "SELECT m.id, m.org_id, m.repo_id, r.full_name, m.head, m.night IS NOT NULL, m.created_at,"
    " (SELECT max(j.ended_at) FROM hub.measuring_job j WHERE j.run_id = m.id), m.commit_sha"
    " FROM hub.measuring_run m JOIN hub.core_repo r ON r.id = m.repo_id"
    " WHERE m.ended_at IS NULL AND m.state = %s ORDER BY m.created_at, m.id"
)
_OF_PULL = (
    "SELECT id FROM hub.measuring_run WHERE org_id = %s AND repo_id = %s AND number = %s"
    " ORDER BY created_at DESC, id DESC LIMIT %s"
)
_HELD = "l.state, l.at, l.duration, l.result, l.ignored_until, l.ignored_unreadable"
_DEVELOP = (
    " LEFT JOIN hub.core_list_row l ON l.repo_id = %s AND l.branch = %s AND l.list = r.list AND l.entry = r.entry"
    " AND l.gone_at IS NULL"
)
"""The row of develop's list with its entries (ADR-3245), as the hub read it last (`_develop`)."""
_CHANGES = (
    f"SELECT r.list, r.entry, r.was, r.becomes, r.verdict, r.milliseconds, r.run_id, {_HELD}"
    f" FROM hub.measuring_row r JOIN hub.measuring_run m ON m.id = r.run_id{_DEVELOP}"
    " WHERE r.run_id = ANY(%s) AND r.was IS NOT NULL"
    " ORDER BY r.list, r.entry, m.created_at DESC, m.id DESC"
)
_ROWS = (
    "SELECT r.list, r.entry, r.verdict, r.milliseconds, r.was, r.becomes, COALESCE(j.state = 'done', false),"
    " CASE WHEN r.report IS NULL THEN (SELECT m.reason FROM hub.measuring_job m WHERE m.id = r.job_id)"
    " ELSE j.reason END,"
    f" {_HELD} FROM hub.measuring_row r LEFT JOIN hub.measuring_job j ON j.id = r.enter_job_id{_DEVELOP}"
    " WHERE r.run_id = %s ORDER BY r.list, r.entry"
)
Connection = store.Connection


@dataclass(frozen=True)
class Run:
    """A run that waits for its pull request; `ended_at` is the end of its last VM, `commit` what an earlier pass wrote
    for it."""

    id: UUID
    org_id: UUID
    repo_id: UUID
    full_name: str | None
    head: str
    night: bool
    created_at: datetime
    ended_at: datetime
    commit: str | None = None


def parsed(name: str, line: str) -> lists.Row | None:
    """The one row of a line of a list, None when the hub cannot read it."""
    header = io.StringIO()
    csv.writer(header).writerow(lists.HEADERS[name])
    try:
        found = lists.parse(name, header.getvalue() + line)
    except lists.ListUnreadable:
        return None
    return found[0] if len(found) == 1 else None


def _limit(row: lists.Row) -> float:
    """The maximum in ms the row is judged by: its own, or for a row that names none the one the hub's build has for its
    endpoint, which is the default for every other one (the hub keeps no maximum of develop's rows)."""
    return maximum.of_ms(row.entry) if row.maximum is None else row.maximum


def _good(row: lists.Row | None) -> bool:
    if row is None or row.state != lists.RUN:
        return False
    return row.result == "pass" if row.duration is None or row.result else row.duration <= _limit(row)


def _develop(entry: str, held: Sequence[Any]) -> lists.Row | None:
    """The row of develop's list from the columns `_HELD`, None when the hub has none."""
    state, at, duration, result, until, unreadable = held
    if state is None:
        return None
    return lists.Row(entry, state, at, duration, None, result, until, unreadable)


def _before(row: lists.Row, now: lists.Row | None) -> bool:
    """Whether develop's row is the one from before this run: an older one than the run entered (`now`)."""
    return row.at is not None and now is not None and now.at is not None and row.at < now.at


def _ignored(row: lists.Row) -> tuple[datetime | None, bool]:
    return row.ignored_until, row.ignored_unreadable


def _ignore(before: lists.Row, after: lists.Row, develop: lists.Row | None) -> bool:
    """Whether the line treats the ignore of its row as every repository's scripts do: a good result ends it, any other
    one keeps it as it was. A measuring run neither sets nor extends one. As it was is what develop's list says with
    its entries, because one may set an ignore or take it back beside the line of the file (ADR-3245). Where develop
    has this run already, or a newer one, the line of the file may say it as well."""
    if _good(after):
        return _ignored(after) == (None, False)
    if develop is None:
        return _ignored(after) == _ignored(before)
    if _ignored(after) == _ignored(develop):
        return True
    if develop.at is None or _before(develop, after):
        return _set_meanwhile(before, after, develop)
    return _ignored(after) == _ignored(before)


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


def sound(
    change: store.Change, verdict: str | None, milliseconds: float | None, develop: lists.Row | None = None
) -> bool:
    """Whether a changed line is the assigned row, before and after, with the result the VM that measured it reported
    and the ignore that follows from it and from `develop`, the row of develop's list: another VM enters the lines, and
    the pull request takes no line that says anything else. An endpoint without a reported duration is compared by its
    verdict."""
    before, after = parsed(change.list, change.was), parsed(change.list, change.becomes)
    if before is None or after is None or after.state != lists.RUN or {before.entry, after.entry} != {change.entry}:
        return False
    if change.list == lists.TESTS:
        same = after.result == verdict
    elif milliseconds is None:
        same = _good(after) == (verdict == "pass")
    else:
        same = after.duration is not None and abs(after.duration - milliseconds) < ROUNDED_MS
    return same and _ignore(before, after, develop)


def _ms(value: float | None) -> str:
    return "" if value is None else f"{value:.1f} ms"


def facts(run: Run, rows: Sequence[Sequence[Any]], earlier: int) -> text.Facts:
    """What the text says of the rows of `_ROWS`. A row counts by what its VM found once the repository's script entered
    it; one the script left alone holds a slow value of production, or was not finished. Before the run a row was what
    develop's list said with its entries, which may be newer than its line in the file (ADR-3245); that line decides
    where the list holds this run already, or a newer one."""
    good: dict[str, int] = dict.fromkeys(lists.LISTS, 0)
    bad: dict[str, list[text.Row]] = {name: [] for name in lists.LISTS}
    worse, unfinished, kept = [], [], []
    for name, entry, verdict, milliseconds, was, becomes, entered, why, *held in rows:
        develop = _develop(entry, held)
        if was is not None and not sound(store.Change(name, entry, was, becomes), verdict, milliseconds, develop):
            unfinished.append(text.Row(entry))
            continue
        if was is None:
            value = develop.duration if develop is not None and name == lists.TIMES else None
            slow = develop is not None and value is not None and value > _limit(develop)
            faster = value is not None and milliseconds is not None and milliseconds <= value
            if entered and slow and (verdict == "pass" or faster):
                kept.append(text.Row(entry, f"production {_ms(value)}, test VM {_ms(milliseconds) or 'faster'}"))
            else:
                reasons = text.WHY if verdict is None else text.WHY_ENTER  # `why` is that of the job `_ROWS` names
                unfinished.append(text.Row(entry, reasons.get(why, "")))
            continue
        if verdict == "pass":
            good[name] += 1
            continue
        now = parsed(name, becomes)
        row = text.Row(entry, _ms(now.duration if now is not None else milliseconds) if name == lists.TIMES else "")
        bad[name].append(row)
        if _good(develop if develop is not None and _before(develop, now) else parsed(name, was)):
            worse.append(row)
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


def changes(connection: Connection, run: Run, number: int | None) -> tuple[dict[str, list[store.Change]], int]:
    """The changed lines of the pull request `number` with this run (module docstring) by the path of their file, and
    how many of them an earlier run brought."""
    of_pull = connection.execute(_OF_PULL, (run.org_id, run.repo_id, number, RUNS - 1)).fetchall()
    rows = connection.execute(_CHANGES, (run.repo_id, BASE, [run.id, *(row[0] for row in of_pull)])).fetchall()
    paths = {spec.list: spec.path for spec in lists.specs(run.full_name, (BASE,))}
    found: dict[str, list[store.Change]] = {}
    taken: set[tuple[str, str]] = set()
    earlier = 0
    for name, entry, was, becomes, verdict, milliseconds, run_id, *held in rows:  # of each row the newest first
        change = store.Change(name, entry, was, becomes)
        row = (change.list, change.entry)
        if row not in taken and sound(change, verdict, milliseconds, _develop(entry, held)):
            taken.add(row)
            found.setdefault(paths[change.list], []).append(change)
            earlier += run_id != run.id
    return found, earlier


def _publish(context: Any, run: Run) -> writer.Written:
    if run.full_name is None:
        raise writer.NotWritten("repository_unknown")
    repository = writer.WRITER[0].repository(str(run.org_id), run.full_name)
    standing = repository.standing()
    with transaction(context.pool) as connection:
        changed, earlier = changes(connection, run, standing.number)
        said = facts(run, connection.execute(_ROWS, (run.repo_id, BASE, run.id)).fetchall(), earlier)
    if not changed:
        raise writer.NotWritten(writer.NOTHING_CHANGED)

    def words(newer: Mapping[str, tuple[str, ...]]) -> tuple[str, str]:
        rows = [entry for entries in newer.values() for entry in entries]
        return text.title(run.head, run.night, run.created_at), text.body(said, rows)

    def keep(commit: str) -> None:
        with transaction(context.pool) as connection:
            store.wrote(connection, run.id, commit)

    proposal = writer.Proposal(text.message(run.head), words, run.commit, keep)
    written: writer.Written = repository.write(standing, changed, proposal)
    return written


def _reason(code: str) -> str:
    """The code as the reason of a run."""
    return ("github_" + re.sub(r"[^a-z0-9_]", "_", code.lower()))[:64]


def _ends(context: Any, run: Run, code: str, now: datetime) -> bool:
    """Whether the run ends with this code, or waits for the next pass."""
    alone = code in NO_WRITER and context.config.features.environment != night.ENVIRONMENT
    return code in FINAL or alone or now - run.ended_at >= GIVE_UP


def publish_waiting(context: Any) -> int:
    """One pass of the job `measuring.publish` (module docstring); the number of runs that ended."""
    with transaction(context.pool) as connection:
        found = [Run(*row) for row in connection.execute(_RUNS, (rules.PUBLISHING,)).fetchall()]
    count = 0
    for run in found:
        try:
            written = _publish(context, run)
        except (writer.NotWritten, DfxAppError) as error:
            code = error.code
        except Exception:  # one run's failure never holds the others
            LOG.exception("measuring.publish run=%s failed", run.id)
            code = "failed"
        else:
            with transaction(context.pool) as connection:
                count += store.published(connection, run.id, written.commit, written.number, context.clock())
            LOG.info("measuring.publish run=%s pr=%d commit=%s", run.id, written.number, written.commit)
            continue
        LOG.warning("measuring.publish run=%s not_written=%s", run.id, code)
        now = context.clock()
        if _ends(context, run, code, now):
            with transaction(context.pool) as connection:
                reason = code if code == writer.NOTHING_CHANGED else _reason(code)
                count += store.unpublished(connection, run.id, reason, now)
    return count
