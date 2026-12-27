"""What GitHub's deliveries say of a pull request, in place of the requests of a build of its facts (ADR-2939 "Requests
of a build", ADR-2032).

A build of the facts of auto-merge (`agent_hub.automerge.hubfacts`) asks GitHub for the comments, the reviews and the
timeline of the pull request and for the checks of its head and of GitHub's merge commit. GitHub sends each of these in
a delivery, and the webhook mirror holds it (`hub.gh_*`). `load` gives a build the pull request as the mirror holds it,
and `Mirrored.answer` answers those reads in GitHub's form, so the rules decide on the same facts by the same code.

**What proves the mirror complete** (`load`; without any one of these the build asks GitHub as before):

- *The mirror is current*: both of its switches are on, no rebuild runs, S4's events are projected over the whole range
  (`ghmirror.ci`), and every delivery of the repository stored when the build began is projected (`Projecting`: the
  build waits for the projector at most `hubfacts.PROJECTED_S`).
- *The ledger shows no gap* (`gapless`): GitHub's own list of deliveries of every webhook the hub compares was compared
  within `ledger.COMPARED_SECONDS`, its last list request was answered, no import is due, and no delivery of `EVENTS`
  is missing. A hub that compares no webhook proves nothing here.
- *Two witnesses agree*: the pull reader, which asks GitHub itself, read the repository without an error and began its
  last completed reconciliation at most `RECONCILED_S` ago, and its row and the mirror's name the same state, draft,
  head and base; no delivery of the pull request is older than the reader's newest time of it by more than `SLACK_S`,
  and no reason is open for it (`ghmirror.sessionread`).

Beyond that each fact has its own condition:

- **Comments**: the mirror holds the delivery that opened the pull request, so every comment came after the webhook did,
  and at least as many comments as the reader counted at GitHub; without that delivery exactly as many.
- **Reviews** and **timeline** (who made it a draft or ready): the mirror holds the delivery that opened the pull
  request. The timeline names these two kinds of events alone, the only ones a rule reads (`rules.draft_hold`), with
  the time of the pull request in their delivery and the delivery's number as the event's ID; two of them in one
  second are GitHub's to order.
- **Checks of the head** (`heldchecks.Head`): the state and the counts of the mirror are those the reader stored; for a
  head without any check, the reader found none either and the opening delivery is held.
- **Checks of GitHub's merge commit**: GitHub makes that commit after the head and the base it merges, so after the
  opening delivery; with it held and no gap, a commit without a delivery has no check.
- **A head that moved during the build** (`still`): both witnesses still name the same head at the end.

What no delivery carries stays a request: whether GitHub can merge the pull request with its merge commit, and an
approver's permission. The statements run in the reader's jobs, never in a request of the Agent API (ADR-1191).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.automerge import heldchecks
from agent_hub.deliveryledger import ledger
from agent_hub.deliveryledger import store as ledger_store
from agent_hub.ghmirror import ci, sessionread
from agent_hub.pulls import derive

RECONCILED_S = heldchecks.RECONCILED_S
SLACK_S = sessionread.SLACK_S
AHEAD = sessionread.AHEAD
EVENTS = (
    "pull_request",
    "pull_request_review",
    "pull_request_review_thread",
    "issue_comment",
    "check_run",
    "status",
    "workflow_run",
    "push",
)
"""GitHub's events that change what this module answers or proves (`gapless`)."""
DRAFTS = {"converted_to_draft": "convert_to_draft", "ready_for_review": "ready_for_review"}
"""The two kinds of events of the timeline a rule reads: the delivery's action and the timeline's word."""
HEADS = ("opened", "reopened", "synchronize")
"""The actions of a delivery that names a head new to the pull request."""
DRAFTS_MAX = 50
"""The draft events of one pull request read at most; with more GitHub's timeline is read."""
PAGES_MAX = 20
"""The pages of stored deliveries (`sessionread.PAGE_BYTES`) of one list read at most; a longer list is GitHub's."""
SCENE = (
    "SELECT r.github_id, r.full_name, c.state, c.draft, c.head_sha, c.base, c.comments, c.updated_at, c.ci,"
    " c.ci_counts, c.mergeable, c.mergeable_current AND c.mergeable_head_sha = c.head_sha,"
    " p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL,"
    " (SELECT CASE WHEN count(*) = %(ahead)s THEN max(n.seq) ELSE max(n.seq) FILTER (WHERE n.repository = r.full_name)"
    " END FROM (SELECT w.seq, w.repository FROM hub.github_delivery_raw w WHERE w.seq > p.seq"
    " AND w.seq <= COALESCE(%(through)s::bigint, w.seq) ORDER BY w.seq LIMIT %(ahead)s) n)"
    " FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id CROSS JOIN hub.gh_position p"
    " WHERE c.repo_id = %(repo)s AND c.number = %(number)s AND c.state = 'open' AND p.name = 'projector'"
    " AND r.github_id IS NOT NULL AND r.full_name IS NOT NULL AND r.reader = 'ok' AND r.read_error IS NULL"
    " AND r.reconciled_at >= %(since)s"
)
"""The reader's row of the pull request, the projector's state and the newest stored delivery of the repository that
waits for it, by their keys."""
DIGESTS = "SELECT fact_digest, text_digest FROM hub.gh_pull WHERE id = %(pull)s AND owner = %(owner)s"
ACTED = (
    "SELECT max(e.seq) FILTER (WHERE e.action = ANY(%(drafts)s)), max(e.seq) FILTER (WHERE e.action = ANY(%(heads)s))"
    " FROM hub.gh_pull_event e WHERE e.pull_id = %(pull)s AND e.owner = %(owner)s"
)
"""The newest delivered event of the pull request that made it a draft or ready, and the newest that named a head."""
DRAFT_EVENTS = (
    "SELECT e.action, e.at, e.seq, w.body FROM hub.gh_pull_event e JOIN hub.github_delivery_raw w ON w.seq = e.seq"
    " WHERE e.pull_id = %(pull)s AND e.owner = %(owner)s AND e.action = ANY(%(drafts)s) ORDER BY e.at, e.seq"
    " LIMIT %(limit)s"
)
THREADS = (
    "SELECT count(*), max(seq) FROM hub.gh_review_thread WHERE repository_id = %(repository)s AND number = %(number)s"
    " AND owner = %(owner)s"
)
GAPS = (
    "SELECT EXISTS (SELECT 1 FROM hub.gh_delivery_gap g WHERE g.hook = ANY(%(hooks)s) AND g.closed_at IS NULL"
    " AND g.reason IN ('failed', 'unstored', 'signature') AND (g.event IS NULL OR g.event = ANY(%(events)s)))"
)
HEAD_NOW = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull c JOIN hub.gh_pull g ON g.repository_id = %(repository)s"
    " AND g.number = c.number AND g.owner = %(owner)s WHERE c.repo_id = %(repo)s AND c.number = %(number)s"
    " AND c.head_sha = %(sha)s AND g.head_sha = %(sha)s AND c.state = 'open' AND g.state = 'open')"
)
STATEMENTS = (SCENE, DIGESTS, ACTED, DRAFT_EVENTS, THREADS, GAPS, HEAD_NOW)
"""The statements of this module beside those of `ghmirror.sessionread` and `ghmirror.ci`, each by a key or an index of
the pull request (`tests/platform/hub/automerge/test_mirrored_timing.py` times each)."""
_LAST = 2**62
"""Beyond every ID of GitHub: a page of a list after it names the list's count and version alone."""
_COMMIT_RE = re.compile(r"/commits/([0-9a-f]{40})/")


@dataclass(frozen=True)
class Projecting:
    """Deliveries of the repository stored before the build are not projected yet, up to the number `through`."""

    through: int


@dataclass(frozen=True)
class Listed:
    """A list of the pull request as the mirror holds it: how many entries, and its newest delivery."""

    total: int
    version: int


@dataclass
class Mirrored:
    """A pull request whose deliveries answer a build (module docstring)."""

    pool: Any
    repo_id: UUID
    repository: int
    repo: str
    number: int
    pull_id: int
    sha: str
    draft: bool
    since: int
    """The delivery that named the head last: a head that left the branch and came back has another one."""
    digest: str
    """The mirror's rows of all of this but the merge commit, hashed: equal digests, equal answers."""
    as_of: datetime
    """GitHub's time of the newest change of the pull request the mirror's row holds."""
    mergeable: str | None = None
    """What the reader knows of a conflict of exactly this state (`clean`, `conflict`), None while it does not."""
    comments: Listed | None = None
    reviews: Listed | None = None
    timeline: bool = False
    head: heldchecks.Head | None = None
    now: datetime = datetime.min
    lists: dict[str, list[dict[str, Any]] | None] = field(default_factory=dict)
    merges: dict[str, heldchecks.Head | None] = field(default_factory=dict)

    @property
    def owner(self) -> str:
        return self.repo.partition("/")[0]

    @property
    def whole(self) -> bool:
        """Whether the mirror proves every list of the pull request and the checks of its head."""
        return self.timeline and None not in (self.comments, self.reviews, self.head)

    def answer(self, path: str, query: heldchecks.Query, merge: object = None) -> Any:
        """GitHub's answer of `path` and `query`, None for a read these rows do not answer; `merge` the merge commit
        GitHub's own answer of the pull request names."""
        base = f"/repos/{self.repo}"
        if not path.startswith(base + "/"):
            return None
        rest = path[len(base) :]
        kind = {
            f"/issues/{self.number}/comments": "comments",
            f"/issues/{self.number}/timeline": "timeline",
            f"/pulls/{self.number}/reviews": "reviews",
        }.get(rest)
        if kind is not None:
            return None if query else copy.deepcopy(self._list(kind))
        named = _COMMIT_RE.match(rest)
        sha = named.group(1) if named is not None else dict(query).get("head_sha")
        if sha == self.sha:
            return None if self.head is None else self.head.answer(path, query)
        if sha is None or sha != merge:
            return None
        found = self.merge_of(sha)
        return None if found is None else found.answer(path, query)

    def _list(self, kind: str) -> list[dict[str, Any]] | None:
        """The list, read once from the stored deliveries; None when it is not proven or changed meanwhile."""
        if kind not in self.lists:
            with _transaction(self.pool) as connection:
                if kind == "timeline":
                    self.lists[kind] = self._drafts(connection) if self.timeline else None
                else:
                    known = self.comments if kind == "comments" else self.reviews
                    self.lists[kind] = None if known is None else self._entries(connection, kind, known)
        return self.lists[kind]

    def _entries(self, connection: Any, kind: str, known: Listed) -> list[dict[str, Any]] | None:
        statement, key = (sessionread.COMMENTS, "comment") if kind == "comments" else (sessionread.REVIEWS, "review")
        found: list[dict[str, Any]] = []
        after = 0
        for _ in range(PAGES_MAX):
            rows = _page(connection, statement, self, after)
            if _listed(rows) != known:
                return None
            for row in rows:
                if row[5] is not None:
                    item = json.loads(bytes(row[6]))[key]
                    # a delivery names a review's state in lower case, GitHub's list in upper case
                    found.append(item if key == "comment" else {**item, "state": str(item["state"]).upper()})
                    after = int(row[5])
            if len(found) >= known.total:
                return found
        return None

    def _drafts(self, connection: Any) -> list[dict[str, Any]] | None:
        rows = connection.execute(
            DRAFT_EVENTS,
            {"pull": self.pull_id, "owner": self.owner, "drafts": list(DRAFTS), "limit": DRAFTS_MAX + 1},
        ).fetchall()
        # two events of one second: their deliveries do not say which came first, GitHub's timeline does
        if len(rows) > DRAFTS_MAX or len({row[1] for row in rows}) < len(rows):
            return None
        return [
            {
                "id": int(seq),
                "event": DRAFTS[action],
                "created_at": at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "actor": json.loads(bytes(body)).get("sender"),
            }
            for action, at, seq, body in rows
        ]

    def merge_of(self, sha: str) -> heldchecks.Head | None:
        """The checks of GitHub's merge commit `sha`, none of them for a commit no delivery names (module docstring);
        None where the mirror cannot say. Only with the opening delivery held (`timeline`)."""
        if sha not in self.merges:
            found = None
            if self.timeline:
                with _transaction(self.pool) as connection:
                    checks = ci.head_checks(connection, self.repository, self.owner, sha, self.now, enabled=True)
                if checks.state != ci.UNKNOWN or checks.reasons == ("not_held",):
                    found = heldchecks.Head(self.repo, self.number, sha, checks, whole=True)
            self.merges[sha] = found
        return self.merges[sha]

    def still(self) -> bool:
        """Whether both witnesses still name the head."""
        with _transaction(self.pool) as connection:
            row = connection.execute(
                HEAD_NOW,
                {
                    "repo": self.repo_id,
                    "repository": self.repository,
                    "number": self.number,
                    "owner": self.owner,
                    "sha": self.sha,
                },
            ).fetchone()
        return bool(row[0])


def _transaction(pool: Any) -> Any:
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper

    return transaction(pool)


def checks_digest(checks: ci.HeadChecks) -> str:
    """The checks of a commit as far as a rule reads them: a run or workflow run that is not completed is the same
    whether it is queued or runs, since every rule asks only whether it completed."""
    rows = [
        *(("run", *run[:5], run.status == "completed", run.conclusion) for run in checks.runs),
        *(("status", *status) for status in checks.statuses),
        *(
            ("flow", *flow._replace(status=str(flow.status == "completed"), created_at=None), str(flow.created_at))
            for flow in checks.workflow_runs
        ),
    ]
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def gapless(connection: Any, hooks: Collection[str], now: datetime) -> bool:
    """Whether GitHub's own lists of deliveries show none of `EVENTS` missing (module docstring)."""
    rows = [item for item in ledger_store.health(connection) if item.hook in hooks]
    if not hooks or len(rows) != len(hooks):
        return False
    blind = {"not_compared", "list_failed", "import"}
    if any(blind & set(ledger.reasons_of(item, now)) for item in rows):
        return False
    if not any(item.open_failed + item.open_signature + item.open_unstored for item in rows):
        return True
    row = connection.execute(GAPS, {"hooks": sorted(hooks), "events": list(EVENTS)}).fetchone()
    return not row[0]


def _page(connection: Any, statement: str, pull: Mirrored | Sequence[Any], after: int) -> list[Any]:
    repository, number, owner = (
        (pull.repository, pull.number, pull.owner) if isinstance(pull, Mirrored) else tuple(pull)
    )
    values = {"repository": repository, "number": number, "owner": owner, "after": after}
    page = {"page": sessionread.PAGE, "bytes": sessionread.PAGE_BYTES}
    return list(connection.execute(statement, {**values, **page}).fetchall())


def _listed(rows: Sequence[Any]) -> Listed | None:
    """The count and version of a page's list (`sessionread.COMMENTS`), None while an entry of it is not certain."""
    total, version, open_reason = rows[0][:3]
    return None if open_reason else Listed(int(total), int(version or 0))


def load(
    pool: Any, connection: Any, repo_id: UUID, number: int, now: datetime, *, hooks: Collection[str],
    through: int | None = None,
) -> Mirrored | Projecting | None:  # fmt: skip
    """The pull request as the mirror proves it (module docstring): None where the build asks GitHub, `Projecting` while
    a delivery stored before - up to `through`, once named - waits for the projector."""
    row = connection.execute(
        SCENE,
        {
            "repo": repo_id,
            "number": number,
            "since": now - timedelta(seconds=RECONCILED_S),
            "ahead": AHEAD,
            "through": through,
        },
    ).fetchone()
    if row is None or row[12]:
        return None
    if row[13] is not None:
        return Projecting(int(row[13]))
    github_id, repo, state, draft, sha, base, count, updated_at, checks_state, counts = row[:10]
    key = (github_id, number, repo.partition("/")[0])
    names = {"repository": key[0], "number": number, "owner": key[2]}
    held = connection.execute(sessionread.HELD, {**names, "text": False}).fetchone()
    if held is None or not gapless(connection, hooks, now):
        return None
    pull_id, held_state, merged, held_draft, held_sha, held_base, as_of, arrived, open_reason, opened, _body = held
    late = arrived < updated_at - timedelta(seconds=SLACK_S)
    agree = (held_state, merged, held_draft, held_sha, held_base) == (state, False, draft, sha, base)
    if open_reason or late or not agree:
        return None
    own = {"pull": pull_id, "owner": key[2]}
    digests = connection.execute(DIGESTS, own).fetchone()
    drafted, named = connection.execute(ACTED, {**own, "heads": list(HEADS), "drafts": list(DRAFTS)}).fetchone()
    threads = connection.execute(THREADS, names).fetchone()
    comments = _listed(_page(connection, sessionread.COMMENTS, key, _LAST))
    reviews = _listed(_page(connection, sessionread.REVIEWS, key, _LAST))
    if comments is not None and (comments.total < count or (not opened and comments.total != count)):
        comments = None
    checks = ci.head_checks(connection, github_id, key[2], sha, now, enabled=True)
    head = None
    none_yet = opened and checks.reasons == ("not_held",) and checks_state == derive.rollup([])[0]
    if none_yet or (checks.state != ci.UNKNOWN and (checks.state, checks.counts) == (checks_state, counts)):
        head = heldchecks.Head(repo, number, sha, checks, whole=bool(opened))
    rows = (
        bytes(digests[0]),
        bytes(digests[1]),
        drafted,
        named,
        tuple(threads),
        comments,
        reviews,
        checks_digest(checks),
    )
    found = Mirrored(
        pool, repo_id, github_id, repo, number, pull_id, sha, draft, int(named or 0),
        hashlib.sha256(repr((sha, base, draft, *rows)).encode()).hexdigest(), as_of,
        mergeable=row[10] if row[11] else None, comments=comments, head=head, now=now,
    )  # fmt: skip
    return replace(found, reviews=reviews, timeline=True) if opened else found
