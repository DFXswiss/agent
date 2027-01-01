"""`GET /v1/device/core-writer/{owner}/{name}?session=<id>&act=<act>`: the company account that writes a repository in
place of an account that may only read it (HOT-33 addendum of 2026-12-31, points 11 to 16).

The platform starts no light checks for a pull request from a fork, so its heavy runs stay refused and the hub never
merges it. A branch and a pull request of a task therefore belong in the repository itself. A device whose resolved
GitHub identity may only read the repository asks here before it takes the way through a fork; the hub decides from its
database alone which account writes and whether the branch stays in a fork, and the device carries the answer out
(E-76, ADR-820). The hub makes no GitHub request for it (E-93).

**What is asked** (`Asked`):

- `act=branch`: the next write of the branch `branch` (a commit or a push), or without `branch` a new branch;
- `act=pull`: a new pull request with the head `branch`;
- `act=change`: a change of the pull request `number` that GitHub leaves to its author and to writers (title, text,
  draft, state).

The rest are facts of the device, not decisions: `fork=1`, the task's own operations wrote the branch last, or made the
commit to push, in a fork; `here=1`, the same in the repository itself, or the branch was found there after the answer
`unknown`; `chosen=1`, the identity was chosen for the operation, its session, its task or by a default; `login`, the
acting GitHub account; `opened`, the record the task's own operation on the device opened the pull request with;
`passed`, the record named last, whose installation does not write the repository.

**The answer** is `{writer: {identity, login, installed}}` or `{writer: null, reason}`, the first that applies:

- `session`: another device's or an unknown session, or one of a workgroup the device is not assigned to;
- `fork`: the branch is in a fork and stays there, so no work is split over two branches - the device made it there, or
  the acting account opened the open pull request with that head from its fork and no task wrote the branch in the
  repository (`hub.core_head_write`), for the task's own pull request (`responsible_task`) the task itself not since
  then. Another account's pull request comes from another fork and decides nothing, also one the task took over;
  neither does any of them where the device says `here`;
- `chosen`: a pull request of a chosen account from a branch of the repository: GitHub lets it open one, nothing needs
  another account;
- `author`: no account of the workgroup opened the pull request to change (another person's, the acting account's own
  from its fork, or one neither the hub nor the device knows);
- `no_writer`: the workgroup has no company account left that could write the repository;
- `unknown`: a pull request whose head nobody is known to have written in the repository - no device fact, no write
  of a task and no open pull request from there. A person may have pushed it into the repository or into the acting
  account's fork alone: the device takes the way of the acting account, or asks again with `here` where it finds the
  branch in the repository. Only a pull request needs a branch that exists; a commit or a push makes it. So for these
  the answer is `unknown` only outside the core repositories, where the acting account opened the open pull request
  with that head: the hub keeps it (`hub.covered_pull`), but not whether it comes from a fork. The rows of a retired
  repository are read no more and do not count.

**The account**: a company record of the task's organization with a GitHub App (ADR-681), enabled for the session's
workgroup (`hub.github_enablement`), in every repository, coordinated or not. To write a branch it is first the
platform's own App (`dfx_app.identity`) where its installation reaches the repository as GitHub last answered
(`hub.installation_reach`): `installed` true. The hub keeps no such answer of any other App, nor of another
organization's installation: it then names the records one after the other by their ID with `installed` false. The
device looks whether exactly that App may write the repository, as it does before every write with an App, and asks
again with `passed` when it may not.
To change a pull request it is exactly the App that opened it (`<slug>[bot]`), whatever other account may write as well,
by the author the hub keeps (`hub.core_pull`, `hub.covered_pull`); until it keeps one, the record `opened` names, by
the same rules of what the workgroup may use.
A record named here is one the task could name itself as `github_identity`: nobody gains a right by it, and who may
merge or change protected paths follows from the task and the paths, never from the account that wrote the branch.

**Statement** (ADR-1191): one, after the device's view, of indexed reads - the session's primary key,
`core_repo_listed_name`, the open pull requests of the repository (`core_pull_open_class`) with their facts by key,
`core_head_write_branch`, the pull request by its number there and in `hub.covered_pull` (`covered_repo_name`),
the open pull requests there (`covered_pull_open`),
`github_enablement_wg` with the records by their keys and the organization's row of `hub.installation_reach`.
Nothing is written.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.device.access import DeviceView
from agent_hub.dfx_app import identity
from agent_hub.pulls.covered.created import UNREAD

Connection = psycopg.Connection[Any]
BRANCH, PULL, CHANGE = "branch", "pull", "change"
ACTS = (BRANCH, PULL, CHANGE)
REASONS = ("session", "fork", "chosen", "author", "no_writer", "unknown")
LOGIN_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
BRANCH_MAX = 255
"""The longest branch name in characters, above the 200 an operation takes (`contracts/ops/rules.json#/branch`): every
branch an operation writes can be asked for, also one whose letters take several bytes."""
_ENABLED: LiteralString = (
    " FROM hub.github_enablement e"
    " JOIN hub.credential c ON c.id = e.identity_id AND c.kind = 'github' AND c.owner_kind = 'org'"
    " JOIN hub.github_app a ON a.identity_id = c.id"
    " WHERE e.wg_id = s.wg_id AND c.owner_id = s.org_id"
)
"""The company records with a GitHub App the session's workgroup may use."""
READ: LiteralString = (
    "SELECT s.wg_id,"
    " EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    "  WHERE p.repo_id = r.id AND p.state = 'open' AND p.head = %(branch)s AND f.facts ->> 'fork' = 'true'"
    "  AND lower(p.author) = lower(%(login)s::text)"
    "  AND NOT EXISTS (SELECT 1 FROM hub.core_head_write h WHERE h.repo_id = r.id AND h.branch = p.head"
    "   AND (p.responsible_task IS DISTINCT FROM s.task_id OR (h.task_id = s.task_id AND h.at > p.created_at)))),"
    " w.id, w.slug, w.installed, o.id, o.slug,"
    " EXISTS (SELECT 1 FROM hub.core_head_write h WHERE h.repo_id = r.id AND h.branch = %(branch)s)"
    " OR EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id"
    "  AND f.number = p.number WHERE p.repo_id = r.id AND p.state = 'open' AND p.head = %(branch)s"
    "  AND f.facts ->> 'fork' = 'false'),"
    " r.id IS NULL AND g.state <> 'retired' AND EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.repo_id = g.id"
    "  AND p.state = 'open' AND p.head = %(branch)s AND lower(p.author) = lower(%(login)s::text))"
    " FROM hub.session s"
    " LEFT JOIN hub.core_repo r ON r.org_id = s.org_id AND r.full_name = %(name)s AND r.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull q ON q.repo_id = r.id AND q.number = %(number)s"
    " LEFT JOIN hub.covered_repo g ON g.org_id = s.org_id AND g.full_name = %(name)s"
    " LEFT JOIN hub.covered_pull v ON v.repo_id = g.id AND v.number = %(number)s"
    " LEFT JOIN LATERAL (SELECT coalesce(q.author, nullif(v.author, %(unread)s)) AS author) k ON true"
    " LEFT JOIN LATERAL (SELECT c.id, a.slug, a.app_id = %(app)s AND EXISTS (SELECT 1 FROM hub.installation_reach i"
    f"  WHERE i.org_id = s.org_id AND %(name)s = ANY (i.repos)) AS installed{_ENABLED}"
    "  AND (%(passed)s::uuid IS NULL OR c.id > %(passed)s::uuid) ORDER BY installed DESC, c.id LIMIT 1) w ON true"
    f" LEFT JOIN LATERAL (SELECT c.id, a.slug{_ENABLED} AND CASE WHEN k.author IS NULL THEN c.id = %(opened)s::uuid"
    "  ELSE lower(k.author) = lower(a.slug) || '[bot]' END ORDER BY c.id LIMIT 1) o ON true"
    " WHERE s.id = %(session)s AND s.device_id = %(device)s"
)
"""Everything the answer reads (module docstring): the workgroup of the session on the asking device, whether the branch
stays in a fork, the record that writes and whether its installation is known to reach the repository, the record that
opened the pull request, whether the branch is known to be in the repository and whether the acting account has an open
pull request with that head outside the core repositories. No row for another device's or an
unknown session."""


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
    passed: UUID | None = None


def _why(asked: Asked, stays: bool) -> str | None:
    """Why no other account is needed for the branch asked for, None when one is (module docstring)."""
    if asked.fork or (stays and not asked.here):
        return "fork"
    return "chosen" if asked.act == PULL and asked.chosen else None


def _named(identity_id: UUID, slug: str, installed: bool) -> dict[str, Any]:
    return {"writer": {"identity": str(identity_id), "login": f"{slug}[bot]", "installed": installed}}


def _account(row: tuple[Any, ...], asked: Asked) -> dict[str, Any]:
    """The answer for a session of the device from the row of `READ`: the account, or why there is none."""
    _wg, stays, writer, slug, installed, opener, opener_slug, known, outside = row
    if asked.act == CHANGE:
        # the App opened the pull request there, so its installation reaches the repository
        return {"writer": None, "reason": "author"} if opener is None else _named(opener, opener_slug, True)
    reason = _why(asked, bool(stays))
    if reason is None and writer is None:
        reason = "no_writer"
    if reason is None and (asked.act == PULL or outside) and not (asked.here or known):
        reason = "unknown"
    return _named(writer, slug, bool(installed)) if reason is None else {"writer": None, "reason": reason}


def device_writer(connection: Connection, view: DeviceView, device: UUID, repo: str, *, asked: Asked) -> dict[str, Any]:
    """The answer of the route (module docstring); `repo` is `owner/name` in any case."""
    values = {
        "session": asked.session,
        "device": device,
        "name": repo.lower(),
        "branch": asked.branch,
        "number": asked.number,
        "login": asked.login,
        "opened": asked.opened,
        "passed": asked.passed,
        "unread": UNREAD,
        "app": identity.load().app_id,
    }
    row = connection.execute(READ, values).fetchone()
    if row is None or not view.reads_wg(row[0]):
        return {"writer": None, "reason": "session"}
    return _account(row, asked)
