"""The checks of a commit as a consumer on the hub reads them from the mirror (ADR-2032 S4, rules E-93 and E-94).

`head_checks(connection, repository_id, head_sha, now, enabled=...)` answers one `HeadChecks` in four statements, each
by a primary key or the index of one commit: the projector's state (`POSITION`), the commit's check runs (`RUNS`), its
statuses (`STATUSES`) and its workflow runs (`WORKFLOW_RUNS`), each list newest first with whether a row has an open
reason in `hub.gh_sync_reason`. The rows are what the hub's readers read of a head today: the check runs with their name,
App, suite, status and conclusion, the statuses with their context, state and the account that posted them, the
workflow runs with their file, check suite, status, conclusion and the pull requests they name.

**The state** (`state`) is GitHub's rollup as the pull reader computes it (`agent_hub.pulls.derive.rollup`): the newest
run of each App and name (the highest run ID) and the newest status of each context, a run's result its conclusion and
none before it completed, a status's its state and none while `pending`. It is `success`, `failure` or `pending` only
while the facts are current, and `unknown` with its `reasons` otherwise, the lists then empty:

- `switch_off`: the switches `github_mirror` and `github_mirror_checks_model` are not both on (`enabled`, `enabled_in`);
- `rebuilding`: a rebuild of the mirror is requested, clears or replays (`agent_hub.ghmirror.rebuild`);
- `projector_behind`: a stored delivery waits for the projector longer than `LAG_SECONDS`;
- `not_held`: no check run and no status of that commit was delivered;
- `unsettled`: a counted run or status has an open reason (a tie, a refused time, a failed delivery);
- `too_many`: the commit has more than `MAX_ROWS` runs or statuses.

Missing or outdated data never counts as green: a gate takes only `success`, and `unknown` blocks like `pending`
(E-93). `as_of` is GitHub's newest time among the counted runs and statuses, None without one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL
from agent_hub.pulls import derive

LAG_SECONDS = 10.0
"""How long a stored delivery may wait for the projector before the mirror is not current (plan section 5.1,
signal 2)."""
MAX_ROWS = 1_000
"""The runs and the statuses of one commit read at most; a commit with more is `unknown` (`too_many`)."""
UNKNOWN = "unknown"
_OPEN = (
    "EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = '{kind}' AND s.object_id = {alias}.id"
    " AND s.closed_at IS NULL)"
)
POSITION = (
    "SELECT p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL,"
    " (SELECT r.received_at FROM hub.github_delivery_raw r WHERE r.seq > p.seq ORDER BY r.seq LIMIT 1)"
    " FROM hub.gh_position p WHERE p.name = 'projector'"
)
RUNS = (
    "SELECT r.id, r.app_id, r.app_slug, r.name, r.suite_id, r.status, r.conclusion, r.as_of, "
    + _OPEN.format(kind="check_run", alias="r")
    + " FROM hub.gh_check_run r WHERE r.repository_id = %s AND r.head_sha = %s ORDER BY r.id DESC LIMIT %s"
)
STATUSES = (
    "SELECT t.id, t.context, t.state, t.creator_login, t.as_of, "
    + _OPEN.format(kind="status", alias="t")
    + " FROM hub.gh_status t WHERE t.repository_id = %s AND t.sha = %s ORDER BY t.id DESC LIMIT %s"
)
WORKFLOW_RUNS = (
    "SELECT w.id, w.attempt, w.workflow_file, w.check_suite_id, w.status, w.conclusion, w.pull_numbers, w.created_at"
    " FROM hub.gh_workflow_run w WHERE w.repository_id = %s AND w.head_sha = %s ORDER BY w.id DESC LIMIT %s"
)
STATEMENTS = (POSITION, RUNS, STATUSES, WORKFLOW_RUNS)
"""`tests/platform/hub/ghmirror/test_checks_timing.py` times each."""


class Run(NamedTuple):
    """A check run of the commit."""

    id: int
    app_id: int | None
    app_slug: str | None
    name: str
    suite_id: int | None
    status: str
    conclusion: str | None


class Status(NamedTuple):
    """A commit status of the commit."""

    id: int
    context: str
    state: str
    creator_login: str | None


class WorkflowRun(NamedTuple):
    """A workflow run of the commit at its newest attempt."""

    id: int
    attempt: int
    workflow_file: str | None
    check_suite_id: int | None
    status: str
    conclusion: str | None
    pull_numbers: tuple[int, ...]
    created_at: datetime | None


@dataclass(frozen=True)
class HeadChecks:
    """The checks of one commit (module docstring); the lists newest first, all of them."""

    state: str
    """`success`, `failure`, `pending` or `unknown`."""
    as_of: datetime | None = None
    counts: dict[str, int] = field(default_factory=dict)
    """The counted runs and statuses per result, as `hub.core_pull.ci_counts` names them."""
    reasons: tuple[str, ...] = ()
    """Why the state is `unknown`; empty otherwise."""
    runs: tuple[Run, ...] = ()
    statuses: tuple[Status, ...] = ()
    workflow_runs: tuple[WorkflowRun, ...] = ()


def enabled_in(features: Any) -> bool:
    """Whether the switches of the mirror and of its checks are both on in a hub configuration's features."""
    return bool(features.enabled(GITHUB_MIRROR) and features.enabled(GITHUB_MIRROR_CHECKS_MODEL))


def head_checks(connection: Any, repository_id: int, head_sha: str, now: datetime, *, enabled: bool) -> HeadChecks:
    """The checks of the commit `head_sha` of GitHub's repository `repository_id` at `now` (module docstring)."""
    sha = head_sha.lower()
    rebuilding, waiting = connection.execute(POSITION).fetchone()  # the projector's row is seeded by the migration
    runs = connection.execute(RUNS, (repository_id, sha, MAX_ROWS + 1)).fetchall()
    statuses = connection.execute(STATUSES, (repository_id, sha, MAX_ROWS + 1)).fetchall()
    newest_runs: dict[tuple[Any, str], Any] = {}
    for row in runs:  # newest first: the first run of an App and a name is its newest
        newest_runs.setdefault((row[1], row[3]), row)
    newest_statuses: dict[str, Any] = {}
    for row in statuses:
        newest_statuses.setdefault(row[1], row)
    results = [row[6] if row[5] == "completed" else None for row in newest_runs.values()]
    results += [None if row[2] == "pending" else row[2] for row in newest_statuses.values()]
    state, counts = derive.rollup(results)
    times = [row[7] for row in newest_runs.values()] + [row[4] for row in newest_statuses.values()]
    unsettled = any(row[8] for row in newest_runs.values()) or any(row[5] for row in newest_statuses.values())
    reasons = [
        reason
        for reason, holds in (
            ("switch_off", not enabled),
            ("rebuilding", bool(rebuilding)),
            ("projector_behind", waiting is not None and now - waiting > timedelta(seconds=LAG_SECONDS)),
            ("not_held", not runs and not statuses),
            ("unsettled", unsettled),
            ("too_many", len(runs) > MAX_ROWS or len(statuses) > MAX_ROWS),
        )
        if holds
    ]
    as_of = max(times) if times else None
    if reasons or state not in ("success", "failure", "pending"):
        return HeadChecks(UNKNOWN, as_of, counts, tuple(reasons) or ("not_held",))
    flows = connection.execute(WORKFLOW_RUNS, (repository_id, sha, MAX_ROWS)).fetchall()
    return HeadChecks(
        state,
        as_of,
        counts,
        (),
        tuple(Run(*row[:7]) for row in runs),
        tuple(Status(*row[:4]) for row in statuses),
        tuple(WorkflowRun(*row[:6], tuple(row[6]), row[7]) for row in flows),
    )
