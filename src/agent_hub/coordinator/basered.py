"""The red checks of a head beside the same checks at the tip of its base branch (`machine.Facts.base_checks`).

`read` answers from the rows the hub keeps by GitHub's deliveries (`hub.core_check`, `hub.core_branch`): one statement
through the unique keys `(repo_id, name)` and `(repo_id, head_sha, kind, workflow, name)`, and no read of GitHub. It
reads the checks of each of the two commits once and pairs them here: paired in the statement, each red check of the
head read every check of the tip again, 105 ms for 300 beside 900. A check is the same one by its kind and its name; its
workflow counts only where both rows name one, since a delivery may leave it empty until the reader names it. At the tip
only a real failure is red: a cancelled run, one that goes on and a missing one are no result (`OPEN`), so nothing is
called the base's failure that the base did not show.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from agent_hub.automerge.rules import checks, migrations, policy
from agent_hub.prflow.facts import DETAILS, HELPERS

RED, OPEN, GREEN = "red", "open", "green"
FAILED = ("failure", "timed_out", "startup_failure", "action_required")
"""The conclusions of a check run at the tip that say the base is red."""
_SQL = (
    "WITH own AS MATERIALIZED (SELECT c.kind, c.workflow, c.name FROM hub.core_check c"
    " WHERE c.repo_id = %(repo)s AND c.head_sha = %(head)s AND c.name <> ALL(%(ignored)s)"
    " AND ((c.kind = 'check_run' AND c.status = 'completed' AND c.conclusion IS NOT NULL"
    " AND c.conclusion <> ALL(%(good)s)) OR (c.kind = 'status' AND c.conclusion = ANY(%(bad)s))))"
    " SELECT false AS tip, o.kind, o.workflow, o.name, false AS red, false AS green FROM own o"
    " UNION ALL SELECT true, x.kind, x.workflow, x.name,"
    " coalesce(CASE WHEN x.kind = 'status' THEN x.conclusion = ANY(%(bad)s)"
    " ELSE x.status = 'completed' AND x.conclusion = ANY(%(failed)s) END, false),"
    " coalesce(CASE WHEN x.kind = 'status' THEN x.conclusion = 'success'"
    " ELSE x.status = 'completed' AND x.conclusion = ANY(%(good)s) END, false)"
    " FROM hub.core_branch b JOIN hub.core_check x ON x.repo_id = b.repo_id AND x.head_sha = b.head_sha"
    " WHERE b.repo_id = %(repo)s AND b.name = %(base)s AND b.unlisted_at IS NULL AND EXISTS (SELECT 1 FROM own)"
    " ORDER BY name, kind, workflow"
)
"""Every red check run and status of the head, and with one of them every check of the tip of the base (`tip`) with
whether it is red or green there."""


def read(
    connection: Any, repo_id: UUID, head: str, base: str, kept: Mapping[str, Any] | None
) -> tuple[tuple[str, str], ...]:
    """The red checks of the head, each with its state at the tip of the base (`RED`, `OPEN`, `GREEN`; a check with a
    red and a green row there is `OPEN`); `kept` the usable facts of a red head, none without them. The verdicts on
    A38, the hub's own statuses, the rows of the heavy runs, the judgement of the migrations and the helper jobs are no
    checks here: none of them makes the light checks of a head red (`agent_hub.automerge.hubfacts`)."""
    if kept is None:
        return ()
    details = kept.get(DETAILS)
    helpers = details.get(HELPERS) or () if isinstance(details, Mapping) else ()
    hub = checks.HUB_STATUSES | {checks.HEAVY_ROWS, migrations.MIGRATIONS}
    ignored = policy.own_verdicts(base) | hub | {str(name) for name in helpers}
    params = {
        "repo": repo_id,
        "head": head,
        "base": base,
        "ignored": sorted(ignored),
        "good": sorted(checks.GOOD_CONCLUSIONS),
        "bad": sorted(checks.BAD_STATUSES),
        "failed": list(FAILED),
    }
    own: list[tuple[str, str, str]] = []
    tips: dict[tuple[str, str], list[tuple[str, bool, bool]]] = {}
    for tip, kind, workflow, name, red, green in connection.execute(_SQL, params).fetchall():
        if tip:
            tips.setdefault((str(kind), str(name)), []).append((str(workflow), bool(red), bool(green)))
        else:
            own.append((str(kind), str(workflow), str(name)))
    return tuple((name, _at_tip(workflow, tips.get((kind, name), []))) for kind, workflow, name in own)


def _at_tip(workflow: str, rows: list[tuple[str, bool, bool]]) -> str:
    """The state at the tip of a check of the workflow `workflow`, from the `rows` of its kind and name there."""
    same = [(red, green) for other, red, green in rows if other == workflow or "" in (other, workflow)]
    red, green = any(found[0] for found in same), any(found[1] for found in same)
    return OPEN if red == green else RED if red else GREEN
