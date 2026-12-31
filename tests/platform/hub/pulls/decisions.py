"""The stored merge decision of the pull requests of a test, as the job `evaluation.decide` leaves it, and what the job
`evaluation.hold` stores after it: what a page calls ready to merge follows it (`agent_hub.evaluation.hold`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, LiteralString

from psycopg.types.json import Jsonb

from agent_hub.evaluation import decide
from agent_hub.evaluation import hold as holding
from agent_hub.mergepolicy import engine
from agent_hub.pulls import overview

JUDGE: LiteralString = (
    "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
    " rule_version, assessed_at, facts_built_at, source_changed_at, rules) SELECT p.repo_id, p.number, p.org_id,"
    " p.head_sha, p.head_sha, %s, %s::text[], '" + engine.VERSION + "', %s, %s, p.changed_at, %s FROM hub.core_pull p"
    " WHERE p.merge_ready AND (%s::uuid IS NULL OR p.repo_id = %s) AND (%s::integer IS NULL OR p.number = %s)"
    " ON CONFLICT (repo_id, number) DO UPDATE SET (head_sha, assessed_sha, verdict, blockers, assessed_at,"
    " facts_built_at, source_changed_at, rules) = (EXCLUDED.head_sha, EXCLUDED.assessed_sha, EXCLUDED.verdict,"
    " EXCLUDED.blockers, EXCLUDED.assessed_at, EXCLUDED.facts_built_at, EXCLUDED.source_changed_at, EXCLUDED.rules)"
)
"""The decision of the present head and row of every pull request whose own row is ready to merge, or of those of one
repository and number; the hub never decides the merge of any other."""

EARLIER: dict[str, Any] = {"kind": "all_checks", "found": {"code": "aggregate_earlier", "values": {}}}
"""The hold of a head whose aggregate status judged an earlier definition of the checks."""
UNJUDGED = {"kind": "same_commit", "found": {"code": "new_commit", "values": {}}}
UNREAD = {"kind": "fresh_facts", "found": {"code": "facts_waiting", "values": {}}}
FAILED = {"kind": "assessor", "found": {"code": "assessor_failed", "values": {}}}


def judge(
    now: datetime,
    *,
    repo: Any = None,
    number: int | None = None,
    verdict: str = "merge",
    blockers: Sequence[str] = (),
    hold: Any = None,
    built_at: datetime | None = None,
) -> tuple[Any, ...]:
    """The values of `JUDGE`: a decision of `now` that lets the pull request merge, or holds it with `blockers` and the
    condition `hold`; `built_at` is the age of its facts (`now` without one)."""
    rules = Jsonb({} if hold is None else {"hold": hold})
    return (verdict, list(blockers), now, built_at or now, rules, repo, repo, number, number)


def settle(connection: Any, now: datetime, hub: holding.Hub | None = None, *, records: bool = False) -> int:
    """What a pass of the job `evaluation.hold` stores at `now` on a hub whose gates are open and whose executor merges
    (or on `hub`), by its own statements in the caller's transaction; how many rows it changed."""
    params, after, count = holding.asked(hub or holding.Hub(records=records), now), decide.FIRST, 0
    connection.execute(overview.NO_JIT)
    while True:
        changed, last, _built = holding.page(connection, params, after)
        count += sum(holding.write(connection, item) for item in changed)
        if last is None:
            return count
        after = (last[2], last[3])
