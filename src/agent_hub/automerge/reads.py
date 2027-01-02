"""Why the hub has no facts of a head (ADR-1316 P5, ADR-695 section 10, ADR-1137): the loud reasons that replace
`unread`.

Incident of 2026-12-15 (18:30-19:10 UTC): ten finished pull requests waited with the reason `unread`, and nothing said
why. When a candidate's report carries no facts (`agent_hub.automerge.store.decide`), the hub now names the cause from
its own records of the link's pull request, the first that applies (`reason_of`). What an older device reports of
its own failed read of the facts (`read_error`, `agent_hub.automerge.models.ReadErrorModel`) is ignored: the hub
builds the facts itself (`agent_hub.automerge.hubfacts`), so a device's read is no cause of missing facts.

1. `not_tied` - the hub cannot tie the link to a pull request: no involvement row of the link carries a task link of
   `hub.core_pull_task` (the device names a pull request in the clear only for a core repository,
   `agent_hub.pulls.tasks.link_operation`, under the involvement row's ID). The link is sealed, so the hub cannot tell
   why: a repository outside the core list, a person's row (`involvement.ask`), rows written before
   `20261214110324_core_pulls`, or a device that does not send the pull request. Detail: none. The owner decided D-2
   of ADR-1316 on 2026-12-15 (the hub's coordination covers every repository the hub's Apps are installed on); only
   its first part is built (the end of a closed task's link, `agent_hub.pulls.linked`), so `not_tied` and `not_core`
   hold for a link outside the core list.
2. `not_core` - the link's pull request is in a repository that is no longer on the core list (its rows are kept,
   E-66). Detail: none.
3. `read_failed` with `source` `hub` and the `code` `not_configured` - the hub runs without its reader's App.
4. `read_failed` with `source` `hub` and the repository's `read_error` as `code` - GitHub does not let the App read
   the repository (`not_installed`, `forbidden`, `alias_unmapped`).
5. `read_throttled` with `source` `hub` - the reader's guard holds every read (`hub.core_repo.reader` `throttled`):
   `reset_at` the time it reads again, and from the newest failed read (`read_failure*`,
   `agent_hub.pulls.store.set_read_failure`) the points `remaining` then and GitHub's `code`, `status` and `message`
   (for example "API rate limit exceeded for installation ID ...").
6. `read_failed` with `source` `hub` - the newest read of the repository failed and no reconciliation succeeded since
   (any code but `rate_limited`, whose hold has passed once the reader is no longer throttled): `code`, `status`,
   `message`, `at`, `remaining`, `reset_at`.
7. `not_read_yet` - the reader has not read the pull request yet (no `hub.core_pull` row): `reconcile_seconds`, the
   period within which its reconciliation reads it.
8. `read_failed` with `source` `hub` and the `code` of the hub's newest build of the facts of the pull request
   (`agent_hub.automerge.hubfacts`, `hub.core_pull_facts.failure`: GitHub's code of a read, `config_invalid` for a
   trusted `.github/pr-guard.json` the guard's schema refuses, `pull_invalid`, `moved`): the newest build failed, and
   the facts of an earlier build are no longer decided on.
9. The condition the pull request misses by the reader's own rows, without detail, while the hub has no fresh facts of
   the current head and merges by itself (`missing`, ADR-2939): `not_admin`, `draft`, `review1`, `review2`, `checks` or
   `not_mergeable`. Before, a pull request that only waited for its checks read as `not_read_yet`.
10. `not_read_yet` without detail - the hub has no fresh facts of the current head (`hubfacts.fresh`): none built yet,
   or built before the reader's newest change of the pull request, its checks or its review comments, or more than
   `hubfacts.MAX_AGE_S` ago (the reader builds them again within its next passes, `hubfacts.due`). What the last
    build found of rules documents and protected paths stays shown for its head instead
    (`agent_hub.automerge.store._holds_rules`).

The rules 3 to 6 apply also while the hub keeps facts of the current head: those are not decided on while the reader
cannot read the repository (`hubfacts.fresh`), so its state is the reason.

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

from agent_hub.automerge import mergerules, owners, rulesrelease, selfmerge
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
    build_failure: str | None = None
    """The code of the hub's newest build of the facts when it failed (module docstring, 8)."""
    repo: str | None = None
    base: str | None = None
    draft: bool | None = None
    review1: bool | None = None
    """Whether Review 1 of exactly the current head reports no defect, by the reader's row; None without one."""
    review2: bool | None = None
    ci: str | None = None
    conflict: bool | None = None
    """Whether GitHub reports a conflict with the current base."""
    from_admin: bool | None = None
    """Whether the pull request comes from an admin (`agent_hub.automerge.admins`) or from a person whose pull requests
    the hub merges at once (`agent_hub.automerge.owners`), or an admin of the repository released its rules documents
    at this head (`agent_hub.automerge.rulesrelease`), read by the same statement: each lifts `not_admin`."""
    review2_after: str | None = None
    """The base Review 2 follows into by an admin's release or the organization's setting
    (`agent_hub.automerge.mergerules.FACT`)."""
    head_sha: str | None = None
    """The current head by the reader's row: whether a reason the hub stored still speaks of it
    (`agent_hub.automerge.store._holds_draft`, `_holds_rules`)."""
    rules_released: bool | None = None
    """Whether an admin of the repository released the rules documents at the current head
    (`agent_hub.automerge.rulesrelease.CORE`): a stored `rules_release` is over then, also before the next build."""


NOT_TIED = Read(mapped=False)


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
    """Why the hub's reader cannot read the repository at all (module docstring, 3 and 4), None when it can."""
    return "not_configured" if read.reader == "not_configured" else read.read_error


def reason_of(read: Read, *, ordered: bool = False) -> tuple[str, Detail]:
    """The reason and its detail of a candidate without facts (module docstring, the first rule that applies);
    `ordered`: a person's merge order covers the link (`missing`)."""
    if not read.mapped or not read.listed:
        return "not_tied" if not read.mapped else "not_core", {}
    unreadable = _unreadable(read)
    if unreadable is not None:
        return "read_failed", {"source": "hub", "code": unreadable}
    if read.reader == "throttled":
        failure = _failure(read) if read.failure is not None else {}
        return "read_throttled", _kept({"source": "hub", **failure, "reset_at": _time(read.reader_reset_at)})
    if read.failure is not None and read.failure != "rate_limited":
        return "read_failed", _kept({"source": "hub", **_failure(read)})
    if not read.pull_read:
        return "not_read_yet", _kept({"reconcile_seconds": read.reconcile_seconds})
    return _built(read, ordered)


def hold(read: Read) -> Detail:
    """What keeps the reader from keeping the repository current, as a detail of the rules 3 to 6 above, also for the
    newest failed read with the code `rate_limited` while the reader no longer throttles: the conflict watch serves no
    state until a read succeeds (`agent_hub.contexts.watch._reader`, its reason `reader`)."""
    unreadable = _unreadable(read)
    if unreadable is not None:
        return {"source": "hub", "code": unreadable}
    if read.reader == "throttled":
        failure = _failure(read) if read.failure is not None else {}
        return _kept({"source": "hub", **failure, "reset_at": _time(read.reader_reset_at)})
    return _kept({"source": "hub", **_failure(read)})


def _built(read: Read, ordered: bool) -> tuple[str, Detail]:
    """The pull request is read: its build of the facts failed (8), a condition the reader's row names is missing
    (9), or no build of its head is fresh (10)."""
    if read.build_failure is not None:
        return "read_failed", {"source": "hub", "code": read.build_failure}
    return missing(read, ordered=ordered) or "not_read_yet", {}


def missing(read: Read, *, ordered: bool = False) -> str | None:
    """The first condition of `conditions.REASONS` that the reader's own row shows as not met; None when it shows none,
    and while the hub does not merge by itself (`selfmerge.on`). It only names what a build would find as well: nothing
    is merged without fresh facts. `ordered`: a person's merge order covers the link, so whose pull request it is holds
    nothing (`conditions.Conditions.merge_order`)."""
    if not selfmerge.on() or read.repo is None or read.base is None:
        return None
    follows = selfmerge.review2_after({mergerules.KEY: read.review2_after}, read.base)
    found = (
        ("not_admin", read.from_admin is False and not ordered),
        ("draft", read.draft is True),
        ("review1", read.review1 is False),
        ("review2", read.review2 is False and not follows),
        ("checks", read.ci in ("failure", "pending")),
        ("not_mergeable", read.conflict is True),
    )
    return next((reason for reason, holds in found if holds), None)


_ROWS = (
    "SELECT w.wg, w.epoch, w.tag, c.repo_id IS NOT NULL, r.unlisted_at IS NULL AND r.coordinated, r.reader,"
    " r.reader_reset_at,"
    " r.reconcile_seconds, r.read_error, r.read_failure, r.read_failure_status, r.read_failure_words,"
    " r.read_failure_at, r.read_failure_remaining, r.read_failure_reset_at, p.id IS NOT NULL,"
    # the failure of the newest build (`hubfacts.keep` clears it with every build that kept facts)
    " f.failure, r.full_name, p.base, p.draft,"
    " p.review1_on_head IS TRUE AND p.review1_result = 'no_defect' IS TRUE,"
    " p.review2_on_head IS TRUE AND p.review2_result = 'no_defect' IS TRUE,"
    " p.ci, p.mergeable_current AND p.mergeable = 'conflict',"
    f" CASE WHEN p.id IS NOT NULL THEN {owners.ADMIN_OR_OWNER} OR given.released END,"
    f" {mergerules.FACT}, p.head_sha, given.released"
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) w(wg, epoch, tag)"
    # the newest involvement row of the link that carries a task link of a core pull request (one probe of
    # `pr_involvement_pull` per link, then the primary key of `core_pull_task`)
    " LEFT JOIN LATERAL (SELECT ct.repo_id, ct.number FROM hub.pr_involvement i JOIN hub.core_pull_task ct"
    " ON ct.id = i.id WHERE i.wg_id = w.wg AND i.epoch = w.epoch AND i.tag = w.tag ORDER BY i.at DESC, i.id DESC"
    " LIMIT 1) c ON true"
    " LEFT JOIN hub.core_repo r ON r.id = c.repo_id"
    " LEFT JOIN hub.core_pull p ON p.repo_id = c.repo_id AND p.number = c.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = c.repo_id AND f.number = c.number"
    # two columns read it: `OFFSET 0` keeps the planner from copying the search into each of them
    f" LEFT JOIN LATERAL (SELECT {rulesrelease.CORE} AS released OFFSET 0) given ON p.id IS NOT NULL"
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
