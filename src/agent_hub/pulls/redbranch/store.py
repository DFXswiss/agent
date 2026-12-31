"""The rows of the red branches (ADR-4679): the state of a listed branch, its red phases and their causes.

- `step` judges one branch (`rules.judge`) in the caller's transaction and writes what changed: its state on
  `hub.core_branch`, the kinds of cause of its head, and the red phase - opened, its causes begun and ended, closed.
  The same facts judged twice write nothing. Every opening, change of the causes and closing is one audit row
  `branch.red` with its reason.
- `close_unlisted` ends the red phases of branches the hub no longer follows.
- `lights` and `episodes` read what is stored; a request computes nothing. `episodes` is how another part of the hub
  gets the open red phases with their causes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.github_access import IN_EFFECT
from agent_hub.pulls import owner
from agent_hub.pulls.derive import ROLLUP_KINDS
from agent_hub.pulls.lists import BRANCHES as LIST_BRANCHES
from agent_hub.pulls.redbranch import origin, rules
from agent_hub.pulls.sync import new_id

AUDIT_ACTION = "branch.red"
ENTRIES_MAX = 20
"""The rows of the lists a cause names; it counts all of them."""

_FOLLOWED = "r.unlisted_at IS NULL AND b.unlisted_at IS NULL AND b.head_sha IS NOT NULL AND " + IN_EFFECT
FOLLOWED = (
    "SELECT b.id FROM hub.core_repo r JOIN hub.core_branch b ON b.repo_id = r.id WHERE " + _FOLLOWED + " AND"
    " (%(repos)s::uuid[] IS NULL OR r.id = ANY(%(repos)s::uuid[])) ORDER BY r.listed_at, r.id, b.name"
)
"""The branches the hub judges: every listed one of a listed repository in effect."""
LOCK: LiteralString = (
    "SELECT b.id, b.org_id, b.repo_id, b.name, b.head_sha, b.light_state, r.full_name, r.github_id"
    " FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id WHERE b.id = %s AND b.head_sha IS NOT NULL"
    " FOR NO KEY UPDATE OF b SKIP LOCKED"
)
"""One branch for its judgement. A delivery that writes it at this moment is not waited for: it announces the branch."""
CHECKS: LiteralString = (
    "SELECT kind, workflow, name, github_id, conclusion, COALESCE(completed_at, updated_at) FROM hub.core_check"
    " WHERE repo_id = %s AND head_sha = %s AND kind = ANY(%s::text[])"
)
RUNNING: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.gh_workflow_run w WHERE w.repository_id = %(github)s AND w.head_sha = %(head)s"
    " AND w.status <> 'completed' AND NOT EXISTS (SELECT 1 FROM hub.gh_workflow_run n WHERE n.id = w.id"
    " AND n.attempt > w.attempt))"
)
"""Whether a workflow run of the head has not ended: between two of its jobs no check says so."""
RULE: LiteralString = (
    "SELECT tests_check, times_check, list_branches, carriers, stuck_minutes FROM hub.core_branch_rule"
    " WHERE org_id = %s AND repo = lower(%s)"
)
ENTRIES: LiteralString = (
    "WITH listed AS MATERIALIZED (SELECT r.* FROM hub.core_repo r WHERE r.id = %(repo)s), "
    + owner.JUDGED.replace(
        "{where}",
        "AND e.branch = %(branch)s AND b.lists_sha = b.head_sha AND EXISTS (SELECT 1 FROM hub.core_list f"
        " WHERE f.repo_id = e.repo_id AND f.branch = e.branch AND f.list = e.list AND f.seen_sha = f.blob_sha"
        " AND f.failed_at IS NULL)",
    )
    + " SELECT list, entry, reason, at, ignored_until FROM judged WHERE verdict IN ('red', 'due') OR invalid"
    " ORDER BY list, entry"
)
"""The rows of the lists that do not pass now, only of a list the hub took over as this head has it."""


# --- what is stored ---


@dataclass(frozen=True)
class Cause:
    """One open cause of a red phase; `entries` are the first rows of the lists it names, `came` is where it came in."""

    id: UUID
    kind: str
    reason: str
    since: datetime
    entries: tuple[Mapping[str, str], ...]
    entries_total: int
    came: origin.Origin


@dataclass(frozen=True)
class Episode:
    """One open red phase of a branch, with its open causes, the oldest first."""

    id: UUID
    org_id: UUID
    repo_id: UUID
    repo: str | None
    branch_id: UUID
    branch: str
    since: datetime
    head_sha: str
    checks: tuple[str, ...]
    causes: tuple[Cause, ...]


@dataclass(frozen=True)
class Light:
    """The last verdict on a branch, `red` with its open red phase."""

    repo_id: UUID
    branch: str
    state: str
    since: datetime
    red: Episode | None


_READ: LiteralString = (
    "SELECT b.repo_id, b.name, b.light_state, b.light_since, r.full_name, b.id, b.org_id, e.id, e.since, e.head_sha,"
    " e.checks, c.id, c.kind, c.reason, c.since, c.entries, c.entries_total, c.first_red_sha, c.last_good_sha,"
    " c.unjudged, c.pulls, c.pulls_unnamed FROM hub.core_repo r JOIN hub.core_branch b ON b.repo_id = r.id"
    " LEFT JOIN hub.core_branch_red e ON e.branch_id = b.id AND e.ended_at IS NULL"
    " LEFT JOIN hub.core_branch_red_cause c ON c.red_id = e.id AND c.ended_at IS NULL"
    " WHERE b.light_state IS NOT NULL AND {where} ORDER BY r.listed_at, r.id, b.name, c.since, c.kind"
)
LIGHTS: LiteralString = _READ.replace("{where}", "r.org_id = %s AND r.unlisted_at IS NULL AND b.unlisted_at IS NULL")
LIGHT: LiteralString = _READ.replace("{where}", "b.id = %s")


def _cause(row: Sequence[Any]) -> Cause:
    pulls = None if row[20] is None else tuple(row[20])
    came = origin.Origin(row[17], row[18], int(row[19]), pulls, int(row[21]))
    return Cause(row[11], row[12], row[13], row[14], tuple(row[15]), int(row[16]), came)


def _lights(rows: Sequence[Sequence[Any]]) -> list[Light]:
    found: dict[UUID, list[Sequence[Any]]] = {}
    for row in rows:
        found.setdefault(row[5], []).append(row)
    lights = []
    for held in found.values():
        repo_id, name, state, since, repo, branch_id, org_id, red_id, red_since, head, checks = held[0][:11]
        red = None
        if red_id is not None:
            causes = tuple(_cause(row) for row in held)
            red = Episode(
                red_id, org_id, repo_id, repo, branch_id, name, red_since, str(head), tuple(checks), causes
            )
        lights.append(Light(repo_id, name, state, since, red))
    return lights


def lights(connection: Any, org: UUID) -> list[Light]:
    """The last verdict on every listed branch of the organization; a branch without one is none of them."""
    return _lights(connection.execute(LIGHTS, (org,)).fetchall())


def episodes(connection: Any, org: UUID) -> list[Episode]:
    """The open red phases of the organization's listed branches with their open causes."""
    return [light.red for light in lights(connection, org) if light.red is not None]


def shown(light: Light) -> dict[str, Any]:
    """`light` of a branch in `GET /v1/orgs/{org}/pulls/summary`."""
    red = light.red
    return {
        "state": light.state,
        "since": format_time(light.since),
        "red": None
        if red is None
        else {
            "since": format_time(red.since),
            "checks": list(red.checks),
            "causes": [
                {
                    "kind": cause.kind,
                    "reason": cause.reason,
                    "since": format_time(cause.since),
                    "entries": list(cause.entries),
                    "entries_total": cause.entries_total,
                    "first_red_sha": cause.came.first_red_sha,
                    "last_good_sha": cause.came.last_good_sha,
                    "unjudged": cause.came.unjudged,
                    "pulls": None if cause.came.pulls is None else list(cause.came.pulls),
                    "pulls_unnamed": cause.came.unnamed,
                }
                for cause in red.causes
            ],
        },
    }


# --- the judgement ---


def _expired_at(reason: str | None, at: datetime | None, ignored: datetime | None, now: datetime) -> datetime | None:
    """When a row of a list stopped passing: at its age, or when it was no longer ignored; None where no time says."""
    times = [at + owner.MAX_AGE] if reason == "too_old" and at is not None else []
    if ignored is not None and ignored <= now:
        times.append(ignored)
    return max(times, default=None)


def _facts(connection: Any, branch: Sequence[Any], now: datetime) -> rules.Facts:
    """The stored state of the head of the locked `branch` (`LOCK`), which gets its row where no push gave it one."""
    branch_id, org_id, repo_id, name, head, _light, full_name, github_id = branch
    key = (branch_id, head)
    connection.execute(
        "INSERT INTO hub.core_branch_head (branch_id, org_id, head_sha, seen_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (branch_id, head_sha) DO NOTHING",
        (branch_id, org_id, head, now),
    )
    seen_at, green_at = connection.execute(
        "SELECT seen_at, green_at FROM hub.core_branch_head WHERE branch_id = %s AND head_sha = %s", key
    ).fetchone()
    checks = connection.execute(CHECKS, (repo_id, head, list(ROLLUP_KINDS))).fetchall()
    running = connection.execute(RUNNING, {"github": github_id, "head": head}).fetchone()[0]
    rule = connection.execute(RULE, (org_id, full_name)).fetchone()
    entries: Sequence[Sequence[Any]] = ()
    if name in LIST_BRANCHES:
        params = {"repo": repo_id, "branch": name, "now": now, "bound": owner.BOUND_MS}
        params |= {"age": owner.MAX_AGE, "ahead": owner.IGNORE_AHEAD}
        entries = connection.execute(ENTRIES, params).fetchall()
    return rules.Facts(
        branch=name,
        seen_at=seen_at,
        checks=[rules.Check(*row) for row in checks],
        running=bool(running),
        was_green=green_at is not None,
        entries=[rules.Entry(row[0], row[1], _expired_at(row[2], row[3], row[4], now)) for row in entries],
        rule=None
        if rule is None
        else rules.Rule(rule[0], rule[1], frozenset(rule[2]), frozenset(rule[3]), timedelta(minutes=rule[4])),
    )


def _words(causes: Sequence[Cause] | Sequence[rules.Cause]) -> str:
    """The causes as the audit names them, for example `code:failed_check,rows:row_expired`."""
    return ",".join(sorted(f"{cause.kind}:{cause.reason}" for cause in causes)) or "none"


def _audit(
    connection: Any, branch: tuple[UUID, UUID], red: UUID | str, step: str, reason: str, *words: str, now: datetime
) -> None:
    """One audit row of the branch (its ID and organization); `words` are the causes before and after."""
    detail = {"step": step, "reason": reason, "red_id": str(red), "before": words[0], "causes": words[1]}
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT_ACTION,
            result="ok",
            org_id=branch[1],
            target_kind="core_branch",
            target_id=str(branch[0]),
            detail=detail,
        ),
    )


def _entries(cause: rules.Cause) -> list[dict[str, str]]:
    return [{"list": entry.list, "entry": entry.entry} for entry in cause.entries[:ENTRIES_MAX]]


def _begin(connection: Any, branch: Sequence[Any], red: UUID | str, cause: rules.Cause, now: datetime) -> None:
    came = origin.find(connection, branch[0], branch[4], cause.kind)
    connection.execute(
        "INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, entries, entries_total,"
        " first_red_sha, last_good_sha, unjudged, pulls, pulls_unnamed)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            new_id(now),
            branch[1],
            red,
            cause.kind,
            cause.reason,
            cause.since,
            Jsonb(_entries(cause)),
            len(cause.entries),
            came.first_red_sha,
            came.last_good_sha,
            came.unjudged,
            None if came.pulls is None else list(came.pulls),
            came.unnamed,
        ),
    )


def _go_on(connection: Any, branch: Sequence[Any], old: Cause, new: rules.Cause) -> bool:
    """Write what changed of an open cause. Where it came in is asked again while the hub does not know all of it: the
    delivery of a push or of a merge may come after the checks."""
    came = old.came
    if came.first_red_sha is not None and (came.pulls is None or came.unnamed):
        came = origin.find(connection, branch[0], came.first_red_sha, old.kind)
    entries = _entries(new)
    if (new.reason, entries, len(new.entries), came) == (old.reason, list(old.entries), old.entries_total, old.came):
        return False
    connection.execute(
        "UPDATE hub.core_branch_red_cause SET reason = %s, entries = %s, entries_total = %s, first_red_sha = %s,"
        " last_good_sha = %s, unjudged = %s, pulls = %s, pulls_unnamed = %s WHERE id = %s",
        (
            new.reason,
            Jsonb(entries),
            len(new.entries),
            came.first_red_sha,
            came.last_good_sha,
            came.unjudged,
            None if came.pulls is None else list(came.pulls),
            came.unnamed,
            old.id,
        ),
    )
    return True


def _end(connection: Any, causes: Sequence[Cause], now: datetime) -> None:
    connection.execute(
        "UPDATE hub.core_branch_red_cause SET ended_at = %s WHERE id = ANY(%s)", (now, [cause.id for cause in causes])
    )


def _close(connection: Any, red: Episode, reason: str, green: str | None, now: datetime) -> None:
    _end(connection, red.causes, now)
    connection.execute(
        "UPDATE hub.core_branch_red SET ended_at = %s, green_sha = %s WHERE id = %s", (now, green, red.id)
    )
    _audit(connection, (red.branch_id, red.org_id), red.id, "closed", reason, _words(red.causes), "none", now=now)


def _open(connection: Any, branch: Sequence[Any], verdict: rules.Verdict, now: datetime) -> None:
    red = new_id(now)
    connection.execute(
        "INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (red, branch[1], branch[0], verdict.since, branch[4], list(verdict.checks)),
    )
    for cause in verdict.causes:
        _begin(connection, branch, red, cause, now)
    # without a red check a row of a list expired: no event of GitHub made this branch red
    reason = "red_check" if verdict.checks else "row_expired"
    _audit(connection, (branch[0], branch[1]), red, "opened", reason, "none", _words(verdict.causes), now=now)


def _change(connection: Any, branch: Sequence[Any], red: Episode, verdict: rules.Verdict, now: datetime) -> bool:
    """Take over a verdict that finds the branch still red; False when nothing changed."""
    changed = False
    if (red.head_sha, red.checks) != (branch[4], verdict.checks):
        connection.execute(
            "UPDATE hub.core_branch_red SET head_sha = %s, checks = %s WHERE id = %s",
            (branch[4], list(verdict.checks), red.id),
        )
        changed = True
    held = {cause.kind: cause for cause in red.causes}
    gone = [cause for cause in red.causes if cause.kind not in verdict.kinds]
    if gone:
        _end(connection, gone, now)
    for cause in verdict.causes:
        if cause.kind in held:
            changed = _go_on(connection, branch, held[cause.kind], cause) or changed
        else:
            _begin(connection, branch, red.id, cause, now)
    before, after = _words(red.causes), _words(verdict.causes)
    if before == after:
        return changed
    _audit(connection, (branch[0], branch[1]), red.id, "changed", "causes_changed", before, after, now=now)
    return True


def step(connection: Any, branch_id: UUID, now: datetime) -> UUID | None:
    """Judge one branch and write what changed (module docstring); the organization whose page shows it differently
    now, None where nothing changed or there is no verdict yet."""
    branch = connection.execute(LOCK, (branch_id,)).fetchone()
    if branch is None:
        return None
    verdict = rules.judge(_facts(connection, branch, now), now)
    if verdict is None:
        return None
    green = verdict.state == rules.GREEN
    connection.execute(
        "UPDATE hub.core_branch_head SET kinds = %(kinds)s, green_at = CASE WHEN %(green)s"
        " THEN COALESCE(green_at, %(now)s) ELSE green_at END WHERE branch_id = %(branch)s AND head_sha = %(head)s"
        " AND kinds IS DISTINCT FROM %(kinds)s::text[]",
        {"kinds": verdict.kinds, "green": green, "now": now, "branch": branch_id, "head": branch[4]},
    )
    held = _lights(connection.execute(LIGHT, (branch_id,)).fetchall())
    red = held[0].red if held else None
    changed = False
    if red is None and not green:
        _open(connection, branch, verdict, now)
    elif red is not None and green:
        _close(connection, red, "checks_green", branch[4], now)
    elif red is not None:
        changed = _change(connection, branch, red, verdict, now)
    if branch[5] != verdict.state:
        connection.execute(
            "UPDATE hub.core_branch SET light_state = %s, light_since = %s WHERE id = %s",
            (verdict.state, verdict.since, branch_id),
        )
        changed = True
    return branch[1] if changed else None


def followed(connection: Any, repos: Sequence[UUID] | None = None) -> list[UUID]:
    """The branches the hub judges, of `repos` alone or of every repository."""
    asked = {"repos": None if repos is None else list(repos)}
    return [row[0] for row in connection.execute(FOLLOWED, asked).fetchall()]


def close_unlisted(connection: Any, now: datetime) -> set[UUID]:
    """End the red phases of the branches the hub no longer follows and forget their state: nothing says any more
    whether they are red. The organizations of those."""
    rows = connection.execute(
        "SELECT b.id FROM hub.core_branch b JOIN hub.core_repo r ON r.id = b.repo_id WHERE b.light_state IS NOT NULL"
        " AND NOT (" + _FOLLOWED + ") FOR NO KEY UPDATE OF b SKIP LOCKED"
    ).fetchall()
    orgs: set[UUID] = set()
    for (branch_id,) in rows:
        red = _lights(connection.execute(LIGHT, (branch_id,)).fetchall())[0].red
        if red is not None:
            _close(connection, red, "unlisted", None, now)
            orgs.add(red.org_id)
        connection.execute(
            "UPDATE hub.core_branch SET light_state = NULL, light_since = NULL WHERE id = %s", (branch_id,)
        )
    return orgs
