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
  {epoch}` on the link (actor the user). The request locks its links first, then takes the audit lock and the names
  lock before its naming rows, in the one order of "Locks" below; the job takes no audit lock.
- The migration names every tag a device's involvement row named for a core repository before (`hub.core_pull_task`
  under the row's own ID, the hub's own record of ADR-1137 section 6).

The hub cannot check a name against the tag (an HMAC under a key it does not hold): like the involvement rows of
ADR-1137 section 6 it takes the word of the device or the member who computed both, and only its own read of GitHub
decides whether the pull request ended.

**A group marked same** (`spread`, at the start of every pass): the links of one pull request under several key epochs
that the hub holds marked same (`agent_hub.contexts.same`, the marks of a device's `aliases` or of `pr same`) are one
pull request, and the open list shows only the link that counts for it. So a name of one of them is the name of all:
each unnamed link of a closed task without an outcome takes the name of the other links of its group, where those all
name one pull request of one organization (the first name stored gives its source and namer, so a member may name it
otherwise as before, a device's stays). Only links of the same workgroup, only a group the hub itself holds marked, and
never over a stored name: a link named already keeps its name, and a group whose names differ gives none, nor does one
with a link the hub's own records tie to another pull request than the name says (`held.TIED`). Whichever
comes first, the name or the mark (`pr name` before `pr same`, or a device's `pull` with `aliases`), the next pass names
the rest, then reads and settles them with the named link, so one run of `pr name` ends the whole pull request. A name
taken so is not audited: the name it repeats and the mark were. A member's later other name of one link of a group is
not taken by the others (the names differ then); `pr name` names each link it opens. It takes the ends the old name put
on the others back, though (`_TAKEN_BACK`): a link without a tie, without a name or named as the old one, whose watch
row keeps the end the hub holds of the old pull request, is `checking` again. An end on a row another transaction holds
at that moment is taken back by the next pass of `contexts.link_states` (`LEFT`, `take_back`).

**Which pull request a group is** (`_GROUPS_OWN`, the rule of `agent_hub.contexts.linkstates`): the one the hub's own
records tie its links to, and only where none is tied the one their names say. `settle` stores the state of a named pull
request only on a link whose name says that one; where two ties, or without a tie two names, contradict each other, it
stores none. A link that is marked with no other one is a group of its own, so a wrong name of a tied link settles
nothing either. The ties are those of the statement's snapshot.

**The state, read by the hub's synchronizer** (KONZEPT E-88, E-93: no device reads it, no device is asked):

- A pull request the hub's reader holds (a `hub.core_pull` row of a listed `hub.core_repo` of the link's organization)
  takes the reader's state (ADR-1137) while the reader keeps that repository current (the rule of the watch's
  `_PULL_STATE`: no read error or failure, reader `ok`); it is not read here then. The reader keeps only the pull
  requests it saw open, so one of a core repository that ended before, or one whose reader is not current, is read
  here like any other. A state of the job's own that is older than the listed row (`updated_at`) settles nothing, also
  while the reader is not current (`_STATE`).
- Every other one is read by this job (`read_pass`), only while it matters: its link has no outcome and belongs to a
  closed task that no open task watches (an adopted link is the watching device's, ADR-608: `watch.WATCHER`), it is
  not known merged (a stored `merged` whose newest read failed does not count, so it is read again), and the watch does
  not hold it `merged`. Due when never tried or tried `RECHECK_OPEN_S` ago (`RECHECK_CLOSED_S` for
  one known closed, which may be reopened, unless its newest read failed). Per pass at most
  `REPOS_PER_PASS` repositories, each with one GraphQL query of at most `PULLS_PER_QUERY` pull requests (`state`,
  `updatedAt`), with a client of the core organization's installation bound to every repository it reaches
  (`agent_hub.github_access.linked_client_for`) and only while its budget is `ok` (above 1,000 points, the bound
  where the pull reader stretches its reconciliation, ADR-1137 section 3), so it never takes the reader's points. The
  pass claims what it reads first (`claim`, under the transaction lock `LOCK_KEY`) and holds no connection while GitHub
  answers. A `pull_request` delivery (`agent_hub.pulls.handoff`, ADR-2032) writes the state at once (`from_delivery`).
- Every named pull request the hub cannot read has a visible cause (`read_error`), never an end: the code of the App
  client's error as the reader records it (`agent_hub.pulls.metrics.FAILURE_CODES`: `not_found`, `forbidden`,
  `unavailable`, `timeout`, ...; `invalid_answer` also for an answer of another form), `rate_limited` while the budget
  holds it (with the time it reads again), and without a request to GitHub (`unreadable`, at most `UNREAD_MAX` rows a
  pass for every other organization's rows and at most `UNREAD_MAX` more for the job's own, the rest due in the next
  pass) `not_installed` for a repository the installation does not reach and for every other organization's row,
  `not_configured` for the job's own while it has no App, and `failed` before GitHub has named the installation's
  repositories once (no answer yet). While a
  code is recorded a stored `merged` or `closed` does not count (`_STATE`; a stored `open` still does, it only opens a
  settled link again); an accepted answer clears it. The open list shows it with the link as a core link's reader
  cause (`agent_hub.contexts.watch.untold`, reason `reader` with `read`).

The writers of `hub.pr_link_pull` and `hub.installation_reach` (state: `state`, `github_at`, `read_at`; cause:
`read_error`, `read_reset_at`; mark: `claim_id`; a frame is a `pr_watch` frame sent after the commit, "cause" one of a
link whose cause appeared, changed or went away, `cause_frames`; the locks are listed below):

| Writer | Writes | Clears | Needs | Frame |
| --- | --- | --- | --- | --- |
| migration backfill | a core tag's name, once | - | no name yet | none |
| `name`, device | a new tag's name | - | no name yet | none |
| `name`, member's first name | a new tag's name | - | no name yet | none |
| `name`, member's other number | the name | state, cause, mark, `tried_at`; watch | a member's name | link |
| - its `_TAKEN_BACK` | no naming row: other watch rows | the old name's end | no tie, no other name | link |
| `spread` | a group's name of a link | - | no name yet, one name in the group, no other tie | none |
| `claim` | `tried_at`, mark | an earlier mark | due, `LOCK_KEY` | none |
| `store_reads`, answer | state | cause, mark | none stored, newer, or equal and its mark | cause |
| `from_delivery` | state | cause, mark | none stored, newer, or equal and a change | cause |
| `store_reads` failure | `read_error`, `tried_at` | `read_reset_at` (mark stays) | its own claim's mark | cause |
| `hold_reads` | cause, `tried_at` | - (mark stays) | its own claim's mark | cause |
| `unreadable` | `read_error`, `tried_at` | `read_reset_at`, mark | due, `LOCK_KEY` | cause |
| `settle` | no naming row: the watch row | conflict, `reason` | a counting state, the group's name | link |
| `keep_installed`, answer | list, `read_at` | - | a newer answer time | none |
| `keep_installed`, failure | `failed_at` | - | a newer failure time | none |

"Newer" and "equal" compare GitHub's `updated_at` of the answer with the stored `github_at`; "watch" is the link's
watch row set back to `checking` (`_CHECKING`).

Every write of the job's reads and of a delivery covers only the rows of the organization it belongs to (a read the
installation's, a delivery the organizations whose installation reaches its repository, `delivery_orgs`), so another
organization's row naming the same pull request keeps its state.

**Settling** (`settle`, in the same job, after the read): a link of a closed task without an outcome, whose watch does
not hold it `merged`, takes the state of its named pull request on its watch row (`hub.pr_link_watch`, an input of the
state `agent_hub.contexts.linkstates` stores for the lists and figures): `merged` or `closed` when it ended, and
`checking` (open again) for a stored `closed` the hub now reads open (a reopened pull request); a stored `merged` is
final. A settled row drops the conflict and the device's earlier `reason` with it. At most `SETTLE_MAX` links per
pass, one statement in a transaction of its own (`_SETTLE`, "Locks" below); the live frame `pr_watch` of each is sent
after the commit (`watch.link_frames`; a crash between the two loses only that frame, the list reads the committed
row). The task stays closed, no outcome is booked (ADR-1153: a merge's obligations are not touched), no device is
told. An open task's links stay the watching device's (ADR-608): this job never writes them.

**Two jobs settle a closed task's link** (#2216 and this module): `contexts.pr_watch_outcomes` (`watch.reader_ended`)
takes a link whose watch row names a pull request (`repo_id`, `number`) of a listed, coordinated core repository the
reader keeps current (reader `ok`, no read error or failure) with a `hub.core_pull` row that `hub.core_pull_task` ties
to the link's own task; `settle` here takes every link named as the pull request its group is (`hub.pr_link_pull`,
`_GROUPS_OWN`) that no open task watches, with the reader's state where the reader holds the pull request current
(`held.READER_HOLDS`: the same repository conditions without `coordinated` and without the tie) and the hub's own read
everywhere else. The two conditions are no complements: they overlap, and the overlap is harmless.

- A link both take names one pull request in both rows (the device names its watch row and its involvement row from
  the same pull request; a member's other number clears `repo_id` and `number` of the watch row, `_CHECKING`, unless
  the hub's record ties them to the link's task: then the tie decides and `settle` leaves the link out), and both read
  the same `hub.core_pull` row: the same target (`merged`, `closed`, or `checking` for a stored `closed` open again),
  the same columns (`state`, `checked_at`, `polled_at`, the conflict columns and `reason` cleared), and each skips a
  row whose state is the target already, so the second job writes nothing
  (`test_both_jobs_settle_a_link_once_in_either_order`).
- Only `reader_ended`: a link an open task adopted (develop's rule of #2216, the watching device writes it as well)
  and a link no row of `hub.pr_link_pull` names.
- Neither stores an end on a link of a group whose ties say different pull requests (`held.TIED`); `reader_ended` alone
  opens such a link again, by the tie of its own watch row.
- Only `settle`: an overview-only repository, a pull request the hub's records do not tie to the link's task, every
  repository outside the core list, and a core repository whose reader is not current (a read error or failure, a
  reader not `ok`, unlisted): there `reader_ended` takes nothing and this job reads the pull request itself, so no
  link falls between the two but one named as another pull request than its group is, whose end by its tie the job
  `contexts.link_states` stores (`agent_hub.contexts.linkstates.settle`).

**Locks.** One order for every transaction that writes these rows; each takes only the locks it needs, never one after
a later one:

1. link rows (`hub.pr_link`), all of them in one statement in key order (a member's request `FOR UPDATE`, as a person's
   unlink or assignee change; a device's watch report `FOR KEY SHARE`); a new link's insert (develop's `store._link`
   and `store.new_link`) is no lock taken in this order: it may wait for an uncommitted insert of the same tag, so a
   device's involvement report names its pull request (step 4) only after its link's insert;
2. the audit lock (`AUDIT_LOCK`);
3. a listed core repository's claim lock (`core_pull_claimed`, migration `20261214231556_core_pull_claimed`);
4. the names lock (`NAMES_LOCK`, a transaction advisory lock), taken by every writer of `hub.pr_link_pull` before its
   first naming row (`lock_names`): at most one transaction writes naming rows at a time, so neither their key order
   nor a row inserted meanwhile can make two writers wait for each other;
5. naming rows, then watch rows (`hub.pr_link_watch`, also through a cascade of a link's delete).

The settling (`_SETTLE`), a rename's look at the other links of its group (`_TAKEN_BACK`, step 5 without their link
rows) and the bound's pass (`watch.untold_link`) lock only with `SKIP LOCKED` after whatever they hold, so they
never wait for a row and close no cycle. `spread` reads its candidates, the links, their marks and their ties
without a lock (a mark committed after that read is taken in the next pass), then takes the names lock alone for the
insert of their naming rows by key (step 4 and 5), each only while its root, the name it takes, the other names of its
group and the group's ties are still what they were read as (`_SPREAD`).
The job holds the names lock only for one short statement group (a claim, one repository's result, a hold, one call of
`unreadable`, the insert of `spread`), never while GitHub answers; a delivery and a device's report hold it only for
their own few rows, a member's request for a few set-wide statements (`named_by_member`). Every writer that waits for
the lock behind its longest holder stays within its maximum at the volume of
`tests/platform/hub/contexts/test_pr_link_pull_timing.py` (ADR-1191 section 2), also behind the insert of `spread`,
whose statements look a group up by key, never with an OR over its root and its marks (M-PR2102).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any, LiteralString, cast
from uuid import UUID, uuid4

import psycopg

from agent_hub import github_access
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audits
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.jobs import wake as wake_job
from agent_hub.pulls import etag_figures, held
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, named
from agent_hub.pulls.metrics import FAILURE_CODES
from agent_hub.pulls.tasks import NAMED_RE
from agent_hub.sessions.effects import Effects
from agent_hub.webhooks import deliveries

LOG = logging.getLogger("agent_hub.pulls")
Connection = psycopg.Connection[Any]
_monotonic = time.monotonic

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
UNREAD_MAX = REPOS_PER_PASS * PULLS_PER_QUERY
"""The most naming rows one call of `unreadable` records a cause on without reading them; a pass calls it once for every
other organization's rows and at most once more for the job's own, so up to twice this many a pass; the rest is due
in the next pass."""
NAMES_MAX = 50
"""The most links one request of a member names (`POST /v1/workgroups/{wg}/pr-links/pulls`): each stored name is
one audit row, so a request stays well within its maximum (ADR-1191)."""
LOCK_KEY = 1316_0201
"""The transaction lock of a claim (`claim`): one process claims at a time."""
NAMES_LOCK = 1316_0202
"""The transaction lock every writer of `hub.pr_link_pull` takes before its first naming row (`lock_names`, module
docstring, "Locks")."""
NO_JIT: LiteralString = "SET LOCAL jit = off"
"""Before `_SPREAD_FOUND` and `_SETTLE`, for the caller's transaction (as `agent_hub.contexts.store.NO_JIT`): the
planner's estimate of their probes per link can pass `jit_above_cost`, and compiling takes longer than the probes."""
NUMBER_MAX = 2**31 - 1
SOURCES = ("device", "member")
HELD = "rate_limited"
"""The code of a pull request whose read a hold of the budget kept from GitHub (with the time it reads again)."""
UNANSWERED = "failed"
"""The code of the job's own pull requests before GitHub has named the installation's repositories once."""
READ_ERRORS = (*FAILURE_CODES, "not_installed", "not_configured", UNANSWERED)
"""Every code of `read_error`: the App client's as the reader records them (`FAILURE_CODES`, `HELD` among them),
`not_installed`, `not_configured` and `UNANSWERED` (module docstring, "The state")."""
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


Link = tuple[UUID, int, str]
"""The key of a link: `(wg_id, epoch, tag)`."""


def lock_names(connection: Connection) -> None:
    """Take the names lock (`NAMES_LOCK`) for the caller's transaction, before its first naming row (module docstring,
    "Locks"); a second call in the same transaction holds it again at no cost."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (NAMES_LOCK,))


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
    any name a device would replace), `invalid` for a repository of another form. The hub names a member's links by
    `named_by_member` alone, which also returns the ends of an old name whose rows are held (`LEFT`)."""
    repo = repo_name(pull[0])
    if repo is None or not 1 <= pull[1] <= NUMBER_MAX:
        return "invalid"
    lock_names(connection)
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
            # request is read (`_REOPENED`), and neither does an end it settled on another link of the group
            _taken(connection, _TAKEN_BACK, ([link[1]], [link[2]], link[0]))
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


_BY_WATCH: LiteralString = (
    "CASE WHEN EXISTS (SELECT 1 FROM hub.pr_link l JOIN hub.core_pull_task e ON e.task_id = l.task_id"
    " WHERE l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag AND e.repo_id = w.repo_id"
    " AND e.number = w.number) THEN "
)
_CHECKING: LiteralString = (
    "UPDATE hub.pr_link_watch w SET state = 'checking', conflict_key = NULL, conflict_since = NULL, conflict_at = NULL,"
    " reason = NULL, told_key = NULL, told_at = NULL, told_session_id = NULL,"
    " repo_id = " + _BY_WATCH + "w.repo_id END, number = " + _BY_WATCH + "w.number END,"
    " text_codes = NULL, text_at = NULL WHERE w.wg_id = %s"
)
"""The watch rows of renamed links: open again (`checking`), without anything of the old pull request - its conflict,
reason, told session and the judgement of its text. The core pull request a report named (`repo_id`, `number`) goes
too, except where `hub.core_pull_task` ties it to the link's task: that is the hub's own record of which pull request
the link is (`held.TIE`), and no name replaces it. The row stays (its times and history with it). Every column it clears
is watched by the row history (migration `20261222193000_pr_link_pull`), so the old values are kept (E-66); `text_mark`
only times the next judgement and stays."""
_REOPENED: LiteralString = _CHECKING + " AND w.epoch = %s AND w.tag = %s"
"""The link's watch row after a member named another pull request for its tag (`_CHECKING`)."""
_GROUPS_OWN: LiteralString = (
    "coalesce("
    + held.TIED
    + ", NOT EXISTS (SELECT 1 FROM "
    + held.MEMBERS
    + " JOIN hub.pr_link_pull q ON q.wg_id = g.wg_id AND q.epoch = g.epoch AND q.tag = g.tag"
    " WHERE (q.org_id, q.repo, q.number) IS DISTINCT FROM ({pull})))"
)
"""Whether the pull request `{pull}` is the one the links of the group are (module docstring, "Which pull request a
group is"): the only one its links are tied to, and without a tie the only one their names say."""
_TAKE: LiteralString = (
    " free AS MATERIALIZED (SELECT w.wg_id, w.epoch, w.tag FROM hub.pr_link_watch w JOIN ends e ON e.wg_id = w.wg_id"
    " AND e.epoch = w.epoch AND e.tag = w.tag WHERE w.state = e.state AND w.checked_at = e.checked_at"
    ' ORDER BY w.wg_id, w.epoch, w.tag COLLATE "C" FOR UPDATE OF w SKIP LOCKED),'
    " taken AS (UPDATE hub.pr_link_watch w SET state = 'checking', reason = NULL FROM free f"
    " WHERE w.wg_id = f.wg_id AND w.epoch = f.epoch AND w.tag = f.tag RETURNING w.wg_id, w.epoch, w.tag)"
    " SELECT e.wg_id, e.epoch, e.tag, e.state, e.checked_at, t.tag IS NOT NULL FROM ends e LEFT JOIN taken t"
    " ON t.wg_id = e.wg_id AND t.epoch = e.epoch AND t.tag = e.tag"
)
"""The end of a statement whose `ends` are watch rows with their state and its time: each that is free and unchanged is
`checking` again. Every one of `ends` is returned, with whether it was: one another transaction holds is not waited
for."""
_TAKEN_BACK: LiteralString = (
    "WITH ends AS MATERIALIZED (SELECT DISTINCT w.wg_id, w.epoch, w.tag, w.state, w.checked_at"
    " FROM unnest(%s::int[], %s::text[]) k(e, t)"
    " JOIN hub.pr_link_pull p ON p.wg_id = %s AND p.epoch = k.e AND p.tag = k.t"
    " JOIN hub.pr_link s ON s.wg_id = p.wg_id AND s.epoch = p.epoch AND s.tag = p.tag CROSS JOIN LATERAL "
    + held.MEMBERS.format(wg="s.wg_id", root="(coalesce(s.same_epoch, s.epoch), coalesce(s.same_tag, s.tag))")
    + " JOIN hub.pr_link_watch w ON w.wg_id = g.wg_id AND w.epoch = g.epoch AND w.tag = g.tag"
    " AND w.state IN ('merged', 'closed')"
    " LEFT JOIN hub.pr_link_pull q ON q.wg_id = g.wg_id AND q.epoch = g.epoch AND q.tag = g.tag"
    " WHERE (g.epoch, g.tag) <> (p.epoch, p.tag)"
    " AND (q.tag IS NULL OR (q.org_id, q.repo, q.number) = (p.org_id, p.repo, p.number))"
    " AND (w.state = p.state OR EXISTS (SELECT 1 FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id"
    " WHERE r.org_id = p.org_id AND r.full_name = p.repo AND c.number = p.number AND c.state = w.state))"
    " AND NOT EXISTS (" + held.TIE.format() + "))," + _TAKE
)
"""Before links are renamed: the ends their old names put on other links of their groups are taken back (`checking`).
Such a link has no tie and no other name than the old one, and its watch keeps the end the hub holds of the old pull
request; an end that is true all the same is settled again. It waits for no watch row: one another transaction holds,
whichever it is, is returned as not taken, and the pass `contexts.link_states` takes it back after the request's commit
(`LEFT`, `take_back`). An end `settle` here stores at this very moment on a link named as the old one is not seen; that
name contradicts the new one from now on, so the end stays that link's alone."""
_RETAKEN: LiteralString = (
    "WITH ends AS MATERIALIZED (SELECT w.wg_id, w.epoch, w.tag, w.state, w.checked_at"
    " FROM unnest(%s::uuid[], %s::int[], %s::text[], %s::text[], %s::timestamptz[]) k(wg, e, t, state, at)"
    " JOIN hub.pr_link g ON g.wg_id = k.wg AND g.epoch = k.e AND g.tag = k.t"
    " JOIN hub.pr_link_watch w ON w.wg_id = k.wg AND w.epoch = k.e AND w.tag = k.t"
    " AND w.state = k.state AND w.checked_at = k.at WHERE NOT EXISTS (" + held.TIE.format() + "))," + _TAKE
)
"""The ends a rename could not take back, looked up by their keys: a link removed or tied since, and a watch row written
since (another state or time: the end is the writer's own then), are left as they are and not returned."""
_INSERT: LiteralString = (
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


@dataclass(frozen=True)
class End:
    """An end on a watch row that an old name put there: the link's key, the state and when it was stored."""

    wg_id: UUID
    epoch: int
    tag: str
    state: str
    at: datetime

    @property
    def link(self) -> Link:
        return self.wg_id, self.epoch, self.tag


class Left:
    """The ends of old names whose watch rows another transaction held when the rename was stored (`_TAKEN_BACK`), kept
    in this process until a pass of `contexts.link_states` took them back (`take_back`)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ends: dict[Link, End] = {}

    def add(self, ends: Sequence[End]) -> None:
        with self._lock:
            self._ends.update((end.link, end) for end in ends)

    def take(self) -> list[End]:
        """The ends left since the last call, which are the caller's from now on."""
        with self._lock:
            found, self._ends = self._ends, {}
        return list(found.values())


LEFT = Left()


def _taken(connection: Connection, statement: LiteralString, params: Sequence[Any]) -> tuple[list[End], list[End]]:
    """`_TAKEN_BACK` or `_RETAKEN`: the ends taken back, and those left because their rows are held."""
    taken: list[End] = []
    left: list[End] = []
    for row in connection.execute(_sql(statement), params).fetchall():
        (taken if row[5] else left).append(End(row[0], int(row[1]), str(row[2]), str(row[3]), row[4]))
    return taken, left


def take_back(connection: Connection, ends: Sequence[End]) -> tuple[list[End], list[End]]:
    """Take back the ends a rename left (`_RETAKEN`) in the caller's transaction, which waits for no row: those taken
    back, and those still held."""
    columns = [[getattr(end, name) for end in ends] for name in ("wg_id", "epoch", "tag", "state", "at")]
    return _taken(connection, _RETAKEN, columns)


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


_LINKS: LiteralString = (
    "SELECT 1 FROM hub.pr_link WHERE wg_id = %s AND (epoch, tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))"
    ' ORDER BY wg_id, epoch, tag COLLATE "C" FOR UPDATE'
)
"""A member's request's links, `FOR UPDATE` in key order before the audit lock (step 1 of "Locks"): a person's unlink
of one of them (whose delete cascades to the watch row a rename writes) and a device's watch report (which locks its
links `FOR KEY SHARE` before any watch row) wait for the request, or the request for them, before anyone holds a
later lock."""


_TASKS: LiteralString = (
    "SELECT epoch, tag, task_id FROM hub.pr_link WHERE wg_id = %s"
    " AND (epoch, tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))"
)
"""The task of each of a member's request's links (`_LINKS` holds them already)."""
_NAMED_ALL: LiteralString = (
    "SELECT epoch, tag, repo, number, source FROM hub.pr_link_pull WHERE wg_id = %s"
    " AND (epoch, tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))"
    ' ORDER BY wg_id, epoch, tag COLLATE "C" FOR UPDATE'
)
"""The names of a member's request's tags, `FOR UPDATE` in key order, in one statement (under the names lock)."""
_INSERT_ALL: LiteralString = (
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
    " SELECT %s, k.e, k.t, %s, k.r, k.n, 'member', %s, %s FROM unnest(%s::int[], %s::text[], %s::text[], %s::int[])"
    " AS k(e, t, r, n)"
)
_RENAMED_ALL: LiteralString = (
    "UPDATE hub.pr_link_pull p SET org_id = %s, repo = k.r, number = k.n, named_by = %s, named_at = %s,"
    " state = NULL, github_at = NULL, read_at = NULL, read_error = NULL, tried_at = NULL, read_reset_at = NULL,"
    " claim_id = NULL FROM unnest(%s::int[], %s::text[], %s::text[], %s::int[]) AS k(e, t, r, n)"
    " WHERE p.wg_id = %s AND p.epoch = k.e AND p.tag = k.t"
)
"""Another member's name of the same tags (`name`, the same columns): the new one is read afresh."""
_REOPENED_ALL: LiteralString = _CHECKING + " AND (w.epoch, w.tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))"
"""`_REOPENED` for all renamed links of a member's request at once."""


def _named_all(connection: Connection, wg_id: UUID, items: Sequence[Naming]) -> list[tuple[Any, ...]]:
    """`(epoch, tag, repo, number, source)` of every name of the items' tags, locked (`_NAMED_ALL`)."""
    keys = ([item.epoch for item in items], [item.tag for item in items])
    return [tuple(row) for row in connection.execute(_NAMED_ALL, (wg_id, *keys)).fetchall()]


@dataclass
class _Plan:
    """A member's request's names, decided item by item in the request's order as `name` decides one (a device's name
    stays, a member's other number replaces a member's name), written at the end in one statement each."""

    stored: dict[tuple[int, str], tuple[str, int, str]]
    original: frozenset[tuple[int, str]]
    renamed: list[tuple[int, str]] = field(default_factory=list)
    taken_back: list[tuple[int, str]] = field(default_factory=list)
    """The other links `write` took an end of an old name back from (`_TAKEN_BACK`)."""
    left: list[End] = field(default_factory=list)
    """Such ends whose watch rows another transaction holds."""

    @classmethod
    def of(cls, connection: Connection, wg_id: UUID, items: Sequence[Naming]) -> _Plan:
        rows = _named_all(connection, wg_id, items)
        stored = {(int(row[0]), str(row[1])): (str(row[2]), int(row[3]), str(row[4])) for row in rows}
        return cls(stored, frozenset(stored))

    def name(self, key: tuple[int, str], pull: tuple[str, int]) -> str:
        found = self.stored.get(key)
        if found is None:
            self.stored[key] = (*pull, "member")
            return "named"
        if found[:2] == pull:
            return "unchanged"
        if found[2] != "member":
            return "kept"
        self.stored[key] = (*pull, "member")
        if key not in self.renamed:
            self.renamed.append(key)
        return "named"

    def write(self, connection: Connection, wg_id: UUID, org_id: UUID, user: UUID, now: datetime) -> None:
        def columns(keys: Sequence[tuple[int, str]]) -> tuple[list[int], list[str], list[str], list[int]]:
            return (
                [key[0] for key in keys],
                [key[1] for key in keys],
                [self.stored[key][0] for key in keys],
                [self.stored[key][1] for key in keys],
            )

        new = sorted((key for key in self.stored if key not in self.original), key=lambda key: (key[0], key[1]))
        changed = [key for key in self.renamed if key in self.original]
        if new:
            connection.execute(_INSERT_ALL, (wg_id, org_id, user, now, *columns(new)))
        if changed:  # the ends of the old names first, while the naming rows still say them
            old = ([key[0] for key in changed], [key[1] for key in changed], wg_id)
            taken, self.left = _taken(connection, _TAKEN_BACK, old)
            self.taken_back = [(end.epoch, end.tag) for end in taken]
            connection.execute(_RENAMED_ALL, (org_id, user, now, *columns(changed), wg_id))
        if self.renamed:
            reopened = ([key[0] for key in self.renamed], [key[1] for key in self.renamed])
            connection.execute(_REOPENED_ALL, (wg_id, *reopened))


def named_by_member(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    items: Sequence[Naming],
    *,
    now: datetime,
    effects: Effects | None = None,
    online_seconds: int = 0,
    named: list[tuple[int, str]] | None = None,
    left: list[End] | None = None,
) -> dict[str, int]:
    """`POST /v1/workgroups/{wg}/pr-links/pulls` (module docstring, "Naming"; `wg:write` checked by the route): the
    counts `{named, unchanged, kept, no_link}` of the items. Its locks in the one order (module docstring, "Locks"):
    the request's links `FOR UPDATE` in key order in one statement (`_LINKS`, as a person's unlink locks its link
    before the audit lock), their tasks and the form of every name read and checked, then the audit lock, then the
    names lock, then the naming rows `FOR UPDATE` in key order in one statement (`_Plan`). The items are decided in the
    request's order as `name` decides one, and written with one statement each for the new names, the renames, their
    watch rows and the audit rows (`append_audits`), so the names lock is held for a few statements only. The links
    named go into `named`: the caller stores their states and the figures after the commit, when neither lock is held
    any more (`agent_hub.contexts.linkstates.store_later`).
    A rename sets the link's watch row `checking` again and clears the old pull request's cause, and it takes the ends
    the old name put on other links of the group back (`_TAKEN_BACK`): the `pr_watch` frame of each of these links,
    with the link's `untold` as the list shows it (`watch.untold`, `online_seconds` its device presence), goes into
    `effects`, sent after the commit. Those whose rows another transaction holds go into `left`: the caller hands them
    to `LEFT` after the commit, never before, because until then the old name would settle its end again."""
    found = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg_id,)).fetchone()
    if found is None:
        raise HubError("not_found")
    org_id = cast(UUID, found[0])
    keys = ([item.epoch for item in items], [item.tag for item in items])
    connection.execute(_LINKS, (wg_id, *keys))
    # everything that needs no naming row is read and checked before the names lock, so the lock is held only for the
    # few set-wide statements below (ADR-1191 section 2: a writer that waits for it waits for them alone)
    tasks = {(int(row[0]), str(row[1])): row[2] for row in connection.execute(_TASKS, (wg_id, *keys)).fetchall()}
    linked_items = [item for item in items if (item.epoch, item.tag) in tasks]
    pulls = [(repo_name(item.repo), item.number) for item in linked_items]
    if any(repo is None or not 1 <= number <= NUMBER_MAX for repo, number in pulls):
        raise HubError("request_invalid", detail={"pointers": ["/items"]})
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    counts = {"named": 0, "unchanged": 0, "kept": 0, "no_link": len(items) - len(linked_items)}
    if not linked_items:
        return counts
    lock_names(connection)
    plan = _Plan.of(connection, wg_id, linked_items)
    audits: list[AuditRow] = []
    for item, (repo, number) in zip(linked_items, pulls, strict=True):
        result = plan.name((item.epoch, item.tag), (cast(str, repo), number))
        counts[result] += 1
        if result == "named":
            if named is not None:
                named.append((item.epoch, item.tag))
            audits.append(
                AuditRow(
                    at=now,
                    actor_kind="user",
                    actor_id=user,
                    action=NAMED,
                    result="ok",
                    org_id=org_id,
                    wg_id=wg_id,
                    task_id=tasks[(item.epoch, item.tag)],
                    target_kind="pr_link",
                    target_id=item.tag,
                    detail={"epoch": item.epoch},
                )
            )
    plan.write(connection, wg_id, org_id, user, now)
    if left is not None:
        left.extend(plan.left)
    if audits:
        append_audits(connection, audits)
    if effects is not None and plan.renamed:
        from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pulls area

        reopened = list(dict.fromkeys(plan.renamed + plan.taken_back))
        shown = watch.untold(connection, wg_id, reopened, now=now, online_seconds=online_seconds)
        watch.link_frames(connection, effects, org_id, wg_id, reopened, now=now, shown=shown)
    return counts


_SPREAD_FOUND: LiteralString = (
    # the closed task's links without a name and without an outcome that belong to a group marked same (marked with
    # another link, or another link marked with them), each with its group's root
    "WITH unnamed AS MATERIALIZED (SELECT l.wg_id, l.epoch, l.tag, coalesce(l.same_epoch, l.epoch) AS root_epoch,"
    " coalesce(l.same_tag, l.tag) AS root_tag FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
    " WHERE t.state = 'closed' AND l.outcome IS NULL AND (l.same_tag IS NOT NULL OR EXISTS (SELECT 1 FROM hub.pr_link m"
    " WHERE m.wg_id = l.wg_id AND m.same_epoch = l.epoch AND m.same_tag = l.tag)) AND NOT EXISTS (SELECT 1"
    " FROM hub.pr_link_pull n WHERE n.wg_id = l.wg_id AND n.epoch = l.epoch AND n.tag = l.tag))"
    # the names of the other links of each group: taken only where they all name one pull request of one organization;
    # the first name stored gives the source and the namer. The links `m` of a group, as `agent_hub.contexts.same`
    # reads one: its root and every link marked with it, two lookups by key (an OR over both took 121 ms for 200)
    " SELECT f.wg_id, f.epoch, f.tag, f.root_epoch, f.root_tag, f.org, f.repo, f.number, f.source, f.namer"
    " FROM (SELECT u.wg_id, u.epoch, u.tag, u.root_epoch, u.root_tag, min(p.org_id::text) AS org,"
    " min(p.repo) AS repo, min(p.number) AS number,"
    ' (array_agg(p.source ORDER BY p.named_at, p.epoch, p.tag COLLATE "C"))[1] AS source,'
    ' (array_agg(p.named_by ORDER BY p.named_at, p.epoch, p.tag COLLATE "C"))[1] AS namer FROM unnamed u'
    " JOIN LATERAL (SELECT r.wg_id, r.epoch, r.tag FROM hub.pr_link r WHERE r.wg_id = u.wg_id"
    " AND r.epoch = u.root_epoch AND r.tag = u.root_tag UNION ALL SELECT s.wg_id, s.epoch, s.tag FROM hub.pr_link s"
    " WHERE s.wg_id = u.wg_id AND s.same_epoch = u.root_epoch AND s.same_tag = u.root_tag"
    " AND s.same_tag IS NOT NULL) m ON true"
    " JOIN hub.pr_link_pull p ON p.wg_id = m.wg_id AND p.epoch = m.epoch AND p.tag = m.tag"
    " GROUP BY u.wg_id, u.epoch, u.tag, u.root_epoch, u.root_tag"
    " HAVING count(DISTINCT (p.org_id, p.repo, p.number)) = 1 OFFSET 0) f WHERE "
    # no name for a group with a link the hub's own records tie to another pull request than that name says
    + held.TIED.format(wg="f.wg_id", root="(f.root_epoch, f.root_tag)", pull="f.org::uuid, f.repo, f.number")
    + ' IS NOT FALSE ORDER BY f.wg_id, f.epoch, f.tag COLLATE "C" LIMIT %(max)s'
)
"""The candidates of `spread`, read without a lock: each unnamed link with its group's root and the group's one name."""
_SPREAD: LiteralString = (
    "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
    " SELECT k.wg_id, k.epoch, k.tag, k.org_id, k.repo, k.number, k.source, k.named_by, %(now)s"
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[], %(root_epochs)s::int[],"
    " %(root_tags)s::text[], %(orgs)s::uuid[], %(repos)s::text[], %(numbers)s::int[], %(sources)s::text[],"
    " %(namers)s::uuid[]) AS k(wg_id, epoch, tag, root_epoch, root_tag, org_id, repo, number, source, named_by)"
    # under the names lock: still no other name in the group (a name stored since the read is seen here), the root's
    # name and the names of the links marked with it in two lookups by key
    " WHERE NOT EXISTS (SELECT 1 FROM hub.pr_link_pull p WHERE p.wg_id = k.wg_id AND p.epoch = k.root_epoch"
    " AND p.tag = k.root_tag AND (p.org_id, p.repo, p.number) IS DISTINCT FROM (k.org_id, k.repo, k.number))"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link m JOIN hub.pr_link_pull p ON p.wg_id = m.wg_id AND p.epoch = m.epoch"
    " AND p.tag = m.tag WHERE m.wg_id = k.wg_id AND m.same_epoch = k.root_epoch AND m.same_tag = k.root_tag"
    " AND m.same_tag IS NOT NULL"
    " AND (p.org_id, p.repo, p.number) IS DISTINCT FROM (k.org_id, k.repo, k.number))"
    # and what else the candidates were read by: the link's root, the name it takes and the ties of its group
    " AND EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag"
    " AND l.outcome IS NULL"
    " AND (coalesce(l.same_epoch, l.epoch), coalesce(l.same_tag, l.tag)) = (k.root_epoch, k.root_tag))"
    " AND EXISTS (SELECT 1 FROM "
    + held.MEMBERS.format(wg="k.wg_id", root="(k.root_epoch, k.root_tag)")
    + " JOIN hub.pr_link_pull p ON p.wg_id = g.wg_id AND p.epoch = g.epoch AND p.tag = g.tag"
    " WHERE (p.org_id, p.repo, p.number, p.source) = (k.org_id, k.repo, k.number, k.source)"
    " AND p.named_by IS NOT DISTINCT FROM k.named_by) AND "
    + held.TIED.format(wg="k.wg_id", root="(k.root_epoch, k.root_tag)", pull="k.org_id, k.repo, k.number")
    + ' IS NOT FALSE ORDER BY k.wg_id, k.epoch, k.tag COLLATE "C" ON CONFLICT (wg_id, epoch, tag) DO NOTHING'
    " RETURNING wg_id, epoch, tag"
)
"""The names of `spread`'s candidates, under the names lock: by key, each only while the link still has the root it was
read with, a link of that group still has the name, none another one and no tie says another pull request; never over a
stored name. A tie committed after this statement began is not seen: it takes no names lock."""


def spread(connection: Connection, now: datetime) -> int:
    """Give every unnamed link of a closed task, without an outcome, the name of the other links of its group marked
    same (`agent_hub.contexts.same`) where those all name one pull request and none is tied to another one (module
    docstring, "A group marked same"): the candidates (`_SPREAD_FOUND`, at most `SETTLE_MAX` a pass) are read without
    a lock, then the names lock is taken for their insert alone (`_SPREAD`, by key, the link's root and the names and
    ties of its group checked again); the number of links named."""
    connection.execute(NO_JIT)
    found = connection.execute(_sql(_SPREAD_FOUND), {"max": SETTLE_MAX}).fetchall()
    if not found:
        return 0
    columns = [list(column) for column in zip(*found, strict=True)]
    keys = ("wgs", "epochs", "tags", "root_epochs", "root_tags", "orgs", "repos", "numbers", "sources", "namers")
    lock_names(connection)
    return len(connection.execute(_sql(_SPREAD), {"now": now, **dict(zip(keys, columns, strict=True))}).fetchall())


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
    "WITH k AS MATERIALIZED (SELECT * FROM unnest(%(numbers)s::int[], %(states)s::text[], %(times)s::timestamptz[])"
    " AS k(number, state, github_at)),"
    " old AS MATERIALIZED (SELECT p.wg_id, p.epoch, p.tag, p.read_error, p.state, p.github_at FROM hub.pr_link_pull p"
    " JOIN k ON k.number = p.number WHERE p.org_id = ANY(%(orgs)s::uuid[]) AND p.repo = %(repo)s"
    " AND (p.github_at IS NULL OR p.github_at < k.github_at OR (p.github_at = k.github_at AND CASE"
    " WHEN %(mark)s::uuid IS NULL THEN p.state IS DISTINCT FROM k.state OR p.read_error IS NOT NULL"
    " OR p.claim_id IS NOT NULL ELSE p.claim_id = %(mark)s::uuid END))"
    ' ORDER BY p.wg_id, p.epoch, p.tag COLLATE "C" FOR UPDATE OF p)'
    " UPDATE hub.pr_link_pull p SET state = k.state, github_at = k.github_at, read_at = %(now)s, read_error = NULL,"
    " read_reset_at = NULL, claim_id = NULL FROM old o, k"
    " WHERE p.wg_id = o.wg_id AND p.epoch = o.epoch AND p.tag = o.tag AND k.number = p.number"
    " RETURNING p.wg_id, p.epoch, p.tag, o.read_error IS NOT NULL, o.read_error IS NOT NULL"
    " OR p.state IS DISTINCT FROM o.state OR p.github_at IS DISTINCT FROM o.github_at"
)
"""Accept an answer - a read's (`mark` its claim's) or a delivery's (`mark` null) - on the rows naming its pull
request in the organizations it belongs to (the installation's), locked in key order, and in the same statement clear
the cause of a failed read (`read_error`, `read_reset_at`) and a claim's mark (`claim_id`); a rejected answer changes
nothing, so it never clears a cause or a mark. GitHub's own times decide (`updated_at`, `github_at`):

- newer than the stored state (or none stored): accepted - it is news after every claim on the row, so it also clears
  a later claim's mark;
- exactly as old as the stored state: a read's is accepted only where its own claim's mark is still on the row (it
  confirms the state for that claim and clears that claim's cause, never a later claim's mark or cause); a delivery's,
  which arrives after every claim on the row, is accepted where it changes or clears anything (a state, a cause, a
  mark);
- older: rejected.

Another organization's row naming the same repository and number keeps its state: its links never learn the end of a
pull request through an installation that is not theirs. Returns the rows written, each with whether a cause was cleared
and whether it says anything new: a cause cleared, another state, or a newer GitHub time, by which a state that was
older than another source's counts again (`agent_hub.contexts.linkstates`); the same answer once more says nothing."""


def _stored(
    connection: Connection, params: dict[str, Any], causes: list[Link] | None, news: list[Link] | None = None
) -> int:
    """`_STORE` with `params`; the links whose cause it cleared are added to `causes` and those whose row says anything
    new to `news`; the number of rows written."""
    rows = connection.execute(_STORE, params).fetchall()
    for found, column in ((causes, 3), (news, 4)):
        if found is not None:
            found.extend((cast(UUID, row[0]), int(row[1]), str(row[2])) for row in rows if row[column])
    return len(rows)


def from_delivery(
    connection: Connection,
    orgs: Sequence[UUID | str],
    full_name: str,
    payload: Mapping[str, Any],
    now: datetime,
    *,
    causes: list[Link] | None = None,
) -> int:
    """Write the state a `pull_request` delivery carries on the rows naming that pull request of the organizations
    `orgs` the delivery belongs to (`delivery_orgs`; module docstring, "The state"), in the hand-off's transaction; the
    number of rows written. A payload without a number, state or `updated_at` writes nothing, nor does a delivery of no
    organization. `causes` collects the links whose cause of a failed read it cleared (their frames,
    `cause_frames`)."""
    repo = repo_name(full_name)
    pull = payload.get("pull_request")
    if repo is None or not isinstance(pull, dict) or not orgs:
        return 0
    number, state, updated = pull.get("number"), pull.get("state"), _time(pull.get("updated_at"))
    if type(number) is not int or not 1 <= number <= NUMBER_MAX or state not in ("open", "closed") or updated is None:
        return 0
    if state == "closed" and (pull.get("merged") is True or _time(pull.get("merged_at")) is not None):
        state = "merged"
    params = {
        "orgs": [str(org) for org in orgs],
        "repo": repo,
        "numbers": [number],
        "states": [state],
        "times": [updated],
        "now": now,
        "mark": None,
    }
    lock_names(connection)
    return _stored(connection, params, causes)


# --- the read --------------------------------------------------------------------------------------------------------

_DUE_ROW: LiteralString = (
    " FROM hub.pr_link_pull p"
    " JOIN hub.pr_link l ON l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag AND l.outcome IS NULL"
    " JOIN hub.task t ON t.id = l.task_id AND t.state = 'closed'"
    " {watcher}"
    " WHERE {unwatched} AND (p.state IS DISTINCT FROM 'merged' OR p.read_error IS NOT NULL)"
    " AND (p.tried_at IS NULL OR p.tried_at <= CASE WHEN p.state = 'closed' AND p.read_error IS NULL"
    " THEN %(closed)s ELSE %(open)s END)"
    " AND NOT {held}"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link_watch w WHERE w.wg_id = p.wg_id AND w.epoch = p.epoch"
    " AND w.tag = p.tag AND w.state = 'merged')"
)
"""The due naming rows `p` (module docstring, "The state"): a pull request not known merged, or known merged by a
state that does not count while its newest read failed (so such a row heals), of a closed task's link without an
outcome that no open task watches (`{watcher}` and `{unwatched}`, `_sql`), whose number the hub's reader does not
hold current (`{held}`, `agent_hub.pulls.held.READER_HOLDS` - also a core repository's pull request that ended before
the reader kept it, or while its reader is not current, is read here), whose watch does not hold it `merged`; tried
`RECHECK_OPEN_S` ago or never, a known `closed` one `RECHECK_CLOSED_S` ago unless its newest read failed."""
_DUE: LiteralString = (
    "SELECT p.repo, array_agg(DISTINCT p.number ORDER BY p.number)" + _DUE_ROW + " AND p.org_id = %(org)s"
    " GROUP BY p.repo ORDER BY min(COALESCE(p.tried_at, '-infinity'::timestamptz)), p.repo LIMIT %(repos)s"
)
"""The repositories with due pull requests of the organization (`_DUE_ROW`), the longest untried first, each with the
numbers due."""
_UNREACHED: LiteralString = (
    "WITH due AS MATERIALIZED (SELECT p.wg_id, p.epoch, p.tag"
    + _DUE_ROW
    + " AND CASE WHEN %(own)s THEN p.org_id = %(org)s::uuid ELSE p.org_id IS DISTINCT FROM %(org)s::uuid END"
    " ORDER BY COALESCE(p.tried_at, '-infinity'::timestamptz), p.wg_id, p.epoch, p.tag COLLATE \"C\" LIMIT %(max)s),"
    " old AS MATERIALIZED (SELECT p.wg_id, p.epoch, p.tag, p.read_error, p.read_reset_at FROM hub.pr_link_pull p"
    " JOIN due d ON d.wg_id = p.wg_id AND d.epoch = p.epoch AND d.tag = p.tag"
    ' ORDER BY p.wg_id, p.epoch, p.tag COLLATE "C" FOR UPDATE OF p)'
    " UPDATE hub.pr_link_pull p SET tried_at = %(now)s, read_error = %(error)s, read_reset_at = NULL, claim_id = NULL"
    " FROM old o WHERE p.wg_id = o.wg_id AND p.epoch = o.epoch AND p.tag = o.tag"
    " RETURNING p.wg_id, p.epoch, p.tag,"
    " o.read_error IS DISTINCT FROM p.read_error OR o.read_reset_at IS NOT NULL"
)
"""Record `error` on at most `UNREAD_MAX` due naming rows a call (`_DUE_ROW`) the job cannot read at all, without a
request to GitHub - the organization's own (`own`) or every other one's (`org` null: every row) - the longest untried
first, locked in key order; the rest is due in the next pass. Their state stays and no longer counts (`_STATE`); a
claim's mark goes, as the row is tried now. The rows written, and whether their cause appeared or changed."""
_TRIED = (
    "WITH old AS MATERIALIZED (SELECT wg_id, epoch, tag, read_error, read_reset_at FROM hub.pr_link_pull"
    " WHERE repo = %(repo)s AND number = ANY(%(numbers)s) AND org_id = %(org)s AND claim_id = %(mark)s"
    ' ORDER BY wg_id, epoch, tag COLLATE "C" FOR UPDATE)'
    " UPDATE hub.pr_link_pull p SET tried_at = %(now)s, read_error = %(error)s, read_reset_at = %(reset)s FROM old o"
    " WHERE p.wg_id = o.wg_id AND p.epoch = o.epoch AND p.tag = o.tag"
    " RETURNING p.wg_id, p.epoch, p.tag,"
    " o.read_error IS DISTINCT FROM p.read_error OR o.read_reset_at IS DISTINCT FROM p.read_reset_at"
)
"""Record a failure or a hold of a read (`error`; `reset` the time a held budget reads again, only with `HELD`) on the
rows of its numbers that still carry the mark of the claim it belongs to (`mark`, `claim`), locked in key order: their
state stays and no longer counts while `error` is set (`_STATE`). An accepted answer (`_STORE`) removed the mark and a
later claim replaced it, so a failure never hides an answer that arrived after its claim, whatever the clocks of the
relay, the pass and the database say. The mark stays, so an answer of the same claim (one exactly as old as the
stored state too) still clears the cause. The rows written, and whether their cause appeared or changed (its code or
the time a hold reads again; their frame, `watch.unread_frames` - a failure that only repeats the cause sends none)."""


@functools.cache
def _sql(template: str) -> LiteralString:
    """`_DUE`, `_UNREACHED` or `_SETTLE` with the watch's own rule of an adopted link: the open task a closed task's
    link is watched for (`watch.WATCHER`, `i`, joined as `{watcher}`) and the condition that no open task watches it
    (`NOT watch.WATCHED_OPEN` as `{unwatched}`), so the job never reads, records or settles a link a device watches
    (ADR-608), by the same SQL the watch and the open list use; each statement with a tie (`held.TIE`) with the
    pull request of the link `g` by its involvement rows (`merging.requests.NEWEST_ROW` as `{newest}`). Imported at the
    first call: the contexts area imports the pulls area."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pulls area
    from agent_hub.merging import requests as merge_requests  # noqa: PLC0415 - as the watch, which imports it

    newest = merge_requests.NEWEST_ROW.format(alias="n", wg="g.wg_id", epoch="g.epoch", tag="g.tag")
    template = template.replace("{newest}", newest)
    filled = template.replace("{watcher}", watch.WATCHER).replace("{unwatched}", f"NOT {watch.WATCHED_OPEN}")
    return filled.replace("{held}", held.READER_HOLDS)  # the reader holds it current: `_DUE_ROW`, `watch._UNREAD`


_CLAIMED = (
    "WITH old AS MATERIALIZED (SELECT wg_id, epoch, tag FROM hub.pr_link_pull"
    " WHERE repo = %(repo)s AND number = ANY(%(numbers)s) AND org_id = %(org)s"
    ' ORDER BY wg_id, epoch, tag COLLATE "C" FOR UPDATE)'
    " UPDATE hub.pr_link_pull p SET tried_at = %(now)s, claim_id = %(mark)s FROM old o"
    " WHERE p.wg_id = o.wg_id AND p.epoch = o.epoch AND p.tag = o.tag"
)
"""Claim the numbers a pass reads, locked in key order: their `tried_at` moves and they carry the claim's mark
(`claim_id`, replacing an earlier claim's); their state and read error stay as they were."""


def claim(connection: Connection, org_id: str, now: datetime, *, mark: UUID) -> list[tuple[str, list[int]]]:
    """The due pull requests of the organization (`due`), claimed for this pass in the caller's transaction: under the
    transaction lock `LOCK_KEY` (another process's claim at the same moment gets nothing) their `tried_at` moves, so no
    other pass reads them again before they are due, and they carry the claim's `mark`, which the read's result names
    (`store_reads`, `hold_reads`); no connection is held while GitHub is read (module docstring). Under the names lock
    (`lock_names`), repository by repository."""
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK_KEY,)).fetchone()
    if locked is None or not locked[0]:
        return []
    lock_names(connection)
    work = due(connection, org_id, now)
    for repo, numbers in work:
        connection.execute(_CLAIMED, {"now": now, "mark": mark, "repo": repo, "numbers": numbers, "org": org_id})
    return work


def due(connection: Connection, org_id: str, now: datetime) -> list[tuple[str, list[int]]]:
    """The due pull requests of the organization, by repository (module docstring)."""
    rows = connection.execute(
        _sql(_DUE),
        {
            "org": org_id,
            "open": now - timedelta(seconds=RECHECK_OPEN_S),
            "closed": now - timedelta(seconds=RECHECK_CLOSED_S),
            "repos": REPOS_PER_PASS,
        },
    ).fetchall()
    return [(str(row[0]), [int(number) for number in row[1]][:PULLS_PER_QUERY]) for row in rows]


def unreadable(
    connection: Connection,
    org_id: str | None,
    code: str,
    now: datetime,
    *,
    own: bool,
    causes: list[Link] | None = None,
) -> None:
    """Record `code` on the due rows the job cannot read (`_UNREACHED`, at most `UNREAD_MAX` a call) in the caller's
    transaction, under the claim's transaction lock `LOCK_KEY` (another process's pass at the same moment records
    nothing): the organization `org_id`'s own (`own`), or every other organization's (`org_id` null: every row).
    `causes` collects the links whose cause appeared or changed."""
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s)", (LOCK_KEY,)).fetchone()
    if locked is None or not locked[0]:
        return
    lock_names(connection)
    params = {
        "org": org_id,
        "own": own,
        "error": code,
        "now": now,
        "open": now - timedelta(seconds=RECHECK_OPEN_S),
        "closed": now - timedelta(seconds=RECHECK_CLOSED_S),
        "max": UNREAD_MAX,
    }
    rows = connection.execute(_sql(_UNREACHED), params).fetchall()
    if causes is not None:
        causes.extend((cast(UUID, row[0]), int(row[1]), str(row[2])) for row in rows if row[3])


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
    or the repository, GitHub does not find), `invalid_answer` for an answer of another form (as the reader records
    one). Never an end without GitHub's word for it."""
    repository = data.get("repository")
    missing = {str(step) for issue in issues if issue.type == "NOT_FOUND" for step in issue.path}
    found: list[Read] = []
    for number in numbers:
        alias = f"p{number}"
        item = repository.get(alias) if isinstance(repository, dict) else None
        if not isinstance(item, dict):
            gone = alias in missing or (repository is None and "repository" in missing)
            found.append(Read(number, error="not_found" if gone else "invalid_answer"))
            continue
        state, updated = _GITHUB_STATES.get(str(item.get("state"))), _time(item.get("updatedAt"))
        found.append(
            Read(number, error="invalid_answer") if state is None or updated is None else Read(number, state, updated)
        )
    return found


async def read_repo(app: GitHubApp, repo: str, numbers: Sequence[int]) -> list[Read]:
    """Read the state of `numbers` of `repo` in one query (`query`, `parse`); a failure of the query is the App client's
    code of every number, as the reader records it (`FAILURE_CODES`, another code as `invalid_answer`). A hold of the
    budget (`throttled`, `rate_limited`) is raised: the pass ends."""
    owner, _, name_ = repo.partition("/")
    try:
        answer = await app.graphql(query(numbers), {"owner": owner, "name": name_})
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        code = error.code if error.code in FAILURE_CODES else "invalid_answer"
        return [Read(number, error=code) for number in numbers]
    return parse(numbers, answer.data, answer.issues)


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
    news: list[Link] | None = None,
) -> int:
    """Write what a read of the claim `mark` (`claim`) found: each failure with `_TRIED` (only where the mark is still
    on the row), the answers with `_STORE` (accepted or rejected as a whole, the cause and the mark cleared only with an
    accepted one); the number of rows the answers wrote. `causes` collects the links whose shown cause of a failed read
    appeared, changed or went away, `news` those of which an answer said anything new (`_STORE`)."""
    answered = [read for read in reads if read.error is None]
    lock_names(connection)
    base = {"now": now, "mark": mark, "reset": None, "repo": repo, "org": org_id}
    for code in READ_ERRORS:
        failed = [read.number for read in reads if read.error == code]
        if failed:
            _tried(connection, {**base, "error": code, "numbers": failed}, causes)
    if not answered:
        return 0
    params = {
        "orgs": [org_id],
        "repo": repo,
        "numbers": [read.number for read in answered],
        "states": [read.state for read in answered],
        "times": [read.github_at for read in answered],
        "now": now,
        "mark": mark,
    }
    return _stored(connection, params, causes, news)


# --- settling --------------------------------------------------------------------------------------------------------

_PULL: LiteralString = (
    " LEFT JOIN LATERAL (SELECT r.id, r.read_error IS NULL AND r.read_failure IS NULL AND r.reader = 'ok' AS keeps"
    " FROM hub.core_repo r WHERE r.org_id = {p}.org_id AND r.full_name = {p}.repo AND r.unlisted_at IS NULL"
    " LIMIT 1) {cr} ON true"
    " LEFT JOIN hub.core_pull {cp} ON {cp}.repo_id = {cr}.id AND {cp}.number = {p}.number"
    " LEFT JOIN hub.pr_link_watch {w} ON {w}.wg_id = {p}.wg_id AND {w}.epoch = {p}.epoch AND {w}.tag = {p}.tag"
)
"""The joins that give the state of the named pull request `p` (the reader's row `cp` of a listed repository `cr`, and
whether its reader keeps it current: `ok`, no read error or failure) and the link's watch row `w`."""
_STATE: LiteralString = (
    "CASE WHEN {cr}.keeps AND {cp}.repo_id IS NOT NULL THEN {cp}.state"
    " WHEN {p}.state <> 'merged' AND {p}.github_at < {cp}.updated_at THEN NULL"
    " WHEN {p}.read_error IS NULL OR {p}.state = 'open' THEN {p}.state END"
)
"""The state of the named pull request: the reader's while it holds the pull request current (`_PULL`), else the
hub's own read while its newest read did not fail (a stored state is no state once a read after it failed or was held:
the pull request may have been reopened meanwhile) - so a core repository's pull request the reader does not hold (it
ended before the reader kept it) or does not keep current is the hub's own read, like any other (`_DUE_ROW`). An own
state GitHub changed since, by the row the reader left, is none either (a late delivery brings one; a merge is final
all the same), as for the stored states (`contexts.linkstates.Fact.outdated`). A stored
`open` counts also after a failed read: it only opens a settled link again (`checking`), never ends one, so a failure
never hides that newer answer."""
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
        "WITH links AS (SELECT l.wg_id, l.epoch, l.tag, coalesce(l.same_epoch, l.epoch) AS root_epoch,"
        " coalesce(l.same_tag, l.tag) AS root_tag FROM hub.pr_link l JOIN hub.task t ON t.id = l.task_id"
        " JOIN hub.pr_link_pull p0 ON p0.wg_id = l.wg_id AND p0.epoch = l.epoch AND p0.tag = l.tag"
        + _PULL.format(**first)
        + " {watcher} WHERE t.state = 'closed' AND l.outcome IS NULL AND {unwatched}"
        " AND w0.state IS DISTINCT FROM 'merged' AND CASE WHEN "
        + _CHANGES.format(s=state0, w="w0")
        # which pull request the group is, only for a link that would change: as a condition of its own the planner may
        # look it up for every named link before the watch row is joined
        + " THEN "
        + _GROUPS_OWN.format(
            wg="l.wg_id",
            root="(coalesce(l.same_epoch, l.epoch), coalesce(l.same_tag, l.tag))",
            pull="p0.org_id, p0.repo, p0.number",
        )
        + ' END ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" LIMIT %(max)s FOR KEY SHARE OF l SKIP LOCKED),'
        # 2. their naming rows, `FOR UPDATE` in key order without waiting (a member's rename is left to the next pass);
        # the state is taken from the locked row, so a rename committed meanwhile is read in its new, unread form, and
        # so is the name that has to be the group's
        " named AS MATERIALIZED (SELECT p.wg_id, p.epoch, p.tag, "
        + state1
        + " AS pull, w.tag IS NULL AS missing FROM links k"
        " JOIN hub.pr_link_pull p ON p.wg_id = k.wg_id AND p.epoch = k.epoch AND p.tag = k.tag"
        + _PULL.format(**second)
        + " WHERE "
        + _GROUPS_OWN.format(wg="k.wg_id", root="(k.root_epoch, k.root_tag)", pull="p.org_id, p.repo, p.number")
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
        # the statement began is left to the next pass); an update writes the columns `watch.reader_ended` writes, so
        # a link both jobs may settle ends in the same row whichever writes it (module docstring, "Two jobs"); the
        # time never moves back, as there: a writer that held the row before may have stored a later one
        " updated AS (UPDATE hub.pr_link_watch w SET state = d.state,"
        " checked_at = GREATEST(%(now)s, w.checked_at), polled_at = %(now)s,"
        " conflict_key = NULL, conflict_since = NULL, conflict_at = NULL, reason = NULL"
        " FROM (SELECT v.wg_id, v.epoch, v.tag,"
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
"""Settle the links of closed tasks that no open task watches (`_sql`) by the state of their named pull request
(module docstring, "Settling"): the
reader's for a repository the hub keeps current, the hub's own read for every other one; at most `SETTLE_MAX`, and only
links whose name says the pull request their group is (`_GROUPS_OWN`), so a wrong name settles nothing. Its
locks (module docstring, "Locks"): the links `FOR KEY SHARE`, their naming rows `FOR UPDATE`, their existing watch rows
`FOR UPDATE`, the links without a watch row `FOR UPDATE`, each in key order and `SKIP LOCKED`; it updates only the watch
rows it locked and inserts a missing one only under its link's lock, so it never waits for a row another transaction
holds or inserts."""


def settle(connection: Connection, now: datetime) -> list[tuple[UUID, int, str, str]]:
    """One settling statement (module docstring, "Settling"); the links written with their new state."""
    connection.execute(NO_JIT)
    rows = connection.execute(_sql(_SETTLE), {"now": now, "max": SETTLE_MAX}).fetchall()
    return [(cast(UUID, row[0]), int(row[1]), str(row[2]), str(row[3])) for row in rows]


def frames(
    connection: Connection, settled: Sequence[tuple[UUID, int, str, str]], effects: Effects, now: datetime
) -> None:
    """Queue the `pr_watch` frame of every settled link (`watch.link_frames`) without `untold`. A link settled `merged`
    or `closed` shows none (`watch._UNREAD` leaves such watch rows out). A link set `checking` again was settled by a
    stored `open`, which an answer wrote and so cleared the cause of a failed read; should a cause be recorded on it
    since, the list shows it (`watch.untold`) and the next change of the cause is framed (`watch.unread_frames`)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pulls area

    wgs = sorted({row[0] for row in settled})
    orgs = dict(connection.execute("SELECT id, org_id FROM hub.wg WHERE id = ANY(%s)", (wgs,)).fetchall())
    for wg_id in wgs:
        if wg_id not in orgs:  # the workgroup went after the settling committed: no frame of it, the others go
            continue
        links = [(epoch, tag) for wg, epoch, tag, _state in settled if wg == wg_id]
        watch.link_frames(connection, effects, orgs[wg_id], wg_id, links, now=now, shown={})


def cause_frames(connection: Connection, effects: Effects, links: Sequence[Link], now: datetime) -> None:
    """Queue the `pr_watch` frame of every link of `links` whose cause of a failed read appeared, changed or went away,
    sent after the caller's commit (`watch.unread_frames`: each such closed task's link past the bound, with its
    `untold`, or none once the cause is gone; all of them)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the contexts area imports the pulls area

    watch.unread_frames(connection, effects, links, now=now)


# --- the job ---------------------------------------------------------------------------------------------------------


Change = tuple[str, str, str]
"""What changed (`deliveries.RIGHT`, `deliveries.NAME`), which way (`deliveries.GAINED`, `deliveries.LOST`) and of whom:
a repository `owner/name`, or, as a delivery tells it, also an account for all its repositories
(`deliveries.installation_tells`)."""
UNSAID: Change = ("", "", "")
"""Another process of the hub relayed a delivery about an installation (`agent_hub.webhooks.relay`): something changed,
and nobody here knows what, so the next answer is not judged."""


@dataclass
class _State:
    """The read client and the event loop of this hub process (the client's token and lock belong to one loop)."""

    app: GitHubApp | None = None
    scope: github_access.Scope | None = None
    made: bool = False
    kept: tuple[int, int] = (0, 0)
    """The scope's `(answers, failures)` last kept in `hub.installation_reach` (`keep_installed`)."""
    known: dict[str, bool | None] | None = None
    """What the last complete answer of this process said of each repository (`_said`), None before the first."""
    untold: frozenset[Change] = frozenset()
    """The changes the newest pass found without a delivery that told of them: judged when the next one begins
    (`_keep`)."""
    owed: tuple[Change, ...] = ()
    """What deliveries told of since the last complete answer, in the order they came and without those that already
    answered for a change of it: the next one, whoever asks, is measured by it. An answer given while GitHub did not
    confirm the installations may be older than what was told, so it empties only what it shows (`_unanswered`)."""
    doubt: frozenset[Change] = frozenset()
    """The changes whose delivery came right behind the answer, but after one of the opposite: judged by the next
    complete answer (`_judged`, `_stands`)."""
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.new_event_loop)


STATE = _State()
JOB = "pulls.linked"


class Told:
    """What GitHub told of its installations since the job last took it, from the relay's thread to the job's."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._told: tuple[Change, ...] | None = None

    def tell(self, changes: tuple[Change, ...] = ()) -> None:
        with self._lock:
            self._told = (self._told or ()) + changes

    def take(self) -> tuple[Change, ...] | None:
        """What was told since the last take, in that order, None when nothing was. Reading and emptying are one step,
        so a delivery is either in this answer or in the next one."""
        with self._lock:
            told, self._told = self._told, None
            return told


TOLD = Told()
"""What `installation_told` told since the last ask."""


class Spacing:
    """When the deliveries whose number is not the hub's to bound begin a pass: the first at once, and those that follow
    it share one pass `PASS_SECONDS` after it, however many they are."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._begins: float | None = None
        """When the newest pass they began, or will begin, begins (`_monotonic`)."""

    def wait(self) -> float | None:
        """The seconds until the pass for a delivery that came now begins; None while one is on its way already."""
        now = _monotonic()
        with self._lock:
            if self._begins is not None and self._begins > now:
                return None
            self._begins = now if self._begins is None else max(now, self._begins + PASS_SECONDS)
            return self._begins - now


SPACING = Spacing()


def installation_told(changes: tuple[Change, ...], *, spaced: bool = False) -> None:
    """Have the job ask GitHub at once what its installations reach and may do, after a delivery that says that one
    changed - an organization accepted further permissions, chose other repositories, suspended or removed it - or that
    a repository is new, gone, renamed or moved (`deliveries.changes_installation`). The delivery decides nothing
    itself: GitHub's answer to the hub does (`Scope.refresh_installed`, `anew`). Until the answer is kept, and when the
    delivery is lost, the timed ask is the safety net (KONZEPT E-105), and what that one finds is logged (`_keep`,
    `UNTOLD`). `changes` is what the delivery says changed, only to tell such a find from a change it told of. With
    `spaced` only the first of several asks at once (`Spacing`); what the others told is asked for by the next pass,
    whatever begins it. Until then no branch of a repository they name goes to a fork: the answer that is kept is
    older than its delivery (`agent_hub.pulls.device_writer`, `_TOLD_SINCE`)."""
    TOLD.tell(changes)
    wait = SPACING.wait() if spaced else 0.0
    if wait is not None:
        wake_job(JOB, wait)


UNTOLD = (
    "pulls.linked org=%s: the timed ask found the reach or the rights of %d repositories changed, no delivery about an"
    " installation told of it (a defect of the event path)"
)
"""The log line of a change only the timed ask found (`_keep`): the number, never a repository's name."""


def app_of(context: Any) -> GitHubApp | None:
    """The read client of this process (`github_access.linked_client_for`), made once; while the one App's key has not
    arrived there is none yet, and the next pass asks again (as `agent_hub.glance.check.app_of`)."""
    if not STATE.made or (STATE.app is None and getattr(context.config, "dfx_app", None) is not None):
        STATE.app = named(github_access.linked_client_for(context.config), etag_figures.LINKED)
        STATE.scope = github_access.scope_of(context)
        STATE.made = True
    return STATE.app


def _spare(app: GitHubApp, now: datetime) -> bool:
    """Whether the budget has room for this job: only while the guard is `ok` (module docstring)."""
    return app.guard.state(now.timestamp()) == "ok"


_ANSWERED: LiteralString = (
    "INSERT INTO hub.installation_reach AS r (org_id, repos, read_only, writable, read_at, writes_at, partial_at,"
    " partial_owners, sure_at, failed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos, read_only = EXCLUDED.read_only,"
    " writable = EXCLUDED.writable, read_at = EXCLUDED.read_at, writes_at = EXCLUDED.writes_at,"
    " partial_at = EXCLUDED.partial_at, partial_owners = EXCLUDED.partial_owners,"
    " sure_at = EXCLUDED.sure_at,"
    " failed_at = GREATEST(r.failed_at, EXCLUDED.failed_at)"
    " WHERE (r.read_at IS NULL OR r.read_at < EXCLUDED.read_at)"
    " AND (r.ended_at IS NULL OR r.ended_at < EXCLUDED.read_at)"
)
"""Keep a new answer of GitHub on the installation's repositories, only over an older one (another process may keep an
older answer later): the list, those of it the installation may only read and those it may write, and its time; a failed
ask keeps its newest time. Nor over a later word that the installation ended (`_ENDED`, `ended_at`): an answer whose ask
began before it would bring the rights back."""
_FAILED: LiteralString = (
    "INSERT INTO hub.installation_reach AS r (org_id, repos, read_at, failed_at) VALUES (%s, '{}', NULL, %s)"
    " ON CONFLICT (org_id) DO UPDATE SET failed_at = GREATEST(r.failed_at, EXCLUDED.failed_at)"
)
"""Keep the time of a failed ask, never an older one over a newer one; the list stays."""
_ENDED: LiteralString = (
    "UPDATE hub.installation_reach SET writable = '{}', read_only = ARRAY(SELECT DISTINCT n COLLATE \"C\""
    " FROM unnest(read_only || repos) AS n WHERE n = ANY(read_only) OR split_part(n, '/', 1) = %(account)s ORDER BY 1),"
    " ended_at = GREATEST(ended_at, %(at)s), partial_at = NULL, partial_owners = NULL"
    " WHERE org_id = %(org)s AND (read_at IS NULL OR read_at <= %(at)s)"
)
"""GitHub said that the installation is removed or suspended (`github_access.Answer.ended`): the last answer's rights
hold no more. The repositories of its account are ones it may not write; of every other one nobody knows the right,
since the hub asks for no further installation without its own. A doubt of before (`partial_at`) ends with it: the App
writes nothing now. `ended_at` keeps when GitHub last said so, each time it
does. Never over a later answer, and the next one brings the rights back."""


def _on(seconds: float | None) -> datetime | None:
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC)


def _said(answer: github_access.Answer) -> dict[str, bool | None]:
    """Each repository of the answer, sorted, and whether its installation may write it: None where this very answer
    did not say so."""
    facts = answer.facts if answer.facts_on == answer.answered_on else {}
    return {name: getattr(facts.get(name), "writes", None) for name in sorted(answer.installed)}


def _changed(before: dict[str, bool | None], after: dict[str, bool | None]) -> frozenset[Change]:
    """The repositories that came, went or got another right; a right one of the answers did not say is no change."""
    gained, lost = deliveries.GAINED, deliveries.LOST
    both = [name for name in before.keys() & after.keys() if {before[name], after[name]} == {True, False}]
    return frozenset(
        {(deliveries.RIGHT, gained if after[name] else lost, name) for name in both}
        | {(deliveries.NAME, gained, name) for name in after.keys() - before.keys()}
        | {(deliveries.NAME, lost, name) for name in before.keys() - after.keys()}
    )


def _untold(changes: frozenset[Change], owed: tuple[Change, ...]) -> frozenset[Change]:
    """The changes an answer shows and the deliveries before it do not tell of: the last one about the repository, or
    its account, and about this kind of change has to say what the answer says. One that says the opposite was followed
    by a change nobody told of, whatever an earlier one said. None while it is not known what was told (`UNSAID`)."""
    if UNSAID in owed:
        return frozenset()

    def last(what: str, name: str) -> str | None:
        about = (name, name.partition("/")[0])
        return next((way for kind, way, whom in reversed(owed) if kind == what and whom in about), None)

    return frozenset((what, way, name) for what, way, name in changes if last(what, name) != way)


def _about(told: Change, change: Change) -> bool:
    """Whether a delivery is about the same kind of change of the same repository, or of its account, either way."""
    return told[0] == change[0] and told[2] in (change[2], change[2].partition("/")[0])


def _judged(
    untold: frozenset[Change], told: tuple[Change, ...]
) -> tuple[frozenset[Change], frozenset[Change], tuple[Change, ...]]:
    """The changes of an answer that the deliveries right behind it do not tell of either, those of them in doubt, and
    the deliveries left for the next answer. One of the same kind, way and repository, or account, tells of the change.
    It is used up by it, so it says nothing of what the next answer shows.

    In doubt is a change whose delivery came after an opposite one. A repository that was there is removed before it is
    added again, so `added, removed` behind a removal means either that the two came in the wrong order, and then the
    repository is there again, or that a removal before them was never told of, and then it is still gone: the next
    answer says which (`_stands`)."""
    if UNSAID in told:
        return frozenset(), frozenset(), told
    missed, doubtful, used = set[Change](), set[Change](), set[int]()
    for change in untold:
        about = [at for at, one in enumerate(told) if _about(one, change)]
        same = next((at for at in about if told[at][1] == change[1]), None)
        if same is None:
            missed.add(change)
            continue
        used.add(same)
        if same != about[0]:
            doubtful.add(change)
    return frozenset(missed), frozenset(doubtful), tuple(one for at, one in enumerate(told) if at not in used)


def _stands(change: Change, said: dict[str, bool | None]) -> bool:
    """Whether an answer still shows `change`."""
    what, way, name = change
    shown = name in said if what == deliveries.NAME else said.get(name)
    return shown is (way == deliveries.GAINED)


def _unanswered(owed: tuple[Change, ...], changes: frozenset[Change]) -> tuple[Change, ...]:
    """What was told and an answer that may be older than it does not show: owed to the next one."""
    return tuple(one for one in owed if not any(_about(one, change) for change in changes))


RENAMED = ((deliveries.NAME, deliveries.LOST), (deliveries.NAME, deliveries.GAINED))
"""How a renaming is told (`deliveries.installation_tells`): the old name went, and right behind it the new one came."""


def _in_doubt(answer: github_access.Answer, owed: tuple[Change, ...]) -> github_access.Answer:
    """The answer with the new name of every account it is in doubt of by its old one: GitHub told of the renaming, and
    the installation there is not verified since, so the answer knows neither the name nor its repositories (Review 2 of
    #5708). Where another process was told (`UNSAID`), the name is not known here either (the empty one)."""
    if not answer.partial or answer.lacking is None:
        return answer
    lacking = set(answer.lacking) | ({""} if UNSAID in owed else set())
    for lost, gained in pairwise(owed):
        ways = (lost[:2], gained[:2])
        if ways == RENAMED and lost[2] in lacking and "/" not in gained[2]:
            lacking.add(gained[2])
    return replace(answer, lacking=frozenset(lacking))


def _ended(known: dict[str, bool | None], account: str) -> dict[str, bool | None]:
    """What is known once GitHub said that the installation of `account` ended: it writes none of its repositories."""
    lost = [name for name, writes in known.items() if writes and name.partition("/")[0] == account]
    return known | dict.fromkeys(lost, False)


def _keep(context: Any, scope: github_access.Scope) -> None:
    """Ask GitHub what the installations reach and may do, after a delivery about one (`installation_told`; also in a
    pass something else began before the one that delivery waits for, `Spacing`) and else when due, and keep a new
    answer (`keep_installed`).

    The timed ask is the safety net of these deliveries, so a changed answer without one is a defect of the event path
    and logged as such (`UNTOLD`, KONZEPT E-105 point 6), also when the ask of another job found it first. The pass
    after it judges: a delivery that came by then was on its way while GitHub was asked, and nothing is logged of what
    it told. A delivery answers only for the changes it names and the way it names (`_untold`, `_judged`), so one about
    another account, another repository, another kind of change or the opposite change hides no missed one. Not judged
    are the first answer of a process, which takes over what changed while the hub was stopped, one that may lack a
    further installation (`Answer.partial`), and one after a delivery another process relayed (`UNSAID`). An answer
    while GitHub did not confirm the installations may still say what held before a delivery: what was told and it does
    not show waits for the next one. That GitHub called the installation ended (`Answer.ended`) is a change of
    its rights like any other: it is judged once, and it answers what was told of that account, so a later return nobody
    told of is one of its own."""
    told = TOLD.take()  # before the ask: a change GitHub tells of meanwhile is asked for by the next pass
    untold, doubtful, left = _judged(STATE.untold, told or ())
    STATE.untold, STATE.owed, STATE.doubt = frozenset(), STATE.owed + left, STATE.doubt | doubtful
    if untold:
        LOG.warning(UNTOLD, scope.org_id, len(untold))
    confirmed = scope.refresh_installed(anew=told is not None)  # GitHub's word, outside every transaction (ADR-1778)
    if not confirmed:
        TOLD.tell()
    answer = scope.answered()  # one value: an answer that arrives meanwhile is kept next pass
    counts = (answer.answers, answer.failures)
    if counts == STATE.kept:
        return
    with transaction(context.pool) as connection:
        keep_installed(connection, scope.org_id, _in_doubt(answer, STATE.owed))
    if answer.answers > STATE.kept[0] and not answer.partial:
        said = _said(answer)
        changes = frozenset[Change]() if STATE.known is None else _changed(STATE.known, said)
        STATE.untold = _untold(changes, STATE.owed)
        if confirmed:
            stands = [change for change in STATE.doubt if UNSAID not in STATE.owed and _stands(change, said)]
            if stands:
                LOG.warning(UNTOLD, scope.org_id, len(stands))
            STATE.doubt = frozenset()
        STATE.known, STATE.owed = said, () if confirmed else _unanswered(STATE.owed, changes)
    if answer.ended and STATE.known is not None:
        ended = _ended(STATE.known, answer.ended)
        STATE.untold |= _untold(_changed(STATE.known, ended), STATE.owed)
        STATE.known = ended
        STATE.owed = tuple(change for change in STATE.owed if change[2].partition("/")[0] != answer.ended)
    STATE.kept = counts


def keep_installed(connection: Connection, org_id: str, answer: github_access.Answer) -> None:
    """Keep what the installation reaches as GitHub last answered in `hub.installation_reach` (migration
    `20261222193000_pr_link_pull`), the table `GET /v1/device/core-repos` answers from (KONZEPT E-93: the API answers
    from the database, only the synchronizer asks GitHub): a new answer replaces the list and its time unless a newer
    answer is kept already (`_ANSWERED`), a failed ask records only its time and keeps the last answer. The times are
    those of GitHub's answer and of the failed ask (`Scope.answered_on`, `Scope.failed_on`), never the time of the pass
    that keeps them, so an answer kept late is no fresher than it is, and a failed ask after an answer this pass keeps
    too stays recorded. Beside the list stand the repositories of it whose installation may write contents and pull
    requests, and those where it lacks that right (`RepositoryFacts.writes`, hub migrations
    `20270102001700_installation_reach_read_only` and `20270102015100_installation_reach_writable`): the hub names its
    App only to write one of the first (`agent_hub.pulls.device_writer`). Both only where this very answer said it, so a
    repository of neither is one whose rights nobody knows, and `writes_at` repeats the time of the answer: a hub of
    before moves `read_at` alone. `partial_at` repeats it too where the answer may lack repositories (`Answer.partial`,
    hub migration `20270102060000_installation_reach_partial`): a name it does not have is then no refusal where it is
    of an account of `partial_owners`, or of any where that is NULL or has the empty name (`Answer.lacking`). `sure_at`
    is the time before which GitHub told of nothing the answer does not know (`Answer.sure_on`). Once GitHub said that
    the installation ended, the rights of the last answer are taken back (`_ENDED`). `answer` is one value, so names,
    rights and times are of one answer."""
    if answer.answers > STATE.kept[0]:
        said = _said(answer)
        rights = ([name for name in said if said[name] is False], [name for name in said if said[name] is True])
        at = _on(answer.answered_on)
        partial = at if answer.partial else None
        owners = None if partial is None or answer.lacking is None else sorted(answer.lacking)
        times = (at, at, partial, owners, _on(answer.sure_on), _on(answer.failed_on))
        connection.execute(_ANSWERED, (org_id, list(said), *rights, *times))
    if answer.failed_on is not None:  # also where the row did not take the answer: the time of an end is never lost
        connection.execute(_FAILED, (org_id, _on(answer.failed_on)))
    if answer.ended is not None:
        connection.execute(_ENDED, {"account": answer.ended, "org": org_id, "at": _on(answer.failed_on)})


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
    lock_names(connection)
    for repo, numbers in work:
        params = {"now": now, "mark": mark, "error": HELD, "reset": reset}
        _tried(connection, {**params, "repo": repo, "numbers": numbers, "org": org_id}, causes)


def _wake() -> None:
    """Begin the pass that stores the states of the links again: called after a commit that changed one, before anything
    waits for GitHub (KONZEPT E-105). Memory only, and several before that pass begins are one."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the contexts area imports the pulls area

    linkstates.wake()


@contextmanager
def recording(
    pool: Any, causes: list[Link], news: list[Link], *, clock: Callable[[], datetime] | None = None
) -> Iterator[Connection]:
    """A transaction of a pass that adds the links it changed to `causes` or `news`; once it committed one, the pass of
    the stored states begins (`_wake`). With `clock`, the hub's clock, the `pr_watch` frames of the causes it added are
    sent right after its commit as well (`_tell_causes`), so they neither wait for what the pass does next nor are lost
    with it."""
    before, known = len(causes) + len(news), len(causes)
    with transaction(pool) as connection:
        yield connection
    if len(causes) + len(news) > before:
        _wake()
    if clock is not None and len(causes) > known:
        _tell_causes(pool, causes[known:], clock())


def _tell_causes(pool: Any, links: Sequence[Link], now: datetime) -> None:
    """Send the `pr_watch` frames of `links`, whose cause of a failed read a transaction that committed changed
    (`cause_frames`), read in a statement of their own after that commit."""
    effects = Effects()
    with pool.connection() as connection:
        cause_frames(connection, effects, sorted(set(links), key=lambda link: (str(link[0]), link[1], link[2])), now)
    effects.flush()


def read_pass(
    context: Any,
    app: GitHubApp | None,
    scope: github_access.Scope | None,
    causes: list[Link],
    news: list[Link],
) -> int:
    """Read the due pull requests (module docstring, "The state"); the number of rows whose state was written.
    `causes` collects the links whose shown cause of a failed read may have changed, `news` those of which an answer
    said anything new (`_STORE`). Each transaction that changed one begins the pass of the stored states after its
    commit and sends the `pr_watch` frames of its causes then (`recording`), so none waits for the next repository's
    read or is lost with it.

    Every due row the job cannot read gets a visible cause without a request to GitHub (`unreadable`, at most
    `UNREAD_MAX` rows for every other organization's and as many more for the own a pass): every other organization's
    `not_installed` (the hub holds only the installation of its scope's organization; without a scope that is every
    row); the scope's own `not_configured` while the job has no App, and `UNANSWERED` before GitHub has named the
    installation's repositories once. A hold of the budget records `rate_limited` on what it claims. None of these ends
    a link (`_STATE`), and a later accepted answer clears each (`_STORE`)."""
    now, mark = context.clock(), uuid4()
    own = None if scope is None else scope.org_id
    with recording(context.pool, causes, news, clock=context.clock) as connection:
        unreadable(connection, own, "not_installed", now, own=False, causes=causes)
    if app is None or scope is None:
        if scope is not None:
            with recording(context.pool, causes, news, clock=context.clock) as connection:
                unreadable(connection, scope.org_id, "not_configured", now, own=True, causes=causes)
        return 0
    if not _spare(app, now):  # the due pull requests wait for the budget: their cause is shown, not an old state
        with recording(context.pool, causes, news, clock=context.clock) as connection:
            work = claim(connection, scope.org_id, now, mark=mark)
            hold_reads(connection, scope.org_id, work, app, now, mark=mark, causes=causes)
        return 0
    _keep(context, scope)
    if not scope.known:  # before GitHub has answered once no repository is known to be out of reach: no answer yet
        with recording(context.pool, causes, news, clock=context.clock) as connection:
            unreadable(connection, scope.org_id, UNANSWERED, now, own=True, causes=causes)
        return 0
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
        with recording(context.pool, causes, news, clock=context.clock) as connection:
            if reads is None:  # held: this repository and the rest of the claim wait for the budget
                hold_reads(connection, scope.org_id, work[index:], app, context.clock(), mark=mark, causes=causes)
                break
            at = context.clock()
            written += store_reads(connection, scope.org_id, repo, reads, at, mark=mark, causes=causes, news=news)
    return written


def run_pass(context: Any) -> int:
    """One pass: the names of the groups marked same (`spread`), the read, then the settling and its frames; the number
    of links settled. The frames of every link whose shown cause of a failed read appeared, changed or went away with
    this pass's reads (`watch.unread_frames`: each such closed task's link past the bound and not settled at that
    moment, all of them, none dropped) are sent by the read itself, after the commit of each repository (`recording`):
    a read of a later repository that raises, or the settling, takes none of them along. A cause that appears only as
    the bound passes is framed and audited by the bound's pass (`contexts.pr_watch_untold`), as a core link's. The pass
    of the stored states begins right after each commit that named or settled a link or stored anything new of a read
    (`_wake`, `recording`), not for the same answer once more."""
    causes, news = list[Link](), list[Link]()
    with transaction(context.pool) as connection:
        # before the read: a link named here is read and settled in this pass
        named_links = spread(connection, context.clock())
    if named_links:
        from agent_hub.records import outside_hold  # noqa: PLC0415 - the records area imports the pulls area

        _wake()
        outside_hold.wake()  # an `off` of a named link holds no other pull request of its task any more
    read_pass(context, app_of(context), STATE.scope, causes, news)
    now = context.clock()
    with transaction(context.pool) as connection:
        settled = settle(connection, now)
    if settled:
        _wake()
    if settled:
        effects = Effects()
        with context.pool.connection() as connection:
            frames(connection, settled, effects, now)
        effects.flush()
        LOG.info("pulls.linked settled=%d", len(settled))
    return len(settled)


def run_job(context: Any) -> int:
    """The job `pulls.linked`: one pass (`run_pass`). It holds no connection across the pass: the reads are claimed
    (`claim`), and two settling passes never write one link twice (`_SETTLE`)."""
    return run_pass(context)
