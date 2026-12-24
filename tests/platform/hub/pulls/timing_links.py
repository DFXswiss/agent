"""The task links of the timing tests' seed (ADR-1137 sections 6 and 7): 2,000 tasks of the organization, every third
closed, and 1 to 11 links of mixed roles per pull request (about 300,000 rows over 50 x 1,000 pull requests), so the
responsible-task rule of the read routes is measured over real links.

Every pull request whose number is not a multiple of 50 has a responsible task: its first link is `created` (an open or
a closed task), for every tenth (`PUSHED_FIRST_EVERY`) `pushed` by an open task, the further links take every role,
and every 17th also has a title link. Those whose number is a multiple of 50 (`NO_TASK_EVERY`, 1,000 of the 50,000)
have none: only `read`, `commented` and `reviewed` links and `pushed` links of closed tasks. They are fewer than one
page, so a `task=none` that looked at every open pull request would read all 50,000; only those 1,000 are not
claimed (`hub.core_pull.claimed`). 303,150 links in all.

The statements use `%(org)s` and `%(now)s` and run after the pull requests are written.

`job_summary` writes the figures of the timing tests of the reads that join the responsible task
(`test_pulls_read_timing.py`, `routes/test_pulls_read_timing.py` and `glance/test_glance_timing.py`) to the job summary
of a GitHub Actions run, where a passing test's output is never shown.
"""

from __future__ import annotations

import os
from pathlib import Path

TASKS = 2000
NO_TASK_EVERY = 50
PUSHED_FIRST_EVERY = 10
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"


def _task(number: str) -> str:
    """The ID of the seeded task `number` (1 to `TASKS`); task `n` is closed when `n` is a multiple of 3."""
    return f"('01a2742f-' || lpad(to_hex({number}), 4, '0') || '-7000-8000-' || lpad(to_hex({number}), 12, '0'))::uuid"


LINKS = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)
SELECT {_task("t")}, %(org)s, %(org)s, %(org)s, CASE WHEN t %% 3 = 0 THEN 'closed' ELSE 'working' END,
  %(now)s, %(now)s, %(now)s, CASE WHEN t %% 3 = 0 THEN %(now)s::timestamptz END
FROM generate_series(1, {TASKS}) t;
ALTER TABLE hub.core_pull_task DISABLE TRIGGER core_pull_task_claims;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, {_task("k.t")}, {V7}, k.role, 'operation',
  %(now)s - j * interval '1 minute'
FROM hub.core_pull p CROSS JOIN LATERAL generate_series(1, 1 + p.number %% 11) j
CROSS JOIN LATERAL (SELECT CASE
    WHEN p.number %% {NO_TASK_EVERY} = 0 THEN (ARRAY['read', 'commented', 'reviewed', 'pushed'])[1 + j %% 4]
    WHEN j = 1 THEN CASE WHEN p.number %% {PUSHED_FIRST_EVERY} = 1 THEN 'pushed' ELSE 'created' END
    ELSE (ARRAY['created', 'pushed', 'read', 'commented', 'reviewed', 'adopted', 'updated', 'merged'])
      [1 + (j + p.number) %% 8]
  END AS role) r
CROSS JOIN LATERAL (SELECT r.role, CASE
    WHEN p.number %% {NO_TASK_EVERY} = 0 THEN 3 * ((p.number + j) %% 666) + 3
    WHEN j = 1 AND r.role = 'pushed' THEN 3 * ((p.number * 7) %% 666) + 2
    ELSE 1 + (p.number * 7 + j * 13) %% {TASKS}
  END AS t) k
WHERE p.org_id = %(org)s;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, {_task("1 + p.number %% " + str(TASKS))}, 'title', %(now)s
FROM hub.core_pull p WHERE p.org_id = %(org)s AND p.number %% 17 = 1 AND p.number %% {NO_TASK_EVERY} <> 0;
ALTER TABLE hub.core_pull_task ENABLE TRIGGER core_pull_task_claims;
UPDATE hub.core_pull p SET claimed = hub.core_pull_claimed_now(p.repo_id, p.number, p.org_id),
  responsible_task = hub.core_pull_responsible_now(p.repo_id, p.number, p.org_id, p.title)
WHERE p.org_id = %(org)s AND p.number %% {NO_TASK_EVERY} <> 0;
"""
"""The tasks and links (module docstring); `NO_TASK_EVERY` makes the pull requests without a responsible task. The
trigger `core_pull_task_claims` reads a pull request's claim and responsible task again for each of the 300,000 links,
which took most of the seed's time (a test's 180 s ended while it was still seeding): the bulk inserts run without it,
and the same two functions then set both once per pull request."""


def job_summary(line: str) -> None:
    """Append `line` to the job summary of the GitHub Actions step that runs the test (the file `GITHUB_STEP_SUMMARY`
    names), nothing outside such a step: the heavy suite runs pytest without `-rP`, so the printed figures of a passing
    test never reach its log, while the job summary of the run shows them (ADR-1191 section 2: the time of each
    request)."""
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with Path(target).open("a", encoding="utf-8") as summary:
            summary.write(line + "\n")
