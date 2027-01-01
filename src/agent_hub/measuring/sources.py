"""The source of the VMs of the measuring runs (ADR-2852 point 19): the measured commit and, beside it, the repositories
its measurements need, each at the head of develop the run was started with.

A VM downloads them from GitHub's archive host itself, by a link GitHub makes for a few minutes. No request of the Agent
API waits for GitHub (ADR-1191 section 3), and a link must not grow old while a VM starts, so:

1. the device asks once its VM is there (`ask`, in the request of the start, again and again until it has an answer);
2. the job `measuring.source` (`fetch_waiting`) asks GitHub for the links outside of every transaction, through the
   hub's one provider of DFX Agent's App and its operation `measuring.source`, which can only read;
3. the next request of the device gets the links while they are `FRESH`; older ones are fetched anew.

A link of a private repository lets whoever holds it download that commit, so only the device that started the VM gets
it, the job empties it after `FRESH`, and neither the history nor the export of the table holds it. No log names it.

A hub without the App (every environment but production) gives the public address of a repository the public code names,
and none for one it knows by an alias alone.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub import repo_names
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.measuring import repositories, rules, store
from agent_hub.measuring.writer import Access, NotWritten

LOG = logging.getLogger("agent_hub.measuring")
ROLE, OPERATION = "reader", "measuring.source"
HOST = "https://codeload.github.com/"
PUBLIC = HOST + "{repo}/tar.gz/{head}"
MAX_LINK = 4096
FRESH = timedelta(minutes=2)
"""How long a link is given to the device: GitHub's links of a private repository end after five minutes."""
GIVE_UP = timedelta(minutes=10)
"""How long a VM waits for its source; then its device gives it up and the platform has lost it."""
WAITING, READY, GONE = "waiting", "ready", "gone"
_WANTED = (
    "SELECT s.job_id, s.placement, j.org_id::text, m.head, r.full_name, r.alias,"
    " CASE WHEN j.kind = %s THEN '{}' ELSE m.beside END, CASE WHEN j.kind = %s THEN '{}' ELSE m.beside_heads END"
    " FROM hub.measuring_source s"
    " JOIN hub.measuring_job j ON j.id = s.job_id AND j.attempts = s.placement AND j.state = 'placed'"
    " JOIN hub.measuring_run m ON m.id = j.run_id JOIN hub.core_repo r ON r.id = m.repo_id"
    " WHERE s.wanted ORDER BY s.asked_at, s.job_id"
)
Connection = store.Connection


@dataclass(frozen=True)
class Commit:
    """A commit of a core repository; `name` is None while the hub knows its alias alone."""

    org: str
    name: str | None
    alias: str | None
    head: str

    @property
    def folder(self) -> str:
        """The directory of a repository beside the measured one: its alias, else the one its entry gives it, else its
        name without the owner."""
        if self.alias is not None or self.name is None:
            return self.alias or ""
        entry = repo_names.entry({repo.key: repo for repo in repositories.measured()}, self.name)
        return self.name.rpartition("/")[2] if entry is None or entry.folder is None else entry.folder


@dataclass(frozen=True)
class Wanted:
    """A placed VM that waits for its source: the measured commit and those beside it."""

    job_id: UUID
    placement: int
    commit: Commit
    beside: tuple[Commit, ...]


def ask(connection: Connection, placement: store.Placement, claim: UUID, now: datetime) -> dict[str, Any]:
    """The source of the VM the device started with this claim: `ready` with its links, `waiting` until the job has
    fetched them, or `gone`: the VM is not placed there any more, or GitHub gave no link within `GIVE_UP`."""
    if not store.started(connection, placement, claim):
        return {"state": GONE, "links": []}
    row = connection.execute(
        "SELECT wanted, asked_at, links, fetched_at FROM hub.measuring_source WHERE job_id = %s AND placement = %s",
        (placement.job_id, placement.number),
    ).fetchone()
    if row is not None:
        wanted, asked_at, links, fetched_at = row
        if links is not None and now - fetched_at < FRESH:
            return {"state": READY, "links": links}
        if wanted:
            return {"state": GONE if now - asked_at >= GIVE_UP else WAITING, "links": []}
    connection.execute(
        "INSERT INTO hub.measuring_source AS s (org_id, job_id, placement, wanted, asked_at)"
        " SELECT org_id, id, %s, true, %s FROM hub.measuring_job WHERE id = %s"
        " ON CONFLICT (job_id, placement) DO UPDATE SET wanted = true, asked_at = excluded.asked_at, links = NULL",
        (placement.number, now, placement.job_id),
    )
    return {"state": WAITING, "links": []}


class SourceReader(Access):
    """GitHub's download link of a commit."""

    def link(self, commit: Commit) -> str:
        """`NotWritten` (its `code`) or `DfxAppError` when there is none."""
        if commit.name is None:
            raise NotWritten("repository_unknown")
        if self._source() is None and commit.alias is None:
            return PUBLIC.format(repo=commit.name, head=commit.head)
        client = self.client(commit.org, commit.name, ROLE, OPERATION)
        answer = client.request("GET", f"/repos/{commit.name}/tarball/{commit.head}")
        if answer.status != 302:
            raise NotWritten(f"source_http_{answer.status}")
        location: str = answer.location
        if not location.startswith(HOST) or len(location) > MAX_LINK:
            raise NotWritten("source_refused")
        return location


SOURCE: list[Any] = [SourceReader()]
"""The job's reader (tests set a double)."""


def _wanted(connection: Connection) -> list[Wanted]:
    rows = connection.execute(_WANTED, (rules.ENTER, rules.ENTER)).fetchall()
    ids = list({ident for row in rows for ident in row[6]})
    names = {
        found[0]: (found[1], found[2])
        for found in connection.execute(
            "SELECT id, full_name, alias FROM hub.core_repo WHERE id = ANY(%s)", (ids,)
        ).fetchall()
    }
    return [
        Wanted(
            row[0],
            row[1],
            Commit(row[2], row[4], row[5], row[3]),
            tuple(Commit(row[2], *names[ident], head) for ident, head in zip(row[6], row[7], strict=True)),
        )
        for row in rows
    ]


def _end_old(connection: Connection, now: datetime) -> None:
    """Empty the links nobody may use any more, and forget the requests nobody repeats."""
    connection.execute(
        "UPDATE hub.measuring_source SET links = NULL WHERE links IS NOT NULL AND fetched_at <= %s", (now - FRESH,)
    )
    connection.execute(
        "UPDATE hub.measuring_source SET wanted = false WHERE wanted AND asked_at <= %s", (now - 2 * GIVE_UP,)
    )


def _links(wanted: Wanted, known: dict[Commit, str | None]) -> list[dict[str, Any]] | None:
    """The links of a VM, None while one is missing. A pass asks GitHub once per commit, also after a failure."""
    for commit in (wanted.commit, *wanted.beside):
        if commit in known:
            continue
        try:
            known[commit] = SOURCE[0].link(commit)
        except (NotWritten, DfxAppError) as error:
            known[commit] = None
            LOG.warning("measuring.source job=%s not_fetched=%s", wanted.job_id, error.code)
    if any(known[commit] is None for commit in (wanted.commit, *wanted.beside)):
        return None
    beside = [{"folder": commit.folder, "url": known[commit]} for commit in wanted.beside]
    return [{"folder": None, "url": known[wanted.commit]}, *beside]


def _keep(connection: Connection, wanted: Wanted, links: Sequence[dict[str, Any]], now: datetime) -> None:
    connection.execute(
        "UPDATE hub.measuring_source SET wanted = false, links = %s, fetched_at = %s"
        " WHERE job_id = %s AND placement = %s AND wanted",
        (Jsonb(list(links)), now, wanted.job_id, wanted.placement),
    )


def fetch_waiting(context: Any) -> int:
    """One pass of the job `measuring.source` (module docstring); the number of VMs that got their links."""
    with transaction(context.pool) as connection:
        _end_old(connection, context.clock())
        waiting = _wanted(connection)
    count = 0
    known: dict[Commit, str | None] = {}
    # The VMs of a pass share its links, so the age of each counts from the pass's begin: none is given for too long.
    now = context.clock()
    for wanted in waiting:
        links = _links(wanted, known)
        if links is None:
            continue
        with transaction(context.pool) as connection:
            _keep(connection, wanted, links, now)
        count += 1
    return count
