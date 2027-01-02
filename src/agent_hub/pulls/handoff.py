"""The hand-off of a verified webhook delivery to the pull reader (ADR-1137 section 3, "Webhooks").

The relay of the stored deliveries (`agent_hub.webhooks.relay`, ADR-1937 section 4.5) calls `hand_off_safely` after
the request that stored the delivery has committed, outside that request, in the transaction that writes the
delivery's row of the feed (`hub.github_delivery`, whose `seq` it passes) and moves the relay's position - only for a
delivery new in the feed (never a replay), with the payload it parsed from the stored body
(`hub.github_delivery_raw`). A delivery of a repository that is no listed core repository (`hub.core_repo` with
`unlisted_at` NULL, matched by its `full_name`) writes nothing of the core repositories' tables here but, of one that
was listed before, the place of a pushed branch (`PLACE`) and the number of its move (`UNLISTED`). A `pull_request`
delivery of any repository the installation reaches also writes the state it carries on the named links of that pull
request (`agent_hub.pulls.linked.from_delivery`, ADR-1316 D-2: open, merged or closed with GitHub's `updated_at`, never
older than the stored one), after the listed repository's pull request, so the repository's claim lock comes before
the naming rows (the lock order of `agent_hub.pulls.linked`, "Locks"). A `check_run` or `status` delivery of a
repository no organization lists names the rows outside the core repositories whose head got its first check, which a
job brings up to date after the commit (`agent_hub.records.outside_checks`).

**Written at once, without a call to GitHub** (every change of a pull request's state, head, draft, CI or class is a
row of `hub.core_pull_change` with cause `delivery` and the delivery's `seq`). Only a `pull_request` payload marks the
row as read (`read_at` the hub's time, `written_by` `delivery`, the delivery's `seq` in `delivery_seq`): a check or a
push of the base reads no field of the pull request, so its write keeps the marks of the last read, and freshness
bounds that read them (`agent_hub.pulls.device_pull`, `agent_hub.supervision.facts`) never take it for a read:

- `pull_request`: number, title (cut to 300 characters), author, draft, labels, state (`merged` when GitHub says it was
  merged), base and head branch, head SHA, who merged it and GitHub's four times - when the payload's `updated_at` is
  not older than the stored one. GitHub's two immutable IDs of the pull request (`IDENTITY`, which prove the release of
  an admin, ADR-1153) are written with a new row and completed on a row they prove the same; a payload that does not
  prove it takes them from the row, and only the queued read gives a kept row other ones (`_same_pull`). A new head or
  base, or a reopen, makes the merge state not current, and the CI of the new head is computed from
  `hub.core_check`; a new pull request is inserted with the fields the payload lacks at their defaults
  (the reader fills them). A payload without one of these fields writes none of them; it takes the IDs from a kept row
  all the same unless it proves the same pull request (`take_ids`). A new pull request or a changed title also writes
  the title's task link (`agent_hub.pulls.tasks.link_title`, ADR-1137 section 6), under the repository's claim lock
  taken before the row's (`tasks.lock_claims`). A payload that takes the pull request out of draft and changes nothing
  else is noted with the row's `changed_at` before and after it (`Read.readied`, ADR-3487).
- `check_run`, `check_suite`, `status`: one row of `hub.core_check` per run, suite or status context of a head that is
  the head of a pull request or a listed branch, or that the payload names a pull request for; the newer `updated_at`
  wins (a run's completion, else its start). A run or suite the hub already holds is matched by GitHub's ID, so a
  workflow name the reader wrote stays; a new run (a re-run has a new ID) takes the workflow of its check suite's row
  (`check_run.check_suite.id`) where the hub holds it, so it replaces the earlier run of its name in that workflow, else
  it is stored with workflow `''`. Of two runs of one name in one workflow the one with the higher ID keeps the row,
  whatever their times: an earlier run that ends late takes it from no newer one that runs. The rollup counts only the
  newest run of a name (`derive.counted_results`), so an earlier run whose row a re-run could not take counts no more.
  A run that does not prove who posted it (`agent_hub.dfx_app.display.apart`) gets a row of its own and counts beside
  the others of its name (`derive.apart`), so it neither takes nor hides another App's result. A later delivery of the
  run may prove it, or take the proof back: then the run moves to the row it now belongs to, the run it had replaced in
  the old one comes back (`uncover`), and the pull requests of the head get a new `changed_at`. Then the CI rollup
  (`agent_hub.pulls.derive`) of every pull request and listed branch with that head is computed again. A suite is named
  by its app and a new one is stored with workflow `''`, so the suites of one app on one head (one per GitHub Actions
  workflow) share one row, the newest suite wins; suites do not count in the rollup, and the reader writes the workflow
  names on its reads (a gap of ADR-1137, kept on purpose). A check run of the hub's own App that only shows a run on the
  page of the pull request (`agent_hub.dfx_app.display`, ADR-3794) is no check of the head: it writes nothing and queues
  no read, but it ends the rows it got while its App contradicted itself (`retire_check`); neither does the App's own
  check suite, which ends with every such run; the App's verdicts
  (`agent/approval`, `agent/<name>`) each come as a check run of their own.
- `push` to a listed branch: the branch's head SHA and its CI, only while the stored head is NULL or the payload's
  `before` (a late delivery of an older push never sets the head back; the queued read of the branch corrects any other
  case); every open pull request into it whose merge state was current is marked not current (`mergeable_current`
  false; GitHub computes it again after a move of the base), which moves its `changed_at`. Where the platform runs the
  light checks of the repository (`light.platform_runs`), `changed_at` moves for each of them, beyond every time the
  row knows (`OUTDATED`): the push may change the definition of the checks at the base's tip, under which the kept
  facts judged the aggregate, so facts from before it decide nothing and are built again (ADR-3826, #4579). A push to a
  branch that is not listed does the same to the open pull requests into it, and writes no branch (#4601). A push to any
  branch counts as its newest move (`agent_hub.pulls.moves`), which tells a read under way that the base moved, also
  of a pull request the hub does not know yet or holds as closed. A listed branch also keeps its chain of pushes
  (`LINEAR`): the head the newest delivered push left and since when each push was not forced and started where the one
  before it ended, which proves that the branch was not rewritten since.
- `push` to any branch of a core repository, its deletion included, also while the repository is not listed: whether
  the branch is there (`hub.core_branch_place`, `PLACE`), the order GitHub's time of the push (`repository.pushed_at`)
  where both name one, else the deliveries'; the account that writes the branch is chosen by it
  (`agent_hub.pulls.device_writer`). It is written with the signs below, so an error of the rest does not lose it.
- `pull_request_review` (every action), and `issue_comment` `edited` or `deleted` while the review comments decide (the
  switch `records_decide` off): the open pull request's `changed_at` alone (`OUTDATED`), so the kept facts from before
  the delivery decide nothing any more and no Ready keeps them (ADR-3487); what it says is read by the queued read.

The derived fields (`class`, `counted`, `merge_ready`, `release`, `on_head` of the reviews) are computed again with
every write (`agent_hub.pulls.derive`); no author is waived Review 2 for `merge_ready` (ADR-1153, `derive.reviewed`),
so the hand-off needs no waiver list. Every real class change is written as a change row. A check and a push take the
lock of the repository's heads before their first row, a check the one of its commit before that
(`agent_hub.pulls.locks`, the lock order of all their writers).

**Queued reads** (`Read`, put into `agent_hub.pulls.queue.QUEUE` by `enqueue` after the commit, reasons of
`queue.REASONS`):

- `pull_request` (every action): the pull request, `pull_request`;
- `pull_request_review`, `pull_request_review_comment`: the pull request, `review`;
- `issue_comment` of a pull request: the pull request, `comment`;
- `check_suite` `completed`, but the one of the hub's own App: every open pull request with that head, `check`;
- any other `check_run`, `check_suite` or `status`: an open pull request with that head only when its CI state changed,
  `check`, at most once per `CHECK_EVERY` seconds per pull request (`CheckThrottle`: a later one is delayed, never
  dropped);
- `push` to a listed branch: the branch, `push` (the push also keeps the head before the new one, and like a result of a
  check there and a pull request merged into it, it wakes the judge of the red branches, ADR-4679);
- `push` to any branch: every open pull request into it, `base_moved`, and every one with that head branch, `push`;
- `issues`: the repository, `issues`.

`workflow_run` and `ping` hand nothing over. Before all of it, in a savepoint of its own that an error of the rest does
not roll back, every delivery that names a listed core repository keeps its signs of the default branch's ancestry
(`signs`, `heads.doubted`), and a push the place of its branch. Any error of the hand-off - of the database or of the
code - rolls back the hand-off only (a savepoint), is logged and counted (`hub.github_delivery_count` outcome
`handoff_failed` by event, the textfile's `agent_hub_github_handoff_failures_total`, rule
`agent-hub-github-handoff-failed`): the delivery is stored all the same, and the reconciliation corrects the state
within 60 seconds. A text field that PostgreSQL cannot store (a lone surrogate or NUL) and a time without a UTC value
count as missing.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge import asked
from agent_hub.coordinator import light
from agent_hub.dfx_app import display
from agent_hub.github_access import IN_EFFECT
from agent_hub.pulls import derive, linked, locks, moves, tasks, told
from agent_hub.pulls.graphql import node_id_in
from agent_hub.pulls.queue import QUEUE, DirtyQueue, Key
from agent_hub.pulls.redbranch import heads as red_heads
from agent_hub.pulls.redbranch import told as red_told
from agent_hub.pulls.sync import TICK, branch_ci, head_ci, head_rows, lock_head, new_id, pull_ci, rollup
from agent_hub.records import contained, outside_checks, outside_hold
from agent_hub.sessions.effects import Effects
from agent_hub.webhooks import store
from agent_hub.webhooks.deliveries import repo_of

LOG = logging.getLogger("agent_hub.pulls")
CHECK_EVERY = 30.0
"""At most one read per pull request and this many seconds for a check event other than a completed check suite."""
TITLE_MAX = 300
NAME_MAX = 1024
LOGIN_MAX = 100
BRANCH_MAX = 255
GITHUB_ID_MAX = 2**63 - 1
NUMBER_MAX = 2**31 - 1
SECONDS_MAX = 2**32 - 1
FINAL_STATUSES = frozenset({"success", "failure", "error"})
_HEX = frozenset("0123456789abcdef")

PULL_COLUMNS = (
    "number",
    "title",
    "author",
    "draft",
    "labels",
    "state",
    "base",
    "head",
    "head_sha",
    "merged_by",
    "created_at",
    "updated_at",
    "merged_at",
    "closed_at",
    "mergeable",
    "mergeable_current",
    "ci",
    "ci_counts",
    "review1_result",
    "review1_head_sha",
    "review2_result",
    "review2_head_sha",
    "class",
    "merge_ready",
    "counted",
    "release",
    "review1_on_head",
    "review2_on_head",
    "node_id",
    "github_id",
)
IDENTITY = ("node_id", "github_id")
"""GitHub's two immutable IDs of the pull request, which tell it from another one of its number. A kept row never takes
them from a payload of another one (`_same_pull`): they are null then until GitHub was read."""
WRITTEN = (
    *IDENTITY,
    "title",
    "author",
    "draft",
    "labels",
    "state",
    "base",
    "head",
    "head_sha",
    "merged_by",
    "created_at",
    "updated_at",
    "merged_at",
    "closed_at",
    "mergeable_current",
    "ci",
    "ci_counts",
    "class",
    "counted",
    "merge_ready",
    "release",
    "review1_on_head",
    "review2_on_head",
)
QUIET = frozenset({"ci", "ci_counts", "class", "merge_ready"})
"""The written columns whose change alone moves no `changed_at` (the trigger function `hub.core_pull_changed()` of
migration `20270101031900_core_pull_own_change`)."""
MOVES = tuple(name for name in WRITTEN if name not in QUIET)
"""The written columns whose change moves `changed_at` (`store_pull` without `read`), the derived ones included:
`_pulls` reads every one of them (`PULL_COLUMNS`)."""
CHANGED = (
    "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = ANY(%s)"
    " AND (changed_at IS NULL OR changed_at < %s)"
)
"""Move `changed_at` of rows whose `read_at` stays (as `agent_hub.records.store.VISUAL_CHANGED`): the trigger takes
`read_at` for a change of a column outside `QUIET` that names no later `changed_at` of its own."""
OUTDATED = (
    "UPDATE hub.core_pull SET changed_at = GREATEST(%s, changed_at, read_at) + interval '1 microsecond'"
    " WHERE repo_id = %s AND number = ANY(%s) AND state = 'open'"
)
"""Move `changed_at` for a delivery that changes what the kept facts say but no column of the row (`_outdate`,
ADR-3487). Always beyond the row's newest time, not only beyond the hub's: facts and a Ready's note compare with exactly
these times, so whichever of them comes first, none of them can pass for one that knew the delivery."""
NOT_CURRENT = (
    "UPDATE hub.core_pull p SET mergeable_current = false, class = n.class, counted = n.counted,"
    " merge_ready = n.merge_ready, release = n.release, review1_on_head = n.review1_on_head,"
    " review2_on_head = n.review2_on_head, changed_at = GREATEST(%s, p.changed_at, p.read_at) + %s::interval"
    " FROM unnest(%s::integer[], %s::text[], %s::boolean[], %s::boolean[], %s::boolean[], %s::boolean[],"
    " %s::boolean[]) AS n (number, class, counted, merge_ready, release, review1_on_head, review2_on_head)"
    " WHERE p.repo_id = %s AND p.number = n.number"
)
"""The merge state of the pull requests into a moved base is not current any more, with their derived columns
(`DERIVED`) and the time of the change: one statement for all of them, each found by the unique key, locked before
(`_pulls`) and written once. The trigger keeps the time where it is later than the row's (hub migration
`20270101031900_core_pull_own_change`)."""
DERIVED = ("class", "counted", "merge_ready", "release", "review1_on_head", "review2_on_head")
"""The columns `derived` computes, in the order of `NOT_CURRENT`."""
CLASS_CHANGES = (
    "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause,"
    " delivery_seq) SELECT n.id, %s, %s, n.number, %s, 'class', n.old, n.new, 'delivery', %s"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[], %s::text[]) AS n (id, number, old, new)"
)
"""The class changes of the pull requests into a moved base (`_change` for one row)."""
TAKEN = (
    "UPDATE hub.core_pull SET node_id = NULL, github_id = NULL, written_by = 'delivery', delivery_seq = %s,"
    " identity_seq = identity_seq + 1, unidentified_since = COALESCE(unidentified_since, clock_timestamp()),"
    " changed_at = CASE WHEN node_id IS NULL AND github_id IS NULL THEN changed_at"
    " ELSE GREATEST(changed_at, read_at, %s) END WHERE repo_id = %s AND number = %s"
)
"""Take the IDs from a kept row and write nothing else of the pull request (`take_ids`). The row counts as written by a
delivery, so no read from before answers the one this delivery queued (`store.read_at`); `read_at` stays, since none of
its fields was read."""
NEW_PULL = {
    "mergeable": None,
    "mergeable_current": False,
    "review1_result": None,
    "review1_head_sha": None,
    "review2_result": None,
    "review2_head_sha": None,
    "class": None,
    "merge_ready": None,
    "node_id": None,
    "github_id": None,
}


@dataclass(frozen=True)
class Read:
    """A read the hand-off puts into the dirty queue; `throttled` reads obey `CheckThrottle`."""

    key: Key
    reason: str
    throttled: bool = False
    readied: tuple[datetime, datetime] | None = field(default=None, compare=False)
    """The delivery took the pull request out of draft and changed nothing else: the row's `changed_at` before and after
    its write (`told.Told.readied`)."""
    closed: bool = field(default=False, compare=False)
    """The delivery closed the pull request (`action` `closed`, merged or not): a later pull request of the repository
    that waited for it (`automerge.holds`, `earlier_open`) is decided again at once (`enqueue`, `hubdecide.again`)."""


@dataclass(frozen=True)
class Repo:
    """A listed core repository: its row, its organization, its counting base and its listed branches."""

    id: UUID
    org_id: UUID
    counting_base: str | None
    branches: frozenset[str]


@dataclass(frozen=True)
class Check:
    """One check run, check suite or commit status of a payload; `suite_id` the check suite of a run."""

    kind: str
    head_sha: str
    name: str
    status: str
    conclusion: str | None
    github_id: int
    started_at: datetime | None
    completed_at: datetime | None
    updated_at: datetime | None
    suite_id: int | None = None
    apart: bool = False
    """A run that does not prove who posted it (`display.apart`): it gets a row of its own (`derive.apart`)."""


# --- the payload's fields ----------------------------------------------------------------------------------------


def _obj(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _int(value: object, top: int) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= top else None


_storable = derive.storable
"""A text PostgreSQL stores (`derive.storable`, the rule the reader applies as well)."""


def _text(value: object, top: int) -> str | None:
    if not isinstance(value, str) or not _storable(value):
        return None
    return value if 1 <= len(value.encode("utf-8")) <= top else None


def _word(value: object) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 32:
        return None
    return value if all(char == "_" or "a" <= char <= "z" for char in value) else None


def _sha(value: object) -> str | None:
    if not isinstance(value, str) or len(value) not in (40, 64):
        return None
    lowered = value.lower()
    return lowered if set(lowered) <= _HEX and lowered.strip("0") else None


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # a time at the edge of the range (0001-01-01T00:00:00+05:00) has no UTC value: OverflowError
        return found.astimezone(UTC) if found.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def _login(value: object) -> str | None:
    return _text(_obj(value).get("login"), LOGIN_MAX)


def pull_number(payload: Mapping[str, Any]) -> int | None:
    """The number of the payload's `pull_request`."""
    return _int(_obj(payload.get("pull_request")).get("number"), NUMBER_MAX)


def pull_ids(payload: Mapping[str, Any]) -> dict[str, Any]:
    """GitHub's two IDs (`IDENTITY`) a `pull_request` payload names, each None when it is missing or invalid: the same
    the reader takes from GitHub's answer."""
    pull = _obj(payload.get("pull_request"))
    return {"node_id": node_id_in(pull, "node_id"), "github_id": _int(pull.get("id"), GITHUB_ID_MAX)}


def pull_fields(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """The columns of `hub.core_pull` a `pull_request` payload carries; None when one of them is missing or invalid."""
    pull = _obj(payload.get("pull_request"))
    head, base = _obj(pull.get("head")), _obj(pull.get("base"))
    title = pull.get("title")
    labels = pull.get("labels")
    found: dict[str, Any] = {
        "title": title[:TITLE_MAX] if _storable(title) else None,
        "author": _login(pull.get("user")),
        "draft": pull.get("draft") if isinstance(pull.get("draft"), bool) else None,
        "labels": [str(_obj(item)["name"]) for item in labels if _storable(_obj(item).get("name"))]
        if isinstance(labels, list)
        else None,
        "state": pull.get("state") if pull.get("state") in ("open", "closed") else None,
        "base": _text(base.get("ref"), BRANCH_MAX),
        "head": _text(head.get("ref"), BRANCH_MAX),
        "head_sha": _sha(head.get("sha")),
        "created_at": _time(pull.get("created_at")),
        "updated_at": _time(pull.get("updated_at")),
    }
    if any(value is None for value in found.values()):
        return None
    merged_at = _time(pull.get("merged_at"))
    if found["state"] == "closed" and (pull.get("merged") is True or merged_at is not None):
        found["state"] = "merged"
    found["merged_by"] = _login(pull.get("merged_by"))
    found["merged_at"] = merged_at
    found["closed_at"] = _time(pull.get("closed_at"))
    return found | pull_ids(payload)


def _status_check(payload: Mapping[str, Any]) -> Check | None:
    state = payload.get("state")
    final = state if isinstance(state, str) and state in FINAL_STATUSES else None
    sha, context = _sha(payload.get("sha")), _text(payload.get("context"), NAME_MAX)
    github_id, updated = _int(payload.get("id"), GITHUB_ID_MAX), _time(payload.get("updated_at"))
    if sha is None or context is None or github_id is None:
        return None
    started = _time(payload.get("created_at"))
    return Check("status", sha, context, "completed" if final else "pending", final, github_id, started, None, updated)


def check_of(event: str, payload: Mapping[str, Any]) -> Check | None:
    """The check a `check_run`, `check_suite` or `status` payload carries; None when a field it needs is missing."""
    if event == "status":
        return _status_check(payload)
    item = _obj(payload.get(event))
    sha, status, github_id = _sha(item.get("head_sha")), _word(item.get("status")), _int(item.get("id"), GITHUB_ID_MAX)
    if event == "check_run":
        name = _text(item.get("name"), NAME_MAX)
    else:
        app = _obj(item.get("app"))
        name = _text(app.get("name"), NAME_MAX) or _text(app.get("slug"), NAME_MAX)
    if sha is None or status is None or github_id is None or name is None:
        return None
    conclusion = _word(item.get("conclusion")) if status == "completed" else None
    if event == "check_run":
        started, completed = _time(item.get("started_at")), _time(item.get("completed_at"))
        suite = _int(_obj(item.get("check_suite")).get("id"), GITHUB_ID_MAX)
        times = started, completed, completed or started
        return Check(event, sha, name, status, conclusion, github_id, *times, suite, display.apart(item))
    return Check(event, sha, name, status, conclusion, github_id, None, None, _time(item.get("updated_at")))


# --- the tables ----------------------------------------------------------------------------------------------------


def listed_repos(connection: Any, full_name: str) -> list[Repo]:
    """The listed core repositories in effect named `full_name` (one per organization that lists it;
    `agent_hub.github_access.IN_EFFECT`: a delivery of a repository a save of the overview setting removed is no
    longer handed to the reader, also before the job `pulls.sync_overview` unlists it)."""
    rows = connection.execute(
        "SELECT r.id, r.org_id, r.default_branch,"
        " COALESCE(array_agg(b.name) FILTER (WHERE b.unlisted_at IS NULL AND b.name IS NOT NULL), '{}')"
        " FROM hub.core_repo r LEFT JOIN hub.core_branch b ON b.repo_id = r.id"
        " WHERE r.full_name = %s AND r.unlisted_at IS NULL AND " + IN_EFFECT + " GROUP BY r.id ORDER BY r.id",
        (full_name,),
    ).fetchall()
    return [
        Repo(row_id, org_id, derive.counting_base(names, default_branch), frozenset(names))
        for row_id, org_id, default_branch, names in rows
    ]


def _pulls(connection: Any, repo: Repo, where: str, params: Sequence[object]) -> list[dict[str, Any]]:
    rows = connection.execute(
        f"SELECT {', '.join(PULL_COLUMNS)} FROM hub.core_pull WHERE repo_id = %s AND {where}"
        " ORDER BY number FOR UPDATE",
        (repo.id, *params),
    ).fetchall()
    return [dict(zip(PULL_COLUMNS, row, strict=True)) for row in rows]


def _state_change(old: str | None, new: str) -> str | None:
    if old == new:
        return None
    if old is None:
        return {"open": "opened", "merged": "merged", "closed": "closed"}[new]
    return "reopened" if new == "open" else new


def _change(
    connection: Any, repo: Repo, number: int, kind: str, *, old: object, new: object, seq: int, now: datetime
) -> None:
    connection.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause,"
        " delivery_seq) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'delivery', %s)",
        (new_id(now), repo.org_id, repo.id, number, now, kind, derive.change_value(old), derive.change_value(new), seq),
    )


def derived(facts: derive.Facts, repo: Repo) -> dict[str, object]:
    """The derived columns of `facts` in the repository `repo` (module docstring)."""
    return dict(derive.derive(facts, repo.counting_base).columns())


def _facts(row: Mapping[str, Any]) -> derive.Facts:
    """The facts of a row of `PULL_COLUMNS` its derived columns are computed from."""
    return derive.Facts(
        state=row["state"],
        draft=row["draft"],
        title=row["title"],
        labels=row["labels"],
        base=row["base"],
        head=row["head"],
        head_sha=row["head_sha"],
        mergeable=row["mergeable"],
        mergeable_current=row["mergeable_current"],
        ci=row["ci"],
        review1_result=row["review1_result"],
        review1_head_sha=row["review1_head_sha"],
        review2_result=row["review2_result"],
        review2_head_sha=row["review2_head_sha"],
    )


def store_pull(
    connection: Any,
    repo: Repo,
    number: int,
    old: Mapping[str, Any] | None,
    *,
    values: Mapping[str, Any],
    seq: int,
    now: datetime,
    read: bool = True,
) -> None:
    """Write the pull request `number` with `values` over `old` (None: a new row), its derived fields computed again,
    and a change row per changed state, head, draft, CI and class. `read` False: `values` hold no field of the pull
    request's payload (a check or a push of its base), so `read_at`, `written_by` and `delivery_seq` stay those of its
    last read and only a change of a column of `MOVES` moves `changed_at` (`CHANGED`). Every write with `read` raises
    `identity_seq`, so a read of GitHub that began before it writes nothing whatever the times say
    (`store.write_pull`), and keeps since when the row has no node ID, by the database's clock: the first such write
    counts (hub migration `20270102060500_core_pull_identity_seq`)."""
    row = {**(old if old is not None else NEW_PULL), **values}
    previous_class = row["class"]
    row.update(derived(_facts(row), repo))
    written = [Jsonb(row[name]) if name == "ci_counts" else row[name] for name in WRITTEN]
    if old is None:
        connection.execute(
            f"INSERT INTO hub.core_pull (id, org_id, repo_id, number, {', '.join(WRITTEN)}, read_at, written_by,"
            f" delivery_seq, identity_seq, unidentified_since) VALUES (%s, %s, %s, %s,"
            f" {', '.join(['%s'] * len(WRITTEN))}, %s, 'delivery', %s, 1,"
            " CASE WHEN %s::boolean THEN clock_timestamp() END)",
            (new_id(now), repo.org_id, repo.id, number, *written, now, seq, row["node_id"] is None),
        )
    elif read:
        connection.execute(
            f"UPDATE hub.core_pull SET {', '.join(f'{name} = %s' for name in WRITTEN)}, read_at = %s,"
            " written_by = 'delivery', delivery_seq = %s, identity_seq = identity_seq + 1, unidentified_since ="
            " CASE WHEN %s::boolean THEN COALESCE(unidentified_since, clock_timestamp()) END"
            " WHERE repo_id = %s AND number = %s",
            (*written, now, seq, row["node_id"] is None, repo.id, number),
        )
    else:
        connection.execute(
            f"UPDATE hub.core_pull SET {', '.join(f'{name} = %s' for name in WRITTEN)}"
            " WHERE repo_id = %s AND number = %s",
            (*written, repo.id, number),
        )
        if any(old[name] != row[name] for name in MOVES):
            connection.execute(CHANGED, (now, repo.id, [number], now))
    before: Mapping[str, Any] = old if old is not None else {}
    found: list[tuple[str, object, object]] = []
    kind = _state_change(before.get("state"), row["state"])
    if kind is not None:
        found.append((kind, before.get("state"), row["state"]))
    for name in ("head_sha", "draft", "ci"):
        if old is not None and old[name] != row[name]:
            found.append(("head" if name == "head_sha" else name, old[name], row[name]))
    if previous_class != row["class"]:
        found.append(("class", previous_class, row["class"]))
    for kind_of, was, now_is in found:
        _change(connection, repo, number, kind_of, old=was, new=now_is, seq=seq, now=now)


def _changed_at(connection: Any, repo: Repo, number: int) -> datetime | None:
    row = connection.execute(
        "SELECT changed_at FROM hub.core_pull WHERE repo_id = %s AND number = %s", (repo.id, number)
    ).fetchone()
    found: datetime | None = row[0]
    return found


def _same_pull(old: Mapping[str, Any], fields: Mapping[str, Any]) -> bool | None:
    """Whether the payload is one of the pull request the row holds, by the IDs (`IDENTITY`) both name: true when they
    agree, false when one differs, None when there is none to compare.

    After a repository was replaced under its name, a delivery of the old pull request of the number can come after the
    new one was read. Nothing else tells the two apart in time: `updated_at` belongs to each of them, and a repository
    moved to the name can be the older one; the delivery's `seq` is the order of arrival; the repository's ID in the
    hub's row is as old as its last read. So a payload that does not prove the same pull request never gives the row its
    IDs, whether it is late or the first one of a real replacement: the row holds none (`write_pull`), which every
    release refuses (`automerge.mergerules`), until the read queued with it wrote those GitHub names now."""
    both = [(old[name], fields[name]) for name in IDENTITY if old[name] is not None and fields[name] is not None]
    return all(held == named for held, named in both) if both else None


def take_ids(connection: Any, repo: Repo, number: int, *, ids: Mapping[str, Any], seq: int, now: datetime) -> None:
    """A payload of which another field is missing or invalid (`pull_fields`) leaves the kept row without IDs as every
    other one does (`write_pull`), unless the `ids` it names (`pull_ids`) prove the same pull request: no release holds
    until the queued read, and a read that began before it writes nothing. The lock of the row alone: no check of a head
    and no link of a title is written."""
    found = _pulls(connection, repo, "number = %s", (number,))
    if found and not _same_pull(found[0], ids):
        connection.execute(TAKEN, (seq, now, repo.id, number))


def _only_readied(old: Mapping[str, Any] | None, fields: Mapping[str, Any]) -> bool:
    """Whether the payload takes the open pull request out of draft and names nothing else anew but GitHub's time. An ID
    (`IDENTITY`) the row did not hold yet is nothing new of a pull request the other one proves (`_same_pull`)."""
    if old is None or old["state"] != "open" or old["draft"] is not True or fields["draft"] is not False:
        return False
    if not _same_pull(old, fields):
        return False
    return all(old[name] == value for name, value in fields.items() if name not in {"draft", "updated_at", *IDENTITY})


def write_pull(
    connection: Any,
    repo: Repo,
    number: int,
    *,
    fields: Mapping[str, Any],
    seq: int,
    now: datetime,
    count_contained: bool = False,
    readied: list[tuple[datetime, datetime]] | None = None,
    titled: list[int] | None = None,
    effects: Effects | None = None,
) -> bool:
    """The fast path of a `pull_request` payload (module docstring); False when the stored row is newer. That row loses
    its IDs alone unless the payload proves the same pull request (`_same_pull`): only the queued read tells which one
    is present. That write raises `identity_seq` as every one here, also where the row held no ID, so a read that began
    before it is refused and read again (`store_pull`, `store.write_pull`). A new pull request or a changed title writes
    the title's task link in the same transaction (`tasks.link_title`); the repository's claim lock is taken before the
    row's (`tasks.lock_claims`), and before it the lock of the head's checks (`lock_head`): a writer of these checks has
    locked the pull requests of the head before (`store.write_pull`, `write_check`), so none may join them until it
    committed (`agent_hub.pulls.locks`). With `count_contained` (switch `task_todos` on) a write that makes a release
    pull request new or changes its state, base or head, or that links a merged pull request to a task by its title,
    queues the count of the repository's release pull requests at its end (`agent_hub.records.contained`). `readied`
    takes the row's `changed_at` before and after a write that only took the pull request out of draft
    (`Read.readied`), `titled` the number of one whose title the write tied to a task (`Reads.moved`). A pull request
    of a measuring run that is new or changed its state or base stores the rows that need a person anew
    (`agent_hub.measuring.renewal.moved`); `effects` takes the frame that tells it."""
    lock_head(connection, repo.id, fields["head_sha"])
    tasks.lock_claims(connection, repo.id, org_id=repo.org_id, title=fields["title"])
    found = _pulls(connection, repo, "number = %s", (number,))
    old = found[0] if found else None
    same = None if old is None else _same_pull(old, fields)
    if old is not None and old["updated_at"] > fields["updated_at"]:
        if not same:  # also where the row holds no ID to compare: a read under way began before this delivery
            store_pull(connection, repo, number, old, values=dict.fromkeys(IDENTITY), seq=seq, now=now)
        return False
    values = dict(fields)
    if old is not None:
        # an ID the payload leaves out stays beside the other one that proves it
        values |= {name: (fields[name] or old[name]) if same else None for name in IDENTITY}
    moved = old is None or old["head_sha"] != fields["head_sha"]
    if moved:
        values["ci"], values["ci_counts"] = head_ci(connection, repo.id, fields["head_sha"])
    # a push reaches the open pull requests into the base alone (`_push`), so nothing said meanwhile that the merge
    # state of a pull request that was closed, or stood on another base, went stale
    reopened = old is not None and old["state"] != "open" and fields["state"] == "open"
    if old is not None and (moved or reopened or old["base"] != fields["base"]):
        values["mergeable_current"] = False
    # read under the row's lock (`_pulls`), so no other write lies between the two times
    before = _changed_at(connection, repo, number) if readied is not None and _only_readied(old, fields) else None
    store_pull(connection, repo, number, old, values=values, seq=seq, now=now)
    after = None if before is None else _changed_at(connection, repo, number)
    if readied is not None and before is not None and after is not None:
        readied.append((before, after))
    linked = None
    if old is None or old["title"] != fields["title"]:
        linked = tasks.link_title(
            connection, org_id=repo.org_id, pull=(repo.id, number), title=fields["title"], now=now
        )
    if titled is not None and linked is not None:
        titled.append(number)
    if count_contained and contained.moves_count(old, fields, linked=linked is not None):
        contained.queue_repo(connection, repo.id, now)  # after the pull request's row and its links
    if old is None or (old["state"], old["base"]) != (fields["state"], fields["base"]):
        from agent_hub.measuring import renewal  # noqa: PLC0415 - the measuring runs import the pulls area

        announced = Effects() if effects is None else effects
        # last: it holds the row of the setting
        renewal.moved(connection, repo.org_id, repo.id, number, now, effects=announced)
    return True


def _known_head(connection: Any, repo: Repo, head_sha: str) -> bool:
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.core_pull WHERE repo_id = %(repo)s AND head_sha = %(sha)s)"
        " OR EXISTS (SELECT 1 FROM hub.core_branch WHERE repo_id = %(repo)s AND head_sha = %(sha)s"
        " AND unlisted_at IS NULL)",
        {"repo": repo.id, "sha": head_sha},
    ).fetchone()
    return bool(row[0])


def _suite_workflow(connection: Any, repo: Repo, check: Check) -> str:
    """The workflow a new row of `check` is stored with: for a run, the workflow of its check suite's row where the
    hub holds that suite (`check_run.check_suite.id`, a name the reader wrote), so a re-run takes the row of the earlier
    run of its name in that workflow; else `''`. A run that stands apart takes no other run's row (`derive.apart`)."""
    if check.apart:
        return derive.apart(check.github_id)
    if check.kind != "check_run" or check.suite_id is None:
        return ""
    row = connection.execute(
        "SELECT workflow FROM hub.core_check WHERE repo_id = %s AND head_sha = %s AND kind = 'check_suite'"
        " AND github_id = %s ORDER BY id LIMIT 1",
        (repo.id, check.head_sha, check.suite_id),
    ).fetchone()
    return "" if row is None else str(row[0])


HIDDEN = (
    "SELECT g.id, g.status, g.conclusion, g.suite_id, g.as_of, c.workflow IS NOT NULL"
    " FROM hub.core_repo r JOIN hub.gh_check_run g ON g.repository_id = r.github_id AND g.head_sha = %(sha)s"
    " AND g.owner = split_part(r.full_name, '/', 1)"
    " LEFT JOIN LATERAL (SELECT k.workflow FROM hub.core_check k WHERE k.repo_id = r.id AND k.head_sha = g.head_sha"
    " AND k.kind = 'check_run' AND k.github_id = g.id ORDER BY k.id LIMIT 1) c ON true"
    " LEFT JOIN LATERAL (SELECT k.workflow FROM hub.core_check k WHERE k.repo_id = r.id AND k.head_sha = g.head_sha"
    " AND k.kind = 'check_suite' AND k.github_id = g.suite_id ORDER BY k.id LIMIT 1) s ON c.workflow IS NULL"
    " WHERE r.id = %(repo)s AND g.name = %(name)s AND g.id <> %(run)s"
    " AND ((g.app_id <> %(app)s AND g.app_slug IS DISTINCT FROM %(slug)s)"
    " OR (%(verdict)s AND g.app_id = %(app)s AND COALESCE(g.app_slug, %(slug)s) = %(slug)s))"
    " AND CASE WHEN c.workflow IS NULL THEN COALESCE(s.workflow, '') IN ('', %(workflow)s)"
    " ELSE c.workflow = %(workflow)s END ORDER BY g.id DESC LIMIT 1"
)
"""The newest other run of a name on a commit that belongs into the row of a workflow, as the mirror holds it, and
whether it has a row. Only a run counts that proves its App (`display.unproven`) and is no display (`display.shown`:
`verdict` says whether the hub's own App posts a check under the name). By the index `gh_check_run_head` and the unique
key of `hub.core_check`."""


def uncover(
    connection: Any, repo: Repo, head_sha: str, run: int, left: Collection[tuple[str, str]], *, now: datetime
) -> None:
    """Bring back the runs that `run` had replaced in the rows (`workflow`, `name`) it `left`: for each the newest
    proven one of the name the mirror holds (`hub.gh_check_run`), unless it has a row. Where the mirror holds none, it
    stays away: the reader too keeps only the newest run of a name in a workflow. Of a name's rows the one without a
    workflow counts only where it was the only one."""
    app_id, slug = display.app()
    for workflow, name in sorted(left):
        if not workflow and any(other and named == name for other, named in left):
            continue
        asked = {
            "sha": head_sha,
            "repo": repo.id,
            "name": name,
            "run": run,
            "app": app_id,
            "slug": slug,
            "verdict": not display.shown(app_id, slug, name),
            "workflow": workflow,
        }
        found = connection.execute(HIDDEN, asked).fetchone()
        if found is None or found[5]:
            continue
        ident, status, conclusion, suite, at, _ = found
        ended = at if status == "completed" else None
        hidden = Check("check_run", head_sha, name, status, conclusion, ident, None, ended, at, suite)
        _store(connection, repo, hidden, workflow, now)


def _older(check: Check, status: str, started: datetime | None, at: datetime | None) -> bool:
    """Whether the delivery `check` is older than the row of its run with this state, start and time. GitHub's times
    alone do not say it for the start and the end of one run, since the clock of a machine may put the end first: of
    the two the end is newer, unless the run was opened again after it, which its row's time says then."""
    if at is None or check.updated_at is None:
        return False
    ended = check.status == "completed"
    if check.kind != "check_run" or started is None or check.started_at != started or ended is (status == "completed"):
        return at > check.updated_at
    return not ended or at > max(check.updated_at, started)


def _held(connection: Any, repo: Repo, check: Check) -> list[tuple[UUID, str, str]] | None:
    """The locked rows (`id`, `workflow`, `name`) of the run or suite `check`; None where one of them is newer
    (`_older`)."""
    rows = connection.execute(
        "SELECT id, workflow, name, status, started_at, updated_at FROM hub.core_check WHERE repo_id = %s"
        " AND head_sha = %s AND kind = %s AND github_id = %s ORDER BY id FOR UPDATE",
        (repo.id, check.head_sha, check.kind, check.github_id),
    ).fetchall()
    if any(_older(check, *row[3:]) for row in rows):
        return None
    return [(ident, workflow, name) for ident, workflow, name, *_ in rows]


def retire_check(connection: Any, repo: Repo, check: Check, now: datetime) -> bool:
    """End the rows of a run that proves now that it is a display of the hub and so no check of the head: nothing else
    would ever end them. False where it has none, or a newer one. The locks are those of `write_check`."""
    lock_head(connection, repo.id, check.head_sha)
    locks.lock_heads(connection, repo.id)
    rows = _held(connection, repo, check)
    if not rows:
        return False
    _release(connection, repo, check, rows, now, back=True)
    return True


SETTLED = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_run_check d WHERE d.repo_id = %(repo)s AND d.head_sha = %(sha)s"
    " AND d.check_run_id = %(run)s) OR EXISTS (SELECT 1 FROM hub.core_head_light l WHERE l.repo_id = %(repo)s"
    " AND l.head_sha = %(sha)s AND l.check_run_id = %(run)s) OR (%(open)s AND EXISTS (SELECT 1 FROM hub.core_repo r"
    " JOIN hub.gh_check_run g ON g.repository_id = r.github_id AND g.owner = split_part(r.full_name, '/', 1)"
    " WHERE r.id = %(repo)s AND g.head_sha = %(sha)s AND g.id = %(run)s AND g.status = 'completed'))"
)
"""Whether a run is a display the hub posted itself, or - for an unfinished one (`open`) - the mirror holds its end."""


def _settled(connection: Any, repo: Repo, check: Check) -> bool:
    """Whether a run that does not prove its App and has no row gets none: it is a display of the hub or has ended, and
    this delivery comes after the one that said so. Its row would stay unfinished for ever, since the reader leaves the
    displays out."""
    asked = {"repo": repo.id, "sha": check.head_sha, "run": check.github_id, "open": check.status != "completed"}
    return bool(connection.execute(SETTLED, asked).fetchone()[0])


RELEASED = (
    "UPDATE hub.core_pull p SET changed_at = %(now)s FROM (SELECT q.id FROM hub.core_pull q"
    " WHERE q.repo_id = %(repo)s AND q.head_sha = %(sha)s ORDER BY q.number FOR NO KEY UPDATE) n"
    " WHERE p.id = n.id AND (p.changed_at IS NULL OR p.changed_at < %(now)s)"
)
"""Move `changed_at` of the pull requests of a head, all of them locked in the order of their numbers first, as the
trigger of a changed check does it (`hub.core_pull_changed_by()`, `agent_hub.pulls.locks`)."""


def _release(
    connection: Any, repo: Repo, check: Check, rows: Sequence[tuple[UUID, str, str]], now: datetime, *, back: bool
) -> None:
    """Take `check` out of the rows (`id`, `workflow`, `name`) it no longer belongs to, with a copy in the history. The
    run it had replaced in one of them comes back (`uncover`): with `back` in each, else in those of another name. The
    kept facts of its head are from before it, whatever row stands afterwards, so `changed_at` moves (`RELEASED`)."""
    connection.execute("DELETE FROM hub.core_check WHERE id = ANY(%s)", ([row_id for row_id, _, _ in rows],))
    connection.execute(RELEASED, {"now": now, "repo": repo.id, "sha": check.head_sha})
    left = {
        (workflow, name)
        for _, workflow, name in rows
        if not workflow.startswith(derive.APART) and (back or name != check.name)
    }
    uncover(connection, repo, check.head_sha, check.github_id, left, now=now)


def write_check(connection: Any, repo: Repo, check: Check, now: datetime) -> bool:
    """Write `check` into `hub.core_check` (module docstring); False when it was older than the stored one. A run whose
    proof of its App or whose name changed leaves its row and is stored like a new one, so it takes or loses the row of
    its name by the same rule, under a new name in the workflow it had; of two rows of one run the one with its workflow
    stays. The lock of the head (`lock_head`) and after it that of the repository's heads come before every row, since
    the trigger of a check's row locks the pull requests of its head (`agent_hub.pulls.locks`)."""
    lock_head(connection, repo.id, check.head_sha)
    locks.lock_heads(connection, repo.id)
    moved, known, marks = False, "", (None, None, None)
    if check.kind != "status":
        held = _held(connection, repo, check)
        if held is None:
            return False
        stay = [
            ident
            for ident, workflow, name in held
            if workflow.startswith(derive.APART) is check.apart and (check.kind != "check_run" or name == check.name)
        ]
        if check.kind == "check_run":
            known = max((workflow for _, workflow, _ in held if not workflow.startswith(derive.APART)), default="")
            named = [ident for ident, workflow, _ in held if ident in stay and workflow]
            stay = (named or stay)[:1]
            gone = [item for item in held if item[0] not in stay]
            if gone:
                left = [] if check.apart else [row_id for row_id, _, _ in gone]
                marks = connection.execute(MARKS, (left, check.name)).fetchone()
                _release(connection, repo, check, gone, now, back=check.apart)
                moved = True
        if stay:
            connection.execute(
                "UPDATE hub.core_check SET status = %s, conclusion = %s, started_at = %s, completed_at = %s,"
                " updated_at = %s, read_at = %s WHERE id = %s",
                (check.status, check.conclusion, check.started_at, check.completed_at, check.updated_at, now, stay[0]),
            )
            return True
        if check.apart and not held and _settled(connection, repo, check):
            return False
    return _store(connection, repo, check, _suite_workflow(connection, repo, check) or known, now, marks=marks) or moved


MARKS = (
    "SELECT max(counted_at), min(known_at), max(paired_at) FROM hub.core_check WHERE id = ANY(%s::uuid[]) AND name = %s"
)
"""The marks of the reads that counted and knew a run (`agent_hub.pulls.store._marks`), from the rows it leaves under
its name: they say nothing of its place under another one, nor of that of a run that stands apart now."""


def _store(
    connection: Any,
    repo: Repo,
    check: Check,
    workflow: str,
    now: datetime,
    *,
    marks: tuple[datetime | None, datetime | None, datetime | None] = (None, None, None),
) -> bool:
    """Write `check` as a new row of `workflow`, with the `marks` it had, or over the one of its name there; False where
    that one is newer."""
    row = connection.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, started_at, completed_at, updated_at, read_at, counted_at, known_at, paired_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE SET status = EXCLUDED.status,"
        " conclusion = EXCLUDED.conclusion, github_id = EXCLUDED.github_id, started_at = EXCLUDED.started_at,"
        " completed_at = EXCLUDED.completed_at, updated_at = EXCLUDED.updated_at, read_at = EXCLUDED.read_at,"
        " counted_at = GREATEST(EXCLUDED.counted_at,"
        " CASE WHEN hub.core_check.github_id = EXCLUDED.github_id THEN hub.core_check.counted_at END),"
        " known_at = LEAST(EXCLUDED.known_at,"
        " CASE WHEN hub.core_check.github_id = EXCLUDED.github_id THEN hub.core_check.known_at END),"
        " paired_at = GREATEST(EXCLUDED.paired_at,"
        " CASE WHEN hub.core_check.github_id = EXCLUDED.github_id THEN hub.core_check.paired_at END)"
        " WHERE CASE WHEN EXCLUDED.kind = 'check_run' AND hub.core_check.github_id IS NOT NULL"
        " THEN hub.core_check.github_id <= EXCLUDED.github_id"
        " ELSE hub.core_check.updated_at IS NULL OR EXCLUDED.updated_at IS NULL"
        " OR hub.core_check.updated_at <= EXCLUDED.updated_at END RETURNING id",
        (
            new_id(now),
            repo.org_id,
            repo.id,
            check.head_sha,
            check.kind,
            workflow,
            check.name,
            check.status,
            check.conclusion,
            check.github_id,
            check.started_at,
            check.completed_at,
            check.updated_at,
            now,
            *marks,
        ),
    ).fetchone()
    return row is not None


def recompute_head(
    connection: Any, repo: Repo, head_sha: str, seq: int, now: datetime, *, branches: list[UUID] | None = None
) -> tuple[list[int], list[int]]:
    """Compute the CI of every pull request and listed branch with `head_sha` again; the open pull requests whose CI
    state changed, and those where only its counts did. Only the rows whose rollup differs are read and locked: the
    checks of one CI run arrive at once and mostly leave the rollup as it is, so their hand-offs no longer read and
    lock every pull request of the head in turn under the delivery lock (V50 of docs/platform/hub-call-inventory.md,
    ADR-1191). The checks are read once for both; a branch counts what a heavy check left, a pull request does not
    (`branch_ci`, `head_ci`). `branches` takes the repository when a listed branch changed (`Reads.branches`)."""
    rows = head_rows(connection, repo.id, head_sha)
    ci, counts = rollup(rows)
    written = connection.execute(
        "UPDATE hub.core_branch SET ci = %s, ci_counts = %s, read_at = %s WHERE repo_id = %s AND head_sha = %s"
        " AND unlisted_at IS NULL AND (ci <> %s OR ci_counts <> %s)",
        (ci, Jsonb(counts), now, repo.id, head_sha, ci, Jsonb(counts)),
    )
    if branches is not None and written.rowcount:
        branches.append(repo.id)
    ci, counts = pull_ci(connection, repo.id, head_sha, rows)
    changed: list[int] = []
    counted: list[int] = []
    differs = "head_sha = %s AND (ci IS DISTINCT FROM %s OR ci_counts IS DISTINCT FROM %s)"
    for old in _pulls(connection, repo, differs, (head_sha, ci, Jsonb(counts))):
        values = {"ci": ci, "ci_counts": counts}
        store_pull(connection, repo, old["number"], old, values=values, seq=seq, now=now, read=False)
        if old["state"] == "open":
            (counted if old["ci"] == ci else changed).append(old["number"])
    return changed, counted


def _open_with_head(connection: Any, repo: Repo, head_sha: str) -> list[int]:
    rows = connection.execute(
        "SELECT number FROM hub.core_pull WHERE repo_id = %s AND head_sha = %s AND state = 'open' ORDER BY number",
        (repo.id, head_sha),
    ).fetchall()
    return [int(row[0]) for row in rows]


# --- the events ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Hand:
    """One delivery handed to one listed repository: the transaction, the repository, the event, its payload, its
    `seq`, the hub's time and the switch `task_todos` (`write_pull`, `count_contained`); `unread` takes the pull
    requests that changed without a read of GitHub (`Reads.unread`), `branches` the repository when a listed branch did
    (`Reads.branches`), `titled` the pull requests whose title tied them to a task (`write_pull`), `effects` the live
    frames of the hand-off."""

    connection: Any
    repo: Repo
    event: str
    payload: Mapping[str, Any]
    seq: int
    now: datetime
    count_contained: bool = False
    unread: list[told.Key] = field(default_factory=list)
    branches: list[UUID] = field(default_factory=list)
    titled: list[int] = field(default_factory=list)
    effects: Effects | None = None


Handler = Callable[[Hand], list[Read]]


def _pull_request(hand: Hand) -> list[Read]:
    number = pull_number(hand.payload)
    if number is None:
        return []
    fields = pull_fields(hand.payload)
    readied: list[tuple[datetime, datetime]] = []
    if fields is None:
        take_ids(hand.connection, hand.repo, number, ids=pull_ids(hand.payload), seq=hand.seq, now=hand.now)
    else:
        write_pull(
            hand.connection,
            hand.repo,
            number,
            fields=fields,
            seq=hand.seq,
            now=hand.now,
            count_contained=hand.count_contained,
            readied=readied,
            titled=hand.titled,
            effects=hand.effects,
        )
    closed = fields is not None and hand.payload.get("action") == "closed"
    pull = _obj(hand.payload.get("pull_request"))
    base = _text(_obj(pull.get("base")).get("ref"), BRANCH_MAX)
    if closed and pull.get("merged") is True and base in hand.repo.branches:
        hand.branches.append(hand.repo.id)  # an open cause may name this pull request now
    key = Key.pull(hand.repo.id, number)
    return [Read(key, "pull_request", readied=readied[0] if readied else None, closed=closed)]


def _outdate(hand: Hand, numbers: Sequence[int]) -> None:
    """The kept facts of the open pull requests miss what this delivery says (`OUTDATED`)."""
    hand.connection.execute(OUTDATED, (hand.now, hand.repo.id, list(numbers)))


def _review(hand: Hand) -> list[Read]:
    number = pull_number(hand.payload)
    if number is None:
        return []
    if hand.event == "pull_request_review":  # every state counts: a mere remark replaces its author's approval
        _outdate(hand, [number])
    return [Read(Key.pull(hand.repo.id, number), "review")]


def _comment(hand: Hand) -> list[Read]:
    from agent_hub.automerge import review_columns  # noqa: PLC0415 - auto-merge imports the pulls area

    issue = _obj(hand.payload.get("issue"))
    number = _int(issue.get("number"), NUMBER_MAX)
    if number is None or issue.get("pull_request") is None:
        return []
    # a new comment shows in GitHub's count of them (`automerge.readied.digest`), an edited or deleted one may not
    if hand.payload.get("action") in ("edited", "deleted") and not review_columns.records():
        _outdate(hand, [number])
    return [Read(Key.pull(hand.repo.id, number), "comment")]


def _issues(hand: Hand) -> list[Read]:
    return [Read(Key.repo(hand.repo.id), "issues")]


def _own(event: str, item: Mapping[str, Any]) -> bool:
    """Whether a delivery is about a display of the hub's own App or about that App's check suite (module docstring)."""
    if event == "check_suite":
        found = item.get("app")
        return _obj(found).get("id") == display.app()[0] and not display.foreign(found)
    return event == "check_run" and display.is_display(item)


def _check(hand: Hand) -> list[Read]:
    connection, repo, event = hand.connection, hand.repo, hand.event
    item = _obj(hand.payload.get(event))
    check = check_of(event, hand.payload)
    if _own(event, item):
        if event != "check_run" or check is None or not retire_check(connection, repo, check, hand.now):
            return []
        moved, _ = recompute_head(connection, repo, check.head_sha, hand.seq, hand.now, branches=hand.branches)
        return [Read(Key.pull(repo.id, number), "check", throttled=True) for number in moved]
    pulls = item.get("pull_requests")
    named = isinstance(pulls, list) and any(_int(_obj(found).get("number"), NUMBER_MAX) is not None for found in pulls)
    changed: list[int] = []
    if (
        check is not None
        and (named or _known_head(connection, repo, check.head_sha))
        and write_check(connection, repo, check, hand.now)
    ):
        changed, counted = recompute_head(connection, repo, check.head_sha, hand.seq, hand.now, branches=hand.branches)
        if check.conclusion is not None:  # a check ended beside others that run: a merge may wait for this one alone
            hand.unread.extend((repo.id, number) for number in counted)
    if event == "check_suite" and hand.payload.get("action") == "completed":
        sha = _sha(item.get("head_sha"))
        numbers = [] if sha is None else _open_with_head(connection, repo, sha)
        return [Read(Key.pull(repo.id, number), "check") for number in numbers]
    return [Read(Key.pull(repo.id, number), "check", throttled=True) for number in changed]


LINEAR = (
    "UPDATE hub.core_branch SET pushed_sha = %(after)s, linear_since = CASE"
    " WHEN %(plain)s AND (pushed_sha IS NOT DISTINCT FROM %(after)s OR pushed_sha = %(before)s) THEN linear_since"
    " ELSE %(now)s END, delivered_pushes = delivered_pushes + 1"
    " WHERE repo_id = %(repo)s AND name = %(name)s AND unlisted_at IS NULL"
)
"""The chain of a listed branch's delivered pushes (hub migration `20261226095417_core_branch_linear`): a push that is
`plain` - `forced` exactly false and a head left - and starts at the kept `pushed_sha` goes on with it; any other one
starts it anew at the hub's time: a forced push, a deleted branch, and one after a lost delivery or out of order. A
second hook's copy of the newest push leaves the chain as it is. It is a chain of its own beside `head_sha`, which the
reader also moves without a push.

Every push it takes counts in `delivered_pushes` (hub migration `20270101074000_core_branch_delivered_pushes`), also one
that leaves the chain as it is: after a missed push forced back to an ancestor, the plain push forward to the kept head
again changes neither `pushed_sha` nor `head_sha` (follow-up of #4838). No read compares the count: what tells one that
the branch moved since it asked GitHub is the number of its newest move, which such a push raises as well
(`agent_hub.pulls.moves`, `store.write_branch`)."""


PLACE = (
    "INSERT INTO hub.core_branch_place AS b (repo_id, name, org_id, present, at, pushed_at, pushed_from, pushed_until,"
    " deleted_from, deleted_until, judged_at)"
    " SELECT r.id, %(name)s::text, r.org_id, e.present, e.at, e.pushed, CASE WHEN e.present THEN e.pushed END,"
    " CASE WHEN e.present THEN e.until END, CASE WHEN NOT e.present THEN e.pushed END,"
    " CASE WHEN NOT e.present THEN e.until END, e.at FROM hub.core_repo r CROSS JOIN (SELECT %(present)s::boolean,"
    " %(received)s::timestamptz, %(pushed)s::timestamptz, coalesce(%(pushed)s::timestamptz, %(received)s::timestamptz))"
    " e (present, at, pushed, until) WHERE r.full_name = %(full_name)s ORDER BY r.id"
    " ON CONFLICT (repo_id, name) DO UPDATE"
    " SET (present, at, pushed_at, pushed_from, pushed_until, deleted_from, deleted_until, judged_at) ="
    " (SELECT p.present, EXCLUDED.at, CASE WHEN p.present THEN n.pf WHEN NOT p.present THEN n.df"
    "  ELSE greatest(n.pu, n.du) END, n.pf, n.pu, n.df, n.du, EXCLUDED.at"
    " FROM (SELECT greatest(EXCLUDED.pushed_from, CASE WHEN o.judged THEN b.pushed_from WHEN b.present THEN b.pushed_at"
    "  END), greatest(EXCLUDED.pushed_until, CASE WHEN o.judged THEN b.pushed_until WHEN b.present THEN o.one"
    "  WHEN b.present IS NULL THEN o.latest END), greatest(EXCLUDED.deleted_from, CASE WHEN o.judged THEN"
    "  b.deleted_from WHEN NOT b.present THEN b.pushed_at END), greatest(EXCLUDED.deleted_until, CASE WHEN o.judged"
    "  THEN b.deleted_until WHEN NOT b.present THEN o.one WHEN b.present IS NULL THEN o.latest END)"
    "  FROM (SELECT coalesce(b.judged_at = b.at, false), coalesce(b.pushed_at, b.at), greatest(b.pushed_at, b.at))"
    "  o (judged, one, latest)) n (pf, pu, df, du)"
    " CROSS JOIN LATERAL (SELECT CASE WHEN n.du IS NULL OR n.pf > n.du THEN true"
    "  WHEN n.pu IS NULL OR n.df > n.pu THEN false END) p (present))"
)
"""The place of a branch after a delivered push (hub migration `20270101060000_core_branch_place`) in every row of the
repository's name, listed now or not: a repository listed again knows what moved in between.

The row keeps the last push and the last deletion apart, each with two bounds (hub migration
`20270102005500_core_branch_place_bounds`): `_from`, the newest time GitHub named for one, and `_until`, the latest time
one can have happened, for a delivery without GitHub's time the time the hub received it - never the time it is relayed,
which a write made in between would lose against. Every delivery only moves its bounds up, so the row is the same in
whatever order the deliveries come. `present` follows from them: true once a push is later than every deletion can have
been, false the other way round, and null while neither is proven, as for a push and a deletion of the same second (hub
migration `20270101150500_core_branch_place_unknown`). A task's write from before `deleted_until` proves nothing
(`device_writer._GONE`), and no push takes one away (Review 2 of #5282).

`at` and `pushed_at` stay what a hub of before reads: when the newest delivery was received, and GitHub's time of what
`present` says, or the latest time of all while it says nothing. That hub writes them without the bounds, so `judged_at`
repeats `at`: where the two differ, the bounds are taken anew from that hub's row, a null `present` as both of them at
the later of its two times."""


def _place(ref: object) -> str | None:
    """The branch of a push as its place names it: up to `BRANCH_MAX` characters, as an operation and the route that
    asks for it count them (`agent_hub.pulls.device_writer.BRANCH_MAX`, hub migration
    `20270102001800_core_branch_place_characters`). Everything else of the hand-off counts bytes (`_text`), as its
    tables do. None for a tag and for a name the hub cannot keep."""
    if not isinstance(ref, str) or not ref.startswith("refs/heads/") or not _storable(ref):
        return None
    name = ref[11:]
    return name if 1 <= len(name) <= BRANCH_MAX else None


def _pushed_at(payload: Mapping[str, Any]) -> datetime | None:
    """GitHub's time of the newest push of the repository: a push names it in seconds, every other event as text."""
    seconds = _int(_obj(payload.get("repository")).get("pushed_at"), SECONDS_MAX)
    return None if seconds is None else datetime.fromtimestamp(seconds, UTC)


def signs(
    connection: Any, event: str, payload: Mapping[str, Any], now: datetime, *, received: datetime | None = None
) -> tuple[UUID, ...]:
    """The signs a delivery gives of the default branch's ancestry the merge owner's proofs rest on (ADR-695 addendum of
    2026-12-30, `heads.doubted`), for every listed core repository it names, before anything else of the delivery and
    whatever its event: a delivery whose repository has another GitHub ID than the hub keeps (a push that names none
    too), and a push of a branch that is no plain forward push (forced, deleted, created), which counts where the branch
    is the default branch. A tag push or an event the reader does not take still compares the ID. A delivery of a check
    or of a pull request, which take the lock of its head (`write_check`, `write_pull`), takes it first (`lock_head`),
    as the reader does before it writes the repository's row. A push or a deletion also keeps whether its branch is
    there (`PLACE`), here because no error of the hand-off may lose it; `received` is when the hub received it, `now`
    without one. The repositories the delivery counts against, for `Reads.doubted`."""
    from agent_hub.automerge import heads  # noqa: PLC0415 - auto-merge imports the pulls area

    full_name = repo_of(payload)
    github_id = _int(_obj(payload.get("repository")).get("id"), GITHUB_ID_MAX)
    if full_name is None or (github_id is None and event != "push"):
        return ()
    placed = _place(payload.get("ref")) if event == "push" else None
    branch = _text(placed, BRANCH_MAX)
    after, before = _sha(payload.get("after")), _sha(payload.get("before"))
    forward = event != "push" or (payload.get("forced") is False and before is not None and after is not None)
    head_sha = None
    found: list[UUID] = []
    if event in ("check_run", "check_suite", "status"):
        check = check_of(event, payload)
        head_sha = None if check is None else check.head_sha
    elif event == "pull_request":
        fields = pull_fields(payload)
        head_sha = None if fields is None else fields["head_sha"]
    for repo in listed_repos(connection, full_name):
        if head_sha is not None:
            lock_head(connection, repo.id, head_sha)
        if heads.doubted(connection, repo.id, branch=branch, plain=forward, github_id=github_id, now=now):
            found.append(repo.id)
    if placed is not None:
        place = {"full_name": full_name, "name": placed, "present": payload.get("deleted") is not True}
        connection.execute(PLACE, {**place, "received": received or now, "pushed": _pushed_at(payload)})
    return tuple(found)


def _not_current(hand: Hand, pulls: Sequence[Mapping[str, Any]], *, outdated: bool) -> None:
    """The merge state of `pulls`, locked and current until now, is not current any more: what `store_pull` with `read`
    False writes for one of them, in at most two statements for all. A route that links or closes a task waits for
    these rows (`agent_hub.pulls.locks`), so the time they are held must not grow by several statements with each pull
    request, and each row is written once: `changed_at` moves to the time of the push, with `outdated` beyond the row's
    newest time as `OUTDATED` moves it."""
    connection, repo = hand.connection, hand.repo
    numbers = [old["number"] for old in pulls]
    found = [derived(_facts({**old, "mergeable_current": False}), repo) for old in pulls]
    columns = [[row[name] for row in found] for name in DERIVED]
    connection.execute(NOT_CURRENT, (hand.now, TICK if outdated else timedelta(0), numbers, *columns, repo.id))
    moved = [
        (new_id(hand.now), old["number"], derive.change_value(old["class"]), derive.change_value(row["class"]))
        for old, row in zip(pulls, found, strict=True)
        if old["class"] != row["class"]
    ]
    if moved:
        changes = [list(column) for column in zip(*moved, strict=True)]
        connection.execute(CLASS_CHANGES, (repo.org_id, repo.id, hand.now, hand.seq, *changes))


def _pushed_branch(payload: Mapping[str, Any]) -> str | None:
    """The branch a push names; None for a tag and for a name the tables do not take."""
    ref = payload.get("ref")
    return _text(ref[11:], BRANCH_MAX) if isinstance(ref, str) and ref.startswith("refs/heads/") else None


UNLISTED = "SELECT id, org_id FROM hub.core_repo WHERE full_name = %s AND id <> ALL(%s::uuid[]) ORDER BY id"
"""The kept rows of a repository's name beside those a push was handed to: of a repository that is not listed now."""


def _move_unlisted(
    connection: Any, full_name: str, payload: Mapping[str, Any], now: datetime, handed: Collection[UUID]
) -> None:
    """Number the push for the rows of a repository that is not listed now (`UNLISTED`), as `PLACE` keeps its branch's
    place there: a read that asked GitHub before the repository left the list may write its answer once it is listed
    again, and only the number then tells that the branch moved in between (`agent_hub.pulls.moves`). Listing and
    unlisting move no branch and give none."""
    branch = _pushed_branch(payload)
    if branch is None:
        return
    for repo_id, org_id in connection.execute(UNLISTED, (full_name, list(handed))).fetchall():
        locks.lock_heads(connection, repo_id)
        moves.move(connection, repo_id, org_id, branch, now)


def _push(hand: Hand) -> list[Read]:
    connection, repo = hand.connection, hand.repo
    branch, after = _pushed_branch(hand.payload), _sha(hand.payload.get("after"))
    if branch is None:
        return []  # its signs are kept before (`signs`)
    before = _sha(hand.payload.get("before"))
    reads: list[Read] = []
    locks.lock_heads(connection, repo.id)
    moves.move(connection, repo.id, repo.org_id, branch, hand.now)  # a read under way notices it, whatever its base
    if branch in repo.branches:
        plain = hand.payload.get("forced") is False and after is not None
        chain = {"after": after, "before": before, "plain": plain, "now": hand.now, "repo": repo.id, "name": branch}
        connection.execute(LINEAR, chain)
        if after is not None:
            red_heads.pushed(connection, repo.id, branch, after, before=before if plain else None, now=hand.now)
            # only a push that starts where the stored head is (or a branch without one) moves it: a late delivery
            # of an older push never sets the head back; any other case is left to the queued read of the branch
            ci, counts = branch_ci(connection, repo.id, after)
            connection.execute(
                "UPDATE hub.core_branch SET head_sha = %s, ci = %s, ci_counts = %s, read_at = %s WHERE repo_id = %s"
                " AND name = %s AND unlisted_at IS NULL AND head_sha IS DISTINCT FROM %s"
                " AND (head_sha IS NULL OR head_sha = %s)",
                (after, ci, Jsonb(counts), hand.now, repo.id, branch, after, before),
            )
        hand.branches.append(repo.id)
        reads.append(Read(Key.branch_of(repo.id, branch), "push"))
    judged = light.platform_runs(repo_of(hand.payload) or "")
    # the merge state and the definition are those of the base's tip, whether the hub lists the base or not
    into = _pulls(connection, repo, "base = %s AND state = 'open'", (branch,))
    current = [old for old in into if old["mergeable_current"]]
    if current:
        _not_current(hand, current, outdated=judged)
    others = [old["number"] for old in into if not old["mergeable_current"]]
    if judged and others:  # nothing changed in these, but the definition of the checks may have (module docstring)
        _outdate(hand, others)
    reads.extend(Read(Key.pull(repo.id, old["number"]), "base_moved") for old in into)
    rows = connection.execute(
        "SELECT number FROM hub.core_pull WHERE repo_id = %s AND head = %s AND state = 'open' ORDER BY number",
        (repo.id, branch),
    ).fetchall()
    reads.extend(Read(Key.pull(repo.id, int(row[0])), "push") for row in rows)
    return reads


HANDLERS: dict[str, Handler] = {
    "pull_request": _pull_request,
    "pull_request_review": _review,
    "pull_request_review_comment": _review,
    "issue_comment": _comment,
    "issues": _issues,
    "check_run": _check,
    "check_suite": _check,
    "status": _check,
    "push": _push,
}
"""The events handed to the reader (module docstring); `workflow_run` and `ping` are not."""
MOVING = ("opened", "closed", "reopened")
"""The actions of a `pull_request` delivery that change whether it is open (`Reads.moved`)."""


def _titled(payload: Mapping[str, Any]) -> bool:
    """Whether a `pull_request` delivery changed the title to one with a task's prefix: it may tie a link of that task
    to the pull request (`tasks.link_title`, `held.TIE`)."""
    if payload.get("action") != "edited" or "title" not in _obj(payload.get("changes")):
        return False
    title = _obj(payload.get("pull_request")).get("title")
    return isinstance(title, str) and tasks.TITLE_RE.match(title) is not None


def _outside_checks(
    connection: Any, event: str, payload: Mapping[str, Any], full_name: str
) -> list[outside_checks.Row]:
    """The pull requests outside the core repositories for whose head a `check_run` or `status` delivery names the first
    check (`outside_checks.named`), of the organizations whose installation reaches the repository; none for a display
    of the hub's own App, which is no check."""
    if event not in outside_checks.EVENTS or _own(event, _obj(payload.get(event))):
        return []
    check = check_of(event, payload)
    if check is None:
        return []
    return outside_checks.named(connection, linked.delivery_orgs(connection, full_name), full_name, check.head_sha)


def hand_off(
    connection: Any,
    event: str,
    payload: Mapping[str, Any],
    seq: int,
    now: datetime,
    *,
    count_contained: bool = False,
    effects: Effects | None = None,
    unread: list[told.Key] | None = None,
    branches: list[UUID] | None = None,
    titled: list[int] | None = None,
    checked: list[outside_checks.Row] | None = None,
) -> list[Read]:
    """Write what the delivery `seq` of `event` carries for every listed core repository it names, and for a
    `pull_request` the state of the linked pull request of any repository (`linked.from_delivery`), in the caller's
    transaction; the reads to queue after the commit (module docstring). `count_contained` as of `write_pull`.
    `effects` takes the `pr_watch` frame of every linked pull request's link whose cause of a failed read the delivery
    cleared (`linked.cause_frames`) and the frame of the rows of measuring runs that need a person (`write_pull`), sent
    after the commit; `unread` the pull requests of `Reads.unread`, `branches` the repositories of `Reads.branches`,
    `titled` the pull requests the delivery's title tied to a task, whatever its action (`write_pull`), and `checked`
    the rows of `Reads.checked`, looked for only where no organization lists the repository."""
    handler = HANDLERS.get(event)
    full_name = repo_of(payload)
    if handler is None or full_name is None:
        return []
    reads: list[Read] = []
    alone: list[told.Key] = [] if unread is None else unread
    moved: list[UUID] = [] if branches is None else branches
    tied: list[int] = [] if titled is None else titled
    repos = listed_repos(connection, full_name)
    for repo in repos:
        hand = Hand(connection, repo, event, payload, seq, now, count_contained, alone, moved, tied, effects)
        reads.extend(handler(hand))
    if event == "push":
        _move_unlisted(connection, full_name, payload, now, [repo.id for repo in repos])
    if checked is not None and not repos:
        checked.extend(_outside_checks(connection, event, payload, full_name))
    if event == "pull_request":
        # the state of a linked pull request of any repository the installation reaches (ADR-1316 D-2), written only for
        # the organizations whose installation reaches it (the delivery's); after the listed repository's pull request,
        # so the naming rows come after its claim lock, as in an involvement report (`linked`, "Locks")
        cleared: list[linked.Link] = []
        orgs = linked.delivery_orgs(connection, full_name)
        linked.from_delivery(connection, orgs, full_name, payload, now, causes=cleared)
        if effects is not None and cleared:
            linked.cause_frames(connection, effects, cleared, now)
    return reads


class Reads(list[Read]):
    """The reads a hand-off asks for, with the live frames it queued (`frames`, the `effects` of `hand_off`), the pull
    requests that changed without a read of GitHub (`unread`: a check of the head ended and the CI state stayed), the
    repositories of which a listed branch got a push, a result of a check or a merged pull request (`branches`,
    `agent_hub.pulls.redbranch`) and the core repositories the delivery is a sign against (`doubted`, `signs`);
    `enqueue` sends and announces them after the commit, with the reads. `moved`: the delivery opened, closed or
    reopened a pull request (`MOVING`), listed or named by a link alone, or gave it a title that names a task
    (`_titled`), or any delivery tied one to a task by a title the hub had missed (`write_pull`), so the stored states
    of its links are worked out again at once. `checked`: the rows of pull requests outside the core repositories for
    whose head it names the first check (`outside_checks`)."""

    def __init__(
        self,
        reads: Sequence[Read] = (),
        frames: Effects | None = None,
        unread: Sequence[told.Key] = (),
        branches: Sequence[UUID] = (),
        doubted: Sequence[UUID] = (),
        *,
        moved: bool = False,
        checked: Sequence[outside_checks.Row] = (),
    ) -> None:
        super().__init__(reads)
        self.frames = Effects() if frames is None else frames
        self.unread = tuple(unread)
        self.branches = tuple(branches)
        self.doubted = tuple(doubted)
        self.moved = moved
        self.checked = tuple(checked)


def hand_off_safely(
    connection: Any,
    event: str,
    payload: Mapping[str, Any],
    seq: int,
    now: datetime,
    *,
    count_contained: bool = False,
    received: datetime | None = None,
) -> list[Read]:
    """`hand_off` in a savepoint: any error rolls back the hand-off only, is logged and counted (module docstring). The
    reads carry the hand-off's live frames (`Reads`), which `enqueue` sends after the caller's commit; a rolled back
    hand-off carries none. The delivery's signs (`signs`) come first in a savepoint of their own, which an error of the
    hand-off does not roll back; an error of theirs fails the caller's step, so no sign is lost.
    `received`: when the hub received the delivery (`signs`)."""
    with connection.transaction():
        doubted = signs(connection, event, payload, now, received=received)
    try:
        with connection.transaction():
            frames = Effects()
            unread: list[told.Key] = []
            branches: list[UUID] = []
            titled: list[int] = []
            checked: list[outside_checks.Row] = []
            reads = hand_off(
                connection,
                event,
                payload,
                seq,
                now,
                count_contained=count_contained,
                effects=frames,
                unread=unread,
                branches=branches,
                titled=titled,
                checked=checked,
            )
        named = event == "pull_request" and (payload.get("action") in MOVING or _titled(payload))
        moved = named or bool(titled)
        return Reads(reads, frames, unread, branches, doubted, moved=moved, checked=checked)
    except Exception as exc:  # whatever fails, the delivery is stored all the same
        LOG.warning(
            "pulls.handoff event=%s seq=%d failed (%s); the reconciliation reads it", event, seq, type(exc).__name__
        )
        _count_failure(connection, event, now)
        return Reads(doubted=doubted)


def _count_failure(connection: Any, event: str, now: datetime) -> None:
    """Count a failed hand-off for the monitoring textfile (`webhooks.store.HANDOFF_FAILED`), in a savepoint of its own:
    a count that fails is logged and never fails the delivery."""
    try:
        with connection.transaction():
            store.count(connection, store.HANDOFF_FAILED, event, now)
    except psycopg.Error as exc:
        LOG.warning("pulls.handoff event=%s not counted (%s)", event, type(exc).__name__)


class CheckThrottle:
    """At most one throttled read per key and `every` seconds: a read asked for within that time is delayed to the end
    of it, and one asked for while such a delayed read waits is that same read (the queue coalesces it)."""

    def __init__(self, every: float = CHECK_EVERY) -> None:
        self.every = every
        self._lock = threading.Lock()
        self._at: dict[Key, float] = {}

    def delay(self, key: Key, now: float) -> float:
        """The delay of a throttled read of `key` asked for at `now`."""
        with self._lock:
            for known in [known for known, at in self._at.items() if at + self.every <= now]:
                del self._at[known]
            at = self._at.get(key)
            if at is not None and at >= now:
                return at - now
            due = now if at is None else at + self.every
            self._at[key] = due
            return due - now


THROTTLE = CheckThrottle()
"""The throttle of the hub process's check reads."""


TOLD_REASONS = frozenset({"pull_request", "review", "comment", "check", "push"})
"""The reasons of a pull request's read that name a change of its own (`queue.REASONS`). A push to its base
(`base_moved`) changed the merge state of every pull request of the base, so none of them comes first."""


def enqueue(
    reads: Sequence[Read],
    queue: DirtyQueue | None = None,
    throttle: CheckThrottle | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Put `reads` into the dirty queue (`QUEUE` unless one is given) after the commit; the number the queue took (a
    full queue refuses new keys, the reconciliation reads them). Then the live frames the hand-off queued with them
    (`Reads.frames`) are sent, and the job `pulls.ready` learns which pull requests changed, at once also where the
    read is throttled or none is needed (`Reads.unread`, `agent_hub.pulls.told`). A pull request the delivery closed
    lets the hub decide the waiting links of its repository again at once (`Read.closed`, `hubdecide.again`), and one it
    opened or ended, or a title tied to a task, lets the stored states of the links follow at once (`Reads.moved`,
    `contexts.linkstates.wake_moved`), and the holds outside the core repositories (`outside_hold.wake`). By which
    level Review 2 follows the merge is stored anew of a pull request whose own delivery it was, and of those of a
    repository the delivery is a sign against (`agent_hub.automerge.asked`). A pull request outside the core
    repositories that got its first check is brought up to date at once (`Reads.checked`, `outside_checks.tell`)."""
    target = QUEUE if queue is None else queue
    limiter = THROTTLE if throttle is None else throttle
    taken = 0
    for read in reads:
        delay = limiter.delay(read.key, clock()) if read.throttled else 0.0
        taken += target.enqueue(read.key, read.reason, delay=delay)
    unread: tuple[told.Key, ...] = ()
    if isinstance(reads, Reads):
        reads.frames.flush()
        unread = reads.unread
        red_told.announce(reads.branches)
        asked.repos(reads.doubted)
        outside_checks.tell(reads.checked)
    asked.pulls((read.key.repo_id, read.key.number) for read in reads if read.reason == "pull_request")
    for read in reads:
        if read.readied is not None:  # before the announcement: the build it begins finds the note
            told.TOLD.readied((read.key.repo_id, read.key.number), *read.readied)
    if unread or any(read.key.kind == "pull" for read in reads):
        told.announce(
            (
                *unread,
                *(
                    (read.key.repo_id, read.key.number)
                    for read in reads
                    if read.key.kind == "pull" and read.reason in TOLD_REASONS
                ),
            )
        )
    closed = {read.key.repo_id for read in reads if read.closed}
    if closed:
        from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the pulls area

        for repo in sorted(closed, key=str):  # a later pull request that waited for the closed one is decided at once
            hubdecide.again(repo=repo)
    if isinstance(reads, Reads) and reads.moved:
        from agent_hub.contexts import linkstates  # noqa: PLC0415 - the contexts area imports the pulls area

        linkstates.wake_moved()
        outside_hold.wake()  # a title may tie a link set `off` to its pull request: it holds no other one any more
    return taken
