"""The pull requests the platform created, in every repository (ADR-4675).

The hub keeps the state of each of them, whatever repository it is in: a core repository's own reader keeps its rows
(`hub.core_pull`), and every other one has a row of `hub.covered_pull` with `platform` set.

**The signal** is a device's involvement row of `github.create_pull_request` (`hub.pr_involvement`, role `created`, or
`adopted` where the operation found the pull request open already), because every pull request a task creates gets one
in the clear by one of two tables: its tag is named by the device (`hub.pr_link_pull`, `source` `device`), or it is
registered with its head (`hub.pull_record_pull`). A name a member gives proves no creation. One whose repository no
device named is an opaque tag to the hub and cannot be kept.

A release pull request the CI controller of a device opened has none of these rows: its registration keeps it here at
once (`keep`), because the merge, the review records and the start of checks read them as the work of a task.

The job `pulls.covered_created` (`run_job`) begins by the event (`wake`): such a row was registered, a link's outcome
was stored, or the hub can no longer read a repository. Every `PASS_SECONDS` it also runs as the safety net, and what
such a pass takes in, ends or brings back (`REVIVED`) without a wake is logged as a loss of the event path
(`LOST_METRIC`, `_lost`), except what the first walk after a start of the hub finds. The next pass says so, when no
wake came by then either: a wake follows its commit, and a timed pass between the two loses nothing.

1. **Take in** (`_take`): it walks over both tables from the oldest row on, `BATCH` rows a statement, so the pull
   requests from before this job are taken in too; at the end it stays `OVERLAP` behind the present, for a registration
   that committed late. A new row says what the hub knows without GitHub: repository, number, the task and, where it is
   registered, the head. Its `updated_at` is the epoch, so every answer of GitHub is newer, and it is due at once: the
   reader's job is woken for it. One the platform already knows as ended, with no link that goes on, is left out.
2. **Its repository** gets a row of `hub.covered_repo`. Without an owner webhook it is `only_created`: the hub reads
   the platform's own pull requests one by one (`mark`) and never lists the others. The hub reads only for the
   organization of its own installation; in any other one the repository is `not_installed`, and `not_configured`
   beside it says that the organization has an installation this hub has no reader for (`READERLESS`).
3. **Never ready by an old answer** (`UNREADY`): where the hub cannot read the repository, or its newest answer is too
   old, the stored merge state is not current.
4. **Ended elsewhere** (`ENDED`): in a repository the hub cannot read, the end a device reported of the link counts,
   once no link of the pull request goes on.
5. A repository whose last such pull request ended is `retired` (`RETIRED`).
6. **Open only where it is known** (`answered`, `repositories`): a new row says `open` before anybody asked GitHub, and
   in a repository the hub cannot read nobody ever does. Such a row is unknown, never open: no count, list or course of
   the open pull requests holds it, and no link is open by it. It counts from GitHub's first answer on, and while the
   hub reads its repository.

**Reopened** (`reopened`, `REVIVE`): without an owner webhook no event says that a closed pull request is open again, so
the reader asks GitHub for each of them once in `REOPENED_SECONDS` during `REOPENED_WINDOW` after its close, one a pass
and only with points to spare (`agent_hub.pulls.covered.reader`). One that is open again brings its retired repository
back.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.jobs import wake as wake_job
from agent_hub.pulls.covered import store
from agent_hub.pulls.sync import new_id

LOG = logging.getLogger("agent_hub.pulls")
JOB = "pulls.covered_created"
READ_JOB = "pulls.covered_read"
"""The job of the reader (`agent_hub.pulls.covered.reader`), which reads a new row at once."""
LOST_METRIC = "pulls_covered_created_lost"
PASS_SECONDS = 5.0
ROLES = frozenset({"created", "adopted"})
"""The involvement roles that say that the platform created the pull request (module docstring)."""
BATCH = 500
"""The rows one statement of a walk reads."""
BATCHES = 4
"""The batches of each walk in one pass."""
OVERLAP = timedelta(minutes=10)
"""How far behind the present a walk that reached the end stays."""
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
NOBODY = UUID(int=0)
UNREAD_TITLE = "Title not read from GitHub yet"
UNREAD = "unknown"
"""What a row says that GitHub was never asked for."""
STALE_SECONDS = 600
"""An answer older than this, or than twice the repository's interval, makes no pull request ready."""
READING_SECONDS = 30
"""A read GitHub was asked for longer ago than this has ended (`reader.PASS_LIMIT_SECONDS`)."""
REOPENED_WINDOW = timedelta(days=7)
"""How long after its close a pull request is asked for again: about 500 points of GitHub's budget for each."""
REOPENED_SECONDS = 1800
"""GitHub is asked at most once in this time for a closed one, the quiet lane of the reader."""
REOPENED_MAX = 1
"""The closed ones a pass of the reader asks for at most, a timed and a woken one alike. What bounds the cost of all of
them is `REOPENED_SECONDS`, two asks an hour for each, and the floor of the budget (`reader.FLOOR`)."""

INVOLVED: LiteralString = (
    "WITH part AS MATERIALIZED (SELECT i.created_at, i.id, i.wg_id, i.epoch, i.tag, i.at, i.session_id"
    " FROM hub.pr_involvement i WHERE i.role IN ('created', 'adopted') AND (i.created_at, i.id) > (%(at)s, %(id)s)"
    " ORDER BY i.created_at, i.id LIMIT %(limit)s)"
    " SELECT p.created_at, p.id, n.org_id, n.repo, n.number, p.at, p.at FROM part p LEFT JOIN hub.pr_link_pull n"
    " ON n.wg_id = p.wg_id AND n.epoch = p.epoch AND n.tag = p.tag AND n.source = 'device' AND p.session_id IS NOT NULL"
    " ORDER BY p.created_at, p.id"
)
"""One batch of the registrations of a creation after a place (index `pr_involvement_created`), each with the pull
request its tag names, null without one; the last column is the time the registration is of (`KNOWN`)."""
REGISTERED: LiteralString = (
    "WITH part AS MATERIALIZED (SELECT q.id, q.org_id, q.repo, q.number, q.noted_by, q.created_at,"
    " COALESCE(q.registered_at, q.head_at) AS head_at"
    " FROM hub.pull_record_pull q WHERE q.id > %(id)s ORDER BY q.id LIMIT %(limit)s)"
    " SELECT p.created_at, p.id, CASE WHEN EXISTS (SELECT 1 FROM hub.pr_involvement n JOIN hub.pr_involvement i"
    " ON i.wg_id = n.wg_id AND i.epoch = n.epoch AND i.tag = n.tag AND i.role IN ('created', 'adopted')"
    " AND i.session_id IS NOT NULL WHERE n.id = p.noted_by) THEN p.org_id END, p.repo, p.number, p.created_at,"
    " p.head_at FROM part p ORDER BY p.id"
)
"""One batch of the pull requests registered with their head, without an organization where no creation is known: the
newest registration may be a push, so the creation is looked up by its tag. The last column is the time of the newest
registration of the row, the time it is of (`KNOWN`): `head_at`, or `registered_at` while a session's read alone names
the head and `head_at` is 1970 (`agent_hub.records.outside`)."""
_ROWS: LiteralString = (
    "jsonb_to_recordset(%(rows)s) AS v(id uuid, org_id uuid, repo text, name text, head text, number integer,"
)
KNOWN: LiteralString = (
    "SELECT v.org_id, v.repo, coalesce(m.full_name, v.repo), v.number, v.at, v.fresh, c.id IS NOT NULL, c.github_id,"
    " c.name_taken_at FROM " + _ROWS + " at timestamptz, fresh timestamptz)"
    " LEFT JOIN hub.covered_repo o ON o.org_id = v.org_id AND o.full_name = v.repo"
    " LEFT JOIN LATERAL (SELECT n.full_name FROM hub.covered_repo n WHERE o.state = 'retired' AND n.org_id = o.org_id"
    " AND n.github_id = o.github_id AND n.state <> 'retired' ORDER BY n.full_name LIMIT 1) m ON true"
    " LEFT JOIN hub.covered_repo c ON c.org_id = v.org_id AND c.full_name = coalesce(m.full_name, v.repo)"
    " LEFT JOIN hub.covered_pull p ON p.repo_id = c.id AND p.number = v.number"
    " WHERE (p.id IS NULL OR NOT p.platform OR (p.state = 'open' AND c.state = 'retired'))"
    " AND v.fresh >= coalesce(o.name_taken_at, '-infinity')"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = v.org_id AND r.unlisted_at IS NULL"
    " AND (r.full_name = v.repo OR r.github_id = o.github_id))"
    " AND NOT coalesce((SELECT bool_and(l.outcome IS NOT NULL OR coalesce(e.state IN ('merged', 'closed'), false))"
    " FROM hub.pr_link_pull e JOIN hub.pr_link l ON l.wg_id = e.wg_id AND l.epoch = e.epoch AND l.tag = e.tag"
    " WHERE e.repo = v.repo AND e.number = v.number AND e.org_id = v.org_id"
    " AND e.named_at >= coalesce(o.name_taken_at, '-infinity')), false)"
)
"""Those of a batch the hub still has to take in, each with the present name of its repository: not the ones it has, not
those of a listed core repository, whose reader keeps them, and not those the platform knows as ended, which are the
ones with a link and none that goes on. A link that got the repository's name before another repository took it is one
of the pull request of that number there, as for `ENDED`: its end says nothing of a registration in the repository
that has the name now, which may have no link yet.

Nor a registration that is older than its repository under that name (`fresh`, the time the registration is of,
against `covered_repo.name_taken_at`): GitHub gave the name to another repository since, by its ID, and the
registration is of the pull request with that number in the repository before (`store.OTHER`, which took `platform`
from that row). Without this the walk after every start of the hub, and the one that stays `OVERLAP` behind, would
make the new repository's pull request of the same number one the platform created. A registration from then on is of
the repository that has the name. One the platform made in the new repository before the hub learned of the new ID is
older than that time too and is not taken in: the hub cannot tell it from one of the repository before.

The last columns are the repository this answer was given of, as the row under its present name says it: whether the
hub has such a row, GitHub's ID it keeps and the time the name was taken. The write is bound to them (`KEEP_PULL`)."""
_SAME_REPO: LiteralString = (
    "(CASE WHEN v.seen THEN c.name_taken_at IS NOT DISTINCT FROM v.taken_at"
    " AND (c.github_id IS NULL OR v.github_id IS NULL OR c.github_id = v.github_id)"
    " ELSE c.name_taken_at IS NULL END OR v.fresh > c.name_taken_at)"
)
"""That the row `c` is of the repository `KNOWN` judged the registration `v` against: no other repository took the name
since, by the time the row keeps of that (`name_taken_at`) and by GitHub's ID where both sides know one. A row the hub
had none of then (`seen` false) is that repository while no other one ever took its name.

`KNOWN` reads without a lock, so the job `pulls.covered_repos` or the reader can give the name to another repository
and end the pull requests held under it (`store.OTHER`) between that read and the write. The registration was judged
as one of the repository before, and the write would make the new repository's pull request of the same number one the
platform created. The times alone do not tell: a registration of the very instant the name was taken passes
`KNOWN`'s comparison with either row. Only a registration that is newer than the time the name was taken is written
all the same: it is of the repository that has the name, whichever row `KNOWN` saw."""
_STATE: LiteralString = (
    "CASE WHEN coalesce({v}.org_id = %(home)s::uuid, true) AND EXISTS (SELECT 1"
    " FROM hub.installation_reach i WHERE i.org_id = {v}.org_id AND {v}.{name} = ANY(i.repos)) THEN 'covered'"
    " ELSE 'not_installed' END"
)
_UNHOOKED: LiteralString = (
    "NOT EXISTS (SELECT 1 FROM hub.github_hook h WHERE h.kind = 'owner' AND h.owner = split_part({v}.{name}, '/', 1)"
    " AND (h.retired_at IS NULL OR h.retired_at > %(now)s))"
)
_NEW_REPO: LiteralString = (
    "INSERT INTO hub.covered_repo AS c (id, org_id, full_name, state, only_created, due_at, first_seen_at)"
    " SELECT v.id, v.org_id, v.name, "
    + _STATE.format(v="v", name="name")
    + ", "
    + _UNHOOKED.format(v="v", name="name")
    + ", %(now)s, %(now)s FROM "
    + _ROWS
    + " at timestamptz)"
)
_ANEW: LiteralString = (
    "due_at = %(now)s, reconciled_at = NULL, incomplete_since = NULL, read_error = NULL, read_failure = NULL"
)
KEEP_REPO: LiteralString = (
    _NEW_REPO + ' ORDER BY v.org_id, v.name COLLATE "C" ON CONFLICT ON CONSTRAINT covered_repo_name DO UPDATE'
    " SET state = EXCLUDED.state, only_created = EXCLUDED.only_created, " + _ANEW + " WHERE c.state = 'retired'"
)
"""The repository of a new row; one that is no longer retired starts anew, and any other keeps its state. `home` is the
organization the reader reads for (`agent_hub.github_access.scope_of`): in any other one nothing is ever read.

It takes the row of each repository of the batch, in the order of the names, and holds it to the end of the batch's
transaction. The rows exist by then: the batch added those of new names in a transaction of its own before
(`_step`, `KEEP_NEW_REPO`).

The order of the names is that of their bytes (`COLLATE "C"`) in every statement that takes or writes several rows of
repositories, here and in `repos`: it is the order in which the program sorts the names of a chunk (`sorted`), whatever
collation the database has. Two writers that went by two orders could each hold a row the other waits for."""
KEEP_NEW_REPO: LiteralString = (
    _NEW_REPO + " WHERE NOT EXISTS (SELECT 1 FROM hub.covered_repo x WHERE x.org_id = v.org_id"
    ' AND x.full_name = v.name) ORDER BY v.org_id, v.name COLLATE "C"'
    " ON CONFLICT ON CONSTRAINT covered_repo_name DO NOTHING"
)
"""The row of a repository the hub has none of; it takes no lock of a row that exists.

A request (`keep`, `POST /v1/device/pr-involvement` of a release pull request) must wait for no job (ADR-1191). The
reader and the job `pulls.covered_repos` hold the row of a repository for a whole write transaction (`store.hold`,
`repos.HELD`), and `KEEP_REPO` would wait behind each of them. A retired repository that got such a pull request is
brought back by the job, which the request wakes (`REVIVED`).

The jobs add the row of a new name with this statement too, in a transaction that does nothing after it (`_step`,
and `repos.add` and `repos.add_seen` with their own). A row that is added and not committed yet makes every other
writer of the same name wait for the end of that transaction, a request too: the database cannot tell it whether the
name is taken before. So no transaction that goes on to take other rows, and may wait for them, adds the row of a
repository."""
KEPT_WINDOW = timedelta(hours=1)
"""How long after a request kept a pull request in a retired repository the job brings that repository back."""
_HELD: LiteralString = "WITH held AS MATERIALIZED (SELECT c.id{more} FROM hub.covered_repo c WHERE "
_IN_ORDER: LiteralString = ' ORDER BY c.org_id, c.full_name COLLATE "C" FOR NO KEY UPDATE OF c) '
"""Around the condition of a statement that writes the rows of several repositories: it takes the rows it is to write
first, in the order of their names (`KEEP_REPO`), and writes those it holds (`held`). An update alone takes the rows as
it finds them, in no order: it could hold the row of a later name and wait for an earlier one, which a writer that
goes by the names holds while it waits for the later one. A row another writer changed meanwhile is looked at again
under its lock, as an update does."""
REVIVED: LiteralString = (
    _HELD.format(more="") + "c.state = 'retired' AND EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.org_id = c.org_id"
    " AND p.repo_id = c.id AND p.platform AND p.state = 'open' AND ((p.read_at IS NULL AND p.asked_at IS NULL"
    " AND p.created_at > %(since)s) OR (p.due_at > %(since)s AND p.due_at <= %(now)s"
    " AND (p.asked_at IS NULL OR p.asked_at < p.due_at - make_interval(secs => %(again)s)))))"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = c.org_id AND r.unlisted_at IS NULL"
    " AND (r.full_name = c.full_name OR r.github_id = c.github_id))"
    " AND NOT EXISTS (SELECT 1 FROM hub.covered_repo n WHERE n.org_id = c.org_id AND n.github_id = c.github_id"
    " AND n.state <> 'retired')"
    + _IN_ORDER
    + "UPDATE hub.covered_repo c SET state = "
    + _STATE.format(v="c", name="full_name")
    + ", only_created = "
    + _UNHOOKED.format(v="c", name="full_name")
    + ", "
    + _ANEW
    + " FROM held WHERE c.id = held.id RETURNING c.id"
)
"""A retired repository in which a request kept a pull request within `KEPT_WINDOW` that GitHub was never asked for
(`KEEP_NEW_REPO`) starts anew, as `KEEP_REPO` makes it for the job's own walks: with the state and the flag of a new
row. Not a listed core repository, whose reader keeps its rows, and not the old name of a renamed one, as in `KNOWN`.
The window and the first ask end it: a row another job retires again is not brought back for ever.

The same holds for a pull request whose row the hub had already, read or asked for before, when the request made it
one of the platform: `KEEP_PULL` makes that row due at once in a retired repository, and a row that is due within the
window and was not asked for since brings its repository back. A read the reader itself put off is none of these: its
claim and its next try are due a fixed time after the ask (`AGAIN_SECONDS`), so a row whose ask lies closer to its
due time than that counts as asked for. So this ends with the first ask as well, and a read that stays due longer
than the window brings nothing back any more.

The statement cannot tell the reader's own next try from a request that comes soon after an ask: a row GitHub was
asked for within `AGAIN_SECONDS` (300 s) before the request made it due brings nothing back either. The job
`pulls.covered_repos` alone covers that repository again, in its next pass of a minute, as it covers every retired
repository an installation reaches with an open pull request the platform created (`repos._state`)."""
AGAIN_SECONDS = max(store.CLAIM_SECONDS, store.READ_SECONDS)
"""The longest time after an ask at which the reader makes the same pull request due again by itself (`REVIVED`):
300 s. A request that makes a row due within this time after its ask brings its repository back by this job no more
(`REVIVED`)."""
KEEP_PULL: LiteralString = (
    "INSERT INTO hub.covered_pull AS p (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, changed_at, due_at, platform) SELECT v.id, v.org_id, c.id, v.number, %(title)s,"
    " %(unread)s, false, 'open', %(unread)s, %(unread)s, coalesce(v.head,"
    " (SELECT q.head_sha FROM hub.pull_record_pull q"
    " WHERE q.org_id = v.org_id AND q.repo IN (v.repo, v.name) AND q.number = v.number"
    " ORDER BY q.repo = v.name DESC LIMIT 1), repeat('0', 40)), v.at, %(epoch)s, v.at,"
    " %(now)s, true FROM "
    + _ROWS
    + " at timestamptz, fresh timestamptz, seen boolean, github_id bigint, taken_at timestamptz)"
    " JOIN hub.covered_repo c ON c.org_id = v.org_id AND c.full_name = v.name AND "
    + _SAME_REPO
    + " ORDER BY c.id, v.number ON CONFLICT ON CONSTRAINT covered_pull_number DO UPDATE SET platform = true,"
    " due_at = CASE WHEN (SELECT r.state FROM hub.covered_repo r WHERE r.id = p.repo_id) = 'retired' THEN %(now)s"
    " ELSE p.due_at END WHERE NOT p.platform RETURNING p.id"
)
"""The row of a new pull request, due at once; one the hub has already becomes one of the platform and keeps what was
read of it. In a repository that is retired such a row is made due at once as well: nothing reads it there, and the
due read is what brings the repository back (`REVIVED`). The job's own walks bring the repository back before this
statement (`KEEP_REPO`), so only the row a request keeps (`KEEP_NEW_REPO`) finds its repository retired here. The state
is read without a lock of the repository's row.

Nothing is written under a row that is no longer of the repository the registration was judged against (`_SAME_REPO`,
with what `KNOWN` answered of it). In the job's walks `KEEP_REPO` holds the row of each repository of the batch from
its own statement to the end of the transaction, so no other repository takes the name between this comparison and the
commit, and whoever gives the name away afterwards ends this row with the others (`store.OTHER`). A request holds no
row of a repository and waits for none (ADR-1191): its comparison is that of this statement's own read. That is the
limit of the request path (ADR-4518): a writer that gives the name away while the request's transaction is still open
does not see the request's row and does not end it. The row stays under the name as one the platform created, and no
later pass ends it for that reason."""
UNREADY: LiteralString = (
    "UPDATE hub.covered_pull p SET mergeable_current = false, merge_ready = false, changed_at = %(now)s"
    " FROM hub.covered_repo c WHERE c.id = p.repo_id AND p.platform AND p.state = 'open' AND p.merge_ready"
    " AND (c.state <> 'covered' OR c.reconciled_at IS NULL OR LEAST(c.reconciled_at, CASE WHEN c.only_created"
    " THEN p.read_at END) < %(now)s - make_interval(secs => GREATEST(%(stale)s, 2 * c.interval_seconds)))"
)
ENDED: LiteralString = (
    "UPDATE hub.covered_pull u SET state = f.outcome, closed_at = f.at, changed_at = %(now)s, due_at = NULL,"
    " merged_at = CASE WHEN f.outcome = 'merged' THEN f.at END, merge_ready = false"
    " FROM (SELECT p.id, e.outcome, coalesce(e.at, %(now)s) AS at FROM hub.covered_pull p"
    " JOIN hub.covered_repo c ON c.id = p.repo_id CROSS JOIN LATERAL (SELECT k.outcome, k.at FROM ("
    "SELECT CASE WHEN l.outcome IS NOT NULL THEN l.outcome WHEN n.state <> 'open' THEN n.state"
    " WHEN w.state IN ('merged', 'closed') THEN w.state END AS outcome, CASE WHEN l.outcome IS NOT NULL"
    " THEN l.outcome_at WHEN n.state <> 'open' THEN n.github_at ELSE w.checked_at END AS at FROM hub.pr_link_pull n"
    " JOIN hub.pr_link l ON l.wg_id = n.wg_id AND l.epoch = n.epoch AND l.tag = n.tag"
    " LEFT JOIN hub.pr_link_watch w ON w.wg_id = n.wg_id AND w.epoch = n.epoch AND w.tag = n.tag"
    " WHERE n.repo = c.full_name AND n.number = p.number AND n.org_id = p.org_id AND n.named_at >= "
    + store.SINCE
    + " UNION ALL SELECT l.outcome, l.outcome_at FROM hub.pull_record_pull q"
    " JOIN hub.pr_involvement i ON i.id = q.noted_by"
    " JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " WHERE q.org_id = p.org_id AND q.repo = c.full_name AND q.number = p.number"
    " AND coalesce(q.registered_at, q.head_at) >= "
    + store.SINCE
    + " AND NOT EXISTS (SELECT 1 FROM hub.pr_link_pull x WHERE x.wg_id = l.wg_id AND x.epoch = l.epoch"
    " AND x.tag = l.tag)) k ORDER BY k.outcome IS NULL DESC, k.outcome = 'merged' DESC, k.at DESC LIMIT 1) e"
    " WHERE p.platform AND p.state = 'open' AND c.state <> 'covered' AND e.outcome IS NOT NULL) f"
    " WHERE u.id = f.id AND u.state = 'open' RETURNING u.id"
)
"""The end of a link is its outcome, else what the hub read of it itself (`hub.pr_link_pull.state`), else the end a
device's watch reported (`hub.pr_link_watch`). A link that goes on comes first, so it keeps its pull request open. A
link that got the repository's name before another repository took it is one of the pull request of that number there,
and its outcome ends nothing here (`store.SINCE`).

Outside the organization of the hub's own installation no device names a link in the clear, and the registration alone
says which link is the pull request's: the one with the tag of the operation that noted it (`noted_by`)."""
RETIRED: LiteralString = (
    _HELD.format(more="") + "c.only_created AND c.state <> 'retired' AND NOT EXISTS"
    " (SELECT 1 FROM hub.covered_pull p WHERE p.org_id = c.org_id AND p.repo_id = c.id AND p.platform"
    " AND p.state = 'open')"
    " AND NOT EXISTS (SELECT 1 FROM hub.covered_repo o JOIN hub.covered_pull q ON q.org_id = o.org_id"
    " AND q.repo_id = o.id AND q.platform AND q.state = 'open' WHERE o.org_id = c.org_id"
    " AND o.github_id = c.github_id AND o.id <> c.id)"
    + _IN_ORDER
    + "UPDATE hub.covered_repo u SET state = 'retired' FROM held WHERE u.id = held.id"
)
"""A repository of which the hub keeps only what the platform created, and whose last such pull request ended, is
retired.

Not while another row of the same repository, by GitHub's ID, still holds an open pull request the platform created:
GitHub renamed the repository, the job `pulls.covered_repos` added the row of the new name in a transaction of its own
(`repos.add`) and moves the pull requests to it in a later one (`repos.settle`, `settle_moved`). Between the two, a
minute where the later one fails, the new row has no pull request yet, and a pass of this job would retire a
repository whose pull requests are open. A row without GitHub's ID is no such row: it is compared with none."""
_OWN: LiteralString = (
    "(c.org_id <> %(home)s::uuid AND EXISTS (SELECT 1 FROM hub.credential k JOIN hub.github_app a"
    " ON a.identity_id = k.id WHERE k.owner_id = c.org_id AND k.owner_kind = 'org' AND k.kind = 'github'"
    " AND a.installation_id IS NOT NULL))"
)
READERLESS: LiteralString = (
    _HELD.format(more=", " + _OWN + " AS own")
    + "c.state = 'not_installed' AND "
    + _OWN
    + " <> (c.read_failure IS NOT DISTINCT FROM 'not_configured')"
    + _IN_ORDER
    + "UPDATE hub.covered_repo u SET read_failure = CASE WHEN held.own THEN 'not_configured' END FROM held"
    " WHERE u.id = held.id"
)
"""Of the repositories no installation of this hub reaches: whether their organization named an installation of its own
(`agent_hub.github.identities`). This hub reads with the installations of one organization, so it has no reader for that
one; whether that installation reaches the repository is not known. An organization that names or takes back its
installation is followed by the next timed pass."""


@dataclass
class Walk:
    """Where one of the two walks stands; in the process alone, since a pass takes nothing in twice."""

    statement: LiteralString
    at: datetime = EPOCH
    ident: UUID = NOBODY
    caught_up: bool = False
    """Whether it reached the end since the start of the process: what it finds from then on came with an event."""


@dataclass
class _State:
    walks: tuple[Walk, ...] = field(default_factory=lambda: (Walk(INVOLVED), Walk(REGISTERED)))
    wakes: int = 0
    """The wakes so far."""
    seen: int = 0
    """The wakes before the newest pass began: while `wakes` differs, an event brought what a pass finds."""
    late: tuple[tuple[UUID, ...], tuple[UUID, ...]] = ((), ())
    """The pull requests the newest pass took in or ended and the retired repositories it brought back, when no wake
    had announced them by its end, also an end by a failure: what its transactions committed before. They are judged
    when the next pass begins (`_lost`): the wake of a commit is sent after the commit, so the pass may have read what
    a wake on its way announces."""


STATE = _State()


def wake() -> None:
    """Begin the next pass at once, after the commit of what it is to find: a registration, the outcome of a link, or
    a repository the hub can no longer read."""
    STATE.wakes += 1
    wake_job(JOB)


def wake_kept() -> None:
    """After the commit of `keep`: the next pass settles the reason of its repository, and the reader reads the new row
    at once."""
    wake()
    wake_job(READ_JOB)


def keep(connection: Any, org_id: UUID, pull: tuple[str, int], head: str, *, now: datetime, home: str | None) -> bool:
    """Keep the release pull request `pull` (`owner/name`, number) at `head`, which no operation's registration names
    (module docstring); False when the hub keeps it already, a listed core repository's reader included. On the path
    of a request: it takes no lock of a repository's row that exists (`KEEP_NEW_REPO`)."""
    return bool(_take(connection, [(org_id, pull[0].lower(), pull[1], now, now)], now, home, head=head))


def _take(
    connection: Any,
    found: Collection[tuple[UUID, str, int, datetime, datetime]],
    now: datetime,
    home: str | None,
    *,
    head: str | None = None,
) -> list[UUID]:
    """Take the pull requests `found` in, in one transaction; their rows. Each is its organization, repository,
    number, the time of the registration the new row shows, and the time the registration is of (`KNOWN`, `fresh`).
    `home` as in `KEEP_REPO`; `head` is that of the one pull request of `keep`."""
    pulls = _asked(connection, found, now, head)
    # a request (`keep`, the only caller with a head) waits for no holder of a repository's row
    return _write(connection, pulls, now, home, KEEP_REPO if head is None else KEEP_NEW_REPO)


def _asked(
    connection: Any, found: Collection[tuple[UUID, str, int, datetime, datetime]], now: datetime, head: str | None
) -> list[dict[str, Any]]:
    """Those of `found` (`_take`) the hub still has to take in (`KNOWN`), as the rows `_write` writes."""
    once: dict[tuple[UUID, str, int], tuple[datetime, datetime]] = {}
    for org, repo, number, at, fresh in found:  # several registrations of one pull request: the newest one decides
        known = once.get((org, repo, number))
        once[org, repo, number] = (at, fresh if known is None else max(fresh, known[1]))
    asked = [
        {"org_id": str(org), "repo": repo, "number": number, "at": at.isoformat(), "fresh": fresh.isoformat()}
        for (org, repo, number), (at, fresh) in once.items()
    ]
    missing = connection.execute(KNOWN, {"rows": Jsonb(asked)}).fetchall() if asked else []
    if not missing:
        return []
    first: dict[tuple[UUID, str, int], tuple[Any, ...]] = {}
    # the old and the new name of a repository are one: its oldest registration stays
    for org, repo, name, number, *said in sorted(missing, key=lambda row: row[4], reverse=True):
        first[org, name, number] = (repo, *said)
    named = [
        {
            "id": new_id(now),
            "org_id": str(org),
            "repo": repo,
            "name": name,
            "number": number,
            "at": at.isoformat(),
            "fresh": fresh.isoformat(),
            # the repository `KNOWN` judged the registration against, which the write is bound to (`_SAME_REPO`)
            "seen": bool(seen),
            "github_id": ident,
            "taken_at": None if taken is None else taken.isoformat(),
        }
        for (org, name, number), (repo, at, fresh, seen, ident, taken) in first.items()
    ]
    return [{**pull, "head": head} for pull in named]


def _repos_of(pulls: Collection[Mapping[str, Any]], now: datetime, home: str | None) -> dict[str, Any]:
    """What `KEEP_REPO` and `KEEP_NEW_REPO` are asked with: the repositories of these pull requests, each once."""
    names = {(pull["org_id"], pull["name"]): {**pull, "id": new_id(now)} for pull in pulls}
    return {"rows": Jsonb(list(names.values())), "now": now, "home": home}


def _write(
    connection: Any, pulls: Collection[Mapping[str, Any]], now: datetime, home: str | None, repo_rows: LiteralString
) -> list[UUID]:
    """Write the rows of the pull requests `pulls` (`_asked`) and of their repositories (`repo_rows`); the rows of the
    pull requests it wrote."""
    if not pulls:
        return []
    connection.execute(repo_rows, _repos_of(pulls, now, home))
    values = {"rows": Jsonb(list(pulls)), "title": UNREAD_TITLE, "unread": UNREAD, "epoch": EPOCH, "now": now}
    ids = [cast(UUID, row[0]) for row in connection.execute(KEEP_PULL, values).fetchall()]
    if ids:
        connection.execute(store.TASKS, {"ids": ids})
    return ids


def _floor(at: datetime) -> UUID:
    """The smallest UUIDv7 of the moment `at`."""
    return UUID(int=int(at.timestamp() * 1000) << 80)


def _step(pool: Any, walk: Walk, now: datetime, home: str | None) -> tuple[list[UUID], Walk, bool]:
    """One batch of a walk: the pull requests it took in, where the walk stands then, and whether more wait.

    Two transactions. The first reads the batch and adds the rows of the repositories the hub has none of, and ends
    with that (`KEEP_NEW_REPO`): it takes no row that exists, so it waits for no holder of one, and a request that
    registers a pull request of such a repository at the same time waits for this statement alone. The second takes
    the rows of all repositories of the batch, which exist now, and writes the pull requests; it may wait for a
    holder of one of them, and no writer of another name waits for it meanwhile."""
    done: list[UUID] = []
    with transaction(pool) as connection:
        rows = connection.execute(walk.statement, {"at": walk.at, "id": walk.ident, "limit": BATCH}).fetchall()
        pulls = _asked(connection, [tuple(row[2:]) for row in rows if row[2] is not None], now, None)
        if pulls:
            connection.execute(KEEP_NEW_REPO, _repos_of(pulls, now, home))
    if pulls:
        with transaction(pool) as connection:
            done = _write(connection, pulls, now, home, KEEP_REPO)
    if len(rows) == BATCH:
        return done, replace(walk, at=rows[-1][0], ident=rows[-1][1]), True
    behind = now - OVERLAP
    ident = NOBODY if walk.statement is INVOLVED else _floor(behind)
    return done, Walk(walk.statement, behind, ident, caught_up=True), False


@dataclass
class _Found:
    """What the transactions of one pass committed so far. It is kept outside them, so a transaction that fails later
    in the pass loses none of it (`run_job`)."""

    taken: list[UUID] = field(default_factory=list)
    """The pull requests the pass took in."""
    late: list[UUID] = field(default_factory=list)
    """Those it took in or ended that came with an event: a loss of the event path when no wake announced them."""
    back: list[UUID] = field(default_factory=list)
    """The retired repositories it brought back, the same way."""


def run_job(context: Any) -> int:
    """One pass (module docstring); how many pull requests it took in.

    A pass is several transactions, and one of them can fail after others committed. What those committed is found by
    no later pass: a walk stands behind the row it took in, and an ended pull request is open no more. So it is kept
    for the judgement of the next pass whatever ends this one (`_State.late`), and a loss of the event path is logged
    once also when the pass that found it failed afterwards. A failed pass is not taken as begun (`_State.seen`): a
    wake that announced it still announces the pass that tries again."""
    now, scope = context.clock(), github_access.scope_of(context)
    home = None if scope is None else scope.org_id
    wakes = STATE.wakes
    _lost(wakes != STATE.seen)  # what the pass before found: a wake since it began announced it after all
    found = _Found()
    try:
        _pass(context, now, home, found)
    finally:
        # no wake since the pass before began: what this pass committed waits for the judgement of the next one
        timed = STATE.wakes == STATE.seen
        STATE.late = (tuple(found.late), tuple(found.back)) if timed else ((), ())
    STATE.seen = wakes  # a wake that came while the pass ran counts for the next one too
    return len(found.taken)


def _pass(context: Any, now: datetime, home: str | None, found: _Found) -> None:
    """The transactions of one pass. Each adds what it wrote to `found` after its commit, never before: a transaction
    that fails wrote nothing."""
    starts = STATE.walks
    settled = all(start.caught_up for start in starts)  # not the first walk after a start of the hub
    walks = list(starts)
    for place, start in enumerate(starts):
        walk = start
        for _batch in range(BATCHES):
            done, walk, more = _step(context.pool, walk, now, home)
            found.taken += done
            found.late += done if start.caught_up else []
            walks[place] = walk
            STATE.walks = tuple(walks)
            if not more:
                break
    with transaction(context.pool) as connection:
        connection.execute(UNREADY, {"now": now, "stale": STALE_SECONDS})
        ended = [cast(UUID, row[0]) for row in connection.execute(ENDED, {"now": now}).fetchall()]
    found.late += ended if settled else []
    # a transaction of its own: none holds the row of a pull request while it takes that of a repository (`store`).
    # And one for each of the three statements: each takes its rows in the order of the names, the three together
    # would not, so one transaction could hold a later name of the first while the second waits for an earlier one
    with transaction(context.pool) as connection:
        back = [cast(UUID, row[0]) for row in connection.execute(REVIVED, revived_by(now, home)).fetchall()]
    found.back += back if settled else []
    with transaction(context.pool) as connection:
        connection.execute(RETIRED)
    if home is not None:
        with transaction(context.pool) as connection:
            connection.execute(READERLESS, {"home": home})
    if found.taken or back:
        wake_job(READ_JOB)


def revived_by(now: datetime, home: str | None) -> dict[str, Any]:
    """What `REVIVED` is asked with at `now`."""
    return {"now": now, "home": home, "since": now - KEPT_WINDOW, "again": AGAIN_SECONDS}


def _lost(told: bool) -> None:
    """Log what the pass before found that an event should have brought, when no wake announced it (rule E-105 point
    6): the pull requests it took in or ended, and the retired repositories it brought back for a pull request a
    request kept, whose wake (`wake_kept`) never came (`_State.late`). By their IDs, never by a repository's name.

    `told`: a wake came since that pass began. Then the pass read what was committed while its wake was on its way:
    the request that keeps a release pull request commits first and wakes the job afterwards (`wake_kept`), and a timed
    pass between the two finds the row. No event was lost, and nothing is logged. The judgement waits for the next
    pass for this reason, as the relay's does (`agent_hub.webhooks.relay._lost`); a wake names no pull request, so one
    of a later registration counts the same, and the judgement never names what a wake announced."""
    (pulls, repos), STATE.late = STATE.late, ((), ())
    if told:
        return
    if pulls:
        LOG.warning(
            "metric %s pulls=%s: a timed pass took in or ended what no wake announced, the event path lost it",
            LOST_METRIC,
            ",".join(str(pull) for pull in pulls),
        )
    if repos:
        LOG.warning(
            "metric %s repos=%s: a timed pass brought back a retired repository no wake announced,"
            " the event path lost it",
            LOST_METRIC,
            ",".join(str(repo) for repo in repos),
        )


# ------------------------------------------------------------------------------------- what the other parts ask of them

ANSWERED_PULL: LiteralString = "p.updated_at > 'epoch'::timestamptz"
"""That GitHub said something of the covered pull request `p`: the `open` of any other row is what `KEEP_PULL` wrote
without an answer, and no fact."""
READABLE_REPO: LiteralString = "c.state = 'covered'"
"""That the hub reads the covered repository `c`. In any other state GitHub answers the hub no more, so the end of a
pull request would not reach it, and a stored `open` says nothing of the present."""
REPOSITORIES: LiteralString = (
    "SELECT c.full_name, c.id, c.only_created FROM hub.covered_repo c WHERE c.org_id = %(org)s AND "
    + READABLE_REPO
    + " AND EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.org_id = c.org_id"
    " AND p.repo_id = c.id AND p.platform AND p.state = 'open' AND "
    + ANSWERED_PULL
    + ") AND NOT EXISTS (SELECT 1 FROM hub.core_repo r"
    " WHERE r.org_id = c.org_id AND r.full_name = c.full_name AND r.unlisted_at IS NULL) ORDER BY c.full_name"
)
NAMES: LiteralString = (
    "SELECT c.full_name FROM hub.covered_repo c WHERE c.org_id = %(org)s AND EXISTS (SELECT 1 FROM hub.covered_pull p"
    " WHERE p.org_id = c.org_id AND p.repo_id = c.id AND p.platform AND p.state = 'open')"
)
ANSWERED_OF: LiteralString = (
    "SELECT p.id, p.platform AND "
    + READABLE_REPO
    + " FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.id = ANY(%(ids)s) AND "
    + ANSWERED_PULL
)
REASONS: LiteralString = (
    "SELECT f.id, f.why FROM (SELECT p.id, CASE WHEN c.read_failure = 'rate_limited' THEN 'read_throttled'"
    " WHEN c.state <> 'covered' OR c.read_failure IS NOT NULL THEN 'read_failed'"
    " WHEN p.read_at IS NULL AND p.asked_at < %(ended)s THEN 'read_failed' WHEN p.read_at IS NULL THEN 'not_read_yet'"
    " WHEN LEAST(p.due_at, CASE WHEN c.only_created THEN c.due_at END) < %(overdue)s THEN 'read_throttled'"
    " WHEN p.asked_at > p.read_at AND p.asked_at < %(ended)s AND NOT p.mergeable_current THEN 'read_failed' END AS why"
    " FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.id = ANY(%(ids)s) AND p.platform) f"
    " WHERE f.why IS NOT NULL"
)
"""The repository's own mark first (`store.write_paused`, `store.write_failed`). After its first turn a repository has
none for one pull request: one that waits for its read longer than `store.READ_SECONDS` is held by the budget or the
bounds of a pass, and one whose newest read ended without an answer has a merge state that is not current
(`store.write_unread`)."""


def repositories(connection: Any, org_id: UUID) -> list[tuple[str, UUID, bool]]:
    """The repositories outside the core ones with a pull request the platform created that the hub knows to be open, by
    name: the name, the row's ID and whether the hub keeps only such pull requests of it. None it cannot read, and none
    of whose pull requests GitHub answered nothing yet: whether those are open is not known."""
    rows = connection.execute(REPOSITORIES, {"org": org_id}).fetchall()
    return [(str(name), cast(UUID, repo), bool(only)) for name, repo, only in rows]


def names(connection: Any, org_id: UUID) -> frozenset[str]:
    """The repositories of the organization with such an open row, also the retired ones."""
    return frozenset(str(row[0]) for row in connection.execute(NAMES, {"org": org_id}).fetchall())


def answered(connection: Any, pulls: Collection[UUID]) -> dict[UUID, bool]:
    """Those of the covered pull requests `pulls` GitHub said something of, each with whether it counts by itself: the
    platform created it, and the hub reads its repository."""
    return dict(connection.execute(ANSWERED_OF, {"ids": list(pulls)}).fetchall())


def reasons(connection: Any, pulls: Sequence[UUID], now: datetime) -> dict[UUID, str]:
    """Why the row of a pull request the platform created is not GitHub's present answer, as a step of
    `agent_hub.coordinator.nextstep`: never read, held by the rate limit, or not readable. None for the others."""
    asked = {
        "ids": list(pulls),
        "ended": now - timedelta(seconds=READING_SECONDS),
        "overdue": now - timedelta(seconds=store.READ_SECONDS),
    }
    return dict(connection.execute(REASONS, asked).fetchall())


# ------------------------------------------------------------------------------------ the reader of such a repository

MARK: LiteralString = (
    "UPDATE hub.covered_pull p SET due_at = LEAST(coalesce(p.due_at, 'infinity'), GREATEST(%(now)s,"
    " coalesce(p.asked_at + make_interval(secs => %(every)s), %(now)s))) WHERE p.org_id = %(org)s"
    " AND p.repo_id = %(repo)s AND p.platform AND p.state = 'open' RETURNING p.updated_at"
)
RECHECKED: LiteralString = (
    "UPDATE hub.covered_repo SET reconciled_at = %(started)s, incomplete_since = NULL, interval_seconds = %(interval)s,"
    " due_at = %(due)s WHERE id = %(id)s AND only_created"
)
ANSWERED: LiteralString = (
    "UPDATE hub.covered_repo SET state = 'covered', read_at = %(now)s, read_error = NULL, read_failure = NULL"
    " WHERE id = %(id)s AND only_created AND state IN ('covered', 'forbidden')"
)


def mark(connection: Any, repo: store.Repo, now: datetime) -> datetime | None:
    """Every open pull request of the repository the platform created is due for a full read, each at most once in
    `store.READ_SECONDS`; the newest change of one of them."""
    asked = {"org": repo.org_id, "repo": repo.id, "now": now, "every": store.READ_SECONDS}
    return max((row[0] for row in connection.execute(MARK, asked).fetchall()), default=None)


def write_rechecked(connection: Any, repo: store.Repo, started: datetime, interval: int) -> None:
    """The pull requests of the repository are due since `started` (`mark`); the next time follows the lane."""
    due = started + timedelta(seconds=interval)
    connection.execute(RECHECKED, {"id": repo.id, "started": started, "interval": interval, "due": due})


def write_answered(connection: Any, repo: store.Repo, now: datetime) -> None:
    """GitHub answered a read of a pull request: it shows the repository, also one it refused before."""
    connection.execute(ANSWERED, {"id": repo.id, "now": now})


_ENDED_LATELY: LiteralString = (
    " p.org_id = %(org)s AND p.platform AND p.state = 'closed' AND p.closed_at > %(since)s"
    " AND coalesce(p.asked_at, '-infinity') <= %(before)s"
)
QUIET_REPOS: LiteralString = (
    "SELECT "
    + store.REPO_COLUMNS
    + " FROM hub.covered_repo c WHERE c.id IN (SELECT p.repo_id FROM hub.covered_pull p WHERE"
    + _ENDED_LATELY
    + ") AND c.state IN ('covered', 'retired') AND NOT EXISTS (SELECT 1 FROM hub.github_hook h WHERE h.kind = 'owner'"
    " AND h.owner = split_part(c.full_name, '/', 1) AND (h.retired_at IS NULL OR h.retired_at > %(now)s))"
)
"""The repositories no webhook tells of with a closed pull request to ask for."""
REOPENED: LiteralString = (
    "SELECT p.repo_id, p.number FROM hub.covered_pull p WHERE"
    + _ENDED_LATELY
    + " AND p.repo_id = ANY(%(repos)s) ORDER BY p.asked_at NULLS FIRST, p.id LIMIT %(limit)s"
)
ASKED: LiteralString = (
    "UPDATE hub.covered_pull SET asked_at = %(now)s WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND state = 'closed'"
)
REVIVE: LiteralString = (
    "UPDATE hub.covered_repo c SET state = 'covered', only_created = true, due_at = %(now)s, read_at = %(now)s,"
    " reconciled_at = NULL, incomplete_since = NULL, read_error = NULL, read_failure = NULL WHERE c.id = %(id)s"
    " AND c.state = 'retired' AND EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.org_id = c.org_id"
    " AND p.repo_id = c.id AND p.platform AND p.state = 'open')"
)


def _lately(org_id: UUID | str, now: datetime) -> dict[str, Any]:
    before = now - timedelta(seconds=REOPENED_SECONDS)
    return {"org": org_id, "now": now, "since": now - REOPENED_WINDOW, "before": before}


def quiet_repositories(connection: Any, org_id: UUID | str, now: datetime) -> list[store.Repo]:
    """The repositories without an owner webhook, also retired ones, with a closed pull request the platform created
    that GitHub is asked for again now (module docstring, "Reopened")."""
    return [store.Repo(*row) for row in connection.execute(QUIET_REPOS, _lately(org_id, now)).fetchall()]


def reopened(connection: Any, org_id: UUID | str, repos: Collection[UUID], now: datetime) -> list[tuple[UUID, int]]:
    """The closed pull requests of `repos` a pass asks GitHub for, the one asked longest ago first; each counts as asked
    from now on, whatever GitHub answers: `asked_at` is all a failed ask moves."""
    asked = {**_lately(org_id, now), "repos": list(repos), "limit": REOPENED_MAX}
    found = [(cast(UUID, repo), int(number)) for repo, number in connection.execute(REOPENED, asked).fetchall()]
    for repo, number in found:
        connection.execute(ASKED, {"repo": repo, "number": number, "now": now})
    return found


def revive(connection: Any, repo: store.Repo, now: datetime) -> None:
    """A retired repository with an open pull request the platform created is read again."""
    connection.execute(REVIVE, {"id": repo.id, "now": now})


# ------------------------------------------------------------------------------------------------- the set of the hub

FLAG: LiteralString = (
    "UPDATE hub.covered_repo c SET only_created = NOT c.only_created, due_at = %(now)s, reconciled_at = NULL,"
    " incomplete_since = NULL WHERE c.org_id = %(org)s AND c.full_name = ANY(%(names)s::text[])"
    " AND c.state <> 'retired' AND c.only_created = (split_part(c.full_name, '/', 1) = ANY(%(active)s::text[]))"
)
"""Among the rows `names` alone, which the job holds already (`settle`): an update takes the rows it finds in no order
of their names, so one of all rows of the organization would wait for a row a batch of this module's own job holds
(`KEEP_REPO`, in the order of the names) while that batch waits for a row the job holds."""
MOVED: LiteralString = (
    "UPDATE hub.covered_pull p SET repo_id = n.id, due_at = %(now)s FROM hub.covered_repo o, hub.covered_repo n,"
    " jsonb_to_recordset(%(rows)s) AS v(old text, new text) WHERE o.org_id = %(org)s AND o.full_name = v.old"
    " AND n.org_id = o.org_id AND n.full_name = v.new AND p.repo_id = o.id AND p.platform AND p.state = 'open'"
    " AND NOT EXISTS (SELECT 1 FROM hub.covered_pull x WHERE x.repo_id = n.id AND x.number = p.number)"
)
JOINED: LiteralString = (
    "WITH pair AS MATERIALIZED (SELECT p.id AS old, x.id AS new FROM jsonb_to_recordset(%(rows)s) AS v(old text,"
    " new text) JOIN hub.covered_repo o ON o.org_id = %(org)s AND o.full_name = v.old"
    " JOIN hub.covered_repo n ON n.org_id = o.org_id AND n.full_name = v.new"
    " JOIN hub.covered_pull p ON p.repo_id = o.id AND p.platform AND p.state = 'open'"
    " JOIN hub.covered_pull x ON x.repo_id = n.id AND x.number = p.number)"
    " UPDATE hub.covered_pull u SET platform = (u.id = pair.new) FROM pair WHERE u.id IN (pair.old, pair.new)"
)
"""A delivery stored the pull request under the new name before the rename was settled: that row is the newer one, so it
keeps its state and is the platform's from now on, and the one under the old name is so no longer."""


def flagged(only_created: bool, full_name: str, active: Collection[str]) -> bool:
    """Whether `FLAG` changes the row of a repository that is not retired: it keeps only what the platform created
    although a webhook of its owner is active, or every pull request although none is."""
    return only_created == (full_name.partition("/")[0] in active)


def settle(connection: Any, org_id: UUID, active: Collection[str], names: Collection[str], now: datetime) -> None:
    """What the job `pulls.covered_repos` settles of these repositories after it wrote its rows: `only_created` follows
    the owners of the active webhooks (`active`), in the rows `names`, which the job holds (`FLAG`, `flagged`). It
    writes rows of repositories alone, so it runs before the job writes a row of a pull request (`store`, "The order
    of the rows"); it reads no pull request."""
    if names:
        connection.execute(FLAG, {"org": org_id, "active": sorted(active), "names": sorted(names), "now": now})


def settle_moved(connection: Any, org_id: UUID, moved: Mapping[str, str], now: datetime) -> None:
    """The rows of the pull requests of a repository GitHub renamed follow its new name (`moved`, by the old one),
    after every row of a repository of the pass is written."""
    if moved:
        rows = [{"old": old, "new": new} for old, new in sorted(moved.items())]
        connection.execute(JOINED, {"org": org_id, "rows": Jsonb(rows)})
        connection.execute(MOVED, {"org": org_id, "rows": Jsonb(rows), "now": now})
