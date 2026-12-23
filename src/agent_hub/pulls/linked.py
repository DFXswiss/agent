"""The linked pull requests of every repository the hub's installation reaches (ADR-1316 decision D-2): the job
`pulls.linked`.

A link is an opaque tag (04-crypto.md section 4.11a), and the conflict watch of ADR-608 assigns only the links of open
tasks, so a pull request whose task was closed before it ended stayed on the workgroup's open list and in every figure
for ever. ADR-1316 D-2 decided that the hub's coordination covers every repository its Apps are installed on and that
the hub stores the repository and the number of every linked pull request in the clear. This module builds the
smallest part of it that ends that: a closed task's link whose pull request ended leaves the open list. Nothing of the
coordination of the core repositories (merge, text rule, Ready, reviews) is extended to other repositories.

**Naming** (`hub.pr_link_pull`, migration `20261222193000_pr_link_pull`): the pull request of a tag of a workgroup
epoch, in the clear - its organization, repository (`owner/name` in lower case) and number:

- `name` with source `device`: a device's involvement row of ADR-650 that carries `pull` (`POST
  /v1/device/pr-involvement`, `agent_hub.contexts.involvement.register`), for a repository of the hub's list of
  `GET /v1/device/core-repos` (`agent_hub.pulls.tasks.device_list`), which names the core repositories and every
  repository the core organization's installation reaches, as this job last kept GitHub's answer in
  `hub.installation_reach` (`keep_installed`: the route answers from the database, E-93; while that answer is stale or
  missing it names the core repositories alone). The hub's list tells a device which pull requests to name (E-76);
  the hub accepts a `pull` of any session of the core organization (`tasks.check_pull`). A tag named already keeps
  its first name (a replay or another row names the same).
- `named_by_member` with source `member` (`POST /v1/workgroups/{wg}/pr-links/pulls`, `wg:write`, the command
  `agent-platform pr name`): a member who opened the workgroup's open links with the workgroup key names their pull
  requests - for the links stored before, and for a wiped task whose device can name nothing any more. Only a tag of a
  link of the workgroup is taken (`no_link` otherwise). A member's name replaces a member's earlier one (it is read
  afresh, and the link's watch row is set back to `checking` without the old pull request's conflict, reason and told
  session, so an end the old name settled no longer counts), never a device's (`kept`); the same name again is
  `unchanged`. A read or a delivery of the old pull request that arrives after the replacement names no row any more
  (they write by repository and number). Every name stored is audited `pr.named
  {epoch}` on the link (actor the user). The request takes the audit lock first, the order of the involvement rows
  (audit lock, then the naming row), so the two never wait for each other in a cycle; the job takes no audit lock.
- The migration names every tag a device's involvement row named for a core repository before (`hub.core_pull_task`
  under the row's own ID, the hub's own record of ADR-1137 section 6).

The hub cannot check a name against the tag (an HMAC under a key it does not hold): like the involvement rows of
ADR-1137 section 6 it takes the word of the device or the member who computed both, and only its own read of GitHub
decides whether the pull request ended.

**The state, read by the hub's synchronizer** (KONZEPT E-88, E-93: no device reads it, no device is asked):

- A pull request of a repository the hub keeps itself (a listed row of `hub.core_repo` of the link's organization)
  takes the reader's state (`hub.core_pull`, ADR-1137) - only while the reader keeps that repository current (the rule
  of the watch's `_PULL_STATE`: no read error or failure, reader `ok`); it is never read here.
- Every other one is read by this job (`read_pass`), only while it matters: its link has no outcome and belongs to a
  closed task, it is not known merged (a stored `merged` whose newest read failed does not count, so it is read again),
  and the watch does not hold it `merged`. Due when never tried or tried `RECHECK_OPEN_S` ago (`RECHECK_CLOSED_S` for
  one known closed, which may be reopened, unless its newest read failed). Per pass at most
  `REPOS_PER_PASS` repositories, each with one GraphQL query of at most `PULLS_PER_QUERY` pull requests (`state`,
  `updatedAt`), with a client of the core organization's installation bound to every repository it reaches
  (`agent_hub.github_access.linked_client_for`) and only while its budget is `ok` (above 1,000 points, the bound
  where the pull reader stretches its reconciliation, ADR-1137 section 3), so it never takes the reader's points. Until
  GitHub has named the installation's repositories once (`Scope.known`) the pass reads and records nothing. A
  repository the installation does not reach is not read: its rows get `not_installed` and stay open. A read GitHub
  refuses or does not answer keeps the stored state and records only its code (`not_found`, `forbidden`, `failed`):
  a failed read is never taken as an end, and while a code is recorded a stored `merged` or `closed` does not count
  either (`_STATE`: the pull request may have been reopened since; a stored `open` still counts, it only opens a
  settled link again), until a read or a delivery answers again. The pass claims what it reads first (`claim`: under
  the transaction lock `LOCK_KEY` their `tried_at` moves, so a second process reads none of them, and the claim leaves
  its own mark, `claim_id`) and holds no connection while GitHub answers. Every stored answer, a read's or a
  delivery's, removes the mark in its own statement, and a failure or a hold writes its code only where its own
  claim's mark is still on the row (`_TRIED`): no clock decides that, so a failure never hides an answer that arrived
  after its claim, and a later claim's mark makes an earlier claim's slow failure write nothing. A hold of the budget
  ends the pass and records `rate_limited` with the time the guard reads again on what it claimed and did not read
  (`hold_reads`); a pass that starts while the budget is held claims the due pull requests only for that. The open
  list shows every such cause with the link, as it shows the cause of a core link whose reader does not keep its
  repository current (`agent_hub.contexts.watch.untold`, reason `reader` with `read`).
- A delivery of `pull_request` (`agent_hub.pulls.handoff`, ADR-2032: the stored delivery carries the fact) writes the
  state of the rows naming that pull request at once (`from_delivery`), without a read.
- Both keep GitHub's `updated_at` (`github_at`): an older read or delivery never replaces a newer state.
- Both write only the rows of the organization they belong to: a read those of the installation's organization, a
  delivery those of the organizations whose installation reaches its repository (`delivery_orgs`,
  `hub.installation_reach`). Another organization's row naming the same repository and number keeps its state, so a
  member there never learns the end of a pull request through an installation that is not its organization's.

**Settling** (`settle`, in the same job, after the read): a link of a closed task without an outcome, whose watch does
not hold it `merged`, takes the state of its named pull request on its watch row (`hub.pr_link_watch`, the state the
open list and every figure read, `agent_hub.contexts.store.OPEN_FILTER`): `merged` or `closed` when it ended, and
`checking` (open again) for a stored `closed` the hub now reads open (a reopened pull request); a stored `merged` is
final. A settled row drops the conflict and the device's earlier `reason` with it. At most `SETTLE_MAX` links per
pass, one statement in a transaction of its own (`_SETTLE`, "Locks" below); the live frame `pr_watch` of each is sent
after the commit (`watch.link_frame`; a crash between the two loses only that frame, the list reads the committed
row). The task stays closed, no outcome is booked (ADR-1153: a merge's obligations are not touched), no device is
told. An open task's links stay the watching device's (ADR-608): this job never writes them.

**Locks** of every path that writes these rows, and why no two of them wait for each other in a cycle. The one order of
every writer of `hub.pr_link_pull`: the audit lock, then a listed core repository's claim lock (`core_pull_claimed`,
migration `20261214231556_core_pull_claimed`), then the naming rows, then the watch rows; a path takes only the locks
it needs, never one of them after a later one:

- the settling (`_SETTLE`): the links (`hub.pr_link`) `FOR KEY SHARE`, then their naming rows (`hub.pr_link_pull`)
  `FOR UPDATE`, then their existing watch rows (`hub.pr_link_watch`) `FOR UPDATE`, then the links without a watch row
  `FOR UPDATE`, each in key order and `SKIP LOCKED`, no audit lock. It updates only the watch rows it locked, and
  inserts a missing one only under its link's `FOR UPDATE` (a transaction that inserted that row and has not committed
  holds the link `FOR KEY SHARE` through the foreign key, so the link is skipped; a row committed meanwhile is not
  overwritten, `ON CONFLICT DO NOTHING`). So it never waits for a row another transaction holds or inserts (a link a
  person changes, a name a member replaces or a watch row a report writes meanwhile is left to the next pass) and is
  part of no cycle; the pull request's state comes from the locked naming row, the watch's from the locked watch row;
- a member's naming (`named_by_member`): the audit lock, then the naming row (on a rename then its watch row,
  `_REOPENED`); no claim lock, no link row;
- a device's involvement row (`agent_hub.contexts.involvement.register`): the audit lock, then for a core repository
  the repository's claim lock (the trigger of its `hub.core_pull_task` insert), then the naming row; no link row;
- a delivery (`agent_hub.pulls.handoff.hand_off`): for a listed core repository its claim lock with the pull request's
  row first (`write_pull`), then the naming rows (`from_delivery`, by repository and number, one statement), never the
  other way round, so it never holds a naming row an involvement report waits for while it waits for the claim lock
  that report holds; it takes no audit lock;
- the job's reads (`claim`, `store_reads`, `hold_reads`): naming rows only, in one statement each, without the audit
  lock; `claim`'s transaction lock `LOCK_KEY` guards only the claim;
- a person's unlink, assignee change or link (`agent_hub.contexts.store`, as on develop): the link `FOR UPDATE`, then
  the audit lock; none of them locks a naming row.

So every path that locks a naming row after another lock took that lock earlier in the one order and locks no link row,
the only paths that lock a link row and then the audit lock lock no naming row, and the one path that locks both never
waits.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID, uuid4

import psycopg

from agent_hub import github_access
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from agent_hub.pulls.tasks import NAMED_RE
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.pulls")
Connection = psycopg.Connection[Any]

PASS_SECONDS = 60.0
"""The period of the job `pulls.linked`."""
RECHECK_OPEN_S = 600
"""A pull request not known to have ended is read again after this many seconds."""
RECHECK_CLOSED_S = 6 * 3600
"""A pull request known closed is read again after this many seconds (it may be reopened)."""
REPOS_PER_PASS = 5
"""The most repositories (one query each) a pass reads."""
PULLS_PER_QUERY = 50
"""The most pull requests one query asks for."""
SETTLE_MAX = 200
"""The most links one pass settles."""
NAMES_MAX = 50
"""The most links one request of a member names (`POST /v1/workgroups/{wg}/pr-links/pulls`): each stored name is
one audit row, so a request stays well within 100 ms (ADR-1191)."""
LOCK_KEY = 1316_0201
"""The transaction lock of a claim (`claim`): one process claims at a time."""
NUMBER_MAX = 2**31 - 1
SOURCES = ("device", "member")
HELD = "rate_limited"
"""The code of a pull request whose read a hold of the budget kept from GitHub (with the time it reads again)."""
READ_ERRORS = ("not_installed", "not_found", "forbidden", "failed", HELD)
HOLDING = frozenset({"throttled", "rate_limited"})
NAMED = "pr.named"
"""The audit action of a member's name of a link (`named_by_member`)."""
_GITHUB_STATES = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}


@dataclass(frozen=True)
class Read:
    """What one read found of one pull request: its state and GitHub's `updated_at`, or the code of the failure."""

    number: int
    state: str | None = None
    github_at: datetime | None = None
    error: str | None = None


# --- naming ---------------------------------------------------------------------------------------------------------


def repo_name(repo: str) -> str | None:
    """`owner/name` in lower case as the hub keeps it, None for a name of another form."""
    found = repo.lower()
    return found if NAMED_RE.fullmatch(found) else None


def name(
    connection: Connection,
    *,
    link: tuple[UUID | str, int, str],
    org_id: UUID | str,
    pull: tuple[str, int],
    source: str,
    by: UUID | str | None,
    now: datetime,
) -> str:
    """Keep the pull request `pull` of the tag `link` (module docstring, "Naming"): `named` when this stored or
    changed it, `unchanged` when it was named so already, `kept` when another name stays (a device's first name, or
    any name a device would replace), `invalid` for a repository of another form."""
    repo = repo_name(pull[0])
    if repo is None or not 1 <= pull[1] <= NUMBER_MAX:
        return "invalid"
    row = (*link, org_id, repo, pull[1], source, by, now)
    if source == "device":
        stored = connection.execute(_INSERT + " ON CONFLICT (wg_id, epoch, tag) DO NOTHING RETURNING 1", row).fetchone()
        found = None if stored is not None else _named(connection, link)
    else:
        found = _named(connection, link, lock=True)
        if found is None:
            connection.execute(_INSERT, row)
        elif found[:2] != (repo, pull[1]) and found[2] == "member":
            # another member's name of the same tag: the new one is read afresh, nothing of the old pull request stays -
            # neither its read nor the end it settled on the link's watch row, which is open again until the new pull
            # request is read (`_REOPENED`)
            connection.execute(
                "UPDATE hub.pr_link_pull SET org_id = %s, repo = %s, number = %s, named_by = %s, named_at = %s,"
                " state = NULL, github_at = NULL, read_at = NULL, read_error = NULL, tried_at = NULL,"
                " read_reset_at = NULL, claim_id = NULL"
                " WHERE wg_id = %s AND epoch = %s AND tag = %s",
                (org_id, repo, pull[1], by, now, *link),
            )
            connection.execute(_REOPENED, link)
            found = None
    if found is None:
        return "named"
    return "unchanged" if found[:2] == (repo, pull[1]) else "kept"


_REOPENED: LiteralString = (
    "UPDATE hub.pr_link_watch SET state = 'checking', conflict_key = NULL, conflict_since = NULL, conflict_at = NULL,"
    " reason = NULL, told_key = NULL, told_at = NULL, told_session_id = NULL, repo_id = NULL, number = NULL,"
    " text_codes = NULL, text_at = NULL WHERE wg_id = %s AND epoch = %s AND tag = %s"
)
"""The link's watch row after a member named another pull request for its tag: open again (`checking`), without
anything of the old pull request - its conflict, reason, told session, the core pull request a report named
(`repo_id`, `number`) and the judgement of its text; the row stays (its times and history with it). Every column it
clears is watched by the row history (migration `20261222193000_pr_link_pull`), so the old values are kept (E-66);
`text_mark` only times the next judgement and stays."""
_INSERT: LiteralString = (
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def _named(connection: Connection, link: tuple[UUID | str, int, str], *, lock: bool = False) -> tuple[Any, ...] | None:
    """`(repo, number, source)` of the tag's name, None without one."""
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            "SELECT repo, number, source FROM hub.pr_link_pull WHERE wg_id = %s AND epoch = %s AND tag = %s"
            + (" FOR UPDATE" if lock else ""),
            link,
        ).fetchone(),
    )


@dataclass(frozen=True)
class Naming:
    """One item of a member's request: the link's key and its pull request in the clear."""

    epoch: int
    tag: str
    repo: str
    number: int


def named_by_member(
    connection: Connection, user: UUID, wg_id: UUID, items: Sequence[Naming], *, now: datetime
) -> dict[str, int]:
    """`POST /v1/workgroups/{wg}/pr-links/pulls` (module docstring, "Naming"; `wg:write` checked by the route): the
    counts `{named, unchanged, kept, no_link}` of the items. The audit lock first, then the naming rows."""
    found = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg_id,)).fetchone()
    if found is None:
        raise HubError("not_found")
    org_id = cast(UUID, found[0])
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    counts = {"named": 0, "unchanged": 0, "kept": 0, "no_link": 0}
    for item in items:
        task = connection.execute(
            "SELECT task_id FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s",
            (wg_id, item.epoch, item.tag),
        ).fetchone()
        if task is None:
            counts["no_link"] += 1
            continue
        result = name(
            connection,
            link=(wg_id, item.epoch, item.tag),
            org_id=org_id,
            pull=(item.repo, item.number),
            source="member",
            by=user,
            now=now,
        )
        if result == "invalid":
            raise HubError("request_invalid", detail={"pointers": ["/items"]})
        counts[result] += 1
        if result == "named":
            append_audit(
                connection,
                AuditRow(
                    at=now,
                    actor_kind="user",
                    actor_id=user,
                    action=NAMED,
                    result="ok",
                    org_id=org_id,
                    wg_id=wg_id,
                    task_id=task[0],
                    target_kind="pr_link",
                    target_id=item.tag,
                    detail={"epoch": item.epoch},
                ),
            )
    return counts


# --- the state from a delivery ------------------------------------------------------------------------------------


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
        # a time at the edge of the range (0001-01-01T00:00:00+05:00) has no UTC value: OverflowError, unreadable
        return found.astimezone(UTC) if found.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


_STORE = (
    "UPDATE hub.pr_link_pull p SET state = k.state, github_at = k.github_at, read_at = %(now)s, read_error = NULL,"
    " read_reset_at = NULL, claim_id = NULL"
    " FROM unnest(%(numbers)s::int[], %(states)s::text[], %(times)s::timestamptz[]) AS k(number, state, github_at)"
    " WHERE p.org_id = ANY(%(orgs)s::uuid[]) AND p.repo = %(repo)s AND p.number = k.number"
    " AND (p.github_at IS NULL OR p.github_at <= k.github_at)"
    " AND (p.state IS DISTINCT FROM k.state OR p.github_at IS DISTINCT FROM k.github_at OR p.read_error IS NOT NULL"
    " OR p.claim_id IS NOT NULL)"
)
"""Write the state of the read or delivered pull requests of one repository on the rows of the organizations the read
or delivery belongs to (the installation's), unless a row holds a newer state already (GitHub's `updated_at`, both
times GitHub's own); the write removes a claim's mark (`claim_id`), so that claim's failure no longer writes
(`_TRIED`). A row whose state is current is not written again, unless a claim's mark is on it: then the answer removes
the mark all the same. Another organization's
row naming the same repository and number keeps its state: its links never learn the end of a pull request through an
installation that is not theirs."""


def from_delivery(
    connection: Connection, orgs: Sequence[UUID | str], full_name: str, payload: Mapping[str, Any], now: datetime
) -> int:
    """Write the state a `pull_request` delivery carries on the rows naming that pull request of the organizations
    `orgs` the delivery belongs to (`delivery_orgs`; module docstring, "The state"), in the hand-off's transaction; the
    number of rows written. A payload without a number, state or `updated_at` writes nothing, nor does a delivery of no
    organization."""
    repo = repo_name(full_name)
    pull = payload.get("pull_request")
    if repo is None or not isinstance(pull, dict) or not orgs:
        return 0
    number, state, updated = pull.get("number"), pull.get("state"), _time(pull.get("updated_at"))
    if type(number) is not int or not 1 <= number <= NUMBER_MAX or state not in ("open", "closed") or updated is None:
        return 0
    if state == "closed" and (pull.get("merged") is True or _time(pull.get("merged_at")) is not None):
        state = "merged"
    found = connection.execute(
        _STORE,
        {
            "orgs": [str(org) for org in orgs],
            "repo": repo,
            "numbers": [number],
            "states": [state],
            "times": [updated],
            "now": now,
        },
    )
    return found.rowcount


# --- the read --------------------------------------------------------------------------------------------------------

_DUE: LiteralString = (
    "SELECT p.repo, array_agg(DISTINCT p.number ORDER BY p.number) FROM hub.pr_link_pull p"
    " JOIN hub.pr_link l ON l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag AND l.outcome IS NULL"
    " JOIN hub.task t ON t.id = l.task_id AND t.state = 'closed'"
    " WHERE p.org_id = %(org)s AND (p.state IS DISTINCT FROM 'merged' OR p.read_error IS NOT NULL)"
    " AND (p.tried_at IS NULL OR p.tried_at <= CASE WHEN p.state = 'closed' AND p.read_error IS NULL"
    " THEN %(closed)s ELSE %(open)s END)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = p.org_id AND r.full_name = p.repo"
    " AND r.unlisted_at IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link_watch w WHERE w.wg_id = p.wg_id AND w.epoch = p.epoch"
    " AND w.tag = p.tag AND w.state = 'merged')"
    " GROUP BY p.repo ORDER BY min(COALESCE(p.tried_at, '-infinity'::timestamptz)), p.repo LIMIT %(repos)s"
)
"""The repositories with due pull requests of the organization (module docstring, "The state"), the longest untried
first, each with the numbers due: a pull request not known merged, or known merged by a state that does not count
while its newest read failed (so such a row heals); a known `closed` one again after `RECHECK_CLOSED_S`, unless its
newest read failed (then after `RECHECK_OPEN_S`, as an open one)."""
_TRIED = (
    "WITH old AS (SELECT wg_id, epoch, tag, read_error, read_reset_at FROM hub.pr_link_pull"
    " WHERE repo = %(repo)s AND number = ANY(%(numbers)s) AND org_id = %(org)s"
    ' ORDER BY wg_id, epoch, tag COLLATE "C" FOR UPDATE)'
    " UPDATE hub.pr_link_pull p SET tried_at = %(now)s, read_error = %(error)s, read_reset_at = %(reset)s,"
    " claim_id = NULL FROM old o"
    " WHERE p.wg_id = o.wg_id AND p.epoch = o.epoch AND p.tag = o.tag"
    " AND (%(error)s::text IS NULL OR p.claim_id = %(mark)s)"
    " RETURNING p.wg_id, p.epoch, p.tag,"
    " o.read_error IS DISTINCT FROM p.read_error OR o.read_reset_at IS DISTINCT FROM p.read_reset_at"
)
"""Mark a read of the numbers tried (`error` null for one that was answered; `reset` the time a held budget reads
again, only with `HELD`): their state stays as it was, but no longer counts while `error` is set (`_STATE`), and the
claim's mark goes (`claim_id`). An answer writes every row of its numbers; a failure or a hold only the rows that
still carry the mark of the claim it belongs to (`mark`, `claim`): a stored answer (`_STORE`, this statement with
`error` null) removed the mark, and a later claim replaced it, so a failure never hides an answer that arrived after
its claim, whatever the clocks of the relay, the pass and the database say. The rows written, and whether their cause
of a failed read appeared, changed or went away (its code or the time a hold reads again; their frame,
`watch.unread_frames` - a read that only repeats the cause sends none)."""


_CLAIMED = (
    "UPDATE hub.pr_link_pull SET tried_at = %(now)s, claim_id = %(mark)s"
    " WHERE repo = %(repo)s AND number = ANY(%(numbers)s) AND org_id = %(org)s"
)
"""Claim the numbers a pass reads: their `tried_at` moves and they carry the claim's mark (`claim_id`, replacing an
earlier claim's); their state and read error stay as they were."""


def claim(connection: Connection, org_id: str, now: datetime, *, mark: UUID) -> list[tuple[str, list[int]]]:
    """The due pull requests of the organization (`due`), claimed for this pass in the caller's transaction: under the
    transaction lock `LOCK_KEY` (another process's claim at the same moment gets nothing) their `tried_at` moves, so no
    other pass reads them again before they are due, and they carry the claim's `mark`, which the read's result names
    (`store_reads`, `hold_reads`); no connection is held while GitHub is read (module docstring)."""
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK_KEY,)).fetchone()
    if locked is None or not locked[0]:
        return []
    work = due(connection, org_id, now)
    for repo, numbers in work:
        connection.execute(_CLAIMED, {"now": now, "mark": mark, "repo": repo, "numbers": numbers, "org": org_id})
    return work


def due(connection: Connection, org_id: str, now: datetime) -> list[tuple[str, list[int]]]:
    """The due pull requests of the organization, by repository (module docstring)."""
    rows = connection.execute(
        _DUE,
        {
            "org": org_id,
            "open": now - timedelta(seconds=RECHECK_OPEN_S),
            "closed": now - timedelta(seconds=RECHECK_CLOSED_S),
            "repos": REPOS_PER_PASS,
        },
    ).fetchall()
    return [(str(row[0]), [int(number) for number in row[1]][:PULLS_PER_QUERY]) for row in rows]


def query(numbers: Sequence[int]) -> str:
    """One GraphQL query of the state of the pull requests `numbers` of one repository (the variables `owner` and
    `name`, so the client's scope sees the repository): one alias per number (`p<number>`), no other field."""
    asked = " ".join(f"p{int(number)}: pullRequest(number: {int(number)}) {{ state updatedAt }}" for number in numbers)
    return (
        "query($owner: String!, $name: String!) { rateLimit { remaining resetAt }"
        f" repository(owner: $owner, name: $name) {{ {asked} }} }}"
    )


def parse(numbers: Sequence[int], data: Mapping[str, Any], issues: Sequence[Any]) -> list[Read]:
    """What a query's answer says of each number: its state, or `not_found` where GitHub names none (a pull request,
    or the repository, GitHub does not find), `failed` for an answer of another form. Never an end without GitHub's
    word for it."""
    repository = data.get("repository")
    missing = {str(step) for issue in issues if issue.type == "NOT_FOUND" for step in issue.path}
    found: list[Read] = []
    for number in numbers:
        alias = f"p{number}"
        item = repository.get(alias) if isinstance(repository, dict) else None
        if not isinstance(item, dict):
            gone = alias in missing or (repository is None and "repository" in missing)
            found.append(Read(number, error="not_found" if gone else "failed"))
            continue
        state, updated = _GITHUB_STATES.get(str(item.get("state"))), _time(item.get("updatedAt"))
        found.append(Read(number, error="failed") if state is None or updated is None else Read(number, state, updated))
    return found


async def read_repo(app: GitHubApp, repo: str, numbers: Sequence[int]) -> list[Read]:
    """Read the state of `numbers` of `repo` in one query (`query`, `parse`); a refusal of the repository is the code
    of every number. A hold of the budget (`throttled`, `rate_limited`) is raised: the pass ends."""
    owner, _, name_ = repo.partition("/")
    try:
        answer = await app.graphql(query(numbers), {"owner": owner, "name": name_})
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        code = error.code if error.code in ("not_found", "forbidden") else "failed"
        return [Read(number, error=code) for number in numbers]
    return parse(numbers, answer.data, answer.issues)


Link = tuple[UUID, int, str]


def _tried(connection: Connection, params: dict[str, Any], causes: list[Link] | None) -> None:
    """`_TRIED` with `params`; the links whose cause of a failed read was or is recorded are added to `causes`."""
    rows = connection.execute(_TRIED, params).fetchall()
    if causes is not None:
        causes.extend((cast(UUID, row[0]), int(row[1]), str(row[2])) for row in rows if row[3])


def store_reads(
    connection: Connection,
    org_id: str,
    repo: str,
    reads: Sequence[Read],
    now: datetime,
    *,
    mark: UUID,
    causes: list[Link] | None = None,
) -> int:
    """Write what a read found (`_STORE` for the answered ones, `_TRIED` for all); the number of rows whose state was
    written. `mark` is the mark of the read's claim (`claim`): a failure writes only where it is still on the row
    (`_TRIED`). `causes` collects the links whose shown cause of a failed read may have changed (`_TRIED`)."""
    answered = [read for read in reads if read.error is None]
    base = {"now": now, "mark": mark, "reset": None, "repo": repo, "org": org_id}
    for code in READ_ERRORS:
        failed = [read.number for read in reads if read.error == code]
        if failed:
            _tried(connection, {**base, "error": code, "numbers": failed}, causes)
    if not answered:
        return 0
    numbers = [read.number for read in answered]
    params = {**base, "error": None, "numbers": numbers}
    _tried(connection, params, causes)
    found = connection.execute(
        _STORE,
        {
            "orgs": [org_id],
            "repo": repo,
            "numbers": numbers,
            "states": [read.state for read in answered],
            "times": [read.github_at for read in answered],
            "now": now,
        },
    )
    return found.rowcount


# --- settling --------------------------------------------------------------------------------------------------------

_PULL: LiteralString = (
    " LEFT JOIN LATERAL (SELECT r.id, r.read_error, r.read_failure, r.reader FROM hub.core_repo r"
    " WHERE r.org_id = {p}.org_id AND r.full_name = {p}.repo AND r.unlisted_at IS NULL LIMIT 1) {cr} ON true"
    " LEFT JOIN hub.core_pull {cp} ON {cp}.repo_id = {cr}.id AND {cp}.number = {p}.number"
    " LEFT JOIN hub.pr_link_watch {w} ON {w}.wg_id = {p}.wg_id AND {w}.epoch = {p}.epoch AND {w}.tag = {p}.tag"
)
"""The joins that give the state of the named pull request `p` (the reader's row `cp` of a listed repository `cr`)
and the link's watch row `w`."""
_STATE: LiteralString = (
    "CASE WHEN {cr}.id IS NULL AND ({p}.read_error IS NULL OR {p}.state = 'open') THEN {p}.state"
    " WHEN {cr}.id IS NOT NULL"
    " AND {cr}.read_error IS NULL AND {cr}.read_failure IS NULL AND {cr}.reader = 'ok' THEN {cp}.state END"
)
"""The state of the named pull request: the hub's own read while its newest read did not fail (a stored state is no
state once a read after it failed or was held: the pull request may have been reopened meanwhile), or the reader's for
a repository the hub keeps current - the same rule for both. A stored `open` counts also after a failed read: it only
opens a settled link again (`checking`), never ends one, so a failure never hides that newer answer."""
_CHANGES: LiteralString = (
    "(({s}) IN ('merged', 'closed') AND {w}.state IS DISTINCT FROM ({s})) OR (({s}) = 'open' AND {w}.state = 'closed')"
)
"""Whether the watch row `w` takes another state from the named pull request's state `s`."""


def _settle_sql() -> LiteralString:
    """`_SETTLE` from its parts (each alias set once)."""
    first = {"p": "p0", "cr": "cr0", "cp": "cp0", "w": "w0"}
    second = {"p": "p", "cr": "cr", "cp": "cp", "w": "w"}
    state0, state1 = _STATE.format(**first), _STATE.format(**second)
    return (
        # 1. the links, `FOR KEY SHARE` in key order without waiting (a link a person changes is left to the next pass)
        "WITH links AS (SELECT l.wg_id, l.epoch, l.tag FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
        " JOIN hub.pr_link_pull p0 ON p0.wg_id = l.wg_id AND p0.epoch = l.epoch AND p0.tag = l.tag"
        + _PULL.format(**first)
        + " WHERE t.state = 'closed' AND l.outcome IS NULL AND w0.state IS DISTINCT FROM 'merged' AND ("
        + _CHANGES.format(s=state0, w="w0")
        + ') ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" LIMIT %(max)s FOR KEY SHARE OF l SKIP LOCKED),'
        # 2. their naming rows, `FOR UPDATE` in key order without waiting (a member's rename is left to the next pass);
        # the state is taken from the locked row, so a rename committed meanwhile is read in its new, unread form
        " named AS MATERIALIZED (SELECT p.wg_id, p.epoch, p.tag, "
        + state1
        + " AS pull, w.tag IS NULL AS missing FROM links k"
        " JOIN hub.pr_link_pull p ON p.wg_id = k.wg_id AND p.epoch = k.epoch AND p.tag = k.tag"
        + _PULL.format(**second)
        + ' ORDER BY p.wg_id, p.epoch, p.tag COLLATE "C" FOR UPDATE OF p SKIP LOCKED),'
        # 3. their existing watch rows, `FOR UPDATE` in key order without waiting (one a device's report holds is left
        # to the next pass); the state is read under that lock
        " watched AS MATERIALIZED (SELECT w.wg_id, w.epoch, w.tag, w.state FROM hub.pr_link_watch w"
        " JOIN named n ON n.wg_id = w.wg_id AND n.epoch = w.epoch AND n.tag = w.tag"
        ' ORDER BY w.wg_id, w.epoch, w.tag COLLATE "C" FOR UPDATE OF w SKIP LOCKED),'
        # 4. the links without a watch row, `FOR UPDATE` in key order without waiting: a transaction that inserted
        # their watch row and has not committed holds the link `FOR KEY SHARE` (the foreign key), so it is left to the
        # next pass, and no other insert can start before this one commits
        " fresh AS MATERIALIZED (SELECT l.wg_id, l.epoch, l.tag FROM hub.pr_link l"
        " JOIN named n ON n.wg_id = l.wg_id AND n.epoch = l.epoch AND n.tag = l.tag"
        " WHERE n.missing AND n.pull IN ('merged', 'closed')"
        ' ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" FOR UPDATE OF l SKIP LOCKED),'
        # 5. the writes: the locked watch rows by their locked state, a missing one inserted (a row committed since
        # the statement began is left to the next pass)
        " updated AS (UPDATE hub.pr_link_watch w SET state = d.state, checked_at = %(now)s, conflict_key = NULL,"
        " conflict_since = NULL, reason = NULL FROM (SELECT v.wg_id, v.epoch, v.tag,"
        " CASE WHEN n.pull = 'open' THEN 'checking' ELSE n.pull END AS state FROM watched v"
        " JOIN named n ON n.wg_id = v.wg_id AND n.epoch = v.epoch AND n.tag = v.tag"
        " WHERE v.state IS DISTINCT FROM 'merged' AND ((n.pull IN ('merged', 'closed') AND v.state IS DISTINCT FROM"
        " n.pull) OR (n.pull = 'open' AND v.state = 'closed'))) d"
        " WHERE w.wg_id = d.wg_id AND w.epoch = d.epoch AND w.tag = d.tag"
        " RETURNING w.wg_id, w.epoch, w.tag, w.state),"
        " inserted AS (INSERT INTO hub.pr_link_watch AS w (wg_id, epoch, tag, state, checked_at, polled_at)"
        " SELECT n.wg_id, n.epoch, n.tag, n.pull, %(now)s, %(now)s FROM named n"
        " JOIN fresh f ON f.wg_id = n.wg_id AND f.epoch = n.epoch AND f.tag = n.tag"
        ' ORDER BY n.wg_id, n.epoch, n.tag COLLATE "C" ON CONFLICT (wg_id, epoch, tag) DO NOTHING'
        " RETURNING w.wg_id, w.epoch, w.tag, w.state)"
        " SELECT wg_id, epoch, tag, state FROM updated UNION ALL SELECT wg_id, epoch, tag, state FROM inserted"
    )


_SETTLE: LiteralString = _settle_sql()
"""Settle the links of closed tasks by the state of their named pull request (module docstring, "Settling"): the
reader's for a repository the hub keeps current, the hub's own read for every other one; at most `SETTLE_MAX`. Its
locks (module docstring, "Locks"): the links `FOR KEY SHARE`, their naming rows `FOR UPDATE`, their existing watch rows
`FOR UPDATE`, the links without a watch row `FOR UPDATE`, each in key order and `SKIP LOCKED`; it updates only the watch
rows it locked and inserts a missing one only under its link's lock, so it never waits for a row another transaction
holds or inserts."""


def settle(connection: Connection, now: datetime) -> list[tuple[UUID, int, str, str]]:
    """One settling statement (module docstring, "Settling"); the links written with their new state."""
    rows = connection.execute(_SETTLE, {"now": now, "max": SETTLE_MAX}).fetchall()
    return [(cast(UUID, row[0]), int(row[1]), str(row[2]), str(row[3])) for row in rows]


def frames(
    connection: Connection, settled: Sequence[tuple[UUID, int, str, str]], effects: Effects, now: datetime
) -> None:
    """Queue the `pr_watch` frame of every settled link (`watch.link_frame`) without `untold`. A link settled `merged`
    or `closed` shows none (`watch._UNREAD` leaves such watch rows out). A link set `checking` again was settled by a
    stored `open`, which an answer wrote and so cleared the cause of a failed read; should a cause be recorded on it
    since, the list shows it (`watch.untold`) and the next change of the cause is framed (`watch.unread_frames`)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pulls area

    wgs = sorted({row[0] for row in settled})
    orgs = dict(connection.execute("SELECT id, org_id FROM hub.wg WHERE id = ANY(%s)", (wgs,)).fetchall())
    for wg_id, epoch, tag, _state in settled:
        if wg_id not in orgs:  # the workgroup went after the settling committed: no frame of it, the others go
            continue
        watch.link_frame(connection, effects, orgs[wg_id], (str(wg_id), epoch, tag), now=now, shown=None)


# --- the job ---------------------------------------------------------------------------------------------------------


@dataclass
class _State:
    """The read client and the event loop of this hub process (the client's token and lock belong to one loop)."""

    app: GitHubApp | None = None
    scope: github_access.Scope | None = None
    made: bool = False
    kept: tuple[int, int] = (0, 0)
    """The scope's `(answers, failures)` last kept in `hub.installation_reach` (`keep_installed`)."""
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)


STATE = _State()


def app_of(context: Any) -> GitHubApp | None:
    """The read client of this process (`github_access.linked_client_for`), made once; while the one App's key has not
    arrived there is none yet, and the next pass asks again (as `agent_hub.glance.check.app_of`)."""
    if not STATE.made or (STATE.app is None and getattr(context.config, "dfx_app", None) is not None):
        STATE.app = github_access.linked_client_for(context.config)
        STATE.scope = github_access.scope_of(context)
        STATE.made = True
    return STATE.app


def _spare(app: GitHubApp, now: datetime) -> bool:
    """Whether the budget has room for this job: only while the guard is `ok` (module docstring)."""
    return app.guard.state(now.timestamp()) == "ok"


_ANSWERED: LiteralString = (
    "INSERT INTO hub.installation_reach AS r (org_id, repos, read_at, failed_at) VALUES (%s, %s, %s, %s)"
    " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos, read_at = EXCLUDED.read_at,"
    " failed_at = EXCLUDED.failed_at"
)
_FAILED: LiteralString = (
    "INSERT INTO hub.installation_reach AS r (org_id, repos, read_at, failed_at) VALUES (%s, '{}', NULL, %s)"
    " ON CONFLICT (org_id) DO UPDATE SET failed_at = EXCLUDED.failed_at"
)


def _on(seconds: float | None) -> datetime | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC)


def keep_installed(connection: Connection, scope: github_access.Scope) -> None:
    """Keep what the installation reaches as GitHub last answered in `hub.installation_reach` (migration
    `20261222193000_pr_link_pull`), the table `GET /v1/device/core-repos` answers from (KONZEPT E-93: the API answers
    from the database, only the synchronizer asks GitHub): a new answer replaces the list and its time, a failed ask
    records only its time and keeps the last answer. The times are those of GitHub's answer and of the failed ask
    (`Scope.answered_on`, `Scope.failed_on`), never the time of the pass that keeps them, so an answer kept late is no
    fresher than it is, and a failed ask after an answer this pass keeps too stays recorded."""
    if scope.answers > STATE.kept[0]:
        connection.execute(
            _ANSWERED, (scope.org_id, sorted(scope.installed), _on(scope.answered_on), _on(scope.failed_on))
        )
    else:  # the caller keeps only what changed: no new answer, so a new failed ask
        connection.execute(_FAILED, (scope.org_id, _on(scope.failed_on)))


def delivery_orgs(connection: Connection, repo: str) -> list[UUID]:
    """The organizations a delivery of `repo` belongs to: those whose installation reached it at GitHub's last answer
    (`hub.installation_reach`); a delivery's state is written only on their naming rows (`from_delivery`)."""
    rows = connection.execute(
        "SELECT org_id FROM hub.installation_reach WHERE %s = ANY(repos) ORDER BY org_id", (repo,)
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def hold_reads(
    connection: Connection,
    org_id: str,
    work: Sequence[tuple[str, list[int]]],
    app: GitHubApp,
    now: datetime,
    *,
    mark: UUID,
    causes: list[Link] | None = None,
) -> None:
    """Record on the claimed pull requests `work` that a hold of the budget kept their read from GitHub (`HELD`, with
    the time the guard reads again): their state stays and no longer counts (`_STATE`), and the cause is shown with the
    link (`watch.untold`) until a read or a delivery answers; only a row that still carries the claim's `mark` is
    written, so a row answered after the claim keeps its answer (`_TRIED`). `causes` collects the links whose shown
    cause may have changed."""
    until = app.guard.paused_until(now.timestamp())
    reset = None if until is None else datetime.fromtimestamp(until, UTC)
    for repo, numbers in work:
        params = {"now": now, "mark": mark, "error": HELD, "reset": reset}
        _tried(connection, {**params, "repo": repo, "numbers": numbers, "org": org_id}, causes)


def read_pass(
    context: Any, app: GitHubApp | None, scope: github_access.Scope | None, causes: list[Link] | None = None
) -> int:
    """Read the due pull requests (module docstring, "The state"); the number of rows whose state was written.
    `causes` collects the links whose shown cause of a failed read may have changed (their frames, `run_pass`)."""
    now, mark = context.clock(), uuid4()
    if app is None or scope is None:
        return 0
    if not _spare(app, now):
        if scope.known:  # the due pull requests wait for the budget: their cause is shown, not an old state
            with transaction(context.pool) as connection:
                work = claim(connection, scope.org_id, now, mark=mark)
                hold_reads(connection, scope.org_id, work, app, now, mark=mark, causes=causes)
        return 0
    scope.refresh_installed()  # GitHub's word on the installation, outside every transaction (ADR-1778)
    if (scope.answers, scope.failures) != STATE.kept:
        with transaction(context.pool) as connection:
            keep_installed(connection, scope)
        STATE.kept = (scope.answers, scope.failures)
    if not scope.known:
        return 0  # before GitHub has answered once no repository is known to be out of reach
    with transaction(context.pool) as connection:
        work = claim(connection, scope.org_id, now, mark=mark)
    written = 0
    for index, (repo, numbers) in enumerate(work):
        if not scope.reaches(repo):
            reads = [Read(number, error="not_installed") for number in numbers]
        elif not _spare(app, context.clock()):
            reads = None
        else:
            try:
                reads = STATE.loop.run_until_complete(read_repo(app, repo, numbers))
            except GitHubAppError:
                LOG.info("pulls.linked held by the rate guard of the GitHub App")
                reads = None
        with transaction(context.pool) as connection:
            if reads is None:  # held: this repository and the rest of the claim wait for the budget
                hold_reads(connection, scope.org_id, work[index:], app, context.clock(), mark=mark, causes=causes)
                break
            written += store_reads(connection, scope.org_id, repo, reads, context.clock(), mark=mark, causes=causes)
    return written


def run_pass(context: Any) -> int:
    """One pass: the read, then the settling and its frames, then the frames of every link whose shown cause of a
    failed read appeared, changed or went away with this pass's reads (`watch.unread_frames`: each such closed task's
    link past the bound and not settled, all of them, none dropped); the number of links settled. A cause that appears
    only as the bound passes is framed and audited by the bound's pass (`contexts.pr_watch_untold`), as a core
    link's."""
    causes: list[Link] = []
    read_pass(context, app_of(context), STATE.scope, causes)
    now = context.clock()
    with transaction(context.pool) as connection:
        settled = settle(connection, now)
    effects = Effects()
    ended = {(row[0], row[1], row[2]) for row in settled}
    changed = sorted({link for link in causes if link not in ended}, key=lambda link: (str(link[0]), link[1], link[2]))
    if settled or changed:
        from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pulls area

        with context.pool.connection() as connection:
            frames(connection, settled, effects, now)
            watch.unread_frames(connection, effects, changed, now=now)
        effects.flush()
    if settled:
        LOG.info("pulls.linked settled=%d", len(settled))
    return len(settled)


def run_job(context: Any) -> int:
    """The job `pulls.linked`: one pass (`run_pass`). It holds no connection across the pass: the reads are claimed
    (`claim`), and two settling passes never write one link twice (`_SETTLE`)."""
    return run_pass(context)
