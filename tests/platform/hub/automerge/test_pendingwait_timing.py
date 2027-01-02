"""ADR-2939, ADR-1191: the two statements the wait of a pull request with running checks adds
(`agent_hub.automerge.pendingwait`), on a real PostgreSQL, each single call measured, the first cold one included:

- `hubfacts.due` with a full memory (`hubfacts._WAITS`): as many pull requests wait as the memory holds
  (`pendingwait.KEPT_MAX`), all of them open, changed, reviewed and with facts that are overdue, and one more is due. In
  every form in which the reader and the job `pulls.ready` ask it.
- `hubfacts._SCENE`, which reads the row of one of these pull requests with the checks of its head, beside the ended
  merge requests, the written Ready orders and the acts of persons of the repository.

Every pull request has a head of its own with `CHECKS` checks, all but one of them ended light ones. What the statements
answer is asserted as well: an ordered Ready and an act of a person end a wait in every form.

They judge no time (ADR-3753): every figure goes to `tests/platform/hub/measured.py`, and the rows `WORK
hubfacts.due_waits` and `WORK hubfacts.scene` of the response times judge them. Synthetic data only."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.automerge import hubfacts, pendingwait
from agent_hub.automerge.rules import checks
from agent_hub.pulls import told
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, scene
from tests.platform.hub.automerge.test_merge_inputs_lifecycle import _many
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

__all__ = ["scene"]
CALLS = 20
SCENES = 200
ENDED = 20_000
"""The ended merge requests of the repository."""
CHECKS = 30
"""The checks of each head."""
TIP = "b" * 40
SEED = f"""
UPDATE hub.core_pull SET review1_on_head = true, review1_result = 'no_defect', review2_on_head = true,
  review2_result = 'no_defect', ci = 'pending', draft = false, mergeable = 'clean',
  head_sha = encode(sha256(number::text::bytea), 'hex') WHERE repo_id = %(repo)s;
UPDATE hub.core_repo SET full_name = 'dfxswiss/app' WHERE id = %(repo)s;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base,
  jsonb_build_object(%(rows)s::text, 'success', 'text', repeat('x', 2000)), true, %(built)s,
  p.changed_at - interval '1 second' FROM hub.core_pull p WHERE p.repo_id = %(repo)s;
INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, pushed_sha, read_at, ci, ci_counts)
  SELECT gen_random_uuid(), r.org_id, r.id, b.base, now(), '{TIP}', '{TIP}', now(), 'none', '{{}}'
  FROM hub.core_repo r, (SELECT DISTINCT base FROM hub.core_pull WHERE repo_id = %(repo)s) b WHERE r.id = %(repo)s
  ON CONFLICT (repo_id, name) DO UPDATE SET head_sha = EXCLUDED.head_sha;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, idempotency_key,
  state, merge_sha, created_at, updated_at, ended_at) SELECT gen_random_uuid(), r.org_id, gen_random_uuid(),
  r.full_name, n, 'develop', repeat('a', 40), 'hub', 'auto_merge', 'key-' || lpad(n::text, 8, '0'), 'merged',
  repeat('c', 40), now() - interval '1 day', now(), now() FROM hub.core_repo r, generate_series(1, {ENDED}) n
  WHERE r.id = %(repo)s;
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at)
  SELECT gen_random_uuid(), p.org_id, p.repo_id, p.head_sha, 'check_run',
  CASE WHEN n < {CHECKS} THEN 'PR CI' ELSE 'other' END, 'check ' || n,
  CASE WHEN n < {CHECKS} THEN 'completed' ELSE 'queued' END, CASE WHEN n < {CHECKS} THEN 'success' END, n,
  p.changed_at FROM hub.core_pull p, generate_series(1, {CHECKS}) n WHERE p.repo_id = %(repo)s;
INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)
  SELECT gen_random_uuid(), p.org_id, p.repo_id, p.number, p.head_sha, CASE n WHEN 1 THEN 'ready' ELSE 'status' END,
  encode(sha256((p.number || ' ' || n)::bytea), 'hex'), CASE n WHEN 1 THEN 'hub' ELSE 'shadow' END, '{{}}', now()
  FROM hub.core_pull p, generate_series(1, 5) n WHERE p.repo_id = %(repo)s;
INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) SELECT gen_random_uuid(), i.org_id, i.key,
  'claimed', now() FROM hub.core_pull_intent i WHERE i.repo_id = %(repo)s AND i.mode = 'hub';
INSERT INTO hub.person_act (id, request_id, org_id, person_id, account_id, act, repo, number, base, head_sha,
  passed_over, role, role_read_at, created_at, outcome, outcome_at) SELECT gen_random_uuid(), gen_random_uuid(),
  p.org_id, gen_random_uuid(), 101, 'approve', r.full_name, p.number, p.base, p.head_sha, '{{}}', 'admin', now(),
  p.changed_at, 'done', p.changed_at - interval '1 hour' FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id,
  generate_series(1, 3) n WHERE r.id = %(repo)s
"""
ORDERED = """
INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)
  SELECT gen_random_uuid(), p.org_id, p.repo_id, p.number, p.head_sha, 'ready', repeat('e', 64), 'hub', '{}', now()
  FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s
"""
ACTED = """
INSERT INTO hub.person_act (id, request_id, org_id, person_id, account_id, act, repo, number, base, head_sha,
  passed_over, role, role_read_at, created_at, outcome, outcome_at) SELECT gen_random_uuid(), gen_random_uuid(),
  p.org_id, gen_random_uuid(), 101, 'approve', r.full_name, p.number, p.base, p.head_sha, '{}', 'admin', now(), now(),
  'done', p.changed_at FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE r.id = %s AND p.number = %s
"""


def timed(work: str, what: str, call: Any, calls: int = CALLS) -> Any:
    """Every call measured as `work`, none left out as a warm-up; what the last one found."""
    found: Any = None
    slowest = 0.0
    for _ in range(calls):
        began = time.perf_counter()
        found = call()
        slowest = max(slowest, time.perf_counter() - began)
    measured(work, slowest, what)
    return found


@pytest.mark.timing
def test_the_statements_of_the_wait_are_measured_with_a_full_memory(scene: Scene, migrated_db: HubDatabase) -> None:
    hubfacts.reset()
    _many(scene, pendingwait.KEPT_MAX)
    now, repo = scene.desk.hub.clock(), scene.repo.id
    with migrated_db.admin() as admin:
        values = {"repo": str(repo), "rows": checks.ROWS, "built": now - timedelta(minutes=30)}
        for statement in SEED.split(";\n"):
            admin.execute(statement.encode(), values)
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_facts", "hub.core_pull_task", "hub.core_branch",
          "hub.merge_request", "hub.pr_involvement", "hub.core_check", "hub.core_pull_intent",
          "hub.core_pull_intent_run", "hub.person_act")  # fmt: skip
    last = pendingwait.Ground("inputs", pendingwait.PENDING, HEAD, "row", TIP, "apart", now)
    rows = scene.desk.rows(
        "SELECT number, GREATEST(read_at, changed_at) FROM hub.core_pull WHERE repo_id = %s ORDER BY number", str(repo)
    )
    for number, read_at in rows:
        if number != support.NUMBER:
            pendingwait.WAITS.built((repo, number), last)
            pendingwait.WAITS.wait((repo, number), read_at, last.until())
    waits = pendingwait.WAITS.waiting(now)
    assert (len(rows), len(waits)) == (pendingwait.KEPT_MAX + 1, pendingwait.KEPT_MAX)
    named = [(repo, number) for number, _ in rows][: told.KEYS_MAX]
    forms: dict[str, dict[str, Any]] = {
        "the reader's changes": {"urgent": True},
        "the reader": {},
        "the reader's renewals": {"renew": True},
        "the events": {"told": named, "renew": True},
        "the events, a scarce budget": {"told": named, "renew": True, "awaited": True},
        "the events, overdue": {"renew": True, "overdue": True},
    }
    with scene.desk.hub.pool.connection() as connection:
        for name, form in forms.items():

            def ask(form: dict[str, Any] = form) -> list[hubfacts.Due]:
                return hubfacts.due(connection, now, 1, repos=[repo], waits=waits, **form)

            assert [pull.number for pull in timed("hubfacts.due_waits", name, ask)] == [support.NUMBER], name
        assert hubfacts.waiting(connection, now, [repo]).count == hubfacts.WAITING_ROWS
        ended = [support.NUMBER + 1, support.NUMBER + 2]
        connection.execute(ORDERED, (repo, ended[0]))
        connection.execute(ACTED, (repo, ended[1]))
        for name, form in forms.items():
            taken = hubfacts.due(connection, now, 9, repos=[repo], waits=waits, **form)
            assert {pull.number for pull in taken} == {support.NUMBER, *ended}, name
        for number in ended:
            waited_for = pendingwait.scene(connection, hubfacts._SCENE, repo, number)
            assert waited_for is not None
            assert waited_for.awaited, number
        connection.rollback()
        every = hubfacts.due(connection, now, len(rows) + 1, repos=[repo])
        assert len(every) == len(rows)  # without the memory all of them are due
        numbers = iter([number for number, _ in rows][:SCENES])

        def read() -> pendingwait.Scene | None:
            return pendingwait.scene(connection, hubfacts._SCENE, repo, next(numbers))

        found = timed("hubfacts.scene", "one pull request", read, SCENES)
    assert found is not None
    assert (found.ci, found.tip, found.steps_only) == (pendingwait.PENDING, TIP, True)
    assert (found.light is None, found.failed) == (False, None)
