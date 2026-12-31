"""`GET /v1/device/core-writer/{owner}/{name}?session=<id>&act=<act>`: the company account that writes a core repository
in place of an account that may only read it (HOT-33 addendum of 2026-12-31, points 11 to 16).

The platform starts no light checks for a pull request from a fork, so its heavy runs stay refused and the hub never
merges it. A branch and a pull request of a task therefore belong in the repository itself. A device whose resolved
GitHub identity may only read the repository asks here before it takes the way through a fork; the hub decides from its
database alone which account writes and whether the branch stays in a fork, and the device carries the answer out
(E-76, ADR-820). No GitHub request is made for it, neither here nor on the device (E-93).

**What is asked** (`Asked`):

- `act=branch`: the next write of the branch `branch` (a commit or a push), or without `branch` a new branch;
- `act=pull`: a new pull request with the head `branch`;
- `act=change`: a change of the pull request `number` that GitHub leaves to its author and to writers (title, text,
  draft, state).

The rest are facts of the device, not decisions: `fork=1`, the task's own operations wrote the branch last, or made the
commit to push, in a fork; `here=1`, the same in the repository itself, or the branch was found there after the answer
`unknown`; `chosen=1`, the identity was chosen for the operation, its session, its task or by a default; `login`, the
acting GitHub account; `opened`, the record the task's own operation on the device opened the pull request with.

**The answer** is `{writer: {identity, login}}` or `{writer: null, reason}`, the first that applies:

- `session`: another device's or an unknown session;
- `not_core`: a device of no workgroup of the core organization (`AGENT_HUB_CORE_REPOS_ORG`), a session of another
  organization, or no listed coordinated core repository: the hub coordinates nothing there;
- `fork`: the branch is in a fork and stays there, so no work is split over two branches - the device made it there, or
  an open pull request with that head comes from a fork and is the task's own (`responsible_task`) and older than every
  write of the task to that branch of the repository (`hub.core_head_write`), or the acting account opened it and no
  task wrote the branch in the repository. Another account's pull request comes from another fork and decides nothing;
  neither does any of them where the device says `here`;
- `chosen`: a pull request of a chosen account from a branch of the repository: GitHub lets it open one, nothing needs
  another account;
- `author`: no account of the workgroup opened the pull request to change (another person's, the acting account's own
  from its fork, or one the hub does not keep);
- `no_writer`: the workgroup has no company account that writes the repository;
- `unknown`: a pull request whose head nobody is known to have written in the repository - no device fact, no write
  of a task and no open pull request from there. A person may have pushed it into the repository or into the acting
  account's fork alone: the device takes the way of the acting account, or asks again with `here` where it finds the
  branch in the repository. Only a pull request needs a branch that exists; a commit or a push makes it.

**The account**: a company record of the task's organization with a GitHub App (ADR-681), enabled for the session's
workgroup (`hub.github_enablement`). To write a branch it is the platform's own App (`dfx_app.identity`) and its
installation reaches the repository as GitHub last answered (`hub.installation_reach`), the smallest record ID first.
To change a pull request it is exactly the App that opened it (`<slug>[bot]`), whatever other account may write as well;
until the hub keeps the pull request, the record `opened` names, by the same rules of what the workgroup may use.
A record named here is one the task could name itself as `github_identity`: nobody gains a right by it, and who may
merge or change protected paths follows from the task and the paths, never from the account that wrote the branch.

**Statement** (ADR-1191): one, after the device's view, of indexed reads - the session's primary key,
`core_repo_listed_name`, the open pull requests of the repository (`core_pull_open_class`) with their facts by key,
`core_head_write_branch`, the pull request by its number, `github_enablement_wg` with the records by their keys and
the organization's row of `hub.installation_reach`. Nothing is written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.device.access import DeviceView
from agent_hub.dfx_app import identity

Connection = psycopg.Connection[Any]
BRANCH, PULL, CHANGE = "branch", "pull", "change"
ACTS = (BRANCH, PULL, CHANGE)
REASONS = ("session", "not_core", "fork", "chosen", "author", "no_writer", "unknown")
LOGIN_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
BRANCH_MAX = 255
"""The longest branch name in bytes, as the hub keeps one (`hub.core_pull.head`)."""
_ENABLED: LiteralString = (
    "SELECT c.id, a.slug FROM hub.github_enablement e"
    " JOIN hub.credential c ON c.id = e.identity_id AND c.kind = 'github' AND c.owner_kind = 'org'"
    " JOIN hub.github_app a ON a.identity_id = c.id"
    " WHERE e.wg_id = s.wg_id AND c.owner_id = s.org_id"
)
"""The company records with a GitHub App the session's workgroup may use."""
READ: LiteralString = (
    "SELECT s.org_id, r.id IS NOT NULL,"
    " EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    "  WHERE p.repo_id = r.id AND p.state = 'open' AND p.head = %(branch)s AND f.facts ->> 'fork' = 'true'"
    "  AND (p.responsible_task = s.task_id OR lower(p.author) = lower(%(login)s::text))"
    "  AND NOT EXISTS (SELECT 1 FROM hub.core_head_write h WHERE h.repo_id = r.id AND h.branch = p.head"
    "   AND (p.responsible_task IS DISTINCT FROM s.task_id OR (h.task_id = s.task_id AND h.at > p.created_at)))),"
    " w.id, w.slug, o.id, o.slug,"
    " EXISTS (SELECT 1 FROM hub.core_head_write h WHERE h.repo_id = r.id AND h.branch = %(branch)s)"
    " OR EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id"
    "  AND f.number = p.number WHERE p.repo_id = r.id AND p.state = 'open' AND p.head = %(branch)s"
    "  AND f.facts ->> 'fork' = 'false')"
    " FROM hub.session s"
    " LEFT JOIN hub.core_repo r ON r.org_id = %(org)s AND r.full_name = %(name)s AND r.unlisted_at IS NULL"
    "  AND r.coordinated"
    f" LEFT JOIN LATERAL ({_ENABLED} AND a.app_id = %(app)s AND EXISTS (SELECT 1 FROM hub.installation_reach i"
    "  WHERE i.org_id = s.org_id AND r.full_name = ANY (i.repos)) ORDER BY c.id LIMIT 1) w ON true"
    " LEFT JOIN hub.core_pull q ON q.repo_id = r.id AND q.number = %(number)s"
    f" LEFT JOIN LATERAL ({_ENABLED} AND CASE WHEN q.id IS NULL THEN c.id = %(opened)s::uuid"
    "  ELSE lower(q.author) = lower(a.slug) || '[bot]' END ORDER BY c.id LIMIT 1) o ON true"
    " WHERE s.id = %(session)s AND s.device_id = %(device)s"
)
"""Everything the answer reads (module docstring): the session on the asking device, the repository, whether the branch
stays in a fork, the record that writes, the record that opened the pull request and whether the branch is known to be
in the repository. No row for another device's or an unknown session."""


@dataclass(frozen=True)
class Asked:
    """What the device asks (module docstring)."""

    session: UUID
    act: str
    branch: str | None = None
    number: int | None = None
    fork: bool = False
    here: bool = False
    chosen: bool = False
    login: str | None = None
    opened: UUID | None = None


def _why(asked: Asked, stays: bool) -> str | None:
    """Why no other account is needed for the branch asked for, None when one is (module docstring)."""
    if asked.fork or (stays and not asked.here):
        return "fork"
    return "chosen" if asked.act == PULL and asked.chosen else None


def _account(row: tuple[Any, ...], asked: Asked) -> dict[str, Any]:
    """The answer for a listed core repository from the row of `READ`: the account, or why there is none."""
    change = asked.act == CHANGE
    reason = None if change else _why(asked, bool(row[2]))
    if reason is not None:
        return {"writer": None, "reason": reason}
    found, slug = row[5:7] if change else row[3:5]
    if found is None:
        return {"writer": None, "reason": "author" if change else "no_writer"}
    if asked.act == PULL and not (asked.here or row[7]):
        return {"writer": None, "reason": "unknown"}
    return {"writer": {"identity": str(found), "login": f"{slug}[bot]"}}


def device_writer(
    connection: Connection, view: DeviceView, device: UUID, core_org: str | None, repo: str, *, asked: Asked
) -> dict[str, Any]:
    """The answer of the route (module docstring); `repo` is `owner/name` in any case."""
    org = None if core_org is None else view.org(core_org)
    if core_org is None or org is None or not org.wgs:
        return {"writer": None, "reason": "not_core"}
    values = {
        "session": asked.session,
        "device": device,
        "org": core_org,
        "name": repo.lower(),
        "branch": asked.branch,
        "number": asked.number,
        "login": asked.login,
        "opened": asked.opened,
        "app": identity.load().app_id,
    }
    row = connection.execute(READ, values).fetchone()
    if row is None:
        return {"writer": None, "reason": "session"}
    if str(row[0]) != core_org or not row[1]:
        return {"writer": None, "reason": "not_core"}
    return _account(row, asked)
