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

SETTLE: LiteralString = (
    "WITH x AS (" + holding.READ + ") UPDATE hub.core_pull p SET decision_hold = x.hold FROM x"
    " WHERE p.id = x.id AND x.hold IS DISTINCT FROM p.decision_hold"
)
"""The job's own question (`agent_hub.evaluation.hold.READ`), its answers written at once: a pass writes each changed
row in a transaction of its own, which a seed of 50,000 rows cannot wait for."""

EARLIER: dict[str, Any] = {"kind": "all_checks", "found": {"code": "aggregate_earlier", "values": {}}}
"""The hold of a head whose aggregate status judged an earlier definition of the checks."""
UNJUDGED = {"kind": "same_commit", "found": {"code": "new_commit", "values": {}}}
UNREAD = {"kind": "fresh_facts", "found": {"code": "facts_waiting", "values": {}}}
FAILED = {"kind": "assessor", "found": {"code": "assessor_failed", "values": {}}}
FROZEN = {"kind": "no_freeze", "found": {"code": "frozen", "values": {}}}
OTHER_POLICY = {"kind": "same_policy", "found": {"code": "policy_changed", "values": {}}}
NO_EXECUTOR = {"kind": "assessor", "found": {"code": "executor_unavailable", "values": {}}}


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
    (or on `hub`), of every open pull request in one statement of the caller's transaction; how many rows it changed."""
    repo, number = decide.FIRST
    params = {**holding.asked(hub or holding.Hub(records=records), now), "repo": repo, "number": number}
    connection.execute(overview.NO_JIT)
    return int(connection.execute(SETTLE, {**params, "limit": 1_000_000}).rowcount)
