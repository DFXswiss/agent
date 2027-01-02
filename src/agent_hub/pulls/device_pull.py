"""`GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<id>`: the state of one pull request of a core repository
as the hub's reader keeps it (ADR-1137 sections 3 and 6, ADR-1417 addendum of 2026-12-21), so a session's brief
`github.get_pull_request` is answered without a request to GitHub (`agent_runner.github.hubpull`).

The hub's reader already holds every open pull request of a core repository - its state, draft, branches, head, merge
state and the CI of its head - and reconciles each repository every 60 seconds (`pulls.reader`). On 2026-12-21 the
GitHub account of the sessions ran out of its quota at least four times while sessions read exactly that state again
from GitHub; a waiting review read let the head move meanwhile and the review was lost.

`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` (`pulls.routes.get_pull`) answers the same row to a person in the
web, with the user's rights and without a freshness rule; this route is the device's, with the device's rights, and
decides whether the row may stand in for GitHub (E-76: the hub decides, the device carries the answer out).

**Who may read**: a device assigned to a workgroup of the core organization (`AGENT_HUB_CORE_REPOS_ORG`), as for
`GET /v1/device/core-repos` (`pulls.tasks.device_list`), for a session of the core organization placed on that device
(`session`; as `pulls.tasks.check_pull`, a pull request is named in the clear only for a session of the core
organization). For every other device, a session of another organization (a device may serve several) and a
repository that is not a listed, coordinated core repository of that organization the answer is `{kept: false,
reason: "not_core"}`, for another device's or an unknown session `session` - the device then reads GitHub as before.
Nothing is written; one statement of three indexed reads (`READ`: the session's primary key, `core_repo_listed_name`
with the unique key `(repo_id, number)` of `hub.core_pull`, and `operation_task`) after the device's view
(`contexts.routes._device_read`), each on its own, without a transaction (ADR-1191).

**When the hub answers** (`kept` true), else `{kept: false, reason}` and the device reads GitHub as before:

- the repository's reader is `ok` and it has no read error (`reason` `reader`), and the hub keeps the pull request
  (`not_kept`);
- the newer of the row's read and the repository's last complete reconciliation (`as_of`: `core_pull.read_at`,
  `core_repo.reconciled_at`, ADR-1490: at its start every pull request whose state fields GitHub listed differently was
  read again) is at most `FRESH_S` old (`stale`);
- an open pull request has GitHub's merge state for exactly its current head (`mergeable_current`, ADR-1137 section 3:
  never GitHub's UNKNOWN), and every pull request the base commit that state was computed for (`mergeable`; a merged
  or closed one keeps the last one);
- the session's task has no write that changes what the answer names (`WRITES`: a push, a rebase, a change of a pull
  request or an issue, a dispatch or re-run, a merge, the deletion of a branch) running, nor one that finished after `as_of` less `SKEW_S`
  (`written`): the hub may not have read its effect yet. A write the reader read after it is in `as_of` already, so the
  review that follows a push takes the hub's state once the hub has read the pushed head.

**The answer**: `{kept: true, pull: {number, title, state, draft, head: {ref, sha}, base: {ref, sha}, mergeable, ci,
as_of}}` with `state` `open`, `merged` or `closed`, `mergeable` `clean`, `conflict` or null (a closed pull request) and
`ci` the state of the head's checks (`success`, `failure`, `pending`, `none`, `pulls.derive`).

**The facts of a write** (ADR-2032, pull request B; only while the switch `hub_pull_facts` is on, else the query is
refused `400` like any unknown one and the device reads GitHub): with `operation=<id>` the device asks for what the
checks of `github.update_pull_request` read of the pull request where no decision GitHub does not guard rests on it
(`agent_runner.github.pull_update.hub_may_answer`), and the answer is `{kept:
true, facts: {number, title, state, ended_at, draft, labels, author, node_id, head: {ref, sha}, base, changed_files,
release, default_branch, as_of}}`. The same rules hold as above except the merge state, which these checks do not read;
the writes looked for are `FACT_WRITES` (a comment may add the label `ci`), without the asking operation itself, whose
own pre-check and executor ask while it runs. `changed_files` is null unless the hub counted them for the current head,
`node_id` and `default_branch` null when the hub keeps none; the device then reads GitHub for what needs them.

**The end of a pull request** (ADR-2032 S11): the facts name `ended_at`, GitHub's time of the merge of a merged pull
request and of the close of a closed one, null for an open one or when the hub keeps none. The device's outcome round
(`agent_runner.contexts.outcomes`) asks for them with the operation that opened the pull request, for a link its own
conflict watch holds no state of, and takes the outcome, the merged head and the base from here under the same rules.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView

Connection = psycopg.Connection[Any]
FRESH_S = 120
"""How old the hub's state of a pull request may be for a device to take it instead of GitHub's: two reconciliations
of a repository at the reader's normal interval (60 s); a repository read every 300 s (a low bucket) is read from
GitHub by the device between its reconciliations."""
SKEW_S = 5
"""The time a write's end (`hub.operation.finished_at`, the hub's clock) may lie before `as_of` and still be unread: the
reader's `read_at` is taken when its read began."""
WRITES = (
    "github.push",
    "github.rebase",
    "github.create_pull_request",
    "github.update_pull_request",
    "github.update_issue",
    "github.workflow_dispatch",
    "github.rerun",
    "github.merge",
    "github.delete_branch",
)
"""Operation types that change what the answer names on GitHub (head, state, draft, title, merge state, checks);
`github.merge_base` and `github.commit` change nothing there until the push. `github.delete_branch` is one of them:
GitHub closes the open pull requests of a deleted branch."""
FACT_WRITES = (*WRITES, "github.comment")
"""The writes the facts of a write look for: also a comment, which may add the label `ci`
(`agent_runner.github.comments`, ADR-1145)."""
OPEN = ("received", "accepted", "executing")
WINDOW = timedelta(days=1)
"""How far back the task's writes are looked for: an older one still running is the platform's defect, not this
read's."""
REASONS = ("not_core", "session", "reader", "not_kept", "stale", "mergeable", "written")
_PULL_OF = (
    "SELECT r.reader, r.read_error, p.number, p.title, p.state, p.draft, p.head, p.head_sha, p.base, p.mergeable,"
    " p.mergeable_head_sha, p.mergeable_base_sha, p.mergeable_current, p.ci,"
    " GREATEST(p.read_at, r.reconciled_at) AS as_of, p.labels, p.author, p.node_id, p.changed_files,"
    " p.changed_files_head, p.release, r.default_branch,"
    " CASE p.state WHEN 'merged' THEN p.merged_at WHEN 'closed' THEN p.closed_at END AS ended_at, r.id AS repo_id"
    " FROM hub.core_repo r LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = {number}"
    " WHERE r.org_id = {org} AND r.full_name = {name} AND r.unlisted_at IS NULL AND r.coordinated"
)
_PULL = _PULL_OF.format(number="%s", org="%s", name="%s")
"""The row of the pull request (`PULL_COLUMNS` columns, the repository's ID last): the listed coordinated core
repository of the organization (`core_repo_listed_name`) with the pull request by its key (`(repo_id, number)` of
`hub.core_pull`); no row for another repository."""
_PULL_NAMES = (
    "reader",
    "read_error",
    "number",
    "title",
    "state",
    "draft",
    "head",
    "head_sha",
    "base",
    "mergeable",
    "mergeable_head_sha",
    "mergeable_base_sha",
    "mergeable_current",
    "ci",
    "as_of",
    "labels",
    "author",
    "node_id",
    "changed_files",
    "changed_files_head",
    "release",
    "default_branch",
    "ended_at",
    "repo_id",
)
"""The names of the columns of `_PULL_OF` in its order, as `READ` selects them from its lateral by name."""
PULL_COLUMNS = len(_PULL_NAMES)
READ = (
    "SELECT s.task_id, s.org_id, "
    + ", ".join(f"x.{name}" for name in _PULL_NAMES)
    + ", x.as_of IS NOT NULL AND EXISTS (SELECT 1 FROM hub.operation o"
    " WHERE o.task_id = s.task_id AND o.created_at > %(from)s AND o.type = ANY(%(writes)s)"
    " AND (o.state = ANY(%(open)s) OR o.finished_at > x.as_of - make_interval(secs => %(skew)s))"
    " AND o.id IS DISTINCT FROM %(asking)s)"
    " FROM hub.session s LEFT JOIN LATERAL ("
    + _PULL_OF.format(number="%(number)s", org="%(org)s", name="%(name)s")
    + ") x ON true WHERE s.id = %(session)s AND s.device_id = %(device)s"
)
"""Everything the answer reads, in one statement (ADR-1191): the session on the asking device (its primary key), the
row of the pull request (`_PULL`, null columns for another repository) and whether the session's task has a write
running or finished after `as_of` less `SKEW_S` (`operation_task`; `written` of the module docstring). No row for
another device's or an unknown session."""


def _why(row: tuple[Any, ...] | None, now: datetime, *, merge: bool = True) -> str | None:
    """Why the hub does not answer the pull request of `row` (`_PULL`), None when it does (module docstring); `merge`
    False: the facts of a write, which need no merge state."""
    if row is None:
        return "not_core"
    reader, read_error, found, state, head_sha = row[0], row[1], row[2], row[4], row[7]
    mergeable, mergeable_head, mergeable_base, current, as_of = row[9], row[10], row[11], row[12], row[14]
    if reader != "ok" or read_error is not None:
        return "reader"
    if found is None:
        return "not_kept"
    if as_of is None or now - as_of > timedelta(seconds=FRESH_S):
        return "stale"
    if not merge:
        return None
    stale_merge = state == "open" and (mergeable is None or not current or mergeable_head != head_sha)
    return "mergeable" if mergeable_base is None or stale_merge else None


def _read(
    connection: Connection,
    asker: tuple[UUID, str],
    pull: tuple[str, int, UUID],
    *,
    now: datetime,
    asking: UUID | None,
) -> tuple[Any, ...] | None:
    """The row of `READ` for the device and the core organization `asker`, None for another device's or an unknown
    session; `asking`: the operation that asks for the facts of its write, left out of the writes looked for, which are
    then `FACT_WRITES`."""
    device, core_org = asker
    repo, number, session = pull
    values = {
        "session": session,
        "device": device,
        "number": number,
        "org": core_org,
        "name": repo.lower(),
        "from": now - WINDOW,
        "writes": list(WRITES if asking is None else FACT_WRITES),
        "open": list(OPEN),
        "skew": SKEW_S,
        "asking": asking,
    }
    return cast(tuple[Any, ...] | None, connection.execute(READ, values).fetchone())


def _facts(row: tuple[Any, ...]) -> dict[str, Any]:
    """The facts of a write (module docstring) from `row` (`_PULL`)."""
    labels, author, node_id, changed, changed_head, release, default_branch, ended_at = row[15:23]
    return {
        "number": row[2],
        "title": row[3],
        "state": row[4],
        "ended_at": None if ended_at is None else format_time(ended_at),
        "draft": row[5],
        "labels": list(labels),
        "author": author,
        "node_id": node_id,
        "head": {"ref": row[6], "sha": row[7]},
        "base": row[8],
        "changed_files": changed if changed_head == row[7] else None,
        "release": release,
        "default_branch": default_branch,
        "as_of": format_time(row[14]),
    }


def device_pull(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    core_org: str | None,
    pull: tuple[str, int, UUID],
    *,
    now: datetime,
    operation: UUID | None = None,
) -> dict[str, Any]:
    """The answer of the route (module docstring); `pull` is `(owner/name in any case, number, session)`, `operation`
    the operation that asks for the facts of its write (None: the brief read)."""
    org = None if core_org is None else view.org(core_org)
    if core_org is None or org is None or not org.wgs:
        return {"kept": False, "reason": "not_core"}
    read = _read(connection, (device, core_org), pull, now=now, asking=operation)
    # a pull request in the clear only for a session of the core organization
    if read is None or str(read[1]) != core_org:
        return {"kept": False, "reason": "session" if read is None else "not_core"}
    columns = read[2 : 2 + PULL_COLUMNS]
    row = None if columns[-1] is None else columns  # no listed coordinated core repository of that name
    reason = _why(row, now, merge=operation is None)
    if row is None or reason is not None:
        return {"kept": False, "reason": reason}
    _reader, _error, found, title, state, draft, head, head_sha, base, mergeable = row[:10]
    mergeable_base, ci, as_of = row[11], row[13], row[14]
    if read[2 + PULL_COLUMNS]:
        return {"kept": False, "reason": "written"}
    if operation is not None:  # the facts of a write (module docstring)
        return {"kept": True, "facts": _facts(row)}
    return {
        "kept": True,
        "pull": {
            "number": found,
            "title": title,
            "state": state,
            "draft": draft,
            "head": {"ref": head, "sha": head_sha},
            "base": {"ref": base, "sha": mergeable_base},
            "mergeable": mergeable if state == "open" else None,
            "ci": ci,
            "as_of": format_time(as_of),
        },
    }
