"""The hub's own read of the pull requests outside the core repositories (docs/platform/pull-request-records.md, "The
hub acts outside the core repositories"; migration `20261224101011_pull_record_pull_hub`), behind the switch
`pull_records_outside_hub`, which acts only while `pull_records` and `pull_records_all_repositories` are on too
(`acting`).

The reader `pulls.read` calls `read_due` at the end of each of its passes, on its event loop and with its client sharing
the reader's one rate guard of the installation (`agent_hub.pulls.reader.Reader._outside`), as it
builds the facts of auto-merge (`agent_hub.pulls.reader`); no device and no request reads GitHub for it (KONZEPT E-88,
E-93). A pass reads at most `PER_PASS` rows of `hub.pull_record_pull` of the organization whose installation the hub
reads with (`github_access.Scope.org_id`) that are open or not read yet (or got a new head after the last read) and
whose last read is older than `READ_SECONDS`, the oldest read first (`DUE`, partial index `pull_record_pull_due`).

Each row is read with one GraphQL query (`QUERY`) through the reader's client bound to what the installation reaches
(`github_access.client_for` with `outside`, `Scope.reaches`): only a repository the installation reaches and the
organization does not list; the provider refuses any other one in any case. The answer gives the row's `state` and its
`facts` (`facts_of`): the node ID, the head GitHub names, whether it is a draft, the state of the checks of that head
(`statusCheckRollup`), whether GitHub can merge it, whether the trusted `.github/pr-guard.json` of the default branch
sets `lifecycle.auto_ready` (null when it does not read), a person's draft hold (`draft_hold.ready_hold` of the
newest `EVENTS_MAX` draft events; a timeline with more does not read), the head branch when it is one of the
repository itself (null for a fork's) and the paths of the trusted file's `lifecycle.light_workflows` (at most
`LIGHT_MAX`), which the hub's start of the light checks dispatches (`agent_hub.records.outside_light`). A repository
outside the installation or one the organization lists writes the row's read time with the facts `UNREACHED`, which end
its due state until a new head is registered; a refusal of GitHub other than a rate limit and an answer without the
pull request write the read time with no facts, so such a row never holds the others up. A rate
limit ends the pass as the reader's own reads do (`GitHubAppError` with `throttled` or `rate_limited`), and the row
stays due.

One statement per row besides `DUE`: `WRITE` (the row by its primary key), each in a transaction of its own after the
call, so no call holds a row. A change of `read_at` alone keeps no version of the row (its history trigger).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import timedelta
from typing import Any, LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.automerge.rules import draft_hold
from agent_hub.db.pool import transaction
from agent_hub.features import PULL_RECORDS_OUTSIDE_HUB
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.pulls.graphql import GUARD_FILE
from agent_hub.records import outside

LOG = logging.getLogger("agent_hub.records")
READ_SECONDS = 60.0
"""How often the hub reads one open pull request outside the core repositories (the reader's reconciliation period)."""
PER_PASS = 5
"""The most pull requests outside the core repositories one pass of the reader reads (`DUE`)."""
EVENTS_MAX = 30
"""The most draft events the read takes; a timeline with more does not read (`facts_unavailable` for Ready)."""
HOLDING = frozenset({"throttled", "rate_limited"})
"""The refusals that end the reader's pass (`agent_hub.pulls.reader.HOLDING`)."""
QUERY = (
    "query($owner: String!, $name: String!, $number: Int!, $guardPath: String!) {"
    " rateLimit { remaining resetAt }"
    " repository(owner: $owner, name: $name) {"
    " guard: object(expression: $guardPath) { ... on Blob { text isTruncated } }"
    " pullRequest(number: $number) { id state isDraft headRefOid headRefName isCrossRepository mergeable"
    " commits(last: 1) { nodes { commit { oid statusCheckRollup { state } } } }"
    f" timelineItems(last: {EVENTS_MAX}, itemTypes: [READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT]) {{ totalCount"
    " nodes { __typename"
    " ... on ReadyForReviewEvent { createdAt actor { __typename login ... on User { databaseId } } }"
    " ... on ConvertToDraftEvent { createdAt actor { __typename login ... on User { databaseId } } } } } } } }"
)
"""The one read of a pull request outside the core repositories (module docstring); `rateLimit` as every query of the
reader asks it (ADR-1137 section 3). Only a person's (`User`) draft event can hold, so the ID of no other actor is
asked."""
UNREACHED: dict[str, Any] = {"unreached": True}
"""The facts of a row whose repository the installation does not reach or the organization lists: its due state ends
(`DUE`) until a new head is registered, so such a row is not read again every `READ_SECONDS`."""
DUE: LiteralString = (
    "SELECT id, repo, number FROM hub.pull_record_pull WHERE org_id = %s"
    " AND (head_at > read_at OR ((state IS NULL OR state = 'open') AND (facts IS NULL OR NOT facts ? 'unreached')))"
    " AND (read_at IS NULL OR read_at < %s) ORDER BY read_at NULLS FIRST, id LIMIT %s"
)
"""The rows due for a read of one organization, the oldest read first (one range of `pull_record_pull_due`): open or
not read yet and not `UNREACHED`, or with a head newer than the last read."""
WRITE: LiteralString = (
    "UPDATE hub.pull_record_pull SET state = COALESCE(%(state)s, state), facts = %(facts)s, read_at = %(now)s,"
    " updated_at = CASE WHEN state IS DISTINCT FROM COALESCE(%(state)s, state) OR facts IS DISTINCT FROM %(facts)s"
    " THEN %(now)s ELSE updated_at END WHERE id = %(id)s"
)
"""The read of one row by its primary key: its state (kept when the read names none), its facts and the read's time;
`updated_at` moves only with a change."""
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
    no rollup there - no check run and no status at the head, which is never green (`outside_ready`, `no_checks`) -
    and `unknown` when the newest commit is not the head or the state is out of form."""
    nodes = _get(pull.get("commits"), "nodes")
    commit = _get(nodes[-1], "commit") if isinstance(nodes, list) and nodes else None
    if _get(commit, "oid") != head:
        return "unknown"
    rollup = _get(commit, "statusCheckRollup")
    if rollup is None:
        return "none"
    return _CHECKS.get(str(_get(rollup, "state")), "unknown")


def _lifecycle(guard: object) -> Mapping[str, Any] | None:
    """The `lifecycle` of the trusted `.github/pr-guard.json` of the default branch: empty without the file or without
    the key, None when the file does not read (cut, not JSON, not an object)."""
    if guard is None:
        return {}
    text = _get(guard, "text")
    if not isinstance(text, str) or _get(guard, "isTruncated") is not False:
        return None
    try:
        found = json.loads(text)
    except ValueError:
        return None
    if not isinstance(found, Mapping):
        return None
    lifecycle = found.get("lifecycle")
    return lifecycle if isinstance(lifecycle, Mapping) else {}


def _head_ref(pull: Mapping[str, Any]) -> str | None:
    """The head branch when it is a branch of the repository itself, the one a workflow can be dispatched on; None for a
    fork's branch or a name out of form."""
    name = pull.get("headRefName")
    if pull.get("isCrossRepository") is not False or not isinstance(name, str) or _BRANCH.fullmatch(name) is None:
        return None
    return name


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


def facts_of(data: Mapping[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    """The state and facts of the answer's pull request (module docstring); (None, None) without the pull request, and
    no facts when the answer names no node ID, head or draft state in form."""
    repository = _get(data, "repository")
    pull = _get(repository, "pullRequest")
    if not isinstance(pull, Mapping):
        return None, None
    state = _STATES.get(str(pull.get("state")))
    node, head, draft = pull.get("id"), pull.get("headRefOid"), pull.get("isDraft")
    formed = isinstance(node, str) and _NODE_ID.fullmatch(node) is not None and isinstance(draft, bool)
    if not formed or not isinstance(head, str) or _SHA.fullmatch(head) is None:
        return state, None
    lifecycle = _lifecycle(_get(repository, "guard"))
    return state, {
        "node_id": node,
        "head_sha": head,
        "draft": draft,
        "checks": _checks(pull, head),
        "mergeable": _MERGEABLE.get(str(pull.get("mergeable")), "unknown"),
        "auto_ready": None if lifecycle is None else lifecycle.get("auto_ready") is True,
        "ready_hold": draft_hold.ready_hold(_events(pull.get("timelineItems"))),
        "head_ref": _head_ref(pull),
        "light_workflows": _light(lifecycle),
    }


def _light(lifecycle: Mapping[str, Any] | None) -> list[str]:
    """The paths of `lifecycle.light_workflows` as the trusted file names them, at most `LIGHT_MAX`; none when it names
    none, does not read or names more."""
    found = None if lifecycle is None else lifecycle.get("light_workflows")
    if not isinstance(found, list) or len(found) > LIGHT_MAX:
        return []
    return [path for path in found if isinstance(path, str) and len(path) <= LIGHT_PATH_MAX]


async def _read(client: Any, scope: Any, repo: str, number: int) -> tuple[str | None, dict[str, Any] | None]:
    """The state and facts of one row (module docstring); (None, `UNREACHED`) for a repository the hub does not read
    here, (None, None) for a refusal other than a rate limit, which ends the pass (`HOLDING`)."""
    if not scope.reaches(repo) or scope.lists(scope.org_id, repo):
        return None, UNREACHED
    owner, _, name = repo.partition("/")
    variables = {"owner": owner, "name": name, "number": number, "guardPath": f"HEAD:{GUARD_FILE}"}
    try:
        answer = await client.graphql(QUERY, variables)
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        LOG.warning("records.outside_read repo=%s number=%d failed: %s", repo, number, error.code)
        return None, None
    return facts_of(answer.data)


async def read_due(context: Any, client: Any, scope: Any) -> int:
    """One pass of the read (module docstring) with the reader's `client` bound to what the installation reaches and
    the installation's `scope`; the number of rows read. Nothing while the switches are off, without a client or before
    GitHub named the installation's repositories (`Scope.known`)."""
    if client is None or scope is None or not acting_in(context) or not scope.known:
        return 0
    now = context.clock()
    with transaction(context.pool) as connection:
        due = (UUID(str(scope.org_id)), now - timedelta(seconds=READ_SECONDS), PER_PASS)
        rows = connection.execute(DUE, due).fetchall()
    for row in rows:
        state, facts = await _read(client, scope, str(row[1]), int(row[2]))
        params = {
            "id": row[0],
            "state": state,
            "facts": None if facts is None else Jsonb(facts),
            "now": context.clock(),
        }
        with transaction(context.pool) as connection:
            connection.execute(WRITE, params)
    return len(rows)
