"""The two review buttons of a release pull request `staging` -> `main` (docs/platform/pull-request-records.md, "How a
release is recorded"): `view` answers `GET /v1/orgs/{org}/release-reviews`, `across` answers
`GET /v1/me/release-reviews` for every organization of the person, and `start` makes the new task of a `POST /v1/tasks`
with `release_review` one review, in the task's transaction.

**The state of a review** is the one of exactly the pull request's present head. While the newest review of the type the
pull request has at that head has no result, it is shown: running or unfinished. Else the finished review that decides
for the commit is, whichever pull request it was started from (`review_runs.DECIDES`): a release gate reads the result
from the commit, so the page shows what the gate counts, and a failure of another release pull request of the same head
is reviewed again from here too. Without one, the newest finished review of an older head of the pull request is
`outdated`, and without that it is `not_started`. Only a release record makes a review `passed` or `failed`.

**Unfinished** is read, never stored (`_why`): a running review whose task is closed, whose newest main session failed
or was stopped, or which rests - the main session is idle, no subagent works, no operation is open and nothing happened
for `IDLE`. A question to a person holds nothing open, because nobody can answer it (`review_runs`). A review a person
replaced (`ended`) is unfinished as well. A session that goes on by itself is `running` again until it is replaced.

**The range.** A release review reads from the tip of `main`; a security review reads from the head of the newest
finished security review of this pull request at another head (`builds_on`), else from the tip of `main`. That tip is
what the hub keeps of the branch, else the base GitHub's current merge answer was computed for. Nothing asks GitHub
(rule E-93).

**No fork.** `hub.core_pull.release` says only that the head branch is named like one of the release branches. A pull
request whose kept facts of any head call it a fork's is no release: GitHub fixes the head repository when a pull
request is opened. The hub builds these facts by itself only for the release of the platform's own repository
(`automerge.hubfacts`), elsewhere once a task, a merge request or a review record names the pull request, so a new
release has none at first; until then a review starts only while the head is the kept tip of the repository's own
`staging` (`_Pull.own`).

**Where the person may release.** `start_in` names the workgroups of the person's live grants whether a task links the
pull request or not, and for a closed one too: the page of the pull request shows the release approval of exactly these
and of the person's own act (ADR-1821, section 15). It names at most `START_IN_MAX`, the one of the bound production
target first and then those with another live deploy target, and a review starts in the first one.

**The start** (`start`): the person has a live grant to merge the repository into `main` in the task's workgroup (`403
forbidden`, `no_grant`), the pull request is open and known to be the repository's own (`409 conflict`, `not_open`), the
request names the present head (`stale_head`) and the base, the range and the earlier review `view` answers now
(`stale_base`), the state is none of `running` and `passed` (`exists`), and the hub takes release records
(`records_off`: without them the session could only post its text). An unfinished review is ended in the same
transaction, so it takes no result any more; its row is marked, and a job closes its task (`review_close`, ADR-1191).
Who may ask at all - a person or their agent with full access, never the agent of a session - is the caller's check
(`agent_hub.tasks.service`); `user` is the person in both cases, so the grant is always the person's.

**Lock order** as everywhere: the global audit lock, the pull request's row, the reviews. All starts hold the audit
lock, so of two at once the second finds the first; the index `release_review_running` says the same. Every writer of a
task, a session, an operation and a review holds it too, so what the start reads once under it stays true until its
commit; the pull request, whose reader takes no such lock, has its row held (`_PULL_HELD`).
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, append_audits
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.deploy import targets as deploy_targets
from agent_hub.errors import HubError
from agent_hub.events.paging import CURSOR_MAX
from agent_hub.events.routes import parse_count
from agent_hub.features import Switches
from agent_hub.merging import grants
from agent_hub.orgs import rights
from agent_hub.pulls import frames
from agent_hub.records import kinds
from agent_hub.release import review_runs, totals, trust
from agent_hub.release.review_runs import DECIDES, ENDED, FAILED, PASSED, RUNNING, Run
from agent_hub.sessions.derive import CLOSED, SUSPENDED
from agent_hub.sessions.derive import FAILED as SESSION_FAILED
from agent_hub.sessions.derive import IDLE as SESSION_IDLE
from agent_hub.sessions.derive import STOPPED as SESSION_STOPPED
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
BASE = "main"
RELEASE_REVIEW, SECURITY_REVIEW = "release_review", "security_review"
TYPES = (RELEASE_REVIEW, SECURITY_REVIEW)
"""The reviews of a release, in the order of the answer."""
NOT_STARTED, UNFINISHED, OUTDATED = "not_started", "unfinished", "outdated"
STARTABLE = frozenset({NOT_STARTED, FAILED, UNFINISHED, OUTDATED})
TASK_CLOSED = "task_closed"
"""Why a review is unfinished whose task is closed already: nothing is left to close when it is replaced."""
IDLE = timedelta(minutes=15)
"""How long nothing happens in a resting review before it counts as unfinished."""
START_IN_MAX = 10
"""The most workgroups the answer names where the person may start one."""

PART_REVIEWS, PART_PLACES = "reviews", "places"
PARTS = (PART_REVIEWS, PART_PLACES)
"""The lists of `across`, each read on by itself."""
PAGE_MAX = 10
"""The most entries of a page of `across`, so the work of one answer is that of ten organizations."""

_FACTS = (
    "p.repo_id, r.full_name, p.number, p.state = 'open' AS is_open, p.head_sha,"
    " coalesce(b.head_sha, CASE WHEN p.mergeable_current THEN p.mergeable_base_sha END) AS base_sha,"
    " coalesce(f.facts ->> 'fork' = 'false', false) OR coalesce(o.head_sha = p.head_sha, false) AS is_own"
)
_RELEASE = (
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s AND p.org_id = r.org_id"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = p.base AND b.unlisted_at IS NULL"
    " LEFT JOIN hub.core_branch o ON o.repo_id = r.id AND o.name = p.head AND o.unlisted_at IS NULL"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    f" WHERE r.full_name = lower(%(repo)s){totals.IS_RELEASE}"
)
_PULL = f"SELECT {_FACTS} FROM hub.core_repo r{_RELEASE} AND r.org_id = %(org)s"
"""The release pull request by the repository's name and its number (`core_repo_listed_name`,
`core_pull_repo_id_number_key`) with the tip of its base and whether its head is known to be the repository's own; none
for a fork's (module docstring)."""
_PULL_HELD = _PULL + " FOR NO KEY UPDATE OF p"
_MEMBER = f" AND m.principal_id = %(person)s{totals.MEMBER}"
"""The organizations of the person (`rights.ORG_MEMBER`)."""
_KEPT = (
    f"WITH kept AS MATERIALIZED (SELECT (p.state <> 'open')::int AS rank, r.org_id, {_FACTS}"
    f" FROM hub.org_member m JOIN hub.core_repo r ON r.org_id = m.org_id{_RELEASE}{_MEMBER}),"
    " page AS (SELECT rank, org_id, repo_id, full_name, number, is_open, head_sha, base_sha, is_own FROM kept"
    " WHERE (rank, org_id) > (%(rank)s, %(id)s) ORDER BY rank, org_id LIMIT %(limit)s)"
    " SELECT stored.total, page.rank, page.org_id, page.repo_id, page.full_name, page.number, page.is_open,"
    " page.head_sha, page.base_sha, page.is_own"
    f" FROM (SELECT {totals.REVIEWS} AS total) stored LEFT JOIN page ON true ORDER BY page.rank, page.org_id"
)
"""`_PULL` in every organization of the person that keeps the release (`org_member_principal`, then the indexes of
`_PULL` per organization): their stored number and a page behind the cursor, those where it is open first."""
_COLUMNS = "v.task_id, v.wg_id, v.state, v.findings, v.record_id, v.head_sha, v.created_at, v.updated_at"
_NEWEST = (
    f"SELECT {_COLUMNS} FROM hub.release_review_run v WHERE v.repo_id = q.repo AND v.number = q.number"
    " AND v.type = k.type AND {which} ORDER BY v.created_at DESC, v.task_id DESC LIMIT 1"
)
_RUNS = (
    "SELECT h.*, e.*, d.* FROM unnest(%(repos)s::uuid[], %(numbers)s::int[], %(heads)s::text[])"
    " WITH ORDINALITY AS q(repo, number, head, line)"
    " CROSS JOIN unnest(%(types)s::text[]) WITH ORDINALITY AS k(type, place)"
    f" LEFT JOIN LATERAL ({_NEWEST.format(which='v.head_sha = q.head')}) h ON true"
    " LEFT JOIN LATERAL ("
    + _NEWEST.format(which="v.head_sha <> q.head AND v.state IN ('passed', 'failed')")
    + f") e ON true LEFT JOIN LATERAL (SELECT {_COLUMNS} FROM hub.release_review_run v WHERE v.repo_id = q.repo"
    f" AND v.head_sha = q.head AND v.type = k.type AND {DECIDES}) d ON true ORDER BY q.line, k.place"
)
"""Per pull request and type its newest review at the head and its newest finished one of another head
(`release_review_run_newest`), and the finished one that decides for the commit, of any pull request
(`release_review_run_head`)."""
_ALIVE = (
    "SELECT t.id, t.state, m.state,"
    " EXISTS (SELECT 1 FROM hub.session c WHERE c.task_id = t.id AND c.state NOT IN ('stopped', 'failed')"
    " AND c.depth > 0 AND c.state NOT IN ('idle', 'suspended')),"
    " EXISTS (SELECT 1 FROM hub.operation o WHERE o.task_id = t.id AND o.state IN ('accepted', 'executing')"
    " AND o.type NOT IN ('human.question', 'human.approval', 'person.request')),"
    " (SELECT max(x.received_at) FROM hub.session s CROSS JOIN LATERAL (SELECT n.received_at"
    " FROM hub.session_transition n WHERE n.session_id = s.id ORDER BY n.seq DESC LIMIT 1) x WHERE s.task_id = t.id),"
    " (SELECT max(o.finished_at) FROM hub.operation o WHERE o.task_id = t.id)"
    " FROM hub.task t LEFT JOIN LATERAL (SELECT s.state FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1) m ON true WHERE t.id = ANY(%s::uuid[])"
)
"""What the task of each running review does now: its state, its newest main session's, whether a subagent works,
whether an operation is open, and when a session changed and an operation finished last."""
_GRANTED = (
    " FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " WHERE a.user_id = %(person)s AND a.access = 'write' AND a.revoked_seq IS NULL AND w.archived_seq IS NULL"
    " AND EXISTS (SELECT 1 FROM hub.merge_grant g WHERE g.wg_id = w.id AND g.person_id = %(person)s"
    " AND g.repo = lower(%(repo)s) AND g.base = 'main' AND g.revoked_at IS NULL"
    " AND (g.until IS NULL OR g.until > %(now)s))"
)
_BOUND = (
    "EXISTS (SELECT 1 FROM hub.deploy_target b WHERE b.id = %(bound)s AND b.wg_id = w.id"
    f" AND {deploy_targets.live('b')})"
)
_TARGET = f"EXISTS (SELECT 1 FROM hub.deploy_target d WHERE d.wg_id = w.id AND {deploy_targets.live('d')})"
_START_IN = f"SELECT w.id{_GRANTED} AND w.org_id = %(org)s ORDER BY {_BOUND} DESC, {_TARGET} DESC, w.id LIMIT %(limit)s"
"""The first workgroups the person may write and has a live grant in (`wg_access_user`, `merge_grant_open`): the write
access before the limit, so a grant in a workgroup the person only reads takes no place. The one of the bound production
target (`trust`, by its ID) comes first, because a release is approved nowhere else, then those with another live deploy
target (`deploy_target_wg`): the limit never hides it behind grants that release nothing. `rights.can` stays the rule of
who writes (`_start_in`)."""
_PLACES = (
    "WITH kept AS MATERIALIZED (SELECT r.org_id FROM hub.org_member m"
    f" JOIN hub.core_repo r ON r.org_id = m.org_id{_RELEASE}{_MEMBER}),"
    f" granted AS MATERIALIZED (SELECT w.org_id, w.id, CASE WHEN {_BOUND} THEN 0 WHEN {_TARGET} THEN 1 ELSE 2 END"
    f" AS rank{_GRANTED} AND w.org_id IN (SELECT org_id FROM kept)),"
    " page AS (SELECT id FROM granted WHERE (rank, id) > (%(rank)s, %(id)s) ORDER BY rank, id LIMIT %(limit)s),"
    " named AS (SELECT g.*, row_number() OVER (PARTITION BY g.org_id ORDER BY g.rank, g.id) AS place FROM granted g)"
    " SELECT stored.total, n.rank, n.id, n.org_id, n.id IN (SELECT id FROM page), n.org_id = ANY(%(orgs)s::uuid[])"
    f" AND n.place <= %(most)s FROM (SELECT {totals.PLACES} AS total) stored LEFT JOIN named n"
    " ON n.id IN (SELECT id FROM page) OR (n.org_id = ANY(%(orgs)s::uuid[]) AND n.place <= %(most)s)"
    " ORDER BY n.rank, n.id"
)
"""The workgroups of `_START_IN` in every organization of the person that keeps the release, in the same order over all
of them: their stored number, a page behind the cursor, and the first `START_IN_MAX` of each organization of `orgs` (its
`start_in`). The membership makes the write access of `wg_access` the right `rights.WG_WRITE`."""
_ASKED = (
    "SELECT r.full_name, v.number, v.type, v.head_sha, v.base_sha, v.from_sha, v.builds_on"
    " FROM hub.release_review_run v JOIN hub.core_repo r ON r.id = v.repo_id WHERE v.task_id = %s"
)
_INSERT = (
    "INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha,"
    " from_sha, builds_on, person_id, state, created_at, updated_at) VALUES (%(task)s, %(org)s, %(wg)s, %(repo)s,"
    " %(number)s, %(type)s, %(base)s, %(base_sha)s, %(head_sha)s, %(from_sha)s, %(builds_on)s, %(person)s, 'running',"
    " %(now)s, %(now)s) ON CONFLICT (repo_id, number, head_sha, type) WHERE state = 'running' DO NOTHING"
    " RETURNING task_id"
)
_END = (
    "UPDATE hub.release_review_run SET state = 'ended', reason = %s, closing = %s, updated_at = %s"
    " WHERE task_id = %s AND state = 'running'"
)


@dataclass(frozen=True)
class Asked:
    """`release_review` of `POST /v1/tasks`: the review a person starts, as the page showed it."""

    repo: str
    """The repository's name in lower case."""
    number: int
    type: str
    head_sha: str
    base_sha: str
    from_sha: str
    builds_on: UUID | None


@dataclass(frozen=True)
class _Pull:
    repo: UUID
    full_name: str
    number: int
    open: bool
    head: str
    base_sha: str | None
    own: bool
    """The head is known to be the repository's own, no fork's (module docstring)."""


@dataclass(frozen=True)
class _Row:
    """One review (`_COLUMNS`)."""

    task: UUID
    wg: UUID
    state: str
    findings: int | None
    record: UUID | None
    head: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class _Review:
    """What the page shows of one type (module docstring)."""

    type: str
    state: str
    shown: _Row | None
    from_sha: str | None
    builds_on: _Row | None
    why: str | None
    """Why a running review at the head is unfinished; None for every other."""


def _pull(connection: Connection, org: UUID, repo: str, number: int, *, held: bool = False) -> _Pull | None:
    params = {"org": org, "repo": repo, "number": number}
    row = connection.execute(_PULL_HELD if held else _PULL, params).fetchone()
    return None if row is None else _Pull(*row)


def _why(row: Sequence[Any] | None, now: datetime) -> str | None:
    """Why a running review is unfinished whose task does `row` (`_ALIVE` without its ID; module docstring); None while
    it is at work."""
    if row is None or row[0] == CLOSED:
        return TASK_CLOSED
    main, working, open_operation = row[1:4]
    if main in (SESSION_FAILED, SESSION_STOPPED):
        return f"session_{main}"
    last = max((at for at in row[4:] if at is not None), default=None)
    rests = main in (SESSION_IDLE, SUSPENDED) and not working and not open_operation
    return "session_idle" if rests and last is not None and last <= now - IDLE else None


def _reviews(
    connection: Connection, pulls: Sequence[_Pull], now: datetime, types: Sequence[str] = TYPES
) -> list[list[_Review]]:
    """The reviews of `types` of each pull request at its present head, in their order: two statements however many
    pull requests there are, the second only while a review runs."""
    params = {
        "types": list(types),
        "repos": [pull.repo for pull in pulls],
        "numbers": [pull.number for pull in pulls],
        "heads": [pull.head for pull in pulls],
    }
    width = len(_COLUMNS.split(", "))
    shown = []
    for row in connection.execute(_RUNS, params).fetchall():
        parts = [row[at : at + width] for at in (0, width, 2 * width)]
        present, earlier, decides = (None if part[0] is None else _Row(*part) for part in parts)
        if present is None or present.state in (PASSED, FAILED):
            present = decides
        shown.append((present, earlier))
    running = [present.task for present, _earlier in shown if present is not None and present.state == RUNNING]
    alive = {row[0]: row[1:] for row in connection.execute(_ALIVE, (running,)).fetchall()} if running else {}
    found = []
    for (pull, kind), (present, earlier) in zip(itertools.product(pulls, types), shown, strict=True):
        why = _why(alive.get(present.task), now) if present is not None and present.state == RUNNING else None
        if present is None:
            state = NOT_STARTED if earlier is None else OUTDATED
        else:
            state = UNFINISHED if why is not None or present.state == ENDED else present.state
        built = earlier if kind == SECURITY_REVIEW else None
        start = pull.base_sha if built is None else built.head
        found.append(_Review(kind, state, earlier if present is None else present, start, built, why))
    return [found[at : at + len(types)] for at in range(0, len(found), len(types))]


def view(
    connection: Connection, org: UUID, user: UUID, *, repo: str, number: int, now: datetime, switches: Switches
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/release-reviews` (module docstring); `404 not_found` when the hub keeps no such
    release pull request `staging` -> `main` of a listed, coordinated core repository. Every member reads the states;
    the task and the record of a review only who may read its workgroup. The task of the review the next one builds on
    also who may start one, because the start names it."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    pull = _pull(connection, org, repo, number)
    if pull is None:
        raise HubError("not_found")
    [found] = _reviews(connection, [pull], now)
    readable = _readable(connection, user, found)
    return _answer(pull, found, _start_in(connection, org, user, pull.full_name, now), readable, switches)


def _readable(connection: Connection, user: UUID, found: Iterable[_Review]) -> dict[UUID, UUID]:
    """Of the workgroups of the reviews those the user reads."""
    named = list({row.wg for item in found for row in (item.shown, item.builds_on) if row is not None})
    return rights.readable_wgs(connection, user, named) if named else {}


def _answer(
    pull: _Pull, found: Sequence[_Review], start_in: list[str], readable: dict[UUID, UUID], switches: Switches
) -> dict[str, Any]:
    """What `view` answers of one organization."""
    startable = pull.open and pull.own and pull.base_sha is not None and kinds.stored(switches, "release")
    return {
        "repo": pull.full_name,
        "number": pull.number,
        "open": pull.open,
        "head_sha": pull.head,
        "base_sha": pull.base_sha,
        "start_in": start_in,
        "reviews": [_json(item, readable=readable, startable=startable, starts=bool(start_in)) for item in found],
    }


def _granted(user: UUID, repo: str, now: datetime) -> dict[str, Any]:
    """The parameters of the person's live grants (`_GRANTED`, `_BOUND`)."""
    bound = trust.current()
    return {"person": user, "repo": repo, "now": now, "bound": None if bound is None else bound.target}


def _start_in(connection: Connection, org: UUID, user: UUID, repo: str, now: datetime) -> list[str]:
    params = {**_granted(user, repo, now), "org": org, "limit": START_IN_MAX}
    rows = connection.execute(_START_IN, params).fetchall()
    return [str(wg) for (wg,) in rows if rights.can(connection, user, rights.WG_WRITE, wg_id=wg)]


Key = tuple[int, UUID]
"""The place of an entry in a list of `across`: its rank, then the ID of its organization or workgroup."""
START: Key = (-1, UUID(int=0))
"""Before every entry."""


@dataclass(frozen=True)
class Page:
    """What a request of `across` asks: both lists from their beginning (`part` None), or a page of one behind
    `after`."""

    limit: int = PAGE_MAX
    part: str | None = None
    after: Key = START


def _cursor(key: Key) -> str:
    return b64u_encode(canonical({"id": str(key[1]), "rank": key[0]}))


def _key(text: str) -> Key:
    try:
        if len(text) > CURSOR_MAX:
            raise ValueError("not a cursor")
        data = json.loads(b64u_decode(text))
        key = int(data["rank"]), UUID(data["id"])
        if not 0 <= key[0] <= 2 or _cursor(key) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    return key


def asked_page(part: str | None, before: str | None, limit: str | None) -> Page:
    """What the parameters of `GET /v1/me/release-reviews` ask for; `400 request_invalid` for a malformed one and for a
    cursor without its list."""
    if (part is None and before is not None) or (part is not None and part not in PARTS):
        raise HubError("request_invalid", detail={"pointers": ["/part"]})
    if limit is not None and len(limit) > len(str(PAGE_MAX)):  # Python does not convert thousands of digits
        raise HubError("request_invalid")
    return Page(parse_count(limit, PAGE_MAX, 1, PAGE_MAX), part, START if before is None else _key(before))


def _cut(rows: Sequence[Any], limit: int) -> tuple[Sequence[Any], str | None]:
    """The page of `limit` rows `(total, rank, id, ...)` and the cursor of the next one, None at the end."""
    page = rows[:limit]
    return page, _cursor((page[-1][1], page[-1][2])) if len(rows) > limit else None


def across(
    connection: Connection, user: UUID, *, repo: str, number: int, page: Page, now: datetime, switches: Switches
) -> dict[str, Any]:
    """The answer of `GET /v1/me/release-reviews`: what `view` answers in every organization of the person that keeps
    the release pull request, each with its `org_id`, those where it is open first and then by ID, and the workgroups
    of the person's live grants in all of them (`_PLACES`); each list at most `page.limit` entries with its stored
    total (`agent_hub.release.totals`, None while a change of it waits for its count) and the cursor of its next
    page. With `page.part` a page of that list alone. An organization that keeps no such release is no entry, and
    none at all answers empty lists.

    The rights are those of `view`: only organizations the person is a member of, and a task and a record only where
    they read its workgroup. At most five statements however many organizations and workgroups there are: the
    organizations, the reviews, their running tasks, the workgroups that may be read, and the grants; a sixth only
    records the first access of a support person (`rights.readable_wgs`)."""
    asks = {"person": user, "repo": repo, "number": number, "limit": page.limit + 1}
    rows: Sequence[Any] = []
    total: int | None = 0
    if page.part != PART_PLACES:
        rank, org = page.after
        rows = connection.execute(_KEPT, {**asks, "rank": rank, "id": org}).fetchall()
        total, rows = rows[0][0], [row for row in rows if row[1] is not None]
        if page.after == START and not rows:
            total = 0  # no organization keeps it: nothing waits for a count
    kept, next_reviews = _cut(rows, page.limit)
    pulls = [_Pull(*row[3:]) for row in kept]
    orgs = [row[2] for row in kept]
    found = _reviews(connection, pulls, now) if pulls else []
    readable = _readable(connection, user, itertools.chain.from_iterable(found))
    granted: Sequence[Any] = []
    if orgs or page.part == PART_PLACES:
        rank, wg = page.after if page.part == PART_PLACES else START
        asks |= {"rank": rank, "id": wg, "orgs": orgs, "most": START_IN_MAX}
        granted = connection.execute(_PLACES, {**asks, **_granted(user, repo, now)}).fetchall()
    start_in: dict[UUID, list[str]] = {org: [] for org in orgs}
    for _total, _rank, wg, org, _paged, starts in granted:
        if starts:
            start_in[org].append(str(wg))
    reviews = [
        {"org_id": str(org), **_answer(pull, items, start_in[org], readable, switches)}
        for org, pull, items in zip(orgs, pulls, found, strict=True)
    ]
    if page.part == PART_REVIEWS:
        return {"part": PART_REVIEWS, "reviews": reviews, "total": total, "next_before": next_reviews}
    listed, next_places = _cut([row for row in granted if row[4]], page.limit)
    places = [{"org_id": str(row[3]), "wg_id": str(row[2])} for row in listed]
    places_total = granted[0][0] if granted else 0
    if page.part == PART_PLACES:
        return {"part": PART_PLACES, "places": places, "total": places_total, "next_before": next_places}
    return {
        "reviews": reviews,
        "reviews_total": total,
        "reviews_next_before": next_reviews,
        "places": places,
        "places_total": places_total,
        "places_next_before": next_places,
    }


def _json(review: _Review, *, readable: dict[UUID, UUID], startable: bool, starts: bool) -> dict[str, Any]:
    """One review of the answer; `at` is when a finished review got its result, else when it was started. `starts`: the
    caller may start one somewhere."""
    row, built = review.shown, review.builds_on
    earlier = None if built is None or not (starts or built.wg in readable) else str(built.task)
    found: dict[str, Any] = {
        "type": review.type,
        "state": review.state,
        "can_start": startable and review.state in STARTABLE,
        "findings": None,
        "at": None,
        "head_sha": None,
        "task": None,
        "record_id": None,
        "from_sha": review.from_sha,
        "builds_on": None if built is None else {"task_id": earlier, "head_sha": built.head},
    }
    if row is None:
        return found
    done = row.state in (PASSED, FAILED)
    found |= {
        "findings": row.findings,
        "at": format_time(row.updated_at if done else row.created_at),
        "head_sha": row.head,
    }
    if row.wg in readable:
        found["task"] = {"id": str(row.task), "wg_id": str(row.wg)}
        found["record_id"] = None if row.record is None else str(row.record)
    return found


def asked_of(connection: Connection, task: UUID) -> Asked | None:
    """What a stored task was started to review, as its request named it; None for every other task."""
    row = connection.execute(_ASKED, (task,)).fetchone()
    return None if row is None else Asked(*row)


def _refuse(reason: str) -> HubError:
    return HubError("conflict", detail={"reason": reason})


def start(
    connection: Connection,
    asked: Asked | None,
    *,
    user: UUID,
    org: UUID,
    wg: UUID,
    task: UUID,
    now: datetime,
    switches: Switches,
    effects: Effects,
) -> None:
    """Make the new task `task` the review the person asked for (module docstring); nothing for every other task
    (None)."""
    if asked is None:
        return
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    if grants.covering(connection, wg, person=user, repo=asked.repo, base=BASE, now=now) is None:
        raise HubError("forbidden", detail={"reason": "no_grant"})
    pull = _pull(connection, org, asked.repo, asked.number, held=True)
    if pull is None or not pull.open or not pull.own:
        raise _refuse("not_open")
    [[review]] = _reviews(connection, [pull], now, (asked.type,))
    built = None if review.builds_on is None else review.builds_on.task
    facts = Asked(pull.full_name, pull.number, asked.type, pull.head, pull.base_sha or "", review.from_sha or "", built)
    if asked.head_sha != pull.head:
        raise _refuse("stale_head")
    if facts != asked:
        raise _refuse("stale_base")
    if review.state not in STARTABLE:
        raise _refuse("exists")
    if not kinds.stored(switches, "release"):
        raise _refuse("records_off")
    old = None if review.why is None else review.shown
    audits = []
    if old is not None:
        closing = review.why != TASK_CLOSED
        if connection.execute(_END, (review.why, closing, now, old.task)).rowcount != 1:
            raise _refuse("exists")
        ended = Run(old.task, org, old.wg, pull.repo, pull.full_name, pull.number, asked.type, BASE, old.head, ENDED)
        audits.append(review_runs.audit_row(ended, ENDED, now, user=user, reason=review.why))
    params = {
        "task": task,
        "org": org,
        "wg": wg,
        "repo": pull.repo,
        "number": pull.number,
        "type": asked.type,
        "base": BASE,
        "base_sha": asked.base_sha,
        "head_sha": asked.head_sha,
        "from_sha": asked.from_sha,
        "builds_on": built,
        "person": user,
        "now": now,
    }
    if connection.execute(_INSERT, params).fetchone() is None:
        raise _refuse("exists")
    run = Run(task, org, wg, pull.repo, pull.full_name, pull.number, asked.type, BASE, pull.head, RUNNING)
    append_audits(connection, [*audits, review_runs.audit_row(run, "started", now, user=user)])
    effects.org_frame(org, frames.FRAME, {"org_id": str(org)})
