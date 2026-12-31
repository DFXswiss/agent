"""The pull requests the platform created, in every repository (ADR-4675).

The hub keeps the state of each of them, whatever repository it is in: a core repository's own reader keeps its rows
(`hub.core_pull`), and every other one has a row of `hub.covered_pull` with `platform` set.

**The signal** is a device's involvement row of `github.create_pull_request` (`hub.pr_involvement`, role `created`, or
`adopted` where the operation found the pull request open already), because every pull request a task creates gets one
in the clear by one of two tables: its tag is named by the device (`hub.pr_link_pull`, `source` `device`), or it is
registered with its head (`hub.pull_record_pull`). A name a member gives proves no creation. One whose repository no
device named is an opaque tag to the hub and cannot be kept.

The job `pulls.covered_created` (`run_job`) runs when such a row was registered (`wake`), and every `PASS_SECONDS` as
the safety net:

1. **Take in** (`_take`): it walks over both tables from the oldest row on, `BATCH` rows a statement, so the pull
   requests from before this job are taken in too; at the end it stays `OVERLAP` behind the present, for a registration
   that committed late. A new row says what the hub knows without GitHub: repository, number, the task and, where it is
   registered, the head. Its `updated_at` is the epoch, so every answer of GitHub is newer, and it is due at once. One
   the platform already knows as ended is left out.
2. **Its repository** gets a row of `hub.covered_repo`. Without an owner webhook it is `only_created`: the hub reads
   the platform's own pull requests one by one (`mark`) and never lists the others.
3. **Never ready by an old answer** (`UNREADY`): where the hub cannot read the repository, or its newest answer is too
   old, the stored merge state is not current.
4. **Ended elsewhere** (`ENDED`): in a repository the hub cannot read, the end a device reported of the link counts.
5. A repository whose last such pull request ended is `retired` (`RETIRED`).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.db.pool import transaction
from agent_hub.jobs import wake as wake_job
from agent_hub.pulls.covered import store
from agent_hub.pulls.sync import new_id

JOB = "pulls.covered_created"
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

INVOLVED: LiteralString = (
    "WITH part AS MATERIALIZED (SELECT i.created_at, i.id, i.wg_id, i.epoch, i.tag, i.at, i.session_id"
    " FROM hub.pr_involvement i WHERE i.role IN ('created', 'adopted') AND (i.created_at, i.id) > (%(at)s, %(id)s)"
    " ORDER BY i.created_at, i.id LIMIT %(limit)s)"
    " SELECT p.created_at, p.id, n.org_id, n.repo, n.number, p.at FROM part p LEFT JOIN hub.pr_link_pull n"
    " ON n.wg_id = p.wg_id AND n.epoch = p.epoch AND n.tag = p.tag AND n.source = 'device' AND p.session_id IS NOT NULL"
    " ORDER BY p.created_at, p.id"
)
"""One batch of the registrations of a creation after a place (index `pr_involvement_created`), each with the pull
request its tag names, null without one."""
REGISTERED: LiteralString = (
    "WITH part AS MATERIALIZED (SELECT q.id, q.org_id, q.repo, q.number, q.noted_by, q.created_at"
    " FROM hub.pull_record_pull q WHERE q.id > %(id)s ORDER BY q.id LIMIT %(limit)s)"
    " SELECT p.created_at, p.id, CASE WHEN EXISTS (SELECT 1 FROM hub.pr_involvement n JOIN hub.pr_involvement i"
    " ON i.wg_id = n.wg_id AND i.epoch = n.epoch AND i.tag = n.tag AND i.role IN ('created', 'adopted')"
    " AND i.session_id IS NOT NULL WHERE n.id = p.noted_by) THEN p.org_id END, p.repo, p.number, p.created_at"
    " FROM part p ORDER BY p.id"
)
"""One batch of the pull requests registered with their head, without an organization where no creation is known: the
newest registration may be a push, so the creation is looked up by its tag."""
_ROWS: LiteralString = "jsonb_to_recordset(%(rows)s) AS v(id uuid, org_id uuid, repo text, name text, number integer,"
KNOWN: LiteralString = (
    "SELECT v.org_id, v.repo, coalesce(m.full_name, v.repo), v.number, v.at FROM "
    + _ROWS
    + " at timestamptz) LEFT JOIN hub.covered_repo o ON o.org_id = v.org_id AND o.full_name = v.repo"
    " LEFT JOIN LATERAL (SELECT n.full_name FROM hub.covered_repo n WHERE o.state = 'retired' AND n.org_id = o.org_id"
    " AND n.github_id = o.github_id AND n.state <> 'retired' ORDER BY n.full_name LIMIT 1) m ON true"
    " LEFT JOIN hub.covered_repo c ON c.org_id = v.org_id AND c.full_name = coalesce(m.full_name, v.repo)"
    " LEFT JOIN hub.covered_pull p ON p.repo_id = c.id AND p.number = v.number"
    " WHERE (p.id IS NULL OR NOT p.platform OR (p.state = 'open' AND c.state = 'retired'))"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = v.org_id AND r.unlisted_at IS NULL"
    " AND (r.full_name = v.repo OR r.github_id = o.github_id))"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link_pull e JOIN hub.pr_link l ON l.wg_id = e.wg_id AND l.epoch = e.epoch"
    " AND l.tag = e.tag WHERE e.repo = v.repo AND e.number = v.number AND e.org_id = v.org_id"
    " AND (l.outcome IS NOT NULL OR e.state IN ('merged', 'closed')))"
)
"""Those of a batch the hub still has to take in, each with the present name of its repository: not the ones it has, not
those of a listed core repository, whose reader keeps them, and not those the platform knows as ended."""
KEEP_REPO: LiteralString = (
    "INSERT INTO hub.covered_repo AS c (id, org_id, full_name, state, only_created, due_at, first_seen_at)"
    " SELECT v.id, v.org_id, v.name, CASE WHEN EXISTS (SELECT 1 FROM hub.installation_reach i"
    " WHERE i.org_id = v.org_id AND v.name = ANY(i.repos)) THEN 'covered' ELSE 'not_installed' END,"
    " NOT EXISTS (SELECT 1 FROM hub.github_hook h WHERE h.kind = 'owner' AND h.owner = split_part(v.name, '/', 1)"
    " AND (h.retired_at IS NULL OR h.retired_at > %(now)s)), %(now)s, %(now)s FROM "
    + _ROWS
    + " at timestamptz) ORDER BY v.org_id, v.name ON CONFLICT ON CONSTRAINT covered_repo_name DO UPDATE"
    " SET state = EXCLUDED.state, only_created = EXCLUDED.only_created, due_at = EXCLUDED.due_at, reconciled_at = NULL,"
    " incomplete_since = NULL, read_error = NULL, read_failure = NULL WHERE c.state = 'retired'"
)
"""The repository of a new row; one that is no longer retired starts anew, and any other keeps its state."""
KEEP_PULL: LiteralString = (
    "INSERT INTO hub.covered_pull AS p (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, changed_at, due_at, platform) SELECT v.id, v.org_id, c.id, v.number, %(title)s,"
    " %(unread)s, false, 'open', %(unread)s, %(unread)s, coalesce((SELECT q.head_sha FROM hub.pull_record_pull q"
    " WHERE q.org_id = v.org_id AND q.repo = v.repo AND q.number = v.number), repeat('0', 40)), v.at, %(epoch)s, v.at,"
    " %(now)s, true FROM "
    + _ROWS
    + " at timestamptz) JOIN hub.covered_repo c ON c.org_id = v.org_id AND c.full_name = v.name"
    " ORDER BY c.id, v.number ON CONFLICT ON CONSTRAINT covered_pull_number DO UPDATE SET platform = true"
    " WHERE NOT p.platform RETURNING p.id"
)
UNREADY: LiteralString = (
    "UPDATE hub.covered_pull p SET mergeable_current = false, merge_ready = false, changed_at = %(now)s"
    " FROM hub.covered_repo c WHERE c.id = p.repo_id AND p.platform AND p.state = 'open' AND p.merge_ready"
    " AND (c.state <> 'covered' OR c.reconciled_at IS NULL OR LEAST(c.reconciled_at, CASE WHEN c.only_created"
    " THEN p.read_at END) < %(now)s - make_interval(secs => GREATEST(%(stale)s, 2 * c.interval_seconds)))"
)
ENDED: LiteralString = (
    "UPDATE hub.covered_pull u SET state = f.outcome, closed_at = f.at, changed_at = %(now)s, due_at = NULL,"
    " merged_at = CASE WHEN f.outcome = 'merged' THEN f.at END, merge_ready = false"
    " FROM (SELECT p.id, e.outcome, e.at FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id"
    " CROSS JOIN LATERAL (SELECT l.outcome, coalesce(l.outcome_at, %(now)s) AS at FROM hub.pr_link_pull n"
    " JOIN hub.pr_link l ON l.wg_id = n.wg_id AND l.epoch = n.epoch AND l.tag = n.tag WHERE n.repo = c.full_name"
    " AND n.number = p.number AND n.org_id = p.org_id AND l.outcome IN ('merged', 'closed')"
    " ORDER BY l.outcome = 'merged' DESC, l.outcome_at DESC LIMIT 1) e"
    " WHERE p.platform AND p.state = 'open' AND c.state <> 'covered') f WHERE u.id = f.id AND u.state = 'open'"
)
RETIRED: LiteralString = (
    "UPDATE hub.covered_repo c SET state = 'retired' WHERE c.only_created AND c.state <> 'retired' AND NOT EXISTS"
    " (SELECT 1 FROM hub.covered_pull p WHERE p.org_id = c.org_id AND p.repo_id = c.id AND p.platform"
    " AND p.state = 'open')"
)


@dataclass
class Walk:
    """Where one of the two walks stands; in the process alone, since a pass takes nothing in twice."""

    statement: LiteralString
    at: datetime = EPOCH
    ident: UUID = NOBODY


@dataclass
class _State:
    walks: tuple[Walk, ...] = field(default_factory=lambda: (Walk(INVOLVED), Walk(REGISTERED)))


STATE = _State()


def wake() -> None:
    """Begin the next pass at once: a pull request the platform created was registered and committed."""
    wake_job(JOB)


def _take(connection: Any, found: Collection[tuple[UUID, str, int, datetime]], now: datetime) -> int:
    """Take the pull requests `found` (organization, repository, number and time of the registration) in; how many."""
    once = {(org, repo, number): at for org, repo, number, at in found}
    asked = [
        {"org_id": str(org), "repo": repo, "number": number, "at": at.isoformat()}
        for (org, repo, number), at in once.items()
    ]
    missing = connection.execute(KNOWN, {"rows": Jsonb(asked)}).fetchall() if asked else []
    if not missing:
        return 0
    pulls = [
        {"id": new_id(now), "org_id": str(org), "repo": repo, "name": name, "number": number, "at": at.isoformat()}
        for org, repo, name, number, at in missing
    ]
    names = {(pull["org_id"], pull["name"]): {**pull, "id": new_id(now)} for pull in pulls}
    connection.execute(KEEP_REPO, {"rows": Jsonb(list(names.values())), "now": now})
    values = {"rows": Jsonb(pulls), "title": UNREAD_TITLE, "unread": UNREAD, "epoch": EPOCH, "now": now}
    ids = [row[0] for row in connection.execute(KEEP_PULL, values).fetchall()]
    if ids:
        connection.execute(store.TASKS, {"ids": ids})
    return len(ids)


def _floor(at: datetime) -> UUID:
    """The smallest UUIDv7 of the moment `at`."""
    return UUID(int=int(at.timestamp() * 1000) << 80)


def _step(connection: Any, walk: Walk, now: datetime) -> tuple[int, Walk, bool]:
    """One batch of a walk: how many pull requests it took in, where the walk stands then, and whether more wait."""
    rows = connection.execute(walk.statement, {"at": walk.at, "id": walk.ident, "limit": BATCH}).fetchall()
    done = _take(connection, [tuple(row[2:]) for row in rows if row[2] is not None], now)
    if len(rows) == BATCH:
        return done, Walk(walk.statement, rows[-1][0], rows[-1][1]), True
    behind = now - OVERLAP
    return done, Walk(walk.statement, behind, NOBODY if walk.statement is INVOLVED else _floor(behind)), False


def run_job(context: Any) -> int:
    """One pass (module docstring); how many pull requests it took in."""
    now, taken = context.clock(), 0
    walks = list(STATE.walks)
    for place, start in enumerate(STATE.walks):
        walk = start
        for _batch in range(BATCHES):
            with transaction(context.pool) as connection:
                done, walk, more = _step(connection, walk, now)
            taken += done
            walks[place] = walk
            STATE.walks = tuple(walks)
            if not more:
                break
    with transaction(context.pool) as connection:
        connection.execute(UNREADY, {"now": now, "stale": STALE_SECONDS})
        connection.execute(ENDED, {"now": now})
        connection.execute(RETIRED)
    return taken


# ------------------------------------------------------------------------------------- what the other parts ask of them

REPOSITORIES: LiteralString = (
    "SELECT c.full_name, c.id, c.only_created FROM hub.covered_repo c WHERE c.org_id = %(org)s"
    " AND c.state <> 'retired' AND EXISTS (SELECT 1 FROM hub.covered_pull p WHERE p.org_id = c.org_id"
    " AND p.repo_id = c.id AND p.platform AND p.state = 'open') AND NOT EXISTS (SELECT 1 FROM hub.core_repo r"
    " WHERE r.org_id = c.org_id AND r.full_name = c.full_name AND r.unlisted_at IS NULL) ORDER BY c.full_name"
)
NAMES: LiteralString = (
    "SELECT c.full_name FROM hub.covered_repo c WHERE c.org_id = %(org)s AND EXISTS (SELECT 1 FROM hub.covered_pull p"
    " WHERE p.org_id = c.org_id AND p.repo_id = c.id AND p.platform AND p.state = 'open')"
)
AMONG: LiteralString = "SELECT p.id FROM hub.covered_pull p WHERE p.id = ANY(%(ids)s) AND p.platform"
REASONS: LiteralString = (
    "SELECT p.id, CASE WHEN c.read_failure = 'rate_limited' THEN 'read_throttled' WHEN c.state = 'covered'"
    " AND c.read_failure IS NULL THEN 'not_read_yet' ELSE 'read_failed' END FROM hub.covered_pull p"
    " JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.id = ANY(%(ids)s) AND p.platform"
    " AND (p.read_at IS NULL OR c.state <> 'covered' OR c.read_failure IS NOT NULL)"
)


def repositories(connection: Any, org_id: UUID) -> list[tuple[str, UUID, bool]]:
    """The repositories outside the core ones with an open pull request the platform created, by name: the name, the
    row's ID and whether the hub keeps only such pull requests of it. Whatever the hub can read of them."""
    rows = connection.execute(REPOSITORIES, {"org": org_id}).fetchall()
    return [(str(name), cast(UUID, repo), bool(only)) for name, repo, only in rows]


def names(connection: Any, org_id: UUID) -> frozenset[str]:
    """The repositories of the organization with such an open row, also the retired ones."""
    return frozenset(str(row[0]) for row in connection.execute(NAMES, {"org": org_id}).fetchall())


def among(connection: Any, pulls: Collection[UUID]) -> set[UUID]:
    """Those of the covered pull requests `pulls` the platform created."""
    return {row[0] for row in connection.execute(AMONG, {"ids": list(pulls)}).fetchall()}


def reasons(connection: Any, pulls: Sequence[UUID]) -> dict[UUID, str]:
    """Why the row of a pull request the platform created is not GitHub's present answer, as a step of
    `agent_hub.coordinator.nextstep`: never read, held by the rate limit, or not readable. None for the others."""
    return dict(connection.execute(REASONS, {"ids": list(pulls)}).fetchall())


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


# ------------------------------------------------------------------------------------------------- the set of the hub

FLAG: LiteralString = (
    "UPDATE hub.covered_repo c SET only_created = NOT c.only_created, due_at = %(now)s, reconciled_at = NULL,"
    " incomplete_since = NULL WHERE c.org_id = %(org)s AND c.state <> 'retired'"
    " AND c.only_created = (split_part(c.full_name, '/', 1) = ANY(%(active)s::text[]))"
)
MOVED: LiteralString = (
    "UPDATE hub.covered_pull p SET repo_id = n.id, due_at = %(now)s FROM hub.covered_repo o, hub.covered_repo n,"
    " jsonb_to_recordset(%(rows)s) AS v(old text, new text) WHERE o.org_id = %(org)s AND o.full_name = v.old"
    " AND n.org_id = o.org_id AND n.full_name = v.new AND p.repo_id = o.id AND p.platform AND p.state = 'open'"
    " AND NOT EXISTS (SELECT 1 FROM hub.covered_pull x WHERE x.repo_id = n.id AND x.number = p.number)"
)


def settle(connection: Any, org_id: UUID, active: Collection[str], moved: Mapping[str, str], now: datetime) -> None:
    """What the job `pulls.covered_repos` settles of these repositories after it wrote its rows: `only_created` follows
    the owners of the active webhooks (`active`), and the rows of a repository GitHub renamed follow its new name
    (`moved`, by the old one)."""
    if moved:
        rows = [{"old": old, "new": new} for old, new in sorted(moved.items())]
        connection.execute(MOVED, {"org": org_id, "rows": Jsonb(rows), "now": now})
    connection.execute(FLAG, {"org": org_id, "active": sorted(active), "now": now})
