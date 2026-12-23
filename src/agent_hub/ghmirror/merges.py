"""The synchronizer's read by event of whether a pull request can be merged (ADR-2032 S6, first slice; plan section 4.3).

GitHub computes whether a pull request can be merged on demand and sends no event when it knows (ADR-2032 section 5),
so this fact stays a read: once per pair of head commit and base tip, started by the `push` that changes either
(section 3.6), never by a consumer. The job `ghmirror.merges` (`agent_hub.ghmirror.jobs`) runs every `PASS_SECONDS`
while the switch `github_mirror_reads` is on, in one hub process at a time (the session lock `LOCK`, as `glance.stages`
holds one), and does three steps, each statement keyed:

1. **Walk** (one transaction): from its position in `hub.github_delivery_raw` (`hub.gh_sync_position`, row
   `merge_push`) at most `WALK_MAX` stored deliveries by the primary key (`PUSHES`, only the column `event` read of the
   others); for each `push` to a branch (`refs/heads/...`, not a deletion) its body by key (`BODY`), the open pull
   requests of the pull reader's listed repositories of that name whose head or base is that branch (`CONCERNED`, by
   the unique index `core_pull (repo_id, number)` of the repository's rows), queued due at once (`QUEUE`: a pull request
   already queued starts a new round, so several pushes before a read cost one read). The first pass ever starts at the
   newest stored delivery (`moved_at` null) and reads no older push. Then the position (`MOVE`) and the counts
   (`COUNT`).
2. **Read**: the due rows (`DUE`, the partial index `gh_merge_read_due`), oldest first, at most `DUE_MAX`, in batches
   of at most `PULLS_MAX` pull requests of one repository in one GraphQL query (`merge_query`), outside any transaction.
   The pacing: at most `QUERIES_MAX` queries in `WINDOW_SECONDS` per client (`Pacing`, well below GitHub's secondary
   limit), and no query while the client's rate guard is not `ok` (below 1 000 remaining points or held, the floor
   where the pull reader stretches its reconciliation: this background read yields first, `glance.check._spare`). A
   repository outside the scope of the installation the hub reads with (`github_access.Scope.permits`, ADR-1778) is
   not read (`out_of_scope`). Each batch's results are one transaction (`SETTLE`, `PAIRS`, `KEEP`, `COUNT`).
3. **Compare** (one transaction): the kept answers whose comparison is due (`COMPARE_DUE`, the partial index
   `gh_pull_merge_compare_due`) against the pull reader's row of the same pull request (`hub.core_pull`, by its unique
   index), at most `COMPARE_MAX`, `SETTLE_SECONDS` after the read so the reader had time to read the same pair.

**An answer** (`decide`): GitHub's answer `CONFLICTING`, or `MERGEABLE` whose test merge commit has exactly the head
and the base tip of the same answer as its two parents, is kept for that pair in `hub.gh_pull_merge` (once: a second read
of the same pair keeps the first answer and is counted `kept` or `changed`). `MERGEABLE` with a test merge of another
pair (GitHub has not computed the new base or head yet), `UNKNOWN` and a base branch GitHub no longer has are asked
again after `UNKNOWN_DELAYS` and are closed `unknown` after the last. A closed or merged pull request is closed
`closed`, one GitHub does not have `gone`. A failed read (any `GitHubAppError` but a hold, an answer out of form) is
asked again after `FAILURE_DELAYS` and then closed `failed` with its code; a hold (`throttled`, `rate_limited`) ends the
pass and leaves the rows due. The base tip is the key, not the base GitHub records on the pull request (`baseRefOid`),
which does not follow the base branch (ADR-1417 addendum of 2026-12-23); the recorded one is kept beside it for the
comparison, since the pull reader keeps its answer under it.

**The comparison** (`compare_cause`), each kept answer once:

- `equal`: the reader holds an answer for the same head and recorded base, and it is the same;
- `differs`: the reader holds an answer for the same pair, and it is another - the one cause that counts against a
  clean day;
- `other_pair`: the reader's answer is for another head or base (it read before or after this pair; nothing to
  compare), `core_unanswered`: it holds none for this pair yet, `core_missing`: it holds no row of the pull request.

A clean day is a UTC day whose row of `hub.gh_sync_count` with the kind `compare` names no `differs`
(`agent_hub_github_mirror_merge_events_total{kind="compare",name="differs"}`, `agent_hub.ghmirror.merge_figures`). A
transient difference of seconds does not count: the comparison waits `SETTLE_SECONDS` and compares only answers for
the same pair, which GitHub computes once.

Nothing reads the kept answers yet: they are compared, not used (ADR-2032 section 3.7). Every count moves its day's row
and its running total in one statement (`COUNT`), so the figures read no row that grows with the data.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR_READS
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer

LOG = logging.getLogger("agent_hub.ghmirror")
PASS_SECONDS = 2.0
"""The job's period: the shortest wait before an answer `unknown` is asked again."""
WALK_MAX = 500
"""Stored deliveries one walk reads by the primary key (the measured peak was 6 417 an hour, plan section 9)."""
PULLS_MAX = 100
"""Pull requests one GraphQL query asks (plan section 4.3)."""
DUE_MAX = 500
"""Due rows one pass takes: what `QUERIES_MAX` queries of `PULLS_MAX` can answer."""
QUERIES_MAX = 5
WINDOW_SECONDS = 10.0
"""At most `QUERIES_MAX` queries in `WINDOW_SECONDS` per client (plan section 4.3, below GitHub's secondary limit)."""
COMPARE_MAX = 200
"""Kept answers one pass compares."""
UNKNOWN_DELAYS = (2.0, 4.0, 8.0, 16.0, 30.0)
"""The waits before an answer `unknown` is asked again (plan section 4.3); after the last one the read closes `unknown`."""
FAILURE_DELAYS = (2.0, 8.0, 30.0)
"""The waits before a failed read is asked again (plan section 4.3); after the last one it closes `failed`."""
SETTLE_SECONDS = 120.0
"""How long after its read a kept answer waits before it is compared, so the pull reader (its reads after a delivery
after 2 to 30 seconds, its reconciliation every 60 seconds) had time to read the same pair."""
HOLDING = frozenset({"throttled", "rate_limited"})
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_BRANCH = "refs/heads/"
_DELETED = "0" * 40

PUSH_NAMES = ("walked", "branch", "queued", "ignored")
READ_NAMES = (
    "query",
    "answered",
    "kept",
    "changed",
    "unknown_again",
    "unknown",
    "closed",
    "gone",
    "out_of_scope",
    "failed_again",
    "failed",
)
COMPARE_CAUSES = ("equal", "differs", "other_pair", "core_unanswered", "core_missing")
NAMES = {"push": PUSH_NAMES, "read": READ_NAMES, "compare": COMPARE_CAUSES}
"""The closed set of counted names per kind (`hub.gh_sync_count`, `hub.gh_sync_total`): `push` - stored deliveries
walked, pushes to a branch, pull requests queued, pushes that name no listed repository or no branch; `read` - queries
sent and each row's outcome (`answered` a new pair, `kept` and `changed` a pair answered before with the same or another
answer, `unknown_again` and `failed_again` asked again); `compare` - the causes of the comparison."""

LOCK = "SELECT pg_try_advisory_lock(hashtext('hub.gh_merge_read'))"
UNLOCK = "SELECT pg_advisory_unlock(hashtext('hub.gh_merge_read'))"
POSITION = "SELECT seq, moved_at FROM hub.gh_sync_position WHERE name = 'merge_push' FOR UPDATE"
NEWEST = "SELECT max(seq) FROM hub.github_delivery_raw"
PUSHES = (
    "SELECT seq, repository FROM hub.github_delivery_raw WHERE seq > %s AND seq <= %s AND event = 'push' ORDER BY seq"
)
BODY = "SELECT body FROM hub.github_delivery_raw WHERE seq = %s"
CONCERNED = (
    "SELECT r.id, r.org_id, r.full_name, c.number, c.base = %(branch)s FROM hub.core_repo r"
    " JOIN hub.core_pull c ON c.repo_id = r.id AND c.state = 'open' AND (c.head = %(branch)s OR c.base = %(branch)s)"
    " WHERE lower(r.full_name) = %(repository)s AND r.unlisted_at IS NULL ORDER BY r.id, c.number"
)
"""The open pull requests a push to `branch` of `repository` (the stored delivery's lower-case name) concerns: its head
or its base is that branch. `hub.core_repo` holds the listed repositories (a few dozen rows); the pull requests of one
are read by the partial index `core_pull_open` (`repo_id, number` of the open ones)."""
QUEUE = (
    "INSERT INTO hub.gh_merge_read (repo_id, number, org_id, full_name, seq, cause, round_at, due_at)"
    " SELECT t.repo_id, t.number, t.org_id, t.full_name, %(seq)s, t.cause, %(now)s, %(now)s"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::integer[], %(orgs)s::uuid[], %(names)s::text[], %(causes)s::text[])"
    " AS t(repo_id, number, org_id, full_name, cause)"
    " ON CONFLICT (repo_id, number) DO UPDATE SET org_id = EXCLUDED.org_id, full_name = EXCLUDED.full_name,"
    " seq = EXCLUDED.seq, cause = EXCLUDED.cause, round_at = EXCLUDED.round_at, due_at = EXCLUDED.due_at,"
    " unknown = 0, failures = 0 WHERE hub.gh_merge_read.seq < EXCLUDED.seq"
)
"""Queue the pull requests of one push, due at once: a queued one starts a new round (its answers `unknown` and
failures counted from zero), a push the row has seen already changes nothing."""
MOVE = "UPDATE hub.gh_sync_position SET seq = %s, moved_at = %s WHERE name = 'merge_push'"
DUE = (
    "SELECT repo_id, number, org_id, full_name, seq, unknown, failures FROM hub.gh_merge_read"
    " WHERE due_at IS NOT NULL AND due_at <= %s ORDER BY due_at LIMIT %s"
)
SETTLE = (
    "UPDATE hub.gh_merge_read q SET due_at = t.due_at, unknown = t.unknown, failures = t.failures, read_at = %(now)s,"
    " outcome = t.outcome, error = t.error, head_sha = coalesce(t.head_sha, q.head_sha),"
    " base_sha = coalesce(t.base_sha, q.base_sha)"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::integer[], %(seqs)s::bigint[], %(dues)s::timestamptz[],"
    " %(unknowns)s::smallint[], %(failures)s::smallint[], %(outcomes)s::text[], %(errors)s::text[],"
    " %(heads)s::text[], %(bases)s::text[])"
    " AS t(repo_id, number, seq, due_at, unknown, failures, outcome, error, head_sha, base_sha)"
    " WHERE q.repo_id = t.repo_id AND q.number = t.number AND q.seq = t.seq"
)
"""The outcome of each read row by its primary key, only while no newer push opened a new round (`seq`): that round
stays due as the push left it."""
PAIRS = (
    "SELECT p.repository_id, p.number, p.head_sha, p.base_sha, p.mergeable FROM hub.gh_pull_merge p"
    " JOIN unnest(%s::bigint[], %s::integer[], %s::text[], %s::text[]) AS t(repository_id, number, head_sha, base_sha)"
    " ON p.repository_id = t.repository_id AND p.number = t.number AND p.head_sha = t.head_sha"
    " AND p.base_sha = t.base_sha"
)
"""The pairs of a batch's answers kept already, by the primary key."""
KEEP = (
    "INSERT INTO hub.gh_pull_merge (repository_id, number, head_sha, base_sha, recorded_base_sha, repo_id, mergeable,"
    " seq, read_at, compare_due_at)"
    " SELECT t.repository_id, t.number, t.head_sha, t.base_sha, t.recorded, t.repo_id, t.mergeable, t.seq, %(now)s,"
    " %(compare_at)s"
    " FROM unnest(%(repositories)s::bigint[], %(numbers)s::integer[], %(heads)s::text[], %(bases)s::text[],"
    " %(recorded)s::text[], %(repos)s::uuid[], %(answers)s::text[], %(seqs)s::bigint[])"
    " AS t(repository_id, number, head_sha, base_sha, recorded, repo_id, mergeable, seq)"
    " ON CONFLICT (repository_id, number, head_sha, base_sha) DO NOTHING"
)
"""The new pairs of a batch, once each: GitHub's answer for a pair is the fact, a later read of it changes no row."""
COMPARE_DUE = (
    "SELECT m.repository_id, m.number, m.head_sha, m.base_sha, m.recorded_base_sha, m.mergeable, c.id IS NOT NULL,"
    " c.mergeable, c.mergeable_head_sha, c.mergeable_base_sha"
    " FROM hub.gh_pull_merge m LEFT JOIN hub.core_pull c ON c.repo_id = m.repo_id AND c.number = m.number"
    " WHERE m.compare_due_at IS NOT NULL AND m.compare_due_at <= %s ORDER BY m.compare_due_at LIMIT %s"
)
COMPARED = (
    "UPDATE hub.gh_pull_merge m SET compare_due_at = NULL, compare_cause = t.cause, compared_at = %(now)s"
    " FROM unnest(%(repositories)s::bigint[], %(numbers)s::integer[], %(heads)s::text[], %(bases)s::text[],"
    " %(causes)s::text[]) AS t(repository_id, number, head_sha, base_sha, cause)"
    " WHERE m.repository_id = t.repository_id AND m.number = t.number AND m.head_sha = t.head_sha"
    " AND m.base_sha = t.base_sha AND m.compare_due_at IS NOT NULL"
)
COUNT = (
    "WITH t AS (SELECT * FROM unnest(%(kinds)s::text[], %(names)s::text[], %(counts)s::bigint[]) AS t(kind, name, n)),"
    " day AS (INSERT INTO hub.gh_sync_count (day, kind, name, count) SELECT %(day)s, kind, name, n FROM t"
    " ON CONFLICT (day, kind, name) DO UPDATE SET count = hub.gh_sync_count.count + EXCLUDED.count)"
    " INSERT INTO hub.gh_sync_total (kind, name, count) SELECT kind, name, n FROM t"
    " ON CONFLICT (kind, name) DO UPDATE SET count = hub.gh_sync_total.count + EXCLUDED.count"
)
"""The counts of one step on their UTC day and in their running totals, in one statement (module docstring)."""
STATEMENTS = (
    LOCK,
    UNLOCK,
    POSITION,
    NEWEST,
    PUSHES,
    BODY,
    CONCERNED,
    QUEUE,
    MOVE,
    DUE,
    SETTLE,
    PAIRS,
    KEEP,
    COMPARE_DUE,
    COMPARED,
    COUNT,
)
"""Every statement of the job; `tests/platform/hub/ghmirror/test_merges_timing.py` times each of them."""

_FRAGMENT = """
fragment Merge on PullRequest {
  number state mergeable headRefOid baseRefOid
  baseRef { target { oid } }
  potentialMergeCommit { parents(first: 3) { nodes { oid } } }
}"""


def merge_query(count: int) -> str:
    """The query of `count` pull requests of one repository (variables `owner`, `name`, `n0` ... `n<count-1>`): for each
    its state, GitHub's answer whether it can be merged, its head, the base it records, the tip of its base branch and
    the parents of its test merge commit; it asks `rateLimit` as every query of the hub's read client must."""
    if not 0 < count <= PULLS_MAX:
        raise ValueError(f"a query asks 1 to {PULLS_MAX} pull requests")
    names = "".join(f", $n{index}: Int!" for index in range(count))
    asked = "".join(f"\n    p{index}: pullRequest(number: $n{index}) {{ ...Merge }}" for index in range(count))
    return (
        f"query Merges($owner: String!, $name: String!{names}) {{\n  rateLimit {{ remaining resetAt }}\n"
        f"  repository(owner: $owner, name: $name) {{\n    databaseId{asked}\n  }}\n}}{_FRAGMENT}"
    )


class AnswerInvalid(ValueError):
    """GitHub's answer lacks a field or has one of another type than GitHub documents."""


@dataclass(frozen=True)
class Answer:
    """One pull request of a `merge_query` answer."""

    number: int
    state: str
    mergeable: str
    head_sha: str
    recorded_base_sha: str
    base_sha: str | None
    """The tip of the base branch; None when GitHub no longer has the branch."""
    merge_parents: tuple[str, ...] | None
    """The parents of the test merge commit; None without one."""


def _sha(value: Any) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value.lower()) is None:
        raise AnswerInvalid("sha")
    return value.lower()


def _word(node: Mapping[str, Any], name: str) -> str:
    value = node.get(name)
    if not isinstance(value, str) or not value.isalpha() or len(value) > 32:
        raise AnswerInvalid(name)
    return value


def parse_answer(node: Any) -> Answer | None:
    """One `...Merge` node; None for a pull request GitHub does not have (a null node)."""
    if node is None:
        return None
    if not isinstance(node, dict) or type(node.get("number")) is not int:
        raise AnswerInvalid("pullRequest")
    base_ref = node.get("baseRef")
    tip = None
    if base_ref is not None:
        target = base_ref.get("target") if isinstance(base_ref, dict) else None
        tip = _sha(target.get("oid") if isinstance(target, dict) else None)
    merge = node.get("potentialMergeCommit")
    parents: tuple[str, ...] | None = None
    if merge is not None:
        listed = merge.get("parents") if isinstance(merge, dict) else None
        nodes = listed.get("nodes") if isinstance(listed, dict) else None
        if not isinstance(nodes, list):
            raise AnswerInvalid("parents")
        parents = tuple(_sha(item.get("oid") if isinstance(item, dict) else None) for item in nodes)
    return Answer(
        number=int(node["number"]),
        state=_word(node, "state"),
        mergeable=_word(node, "mergeable"),
        head_sha=_sha(node.get("headRefOid")),
        recorded_base_sha=_sha(node.get("baseRefOid")),
        base_sha=tip,
        merge_parents=parents,
    )


def decide(answer: Answer | None) -> str:
    """The outcome of one answer (module docstring): `mergeable` or `conflicting` (kept for its pair), `unknown`,
    `closed` or `gone`."""
    if answer is None:
        return "gone"
    if answer.state != "OPEN":
        return "closed"
    if answer.base_sha is None:
        return "unknown"
    if answer.mergeable == "CONFLICTING":
        return "conflicting"
    pair = sorted((answer.head_sha, answer.base_sha))
    if answer.mergeable == "MERGEABLE" and answer.merge_parents is not None and sorted(answer.merge_parents) == pair:
        return "mergeable"
    return "unknown"


def compare_cause(
    mergeable: str,
    head_sha: str,
    recorded_base_sha: str,
    core_found: bool,
    core_mergeable: str | None,
    core_head: str | None,
    core_base: str | None,
) -> str:
    """The cause of one kept answer against the pull reader's row (module docstring)."""
    if not core_found:
        return "core_missing"
    if (core_head, core_base) != (head_sha, recorded_base_sha):
        return "core_unanswered" if core_head is None else "other_pair"
    if core_mergeable not in ("clean", "conflict"):
        return "core_unanswered"
    same = (core_mergeable == "clean") == (mergeable == "mergeable")
    return "equal" if same else "differs"


@dataclass
class Pacing:
    """At most `QUERIES_MAX` queries in `WINDOW_SECONDS` of the monotonic clock (module docstring)."""

    clock: Callable[[], float] = time.monotonic
    sent: deque[float] = field(default_factory=deque)

    def admits(self) -> bool:
        now = self.clock()
        while self.sent and now - self.sent[0] >= WINDOW_SECONDS:
            self.sent.popleft()
        return len(self.sent) < QUERIES_MAX

    def took(self) -> None:
        self.sent.append(self.clock())


@dataclass(frozen=True)
class Due:
    """A due read: the pull request, its round's push and the round's answers `unknown` and failures so far."""

    repo_id: UUID
    number: int
    org_id: UUID
    full_name: str
    seq: int
    unknown: int
    failures: int


@dataclass
class Counts:
    """The counts of one step by kind and name (`COUNT`)."""

    found: Counter[tuple[str, str]] = field(default_factory=Counter)

    def add(self, kind: str, name: str, by: int = 1) -> None:
        if name not in NAMES[kind]:
            raise ValueError(f"no counted name {kind}/{name}")
        if by:
            self.found[kind, name] += by

    def write(self, connection: Any, now: datetime) -> None:
        if not self.found:
            return
        items = sorted(self.found.items())
        connection.execute(
            COUNT,
            {
                "day": now.date(),
                "kinds": [key[0] for key, _ in items],
                "names": [key[1] for key, _ in items],
                "counts": [count for _, count in items],
            },
        )


def push_of(body: bytes) -> str | None:
    """The branch a stored `push` moved (`refs/heads/<branch>` without the prefix), None for a tag, a deletion or a body
    out of form."""
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(found, dict):
        return None
    ref, after = found.get("ref"), found.get("after")
    if not isinstance(ref, str) or not ref.startswith(_BRANCH) or len(ref) == len(_BRANCH):
        return None
    if found.get("deleted") is True or after == _DELETED:
        return None
    return ref[len(_BRANCH) :]


def walk(connection: Any, now: datetime, walk_max: int = WALK_MAX) -> int:
    """Step 1 in the caller's transaction (module docstring): the pull requests it queued."""
    position, moved_at = connection.execute(POSITION).fetchone()  # seeded by the migration
    newest = int(connection.execute(NEWEST).fetchone()[0] or 0)
    if moved_at is None:  # the first pass: no older push is read
        connection.execute(MOVE, (newest, now))
        return 0
    until = min(int(position) + walk_max, newest)
    if until <= int(position):
        return 0
    counts = Counts()
    counts.add("push", "walked", until - int(position))
    queued = 0
    for seq, repository in connection.execute(PUSHES, (int(position), until)).fetchall():
        row = connection.execute(BODY, (seq,)).fetchone()
        branch = None if row is None or repository is None else push_of(bytes(row[0]))
        if branch is None:
            counts.add("push", "ignored")
            continue
        counts.add("push", "branch")
        found = connection.execute(CONCERNED, {"branch": branch, "repository": str(repository)}).fetchall()
        rows = {(UUID(str(r[0])), int(r[3])): (UUID(str(r[1])), str(r[2]), "base" if r[4] else "head") for r in found}
        if not rows:
            counts.add("push", "ignored")
            continue
        keys = sorted(rows)
        connection.execute(
            QUEUE,
            {
                "seq": int(seq),
                "now": now,
                "repos": [key[0] for key in keys],
                "numbers": [key[1] for key in keys],
                "orgs": [rows[key][0] for key in keys],
                "names": [rows[key][1] for key in keys],
                "causes": [rows[key][2] for key in keys],
            },
        )
        queued += len(keys)
    counts.add("push", "queued", queued)
    connection.execute(MOVE, (until, now))
    counts.write(connection, now)
    return queued


@dataclass(frozen=True)
class Result:
    """The outcome of one due row after its read."""

    due: Due
    outcome: str
    """`answered` (a pair kept, `answer` set), `unknown`, `closed`, `gone`, `out_of_scope` or `failed`."""
    again: float | None = None
    """Seconds until the row is asked again (an answer `unknown`, a failure); None when the read closes."""
    error: str | None = None
    answer: Answer | None = None
    mergeable: str | None = None
    repository_id: int | None = None


def result_of(due: Due, answer: Answer | None, repository_id: int) -> Result:
    """The result of one row by its answer (`decide`), with the wait of an answer `unknown` of this round."""
    decision = decide(answer)
    if decision in ("mergeable", "conflicting"):
        return Result(due, "answered", answer=answer, mergeable=decision, repository_id=repository_id)
    if decision == "unknown":
        again = UNKNOWN_DELAYS[due.unknown] if due.unknown < len(UNKNOWN_DELAYS) else None
        return Result(due, "unknown", again=again, answer=answer)
    return Result(due, decision, answer=answer)


def failed(due: Due, code: str) -> Result:
    """The result of a row whose read failed with `code`, with the wait of this round's failures."""
    again = FAILURE_DELAYS[due.failures] if due.failures < len(FAILURE_DELAYS) else None
    return Result(due, "failed", again=again, error=code)


def settle(connection: Any, results: Sequence[Result], now: datetime, counts: Counts) -> None:
    """The results of one batch in the caller's transaction: each row's outcome (`SETTLE`), the new pairs (`KEEP`, after
    `PAIRS` for those kept already) and their counts."""
    if not results:
        return
    columns: dict[str, list[Any]] = {
        name: [] for name in ("repos", "numbers", "seqs", "dues", "unknowns", "failures", "outcomes", "errors")
    }
    heads: list[str | None] = []
    bases: list[str | None] = []
    for item in results:
        due = item.due
        unknown = due.unknown + (item.outcome == "unknown")
        failures = due.failures + (item.outcome == "failed")
        columns["repos"].append(due.repo_id)
        columns["numbers"].append(due.number)
        columns["seqs"].append(due.seq)
        columns["dues"].append(None if item.again is None else now + timedelta(seconds=item.again))
        columns["unknowns"].append(min(unknown, len(UNKNOWN_DELAYS)))
        columns["failures"].append(min(failures, len(FAILURE_DELAYS)))
        columns["outcomes"].append(item.outcome)
        columns["errors"].append(item.error if item.outcome == "failed" else None)
        answered = item.outcome == "answered" and item.answer is not None
        heads.append(item.answer.head_sha if answered and item.answer is not None else None)
        bases.append(item.answer.base_sha if answered and item.answer is not None else None)
        if item.outcome in ("unknown", "failed") and item.again is not None:
            counts.add("read", f"{item.outcome}_again")
        elif item.outcome != "answered":
            counts.add("read", item.outcome)
    connection.execute(SETTLE, {**columns, "heads": heads, "bases": bases, "now": now})
    _keep(connection, [item for item in results if item.outcome == "answered"], now, counts)


def _keep(connection: Any, answered: Sequence[Result], now: datetime, counts: Counts) -> None:
    """The answered rows' pairs: a pair kept already is counted `kept` (the same answer) or `changed` (another one) and
    keeps its row; a new pair is written once (`KEEP`) and counted `answered`."""
    pairs: dict[tuple[int, int, str, str], tuple[Result, Answer]] = {}
    for item in answered:
        answer = item.answer
        if answer is None or answer.base_sha is None or item.repository_id is None:
            continue
        pairs[(item.repository_id, item.due.number, answer.head_sha, answer.base_sha)] = (item, answer)
    if not pairs:
        return
    keys = sorted(pairs)
    kept = {
        (int(row[0]), int(row[1]), str(row[2]), str(row[3])): str(row[4])
        for row in connection.execute(
            PAIRS, ([k[0] for k in keys], [k[1] for k in keys], [k[2] for k in keys], [k[3] for k in keys])
        ).fetchall()
    }
    new = [key for key in keys if key not in kept]
    for key in keys:
        if key in kept:
            counts.add("read", "kept" if kept[key] == pairs[key][0].mergeable else "changed")
    counts.add("read", "answered", len(new))
    if not new:
        return
    connection.execute(
        KEEP,
        {
            "now": now,
            "compare_at": now + timedelta(seconds=SETTLE_SECONDS),
            "repositories": [key[0] for key in new],
            "numbers": [key[1] for key in new],
            "heads": [key[2] for key in new],
            "bases": [key[3] for key in new],
            "recorded": [pairs[key][1].recorded_base_sha for key in new],
            "repos": [pairs[key][0].due.repo_id for key in new],
            "answers": [pairs[key][0].mergeable for key in new],
            "seqs": [pairs[key][0].due.seq for key in new],
        },
    )


def due_rows(connection: Any, now: datetime, due_max: int = DUE_MAX) -> list[Due]:
    """The due reads, oldest first (`DUE`)."""
    return [
        Due(UUID(str(r[0])), int(r[1]), UUID(str(r[2])), str(r[3]), int(r[4]), int(r[5]), int(r[6]))
        for r in connection.execute(DUE, (now, due_max)).fetchall()
    ]


def batches(rows: Iterable[Due]) -> list[list[Due]]:
    """The due rows by repository, in batches of at most `PULLS_MAX`, in the order of their oldest row."""
    by_repo: dict[tuple[UUID, str], list[Due]] = {}
    for row in rows:
        by_repo.setdefault((row.org_id, row.full_name), []).append(row)
    return [group[start : start + PULLS_MAX] for group in by_repo.values() for start in range(0, len(group), PULLS_MAX)]


def parse_batch(answer: GraphQLAnswer, batch: Sequence[Due]) -> tuple[int, list[Answer | None]]:
    """GitHub's repository ID and the answer of each row of `batch` (`p<index>`) of a `merge_query` answer whose
    repository GitHub answered."""
    repository = answer.data.get("repository")
    if not isinstance(repository, dict) or type(repository.get("databaseId")) is not int:
        raise AnswerInvalid("repository")
    repository_id = int(repository["databaseId"])
    if repository_id <= 0:
        raise AnswerInvalid("databaseId")
    found: list[Answer | None] = []
    for index, due in enumerate(batch):
        parsed = parse_answer(repository.get(f"p{index}"))
        if parsed is not None and parsed.number != due.number:
            raise AnswerInvalid("number")
        found.append(parsed)
    return repository_id, found


def repository_missing(answer: GraphQLAnswer) -> str | None:
    """The code of a repository GitHub did not answer (`not_found` or `forbidden`), None while it answered."""
    if answer.data.get("repository") is not None:
        return None
    types = {issue.type for issue in answer.issues if issue.path[:1] == ("repository",)}
    return "forbidden" if "FORBIDDEN" in types else "not_found"


class Held(Exception):
    """The rate guard or GitHub holds every query: the pass ends, the rows stay due."""


async def read_batch(app: Any, batch: Sequence[Due]) -> list[Result]:
    """Read one batch (module docstring); `Held` for a hold."""
    owner, _, name = batch[0].full_name.partition("/")
    variables: dict[str, Any] = {"owner": owner, "name": name}
    variables.update({f"n{index}": due.number for index, due in enumerate(batch)})
    try:
        answer = await app.graphql(merge_query(len(batch)), variables)
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise Held from None
        LOG.warning("ghmirror.merges repository=%s failed: %s", batch[0].repo_id, error.code)
        return [failed(due, error.code) for due in batch]
    missing = repository_missing(answer)
    if missing is not None:
        return [failed(due, missing) for due in batch]
    try:
        repository_id, found = parse_batch(answer, batch)
    except AnswerInvalid:
        LOG.warning("ghmirror.merges repository=%s failed: invalid_answer", batch[0].repo_id)
        return [failed(due, "invalid_answer") for due in batch]
    return [result_of(due, item, repository_id) for due, item in zip(batch, found, strict=True)]


def compare(connection: Any, now: datetime, compare_max: int = COMPARE_MAX) -> int:
    """Step 3 in the caller's transaction (module docstring): the answers compared."""
    rows = connection.execute(COMPARE_DUE, (now, compare_max)).fetchall()
    if not rows:
        return 0
    counts = Counts()
    causes: list[str] = []
    for row in rows:
        cause = compare_cause(str(row[5]), str(row[2]), str(row[4]), bool(row[6]), row[7], row[8], row[9])
        causes.append(cause)
        counts.add("compare", cause)
    connection.execute(
        COMPARED,
        {
            "now": now,
            "repositories": [int(row[0]) for row in rows],
            "numbers": [int(row[1]) for row in rows],
            "heads": [str(row[2]) for row in rows],
            "bases": [str(row[3]) for row in rows],
            "causes": causes,
        },
    )
    counts.write(connection, now)
    return len(rows)


@dataclass
class _State:
    """The read client, its scope, its pacing and the event loop of this hub process (the client's token and lock
    belong to one loop, `github_access.client_for`: each job keeps its own)."""

    app: Any = None
    scope: github_access.Scope | None = None
    made: bool = False
    pacing: Pacing = field(default_factory=Pacing)
    loop: Any = None


STATE = _State()


def app_of(context: Any) -> Any:
    """The read client of this process, made once from the configuration as the pull reader makes its own
    (`github_access.client_for`), with the scope of the installation it reads with; while the one App's key has not
    arrived from the secrets socket there is none yet, and the next pass asks again."""
    if not STATE.made or (STATE.app is None and getattr(context.config, "dfx_app", None) is not None):
        STATE.app = github_access.client_of(context)
        STATE.scope = github_access.scope_of(context)
        STATE.made = True
    return STATE.app


def _spare(app: Any, now: datetime) -> bool:
    """Whether the client's budget has room for this background read: only while its guard is `ok`."""
    return bool(app.guard.state(now.timestamp()) == "ok")


def read(context: Any, app: Any, now_of: Callable[[], datetime]) -> int:
    """Step 2 (module docstring): the rows read; each batch's results are one transaction."""
    import asyncio  # noqa: PLC0415 - the job's own loop, made on first use

    with transaction(context.pool) as connection:
        rows = due_rows(connection, now_of())
    if not rows:
        return 0
    if STATE.scope is not None:
        STATE.scope.refresh_installed()  # GitHub's word on the installation, outside the transaction (ADR-1778)
        with transaction(context.pool) as connection:
            STATE.scope.refresh(connection)
    if STATE.loop is None:
        STATE.loop = asyncio.new_event_loop()
    done = 0
    for batch in batches(rows):
        counts = Counts()
        scope = STATE.scope
        if scope is not None and not scope.permits(batch[0].org_id, batch[0].full_name):
            results = [Result(due, "out_of_scope") for due in batch]
        else:
            if app is None or not _spare(app, now_of()) or not STATE.pacing.admits():
                break
            STATE.pacing.took()
            counts.add("read", "query")
            try:
                results = STATE.loop.run_until_complete(read_batch(app, batch))
            except Held:
                LOG.info("ghmirror.merges held by the rate guard of the GitHub App")
                with transaction(context.pool) as connection:
                    counts.write(connection, now_of())
                break
        now = now_of()
        with transaction(context.pool) as connection:
            settle(connection, results, now, counts)
            counts.write(connection, now)
        done += len(batch)
    return done


def run(context: Any, clock: Callable[[], datetime] | None = None) -> int:
    """One pass of the three steps (module docstring) while this process holds the lock; the rows read."""
    now_of = clock or context.clock
    with context.pool.connection() as held:
        locked = held.execute(LOCK).fetchone()
        if locked is None or not locked[0]:
            return 0
        try:
            with transaction(context.pool) as connection:
                walk(connection, now_of())
            done = read(context, app_of(context), now_of)
            with transaction(context.pool) as connection:
                compare(connection, now_of())
            return done
        finally:
            held.execute(UNLOCK)


def run_job(context: Any) -> None:
    """The job `ghmirror.merges`: one pass while the switch `github_mirror_reads` is on; off, it reads and writes
    nothing."""
    if context.config.features.enabled(GITHUB_MIRROR_READS):
        run(context)
