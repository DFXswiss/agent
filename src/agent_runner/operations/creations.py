"""Which session of this device opened a pull request found after a lost answer (follow-up of #4875).

`github.create_pull_request` of session A may lose GitHub's answer to its `POST` and find the pull request on a later
attempt. The GitHub account does not tell two sessions apart, so while an operation of another session B for the same
repository, head and base may have opened it (`OTHER`), the find is undecided: the result says `existing`, as for a pull
request somebody else opened, and this device's plain `result` column alone keeps `undecided_at`, GitHub's `created_at`
of the pull request (`records.DEVICE_ONLY`).

- An undecided find proves nothing: it is no creation, and it does not exclude its session when B asks the same
  question, so B never takes A's creation for its own because A yielded to B.
- Once every such B is excluded - it found the pull request open without having opened it itself (the first list, or the
  `422` that answers the `POST` of a first attempt), or it opened another one - `settle` takes both keys away, and the
  row is A's creation for every reader: `ci.area.Area.pull`, the link (`contexts.prlinks`) and the involvement
  (`contexts.involvement`). These two wait for it as long as an adoption waits (`contexts.store.ADOPTED_WAIT_S`).
- Where both lost an answer, or B failed without a result, nothing tells who opened it: nobody is its creator. Such a
  find stays undecided and is judged again with every question, by the indexes `operation_undecided` and
  `operation_creation` (runner migration `20270101080000_operation_creation`): a few index steps each.
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

UNDECIDED = "undecided_at"
"""The device-only key of an undecided find (module docstring)."""
OWN_SKEW_S = 30.0
"""How far GitHub's `created_at` of the session's own pull request may lie outside the span of the operation that sent
its `POST` (`github.pulls`): the clocks of GitHub and of this device differ, and GitHub keeps whole seconds. Not
`sync.hints.MAX_SKEW_S` (5 s): that is the skew at which the runner logs `clock_skew` against the hub and goes on
working, so a working device may well be further off; a bound too tight here turns a creation into an adoption."""
_SKEW = f"make_interval(secs => {OWN_SKEW_S})"

OTHER = (
    "SELECT 1 FROM runner.operation o WHERE o.session_id IS DISTINCT FROM c.session_id AND o.id <> c.id"
    " AND o.type = 'github.create_pull_request'"
    " AND jsonb_typeof(o.params->'repo') = 'string' AND lower(o.params->>'repo') = lower(c.repo)"
    f" AND o.params->>'head' = c.head AND o.params->>'base' = c.base AND o.created_at <= c.opened_at + {_SKEW}"
    " AND (o.state = 'executing'"
    f" OR (o.state IN ('succeeded', 'failed') AND o.updated_at >= c.opened_at - {_SKEW}))"
    " AND NOT COALESCE((o.result->'existing' = 'true'::jsonb AND NOT o.result ? 'undecided_at')"
    " OR (jsonb_typeof(o.result->'number') = 'number' AND o.result->'number' <> c.number)"
    " OR (jsonb_typeof(o.result->'id') = 'number' AND o.result->'id' <> c.pull_id), false)"
)
"""An operation `o` of another session of this device that may have opened the pull request `c` (its `session_id` and
`id` of the operation that found it, `repo`, `head`, `base`, GitHub's `opened_at`, `number` and `pull_id` as JSON): it
runs, or it succeeded or failed and its span (`created_at` to `updated_at`, each end widened by `OWN_SKEW_S`) holds
`opened_at`, and its result does not exclude it - a find that is not undecided, or another number or ID. A term that
cannot be judged (no number or ID on one side) excludes nothing. Every other state is one of an operation whose executor
never ran (`pipeline`: `executing` is stored before it and never goes back), which sent no `POST`: received, accepted,
expired, or answered as duplicate, denied or rejected."""


async def other(conn: AsyncConnection[Any], found: dict[str, Any]) -> bool:
    """Another session of this device may have opened the pull request `found` (`OTHER`): `session_id`, `id`, `repo`,
    `head`, `base`, `opened_at`, and `number` and `pull_id`, each None where GitHub's answer names none."""
    cursor = await conn.execute(
        "SELECT 1 FROM (SELECT %(session_id)s::uuid AS session_id, %(id)s::uuid AS id, %(repo)s::text AS repo,"
        " %(head)s::text AS head, %(base)s::text AS base, %(opened_at)s::timestamptz AS opened_at,"
        " to_jsonb(%(number)s::bigint) AS number, to_jsonb(%(pull_id)s::bigint) AS pull_id) c"
        f" WHERE EXISTS ({OTHER})",
        found,
    )
    return await cursor.fetchone() is not None


async def settle(conn: AsyncConnection[Any], repo: str | None = None) -> int:
    """Make each undecided find, of `repo` alone where given, its session's creation once no operation of another
    session may have opened the pull request any more (module docstring). `updated_at` stays: it is the end of the
    operation's span. The rows are locked in the order of their IDs, so two callers never wait for each other. Returns
    how many were settled."""
    cursor = await conn.execute(
        "UPDATE runner.operation t SET result = t.result - 'existing' - 'undecided_at' FROM ("
        "SELECT id, session_id, params->>'repo' AS repo, params->>'head' AS head, params->>'base' AS base,"
        " (result->>'undecided_at')::timestamptz AS opened_at, result->'number' AS number, result->'id' AS pull_id"
        " FROM runner.operation WHERE type = 'github.create_pull_request' AND state = 'succeeded'"
        " AND result ? 'undecided_at' AND (%(repo)s::text IS NULL OR lower(params->>'repo') = lower(%(repo)s::text))"
        f" ORDER BY id FOR UPDATE) c WHERE t.id = c.id AND NOT EXISTS ({OTHER})",
        {"repo": repo},
    )
    return cursor.rowcount
