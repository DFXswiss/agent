"""`GET /v1/device/core-pulls/{owner}/{name}/{number}`: the state of one pull request of a core repository as the hub's
reader keeps it (ADR-1137 sections 3 and 6, ADR-1417 amendment of 2026-12-21), so a session's brief
`github.get_pull_request` is answered without a request to GitHub (`agent_runner.github.hubpull`).

The hub's reader already holds every open pull request of a core repository - its state, draft, branches, head, merge
state and the CI of its head - and reconciles each repository every 60 seconds (`pulls.reader`). On 2026-12-21 the
GitHub account of the sessions ran out of its quota at least four times while sessions read exactly that state again
from GitHub; a waiting review read let the head move meanwhile and the review was lost.

**Who may read**: a device assigned to a workgroup of the core organization (`AGENT_HUB_CORE_REPOS_ORG`), as for
`GET /v1/device/core-repos` (`pulls.tasks.device_list`); for every other device, and for a repository that is not a
listed, coordinated core repository of that organization, the answer is `{kept: false, reason: "not_core"}` - the
device then reads GitHub as before. Nothing is written; one indexed statement (`core_repo_listed_name`, the unique key
`(repo_id, number)` of `hub.core_pull`).

**When the hub answers** (`kept` true), else `{kept: false, reason}` and the device reads GitHub as before:

- the repository's reader is `ok` and it has no read error (`reason` `reader`), and the hub keeps the pull request
  (`not_kept`);
- the newer of the row's read and the repository's last complete reconciliation (`as_of`: `core_pull.read_at`,
  `core_repo.reconciled_at`, ADR-1490: at its start every pull request whose state fields GitHub listed differently was
  read again) is at most `FRESH_S` old (`stale`);
- an open pull request has GitHub's merge state for exactly its current head (`mergeable_current`, ADR-1137 section 3:
  never GitHub's UNKNOWN), and every pull request the base commit that state was computed for (`mergeable`; a merged
  or closed one keeps the last one).

**The answer**: `{kept: true, pull: {number, title, state, draft, head: {ref, sha}, base: {ref, sha}, mergeable, ci,
as_of}}` with `state` `open`, `merged` or `closed`, `mergeable` `clean`, `conflict` or null (a closed pull request) and
`ci` the state of the head's checks (`success`, `failure`, `pending`, `none`, `pulls.derive`). The device names
`as_of` in its result and reads GitHub instead when its own task wrote to the repository since (`hubpull`).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView

Connection = psycopg.Connection[Any]
FRESH_S = 120
"""How old the hub's state of a pull request may be for a device to take it instead of GitHub's: two reconciliations
of a repository at the reader's normal interval (60 s); a repository read every 300 s (a low bucket) is read from
GitHub by the device between its reconciliations."""
REASONS = ("not_core", "reader", "not_kept", "stale", "mergeable")
_PULL = (
    "SELECT r.reader, r.read_error, p.number, p.title, p.state, p.draft, p.head, p.head_sha, p.base, p.mergeable,"
    " p.mergeable_head_sha, p.mergeable_base_sha, p.mergeable_current, p.ci, GREATEST(p.read_at, r.reconciled_at)"
    " FROM hub.core_repo r LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %s"
    " WHERE r.org_id = %s AND r.full_name = %s AND r.unlisted_at IS NULL AND r.coordinated"
)


def _why(row: tuple[Any, ...] | None, now: datetime) -> str | None:
    """Why the hub does not answer the pull request of `row` (`_PULL`), None when it does (module docstring)."""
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
    stale_merge = state == "open" and (mergeable is None or not current or mergeable_head != head_sha)
    return "mergeable" if mergeable_base is None or stale_merge else None


def device_pull(
    connection: Connection, view: DeviceView, core_org: str | None, repo: str, number: int, *, now: datetime
) -> dict[str, Any]:
    """The answer of the route (module docstring); `repo` is `owner/name` in any case."""
    org = None if core_org is None else view.org(core_org)
    if org is None or not org.wgs:
        return {"kept": False, "reason": "not_core"}
    row = connection.execute(_PULL, (number, core_org, repo.lower())).fetchone()
    reason = _why(row, now)
    if row is None or reason is not None:
        return {"kept": False, "reason": reason}
    _reader, _error, found, title, state, draft, head, head_sha, base, mergeable = row[:10]
    mergeable_base, ci, as_of = row[11], row[13], row[14]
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
