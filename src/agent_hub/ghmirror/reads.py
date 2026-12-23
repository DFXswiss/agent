"""The hub's own reads of GitHub in comparison with the mirror (ADR-2032 package S8, first slice; plan section 8 S8,
"Compared: each fact of a build against the read it replaces").

Package S8 moves the hub's own consumers - the facts build of auto-merge and the merge assessment, the coordinator's
reads, the release facts, the stages, the build heads and the merge executor's looks - from their reads of GitHub to
the mirror. Before any of them moves, the two paths run side by side and every difference is counted. This first slice
compares the reads whose facts the mirror of S3a already holds, a pull request (`hub.gh_pull`) and a repository
(`hub.gh_repo`):

- consumer `facts` (`agent_hub.automerge.hubfacts.AppRead`: the build and its rule modules `gate` and
  `mergepolicy.inputs`), read `pull`: `GET /repos/{o}/{r}/pulls/{n}`, the rows H-14 and H-27 of the inventory
  (docs/platform/github-request-inventory/hub.md);
- consumer `facts`, read `repository`: `GET /repos/{o}/{r}`, the rows H-15, H-28, H-52 (its repository part) and H-56;
- consumer `merge` (`agent_hub.merging.github_writer.AppWriter.merged_at`, the executor's look), read `pull`: the row
  H-62.

The rule modules of a build share one answer per pass (`AppRead.memo`), so an answer is compared once, where it left
GitHub (`AppRead._ask`), and counted by its consumer and read, not by each rule module that reads it from the memo.

- **Seen** (`Witness.seen`, called by the two consumers right after GitHub answered): the answer is read at once with
  the mirror's own reader of a delivery (`agent_hub.ghmirror.facts`: a pull request's answer as the `pull_request`
  object of a delivery with its base's repository, a repository's answer as a delivery's `repository`), so the same
  fields are compared in the same form and no text is kept - only the facts, with the digest of a pull request's title
  and body. An answer the reader cannot read is counted `unreadable` at once. At most `MAX_WAITING` answers wait, in the
  hub process; one more is counted in `agent_hub_github_mirror_reads_dropped_total` and not compared. Nothing is
  written, no statement runs, and `seen` never raises into its consumer.
- **Settled** (the job `ghmirror.reads` every `PASS_SECONDS`): an answer is compared only `SETTLE_SECONDS` after it
  was read, so a delivery that reaches the mirror seconds after the read does not count as a difference. Up to
  `PER_PASS` settled answers are compared in one transaction of three statements: the projector's state (`REBUILDING`,
  by the primary key of `hub.gh_position`; while a rebuild of the mirror is requested, clears or replays, nothing is
  compared and the answers wait), the pull requests by their GitHub ID (`PULLS`, the primary key of `hub.gh_pull`)
  and the repositories by theirs (`REPOSITORIES`, the primary key of `hub.gh_repo`), each with whether its object has
  an open reason `tie` (the partial index `gh_sync_reason_open`).
- **The cause** of each answer (`cause_of`), against the mirror's row as it stands when compared. Explained
  (`EXPLAINED`):
  - `equal`: every compared field agrees (`PULL_FIELDS`, `REPOSITORY_FIELDS`);
  - `read_older`: a field differs and the mirror's fact is newer than GitHub's answer (GitHub's `updated_at`, the
    mirror's `as_of`): the object changed after the read, which explains the difference;
  - `not_projected`: the mirror holds no row of the object (no delivery of it since the hook; S3c's import brings
    them), and `repository_unknown` for a pull request whose repository the mirror does not hold either.
  Differences (`UNEXPLAINED`):
  - `unreadable`: the answer lacks a field the mirror's reader needs (counted when seen);
  - `mirror_behind`: a field differs and the mirror's fact is older than the answer, `SETTLE_SECONDS` after the read:
    a delivery is missing or late;
  - `tie`: a field differs while the mirror's object has an open reason `tie` (two facts of one time, S3a);
  - `base_sha`: only the base's commit differs at the same time of the fact - kept apart, because whether GitHub moves
    a pull request's `base.sha` without a new `updated_at` is what this comparison finds out;
  - `projection`: any other difference at the same time of the fact, a defect of the mirror's projection.
  A day is clean when no difference was counted - `sum(increase(agent_hub_github_mirror_reads_total{cause=~"..."}
  [1d]))` over the five is 0 -, no answer was dropped (`agent_hub_github_mirror_reads_dropped_total`) and answers
  were compared (the cause `equal` rose). Seven such days in production are the condition before a consumer reads the
  mirror (plan section 8; the switches `github_mirror_facts` and `github_mirror_merge` of a later slice). Each
  difference is logged with the pull request's or repository's GitHub ID and the names of the fields that differ,
  never a value, at most `LOGGED_PER_PASS` lines a pass.
- **Not compared here**: GitHub's `mergeable` (a kept read of S6), the merge methods of a repository (no column of
  `hub.gh_repo` yet), and every fact the mirror does not hold yet - checks, statuses and runs (S4), refs and commits
  (S5), files, comparisons, rules and permissions (S6), reviews and the timeline (S3b, S3c); each comes with its table.

The figures are kept in the hub process, like those of the echo of S1b (`agent_hub.github_echo`), and the job
`storage.textfile` writes them while the switch `github_mirror_facts_compare` is on, every series from zero:
`agent_hub_github_mirror_reads_total{consumer,read,cause}`, `agent_hub_github_mirror_reads_waiting`,
`agent_hub_github_mirror_reads_dropped_total` and `agent_hub_github_mirror_reads_failures_total{stage}`. A restart of
the hub drops the waiting answers uncounted. The comparison runs only while `github_mirror` is on as well, since the
mirror is projected only then; off, the answers are not kept and the figures are dropped.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_FACTS_COMPARE
from agent_hub.ghmirror import facts

LOG = logging.getLogger("agent_hub.ghmirror.reads")
PASS_SECONDS = 30.0
SETTLE_SECONDS = 120
"""How long after GitHub's answer it is compared: the projector's pass of 1 s, the relay and GitHub's own sending stay
far below it, so a difference that lasts seconds is never counted; a delivery later than this is a difference."""
MAX_WAITING = 10_000
"""The answers that wait for their comparison at most: about 25 minutes of the facts build at its bound of
`hubfacts.PER_PASS` builds a second with three answers each, far beyond `SETTLE_SECONDS`."""
PER_PASS = 2_000
"""The settled answers one pass compares at most: two statements of at most this many keys each."""
LOGGED_PER_PASS = 20
"""The differences one pass logs at most; every one is counted."""
FACTS, MERGE = "facts", "merge"
CONSUMERS = (FACTS, MERGE)
PULL, REPOSITORY = "pull", "repository"
READS = (PULL, REPOSITORY)
EQUAL, READ_OLDER, NOT_PROJECTED, REPOSITORY_UNKNOWN = "equal", "read_older", "not_projected", "repository_unknown"
UNREADABLE, MIRROR_BEHIND, TIE, BASE_SHA, PROJECTION = "unreadable", "mirror_behind", "tie", "base_sha", "projection"
EXPLAINED = (EQUAL, READ_OLDER, NOT_PROJECTED, REPOSITORY_UNKNOWN)
UNEXPLAINED = (UNREADABLE, MIRROR_BEHIND, TIE, BASE_SHA, PROJECTION)
CAUSES = (*EXPLAINED, *UNEXPLAINED)
STAGES = ("seen", "compare")
PULL_FIELDS = (
    "repository_id",
    "number",
    "state",
    "merged",
    "draft",
    "author_id",
    "author_login",
    "head_ref",
    "head_sha",
    "head_repository_id",
    "base_ref",
    "base_sha",
    "label_ids",
    "labels",
    "merge_sha",
    "auto_merge",
    "declared_class",
    "declared_switches",
    "text_digest",
)
"""The facts of a pull request the comparison holds side by side: every column of `hub.gh_pull` the projector writes
from a pull request object, but its times (`as_of` orders, `created_at`, `closed_at`, `merged_at` and `merged_by` are
no input of a consumer of this slice)."""
REPOSITORY_FIELDS = ("owner_id", "owner_login", "full_name", "private", "fork", "archived", "default_ref", "deleted")
"""The facts of a repository the comparison holds side by side: every column of `hub.gh_repo` but its time."""
UNORDERED = frozenset({"label_ids", "labels"})
"""Fields whose order GitHub does not promise: compared as sets."""
READS_NAME = "agent_hub_github_mirror_reads_total"
WAITING_NAME = "agent_hub_github_mirror_reads_waiting"
DROPPED_NAME = "agent_hub_github_mirror_reads_dropped_total"
FAILURES_NAME = "agent_hub_github_mirror_reads_failures_total"

_PULL_PATH = re.compile(r"^/repos/[^/]+/[^/]+/pulls/[0-9]+$")
_REPOSITORY_PATH = re.compile(r"^/repos/[^/]+/[^/]+$")

REBUILDING = (
    "SELECT replay_until IS NOT NULL OR clearing OR rebuild_requested_at IS NOT NULL"
    " FROM hub.gh_position WHERE name = 'projector'"
)
"""Whether the projector rebuilds the mirror (`agent_hub.ghmirror.rebuild`): its tables are cleared and replayed, so
nothing is compared meanwhile (as `agent_hub.ghmirror.compare` pauses)."""
PULLS = (
    "SELECT p.id, p.repository_id, p.number, p.state, p.merged, p.draft, p.author_id, p.author_login, p.head_ref,"
    " p.head_sha, p.head_repository_id, p.base_ref, p.base_sha, p.label_ids, p.labels, p.merge_sha, p.auto_merge,"
    " p.declared_class, p.declared_switches, p.text_digest, p.as_of, EXISTS (SELECT 1 FROM hub.gh_sync_reason s"
    " WHERE s.kind = 'pull' AND s.object_id = p.id AND s.closed_at IS NULL AND s.cause = 'tie')"
    " FROM hub.gh_pull p WHERE p.id = ANY(%s::bigint[])"
)
"""The mirror's pull requests by GitHub's ID (the primary key of `hub.gh_pull`), in the order of `PULL_FIELDS` after
the ID, with `as_of` and the open tie."""
REPOSITORIES = (
    "SELECT r.id, r.owner_id, r.owner_login, r.full_name, r.private, r.fork, r.archived, r.default_ref, r.deleted,"
    " r.as_of, EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'repository' AND s.object_id = r.id"
    " AND s.closed_at IS NULL AND s.cause = 'tie')"
    " FROM hub.gh_repo r WHERE r.id = ANY(%s::bigint[])"
)
"""The mirror's repositories by GitHub's ID (the primary key of `hub.gh_repo`), in the order of `REPOSITORY_FIELDS`
after the ID, with `as_of` and the open tie."""
STATEMENTS = (REBUILDING, PULLS, REPOSITORIES)

Fact = facts.PullFact | facts.RepoFact


@dataclass(frozen=True)
class Seen:
    """One answer of GitHub as the mirror's reader reads it, with the time it was read."""

    consumer: str
    read: str
    at: datetime
    fact: Fact

    @property
    def repository_id(self) -> int:
        """The repository's GitHub ID: the pull request's, or the repository's own."""
        return self.fact.repository_id if isinstance(self.fact, facts.PullFact) else self.fact.id


@dataclass(frozen=True)
class Found:
    """The cause of one compared answer and the fields that differ."""

    seen: Seen
    cause: str
    fields: tuple[str, ...] = ()


def read_of(path: str, params: Mapping[str, Any] | None) -> str | None:
    """The read a request is (`PULL`, `REPOSITORY`), None for any other: only a path without a query."""
    if params:
        return None
    if _PULL_PATH.fullmatch(path):
        return PULL
    if _REPOSITORY_PATH.fullmatch(path):
        return REPOSITORY
    return None


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def fact_of(read: str, data: object) -> Fact | None:
    """GitHub's answer as the mirror's reader reads a delivery (module docstring, "Seen"); None when it cannot."""
    answer = _obj(data)
    if read == REPOSITORY:
        return facts.repository({"repository": answer})
    payload = {"action": "edited", "repository": _obj(_obj(answer.get("base")).get("repo")), "pull_request": answer}
    try:
        return facts.read("pull_request", payload).pull
    except facts.Missing:
        return None


def _value(name: str, value: Any) -> object:
    """A field in the form both sides are compared in: labels as a sorted tuple, any other list as a tuple (the
    database answers an array as a list, the reader of a delivery gives a tuple); a digest is `bytes` on both sides."""
    if name in UNORDERED:
        return tuple(sorted(value))
    if isinstance(value, list | tuple):
        return tuple(value)
    return value


def cause_of(fact: Fact, row: Sequence[Any] | None, *, repository_known: bool = True) -> tuple[str, tuple[str, ...]]:
    """The cause and the differing fields of one answer against the mirror's row (module docstring, "The cause"):
    `row` is the mirror's row in the order of `PULLS` or `REPOSITORIES` (None without one), `repository_known` whether
    the mirror holds the pull request's repository."""
    pull = isinstance(fact, facts.PullFact)
    names = PULL_FIELDS if pull else REPOSITORY_FIELDS
    if row is None:
        return (NOT_PROJECTED if repository_known or not pull else REPOSITORY_UNKNOWN), ()
    mirrored = dict(zip(names, row[1 : 1 + len(names)], strict=True))
    as_of, tie = row[1 + len(names)], row[2 + len(names)]
    differ = tuple(name for name in names if _value(name, getattr(fact, name)) != _value(name, mirrored[name]))
    if not differ:
        return EQUAL, ()
    if tie:
        return TIE, differ
    if as_of > fact.as_of:
        return READ_OLDER, differ
    if as_of < fact.as_of:
        return MIRROR_BEHIND, differ
    return (BASE_SHA if differ == ("base_sha",) else PROJECTION), differ


def compare(connection: Any, items: Sequence[Seen]) -> list[Found] | None:
    """Compare settled answers in the caller's transaction (module docstring, "Settled"); None while the mirror is
    rebuilt, so the caller keeps them."""
    if connection.execute(REBUILDING).fetchone()[0]:  # the row is seeded by the mirror's migration
        return None
    pull_ids = sorted({item.fact.id for item in items if isinstance(item.fact, facts.PullFact)})
    repository_ids = sorted({item.repository_id for item in items})
    pulls = {int(row[0]): row for row in connection.execute(PULLS, (pull_ids,)).fetchall()} if pull_ids else {}
    repositories = {int(row[0]): row for row in connection.execute(REPOSITORIES, (repository_ids,)).fetchall()}
    found: list[Found] = []
    for item in items:
        if isinstance(item.fact, facts.PullFact):
            known = item.repository_id in repositories
            cause, fields = cause_of(item.fact, pulls.get(item.fact.id), repository_known=known)
        else:
            cause, fields = cause_of(item.fact, repositories.get(item.fact.id))
        found.append(Found(item, cause, fields))
    return found


class Witness:
    """The answers waiting for their comparison and the figures of the hub process (module docstring); safe for the
    hub's threads (the merge executor) and its event loop (the facts build)."""

    def __init__(self, clock: Callable[[], datetime] | None = None, max_waiting: int = MAX_WAITING) -> None:
        self.clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._max_waiting = max_waiting
        self._lock = threading.Lock()
        self.on = False
        self._reset()

    def _reset(self) -> None:
        self._waiting: deque[Seen] = deque()
        self._counts: dict[tuple[str, str, str], int] = {}
        self._failures: dict[str, int] = {}
        self.dropped = 0

    def switch(self, on: bool) -> None:
        """The switches of this pass (`run`): off drops every waiting answer and every figure."""
        with self._lock:
            if not on:
                self._reset()
            self.on = on

    def failed(self, stage: str, error: BaseException) -> None:
        """A failure at `stage` (`STAGES`): counted and logged, never raised."""
        with self._lock:
            self._failures[stage] = self._failures.get(stage, 0) + 1
        LOG.warning("ghmirror.reads stage=%s failed (%s)", stage, type(error).__name__)

    def seen(self, consumer: str, path: str, params: Mapping[str, Any] | None, data: object) -> None:
        """GitHub's answer `data` to `consumer`'s request of `path` (module docstring, "Seen"): kept for its comparison
        when it is a pull request's or a repository's, counted `unreadable` when the mirror's reader cannot read it.
        Nothing while the switches are off; never raises."""
        if not self.on:
            return
        try:
            read = read_of(path, params)
            if read is None:
                return
            at = self.clock()
            fact = fact_of(read, data)
            with self._lock:
                if not self.on:
                    return
                if fact is None:
                    self._count(consumer, read, UNREADABLE)
                    return
                if len(self._waiting) >= self._max_waiting:
                    self.dropped += 1
                    return
                self._waiting.append(Seen(consumer, read, at, fact))
        except Exception as error:
            self.failed("seen", error)

    def due(self, now: datetime, limit: int = PER_PASS) -> list[Seen]:
        """Take up to `limit` answers read at least `SETTLE_SECONDS` before `now`, the oldest first."""
        settled = now - timedelta(seconds=SETTLE_SECONDS)
        taken: list[Seen] = []
        with self._lock:
            while self._waiting and len(taken) < limit and self._waiting[0].at <= settled:
                taken.append(self._waiting.popleft())
        return taken

    def put_back(self, items: Sequence[Seen]) -> None:
        """Give answers `due` took back in front, in their order (a rebuild of the mirror, a failed pass); beyond
        `MAX_WAITING` the newest are dropped and counted; while the switches are off they are dropped with the rest."""
        with self._lock:
            if self.on:
                self._waiting.extendleft(reversed(items))
                while len(self._waiting) > self._max_waiting:
                    self._waiting.pop()
                    self.dropped += 1

    def counted(self, found: Iterable[Found]) -> None:
        """Count compared answers by consumer, read and cause."""
        with self._lock:
            if not self.on:
                return
            for item in found:
                self._count(item.seen.consumer, item.seen.read, item.cause)

    def _count(self, consumer: str, read: str, cause: str) -> None:
        key = (consumer, read, cause)
        self._counts[key] = self._counts.get(key, 0) + 1

    def counts(self) -> dict[tuple[str, str, str], int]:
        """A copy of the counted answers by `(consumer, read, cause)`."""
        with self._lock:
            return dict(self._counts)

    def waiting(self) -> int:
        """The answers waiting for their comparison."""
        with self._lock:
            return len(self._waiting)

    def lines(self) -> list[str]:
        """The figures in the Prometheus text format (module docstring), every series from zero; none while the
        switches are off."""
        with self._lock:
            if not self.on:
                return []
            counts, failures = dict(self._counts), dict(self._failures)
            waiting, dropped = len(self._waiting), self.dropped
        grid = {(consumer, read, cause): 0 for consumer in CONSUMERS for read in READS for cause in CAUSES}
        return [
            f"# HELP {READS_NAME} The hub's own reads of a pull request or a repository at GitHub compared with the"
            " mirror, by consumer, read and cause (ADR-2032 S8).",
            f"# TYPE {READS_NAME} counter",
            *(
                f'{READS_NAME}{{consumer="{c}",read="{r}",cause="{k}"}} {n}'
                for (c, r, k), n in sorted({**grid, **counts}.items())
            ),
            f"# HELP {WAITING_NAME} Answers of GitHub waiting {SETTLE_SECONDS} s for their comparison with the mirror"
            " (ADR-2032 S8).",
            f"# TYPE {WAITING_NAME} gauge",
            f"{WAITING_NAME} {waiting}",
            f"# HELP {DROPPED_NAME} Answers of GitHub not compared because {MAX_WAITING} were waiting (ADR-2032 S8).",
            f"# TYPE {DROPPED_NAME} counter",
            f"{DROPPED_NAME} {dropped}",
            f"# HELP {FAILURES_NAME} Failures of the comparison of the hub's reads with the mirror by stage; none"
            " reached a consumer (ADR-2032 S8).",
            f"# TYPE {FAILURES_NAME} counter",
            *(f'{FAILURES_NAME}{{stage="{stage}"}} {failures.get(stage, 0)}' for stage in STAGES),
        ]


WITNESS = Witness()
"""The answers and figures of the hub process (`Witness`)."""


def _logged(found: Sequence[Found]) -> None:
    """Log the unexplained differences of a pass, at most `LOGGED_PER_PASS`: IDs and field names, never a value."""
    differences = [item for item in found if item.cause in UNEXPLAINED]
    for item in differences[:LOGGED_PER_PASS]:
        fact = item.seen.fact
        LOG.warning(
            "ghmirror.reads consumer=%s read=%s cause=%s repository_id=%s object_id=%s fields=%s",
            item.seen.consumer,
            item.seen.read,
            item.cause,
            item.seen.repository_id,
            fact.id,
            ",".join(item.fields),
        )


def run(context: Any, clock: Callable[[], datetime] | None = None, limit: int = PER_PASS) -> int:
    """One pass (module docstring, "Settled"): the answers compared."""
    switches = context.config.features
    on = switches.enabled(GITHUB_MIRROR_FACTS_COMPARE) and switches.enabled(GITHUB_MIRROR)
    WITNESS.switch(on)
    if not on:
        return 0
    items = WITNESS.due((clock or context.clock)(), limit)
    if not items:
        return 0
    try:
        with transaction(context.pool) as connection:
            found = compare(connection, items)
    except Exception as error:
        WITNESS.failed("compare", error)
        WITNESS.put_back(items)
        return 0
    if found is None:
        WITNESS.put_back(items)
        return 0
    WITNESS.counted(found)
    _logged(found)
    return len(found)


def run_job(context: Any) -> None:
    """The job `ghmirror.reads`: one pass (`run`), which reads nothing while a switch is off."""
    run(context)
