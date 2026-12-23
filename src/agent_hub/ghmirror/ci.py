"""The CI state of a commit as a consumer on the hub reads it from the mirror (ADR-2032 S4, rules E-93 and E-94).

`head_ci(connection, repository_id, head_sha, now, enabled=...)` answers one `HeadCi` in one statement (`HEAD_CI`, by
the primary keys of `hub.gh_position` and `hub.gh_ci_head`, and the next stored delivery by the primary key of
`hub.github_delivery_raw`). Its `state` is `success`, `failure` or `pending` only while the fact is current, and
`unknown` with its `reasons` otherwise:

- `switch_off`: the caller's switches `github_mirror` and `github_mirror_checks_model` are not both on (`enabled`),
  so the projector does not keep the rows current;
- `rebuilding`: a rebuild of the mirror is requested, clears or replays (`agent_hub.ghmirror.rebuild`);
- `projector_behind`: a stored delivery waits for the projector longer than `LAG_SECONDS`;
- `not_held`: no check run and no status of that commit was delivered;
- `unsettled`: a counted run or status has an open reason in `hub.gh_sync_reason` (a tie, a refused time, a failed
  delivery).

Missing or outdated data never counts as green: a consumer that gates a merge or Ready takes only `success`, and
`unknown` blocks like `pending` (E-93). `as_of` is GitHub's newest time among the counted runs and statuses, None
without a row. The state itself is derived at projection (`agent_hub.ghmirror.checkstore`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL

LAG_SECONDS = 10.0
"""How long a stored delivery may wait for the projector before the mirror is not current (plan section 5.1,
signal 2)."""
UNKNOWN = "unknown"
HEAD_CI = (
    "SELECT h.ci, h.ci_counts, h.as_of, h.unsettled,"
    " p.replay_until IS NOT NULL OR p.clearing OR p.rebuild_requested_at IS NOT NULL,"
    " (SELECT r.received_at FROM hub.github_delivery_raw r WHERE r.seq > p.seq ORDER BY r.seq LIMIT 1)"
    " FROM hub.gh_position p LEFT JOIN hub.gh_ci_head h ON h.repository_id = %s AND h.head_sha = %s"
    " WHERE p.name = 'projector'"
)
STATEMENTS = (HEAD_CI,)
"""`tests/platform/hub/ghmirror/test_checks_timing.py` times it."""


@dataclass(frozen=True)
class HeadCi:
    """The CI state of one commit (module docstring)."""

    state: str
    """`success`, `failure`, `pending` or `unknown`."""
    as_of: datetime | None
    counts: dict[str, int] = field(default_factory=dict)
    """The counted runs and statuses per result, as `hub.core_pull.ci_counts` names them."""
    reasons: tuple[str, ...] = ()
    """Why the state is `unknown`; empty otherwise."""


def enabled(features: Any) -> bool:
    """Whether the switches of the mirror and of its checks are both on in a hub configuration's features."""
    return bool(features.enabled(GITHUB_MIRROR) and features.enabled(GITHUB_MIRROR_CHECKS_MODEL))


def head_ci(connection: Any, repository_id: int, head_sha: str, now: datetime, *, enabled: bool) -> HeadCi:
    """The CI state of the commit `head_sha` of GitHub's repository `repository_id` at `now` (module docstring)."""
    ci, counts, as_of, unsettled, rebuilding, waiting = connection.execute(
        HEAD_CI, (repository_id, head_sha.lower())
    ).fetchone()  # the projector's row is seeded by the migration
    reasons = []
    if not enabled:
        reasons.append("switch_off")
    if rebuilding:
        reasons.append("rebuilding")
    if waiting is not None and now - waiting > timedelta(seconds=LAG_SECONDS):
        reasons.append("projector_behind")
    if ci is None:
        reasons.append("not_held")
    elif unsettled:
        reasons.append("unsettled")
    held = {str(name): int(count) for name, count in (counts or {}).items()}
    if reasons or ci not in ("success", "failure", "pending"):
        return HeadCi(UNKNOWN, as_of, held, tuple(reasons) or ("not_held",))
    return HeadCi(str(ci), as_of, held)
