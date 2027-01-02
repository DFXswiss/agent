"""The open pull requests per responsible person over every workgroup a reader reads (ADR-1516 section 16): the bars of
the page "Pull Requests" and the figures and rows of one of them.

Every counted pull request (`agent_hub.pulls.shown`) that is no release of the flow belongs to exactly one bar of a
reader, so the bars add up to the total of the whole setting:

- the responsible person, where the responsible task lies in a workgroup the reader reads;
- `NOBODY`: no task is responsible, so no person is;
- `HIDDEN`: the responsible task lies in a workgroup the reader does not read. The hub says that there are such pull
  requests and never whose they are.

Which persons a reader sees depends on the workgroups they read, and no request adds figures up (KONZEPT E-101). So the
figures are stored per reach: the workgroups a member reads, of those with an open pull request. Members who read the
same ones share one reach, and a workgroup without an open pull request makes no other one. The job
`coordinator.next_steps` writes the figures (`keep`) with those of `hub.core_pull_figure`, in the transaction that
writes the rows, so a list, its total and the bars are the same fact in every state of the database.

A request works out the reader's reach from the access as it is at that moment (`reader`). A change of access wakes the
job `coordinator.readers`, which counts a reach nobody had before at once; until its commit the answer names no figure
(`read` gives None) and never those of another reach. A reach no member has any more, and a figure that fell to
nothing, has no row: so the table holds the present figures alone, however often an access or the workgroups with an
open pull request change."""

from __future__ import annotations

import hashlib
import logging
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.pulls import shown

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.pulls")

EVERYBODY = ""
NOBODY = "none"
HIDDEN = "hidden"
GROUPS = (NOBODY, HIDDEN)
"""The two bars that are no person, as the query `person` names them."""
PERSON, KNOWN = "person", "known"
"""The figures of `EVERYBODY`: one per bar (its key says whose), and the mark of a reach that is counted."""

READERS: LiteralString = (
    "SELECT DISTINCT array_agg(DISTINCT a.wg_id) FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
    " WHERE w.org_id = %(org)s AND a.wg_id = ANY(%(wgs)s) AND a.revoked_seq IS NULL GROUP BY a.user_id"
)
"""The workgroups of `wgs` each member reads, every set once: the condition of `agent_hub.pulls.overview.READABLE` for
all members."""
STORED: LiteralString = (
    "SELECT f.reach, f.who, f.age, f.kind, f.name, f.key, f.value, f.id FROM hub.core_pull_person_figure f"
    " WHERE f.org_id = %s"
)
WRITE: LiteralString = (
    "INSERT INTO hub.core_pull_person_figure (org_id, reach, who, age, kind, name, key, value, stored_at)"
    " SELECT %(org)s, v.reach, v.who, v.age, v.kind, v.name, v.key, v.value, %(now)s"
    " FROM jsonb_to_recordset(%(rows)s) AS v(reach uuid, who text, age text, kind text, name text, key text,"
    " value integer) ON CONFLICT ON CONSTRAINT core_pull_person_figure_once"
    " DO UPDATE SET value = EXCLUDED.value, stored_at = EXCLUDED.stored_at"
)
DROP: LiteralString = "DELETE FROM hub.core_pull_person_figure WHERE id = ANY(%(ids)s)"
ACTIVE: LiteralString = (
    "SELECT DISTINCT f.wg_id FROM hub.core_pull_figure f WHERE f.org_id = %(org)s AND f.wg_id = ANY(%(wgs)s)"
    " AND f.person_id IS NULL AND f.age = 'all' AND f.kind IN ('all', 'release') AND f.name = 'open' AND f.key = ''"
    " AND f.value > 0"
)
"""The workgroups of `wgs` with a counted row, by their stored figures: also one whose only row is a release, as `keep`
makes the reaches of every row."""
FIGURES: LiteralString = (
    "SELECT f.who, f.kind, f.name, f.key, f.value FROM hub.core_pull_person_figure f WHERE f.org_id = %(org)s"
    " AND f.reach = %(reach)s AND f.who = ANY(%(who)s) AND f.age = %(age)s ORDER BY f.value DESC, f.key"
)

Key = tuple[UUID, str, str, str, str, str]
"""A figure: its reach, whose it is, its age, its kind, its name and its key."""


def reach_of(wgs: Iterable[UUID]) -> UUID:
    """The reach of exactly these workgroups: the same for the same ones in any order."""
    text = ",".join(sorted(str(wg) for wg in set(wgs)))
    return UUID(bytes=hashlib.sha256(text.encode()).digest()[:16])


def figures(cells: Collection[Sequence[Any]], reaches: Iterable[Collection[UUID]]) -> Counter[Key]:
    """Every figure over the rows of `shown._cells` for each of `reaches` (module docstring)."""
    found: Counter[Key] = Counter()
    for wgs in reaches:
        reach = reach_of(wgs)
        for older in shown.AGES:
            found[(reach, EVERYBODY, older, shown.ALL, KNOWN, "")] = 1
        for wg, person, *rest, count in cells:
            who = NOBODY if wg is None else str(person) if wg in wgs else HIDDEN
            ages, kinds, names = shown.places(rest)
            for older in ages:
                if shown.ALL in kinds:
                    found[(reach, EVERYBODY, older, shown.ALL, PERSON, who)] += count
                for kind in kinds:
                    for name, key in names:
                        found[(reach, who, older, kind, name, key)] += count
    return found


def _unheard(org_id: UUID, wanted: Counter[Key], kept: Mapping[Key, int]) -> None:
    """Log a change of access the safety net found, as a defect of the event path (KONZEPT E-105 point 6): the reaches
    are others than the stored ones, and no entry of the membership log is noted in this process
    (`agent_hub.coordinator.readers`). An entry another hub process took during a deployment is logged as well."""
    from agent_hub.coordinator import readers  # noqa: PLC0415 - the coordinator reads this module

    before = {key[0] for key in kept if key[4] == KNOWN}
    if before and before != {key[0] for key in wanted if key[4] == KNOWN} and not readers.ASKED.open(org_id):
        LOG.warning("event lost: a changed access of organization %s came without its signal log.appended", org_id)


def keep(
    connection: Connection,
    org_id: UUID,
    cells: Collection[Sequence[Any]],
    now: datetime,
    before: Collection[UUID] | None = None,
) -> int:
    """Write each figure of the organization that changed and remove each that is none any more; how many. `cells` are
    its counted rows (`shown._cells`); the caller holds `shown.held`. A member who reads none of their workgroups has a
    reach as well. The safety net names the workgroups that had a counted pull request `before`: where they are the
    present ones, only a change of access gives other reaches (`_unheard`)."""
    active = list({row[0] for row in cells if row[0] is not None})
    readers = connection.execute(READERS, {"org": org_id, "wgs": active}).fetchall()
    reaches = {frozenset[UUID](), *(frozenset(row[0]) for row in readers)}
    wanted = figures(cells, reaches)
    stored = connection.execute(STORED, (org_id,)).fetchall()
    kept: dict[Key, int] = {tuple(row[:6]): row[6] for row in stored}
    if before is not None and set(before) == set(active):
        _unheard(org_id, wanted, kept)
    gone = [row[7] for row in stored if tuple(row[:6]) not in wanted]
    for start in range(0, len(gone), shown.WRITE):
        connection.execute(DROP, {"ids": gone[start : start + shown.WRITE]})
    changed = [key for key, value in wanted.items() if value != kept.get(key)]
    for start in range(0, len(changed), shown.WRITE):
        rows = [
            {
                "reach": str(reach),
                "who": who,
                "age": older,
                "kind": kind,
                "name": name,
                "key": key,
                "value": wanted[(reach, who, older, kind, name, key)],
            }
            for reach, who, older, kind, name, key in changed[start : start + shown.WRITE]
        ]
        connection.execute(WRITE, {"org": org_id, "rows": Jsonb(rows), "now": now})
    return len(changed) + len(gone)


@dataclass(frozen=True)
class Reader:
    """The workgroups whose persons a caller sees: those they read, of the ones with a counted pull request."""

    wgs: tuple[UUID, ...]

    @property
    def reach(self) -> UUID:
        return reach_of(self.wgs)


def reader(connection: Connection, org_id: UUID, readable: Sequence[UUID]) -> Reader:
    """The reader who reads the workgroups `readable` (`agent_hub.pulls.overview.readable`)."""
    rows = connection.execute(ACTIVE, {"org": org_id, "wgs": list(readable)}).fetchall()
    return Reader(tuple(sorted(row[0] for row in rows)))


@dataclass(frozen=True)
class Whose:
    """The pull requests of one bar of a reader, in place of a `shown.Scope`."""

    reader: Reader
    who: str
    """A person's ID or one of `GROUPS`."""

    def rows(self, alias: LiteralString) -> LiteralString:
        """The condition on the counted rows of `alias` that the figures of this bar count."""
        if self.who == NOBODY:
            return " AND " + alias + ".task_id IS NULL"
        if self.who == HIDDEN:
            return " AND " + alias + ".task_id IS NOT NULL AND " + alias + ".wg_id <> ALL(%(reader_wgs)s::uuid[])"
        return " AND " + alias + ".person_id = %(who)s::uuid AND " + alias + ".wg_id = ANY(%(reader_wgs)s::uuid[])"

    def params(self) -> dict[str, Any]:
        return {"who": self.who, "reader_wgs": list(self.reader.wgs)}


Scope = shown.Scope | Whose
"""Whose pull requests a read holds: a scope of `hub.core_pull_figure`, or one bar of a reader."""


def _stored(
    connection: Connection, org_id: UUID, one: Reader, who: str, older: str
) -> tuple[bool, list[tuple[str, str, str, str, int]]]:
    """Whether the reach is counted, and the stored figures of `who` in it for an age, the largest first."""
    asked = {"org": org_id, "reach": one.reach, "who": list({EVERYBODY, who}), "age": older}
    rows = connection.execute(FIGURES, asked).fetchall()
    known = any(row[2] == KNOWN for row in rows)
    return known, [tuple(row) for row in rows]


def read(connection: Connection, org_id: UUID, scope: Scope, older: str) -> Mapping[tuple[str, str, str], int] | None:
    """The stored figures of `scope` and an age (`shown.AGES`) by kind, name and key; one that is missing is 0. None
    while the hub has not counted the caller's reach yet."""
    if isinstance(scope, shown.Scope):
        return shown.read_figures(connection, org_id, scope, older)
    known, rows = _stored(connection, org_id, scope.reader, scope.who, older)
    return {(kind, name, key): value for who, kind, name, key, value in rows if who == scope.who} if known else None


def bars(
    connection: Connection, org_id: UUID, one: Reader, older: str, who: str | None = None
) -> list[dict[str, Any]] | None:
    """The bars of a reader for an age, the largest first and each with at least one pull request: `person`, a person's
    ID or one of `GROUPS`, and `open`. With `who` that one alone. None while the hub has not counted the reach yet."""
    known, rows = _stored(connection, org_id, one, EVERYBODY, older)
    if not known:
        return None
    return [{"person": key, "open": value} for _, _, name, key, value in rows if name == PERSON and who in (None, key)]
