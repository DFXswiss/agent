"""What the runner knows about verdicts and commits from its own operation records (ADR-094 sections 5 and 6).

The records are the runner's `runner.operation` rows - the same operations the hub has as rows, with the parameters
and results the hub cannot read:

- `session_commits(conn, session_id)`: the commits a session made (`github.commit` results), pushed (`github.push`) or
  wrote by a rebase (`github.rebase` results: `new_sha` of a rebase that wrote commits, and each sha of `written`; a
  result stored before `written` was recorded names only its new head);
  the head-changing types of `contracts/ops/classes.json`;
- `committers(conn, wg_id, shas)`: the sessions of the workgroup that made, pushed or rebased any of `shas`;
- `verdicts(conn, wg_id, repo, number, task_id, kept)`: the succeeded `review.verdict` operations for a pull request
  (repository compared case-insensitively), oldest first, of the workgroup or - with `task_id` - of one task.

The merge gate (`github.merge`) also reads what the wipe of a closed task kept of it (`runner.merge_gate_fact`,
`gate_facts`, ADR-776 section 4): `committers` always, `verdicts` of the workgroup only with `kept` - those sessions
are named by their tag, not their ID, and such a verdict has no operation ID, so `github.list_reviews`, whose result
names operations, reads none of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

_COMMITS = (
    "SELECT session_id::text, result->>'commit_sha' FROM runner.operation WHERE type = 'github.commit'"
    " AND state = 'succeeded' AND result ? 'commit_sha' AND {where}"
    " UNION SELECT session_id::text, params->>'commit_sha' FROM runner.operation WHERE type = 'github.push'"
    " AND state = 'succeeded' AND {where}"
    " UNION SELECT session_id::text, result->>'new_sha' FROM runner.operation WHERE type = 'github.rebase'"
    " AND state = 'succeeded' AND result ? 'new_sha' AND result->'commits' <> '0'::jsonb AND {where}"
    " UNION SELECT session_id::text, written->>'sha' FROM runner.operation,"
    " jsonb_array_elements(CASE WHEN jsonb_typeof(result->'written') = 'array' THEN result->'written'"
    " ELSE '[]'::jsonb END) AS written WHERE type = 'github.rebase' AND state = 'succeeded' AND {where}"
)
_PARTS = 4
"""The parts of `_COMMITS`: each takes the `{where}` value once."""


@dataclass(frozen=True)
class Verdict:
    verdict_id: str
    session_id: str
    task_id: str
    head_sha: str
    outcome: str
    profile: str | None
    created_at: datetime

    def as_json(self, time_text: str) -> dict[str, Any]:
        return {
            "verdict_id": self.verdict_id,
            "session_id": self.session_id,
            "profile": self.profile,
            "outcome": self.outcome,
            "head_sha": self.head_sha,
            "created_at": time_text,
        }


async def session_commits(conn: AsyncConnection[Any], session_id: str) -> set[str]:
    cursor = await conn.execute(_COMMITS.format(where="session_id = %s"), (session_id,) * _PARTS)
    return {str(row[1]).lower() for row in await cursor.fetchall() if row[1] is not None}


async def committers(conn: AsyncConnection[Any], wg_id: str, shas: set[str]) -> set[str]:
    cursor = await conn.execute(_COMMITS.format(where="wg_id = %s"), (wg_id,) * _PARTS)
    found = {str(row[0]) for row in await cursor.fetchall() if row[1] is not None and str(row[1]).lower() in shas}
    kept = await conn.execute(
        "SELECT session_tag FROM runner.merge_gate_fact WHERE kind = 'commit' AND wg_id = %s AND sha = ANY(%s)",
        (wg_id, sorted(sha.lower() for sha in shas)),
    )
    return found | {str(row[0]) for row in await kept.fetchall()}


async def verdicts(
    conn: AsyncConnection[Any], wg_id: str, repo: str, number: int, task_id: str | None = None, *, kept: bool = False
) -> list[Verdict]:
    cursor = await conn.execute(
        "SELECT id::text, session_id::text, task_id::text, params, result, created_at FROM runner.operation"
        " WHERE type = 'review.verdict' AND state = 'succeeded' AND wg_id = %s AND lower(params->>'repo') = %s"
        " AND (params->>'number')::bigint = %s AND (%s::uuid IS NULL OR task_id = %s::uuid)"
        " ORDER BY created_at, id",
        (wg_id, repo.lower(), number, task_id, task_id),
    )
    found = []
    for verdict_id, session_id, task, params, result, created_at in await cursor.fetchall():
        profile = (result or {}).get("profile")
        found.append(
            Verdict(
                verdict_id=verdict_id,
                session_id=session_id,
                task_id=task,
                head_sha=str(params["head_sha"]).lower(),
                outcome=str(params["outcome"]),
                profile=profile if isinstance(profile, str) else None,
                created_at=created_at,
            )
        )
    if task_id is not None or not kept:
        return found
    facts = await conn.execute(
        "SELECT seq, session_tag, head_sha, outcome, profile, created_at FROM runner.merge_gate_fact"
        " WHERE kind = 'verdict' AND wg_id = %s AND repo = %s AND number = %s ORDER BY created_at, seq",
        (wg_id, repo.lower(), number),
    )
    found += [
        Verdict(
            verdict_id=f"kept:{seq}",
            session_id=tag,
            task_id="",
            head_sha=head,
            outcome=outcome,
            profile=profile,
            created_at=created_at,
        )
        for seq, tag, head, outcome, profile, created_at in await facts.fetchall()
    ]
    return sorted(found, key=lambda verdict: verdict.created_at)
