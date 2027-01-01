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
ADR-4675), so such a repository changes no set. Where the read of a past that is not known yet failed, the answer says
since when (`failed_since`), and the page shows it; beside a line it says so of any repository the line counts.

**The last point** is the page's stored total of the same filter at the time it was counted (`counted_at`), read in the
same state of the database, so the line always ends at the number the page shows and follows an event as fast as that
number. The job counts a slot only once the page's total is of that slot or later, so no point is newer than the total.

**When it counts.** A pass counts when the slot, the repositories, one of their reads (`Head.reads`), the reaches, or a
counted pull request or its owner (`owners`) changed, and when something changed about a task (`ask`): its pull requests
may all have ended, and no figure of the page names those. An event begins each of these passes at once (KONZEPT E-105):
each change of what the page counts and of who reads what (`frames.counted`), the signal `task.links`
(`agent_hub.pulls.signals`), and each read of a repository's past (`lives`), which this job asks for in turn as soon as
it lacks one or a reopening needs GitHub's exact time. The pass every `PASS_SECONDS` and the count every `COUNT_SECONDS`
are the safety net. Each event names its organization (`frames.tell`); a line that changed without one, whatever the
pass noticed of it, is logged as a lost event once `TELL_SECONDS` went by without that event: a pass can see a commit
before its event arrives. While two hubs of a deployment run, an event of the other one is not heard here. They never
count one organization at once (`lives.lock`): the second tries again after `AGAIN_SECONDS`."""

from __future__ import annotations

import hashlib
import logging
import threading
import time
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
AGAIN_SECONDS = 0.2
"""The wait before the next pass where another hub, or the reader of GitHub, held what this one needed."""
TELL_SECONDS = 10.0
"""How long the event of a change may take after a pass found it (`_judge`): a pass of the job that stores what the page
counts, `coordinator.next_steps`, and a wait behind another one."""
A_DAY = 86_400 // SLOT_SECONDS
SLOTS = max(DAYS) * A_DAY
"""The points of a stored line: those of the longest window."""
LATE = 2 * SLOT
"""A course that ends longer than this before the page's total was not counted on: the job stands still."""
PAGE, WRITE, REMOVE = 100, 25, 500
"""The lines one statement compares, writes and removes, so that none of them is long (ADR-1191)."""
READY, BUILDING, NONE = "ready", "building", "none"
"""The states of an answer: its points are the course, the hub is still working it out, or the page counts no
repository."""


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
    reads: UUID
    """The reads of the repositories' pasts the lines were counted from (`_reads`)."""


HEAD: LiteralString = (
    "SELECT c.repos, c.wgs, c.reaches, c.ends_at, c.ready, c.built_at, c.reads FROM hub.pull_course c"
    " WHERE c.org_id = %s"
)
KEEP: LiteralString = (
    "INSERT INTO hub.pull_course (org_id, repos, wgs, reaches, ends_at, ready, built_at, reads)"
    " VALUES (%s, %s, %s, %s, %s, true, %s, %s) ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos,"
    " wgs = EXCLUDED.wgs, reaches = EXCLUDED.reaches, ends_at = EXCLUDED.ends_at, ready = true,"
    " built_at = EXCLUDED.built_at, reads = EXCLUDED.reads"
)
UNREADY: LiteralString = "UPDATE hub.pull_course SET ready = false WHERE org_id = %s AND ready RETURNING org_id"
STORED: LiteralString = (
    "SELECT l.reach, l.who, l.age, l.id, md5(l.points::text) FROM hub.pull_course_line l WHERE l.org_id = %(org)s"
    " AND (l.reach, l.who, l.age) > (%(reach)s, %(who)s, %(age)s) ORDER BY l.reach, l.who, l.age LIMIT %(page)s"
)
DROP: LiteralString = "DELETE FROM hub.pull_course_line WHERE id = ANY(%s)"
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
    """Write each line that changed, and remove each that is no longer wanted or is 0 throughout, so the table holds the
    present lines alone, however often an access changes. How many changed or went."""
    kept = _stored(connection, org_id)
    full = {line: points for line, points in wanted.items() if any(points)}
    changed = [line for line, points in full.items() if line not in kept or kept[line][1] != _digest(points)]
    gone = [ident for line, (ident, _digest_kept) in kept.items() if line not in full]
    for start in range(0, len(changed), WRITE):
        rows = [
            {"reach": str(reach), "who": who, "age": older, "points": list(full[reach, who, older])}
            for reach, who, older in changed[start : start + WRITE]
        ]
        connection.execute(LINES, {"org": org_id, "rows": Jsonb(rows), "now": now})
    for start in range(0, len(gone), REMOVE):
        connection.execute(DROP, (gone[start : start + REMOVE],))
    return len(changed) + len(gone)


def _stored(connection: Connection, org_id: UUID) -> dict[Line, tuple[int, str]]:
    """The ID and the digest of every stored line."""
    kept: dict[Line, tuple[int, str]] = {}
    after, more = (UUID(int=0), "", ""), True
    while more:
        asked = {"org": org_id, "reach": after[0], "who": after[1], "age": after[2], "page": PAGE}
        found = connection.execute(STORED, asked).fetchall()
        kept |= {(reach, who, older): (ident, digest) for reach, who, older, ident, digest in found}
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


def _reads(read: Mapping[UUID, datetime]) -> UUID:
    """A value made of the newest read of each repository (`lives.note`): another one after every finished read,
    whenever a count ran between the question to GitHub and its last page."""
    text = ",".join(sorted(f"{repo}:{at.timestamp()}" for repo, at in read.items()))
    return UUID(bytes=hashlib.sha256(text.encode()).digest()[:16])


class Built(NamedTuple):
    """What a pass did for one organization."""

    shows: bool
    """A page shows something else now."""
    asks: bool = False
    """GitHub is to be asked for the past of a repository now: it is not known yet, or a reopening needs it."""
    news: bool = False
    """A line changed for another reason than the time alone, which an event has to tell of (`_judge`)."""


def build(connection: Connection, org_id: UUID, now: datetime, *, other: bool = False) -> Built:
    """Count the course of the organization where a pass has to (module docstring; `other`: a counted pull request, an
    owner or a task changed), in the caller's transaction of REPEATABLE READ that holds `lives.lock`."""
    page = shown.counted(connection, org_id)
    if not page.known:
        return Built(False)
    repos = lives.whole(page)
    read = lives.note(connection, org_id, repos.keys(), now)
    if len(read) < len(repos):
        return Built(connection.execute(UNREADY, (org_id,)).fetchone() is not None, asks=True)
    before, counts, reads = head(connection, org_id), persons.reach_of(repos), _reads(read)
    ends = slot_of(min(now, page.counted_at or now))  # never newer than the total (module docstring, "The last point")
    same = before is not None and before.ready and not other
    if before is not None and same and (before.repos, before.ends_at, before.reads) == (counts, ends, reads):
        same = {persons.reach_of(wgs) for wgs in _reaches(connection, org_id, before.wgs)} == set(before.reaches)
        if same and now - before.built_at < timedelta(seconds=COUNT_SECONDS):
            return Built(False)
    else:
        same = False
    begins = ends - (SLOTS - 1) * SLOT
    past = lives.follow(connection, org_id, page, read, begins, now=now)
    cells = steps(past.pulls, begins)
    wgs = sorted({wg for wg, _person, _older in cells if wg is not None})
    sets = _reaches(connection, org_id, wgs)
    changed = _keep_lines(connection, org_id, lines(cells, sets), now) > 0
    known = sorted(persons.reach_of(one) for one in sets)
    connection.execute(KEEP, (org_id, counts, wgs, known, ends, now, reads))
    says = (counts, wgs, known, ends, True)
    shows = changed or before is None or says != (*before[:4], before.ready)
    timed = before is not None and (before.repos, before.reads, before.reaches) == (counts, reads, known)
    news = before is not None and before.ready and (other or not timed or before.ends_at == ends)
    return Built(shows, asks=past.asks, news=news and changed)


_OWNERS: dict[UUID, Owners] = {}
"""The owners the last pass of this process saw, by organization; only the job's one running pass uses it. A new process
knows none and counts once."""
_OWED: set[UUID] = set()
"""The organizations of the asked tasks (`ask`) that no pass counted yet; only the job's one running pass uses it."""
_HEARD: dict[UUID, float] = {}
"""The organizations an event told of that no pass counted since, each with the first time; only the one running pass
uses it, as `_UNTOLD`."""
_UNTOLD: dict[UUID, float] = {}
"""The organizations of which a pass found a change no event had told of, each with the time of that pass."""
_LOCK = threading.Lock()
_ASKED: dict[UUID, float] = {}
"""The tasks asked for since the last pass began, each with the first time."""
ORGS_OF: LiteralString = "SELECT t.org_id, t.id FROM hub.task t WHERE t.id = ANY(%s)"


def ask(task_id: UUID) -> None:
    """Something changed about the task, for example its person: count the course of its organization now. On any
    thread, after the commit of the change; one lost with a restart is no loss, since a new process counts once."""
    with _LOCK:
        _ASKED.setdefault(task_id, time.monotonic())
    wake(frames.COURSE)


def _hear(org_id: UUID, at: float) -> None:
    _HEARD[org_id] = min(at, _HEARD.get(org_id, at))


def _judge(org_id: UUID, *, news: bool) -> None:
    """After a count of the organization: log the change of an earlier pass whose event did not come within
    `TELL_SECONDS` as lost, and keep one of this pass (`news`) that no event told of yet."""
    now = time.monotonic()
    heard, since = _HEARD.pop(org_id, None), _UNTOLD.pop(org_id, None)
    if since is not None and (now if heard is None else heard) > since + TELL_SECONDS:
        LOG.warning("event lost: the course of organization %s changed without an event", org_id)
    elif since is not None and heard is None:
        _UNTOLD[org_id] = since
    if news and heard is None:
        _UNTOLD.setdefault(org_id, now)


def _orgs(context: Any) -> list[UUID]:
    """Every organization with a page; those of the asked tasks are owed a count from here on."""
    for org_id, at in frames.take().items():
        _hear(org_id, at)
    with _LOCK:
        asked = dict(_ASKED)
        _ASKED.clear()
    try:
        with transaction(context.pool) as connection:
            orgs = [row[0] for row in connection.execute(shown.COUNTED_ORGS).fetchall()]
            if asked:
                for org_id, task_id in connection.execute(ORGS_OF, (sorted(asked),)).fetchall():
                    _OWED.add(org_id)
                    _hear(org_id, asked[task_id])
    except Exception:
        with _LOCK:
            _ASKED.update(asked | _ASKED)
        raise
    _OWED.intersection_update(orgs)
    return orgs


def run_job(context: Any) -> int:
    """One pass of the job `pulls.course` over every organization with a page; how many show something else now. One
    that fails is logged and holds back no other."""
    changed: list[UUID] = []
    asks = held = False
    for org_id in _orgs(context):
        try:
            with transaction(context.pool) as connection:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                lives.lock(connection, org_id)
                connection.execute(overview.NO_JIT)
                present = owners(connection, org_id)
                other = org_id in _OWED or _OWNERS.get(org_id) != present
                found = build(connection, org_id, context.clock(), other=other)
        except (*lives.HELD_BY_OTHER, psycopg.errors.SerializationFailure):
            held = True  # another hub counts it, or the reader of GitHub stored a past meanwhile
            continue
        except Exception:
            LOG.exception("pulls.course: the pass of organization %s failed", org_id)
            continue
        # a new process heard of nothing that happened before it
        _judge(org_id, news=found.news and org_id in _OWNERS)
        _OWNERS[org_id] = present
        _OWED.discard(org_id)
        asks = asks or found.asks
        if found.shows:
            changed.append(org_id)
    if asks:
        wake(lives.JOB)
    if held:
        wake(frames.COURSE, after=AGAIN_SECONDS)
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
    no point while the state is not `READY`. `failed_since` says since when the read of GitHub fails and `held_since`
    since when its budget holds it: while it is `BUILDING` for a past the course waits for, beside a line for any
    repository it counts, whose newest answer is older then."""
    counted = shown.counted(connection, org_id)
    points = _points(connection, org_id, user, counted, who=who, days=days, aged=older or shown.ALL)
    state = NONE if not counted.known else BUILDING if points is None else READY
    repos = lives.whole(counted)
    waits = lives.Waits() if state == NONE else lives.waits(connection, repos, known=state == READY)
    return {
        "slot_seconds": SLOT_SECONDS,
        "days": days,
        "counts": {"wg": None, "person": who, "age": older},
        "state": state,
        "counted_at": overview.time_of(counted.counted_at),
        "failed_since": overview.time_of(waits.failed_since),
        "held_since": overview.time_of(waits.held_since),
        "points": points or [],
    }


def _points(
    connection: Connection, org_id: UUID, user: UUID, counted: shown.Counted, *, who: str | None, days: int, aged: str
) -> list[dict[str, Any]] | None:
    """The points of the answer; None while the hub has no course of what the page counts now."""
    stored = head(connection, org_id)
    if not counted.known or stored is None or not stored.ready or counted.counted_at is None:
        return None
    repos = persons.reach_of(lives.whole(counted))
    line = _line(connection, org_id, user, stored, who)
    last = counted.counted_at
    if stored.repos != repos or line is None or not slot_of(last) - LATE <= stored.ends_at <= last:
        return None  # newer than the total only where a hub of a release before counted it
    scope = shown.WHOLE if who is None else overview.whose(connection, org_id, user, who)
    figures = persons.read(connection, org_id, scope, aged)
    if figures is None:
        return None
    size = days * A_DAY
    asked = {"org": org_id, "reach": line[0], "who": line[1], "age": aged, "first": SLOTS - size + 1}
    row = connection.execute(POINTS, asked).fetchone()
    values = [0] * size if row is None or not row[0] else row[0]
    times = [stored.ends_at - (size - 1 - index) * SLOT for index in range(size)]
    points = [{"at": format_time(at), "open": value} for at, value in zip(times, values, strict=True) if at < last]
    points.append({"at": format_time(last), "open": figures.get((shown.ALL, shown.OPEN, ""), 0)})
    return points
