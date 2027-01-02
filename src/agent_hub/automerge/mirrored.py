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
  is missing that names the repository of the pull request or none. GitHub's list names the repository of a delivery and
  neither its pull request nor its commit, so a missing one holds every pull request of its repository, one that names
  no repository holds all, and one of another repository holds none (since 2026-12-31; before, any open gap held every
  build of the hub). With more than `ledger.MAX_MISSING` open gaps nothing is proven for any repository. A hub that
  compares no webhook proves nothing here. A gap closes when its delivery is stored, which is before the projector
  wrote what it says: until then the build waits as for any stored delivery, also for one stored after the build began
  (`ARRIVING`).
- *Two witnesses agree*: the pull reader, which asks GitHub itself, read the repository without an error and began its
  last completed reconciliation at most `RECONCILED_S` ago, and its row and the mirror's name the same state, draft,
  head and base; no delivery of the pull request is older than the reader's newest time of it by more than `SLACK_S`,
  and no reason is open for it (`ghmirror.sessionread`).

Beyond that each fact has its own condition:

- **Comments**, **reviews** and **timeline** (who made it a draft or ready): the reader reads none of their contents, so
  only the ledger can show a lost one, and it must have looked at the whole life of the pull request:
  - *from its opening* (`_broken`): the mirror holds the delivery that opened it, every webhook's list was compared
    from before that time on without a pause longer than GitHub keeps its list, and no gap of `EVENTS` of the
    repository since then was closed without its delivery (refused, expired, or replaced by an import, which brings
    none of the three). A push refused for its size is made good by the reader ("What the route refused" below);
  - *up to its newest change* (`_reached`): the ledger compared every webhook beyond the newest delivery of the pull
    request and the reader's newest time of it, by `PROVEN_S`. A build right after a change therefore asks GitHub for
    the three lists. A later change that is lost moves the reader's time of the pull request, so its facts are due and
    this condition fails again.
  Of the comments there are also at least as many as the reader counted at GitHub. The timeline names the two kinds of
  draft events alone, the only ones a rule reads (`rules.draft_hold`), with the time of the pull request in their
  delivery and the delivery's number as the event's ID; two of them in one second are GitHub's to order.
- **Check runs and statuses of the head** (`heldchecks.Head`): the state and the counts of the mirror are those the
  reader stored, and GitHub lists no delivery of checks that was lost (`_lost`). After a loss GitHub is asked for the
  head's lists, and the build judges the rows of the check runs and statuses beside them (`Mirrored.beside`,
  `hubfacts.check_lists`), so there neither a lost failure nor a row that holds the head is left out. Every other read
  of the head is GitHub's alone then: its workflow runs, and the check runs a rule asks for by name (`filter=all`). The
  same holds where a run whose App contradicts itself makes the two differ, which the reader cannot see
  (`display.unproven`): GitHub's own list may read that run as a display of the hub.
  A loss the ledger has not looked for yet does not count: it proves a commit only `PROVEN_S` after its newest
  delivery, so every build of a head whose checks just ended would ask GitHub. Until then a failed run that was lost and
  that a newer pass of its name hides is not seen on a head that carries the hub's own entry; without one GitHub is
  asked for the runs (`Mirrored._entered`), but only until the ledger proves the head's workflow runs
  (`heldchecks.Head.flows`).
- **What the head does not have** (`heldchecks.Head.flows`): its workflow runs, which the reader's state and counts
  leave out - a run that ends `startup_failure` has no check run at all -, an empty list, also of statuses beside
  the hub's own, a head without any check, and the hub's own displays, the entry of the light checks among them, which
  no count holds (`derive.counts_as_check`) and a rule reads (`Mirrored._entered`). The reader is no
  witness of these: for a head just pushed the hub fills its row from deliveries (`pulls.sync.head_ci`). So only the
  ledger shows a lost one, and it proves them from `BEFORE_S` before the opening, since a branch can be pushed and
  checked before its pull request, up to the newest change as for the lists, and up to the newest delivery of a check,
  a status or a workflow run of the commit. A build right after one of these therefore asks GitHub for them.
- **A commit without checks** (`_bare`), the head or the merge commit: the mirror stores nothing of it at all, no check
  run, no status, not even one that does not count, and no workflow run. `ci.head_checks` says `not_held` for a commit
  that has a workflow run alone, and drops that run.
- **Checks of GitHub's merge commit**: GitHub makes that commit after the head and the base it merges, so after the
  opening delivery; proven as the lists are and up to the commit's own newest delivery. The hub's own
  rows of the commit's checks (`hub.core_check`) are one more witness (`_agrees`): a run they know and the mirror does
  not, or knows with another result, is GitHub's to tell, so a check that runs again never reads as its old green one.
- **A head that moved during the build** (`still`): both witnesses still name the same head at the end.

**What the route refused** (`agent_hub.webhooks.routes`; a gap closed `settled`) is lost like any other delivery:

- *For its owner* (`403`, reason `owner`): the answer alone never shows whose delivery it was. Until 2026-12-27 the
  route gave it also to a delivery whose owner it could not read, the repository's own among them; one without a bound
  installation still gets it, and so does a listed repository of a further installation (ADR-2842) or one that was
  transferred. So no gap is left out for its reason. The one evidence that a gap is another repository's is the
  repository GitHub's own list names (`gh_delivery_gap.repository_id`): a gap that names one counts for that one alone,
  and a gap that names none counts for every repository, whatever hooks the hub held at its time.
- *A push for its size* (`413`): no answer of this module comes from a push. A new head of the pull request has a
  delivery of its own, and what a push says of a branch the reader's reconciliation reads at GitHub: afterwards the
  branch's row names GitHub's tip, and `standing.tips` proves none that the newest delivered push does not name. So it
  counts until a reconciliation that began `PROVEN_S` after it is complete (`LOST`). Any other event too large to store
  counts for good.

What no delivery carries stays a request: whether GitHub can merge the pull request with its merge commit, and an
approver's permission.

`Mirrored.proven_at` says until when the ledger proves the rows, `PROVEN_S` before its newest compared delivery: facts
kept again without a build are of that time, not of now (`agent_hub.automerge.unchanged`). The facts of a build keep it
too (`hub.core_pull_facts.proven_at`): a walk of the ledger over several passes, as after a long outage, ends long after
the newest delivery it compared, so no fixed time before the build proves that a run does not exist. The statements run
in the reader's jobs, never in a request of the Agent API (ADR-1191).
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

from agent_hub.automerge import buildhours, heldchecks
from agent_hub.deliveryledger import ledger
from agent_hub.deliveryledger import store as ledger_store
from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci, losses, sessionread
from agent_hub.pulls import derive

RECONCILED_S = heldchecks.RECONCILED_S
SLACK_S = 5
"""How much earlier than GitHub's time of a change its delivery may seem to arrive: GitHub's clock against the hub's. A
change that hides here is one the ledger must have looked beyond (`PROVEN_S`)."""
AHEAD = sessionread.AHEAD
PROVEN_S = SLACK_S + ledger.SETTLE_SECONDS
"""How far the ledger's newest compared delivery lies beyond what its list proves: an answer `2XX` counts as lost only
`ledger.SETTLE_SECONDS` after it was sent, and GitHub's time of a change and its delivery differ by up to `SLACK_S`."""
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
OF_COMMIT = ("check_run", "status", "workflow_run")
"""Those of `EVENTS` that tell of a commit, which may be older than its pull request."""
BEFORE_S = 3 * 24 * 3600
"""How long before the opening of a pull request the checks of its head must be proven too."""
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
    " AND w.seq <= COALESCE(%(through)s::bigint, w.seq) ORDER BY w.seq LIMIT %(ahead)s) n), r.reconciled_at"
    " FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id CROSS JOIN hub.gh_position p"
    " WHERE c.repo_id = %(repo)s AND c.number = %(number)s AND c.state = 'open' AND p.name = 'projector'"
    " AND r.github_id IS NOT NULL AND r.full_name IS NOT NULL AND r.reader = 'ok' AND r.read_error IS NULL"
    " AND r.reconciled_at >= %(since)s"
)
"""The reader's row of the pull request, the projector's state and the newest stored delivery of the repository that
waits for it, by their keys."""
UNSEEN = (
    "SELECT c.state = 'open', r.reader = 'ok' AND r.read_error IS NULL, r.reconciled_at >= %(since)s"
    " FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id"
    " WHERE c.repo_id = %(repo)s AND c.number = %(number)s"
)
"""Why `SCENE` found no row, by its keys, for the count of the builds alone (`buildhours`)."""
DIGESTS = "SELECT fact_digest, text_digest FROM hub.gh_pull WHERE id = %(pull)s AND owner = %(owner)s"
ACTED = (
    "SELECT min(e.at) FILTER (WHERE e.action = 'opened'), max(e.seq) FILTER (WHERE e.action = ANY(%(drafts)s)),"
    " max(e.seq) FILTER (WHERE e.action = ANY(%(heads)s))"
    " FROM hub.gh_pull_event e WHERE e.pull_id = %(pull)s AND e.owner = %(owner)s"
)
"""When the pull request was opened, None without that delivery, its newest delivered event that made it a draft or
ready, and the newest that named a head."""
DRAFT_EVENTS = (
    "SELECT e.action, e.at, e.seq, w.body FROM hub.gh_pull_event e JOIN hub.github_delivery_raw w ON w.seq = e.seq"
    " WHERE e.pull_id = %(pull)s AND e.owner = %(owner)s AND e.action = ANY(%(drafts)s) ORDER BY e.at, e.seq"
    " LIMIT %(limit)s"
)
THREADS = (
    "SELECT count(*), max(seq) FROM hub.gh_review_thread WHERE repository_id = %(repository)s AND number = %(number)s"
    " AND owner = %(owner)s"
)
_OPEN = (
    "(SELECT g.event, g.repository_id FROM hub.gh_delivery_gap g WHERE g.hook = h.hook AND g.closed_at IS NULL"
    " AND g.reason = '{reason}' ORDER BY g.delivered_at LIMIT %(most)s)"
)
GAPS = (
    "SELECT EXISTS (SELECT 1 FROM unnest(%(hooks)s::text[]) h(hook) CROSS JOIN LATERAL ("
    + " UNION ALL ".join(_OPEN.format(reason=reason) for reason in ledger_store.OPEN_REASONS)
    + ") o WHERE (o.event IS NULL OR o.event = ANY(%(events)s))"
    " AND (o.repository_id IS NULL OR o.repository_id = %(repository)s))"
)
"""Whether an open gap is of one of `EVENTS` or of no named event, and of the repository or of none GitHub's list named,
by the partial index of each reason: the order and the limit keep each read on it, whatever share of the never deleted
table the statistics expect to match. The limit is `ledger.MAX_MISSING`, above which `gapless` does not ask, so no gap
is left out unseen."""
ARRIVING = (
    "SELECT CASE WHEN count(*) = %(ahead)s THEN max(n.seq) ELSE max(n.seq) FILTER (WHERE EXISTS (SELECT 1"
    " FROM unnest(%(hooks)s::text[]) h(hook) JOIN hub.gh_delivery_gap g ON g.hook = h.hook"
    " AND g.delivery_id = n.delivery_id WHERE g.repository_id IS NULL OR g.repository_id = %(repository)s)) END"
    " FROM (SELECT w.seq, w.delivery_id FROM hub.github_delivery_raw w"
    " WHERE w.seq > (SELECT p.seq FROM hub.gh_position p WHERE p.name = 'projector')"
    " ORDER BY w.seq LIMIT %(ahead)s) n"
)
"""The newest stored delivery that still waits for the projector and that a gap of the repository, or of no named one,
was listed for: a lost delivery that arrived after all, by a redelivery or from GitHub's record (`deliveryledger
.contents`). Its gap closes when it is stored, which is before its content is projected, so until then the mirror lacks
what it says as it did while the gap was open, whatever number the build waits through (`load`). The stored deliveries
after the projector's position by the primary key, at most `AHEAD` of them, each with one probe of the gaps' unique
index per webhook; while `AHEAD` wait, the newest of them counts, as in `SCENE`. The position is a subquery of its own:
joined, the server may walk the primary key from the oldest stored delivery on and drop all up to the position."""
_GIVEN_UP = (
    " SELECT 1 FROM hub.gh_delivery_gap g WHERE g.hook = h.hook AND g.closed_by IN ('settled', 'expired', 'import')"
    " AND g.repository_id {repository} AND g.event {event} AND g.delivered_at >= %(since)s"
    " AND (g.event = 'push' AND g.reason = 'size' AND g.delivered_at < %(made_good)s) IS NOT TRUE"
    " ORDER BY g.delivered_at LIMIT 1"
)
LOST = (
    "SELECT EXISTS (SELECT 1 FROM unnest(%(hooks)s::text[]) h(hook) CROSS JOIN unnest(%(events)s::text[]) v(event)"
    " CROSS JOIN LATERAL ("
    # NULL: GitHub's list named no repository or no event, or the gap is older than the column of the repository
    + " UNION ALL ".join(
        f"({_GIVEN_UP.format(repository=repository, event=event)})"
        for repository in ("= %(repository)s", "IS NULL")
        for event in ("= v.event", "IS NULL")
    )
    + ") l)"
)
"""Whether a delivery of `EVENTS`, or of an event GitHub's list did not name, sent since the opening for the repository
was given up: its gap is closed and the delivery never stored; a push refused for its size only since `made_good`
(module docstring). One entry of the index `gh_delivery_gap_given_up` per hook and event, by its order and limit as in
`GAPS`; the pushes made good are passed over."""
KNOWN = (
    "SELECT c.kind, c.name, c.status = 'completed', c.conclusion, c.github_id FROM hub.core_check c"
    " WHERE c.repo_id = %(repo)s AND c.head_sha = %(sha)s AND c.kind IN ('check_run', 'status')"
    " AND c.github_id IS NOT NULL"
)
"""The checks of a commit as the hub's own rows know them, one per name and workflow, by the unique key."""
COMMIT = (
    "SELECT GREATEST((SELECT max(c.written_at) FROM hub.gh_check_run c WHERE c.repository_id = %(repository)s"
    " AND c.head_sha = %(sha)s AND c.owner = %(owner)s), (SELECT max(t.written_at) FROM hub.gh_status t"
    " WHERE t.repository_id = %(repository)s AND t.sha = %(sha)s AND t.owner = %(owner)s),"
    " (SELECT max(w.written_at) FROM hub.gh_workflow_run w WHERE w.repository_id = %(repository)s"
    " AND w.head_sha = %(sha)s AND w.owner = %(owner)s))"
)
"""The newest delivery of a check run, a status or a workflow run of a commit, None without one, by the indexes
`head_checks` reads."""
HEAD_NOW = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_pull c JOIN hub.gh_pull g ON g.repository_id = %(repository)s"
    " AND g.number = c.number AND g.owner = %(owner)s WHERE c.repo_id = %(repo)s AND c.number = %(number)s"
    " AND c.head_sha = %(sha)s AND g.head_sha = %(sha)s AND c.state = 'open' AND g.state = 'open')"
)
OLDEST = (
    "SELECT r.github_id, p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL,"
    " LEAST((SELECT min(k.as_of) FROM hub.gh_check_run k WHERE k.repository_id = r.github_id"
    " AND k.head_sha = c.head_sha AND k.owner = o.login), (SELECT min(t.as_of) FROM hub.gh_status t"
    " WHERE t.repository_id = r.github_id AND t.sha = c.head_sha AND t.owner = o.login),"
    " (SELECT min(COALESCE(w.created_at, w.as_of)) FROM hub.gh_workflow_run w WHERE w.repository_id = r.github_id"
    " AND w.head_sha = c.head_sha AND w.owner = o.login),"
    " (SELECT min(e.at) FROM hub.gh_pull g JOIN hub.gh_pull_event e ON e.pull_id = g.id AND e.owner = g.owner"
    " WHERE g.repository_id = r.github_id AND g.number = c.number AND g.owner = o.login AND e.action = 'opened'))"
    " FROM hub.core_pull c JOIN hub.core_repo r ON r.id = c.repo_id"
    " CROSS JOIN LATERAL (SELECT split_part(r.full_name, '/', 1) AS login) o CROSS JOIN hub.gh_position p"
    " WHERE c.repo_id = %(repo)s AND c.number = %(number)s AND p.name = 'projector' AND r.github_id IS NOT NULL"
    " AND r.full_name IS NOT NULL"
)
"""The oldest time of any stored check, status or workflow run of the pull request's head and of its opening, NULL
without any of them, and whether a rebuild may have cleared them (`doubtful`), by the indexes `COMMIT` reads. A workflow
run without `created_at` counts with its `as_of`. No index holds that expression, which keeps the read on the commit's
index: for the bare `min(w.created_at)` the server may walk `gh_workflow_run_newest` through every run of the repository
until it meets one of the head."""
STATEMENTS = (
    SCENE, UNSEEN, DIGESTS, ACTED, DRAFT_EVENTS, THREADS, GAPS, ARRIVING, LOST, KNOWN, COMMIT, HEAD_NOW, OLDEST,
)  # fmt: skip
"""The statements of this module beside those of `ghmirror.sessionread` and `ghmirror.ci`, each by a key or an index of
the pull request (`tests/platform/hub/automerge/test_mirrored_timing.py` times each)."""
APART = 7
"""How many of the rows of `Mirrored.digest` say nothing of a check (`load`): the two digests of the pull request's row,
its newest draft event, its newest head, its review threads, its comments and its reviews (`Mirrored.apart`)."""
_LAST = 2**62
"""Beyond every ID of GitHub: a page of a list after it names the list's count and version alone."""
_COMMIT_RE = re.compile(r"/commits/([0-9a-f]{40})/")


NEVER = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Projecting:
    """Deliveries of the repository stored before the build are not projected yet, up to the number `through`."""

    through: int


@dataclass(frozen=True)
class Repository:
    """The repository of the pull request as `_broken` needs it."""

    ident: int
    reconciled_at: datetime
    """When the reader's last completed reconciliation of it began."""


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
    """The ledger proves everything from the opening up to the newest change, so also the draft events."""
    head: heldchecks.Head | None = None
    doubted: heldchecks.Head | None = None
    """The rows of the head in place of `head` where a delivery of checks was lost (`_lost`), or where a run that does
    not prove who posted it (`display.unproven`) makes them differ from the reader's: no answer in place of GitHub's,
    but judged beside it (`beside`)."""
    now: datetime = datetime.min
    proven_at: datetime = NEVER
    """Until when the ledger proves these rows: a delivery lost before shows as a gap (module docstring)."""
    lists: dict[str, list[dict[str, Any]] | None] = field(default_factory=dict)
    merges: dict[str, heldchecks.Head | None] = field(default_factory=dict)
    apart: str = ""
    """The rows of `digest` but the checks of the head, hashed: equal while no delivery changed the pull request, its
    comments, its reviews, its review threads, its draft events or its head (`agent_hub.automerge.pendingwait`). Empty
    where the mirror's list of the comments or of the reviews is not certain, so nothing is said of them."""

    @property
    def owner(self) -> str:
        return self.repo.partition("/")[0]

    @property
    def whole(self) -> bool:
        """Whether the mirror proves every list of the pull request and of the checks of its head."""
        return self.timeline and None not in (self.comments, self.reviews) and self.head is not None and self.head.flows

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
            return self._of_head(self.head, path, query)
        if sha is None or sha != merge:
            return None
        found = self.merge_of(sha)
        return None if found is None else found.answer(path, query)

    def beside(self, path: str, query: heldchecks.Query) -> Any:
        """What the rows of the head would answer without the loss (`doubted`); None without one, and for a read they
        would leave to GitHub all the same."""
        return self._of_head(self.doubted, path, query)

    def doubt(self) -> None:
        """Take the head for one a delivery of whose checks was lost, as `load` does: the ledger found the loss since
        (`doubtful`)."""
        if self.head is not None:
            self.head, self.doubted = None, self.head

    def _of_head(self, head: heldchecks.Head | None, path: str, query: heldchecks.Query) -> Any:
        """The answer of the head's checks; what it lacks is one only where the ledger proves it (`Head.flows`)."""
        found = None if head is None else head.answer(path, query)
        if found is None or head is None or head.flows:
            return found
        if path.endswith(("/status", "/statuses")):
            # a list without a status that counts says that none was lost, which only the ledger proves
            counted = any(derive.counts_as_check("status", item.context) for item in head.checks.statuses)
            return found if counted and self._entered(head.checks) else None
        # the check runs: without `flows` the head answers no workflow runs (`heldchecks.Head.answer`). The hub's own
        # displays alone prove no check, and a missing one shows in no count (ADR-3794)
        proven = any(not display.is_display(run) for run in found) and (bool(query) or self._entered(head.checks))
        return found if proven else None

    @staticmethod
    def _entered(checks: ci.HeadChecks) -> bool:
        """Whether the mirror holds the entry of the light checks on the head or another display of the hub: a commit
        status on a head from before ADR-3794, else a check run. A rule asks whether the head carries one
        (`rules.checks.only_hub_statuses_open`), and no count shows that its delivery was lost."""
        return any(item.context == derive.LIGHT_STATUS for item in checks.statuses) or any(
            display.shown(run.app_id, run.app_slug, run.name) for run in checks.runs
        )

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
        None where the mirror cannot say or the hub's own rows say otherwise."""
        if sha not in self.merges:
            found = None
            if self.timeline:
                with _transaction(self.pool) as connection:
                    checks = ci.head_checks(connection, self.repository, self.owner, sha, self.now, enabled=True)
                    newest = _commit(connection, self.repository, self.owner, sha)
                    known = connection.execute(KNOWN, {"repo": self.repo_id, "sha": sha}).fetchall()
                if (
                    (_bare(checks, newest) or checks.state != ci.UNKNOWN)
                    and self.proven_at >= newest
                    and _agrees(checks, known)
                ):
                    found = heldchecks.Head(self.repo, self.number, sha, checks, whole=True, flows=True)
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


def _agrees(checks: ci.HeadChecks, known: Sequence[Any]) -> bool:
    """Whether the mirror's checks of a commit hold every one the hub's own rows know (`KNOWN`), with the same result or
    replaced by a newer one of its name."""
    held = {("check_run", run.id): (run.status == "completed", run.conclusion) for run in checks.runs}
    newest: dict[tuple[str, str], int] = {}
    for run in checks.runs:
        newest[("check_run", run.name)] = max(run.id, newest.get(("check_run", run.name), 0))
    for status in checks.statuses:
        done = status.state != "pending"
        held[("status", status.id)] = (done, status.state if done else None)
        newest[("status", status.context)] = max(status.id, newest.get(("status", status.context), 0))
    return all(
        held.get((kind, ident)) == (done, conclusion) or newest.get((kind, name), 0) > ident
        for kind, name, done, conclusion, ident in known
    )


def _commit(connection: Any, repository: int, owner: str, sha: str) -> datetime:
    """When the newest delivery of a commit's checks arrived, `NEVER` without one."""
    [newest] = connection.execute(COMMIT, {"repository": repository, "owner": owner, "sha": sha}).fetchone()
    return newest or NEVER


def _bare(checks: ci.HeadChecks, newest: datetime) -> bool:
    """Whether the mirror stores nothing of the commit (module docstring); `newest` is read after `checks`."""
    return checks.reasons == ("not_held",) and newest == NEVER


def _reached(rows: Sequence[ledger_store.Health]) -> datetime:
    """Until when the lists of all webhooks prove what was lost (`PROVEN_S`)."""
    through = min(item.compared_through or NEVER for item in rows)
    return NEVER if through == NEVER else through - timedelta(seconds=PROVEN_S)


def _broken(
    connection: Any, rows: Sequence[ledger_store.Health], repository: Repository, since: datetime, events: Sequence[str]
) -> str | None:
    """Why the ledger does not prove `events` of the repository from `since` on, in the words of `buildhours`: the
    lists were first compared later (`floor`), a pause was longer than GitHub keeps them (`unlisted`), or a delivery was
    given up (`lost`); None where it does."""
    for item in rows:
        if item.first_floor is None or item.first_floor > since:
            return buildhours.FLOOR
        if item.unlisted_until is not None and item.unlisted_until >= since:
            return buildhours.UNLISTED
    values = {
        "hooks": sorted(item.hook for item in rows),
        "events": list(events),
        "since": since,
        "repository": repository.ident,
        "made_good": repository.reconciled_at - timedelta(seconds=PROVEN_S),
    }
    return buildhours.LOST if connection.execute(LOST, values).fetchone()[0] else None


def _doubts(
    connection: Any,
    rows: Sequence[ledger_store.Health],
    repository: Repository,
    opened_at: datetime | None,
    *,
    changed: datetime,
    newest: datetime,
) -> tuple[bool, str | None]:
    """Whether the ledger proves the lists of a pull request opened at `opened_at` up to its newest change (`changed`),
    and the first reason why it does not prove them or what its head does not have, up to the commit's newest delivery
    (`newest`); None where it proves both. What no later look of the ledger repairs is named first."""
    reached = _reached(rows)
    if opened_at is None:
        return False, buildhours.UNOPENED
    broken = _broken(connection, rows, repository, opened_at, EVENTS)
    if broken is not None or reached < changed:
        return False, broken or buildhours.BEHIND
    broken = _broken(connection, rows, repository, opened_at - timedelta(seconds=BEFORE_S), OF_COMMIT)
    return True, broken or (buildhours.BEHIND if reached < newest else None)


def _lost(connection: Any, repository: int, checks: ci.HeadChecks, opened_at: datetime | None) -> bool:
    """Whether a delivery of checks was lost (`losses.lost`, as `heldchecks.head_of` and `ghmirror.sessionchecks` ask):
    a failed run whose delivery is lost shows in no row, and a newer pass of its name hides it in the reader's state
    too. Looked for from `BEFORE_S` before the oldest stored row, one a newer status replaced included, or before the
    opening where that is older, since the lost run may be older than every row."""
    assert checks.since is not None  # a state other than `unknown` has a run or a status
    return _lost_since(connection, repository, min(checks.since, opened_at or checks.since))


def _lost_since(connection: Any, repository: int, oldest: datetime) -> bool:
    return losses.lost(connection, repository, losses.CHECK_EVENTS, oldest - timedelta(seconds=BEFORE_S))


def doubtful(connection: Any, repo_id: UUID, number: int, built_at: datetime) -> bool:
    """Whether a delivery of checks may have been lost that facts built at `built_at` did not see, by the rule of
    `_lost`, for whoever keeps such facts without a build (`hubfacts._carry`). It asks the ledger itself and needs no
    proven mirror: `load` hands out nothing while a gap of the repository or of no named one is open or while the ledger
    did not compare every webhook in time, and no `doubted` head where the rows are not certain, but the ledger knows
    the loss all the same. An open gap counts here as in `load`: its repository's or no named one's. Where
    nothing of the head is stored it looks back from the build. During a rebuild of the mirror the rows do not show how
    old the head is, so it is doubtful, as is a pull request the hub has no row of."""
    row = connection.execute(OLDEST, {"repo": repo_id, "number": number}).fetchone()
    if row is None or row[1]:
        return True
    return _lost_since(connection, row[0], min(built_at, row[2] or built_at))


def _unseen(row: Sequence[Any] | None) -> str:
    """The reason of a pull request `SCENE` has no row of, from its row of `UNSEEN`."""
    if row is None or not row[0]:
        return buildhours.NO_ROW
    if not row[1]:
        return buildhours.UNREAD
    return buildhours.NO_ROW if row[2] else buildhours.NOT_RECONCILED


def gapless(
    connection: Any, hooks: Collection[str], repository: int, now: datetime
) -> list[ledger_store.Health] | None:
    """The rows of the webhooks when GitHub's own lists of deliveries show none of `EVENTS` missing now for the
    repository with GitHub's ID `repository` (module docstring), else None. A webhook whose list was not compared, or
    with more open gaps than can be looked through, says nothing of any repository."""
    rows = [item for item in ledger_store.health(connection) if item.hook in hooks]
    if not hooks or len(rows) != len(hooks):
        return None
    blind = {"not_compared", "list_failed", "import"}
    if any(blind & set(ledger.reasons_of(item, now)) for item in rows):
        return None
    missing = sum(item.open_failed + item.open_signature + item.open_unstored for item in rows)
    if not missing:
        return rows
    if missing > ledger.MAX_MISSING:  # an outage of the webhook, too many to look through for their events
        return None
    values = {"hooks": sorted(hooks), "events": list(EVENTS), "repository": repository, "most": ledger.MAX_MISSING}
    row = connection.execute(GAPS, values).fetchone()
    return None if row[0] else rows


def _ahead(
    connection: Any, row: Sequence[Any], hooks: Collection[str], now: datetime
) -> tuple[int | None, list[ledger_store.Health] | None]:
    """The number of the stored delivery a build of the pull request of `row` (`SCENE`) waits for, None without one,
    and the webhooks' rows where the ledger shows no gap (`gapless`). `ARRIVING` is asked after `gapless`: a gap that
    one saw closed has its delivery stored, so this read sees that delivery waiting or the projector beyond it. And it
    is asked before any row of the mirror is read, so what `load` reads then is read after the projection."""
    if row[13] is not None:
        return int(row[13]), None
    listed = gapless(connection, hooks, row[0], now)
    if listed is None:
        return None, None
    values = {"hooks": sorted(hooks), "repository": row[0], "ahead": AHEAD}
    arriving = connection.execute(ARRIVING, values).fetchone()[0]
    return (None if arriving is None else int(arriving)), listed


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
    through: int | None = None, proof: buildhours.Proof | None = None,
) -> Mirrored | Projecting | None:  # fmt: skip
    """The pull request as the mirror proves it (module docstring): None where the build asks GitHub, `Projecting` while
    a delivery stored before - up to `through`, once named - waits for the projector. `proof` gets what was proven and
    the first reason why no more was, for the count of the builds (`buildhours`)."""
    proof = buildhours.Proof() if proof is None else proof
    keys = {"repo": repo_id, "number": number, "since": now - timedelta(seconds=RECONCILED_S)}
    row = connection.execute(SCENE, {**keys, "ahead": AHEAD, "through": through}).fetchone()
    if row is None:
        proof.nothing(_unseen(connection.execute(UNSEEN, keys).fetchone()))
        return None
    if row[12]:
        proof.nothing(buildhours.REBUILD)
        return None
    ahead, listed = _ahead(connection, row, hooks, now)
    if ahead is not None:
        proof.nothing(buildhours.PROJECTING)
        return Projecting(ahead)
    github_id, repo, state, draft, sha, base, count, updated_at, checks_state, counts = row[:10]
    key = (github_id, number, repo.partition("/")[0])
    repository = Repository(github_id, row[14])
    names = {"repository": key[0], "number": number, "owner": key[2]}
    held = connection.execute(sessionread.HELD, {**names, "text": False}).fetchone()
    if held is None or listed is None:
        proof.nothing(buildhours.NO_ROW if held is None else buildhours.GAP)
        return None
    pull_id, held_state, merged, held_draft, held_sha, held_base, as_of, arrived, open_reason, opened, _body = held
    late = arrived < updated_at - timedelta(seconds=SLACK_S)
    agree = (held_state, merged, held_draft, held_sha, held_base) == (state, False, draft, sha, base)
    if open_reason or late or not agree:
        proof.nothing(buildhours.OPEN_REASON if open_reason else buildhours.LATE if late else buildhours.DISAGREE)
        return None
    own = {"pull": pull_id, "owner": key[2]}
    digests = connection.execute(DIGESTS, own).fetchone()
    opened_at, drafted, named = connection.execute(
        ACTED, {**own, "heads": list(HEADS), "drafts": list(DRAFTS)}
    ).fetchone()
    threads = connection.execute(THREADS, names).fetchone()
    comments = _listed(_page(connection, sessionread.COMMENTS, key, _LAST))
    reviews = _listed(_page(connection, sessionread.REVIEWS, key, _LAST))
    if comments is not None and comments.total < count:
        comments = None
    checks = ci.head_checks(connection, github_id, key[2], sha, now, enabled=True)
    newest = _commit(connection, github_id, key[2], sha)
    changed = max(arrived, updated_at)
    proven, doubt = _doubts(connection, listed, repository, opened_at, changed=changed, newest=newest)
    flows = doubt is None
    head, lost = None, False
    none_yet = flows and _bare(checks, newest) and checks_state == derive.rollup([])[0]
    same = checks.state != ci.UNKNOWN and (checks.state, checks.counts) == (checks_state, counts)
    # the reader cannot see that a run's App contradicts itself: GitHub is asked, and the rows stay beside its lists
    torn = not same and any(display.unproven(run.app_id, run.app_slug) for run in checks.runs)
    if none_yet or same or torn:
        head = heldchecks.Head(repo, number, sha, checks, whole=bool(opened), flows=flows)
        lost = same and _lost(connection, github_id, checks, opened_at)
    rows = (
        bytes(digests[0]),
        bytes(digests[1]),
        drafted,
        named,
        tuple(threads),
        comments,
        reviews,
        checks_digest(checks),
        # the lists of an unknown commit are empty whatever the mirror stores of it
        (checks.reasons, newest) if checks.state == ci.UNKNOWN else None,
    )
    sure = comments is not None and reviews is not None
    found = Mirrored(
        pool, repo_id, github_id, repo, number, pull_id, sha, draft, int(named or 0),
        hashlib.sha256(repr((sha, base, draft, *rows)).encode()).hexdigest(), as_of,
        mergeable=row[10] if row[11] else None, head=None if lost or torn else head,
        doubted=head if lost or torn else None, now=now, proven_at=_reached(listed),
        apart=hashlib.sha256(repr((sha, base, draft, *rows[:APART])).encode()).hexdigest() if sure else "",
    )  # fmt: skip
    if proven:
        found = replace(found, comments=comments, reviews=reviews, timeline=True)
    given = (found.comments, found.reviews, found.timeline or None, found.head, flows or None)
    missing = [name for name, value in zip(buildhours.PARTS, given, strict=True) if value is None]
    # what lasts before what passes
    proof.gave(missing, buildhours.LOST if lost and doubt in {None, buildhours.BEHIND} else doubt or buildhours.ROWS)
    return found
