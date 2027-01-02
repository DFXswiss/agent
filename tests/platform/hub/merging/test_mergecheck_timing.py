"""U-HUB-merging (timing, ADR-1191 section 6): every statement of the check of the merge result (ADR-1660 section 4)
stays below the maximum on the volume of the executor's job (`test_merging_timing.VOLUME`, `JOB_VOLUME`), with
200 requests that wait for the check, the 20,000 heads of a base, 60,000 workflow runs of its repository and the merge
rules of 50,000 other organizations."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.merging import mergecheck
from agent_hub.pulls import owner as pull_owner
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging import test_merging_timing as volume
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

HEADS, CALLS = 20000, 50
ROWS = 2000
"""The rows of the lists of the base, none of them too old, so every one is read."""
FILES = [".github/workflows/platform-pr-check.yml", ".github/workflows/platform-static.yml"]
RULES = 50000
OWN = f"""
INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, merge_result, set_at)
SELECT CASE n WHEN 0 THEN %(org)s::uuid ELSE gen_random_uuid() END, 'dfxswiss/agent', 'develop', 'both', 'all', true,
  %(now)s FROM generate_series(0, {RULES}) n ON CONFLICT (org_id, repo, base) DO UPDATE SET merge_result = true;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, policy_version,
  idempotency_key, state, reason, created_at, updated_at, looked_at)
SELECT {V7}, %(org)s, %(wg)s, 'dfxswiss/agent', n, 'develop', repeat('b', 40), 'hub', 'auto_merge', 'v1',
  'check-' || n, 'queued', 'merge_check', %(now)s, %(now)s, %(now)s FROM generate_series(601, 800) n;
INSERT INTO hub.core_branch_head (branch_id, org_id, head_sha, before_sha, seen_at)
SELECT b.id, b.org_id, lpad(to_hex(n), 40, '0'), lpad(to_hex(n - 1), 40, '0'), %(now)s
  FROM hub.core_branch b, generate_series(1, {HEADS}) n WHERE b.org_id = %(org)s AND b.name = 'develop'
  AND b.repo_id = (SELECT id FROM hub.core_repo WHERE org_id = %(org)s AND full_name = 'dfxswiss/agent');
INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at)
SELECT org_id, id, 'develop', 'response-times', 'x.csv', repeat('a', 40), %(now)s FROM hub.core_repo
  WHERE org_id = %(org)s AND full_name = 'dfxswiss/agent' ON CONFLICT DO NOTHING;
INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at)
SELECT r.org_id, r.id, 'develop', 'response-times', 'GET /measured/' || n, 'run', %(now)s
  FROM hub.core_repo r, generate_series(1, {ROWS}) n WHERE r.org_id = %(org)s AND r.full_name = 'dfxswiss/agent';
INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,
  conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source, owner)
SELECT 7000000 + n, 4242, lpad(to_hex(n / 3), 40, '0'), 1, CASE n %% 3 WHEN 0 THEN '{FILES[0]}' WHEN 1 THEN '{FILES[1]}'
  ELSE '.github/workflows/other.yml' END, 7000000 + n, 'completed', 'success', '{{}}', %(now)s, sha256('x'), 1, %(now)s,
  %(now)s, 'delivery', 'dfxswiss' FROM generate_series(3, {HEADS * 3}) n
"""


def _sha(number: int) -> str:
    return f"{number:040x}"


@pytest.mark.timing
def test_every_statement_of_the_merge_check_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    volume.prepare(checkpoints, owner, monkeypatch)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    now, org = hub.clock(), UUID(str(scene.org))
    values = {
        "org": str(org),
        "wg": str(scene.wg),
        "admin": scene.admin.id,
        "now": now,
        "measured": volume.MEASURED_REQUEST,
        "running": volume.RUNNING_REQUEST,
        "expired": volume.EXPIRED_REQUEST,
        "waiting": volume.WAITING_REQUEST,
    }
    for statement in [*volume.JOB_VOLUME.split(";"), *OWN.split(";")]:
        owner.execute(statement, values if "%(" in statement else None)
    seeded = ("hub.core_branch", "hub.core_branch_head", "hub.core_list_row", "hub.gh_workflow_run")
    quiet(migrated_db, *volume.SEEDED, *seeded, "hub.core_merge_rule")
    names = {"org": org, "repo": "dfxswiss/agent", "base": "develop"}
    with hub.pool.connection() as connection:
        base = connection.execute(mergecheck.ONE, names).fetchone()
        assert base is not None
        asked = {**names, "repo_id": base[6], "limit": mergecheck.WAITING_READ}
        waiting = connection.execute(mergecheck.WAITING, asked).fetchall()
        assert len(waiting) == mergecheck.WAITING_READ
        idents = [row[0] for row in waiting]
        state = mergecheck.State(
            mergecheck.RUNNING,
            "measured",
            _sha(1),
            tuple(mergecheck.Member(row[0], row[1], row[2]) for row in waiting[: mergecheck.MOST]),
            _sha(2),
            now,
        )
        way = {"branch": base[0], "head": _sha(HEADS), "base": _sha(1), "steps": mergecheck.MOST}
        statements: dict[str, tuple[Any, Any]] = {
            "ONE": (mergecheck.ONE, names),
            "BASES": (mergecheck.BASES, None),
            "WAITING": (mergecheck.WAITING, asked),
            "FROZEN": (mergecheck.FROZEN, (org,)),
            "MEMBERS": (mergecheck.MEMBERS, (idents[: mergecheck.MOST],)),
            "WAY": (mergecheck.WAY, way),
            "LAST": (mergecheck.LAST, {**names, "branch": base[0]}),
            "RUNS": (mergecheck.RUNS, (4242, [_sha(2), _sha(9000)], "dfxswiss", FILES, mergecheck.RUNS_READ)),
            "AGED": (
                mergecheck.AGED,
                {
                    **{"repo_id": base[6], "base": "develop", "now": now, "ahead": timedelta(minutes=45)},
                    **{"age": pull_owner.MAX_AGE, "ignore": pull_owner.IGNORE_AHEAD},
                },
            ),
            "KEEP": (mergecheck.KEEP, (Jsonb(mergecheck.dump(state)), base[0], None)),
            "DUE": (mergecheck.DUE, (idents,)),
            "REREAD": (f"{mergecheck.REREAD} RETURNING id", (now, base[6], 601)),
        }
        found: dict[str, int] = {}
        over: dict[str, list[float]] = {}
        for name, (sql, params) in statements.items():
            durations = []
            for _ in range(CALLS):
                with connection.transaction(force_rollback=True):
                    started = time.perf_counter()
                    found[name] = len(connection.execute(sql, params).fetchall())
                    durations.append(time.perf_counter() - started)
            print("ms max/p99/median", f"mergecheck.{name}", [round(value, 1) for value in figures(durations)])
            over[name] = [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
    assert found == {  # each statement found what it is measured on
        "ONE": 1,
        "BASES": 1,
        "WAITING": mergecheck.WAITING_READ,
        "FROZEN": 1,
        "MEMBERS": mergecheck.MOST,
        "WAY": mergecheck.MOST + 1,
        "LAST": 1,
        "RUNS": 4,
        "AGED": 1,
        "KEEP": 1,
        "DUE": mergecheck.WAITING_READ,
        "REREAD": 1,
    }
    assert not any(over.values()), over
