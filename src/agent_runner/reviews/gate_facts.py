"""What the merge gate reads of a task, kept beyond the task's wipe (ADR-776 section 4, ADR-094 section 5).

The gate of `github.merge` (`agent_runner.reviews.criteria`) reads, across the tasks of a workgroup, the succeeded
`review.verdict` operations and the commits sessions made, pushed or rebased (`agent_runner.reviews.store`). The wipe of
a closed task (`agent_runner.taskwipe.wipe`) deletes those rows; before it does, in the same transaction, `keep` copies
into `runner.merge_gate_fact` only what the gate compares - per verdict the repository, the pull request's number, the
head, the outcome and the profile, per commit its SHA - with the session as a tag (`session_tag`: SHA-256 of `PREFIX`
and the session ID, never the ID). The gate compares sessions only for equality, and every row of a session goes with
its task at once, so a session appears either by its ID (live rows) or by its tag (kept facts), never both: a rejection
by a closed reviewing task still blocks its head, and a session that wrote the pull request is still kept apart from
its verdicts.
"""

from __future__ import annotations

import hashlib
from typing import Any

from psycopg import AsyncConnection

PREFIX = "merge-gate-session:"
TAG = "encode(sha256(convert_to(%(prefix)s || session_id::text, 'UTF8')), 'hex')"
VERDICTS = (
    "INSERT INTO runner.merge_gate_fact"
    " (wg_id, kind, session_tag, repo, number, head_sha, outcome, profile, created_at)"
    f" SELECT wg_id, 'verdict', {TAG}, lower(params->>'repo'), (params->>'number')::bigint,"
    " lower(params->>'head_sha'), params->>'outcome', result->>'profile', created_at FROM runner.operation"
    " WHERE task_id = %(task)s AND type = 'review.verdict' AND state = 'succeeded'"
)
COMMITS = (
    "INSERT INTO runner.merge_gate_fact (wg_id, kind, session_tag, sha, created_at)"
    f" SELECT DISTINCT wg_id, 'commit', {TAG}, lower(sha), now() FROM ("
    "SELECT wg_id, session_id, result->>'commit_sha' AS sha FROM runner.operation WHERE type = 'github.commit'"
    " AND state = 'succeeded' AND result ? 'commit_sha' AND task_id = %(task)s"
    " UNION SELECT wg_id, session_id, params->>'commit_sha' FROM runner.operation WHERE type = 'github.push'"
    " AND state = 'succeeded' AND task_id = %(task)s"
    " UNION SELECT wg_id, session_id, result->>'new_sha' FROM runner.operation WHERE type = 'github.rebase'"
    " AND state = 'succeeded' AND result ? 'new_sha' AND result->'commits' <> '0'::jsonb AND task_id = %(task)s"
    " UNION SELECT wg_id, session_id, written->>'sha' FROM runner.operation,"
    " jsonb_array_elements(CASE WHEN jsonb_typeof(result->'written') = 'array' THEN result->'written'"
    " ELSE '[]'::jsonb END) AS written WHERE type = 'github.rebase' AND state = 'succeeded' AND task_id = %(task)s"
    ") AS made WHERE sha IS NOT NULL"
)
"""The commits of the task the gate reads (the parts of `reviews.store._COMMITS`, by task)."""


def session_tag(session_id: str) -> str:
    """The tag a kept fact names its session by (module docstring)."""
    return hashlib.sha256(f"{PREFIX}{session_id}".encode()).hexdigest()


async def keep(conn: AsyncConnection[Any], task_id: str) -> int:
    """Copy what the merge gate reads of the task into `runner.merge_gate_fact` (module docstring), inside the wipe's
    transaction; the rows kept."""
    params = {"task": task_id, "prefix": PREFIX}
    verdicts = await conn.execute(VERDICTS, params)
    commits = await conn.execute(COMMITS, params)
    return verdicts.rowcount + commits.rowcount
