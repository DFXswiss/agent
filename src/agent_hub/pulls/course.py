"""The course of the open pull requests over time on the page "Pull Requests" (ADR-1516 section 17).

Every point counts what the page's total counts now, at its own time: the same repositories, the same person and the
same age, feature and release pull requests alike. So the line has no step where the hub began to count a repository.

**The count.** The job `pulls.course` counts the pull requests that were open (`agent_hub.pulls.lives`) at the start of
each of the `SLOTS` slots of 30 minutes, for every filter of the page: everybody, and per reach
(`agent_hub.pulls.persons`) each responsible person, `none` and `hidden`, each for every age. A pull request counts at a
time from its opening up to, and not at, its end; it is older than an age when it was created longer before that time.
All of it is stored in one transaction with the repositories it counts, so a request adds up nothing (KONZEPT E-101).

**The person.** The hub does not know who was responsible at a past time. So a pull request counts at every time for the
person who is responsible for it today: the person of its responsible task. The page says so beside the chart.

**A changed set.** `hub.pull_course.repos` names the set of repositories the lines count. When the page counts another
set, the request finds that they differ and answers `building` without a point, until the job has counted the past for
the new set; for a repository the hub knows already that is the next pass. The same holds while the past of a repository
is not read yet, for a reader whose workgroups nobody counted before, and when the job itself stands still. The pull
requests the platform created in any other repository count at every time as they do in the total (`lives.CREATED`,
ADR-4675), so such a repository changes no set.

**The last point** is the page's stored total of the same filter, read in the same state of the database, so the line
always ends at the number the page shows and follows an event as fast as that number.

**When it counts.** A pass counts when the slot, the repositories, their reads, the reaches or the owner of a counted
pull request (`owners`) changed. An event begins one at once (KONZEPT E-105): each change of what the page counts and of
who reads what (`frames.counted`), and each read of a repository's past (`lives`), which this job asks for in turn as
soon as it lacks one. The pass every `PASS_SECONDS` and the count every `COUNT_SECONDS` are the safety net. A new or an
ended pull request changes no slot that began before, so it needs no count: the last point has it. Two hubs of a
deployment never count one organization at once (`lock`): the second leaves it to its next pass."""

from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from itertools import accumulate
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.jobs import wake
from agent_hub.pulls import age, frames, lives, overview, persons, shown
from agent_hub.pulls.history import DAYS, SLOT, SLOT_SECONDS, slot_of

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.pulls")

PASS_SECONDS = 5.0
COUNT_SECONDS = 60
A_DAY = 86_400 // SLOT_SECONDS
SLOTS = max(DAYS) * A_DAY
"""The points of a stored line: those of the longest window."""
LATE = 2 * SLOT
"""A course that ends longer than this before the page's total was not counted on: the job stands still."""
PAGE, WRITE = 100, 25
"""The lines one statement compares and writes, so that none of them is long (ADR-1191)."""
READY, BUILDING, NONE = "ready", "building", "none"
"""The states of an answer: its points are the course, the hub is still working it out, or the page counts no
repository."""

LOCK: LiteralString = (
    "SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('pull_course:' || %s::uuid, 0))"
)


def lock(connection: Connection, org_id: UUID) -> None:
    """Hold the course of the organization until the transaction ends; `shown.Contended` where another hub holds it."""
    row = connection.execute(LOCK, (org_id,)).fetchone()
    if row is None or not row[0]:
        raise shown.Contended(str(org_id))


# ----------------------------------------------------------------------------------------------------------- the count

Cell = tuple[UUID | None, UUID | None, str]
"""The workgroup and the person of a responsible task (None without a task) and an age."""
Line = tuple[UUID, str, str]
"""A line: its reach, whose it is and its age."""
WHOLE_REACH = persons.reach_of(())
"""The reach of everybody's line, which names nobody."""


def _at(time: datetime, begins: datetime) -> int:
    """The first slot that starts at `time` or after it, at least 0."""
    return max(-((begins - time) // SLOT), 0)


def steps(pulls: Iterable[lives.Open], begins: datetime) -> dict[Cell, Counter[int]]:
    """Per workgroup, person and age by how much the count changes at each slot."""
    found: defaultdict[Cell, Counter[int]] = defaultdict(Counter)
    for pull in pulls:
        times = pull.times
        wg, person = pull.owner or (None, None)
        ends = [_at(end, begins) for end in times.closed] + [SLOTS]
        for older in shown.AGES:
            hours = age.hours(None if older == shown.ALL else older)
            # older than an age: created strictly longer before the slot
            reached = 0 if hours is None else (times.created_at + timedelta(hours=hours) - begins) // SLOT + 1
            for opened, end in zip(times.opened, ends, strict=False):
                start = max(_at(opened, begins), reached)
                if start < end:
                    found[wg, person, older][start] += 1
                    found[wg, person, older][end] -= 1
    return found


def lines(cells: Mapping[Cell, Counter[int]], reaches: Iterable[Collection[UUID]]) -> dict[Line, list[int]]:
    """Every line over `steps`: everybody's, and for each reach that of every bar (`persons.figures`)."""
    found: defaultdict[Line, Counter[int]] = defaultdict(Counter)
    for (_wg, _person, older), changes in cells.items():
        found[WHOLE_REACH, persons.EVERYBODY, older].update(changes)
    for wgs in reaches:
        reach = persons.reach_of(wgs)
        for (wg, person, older), changes in cells.items():
            who = persons.NOBODY if wg is None else str(person) if wg in wgs else persons.HIDDEN
            found[reach, who, older].update(changes)
    return {line: list(accumulate(changes[slot] for slot in range(SLOTS))) for line, changes in found.items()}


# ------------------------------------------------------------------------------------------------------- the stored one


class Head(NamedTuple):
    """The stored course of an organization (`hub.pull_course`)."""

    repos: UUID
    wgs: list[UUID]
    reaches: list[UUID]
    ends_at: datetime
    ready: bool
    built_at: datetime


HEAD: LiteralString = (
    "SELECT c.repos, c.wgs, c.reaches, c.ends_at, c.ready, c.built_at FROM hub.pull_course c WHERE c.org_id = %s"
)
KEEP: LiteralString = (
    "INSERT INTO hub.pull_course (org_id, repos, wgs, reaches, ends_at, ready, built_at)"
    " VALUES (%s, %s, %s, %s, %s, true, %s) ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos,"
    " wgs = EXCLUDED.wgs, reaches = EXCLUDED.reaches, ends_at = EXCLUDED.ends_at, ready = true,"
    " built_at = EXCLUDED.built_at"
)
UNREADY: LiteralString = "UPDATE hub.pull_course SET ready = false WHERE org_id = %s AND ready RETURNING org_id"
STORED: LiteralString = (
    "SELECT l.reach, l.who, l.age, md5(l.points::text) FROM hub.pull_course_line l WHERE l.org_id = %(org)s"
    " AND (l.reach, l.who, l.age) > (%(reach)s, %(who)s, %(age)s) ORDER BY l.reach, l.who, l.age LIMIT %(page)s"
)
LINES: LiteralString = (
    "INSERT INTO hub.pull_course_line (org_id, reach, who, age, points, stored_at)"
    " SELECT %(org)s, v.reach, v.who, v.age, v.points, %(now)s FROM jsonb_to_recordset(%(rows)s)"
    " AS v(reach uuid, who text, age text, points integer[]) ORDER BY v.reach, v.who, v.age"
    " ON CONFLICT ON CONSTRAINT pull_course_line_once"
    " DO UPDATE SET points = EXCLUDED.points, stored_at = EXCLUDED.stored_at"
)
POINTS: LiteralString = (
    "SELECT l.points[%(first)s:] FROM hub.pull_course_line l WHERE l.org_id = %(org)s AND l.reach = %(reach)s"
    " AND l.who = %(who)s AND l.age = %(age)s"
)


def head(connection: Connection, org_id: UUID) -> Head | None:
    row = connection.execute(HEAD, (org_id,)).fetchone()
    return None if row is None else Head(*row)


def _digest(points: Sequence[int]) -> str:
    """The value `STORED` answers for these points."""
    text = "{" + ",".join(map(str, points)) + "}"
    return hashlib.md5(text.encode(), usedforsecurity=False).hexdigest()


def _reaches(connection: Connection, org_id: UUID, wgs: Sequence[UUID]) -> set[frozenset[UUID]]:
    """The sets of `wgs` the members read; the empty one is always among them (`persons.keep`)."""
    rows = connection.execute(persons.READERS, {"org": org_id, "wgs": list(wgs)}).fetchall()
    return {frozenset(), *(frozenset(row[0]) for row in rows)}


def _keep_lines(connection: Connection, org_id: UUID, wanted: Mapping[Line, Sequence[int]], now: datetime) -> int:
    """Write each line that changed; one that is no longer wanted, or is 0 throughout, becomes empty. How many did."""
    kept = _stored(connection, org_id)
    empty = _digest([])
    full = {line: points for line, points in wanted.items() if any(points)}
    changed = [line for line, points in full.items() if kept.get(line) != _digest(points)]
    changed += [line for line, digest in kept.items() if line not in full and digest != empty]
    for start in range(0, len(changed), WRITE):
        rows = [
            {"reach": str(reach), "who": who, "age": older, "points": list(full.get((reach, who, older), []))}
            for reach, who, older in changed[start : start + WRITE]
        ]
        connection.execute(LINES, {"org": org_id, "rows": Jsonb(rows), "now": now})
    return len(changed)


def _stored(connection: Connection, org_id: UUID) -> dict[Line, str]:
    """The digest of every stored line."""
    kept: dict[Line, str] = {}
    after, more = (UUID(int=0), "", ""), True
    while more:
        asked = {"org": org_id, "reach": after[0], "who": after[1], "age": after[2], "page": PAGE}
        found = connection.execute(STORED, asked).fetchall()
        kept |= {(reach, who, older): digest for reach, who, older, digest in found}
        more = len(found) == PAGE
        after = found[-1][:3] if more else after
    return kept


Owners = Mapping[UUID, lives.Owner]
"""The workgroup and the person of each counted pull request, by its ID."""


def _owners_of(source: shown.Source) -> LiteralString:
    return "SELECT s.pull_id, s.wg_id, s.person_id FROM " + source.shown + " s WHERE s.org_id = %s AND s.counted"


def owners(connection: Connection, org_id: UUID) -> Owners:
    """The owners as the page's bars count them now."""
    rows = [row for one in shown.SOURCES for row in connection.execute(_owners_of(one), (org_id,)).fetchall()]
    return {pull: None if wg is None else (wg, person) for pull, wg, person in rows}


def moved(before: Owners | None, now: Owners) -> bool:
    """Whether a pull request both name has another owner now; also when nobody noted them before."""
    return before is None or any(pull in before and before[pull] != owner for pull, owner in now.items())


class Built(NamedTuple):
    """What a pass did for one organization."""

    shows: bool
    """A page shows something else now."""
    lacks: bool = False
    """The past of a repository is not known yet."""


def build(connection: Connection, org_id: UUID, now: datetime, *, other: bool = False) -> Built:
    """Count the course of the organization where a pass has to (module docstring; `other`: an owner changed, `moved`),
    in the caller's transaction of REPEATABLE READ."""
    lock(connection, org_id)
    page = shown.counted(connection, org_id)
    if not page.known:
        return Built(False)
    repos = lives.whole(page)
    read = lives.note(connection, org_id, repos.keys(), now)
    if len(read) < len(repos):
        return Built(connection.execute(UNREADY, (org_id,)).fetchone() is not None, lacks=True)
    before, counts, ends = head(connection, org_id), persons.reach_of(repos), slot_of(now)
    if before is not None and before.ready and before.repos == counts and before.ends_at == ends and not other:
        reaches = {persons.reach_of(wgs) for wgs in _reaches(connection, org_id, before.wgs)}
        young = now - before.built_at < timedelta(seconds=COUNT_SECONDS)
        if young and reaches == set(before.reaches) and all(at <= before.built_at for at in read.values()):
            return Built(False)
    begins = ends - (SLOTS - 1) * SLOT
    cells = steps(lives.follow(connection, org_id, repos, read, begins, now=now), begins)
    wgs = sorted({wg for wg, _person, _older in cells if wg is not None})
    sets = _reaches(connection, org_id, wgs)
    changed = _keep_lines(connection, org_id, lines(cells, sets), now)
    known = sorted(persons.reach_of(one) for one in sets)
    connection.execute(KEEP, (org_id, counts, wgs, known, ends, now))
    says = (counts, wgs, known, ends, True)
    return Built(changed > 0 or before is None or says != (*before[:4], before.ready))


_OWNERS: dict[UUID, Owners] = {}
"""The owners the last pass of this process saw, by organization; only the job's one running pass uses it. A new process
knows none and counts once."""


def run_job(context: Any) -> int:
    """One pass of the job `pulls.course` over every organization with a page; how many show something else now. One
    that fails is logged and holds back no other."""
    with transaction(context.pool) as connection:
        orgs = [row[0] for row in connection.execute(shown.COUNTED_ORGS).fetchall()]
    changed: list[UUID] = []
    lacks = False
    for org_id in orgs:
        try:
            with transaction(context.pool) as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                connection.execute(overview.NO_JIT)
                present = owners(connection, org_id)
                found = build(connection, org_id, context.clock(), other=moved(_OWNERS.get(org_id), present))
        except (shown.Contended, psycopg.errors.SerializationFailure):
            continue  # the other hub counts it
        except Exception:
            LOG.exception("pulls.course: the pass of organization %s failed", org_id)
            continue
        _OWNERS[org_id] = present
        lacks = lacks or found.lacks
        if found.shows:
            changed.append(org_id)
    if lacks:
        wake(lives.JOB)
    frames.send(changed)
    return len(changed)


# ----------------------------------------------------------------------------------------------------------- the read


def _line(connection: Connection, org_id: UUID, user: UUID, stored: Head, who: str | None) -> tuple[UUID, str] | None:
    """The reach and the `who` of the caller's line; None while the hub has not counted that reach."""
    if who is None:
        return WHOLE_REACH, persons.EVERYBODY
    reach = persons.reach_of(set(overview.readable(connection, org_id, user)) & set(stored.wgs))
    return (reach, who) if reach in stored.reaches else None


def course(
    connection: Connection, org_id: UUID, user: UUID, *, who: str | None, days: int, older: str | None
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/pulls/open-history` with `form=3` (module docstring): `who` is a person's ID or
    one of `persons.GROUPS`, None for everybody. One point per slot of the window and the page's total as the last one;
    no point while the state is not `READY`."""
    aged = older or shown.ALL
    counted, stored = shown.counted(connection, org_id), head(connection, org_id)
    found: dict[str, Any] = {
        "slot_seconds": SLOT_SECONDS,
        "days": days,
        "counts": {"wg": None, "person": who, "age": older},
        "state": BUILDING if counted.known else NONE,
        "counted_at": overview.time_of(counted.counted_at),
        "points": [],
    }
    if not counted.known or stored is None or not stored.ready or counted.counted_at is None:
        return found
    repos = persons.reach_of(lives.whole(counted))
    line = _line(connection, org_id, user, stored, who)
    if stored.repos != repos or line is None or stored.ends_at < slot_of(counted.counted_at) - LATE:
        return found
    scope = shown.WHOLE if who is None else overview.whose(connection, org_id, user, who)
    figures = persons.read(connection, org_id, scope, aged)
    if figures is None:
        return found
    size = days * A_DAY
    asked = {"org": org_id, "reach": line[0], "who": line[1], "age": aged, "first": SLOTS - size + 1}
    row = connection.execute(POINTS, asked).fetchone()
    values = [0] * size if row is None or not row[0] else row[0]
    last = max(counted.counted_at, stored.ends_at)
    times = [stored.ends_at - (size - 1 - index) * SLOT for index in range(size)]
    points = [{"at": format_time(at), "open": value} for at, value in zip(times, values, strict=True) if at < last]
    points.append({"at": format_time(last), "open": figures.get((shown.ALL, shown.OPEN, ""), 0)})
    return {**found, "state": READY, "points": points}
