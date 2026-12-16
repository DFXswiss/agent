"""Why the hub has no facts of a head (ADR-1316 P5, ADR-695 section 10, ADR-1137): the loud reasons that replace
`unread`.

Incident of 2026-12-15 (18:30-19:10 UTC): ten finished pull requests waited with the reason `unread`, and nothing said
why: the device's read of the facts with the spent shared installation failed while the hub's own reader was fine.
When a candidate's report carries no facts (`agent_hub.automerge.store.decide`), the hub now names the cause from what
the device reported of its failed read (`read_error` of the report, `Failure`: the device reports its own state and
decides nothing) and from its own records of the link's pull request, the first that applies (`reason_of`). What the
device reported comes first, whatever the hub can tie the link to: it is the cause of the missing facts. The hub's
reader is named only where it is what is missing - the hub's own row of the pull request (rules 4 to 7); it never
reads the facts, so it is never named as the cause of facts the device did not read.

1. The device reported why its read of the facts failed (`Failure`): `read_throttled` with `source` `device` when
   GitHub held it by a rate limit (`code` `rate_limited`, HTTP `429`, or `403` with no points `remaining`), else
   `read_failed` with `source` `device`; each with GitHub's `code`, HTTP `status`, the points `remaining`
   (`x-ratelimit-remaining`) and the time GitHub resets them (`reset_at`), as far as the device named them - also for
   a link the hub cannot tie (2) or of an unlisted repository (3).
2. `not_tied` - the hub cannot tie the link to a pull request: no involvement row of the link carries a task link of
   `hub.core_pull_task` (the device names a pull request in the clear only for a core repository,
   `agent_hub.pulls.tasks.link_operation`, under the involvement row's ID). The link is sealed, so the hub cannot tell
   why: a repository outside the core list, a person's row (`involvement.ask`), rows written before
   `20261214110324_core_pulls`, or a device that does not send the pull request. Detail: none. The owner decided D-2
   of ADR-1316 on 2026-12-15 (the hub's coordination covers every repository the hub's Apps are installed on); until
   that is built, `not_tied` and `not_core` hold for a link outside the core list.
3. `not_core` - the link's pull request is in a repository that is no longer on the core list (its rows are kept,
   E-66). Detail: none.
4. The hub has no row of the pull request (`hub.core_pull`), and its reader cannot read the repository at all:
   `read_failed` with `source` `hub` and the `code` `not_configured` (no App) or the repository's `read_error`
   (`not_installed`, `forbidden`, `alias_unmapped`).
5. No row, and the reader's guard holds every read (`hub.core_repo.reader` `throttled`): `read_throttled` with
   `source` `hub`, `reset_at` the time it reads again, and from the newest failed read (`read_failure*`,
   `agent_hub.pulls.store.set_read_failure`) the points `remaining` then and GitHub's `code`, `status` and `message`.
6. No row, and the reader's newest read of the repository failed with any code but `rate_limited` (whose hold has
   passed once the reader is no longer throttled): `read_failed` with `source` `hub`, `code`, `status`, `message`,
   `at`, `remaining`, `reset_at`.
7. No row otherwise: `not_read_yet` with `reconcile_seconds`, the period within which the reader reads it.
8. `read_failed` with `source` `device` and nothing else - the device sent no cause (a runner before this change, or
   a failure it could not name).

`reason_of` is a pure function of the row `rows` reads; `rows` is one statement for any number of links (the index
`pr_involvement_pull` and the primary keys of `hub.core_pull_task`, `hub.core_repo` and the unique key of
`hub.core_pull`). The detail holds flags, codes, counts, times and GitHub's message only - no name, path or text of a
repository, so it may stand with the link of any workgroup.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg

from agent_hub.crypto.encoding import format_time

Connection = psycopg.Connection[Any]
Key = tuple[str, int, str]
"""A link: `(wg_id, epoch, tag)`."""
READ_REASONS = ("read_throttled", "read_failed", "not_tied", "not_core", "not_read_yet")
"""The reasons of a candidate without facts, which replace `unread` (contracts/enums/auto-merge-reasons.json)."""
Detail = dict[str, Any]


@dataclass(frozen=True)
class Read:
    """What the hub keeps of a link's core pull request (module docstring); `mapped` False: no involvement row of the
    link ties it to a core pull request."""

    mapped: bool
    listed: bool = False
    reader: str | None = None
    reader_reset_at: datetime | None = None
    reconcile_seconds: int | None = None
    read_error: str | None = None
    failure: str | None = None
    failure_status: int | None = None
    failure_message: str | None = None
    failure_at: datetime | None = None
    failure_remaining: int | None = None
    failure_reset_at: datetime | None = None
    pull_read: bool = False


NOT_TIED = Read(mapped=False)


@dataclass(frozen=True)
class Failure:
    """What the device reported of its failed read of the facts (`auto_merge_read_error` of contracts/api/
    objects.json): GitHub's `code` as the device's client names it, the HTTP `status`, the points `remaining` and the
    time GitHub resets them (`reset_at`, the contract's time); each but `code` only when the device saw it."""

    code: str
    status: int | None = None
    remaining: int | None = None
    reset_at: str | None = None

    @property
    def limited(self) -> bool:
        """GitHub held the read by a rate limit (module docstring, 3)."""
        return self.code == "rate_limited" or self.status == 429 or (self.status == 403 and self.remaining == 0)

    def detail(self) -> Detail:
        return _kept(
            {
                "source": "device",
                "code": self.code,
                "status": self.status,
                "remaining": self.remaining,
                "reset_at": self.reset_at,
            }
        )


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def _kept(detail: Detail) -> Detail:
    """The detail without its empty values."""
    return {key: value for key, value in detail.items() if value is not None}


def _failure(read: Read) -> Detail:
    """The newest failed read as a detail (module docstring, 4 and 5)."""
    return {
        "code": read.failure,
        "status": read.failure_status,
        "message": read.failure_message,
        "at": _time(read.failure_at),
        "remaining": read.failure_remaining,
        "reset_at": _time(read.failure_reset_at),
    }


def _unreadable(read: Read) -> str | None:
    """Why the hub's reader cannot read the repository at all (module docstring, 4), None when it can."""
    return "not_configured" if read.reader == "not_configured" else read.read_error


def _unread_pull(read: Read) -> tuple[str, Detail]:
    """Why the hub has no row of the pull request (module docstring, 4 to 7)."""
    unreadable = _unreadable(read)
    if unreadable is not None:
        return "read_failed", {"source": "hub", "code": unreadable}
    if read.reader == "throttled":
        failure = _failure(read) if read.failure is not None else {}
        return "read_throttled", _kept({"source": "hub", **failure, "reset_at": _time(read.reader_reset_at)})
    if read.failure is not None and read.failure != "rate_limited":
        return "read_failed", _kept({"source": "hub", **_failure(read)})
    return "not_read_yet", _kept({"reconcile_seconds": read.reconcile_seconds})


def reason_of(read: Read, failure: Failure | None = None) -> tuple[str, Detail]:
    """The reason and its detail of a candidate without facts (module docstring, the first rule that applies);
    `failure` what the device reported of its failed read, None when it sent no cause."""
    if failure is not None:
        return "read_throttled" if failure.limited else "read_failed", failure.detail()
    if not read.mapped or not read.listed:
        return "not_tied" if not read.mapped else "not_core", {}
    if not read.pull_read:
        return _unread_pull(read)
    return "read_failed", {"source": "device"}


_ROWS = (
    "SELECT w.wg, w.epoch, w.tag, c.repo_id IS NOT NULL, r.unlisted_at IS NULL, r.reader, r.reader_reset_at,"
    " r.reconcile_seconds, r.read_error, r.read_failure, r.read_failure_status, r.read_failure_words,"
    " r.read_failure_at, r.read_failure_remaining, r.read_failure_reset_at, p.id IS NOT NULL"
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) w(wg, epoch, tag)"
    # the newest involvement row of the link that carries a task link of a core pull request (one probe of
    # `pr_involvement_pull` per link, then the primary key of `core_pull_task`)
    " LEFT JOIN LATERAL (SELECT ct.repo_id, ct.number FROM hub.pr_involvement i JOIN hub.core_pull_task ct"
    " ON ct.id = i.id WHERE i.wg_id = w.wg AND i.epoch = w.epoch AND i.tag = w.tag ORDER BY i.at DESC, i.id DESC"
    " LIMIT 1) c ON true"
    " LEFT JOIN hub.core_repo r ON r.id = c.repo_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = c.repo_id AND p.number = c.number"
)


def rows(connection: Connection, keys: Iterable[Key]) -> dict[Key, Read]:
    """What the hub keeps of each link's core pull request (`Read`, module docstring), by `(wg_id as text, epoch,
    tag)`; one statement for every link."""
    wanted = list(dict.fromkeys(keys))
    if not wanted:
        return {}
    found = connection.execute(
        _ROWS,
        {
            "wgs": [wg for wg, _epoch, _tag in wanted],
            "epochs": [epoch for _wg, epoch, _tag in wanted],
            "tags": [tag for _wg, _epoch, tag in wanted],
        },
    ).fetchall()
    return {(str(row[0]), int(row[1]), str(row[2])): Read(*row[3:]) if row[3] else NOT_TIED for row in found}


def why(connection: Connection, key: Key, failure: Failure | None = None) -> tuple[str, Detail]:
    """The reason and detail of one candidate without facts (`reason_of` of its row and the device's `failure`)."""
    return reason_of(rows(connection, [key]).get(key, NOT_TIED), failure)
