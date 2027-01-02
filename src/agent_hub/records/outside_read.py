"""The hub's own read of the pull requests outside the core repositories (docs/platform/pull-request-records.md, "The
hub acts outside the core repositories"; migration `20261224101011_pull_record_pull_hub`), behind the switch
`pull_records_outside_hub`, which acts only while `pull_records` and `pull_records_all_repositories` are on too
(`acting`).

The reader `pulls.read` calls `read_due` at the end of each of its passes, on its event loop and with its client sharing
the reader's one rate guard of the installation (`agent_hub.pulls.reader.Reader._outside`), as it
builds the facts of auto-merge (`agent_hub.pulls.reader`); no device and no request reads GitHub for it (KONZEPT E-88,
E-93). A pass reads at most `PER_PASS` due rows of `hub.pull_record_pull` of the organization whose installation the
hub reads with (`github_access.Scope.org_id`), the oldest read first (`DUE`), and never more than `HOUR_MAX` rows in any
hour (`Budget`, the bound of H-97 in docs/platform/github-request-inventory/hub.md).

The read budget (#2549): a row is due when it is not merged and the time its last read named (`read_due_at`) has come
(partial index `pull_record_pull_due`), or when it changed after its last read - a new head, a review record, a Ready or
a start of the light checks marked on it, or the writer's outcome (`updated_at > read_at` or `head_at > read_at`,
partial index `pull_record_pull_changed`) - and that read is older than `READ_SECONDS`. Each read names the next one
(`WRITE`): `READ_SECONDS` while the row is busy - a Ready or a start of the light checks waits for it, a merge waits for
it (a build of its head without a hold younger than `RECENT_SECONDS`, so a base changed on GitHub is seen within a
minute, #2598), or its head, its records or the facts the hub read changed within `RECENT_SECONDS` -,
`PENDING_SECONDS` while the checks of its head are pending or it waits for an earlier pull request only GitHub answers
for, else `QUIET_SECONDS`. So an open pull request nobody works on is read twice an hour, not sixty times. A
refusal of Ready that the read decides makes the row due at once (`outside_ready.DUE_NOW`, never sooner than
`READ_SECONDS` after its last read), so a session that asks on a quiet row waits a minute, not half an hour.

A merged row is read again only after a change, or while a live merge request waits for the merge commit no read named
yet (`facts_of`): every `READ_SECONDS`, for `RECENT_SECONDS` after the row's last change. GitHub may show the merge
before its commit, and the request ends `merged` only with that commit (follow-up of #5291).

A closed row and one `OUT_OF_SCOPE` are read again every `QUIET_SECONDS` (the review findings of #2549), so a pull
request that reopens or a repository the installation reaches since is seen within half an hour, and never sooner: such
a row is never busy. Once it has not changed for `RECHECK_SECONDS` its next read is never (`infinity`), so the closed
rows of the past do not eat the hour's budget; a change - a new head, a mark, a refused Ready - makes it due again.

Each row is read with one GraphQL query (`QUERY`) through the reader's client bound to what the installation reaches
(`github_access.client_for` with `outside`, `Scope.reaches`): only a repository the installation reaches and the
organization does not list; the provider refuses any other one in any case. The answer gives the row's `state` and its
`facts` (`facts_of`): the node ID, the head GitHub names, whether it is a draft, the state of the checks of that head
(`statusCheckRollup`), whether GitHub can merge it, whether the trusted `.github/pr-guard.json` of the default branch
sets `lifecycle.auto_ready` (null when it does not read), a person's draft hold (`draft_hold.ready_hold` of the
newest `EVENTS_MAX` draft events; a timeline with more does not read), the head branch when it is one of the
repository itself (null for a fork's, and for a name out of form, which `own_branch` tells from it) and the paths of
the trusted file's `lifecycle.light_workflows` (at most `LIGHT_MAX`), which the hub's start of the light checks
dispatches (`agent_hub.records.outside_light`), the
repository's default branch, which the merge assessment reads, the pull request's base (`baseRefName`), which the
merge compares with the base of its build, and whether the trusted file exists (`guard_file`, null when it does not
read), which tells a repository with the A38 guard from one without (`agent_hub.records.outside_merge`), and of a merged
pull request its merge commit (`merge_commit`, where GitHub names one in form), which a merge request that waits for
the hub's facts ends `merged` with (`agent_hub.merging.executor._OUTSIDE_MERGED_KNOWN`): the read of a merge tells the
merge executor after its commit (`agent_hub.pulls.told.announce`, KONZEPT E-105). A refusal of GitHub other
than a rate limit, an answer without the pull request, one GitHub gives only in part (`issues`) and one whose reading
fails in any other way write the row's read time with no facts, so such a row never holds the others up.
A repository outside the installation and one the organization lists are not read: the row's state becomes
`OUT_OF_SCOPE` with no facts, which `DUE` takes again only every `QUIET_SECONDS` or once the row
changes (a new head), so such a row is not picked up every `READ_SECONDS`. A rate limit ends the pass as the reader's
own reads do (`GitHubAppError` with `throttled` or `rate_limited`), and the row stays due.

**Further reads.** Two facts of an open pull request need more than that query, over the same client, rate guard and
pass: where its head has no check, whether GitHub can show one at all (`outside_ci.KEY`: at most one GraphQL query and
two REST reads, kept for five minutes per head, branch and base), and where its text names an earlier pull request
no row of the hub answers for, whether that one is open (`holds.AFTER_UNMERGED`, `outside_order`: one query per
repository named). While such a one is open the next read is `PENDING_SECONDS` away.

**At once.** GitHub's delivery that a pull request was closed or reopened begins a pass that reads its own row and those
that wait for it before every other due row, whenever their next read is due (`outside_ended`, `TOLD`, KONZEPT E-105).
Each such read counts in the hour's budget and in `PER_PASS`; one they have no room for stays told.

A Ready the writer carried out without GitHub naming the head it marked (`outside_write`, outcome `UNCONFIRMED`) is
compared once on the first read that started after that outcome: `WRITE` turns it into `COMPARE` with the facts of
that read, and the writer decides it from them, as `prflow.ready` does with the reader's head.

**The head** (ADR-4405). The facts name GitHub's head, and `WRITE` takes it into the row by the rules of
`agent_hub.records.outside.MOVED`: a push of another account, GitHub's own update of a branch or a merge published
another way names no registration, and the row would keep the old head for good. No verdict, start or other request
asks for a read or moves a row's turn (KONZEPT E-93): one that names another head than the row keeps is decided by the
reads this schedule makes anyway (`agent_hub.operations.review_records`), and the head a session's read named leaves
`updated_at` and puts `head_at` aside (`outside.ASIDE`), so that move makes no row due, on this hub or the one before.
The hub's own read of a head puts the time of the newest registration back into `head_at` and names its own time in
`head_moved_at`.
The hub before ADR-4405 writes `facts` and `read_at` alone; both versions' reads that showed a head stand against every
older read (`outside._OBSERVED`), and one that failed or showed none stands against nothing.

Two statements per row besides `DUE`: `WRITE` (the row by its primary key) and the question whether it changed the hold
the page shows (`agent_hub.records.outside_hold`, announced after the commit), in a transaction of its own after the
call, so no call holds a row. After that commit the merge looks whether the read leaves a head that lacks nothing but a
check (`agent_hub.records.outside_merge.unchecked`, in transactions of its own). A change of `read_at` or `read_due_at`
alone keeps no version of the row (its history trigger).
"""

from __future__ import annotations

import json
import logging
import re
from collections import deque
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge import holds
from agent_hub.automerge.rules import draft_hold
from agent_hub.db.pool import transaction
from agent_hub.features import PULL_RECORDS_OUTSIDE_HUB
from agent_hub.merging.policy import OUTSIDE
from agent_hub.pulls import told
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.pulls.graphql import GUARD_FILE
from agent_hub.records import outside, outside_ci, outside_ended, outside_hold, outside_order

LOG = logging.getLogger("agent_hub.records")
READ_SECONDS = 60.0
"""How often the hub reads a busy pull request outside the core repositories (module docstring, "The read budget"), and
the shortest time between two reads of one row."""
QUIET_SECONDS = 1800.0
"""How often the hub reads an open pull request outside the core repositories that is not busy."""
RECENT_SECONDS = 1800.0
"""How long a change of the head, the records or the facts keeps a row busy."""
PENDING_SECONDS = 300.0
"""How often the hub reads a row that is not busy while the checks of its head are pending, so green checks are seen
within five minutes, not half an hour."""
RECHECK_SECONDS = 7 * 86400.0
"""How long the hub reads a closed row or one `OUT_OF_SCOPE` again every `QUIET_SECONDS` after its last change."""
NEW_SECONDS = 300.0
"""How long a new row may stay unread before it counts as one the hub does not read (`readable`)."""
PER_PASS = 5
"""The most pull requests outside the core repositories one pass of the reader reads (`DUE`)."""
HOUR_MAX = 360
"""The most reads of H-97 in any hour of this process (`Budget`): a sixth of a minute's reads of `PER_PASS` per pass
of the reader, whatever the number of rows; a row that does not fit waits for the next hour's room, the oldest read
first."""
EVENTS_MAX = 30
"""The most draft events the read takes; a timeline with more does not read (`facts_unavailable` for Ready)."""
OUT_OF_SCOPE = "out_of_scope"
"""The state of a row the hub does not read here (module docstring): its repository is outside the installation or
listed by the organization. `DUE` takes it again every `QUIET_SECONDS` within `RECHECK_SECONDS`, or at a new head."""
HOLDING = frozenset({"throttled", "rate_limited"})
"""The refusals that end the reader's pass (`agent_hub.pulls.reader.HOLDING`)."""
QUERY = (
    "query($owner: String!, $name: String!, $number: Int!, $guardPath: String!) {"
    " rateLimit { remaining resetAt }"
    " repository(owner: $owner, name: $name) { defaultBranchRef { name }"
    " guard: object(expression: $guardPath) { ... on Blob { text isTruncated } }"
    " pullRequest(number: $number) { id state isDraft headRefOid headRefName baseRefName isCrossRepository mergeable"
    " changedFiles mergeCommit { oid }"
    " body"
    " commits(last: 1) { nodes { commit { oid statusCheckRollup { state } } } }"
    f" timelineItems(last: {EVENTS_MAX}, itemTypes: [READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT]) {{ totalCount"
    " nodes { __typename"
    " ... on ReadyForReviewEvent { createdAt actor { __typename login ... on User { databaseId } } }"
    " ... on ConvertToDraftEvent { createdAt actor { __typename login ... on User { databaseId } } } } } } } }"
)
"""The one read of a pull request outside the core repositories (module docstring); `rateLimit` as every query of the
reader asks it (ADR-1137 section 3). Only a person's (`User`) draft event can hold, so the ID of no other actor is
asked."""
UNCONFIRMED, COMPARE = "unconfirmed", "compare"
"""The outcomes of a Ready GitHub answered without its head (`outside_write`): it waits for a read (`UNCONFIRMED`), then
for the writer's comparison with that read (`COMPARE`)."""
_DUE_COLUMNS: LiteralString = (
    "SELECT id, repo, number, read_at, ready_operation, ready_outcome FROM hub.pull_record_pull"
)
DUE: LiteralString = (
    "SELECT id, repo, number, ready_operation, ready_outcome FROM ("
    "(" + _DUE_COLUMNS + " WHERE org_id = %(org)s AND state IS DISTINCT FROM 'merged'"
    " AND (read_due_at IS NULL OR read_due_at <= %(now)s) ORDER BY read_due_at NULLS FIRST, id LIMIT %(limit)s)"
    " UNION (" + _DUE_COLUMNS + " WHERE org_id = %(org)s AND (updated_at > read_at OR head_at > read_at)"
    " AND read_at < %(busy)s"
    " ORDER BY read_at, id LIMIT %(limit)s)"
    " UNION (SELECT p.id, p.repo, p.number, p.read_at, p.ready_operation, p.ready_outcome FROM hub.merge_request q"
    " JOIN hub.pull_record_pull p ON p.org_id = q.org_id AND p.repo = q.repo AND p.number = q.number"
    f" WHERE q.org_id = %(org)s AND q.state IN ('queued', 'running') AND q.origin = '{OUTSIDE}'"
    " AND p.state = 'merged' AND p.facts ->> 'merge_commit' IS NULL AND p.updated_at > %(recent)s"
    " AND p.read_at < %(busy)s ORDER BY p.read_at, p.id LIMIT %(limit)s)"
    ") d ORDER BY read_at NULLS FIRST, id LIMIT %(limit)s"
)
"""The rows due for a read of one organization (module docstring, "The read budget"), the oldest read first: one range
of `pull_record_pull_due` (not merged, its time come, migration `20261224133446_pull_record_pull_recheck`), one of
`pull_record_pull_changed` (changed since its last read, which is older than `READ_SECONDS`), and the merged ones whose
merge commit no read named yet while a live merge request waits for it, for `RECENT_SECONDS` after their last change:
the live requests of the organization by `merge_request_live`, each row by `pull_record_pull_key`."""
_SETTLED: LiteralString = (
    "state IS NOT DISTINCT FROM COALESCE(%(state)s, state) AND facts IS NOT DISTINCT FROM %(facts)s"
    " AND updated_at < %(settled)s AND head_at < %(settled)s"
)
"""A closed row or one `OUT_OF_SCOPE` this read finds unchanged, and unchanged for `RECHECK_SECONDS` before it."""
_BUSY: LiteralString = (
    "state IS DISTINCT FROM COALESCE(%(state)s, state)"
    " OR facts IS DISTINCT FROM %(facts)s OR updated_at > %(recent)s OR head_at > %(recent)s"
    " OR (ready_head IS NOT NULL AND (ready_outcome IS NULL"
    " OR ready_outcome IN ('claimed', 'unconfirmed', 'compare', 'reverting')))"
    " OR (light_head IS NOT NULL AND (light_outcome IS NULL OR light_outcome = 'claimed'))"
    " OR (merge_head = head_sha AND merge_failure IS NULL AND merge_built_at > %(recent)s)"
)
"""A row a Ready, a start of the light checks or a merge waits for (a build of its head without a hold, younger than
`RECENT_SECONDS`), or whose head, records or facts changed within `RECENT_SECONDS` (module docstring, "The read
budget")."""
WRITE: LiteralString = (
    "UPDATE hub.pull_record_pull p SET state = COALESCE(%(state)s, state), facts = %(facts)s, read_at = %(now)s,"
    f" {outside.SEEN_SET},"
    " read_due_at = CASE WHEN COALESCE(%(state)s, state) IN ('closed', 'out_of_scope') THEN"
    " CASE WHEN " + _SETTLED + " THEN 'infinity'::timestamptz ELSE %(now)s + %(slow)s::interval END"
    " WHEN " + _BUSY + " THEN %(now)s + %(fast)s::interval"
    " WHEN %(facts)s::jsonb ->> 'checks' = 'pending' OR %(facts)s::jsonb ->> 'after_unmerged' = 'true'"
    " THEN %(now)s + %(pending)s::interval"
    " ELSE %(now)s + %(slow)s::interval END,"
    " ready_outcome = CASE WHEN ready_outcome = 'unconfirmed' AND ready_operation = %(asked)s"
    " AND %(facts)s::jsonb IS NOT NULL THEN 'compare' ELSE ready_outcome END,"
    " light_at = CASE WHEN light_outcome = 'done' AND light_at >= %(began)s THEN %(now)s ELSE light_at END,"
    " updated_at = CASE WHEN state IS DISTINCT FROM COALESCE(%(state)s, state) OR facts IS DISTINCT FROM %(facts)s"
    f" OR {outside.MOVED} THEN %(now)s ELSE updated_at END WHERE id = %(id)s"
)
"""The read of one row by its primary key: its state (kept when the read names none), its facts, the read's time and
the time of the next read (module docstring, "The read budget", the old values of the row: a closed row or one
`OUT_OF_SCOPE` is never busy, `_SETTLED` never again, else `_BUSY` or pending checks sooner); `updated_at` moves only
with a change. The head the facts name becomes the row's (`outside.SEEN_SET`), so a head that moved without a
registration of the platform stays behind no longer than the next read. A Ready `UNCONFIRMED` before the read started
(`asked`, its operation as `DUE` named it) becomes `COMPARE` when the read named facts. A start of the light checks sent
after this read began counts as sent at its end: the read cannot tell the checks it brings
(`outside_merge._STARTED`)."""


TOLD: LiteralString = (
    "SELECT id, repo, number, ready_operation, ready_outcome FROM hub.pull_record_pull WHERE id = ANY(%(ids)s::uuid[])"
    " AND org_id = %(org)s AND state IS DISTINCT FROM 'merged' ORDER BY id"
)
"""The rows a delivery told (`outside_ended.TOLD`) as `DUE` names its own, by the primary key."""


class Budget:
    """The reads of H-97 of the last hour in this process (`HOUR_MAX`, or `limit`), from memory: one reader reads with
    the one installation, so one budget bounds it."""

    def __init__(self, limit: int = HOUR_MAX) -> None:
        self.limit = limit
        self.spent: deque[datetime] = deque()

    def room(self, now: datetime) -> int:
        """How many reads the hour before `now` still allows."""
        while self.spent and self.spent[0] <= now - timedelta(hours=1):
            self.spent.popleft()
        return max(0, self.limit - len(self.spent))

    def spend(self, now: datetime) -> None:
        self.spent.append(now)


BUDGET = Budget()
"""The budget of this process (`read_due`; tests make their own)."""
_STATES = {"OPEN": "open", "CLOSED": "closed", "MERGED": "merged"}
_MERGEABLE = {"MERGEABLE": "clean", "CONFLICTING": "conflict"}
_CHECKS = {
    "SUCCESS": "success",
    "PENDING": "pending",
    "EXPECTED": "pending",
    "FAILURE": "failure",
    "ERROR": "failure",
}
_EVENTS = {"ReadyForReviewEvent": "ready_for_review", "ConvertToDraftEvent": "convert_to_draft"}
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_NODE_ID = re.compile(r"[A-Za-z0-9_=+/-]{1,128}")
"""The form of a node ID (`prflow.live._NODE_ID`)."""
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")
"""The form of a head branch the hub keeps (`outside_light`)."""
OWN_BRANCH = "own_branch"
"""The fact that the head is a branch of the repository itself although `head_ref` names none (`_own_branch`)."""
LIGHT_MAX = 10
"""The most paths of `lifecycle.light_workflows` the read keeps; a list with more keeps none."""
LIGHT_PATH_MAX = 200
"""The longest path of `lifecycle.light_workflows` the read keeps."""


def acting(switches: Any) -> bool:
    """The hub acts outside the core repositories: `pull_records_outside_hub` with `pull_records` and
    `pull_records_all_repositories` (`outside.on`)."""
    return outside.on(switches) and bool(switches.enabled(PULL_RECORDS_OUTSIDE_HUB))


def acting_in(context: Any) -> bool:
    """`acting` of the hub configuration a job's `context` carries; off for a context without one (a test's, as
    `agent_hub.pulls.reader.classes_on` reads it)."""
    switches = getattr(getattr(context, "config", None), "features", None)
    return switches is not None and acting(switches)


def _get(value: object, key: str) -> Any:
    return value.get(key) if isinstance(value, Mapping) else None


def _checks(pull: Mapping[str, Any], head: str) -> str:
    """The state of the checks of exactly `head` (`statusCheckRollup` of the newest commit): `none` when GitHub names
    no rollup there - no check run and no status at the head, which is never green (`outside_ready`, `no_checks`;
    whether GitHub can show one at all is a fact of its own, `outside_ci`) - and `unknown` when the newest
    commit is not the head, the answer leaves the rollup out or the state is out of form."""
    nodes = _get(pull.get("commits"), "nodes")
    commit = _get(nodes[-1], "commit") if isinstance(nodes, list) and nodes else None
    if not isinstance(commit, Mapping) or commit.get("oid") != head:
        return "unknown"
    if "statusCheckRollup" not in commit:  # left out, unlike a null GitHub names
        return "unknown"
    rollup = commit["statusCheckRollup"]
    if rollup is None:
        return "none"
    return _CHECKS.get(str(_get(rollup, "state")), "unknown")


def _lifecycle(repository: object) -> Mapping[str, Any] | None:
    """The `lifecycle` of the trusted `.github/pr-guard.json` of the default branch: empty without the file or without
    the key, None when the file does not read (left out of the answer, cut, not JSON, not an object, or with a
    `lifecycle` that is none)."""
    if not isinstance(repository, Mapping) or "guard" not in repository:
        return None
    guard = repository["guard"]
    if guard is None:
        return {}
    text = _get(guard, "text")
    if not isinstance(text, str) or _get(guard, "isTruncated") is not False:
        return None
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(found, Mapping):
        return None
    lifecycle = found.get("lifecycle", {})
    return lifecycle if isinstance(lifecycle, Mapping) else None


def _head_ref(pull: Mapping[str, Any]) -> str | None:
    """The head branch when it is a branch of the repository itself, the one a workflow can be dispatched on; None for a
    fork's branch or a name out of form."""
    name = pull.get("headRefName")
    if pull.get("isCrossRepository") is not False or not isinstance(name, str) or _BRANCH.fullmatch(name) is None:
        return None
    return name


def _own_branch(pull: Mapping[str, Any]) -> dict[str, bool]:
    """`OWN_BRANCH` of a pull request whose head is a branch of the repository itself under a name `_head_ref` does not
    keep (`#`, `@`, `+`), so it is told from a fork's; nothing of any other one, whose facts stay as they were."""
    own = pull.get("isCrossRepository") is False and isinstance(pull.get("headRefName"), str)
    return {OWN_BRANCH: True} if own and _head_ref(pull) is None else {}


def _events(items: object) -> list[dict[str, Any]] | None:
    """The draft events newest first as the issue timeline names them (`draft_hold.ready_hold`); None when the timeline
    holds more than `EVENTS_MAX` or does not read."""
    total, nodes = _get(items, "totalCount"), _get(items, "nodes")
    if not isinstance(total, int) or not isinstance(nodes, list) or total > EVENTS_MAX:
        return None
    return [_event(node) for node in reversed(nodes)]


def _event(node: object) -> dict[str, Any]:
    """One draft event as the issue timeline names it; an actor GitHub names none of is null (a hold that cannot be
    read, `draft_hold._walk`)."""
    actor = _get(node, "actor")
    named = None
    if isinstance(actor, Mapping):
        named = {"type": actor.get("__typename"), "id": actor.get("databaseId"), "login": actor.get("login")}
    kind = _EVENTS.get(str(_get(node, "__typename")), "")
    return {"event": kind, "actor": named, "created_at": _get(node, "createdAt")}


def facts_of(data: Mapping[str, Any], repo: str, number: int) -> tuple[str | None, dict[str, Any] | None]:
    """The state and facts of the answer's pull request `number` of `repo` (module docstring); (None, None) without the
    pull request, and no facts when the answer names no node ID, head or draft state in form."""
    repository = _get(data, "repository")
    pull = _get(repository, "pullRequest")
    if not isinstance(pull, Mapping):
        return None, None
    state = _STATES.get(str(pull.get("state")))
    node, head, draft = pull.get("id"), pull.get("headRefOid"), pull.get("isDraft")
    formed = isinstance(node, str) and _NODE_ID.fullmatch(node) is not None and isinstance(draft, bool)
    if not formed or not isinstance(head, str) or _SHA.fullmatch(head) is None:
        return state, None
    lifecycle = _lifecycle(repository)
    return state, {
        "node_id": node,
        "head_sha": head,
        "draft": draft,
        "checks": _checks(pull, head),
        "mergeable": _MERGEABLE.get(str(pull.get("mergeable")), "unknown"),
        "auto_ready": None if lifecycle is None else lifecycle.get("auto_ready") is True,
        "ready_hold": draft_hold.ready_hold(_events(pull.get("timelineItems"))),
        "head_ref": _head_ref(pull),
        **_own_branch(pull),
        "light_workflows": _light(lifecycle),
        **_light_unread(lifecycle),
        "default_branch": _branch(_get(_get(repository, "defaultBranchRef"), "name")),
        "base_ref": _branch(pull.get("baseRefName")),
        "guard_file": None if lifecycle is None else _get(repository, "guard") is not None,
        **_merge_commit(pull, state),
        **_holds(pull, repo, number),
    }


def _merge_commit(pull: Mapping[str, Any], state: str | None) -> dict[str, str]:
    """`merge_commit` of a merged pull request whose merge commit GitHub names in form; nothing of any other one."""
    sha = _get(pull.get("mergeCommit"), "oid")
    formed = state == "merged" and isinstance(sha, str) and _SHA.fullmatch(sha) is not None
    return {"merge_commit": sha} if formed else {}


def _holds(pull: Mapping[str, Any], repo: str, number: int) -> dict[str, Any]:
    """What GitHub says of the holds of the pull request (`agent_hub.automerge.holds`): `after_pulls`, the numbers of
    the earlier pull requests its text names, only while there is one, so the facts of every other pull request stay as
    they were; and `no_change_yet`, only where the head changes no file and GitHub has computed the merge state. Whether
    it waits for a person the hub keeps itself (`agent_hub.personwaits`)."""
    after = holds.after_pulls(pull.get("body"), repo, number)
    empty = pull.get("changedFiles") == 0 and str(pull.get("mergeable")) in _MERGEABLE
    return {**({holds.AFTER_PULLS: after} if after else {}), **({holds.NO_CHANGE_YET: True} if empty else {})}


def _branch(name: object) -> str | None:
    """A branch GitHub names in form: the repository's default branch (`defaultBranchRef`), which the merge assessment's
    profile reads, or the pull request's base (`baseRefName`), which the merge compares with its build
    (`agent_hub.records.outside_merge`); None when GitHub names none in form."""
    return name if isinstance(name, str) and _BRANCH.fullmatch(name) is not None else None


def _light(lifecycle: Mapping[str, Any] | None) -> list[str]:
    """The paths of `lifecycle.light_workflows` as the trusted file names them, at most `LIGHT_MAX`; none when it names
    none, does not read or names more. One with a character no column keeps (NUL) is left out as one too long is."""
    found = None if lifecycle is None else lifecycle.get("light_workflows")
    if not isinstance(found, list) or len(found) > LIGHT_MAX:
        return []
    return [path for path in found if isinstance(path, str) and len(path) <= LIGHT_PATH_MAX and path.isprintable()]


def _light_unread(lifecycle: Mapping[str, Any] | None) -> dict[str, bool]:
    """`outside_ci.LIGHT_UNREAD` where the trusted file names light workflows `_light` does not keep, so that list is
    not all of them; nothing otherwise, so the facts of every other pull request stay as they were."""
    if lifecycle is None or "light_workflows" not in lifecycle or lifecycle["light_workflows"] == _light(lifecycle):
        return {}
    return {outside_ci.LIGHT_UNREAD: True}


async def _beside(
    context: Any, client: Any, pull: tuple[UUID, str, int], data: Mapping[str, Any], facts: dict[str, Any]
) -> dict[str, Any]:
    """The facts an open pull request `pull` (organization, repository, number) needs further reads for
    (module docstring, "Further reads"): whether GitHub can show a check for a head that has none, and
    whether an earlier pull request its text names is open where no row of the hub says it."""
    org, repo, number = pull
    found: dict[str, Any] = {}
    if facts["checks"] == "none":
        found[outside_ci.KEY] = await outside_ci.verdict(client, repo, facts, context.clock())
    body = _get(_get(_get(data, "repository"), "pullRequest"), "body")
    waits = await outside_order.unmerged(context.pool, client, org, (repo, number), body)
    if waits:
        found |= {holds.AFTER_UNMERGED: True, holds.AFTER_ASKED: waits}
    return found


async def _read(
    context: Any, client: Any, scope: Any, repo: str, number: int
) -> tuple[str | None, dict[str, Any] | None]:
    """The state and facts of one row (module docstring): (`OUT_OF_SCOPE`, None) for a repository the hub does not read
    here, (None, None) for a refusal other than a rate limit, which ends the pass (`HOLDING`), and for an answer GitHub
    gives only in part: a field it could not read is null there as well, and no such null may say that nothing is."""
    if not scope.reaches(repo) or scope.lists(scope.org_id, repo):
        return OUT_OF_SCOPE, None
    owner, _, name = repo.partition("/")
    variables = {"owner": owner, "name": name, "number": number, "guardPath": f"HEAD:{GUARD_FILE}"}
    try:
        answer = await client.graphql(QUERY, variables)
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        LOG.warning("records.outside_read repo=%s number=%d failed: %s", repo, number, error.code)
        return None, None
    if answer.issues:
        kinds = ",".join(sorted({str(issue.type) for issue in answer.issues}))
        LOG.warning("records.outside_read repo=%s number=%d read in part: %s", repo, number, kinds)
        return None, None
    state, facts = facts_of(answer.data, repo, number)
    if state == "open" and facts is not None:
        org = UUID(str(scope.org_id))
        facts |= await _beside(context, client, (org, repo, number), answer.data, facts)
    return state, facts


def _due(context: Any, scope: Any, now: datetime, limit: int, told_rows: list[UUID]) -> tuple[list[Any], set[UUID]]:
    """The rows to read, at most `limit`: those of `told_rows` (`TOLD`) first, then those `DUE` names; and every told
    row there is to read."""
    busy = now - timedelta(seconds=READ_SECONDS)
    recent = now - timedelta(seconds=RECENT_SECONDS)
    params = {"org": UUID(str(scope.org_id)), "now": now, "busy": busy, "recent": recent, "limit": limit}
    with transaction(context.pool) as connection:
        first = connection.execute(TOLD, {"ids": told_rows, "org": params["org"]}).fetchall() if told_rows else []
        found = connection.execute(DUE, params).fetchall() if len(first) < limit else []
    ids = {row[0] for row in first}
    return [*first, *(row for row in found if row[0] not in ids)][:limit], ids


def readable(pull: outside.Held, now: datetime) -> bool:
    """Whether the hub's reader reads the row: not one `OUT_OF_SCOPE` or merged, and not one it never read although it
    had `NEW_SECONDS` for it (a hub without a client, or an organization the installation does not belong to)."""
    if pull.state in (OUT_OF_SCOPE, "merged"):
        return False
    return pull.read_at is not None or pull.created_at > now - timedelta(seconds=NEW_SECONDS)


def write_params(
    row: Any, state: str | None, facts: dict[str, Any] | None, now: datetime, *, began: datetime | None = None
) -> dict[str, Any]:
    """The parameters of `WRITE` for one row `DUE` named and its read, which `began` before GitHub was asked (`now`
    without it)."""
    return {
        "id": row[0],
        "state": state,
        "facts": None if facts is None else Jsonb(facts),
        "seen": None if facts is None else facts["head_sha"],
        "began": now if began is None else began,
        "now": now,
        "recent": now - timedelta(seconds=RECENT_SECONDS),
        "fast": timedelta(seconds=READ_SECONDS),
        "pending": timedelta(seconds=PENDING_SECONDS),
        "slow": timedelta(seconds=QUIET_SECONDS),
        "settled": now - timedelta(seconds=RECHECK_SECONDS),
        "asked": row[3] if row[4] == UNCONFIRMED else None,
    }


async def read_due(
    context: Any,
    client: Any,
    scope: Any,
    budget: Budget = BUDGET,
    *,
    after: Callable[[Any, Any], None] | None = None,
) -> int:
    """One pass of the read (module docstring) with the reader's `client` bound to what the installation reaches and
    the installation's `scope`; the number of rows read, each counted against `budget` (`HOUR_MAX`). Nothing while the
    switches are off, without a client, before GitHub named the installation's repositories (`Scope.known`) or while
    the hour's budget is spent. A read that shows a merge is announced after its commit: a merge request may wait for
    it. `after` gets the context and the ID of each row once its read is committed
    (`agent_hub.records.outside_merge.unchecked`, which imports this module). A row a delivery told (`outside_ended`)
    stays told until its read is committed, also when the pass ends before."""
    if client is None or scope is None or not acting_in(context) or not scope.known:
        return 0
    now = context.clock()
    limit = min(PER_PASS, budget.room(now))
    if limit == 0:
        return 0
    ended = outside_ended.TOLD.take()
    left = set(ended)
    try:
        rows, left = _due(context, scope, now, limit, ended)
        for row in rows:
            budget.spend(now)
            began = context.clock()
            try:
                state, facts = await _read(context, client, scope, str(row[1]), int(row[2]))
            except (GitHubAppError, psycopg.Error):  # a rate limit or the database: the pass ends, the row stays due
                raise
            except Exception:  # one row's failure ends no pass and keeps no row first in line
                LOG.exception("records.outside_read repo=%s number=%d failed", row[1], row[2])
                state, facts = None, None
            with outside_hold.announced(context.pool) as connection:
                connection.execute(WRITE, write_params(row, state, facts, context.clock(), began=began))
            if state == "merged":
                told.announce(())
            if state in ("merged", "closed") or row[0] in left:
                outside_hold.wake()  # it may be the one another waits for, or wait no more
            left.discard(row[0])
            if after is not None:
                after(context, row[0])
    finally:
        outside_ended.TOLD.add(left)
    return len(rows)
