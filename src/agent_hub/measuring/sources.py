"""The source of the VMs of the measuring runs (ADR-2852 point 19): the measured commit and, beside it, the repositories
its measurements need, each at the head of develop the run was started with.

A VM downloads them from GitHub's archive host itself, by a link GitHub makes for a few minutes. No request of the Agent
API waits for GitHub (ADR-1191 section 3), and a link must not grow old while a VM starts, so:

1. the device asks once its VM is there (`ask`, in the request of the start, again and again until it has an answer);
2. the job `measuring.source` (`fetch_waiting`) asks GitHub for the links outside of every transaction, through the
   hub's one provider of DFX Agent's App and its operation `measuring.source`, which can only read;
3. the next request of the device gets the links while they are `FRESH`; older ones are fetched anew.

A failure that no later try changes (`LASTING`), such as a repository GitHub does not find under its name, ends the
measuring of the run at once (`_lacking`): every VM of it needs the same sources, so none is placed for it any more, and
those that wait for theirs give their place back. A VM that has its source goes on, and the results of the run are
entered. The run names the repository and the reason (`store.unsourced`). Any other failure may be over by the next
pass: the VM waits for it at most `GIVE_UP` and is then repeated once, as after every loss.

A link of a private repository lets whoever holds it download that commit, so only the device that started the VM gets
it, the job empties it after `FRESH`, and neither the history nor the export of the table holds it. No log names it.

A hub without the App (every environment but production) gives the public address of a repository the public code names,
and none for one it knows by an alias alone.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.measuring import rules, store
from agent_hub.measuring.writer import Access, NotWritten
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.measuring")
ROLE, OPERATION = "reader", "measuring.source"
HOST = "https://codeload.github.com/"
PUBLIC = HOST + "{repo}/tar.gz/{head}"
MAX_LINK = 4096
FRESH = timedelta(minutes=2)
"""How long a link is given to the device: GitHub's links of a private repository end after five minutes."""
GIVE_UP = timedelta(minutes=10)
"""How long a VM waits for its source; then its device gives it up and the platform has lost it."""
LASTING = frozenset(
    {
        "repository_unknown",
        *(f"source_http_{status}" for status in (301, 308, 404, 410, 451)),
        *("not_permitted", "not_granted", "permission_missing"),
        *("org_not_bound", "identity_mismatch", "installation_unbound", "installation_ambiguous"),
        *("installation_mismatch", "installation_missing", "installation_suspended"),
    }
)
"""The codes of a failure that stays until a person changes something:

- `repository_unknown`: the hub has the alias of the repository alone, and a person gives it the name;
- 301 and 308: moved for good, as after a rename; the hub asks under the old name until its list has the new one;
- 404: not there, or hidden from the hub. The commit was the head of develop when the run began, before its VM was
  placed and started, so GitHub has had it for a while;
- 410: removed for good; 451: closed for a legal reason;
- `not_permitted`: the organization does not list the repository, or its installation does not reach it, by lists that
  were read (`SourceReader.link`);
- `not_granted`, `permission_missing`: the installation was not given the repository or the right to read it;
- `org_not_bound`, `installation_unbound`, `installation_ambiguous`: the organization has not chosen one installation;
- `identity_mismatch`, `installation_mismatch`: the hub's setting names another App or installation than that choice;
- `installation_missing`, `installation_suspended`: the owners of the account removed or suspended it.

`not_permitted` and `permission_missing` rest on what the hub read at GitHub some minutes ago, which may be over, as
after a repository was added to the installation or renamed. They end a run only when that was read after a VM of it
asked for its source (`_lacking`); until then the VM waits, and the hub reads each part of it again every few minutes:
its own installation, the further ones and their list. The oldest of these reads counts (`Scope.seen`).

Every other code counts as one that may pass, also an unknown one, so it never ends a run. Out on purpose:

- 302 and 307 are temporary by their meaning, and a 302 with no address or one the hub does not trust (`source_refused`)
  may be followed by a good one;
- 403: GitHub also answers it to a limit of requests it does not mark as one; `forbidden`, the same for a token;
- `scope_mismatch`, `token_refused`, `invalid_answer`, `identity_unclear`: an answer of GitHub out of its form, which
  nobody decided;
- `unauthorized`: also a clock that is off for a moment;
- `repo_outside_account`, `scope_unknown`: what the installations reach may not be read completely yet."""
WAITING, READY, GONE = "waiting", "ready", "gone"
_WANTED = (
    "SELECT s.job_id, s.placement, j.org_id::text, m.head, r.full_name, r.alias,"
    " CASE WHEN j.kind = %s THEN '{}' ELSE m.beside END, CASE WHEN j.kind = %s THEN '{}' ELSE m.beside_heads END,"
    " m.repo_id, s.asked_at FROM hub.measuring_source s"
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
        """The directory of a repository beside the measured one: its alias, else its name without the owner."""
        return self.alias or (self.name or "").rpartition("/")[2]


@dataclass(frozen=True)
class Wanted:
    """A placed VM that waits for its source: the measured commit and those beside it. `repos` are the IDs of their
    repositories in this order; `asked_at` is when its device asked for it."""

    job_id: UUID
    placement: int
    commit: Commit
    beside: tuple[Commit, ...]
    repos: tuple[UUID, ...]
    asked_at: datetime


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
        provider = self._source()  # once: a job puts it in place after the start of the hub
        if provider is None:
            if commit.alias is None:
                return PUBLIC.format(repo=commit.name, head=commit.head)
            raise NotWritten(shared.refusal())
        self._allow(commit.org, commit.name)
        client = provider.role(ROLE).client(OPERATION, commit.name, tenant=commit.org)
        answer = client.request("GET", f"/repos/{commit.name}/tarball/{commit.head}")
        if answer.status != 302:
            raise NotWritten(f"source_http_{answer.status}")
        location: str = answer.location
        if not location.startswith(HOST) or len(location) > MAX_LINK:
            raise NotWritten("source_refused")
        return location

    def _allow(self, org: str, name: str) -> None:
        """`not_permitted` when the scope refuses the repository, with the time of the lists it rests on, which are up
        to `github_access.INSTALLED_SECONDS` old; `scope_unknown` while it does not decide on it: before both lists were
        read, and while GitHub's may lack the account. One look at the scope answers it all (`Scope.seen`), as another
        thread may put a new answer in place between two."""
        found = self._scope()
        seen = None if found is None else found.seen()
        allowed = None if seen is None or seen.read_on is None else seen.permission(org, name)
        if seen is None or allowed is None:
            raise NotWritten("scope_unknown")
        if not allowed:
            raise NotWritten("not_permitted", seen.read_on)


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
            (row[8], *row[6]),
            row[9],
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


@dataclass
class _Known:
    """What GitHub said of the commits of a pass, which asks once per commit, also after a failure: the link of each, or
    its failure."""

    links: dict[Commit, str] = field(default_factory=dict)
    failed: dict[Commit, NotWritten | DfxAppError] = field(default_factory=dict)


def _links(wanted: Wanted, known: _Known) -> list[dict[str, Any]] | None:
    """The links of a VM, None while one is missing."""
    for commit in (wanted.commit, *wanted.beside):
        if commit in known.links or commit in known.failed:
            continue
        try:
            known.links[commit] = SOURCE[0].link(commit)
        except (NotWritten, DfxAppError) as error:
            known.failed[commit] = error
            LOG.warning("measuring.source job=%s not_fetched=%s", wanted.job_id, error.code)
    if any(commit in known.failed for commit in (wanted.commit, *wanted.beside)):
        return None
    beside = [{"folder": commit.folder, "url": known.links[commit]} for commit in wanted.beside]
    return [{"folder": None, "url": known.links[wanted.commit]}, *beside]


def _lacking(wanted: Wanted, known: _Known) -> tuple[UUID, str] | None:
    """The first repository of a VM whose source fails for good, and why; None when each may still come, also when the
    failure rests on what the hub read before the VM asked (`LASTING`)."""
    for repo, commit in zip(wanted.repos, (wanted.commit, *wanted.beside), strict=True):
        error = known.failed.get(commit)
        if error is None or error.code not in LASTING:
            continue
        if error.read_on is None or error.read_on >= wanted.asked_at.timestamp():
            return repo, error.code
    return None


def _end(context: Any, wanted: Wanted, lacks: UUID, why: str) -> None:
    """End what the run of a VM cannot do without the source of `lacks` (`store.unsourced`), and move it on."""
    from agent_hub.measuring import renewal  # noqa: PLC0415 - it imports `pulls.owner`, which imports this module

    effects, now = Effects(), context.clock()
    with transaction(context.pool) as connection:
        devices = store.unsourced(connection, wanted.job_id, wanted.placement, lacks, why, now=now)
        if devices is None:  # another VM of the run ended it a moment ago, or a person did
            return
        settled = store.settle(connection, now)
        for org_id in store.ended(connection, now):
            renewal.keep(connection, org_id, now, effects=effects)
    LOG.warning("measuring.source repository=%s ends_measuring=%s", lacks, why)
    effects.flush()
    for device in devices:
        hint(device, "reconcile")
    for run in settled:
        signals.emit(rules.MOVED, run_id=run)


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
    known = _Known()
    # The VMs of a pass share its links, so the age of each counts from the pass's begin: none is given for too long.
    now = context.clock()
    for wanted in waiting:
        links = _links(wanted, known)
        if links is None:
            lacking = _lacking(wanted, known)
            if lacking is not None:
                _end(context, wanted, *lacking)
            continue
        with transaction(context.pool) as connection:
            _keep(connection, wanted, links, now)
        count += 1
    return count
