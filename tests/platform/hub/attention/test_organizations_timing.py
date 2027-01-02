"""U-HUB-attention (the other organizations, timing, ADR-1191 section 2): every single `GET
/v1/me/attention/organizations` and every statement of it and of its job `attention.organizations` stays within the
maximum.

Volume (synthetic): the person is a member of `ORGS` further organizations with `MEMBERS` other members each and reads
`WORKGROUPS` workgroups in each; `TASKS` tasks lie over these workgroups, half of them closed, and the first
organization holds `LARGE` more, half of them closed today. The first pass of the job counts all of it from the one mark
of everybody; then each of these persons names a start of the day, which the job counts in every organization."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.attention import organizations
from agent_hub.crypto.encoding import format_time
from agent_hub.http import limits, maximum, timing
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

PATH = "/v1/me/attention/organizations"
"""Written here, where `scripts/measure_response_time.py` finds the test that measures the route."""
ORGS, MEMBERS, WORKGROUPS, TASKS, LARGE = 200, 20, 5, 40_000, 40_000
CALLS = 60
BOUND_MS = maximum.DEFAULT_MS
ORG = "('00000000-0000-7000-9000-' || lpad({}::text, 12, '0'))::uuid"
WG = "('00000000-0000-7000-a000-' || lpad({}::text, 12, '0'))::uuid"
PERSON = "('00000000-0000-7000-b000-' || lpad({}::text, 12, '0'))::uuid"
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
PLACE = "CASE WHEN n > %(tasks)s THEN 1 ELSE 1 + n %% %(orgs)s END"
SEEDED = ("hub.org", "hub.org_member", "hub.wg", "hub.wg_access", "hub.task", "hub.task_attention")
VOLUME = f"""
INSERT INTO hub.org SELECT (jsonb_populate_record(NULL::hub.org, to_jsonb(s) || jsonb_build_object(
  'id', {ORG.format("o")}, 'default_wg', {WG.format("(o * 100)")},
  'created_at', s.created_at + make_interval(mins => o)))).*
  FROM hub.org s CROSS JOIN generate_series(1, %(orgs)s) o WHERE s.id = %(org)s;
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT {ORG.format("o")}, CASE WHEN m = 0 THEN %(user)s::uuid ELSE {PERSON.format("m")} END, 'user', 'member', 1
  FROM generate_series(1, %(orgs)s) o CROSS JOIN generate_series(0, %(members)s) m;
INSERT INTO hub.wg (id, org_id, is_default, created_seq)
SELECT {WG.format("(o * 100 + w)")}, {ORG.format("o")}, w = 0, 1
  FROM generate_series(1, %(orgs)s) o CROSS JOIN generate_series(0, %(wgs)s - 1) w;
INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq)
SELECT w.id, m.principal_id, 'write', 1 FROM hub.wg w JOIN hub.org_member m ON m.org_id = w.org_id
  WHERE w.org_id < {ORG.format("1000000")};
CREATE TEMP TABLE seed AS SELECT n, {V7} AS id, {PLACE} AS o, n / %(orgs)s %% %(wgs)s AS w,
  n / %(orgs)s %% 2 = 0 AS closed,
  CASE WHEN n > %(tasks)s THEN %(now)s - make_interval(secs => n %% 7200)
  ELSE %(now)s - make_interval(mins => n) END AS at
  FROM generate_series(1, %(tasks)s + %(large)s) n;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)
SELECT id, {ORG.format("o")}, {WG.format("(o * 100 + w)")}, %(user)s, CASE WHEN closed THEN 'closed' ELSE 'idle' END,
  at, at, at, CASE WHEN closed THEN at END FROM seed;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT id, {ORG.format("o")}, {WG.format("(o * 100 + w)")}, %(user)s,
  CASE WHEN closed THEN 'done' ELSE 'needs_decision' END,
  CASE WHEN closed THEN 'closed' ELSE (ARRAY['question', 'merge', 'assigned'])[1 + n %% 3] END, at, 1, 0, 0, at
  FROM seed
"""


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_other_organizations_stay_below_the_maximum(
    situation: Situation, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the test measures the reads, not the rate limit of one browser session (`agent_hub.http.limits`)
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, writer, now = situation.hub, situation.scene.writer, situation.hub.clock()
    values = {"org": situation.desk.org, "user": writer.id, "now": now, "orgs": ORGS, "members": MEMBERS}
    values |= {"wgs": WORKGROUPS, "tasks": TASKS, "large": LARGE}
    for statement in VOLUME.split(";"):
        owner.execute(statement, values)
    # the marks of the seed stand for what the migrations leave: one of everybody in each queue
    owner.execute("TRUNCATE hub.attention_org_due, hub.attention_org_done_due")
    owner.execute("INSERT INTO hub.attention_org_due DEFAULT VALUES")
    quiet(migrated_db, *SEEDED, "hub.attention_org_due", "hub.attention_org_done_due")
    kept = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", kept)
    drain = timing.owned("job", organizations.JOB, organizations.drain)
    assert drain(hub.app.state.hub) == 2
    quiet(migrated_db, "hub.attention_org_total")
    for _ in range(5):  # a task of the largest organization moved, as between two passes of a busy hub
        owner.execute(
            "UPDATE hub.task_attention SET category = 'working', reason = 'working' WHERE task_id = (SELECT task_id"
            f" FROM hub.task_attention WHERE org_id = {ORG.format(1)} AND reason = 'question' LIMIT 1)"
        )
        assert drain(hub.app.state.hub) == 1
    # the same start for every other member, and the one the person's browser names by its request
    since = format_time(now - timedelta(hours=24))
    owner.execute(
        "INSERT INTO hub.attention_org_day (person_id, since, asked_at)"
        f" SELECT {PERSON.format('m')}, %s, now() FROM generate_series(1, %s) m",
        (now - timedelta(hours=24), MEMBERS),
    )
    named = {"of": "done", "without": situation.desk.org, "since": since}
    assert writer.browser.get(PATH, params=named).json()["total"] is None
    assert drain(hub.app.state.hub) == MEMBERS + 1
    quiet(migrated_db, "hub.attention_org_day", "hub.attention_org_done")
    for _ in range(5):  # a closed task moves the starts of everybody who reads its workgroup
        owner.execute(
            "UPDATE hub.task_attention SET category = 'done', reason = 'closed' WHERE task_id = (SELECT task_id"
            f" FROM hub.task_attention WHERE org_id = {ORG.format(1)} AND reason = 'question' LIMIT 1)"
        )
        assert drain(hub.app.state.hub) >= 1

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    first = writer.browser.get(PATH, params={"of": "open", "without": situation.desk.org}).json()
    most = writer.browser.get(
        PATH, params={"of": "open", "without": situation.desk.org, "sort": organizations.MOST}
    ).json()
    asked: dict[str, dict[str, Any]] = {
        "finished today": {"of": "done", "since": since},
        "finished today, the most tasks first": {"of": "done", "since": since, "sort": organizations.MOST},
        "the next page, the most tasks first": {
            "of": "open",
            "sort": organizations.MOST,
            "before": most["next_before"],
        },
        "the most tasks first": {"of": "open", "sort": organizations.MOST},
        "the next page": {"of": "open", "before": first["next_before"]},
        "the first page": {"of": "open"},
    }
    slow = {}
    for name, query in asked.items():
        took = []
        for _ in range(CALLS):
            response = writer.browser.get(PATH, params={"without": situation.desk.org, **query})
            assert response.status_code == 200, response.text
            took.append(timer.seen[-1] * 1000)
        answer = response.json()
        assert len(answer["rows"]) == organizations.PAGE_MAX
        print(f"ms {name}: max {max(took):.1f}, median {sorted(took)[CALLS // 2]:.1f}, total {answer['total']}")
        if max(took) >= BOUND_MS:
            slow[name] = max(took)
    assert first["total"] == ORGS
    found = kept.snapshot()
    statements = [item for item in found.statements if "organizations" in item.owner]
    assert {item.owner for item in statements} == {f"GET {PATH}", f"job {organizations.JOB}"}
    for item in sorted(statements, key=lambda entry: -entry.largest)[:8]:
        print(f"statement {item.largest * 1000:.2f} ms x{item.count} ({item.owner}): {item.shape.text[:120]}")
    assert (slow, found.failures) == ({}, 0)
    late = [item for item in statements if item.largest * 1000 >= BOUND_MS]
    assert not late, late
