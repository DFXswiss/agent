"""The stored totals of a release across the organizations of a person (KONZEPT E-101, migration
`20270101203000_release_total`).

`hub.release_total` holds per person and release pull request what `GET /v1/me/release-reviews` names beside its rows:
the organizations of the person that keep the release (`reviews`) and the workgroups of the person's live grants in
them (`places`). A release that no organization of the person keeps has no row.

The triggers of the tables these numbers come from write a mark into `hub.release_total_due` with every change that
moves one - a membership, a release pull request, a repository, a workgroup, its access, a grant -, in the change's own
transaction. The job `release.totals` (`drain`) runs `step` until no mark is left: it reads the marks, counts the
releases of the persons they name again and removes the marks it read, in one transaction whose statements each see what
is committed when they start (as `agent_hub.workgroups.totals`). So the count of a person holds every change whose mark
goes, and a change committed meanwhile keeps its own mark for the next step. `LOCK` lets one process count at a time.

**No timer brings a total** (CONTRIBUTING E-105):

- The trigger that writes the mark wakes the job in every hub process with the commit of the change
  (`agent_hub.stream.bus`, `hub_job_wake`). A wake during a pass is the next pass.
- The end of a grant changes no row: each pass asks for the next one at the moment the next counted grant ends.
- With the commit of each step every person it counted who keeps or kept a release gets the live frame `pulls`
  (`frames.tell_persons`), also when the number is the one before: a page that read between the change and the count got
  no number, and it reads again now. The frame goes to the person, because a page hears one organization alone, and in
  the transaction of the count, so none is lost when the process stops right after it.
- A pass that fails or finds another process counting looks again after `AGAIN_SECONDS`. `NET_SECONDS` is only the
  safety net: marks that a pass finds with no wake are logged as a defect of the event path (`LOST`).

`REVIEWS` and `PLACES` read a total inside the statement that reads its rows, so both are of one snapshot. They answer
NULL while a mark of the person or of one of their organizations stands, and that of the grants also from the moment the
first counted grant ended (`until`), until the job counted: a page then shows no number, never a wrong one."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.jobs import next_pass, wakes
from agent_hub.pulls import frames
from agent_hub.stream.bus import TOTALS_JOB

LOG = logging.getLogger("agent_hub.release")
JOB = TOTALS_JOB
Connection = psycopg.Connection[Any]
NET_SECONDS = 60.0
"""The interval of the job: the safety net alone (module docstring)."""
SPACING_SECONDS = 0.25
"""The least time between the beginnings of two passes: the wakes of a burst of commits are one pass, and the count
still reaches the pages within a second."""
AGAIN_SECONDS = 1.0
"""When a pass looks again after one that failed or found another process counting."""
LOST = "release.totals: the timed pass found %d mark(s), no event woke the job (a defect of the event path)"
LOCK = 742182205
"""The advisory lock of the counting process (transaction-scoped, tried and never waited for)."""
MARKS_MAX = 1000
"""The marks one step reads and removes, and the persons with an ended grant it takes along."""
PERSONS_MAX = 20
"""The persons one statement counts, so that every statement stays within its maximum (ADR-1191)."""
MEMBER: LiteralString = " AND m.removed_seq IS NULL AND m.role IN ('admin', 'member')"
"""A member of an organization (`rights.ORG_MEMBER`)."""
IS_RELEASE: LiteralString = (
    " AND r.unlisted_at IS NULL AND r.coordinated AND p.release AND p.head = 'staging' AND p.base = 'main'"
    " AND f.facts ->> 'fork' IS DISTINCT FROM 'true'"
)
"""A release pull request `staging` -> `main` of a listed, coordinated core repository, no fork's."""
_COUNT: LiteralString = (
    "WITH kept AS MATERIALIZED (SELECT m.principal_id AS person_id, r.org_id, r.full_name AS repo, p.number"
    " FROM hub.org_member m JOIN hub.core_repo r ON r.org_id = m.org_id"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.org_id = r.org_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE m.principal_id = ANY(%(ids)s::uuid[])" + MEMBER + IS_RELEASE + "),"
    # a workgroup counts until the last of its grants ends
    " granted AS MATERIALIZED (SELECT g.person_id, w.org_id, g.repo, w.id,"
    " CASE WHEN bool_and(g.until IS NOT NULL) THEN max(g.until) END AS until"
    " FROM hub.merge_grant g JOIN hub.wg w ON w.id = g.wg_id AND w.archived_seq IS NULL"
    " JOIN hub.wg_access a ON a.wg_id = w.id AND a.user_id = g.person_id AND a.access = 'write'"
    " AND a.revoked_seq IS NULL WHERE g.person_id = ANY(%(ids)s::uuid[]) AND g.base = 'main' AND g.revoked_at IS NULL"
    " AND (g.until IS NULL OR g.until > %(now)s) GROUP BY g.person_id, w.org_id, g.repo, w.id),"
    " places AS (SELECT person_id, org_id, repo, count(*) AS wgs, min(until) AS until FROM granted"
    " GROUP BY person_id, org_id, repo),"
    " counted AS MATERIALIZED (SELECT k.person_id, k.repo, k.number, count(*) AS reviews,"
    " coalesce(sum(p.wgs), 0) AS places, min(p.until) AS until"
    " FROM kept k LEFT JOIN places p ON p.person_id = k.person_id AND p.org_id = k.org_id AND p.repo = k.repo"
    " GROUP BY k.person_id, k.repo, k.number),"
    " gone AS (DELETE FROM hub.release_total t WHERE t.person_id = ANY(%(ids)s::uuid[]) AND NOT EXISTS"
    " (SELECT 1 FROM counted c WHERE c.person_id = t.person_id AND c.repo = t.repo AND c.number = t.number))"
    " INSERT INTO hub.release_total AS t (person_id, repo, number, reviews, places, until)"
    " SELECT person_id, repo, number, reviews, places, until FROM counted ON CONFLICT (person_id, repo, number)"
    " DO UPDATE SET reviews = EXCLUDED.reviews, places = EXCLUDED.places, until = EXCLUDED.until"
    " WHERE (t.reviews, t.places, t.until) IS DISTINCT FROM (EXCLUDED.reviews, EXCLUDED.places, EXCLUDED.until)"
)
"""Counts the releases of the persons `ids` and stores what changed."""
_MARKS: LiteralString = "SELECT id, person_id, org_id FROM hub.release_total_due ORDER BY id LIMIT %s"
_MEMBERS: LiteralString = (
    "SELECT DISTINCT m.principal_id FROM hub.org_member m WHERE m.role IN ('admin', 'member')"
    " AND (%(all)s OR m.org_id = ANY(%(orgs)s::uuid[]))"
)
"""The persons of the marked organizations, also those who left: a mark of their own may have gone before."""
_ENDED: LiteralString = "SELECT DISTINCT person_id FROM hub.release_total WHERE until <= %s LIMIT %s"
_NEXT_END: LiteralString = "SELECT min(until) FROM hub.release_total WHERE until IS NOT NULL"
_KEEPS: LiteralString = "SELECT DISTINCT person_id FROM hub.release_total WHERE person_id = ANY(%s::uuid[])"
_TOLD: LiteralString = (
    "SELECT DISTINCT ON (m.principal_id) m.principal_id, m.org_id FROM hub.org_member m"
    " WHERE m.principal_id = ANY(%(ids)s::uuid[])" + MEMBER + " AND (m.principal_id = ANY(%(kept)s::uuid[])"
    " OR EXISTS (SELECT 1 FROM hub.release_total t WHERE t.person_id = m.principal_id))"
    " ORDER BY m.principal_id, m.org_id"
)
"""The persons `ids` who keep a release after the count or did before it (`kept`), each with the oldest of their
organizations."""
_DUE: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.release_total_due d WHERE d.person_id = %(person)s"
    " OR d.org_id IN (SELECT m.org_id FROM hub.org_member m WHERE m.principal_id = %(person)s)"
    " OR (d.person_id IS NULL AND d.org_id IS NULL))"
)
_STORED: LiteralString = (
    " FROM hub.release_total t WHERE t.person_id = %(person)s AND t.repo = lower(%(repo)s) AND t.number = %(number)s"
)
REVIEWS: LiteralString = "(CASE WHEN " + _DUE + " THEN NULL ELSE coalesce((SELECT t.reviews" + _STORED + "), 0) END)"
"""The organizations of `person` that keep the release `repo`#`number` (module docstring)."""
PLACES: LiteralString = (
    "(CASE WHEN "
    + _DUE
    + " OR EXISTS (SELECT 1"
    + _STORED
    + " AND t.until <= %(now)s) THEN NULL ELSE coalesce((SELECT t.places"
    + _STORED
    + "), 0) END)"
)
"""The workgroups of the live grants of `person` for the release in these organizations (module docstring)."""


@dataclass
class _Passes:
    """How the passes of the job in this process began, so a lost event is a defect somebody sees (as
    `agent_hub.ops.watch`). What a timed pass found is judged when the next one begins: a wake since then was on its
    way, and nothing was lost. Nothing is judged of the first pass of a process and of one after a pass that did not
    come through."""

    seen: int = -1
    """The wakes of the job when the newest pass began; -1 before the first."""
    owed: bool = False
    """That pass did not come through, so what it left is the next one's."""
    late: int = 0
    """The marks that pass found although nothing woke it."""

    def begin(self) -> bool:
        """A pass begins; whether its interval or the end of a grant began it, and no event."""
        found = wakes(JOB)
        told = found != self.seen
        if self.late and not told:
            LOG.warning(LOST, self.late)
        timed = not told and not self.owed
        self.seen, self.owed, self.late = found, True, 0
        return timed

    def ended(self, late: int) -> None:
        """The pass came through."""
        self.owed, self.late = False, late


_PASSES = _Passes()


def step(connection: Connection, now: datetime) -> int | None:
    """One step of the job in the caller's transaction, whose commit tells the persons it counted: the number of marks
    it settled; None while another process counts."""
    locked = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (LOCK,)).fetchone()
    # a function call always answers one row
    assert locked is not None
    if not locked[0]:
        return None
    marks = connection.execute(_MARKS, (MARKS_MAX,)).fetchall()
    persons: set[UUID] = {row[0] for row in connection.execute(_ENDED, (now, MARKS_MAX))}
    persons |= {person for _id, person, _org in marks if person is not None}
    orgs = sorted({org for _id, _person, org in marks if org is not None})
    everybody = any(person is None and org is None for _id, person, org in marks)
    if orgs or everybody:
        persons |= {row[0] for row in connection.execute(_MEMBERS, {"all": everybody, "orgs": orgs})}
    if persons:
        # compiling a statement over many rows would take longer than running it (ADR-1191)
        connection.execute("SET LOCAL jit = off")
    ids = sorted(persons)
    told: dict[UUID, UUID] = {}
    for start in range(0, len(ids), PERSONS_MAX):
        part = ids[start : start + PERSONS_MAX]
        kept = [row[0] for row in connection.execute(_KEEPS, (part,))]
        # never prepared: one plan kept for all values would not know how many persons are asked for
        connection.execute(_COUNT, {"ids": part, "now": now}, prepare=False)
        told |= {row[0]: row[1] for row in connection.execute(_TOLD, {"ids": part, "kept": kept}, prepare=False)}
    if marks:
        connection.execute(
            "DELETE FROM hub.release_total_due WHERE id = ANY(%s::bigint[])", ([row[0] for row in marks],)
        )
    frames.tell_persons(connection, told)
    return len(marks)


def drain(context: Any) -> int:
    """One pass of the job: count the releases of every marked person and of every one with an ended grant, and tell
    their open pages (module docstring); the number of marks it settled."""
    timed = _PASSES.begin()
    next_pass(JOB, AGAIN_SECONDS)  # holds only for a pass that does not come through: the last call of a pass counts
    settled = 0
    while True:
        with transaction(context.pool) as connection:
            marks = step(connection, context.clock())
        if marks is None:
            return settled
        settled += marks
        if marks < MARKS_MAX:
            break
    with transaction(context.pool) as connection:
        [(until,)] = connection.execute(_NEXT_END).fetchall()
    next_pass(JOB, NET_SECONDS if until is None else (until - context.clock()).total_seconds())
    _PASSES.ended(settled if timed else 0)
    return settled
