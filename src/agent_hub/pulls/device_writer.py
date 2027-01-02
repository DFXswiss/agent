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
commit to push, in a fork; `here=1`, the same in the repository itself; `wrote`, with either of them, the ID of the
event that ended that write, a UUIDv7 that names its time (none for a commit to push); `missing=1`, in place of these
three, what the task wrote on another device could not be read; `chosen=1`, the identity was chosen for the operation,
its session, its task or by a default; `named=1`, with it, the operation itself named it (`github_identity`), which also
says where the branch is when nothing else does: in the fork of that account, since an App that writes the repository
never asks; `login`, the acting GitHub account; `opened`, the record the task's own operation on the device opened the
pull request with.

**The answer** is `{writer: {identity, login, installed}, home}` or `{writer: null, reason, home}`. `home` is where the
branch the operation goes on with lives, decided here and nowhere else (`_home`): `repository`, `fork` (that of the
acting account), or null where the hub does not know it, and always null for `change`. The device carries exactly it
out: it never concludes a place from `reason`, and refuses an answer without `home` (Review 2 of #5252). The reasons,
the first that applies:

- `session`: another device's or an unknown session, or one of a workgroup the device is not assigned to;
- `fork`: the branch is in a fork and stays there, so no work is split over two branches - the device made it there;
  or the acting account opened the open pull request with that head from its fork and no task wrote the branch in the
  repository (`hub.core_head_write`), for the task's own pull request (`responsible_task`) the task itself not since
  then; or a new pull request names a head that was deleted in the repository. Another account's pull request comes from
  another fork and decides nothing, also one the task took over; none of them does where the device says `here`; or the
  operation named the account (`named`) and nothing else says where the branch is (`unknown`, `history`);
- `chosen`: a pull request of a chosen account from a branch the hub knows in the repository: GitHub lets it open one,
  nothing needs another account, and the device looks for no fork; and a commit, a push or a new branch of a chosen
  account where `unread` would hold another one. A choice for the session, the task or by a default never says where a
  branch is (Review 2 of #4995), so with `missing` the answer stays `unread` for it as well;
- `author`: no account of the workgroup opened the pull request to change (another person's, the acting account's own
  from its fork, or one neither the hub nor the device knows);
- `no_writer`: the workgroup has no company account that could write the repository. A commit, a push or a new branch
  then has the fork for its `home`, the only place the acting account can write; a new pull request has the repository,
  where the hub knows its head there;
- `unread`: the hub does not know whether one of them could: GitHub never answered what the platform's App reaches, its
  last answer says that none can, but may be older than what holds now: for the repository's account (`_DOUBT`: an
  installation there could not be verified again), or than a delivery that made, renamed or moved it or widened what an
  installation of its account reaches or may do (`_TOLD_SINCE`), or the workgroup may use another App, of whose
  installation the hub keeps nothing;
- `unknown`: nothing the hub keeps says whether the head of a new pull request is in the repository, or, outside the
  core repositories, where the head of the acting account's open pull request is. Only a pull request needs a branch
  that exists; a commit or a push makes it;
- `history`: the device could not read what the task wrote on another device (`missing`) and an account writes the
  repository. The missing write may be newer than all the hub keeps of the branch, also than an open pull request from
  the fork, so neither place is named. Without an account that writes the repository the fork is the only way for a
  commit, a push or a new branch (`no_writer`); the head of a new pull request stays unknown.

With `unread`, `unknown` and `history` the device writes nothing and says so: missing data is a gap to close here,
never a reason to ask GitHub from a device or to fall back to a fork (E-76, E-93).

**Where a branch is** (`_Row`): the hub's hand-off keeps the last delivered push or deletion of every branch of a core
repository (`hub.core_branch_place`, `agent_hub.pulls.handoff`). A write of a task counts until a later deletion, so a
name used again in a fork alone is not taken for the repository's (Review 2 of #4889); so does `here`, by the time
`wrote` names (`_here`). Both are compared with the latest time the branch can have been deleted (`_GONE`): GitHub's
time of the deletion, and for one that names none the time the hub received it; a later push takes nothing from a write
that is later than every deletion (Review 2 of #5282). A write counts with the time it began, not with the hub's word of
it (`_BEGAN`): one the hub heard of only after the deletion proves nothing, and the place is not known. Where the
deliveries do not prove whether a push or a deletion was later, the place is not known, and only a write since the last
possible deletion counts. After a push GitHub lists and the hub never stored (`ghmirror.losses`) neither the kept place
nor a write from before it is known to hold any more, since that push may have deleted this branch. Whether the branch
is there and whether it is still the task's are two questions: a push after the deletion, or after the lost push,
answers only the first, since somebody else may have made the branch again (`_OWNED`). `fork` holds until the task
writes the branch in the repository again (`_forked`). An open pull request from the repository proves its head too.
Outside the core repositories the mirror names the repository of the head of an open pull request
(`hub.gh_pull.head_repository_id`). A deletion delivered before the hub kept them is not known.

**The account**: the platform's own App (`dfx_app.identity`), a company record of the task's organization (ADR-681)
enabled for the session's workgroup (`hub.github_enablement`), where its installation reaches the repository as GitHub
last answered (`hub.installation_reach`), in every repository, coordinated or not, and that very answer said that the
installation may write contents and pull requests there (`writable`, `writes_at`): a branch made there without the
right to open its pull request would be a dead end, so both count for every act. An answer that did not say it, as one a
hub of before kept, leaves it `unread`; one it may only read (`read_only`) counts as none. `installed` is always true;
the hub of #4889 said false where it did not know the installation, and a runner takes no account without it
(`agent_runner.github.branch_home`).
To change a pull request it is exactly the App that opened it (`<slug>[bot]`), whatever other account may write as well,
by the author the hub keeps (`hub.core_pull`, `hub.covered_pull`); until it keeps one, the record `opened` names, by
the same rules of what the workgroup may use.
A record named here is one the task could name itself as `github_identity`: nobody gains a right by it, and who may
merge or change protected paths follows from the task and the paths, never from the account that wrote the branch.

**Statement** (ADR-1191): one, after the device's view, of indexed reads - the session's primary key,
`core_repo_listed_name`, the open pull requests of the repository (`core_pull_open_class`) with their facts by key,
`core_head_write_branch`, one row each of `core_head_write_newest` and `core_head_write_own`, however many writes the
branch has, the branch's row of `hub.core_branch_place` by its key and, for a core repository, the newest
lost push by four entries of `gh_delivery_gap_lost`, the pull request by its number there and in `hub.covered_pull`
(`covered_repo_name`), the open pull requests there (`covered_pull_open`) with the mirror's row by its number,
`github_enablement_wg` with the records by their keys and the organization's row of `hub.installation_reach`. Only for a
repository that row does not call writable it also reads the deliveries stored since that answer, by
`github_delivery_raw_received` and at most `TOLD_MAX`. Nothing is written. The App's identity is read
once, when the hub starts (`APP_ID`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.device.access import DeviceView
from agent_hub.dfx_app import identity
from agent_hub.ghmirror import losses
from agent_hub.pulls.covered.created import UNREAD
from agent_hub.webhooks import deliveries

Connection = psycopg.Connection[Any]
BRANCH, PULL, CHANGE = "branch", "pull", "change"
ACTS = (BRANCH, PULL, CHANGE)
REPOSITORY, FORK = "repository", "fork"
"""The two values of `home`, where a branch lives."""
REASONS = ("session", "fork", "chosen", "author", "no_writer", "unread", "unknown", "history")
APP_ID = identity.load().app_id
"""The platform's own App, read and checked once when the hub starts, never in a request."""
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
_DELETED: LiteralString = (
    "greatest(b.deleted_until, CASE WHEN b.judged_at = b.at OR b.present THEN NULL"
    " WHEN b.present IS NULL THEN greatest(b.pushed_at, b.at) ELSE coalesce(b.pushed_at, b.at) END)"
)
"""The latest time the branch of the place `b` can have been deleted in the repository, also where it is there again. A
row a hub of before the bounds wrote last (`judged_at`, `handoff.PLACE`) adds the time of the newest delivery: where
that hub did not know the order, the later of its two times counts, and of one that is there it kept no deletion. A
bound known before that hub wrote stays one (Review 2 of #5535)."""
_GONE: LiteralString = f"CASE WHEN b.present THEN NULL ELSE {_DELETED} END"
"""`_DELETED` while the branch is not proven to be there."""
_BEGAN: LiteralString = (
    "to_timestamp(('x' || translate(left(h.operation_id::text, 13), '-', ''))::bit(48)::bigint / 1000.0)"
)
"""When the operation of the write `h` began: the time its ID names (a UUIDv7, milliseconds). `h.at` is when the hub
heard of it, which a report held back on a device moves past a deletion the write came before."""
_LOST = f"CASE WHEN r.id IS NOT NULL THEN {losses.newest('r.github_id', "'push'")} END"
"""When GitHub sent the newest push the hub never stored: it may have made or deleted the branch."""
_KEPT: LiteralString = "b.present IS NOT NULL AND coalesce(l.at < b.pushed_at, l.at IS NULL)"
"""Whether the place `b` still holds: by GitHub's own time it is later than the newest lost push. A delivery without
that time can have been received long after it was made, so it says nothing against a lost push before it, whichever of
several came last (Review 2 of #5535)."""
_SINCE: LiteralString = f"GREATEST({_GONE}, CASE WHEN {_KEPT} THEN NULL ELSE l.at END)"
"""Since when a write proves the branch in the repository: its latest possible deletion, or a lost push after the kept
place, whichever is the latest; NULL where none is known. While the place is not proven every lost push counts: the
newest delivery may be a push that says nothing about the time between. By GitHub's time: a deletion delivered late
takes no write away that was made after it. A write in the second of the deletion counts, so a doubt ends in a refusal
of GitHub, never in a fork."""
_OWNED: LiteralString = f"GREATEST({_DELETED}, l.at)"
"""Since when a write proves that the branch in the repository is the task's: the latest possible deletion and the
newest lost push, whatever was pushed there later (Review 2 of #5300). Never before `_SINCE`."""
_NEWEST: LiteralString = (
    f"SELECT {_BEGAN} AS began FROM hub.core_head_write h WHERE h.repo_id = r.id AND h.branch = %(branch)s"
)
_LAST: LiteralString = " ORDER BY h.operation_id DESC LIMIT 1"
"""The write of the branch whose operation began last (`_NEWEST`), one row of an index: where it does not count, no
earlier one does."""
TOLD_MAX = 5000
"""The newest stored deliveries `_TOLD_SINCE` looks through at most, above an hour of them at the highest day's rate
(`agent_hub.webhooks.relay.PASS_LIMIT`), while the hub asks GitHub every 300 seconds."""
RIGHTS = list(deliveries.RIGHTS_GAINED)
NAMES = [*deliveries.NAMES_GAINED, *sorted(f"repository.{way}" for way in deliveries.REPOSITORY_ACTIONS - {"deleted"})]
"""What `_TOLD_SINCE` looks for, as `<event>.<action>`: what widens an installation's rights, and what widens the names
it reaches or gives a repository the name it carries."""
_OWNER: LiteralString = "split_part(%(name)s, '/', 1)"
_DOUBT: LiteralString = (
    f"(i.partial_at = i.read_at AND ({_OWNER} = ANY (i.partial_owners)"
    " OR (%(name)s <> ALL (i.repos) AND coalesce('' = ANY (i.partial_owners), true))))"
)
"""Whether the kept answer `i` may hold an older word of GitHub about the repository: it may lack some of its account,
or know older rights there. Where the answer does not know an account (the empty name, or NULL), that is also every
repository it does not name."""
_TOLD_SINCE: LiteralString = (
    "(SELECT count(*) >= %(most)s OR coalesce(bool_or(d.told = ANY (%(rights)s)), false)"
    " OR (%(name)s <> ALL (i.repos) AND coalesce(bool_or(d.told = ANY (%(names)s)), false))"
    " FROM (SELECT CASE WHEN CASE WHEN x.event = 'repository' THEN x.repository = %(name)s"
    f" ELSE x.owner = {_OWNER} END THEN x.event || '.' || x.action END AS told FROM hub.github_delivery_raw x"
    " WHERE x.received_at > GREATEST(coalesce(i.sure_at, i.read_at), i.ended_at - interval '1 minute')"
    " ORDER BY x.received_at DESC LIMIT %(most)s) d)"
)
"""Whether GitHub told of something the kept answer `i` may not know (`sure_at`: when the oldest check it rests on
asked GitHub), by which an App may write the repository now: an installation of its account gained rights, or, for one
the answer does not name, gained repositories, or the repository got this name. The answer then does not say that none
writes it (Reviews 1 and 2 of #5708). What GitHub said last of the installation's end is such an answer too; `ended_at`
is when that ask ended, so what was told in the minute before it may be later than GitHub's word. Of the stored
deliveries, so it holds from the moment one is accepted, for every process of the hub and however long the next ask
waits (`agent_hub.pulls.linked.Spacing`) or fails. More deliveries than it looks through say nothing either."""
READ = (
    "SELECT s.wg_id,"
    " EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    "  WHERE p.repo_id = r.id AND p.state = 'open' AND p.head = %(branch)s AND f.facts ->> 'fork' = 'true'"
    "  AND lower(p.author) = lower(%(login)s::text)"
    "  AND NOT coalesce(CASE WHEN p.responsible_task = s.task_id THEN t.began > p.created_at"
    "   AND (z.owned IS NULL OR t.began >= z.owned) ELSE n.began IS NOT NULL"
    "   AND (z.owned IS NULL OR n.began >= z.owned) END, false)),"
    " w.id, w.slug, coalesce(i.writes_at = i.read_at AND %(name)s = ANY (i.writable), false),"
    " (w.id IS NOT NULL AND (i.read_at IS NULL OR i.writes_at IS DISTINCT FROM i.read_at"
    "  OR CASE WHEN %(name)s = ANY (i.writable) THEN false"
    "  WHEN %(name)s = ANY (i.repos) AND %(name)s <> ALL (i.read_only) THEN true"
    f"  WHEN {_DOUBT} THEN true ELSE {_TOLD_SINCE} END))"
    f" OR EXISTS (SELECT 1{_ENABLED} AND a.app_id <> %(app)s),"
    f" o.id, o.slug, CASE WHEN {_KEPT} THEN b.present END, z.owned,"
    "  EXISTS (SELECT 1 FROM hub.core_head_write h WHERE h.repo_id = r.id AND h.branch = %(branch)s"
    "   AND (z.since IS NULL OR h.at >= z.since)),"
    " CASE WHEN z.owned IS NULL OR t.began >= z.owned THEN t.began END,"
    " (n.began IS NOT NULL AND (z.since IS NULL OR n.began >= z.since))"
    " OR EXISTS (SELECT 1 FROM hub.core_pull p JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id"
    "  AND f.number = p.number WHERE p.repo_id = r.id AND p.state = 'open' AND p.head = %(branch)s"
    "  AND f.facts ->> 'fork' = 'false'),"
    " CASE WHEN r.id IS NULL AND g.state <> 'retired' THEN (SELECT min(CASE WHEN m.head_repository_id ="
    "  m.repository_id THEN 'repository' WHEN m.head_repository_id IS NOT NULL THEN 'fork' ELSE 'unknown' END)"
    "  FROM hub.covered_pull p LEFT JOIN hub.gh_pull m ON m.repository_id = k.repository_id AND m.owner = k.owner"
    "  AND m.number = p.number WHERE p.repo_id = g.id AND p.state = 'open' AND p.head = %(branch)s"
    "  AND lower(p.author) = lower(%(login)s::text)) END"
    " FROM hub.session s"
    " LEFT JOIN hub.core_repo r ON r.org_id = s.org_id AND r.full_name = %(name)s AND r.unlisted_at IS NULL"
    " LEFT JOIN hub.core_branch_place b ON b.repo_id = r.id AND b.name = %(branch)s"
    f" LEFT JOIN LATERAL (SELECT {_LOST} AS at OFFSET 0) l ON true"
    f" LEFT JOIN LATERAL (SELECT {_SINCE} AS since, {_OWNED} AS owned OFFSET 0) z ON true"
    f" LEFT JOIN LATERAL ({_NEWEST}{_LAST}) n ON true"
    f" LEFT JOIN LATERAL ({_NEWEST} AND h.task_id = s.task_id{_LAST}) t ON true"
    " LEFT JOIN hub.installation_reach i ON i.org_id = s.org_id"
    " LEFT JOIN hub.core_pull q ON q.repo_id = r.id AND q.number = %(number)s"
    " LEFT JOIN hub.covered_repo g ON g.org_id = s.org_id AND g.full_name = %(name)s"
    " LEFT JOIN hub.covered_pull v ON v.repo_id = g.id AND v.number = %(number)s"
    " LEFT JOIN LATERAL (SELECT x.id AS repository_id, x.owner FROM hub.gh_repo x WHERE x.full_name = %(name)s"
    "  AND x.owner = split_part(%(name)s, '/', 1) AND NOT x.deleted ORDER BY x.as_of DESC LIMIT 1) k ON true"
    " LEFT JOIN LATERAL (SELECT coalesce(q.author, nullif(v.author, %(unread)s)) AS author) u ON true"
    f" LEFT JOIN LATERAL (SELECT c.id, a.slug{_ENABLED} AND a.app_id = %(app)s ORDER BY c.id LIMIT 1) w ON true"
    f" LEFT JOIN LATERAL (SELECT c.id, a.slug{_ENABLED} AND CASE WHEN u.author IS NULL THEN c.id = %(opened)s::uuid"
    "  ELSE lower(u.author) = lower(a.slug) || '[bot]' END ORDER BY c.id LIMIT 1) o ON true"
    " WHERE s.id = %(session)s AND s.device_id = %(device)s"
)
"""Everything the answer reads (`_Row`, module docstring). No row for another device's or an unknown session."""


@dataclass(frozen=True)
class _Row:
    """What the hub keeps of the branch and the accounts (`READ`)."""

    wg: UUID
    stays: bool
    """The acting account's open pull request has the branch in its fork."""
    writer: UUID | None
    slug: str | None
    reached: bool
    """The platform's App the workgroup may use, and whether its installation is known to write the repository."""
    unread: bool
    """An App the workgroup may use could write the repository without the hub knowing it."""
    opener: UUID | None
    opener_slug: str | None
    present: bool | None
    """The last delivered push or deletion of the branch in the repository, None without one, after a lost push and
    while the deliveries do not say which of the two was later (`handoff.PLACE`)."""
    owned: datetime | None
    """Since when a write proves that the branch there is the task's (`_OWNED`): it was deleted then, or may have
    been."""
    heard: bool
    """The hub heard of a task's write since the branch was gone (`_SINCE`). Without `written` the write began before,
    and nothing says whether it came before the deletion."""
    own: datetime | None
    """When the newest write of the branch in the repository that counts and is the asking task's own began."""
    written: bool
    """A task's write or an open pull request proves the branch in the repository."""
    outside: str | None
    """Where the head of the acting account's open pull request outside the core repositories is: `repository`, `fork`
    or `unknown`; None without one."""


@dataclass(frozen=True)
class Asked:
    """What the device asks (module docstring)."""

    session: UUID
    act: str
    branch: str | None = None
    number: int | None = None
    fork: bool = False
    here: bool = False
    wrote: UUID | None = None
    missing: bool = False
    chosen: bool = False
    named: bool = False
    login: str | None = None
    opened: UUID | None = None


def _named(identity_id: UUID | None, slug: str | None, home: str | None) -> dict[str, Any]:
    return {"writer": {"identity": str(identity_id), "login": f"{slug}[bot]", "installed": True}, "home": home}


def _here(row: _Row, asked: Asked) -> bool:
    """The task's own write of the branch in the repository counts: the branch was not deleted there since, by the time
    the UUIDv7 `wrote` names (its first 48 bits, milliseconds). Without `wrote` - the commit to push was made for the
    repository, or a runner of before the field - it always does."""
    if not asked.here or asked.wrote is None or row.owned is None:
        return asked.here
    return asked.wrote.int >> 80 >= row.owned.timestamp() * 1000


def _forked(row: _Row, asked: Asked) -> bool:
    """The task's own operations moved the branch in a fork last. A device knows the writes of another one by their
    signed results, and the result of a new branch names no repository, so the hub compares its own record: a write of
    the task in the repository that began after the fork's ended (`wrote`) is the later one. The commit to push, which
    has no `wrote`, stays where it was made."""
    if not asked.fork or asked.wrote is None or row.own is None:
        return asked.fork
    return row.own.timestamp() * 1000 <= asked.wrote.int >> 80


def _place(row: _Row, asked: Asked) -> str | None:
    """Where the branch is by what the hub and the device know of it: in the fork, in the repository - also one a commit
    or a push makes there - or None for the head of a pull request nothing places."""
    here = _here(row, asked)
    there = here or row.written or bool(row.present) or row.outside == "repository"
    gone = asked.act == PULL and row.present is False and not there and not row.heard
    unplaced = not there and (asked.act == PULL or row.outside is not None)
    forked = _forked(row, asked) or (unplaced and asked.named)
    if forked or (not here and (row.stays or row.outside == "fork" or gone)):
        return FORK
    return None if unplaced else REPOSITORY


def _home(row: _Row, asked: Asked) -> tuple[str | None, str | None]:
    """Where the operation finds or makes the branch, None where the hub does not know it, and why no account is named
    to write it, None when one is (module docstring). The one place that decides it."""
    absent = None
    if not row.reached or row.writer is None:
        absent = "unread" if row.unread else "no_writer"
    if asked.missing:  # what the device could not read may be the newest write: nothing else says where the branch is
        place, unknown = FORK if asked.named else None, "history"
    else:
        place, unknown = _place(row, asked), "unknown"
    if place == FORK:
        return FORK, "fork"
    if asked.act == BRANCH and absent == "no_writer":  # the acting account can write only its fork
        return FORK, "no_writer"
    if place is None:
        return None, "unread" if absent == "unread" else unknown
    if asked.act == PULL and (asked.chosen or absent == "no_writer"):  # GitHub lets a reader open it from there
        return REPOSITORY, "chosen" if asked.chosen else "no_writer"
    if absent == "unread":
        return (FORK, "chosen") if asked.chosen else (None, "unread")
    return REPOSITORY, None


def _account(row: _Row, asked: Asked) -> dict[str, Any]:
    """The answer for a session of the device: the account, or why there is none."""
    if asked.act == CHANGE:
        if row.opener is None:
            return {"writer": None, "reason": "author", "home": None}
        return _named(row.opener, row.opener_slug, None)
    home, reason = _home(row, asked)
    return _named(row.writer, row.slug, home) if reason is None else {"writer": None, "reason": reason, "home": home}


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
        "unread": UNREAD,
        "app": APP_ID,
        "most": TOLD_MAX,
        "rights": RIGHTS,
        "names": NAMES,
    }
    found = connection.execute(READ, values).fetchone()
    row = None if found is None else _Row(*found)
    if row is None or not view.reads_wg(row.wg):
        return {"writer": None, "reason": "session", "home": None}
    return _account(row, asked)
