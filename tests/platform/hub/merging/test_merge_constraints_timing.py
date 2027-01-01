"""U-HUB-merging (timing, ADR-1316 D-7, ADR-1660 amendment of 2026-12-19, ADR-1191): every route of the merge
constraints answers each call within the maximum in the hub's process, on a real PostgreSQL, and every statement of the
executor's check (`constraints.KeptCriteria`) stays below the maximum.

Volume: 300,000 events of the measured workgroup's scope (`prompt`), all after its settings events, so a read of the
selected settings event that walks the scope backwards would pass all of them (the stored state names the event, and
two primary keys answer it); 20,000 settings events of 20,000 other workgroup scopes, each with its kept constraints
(`hub.wg_merge_constraints`) and its stored state, a quarter of them stale and nobody told, 20,000 merge requests of
other workgroups, 20,000 ordered merges of one workgroup refused only for its constraints, and the measured request's
pull request with its kept facts and 60 check runs of its head among 20,000 check runs of other heads.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`, `Bench`), every one of `CALLS` calls of each route below the maximum (section 1); the 99th percentile
and the median are printed only as an aid for reports. A new publication is measured on a fresh settings event each
call, written through the owner's connection outside the timer; the refusal `settings_stale` and the unchanged
repetition are measured as well, and the refusals of the binding to the settings' author: a person who did not write the
event (`not_settings_author`), that person's other constraints that dispute the author's (the dispute committed, then
`constraints_mismatch`) and a publication for a disputed event. No device publishes them (KONZEPT E-88). The
statements of the check are executed `JOB_CALLS` times each, and auto-merge's read of the workgroups it may hand
over (`constraints.JUDGED`) for `REPORT_WORKGROUPS` workgroups at once, about half of them judged.

The timed test runs only in a measuring run of the response times (ADR-3753). That the selected settings event is read
by primary keys is judged in every test run by `test_the_selected_settings_event_is_read_by_primary_keys`, on 4,000
events and without a clock."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from agent_hub.mergepolicy import constraints
from agent_hub.merging import resume
from agent_hub.notifications import constraints as alarm
from agent_hub.profiles.model import ORCHESTRATOR
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, pull, repo_id
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

SCOPE_EVENTS, OTHER_SCOPES = 300_000, 20_000
VOLUME = f"""
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref, epoch, ts, lh,
  header_text, ct, sig, size, received_at)
SELECT %(wg)s, %(start)s + n, {V7}, 'wg', %(org)s, %(wg)s, %(user)s, 'user', 'prompt', 'r', 1, now(), 0, '', '',
  %(sig)s, 0, now() FROM generate_series(1, {SCOPE_EVENTS}) n;
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref, epoch, ts, lh,
  header_text, ct, sig, size, received_at)
SELECT w, 1, {V7}, 'wg', %(org)s, w, %(user)s, 'user', 'settings.workgroup', '', 1, now(), 0, '', '', %(sig)s, 0, now()
  FROM (SELECT {V7} AS w FROM generate_series(1, {OTHER_SCOPES}) n) others;
INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile,
  checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by, published_at)
SELECT e.scope_id, e.org_id, 1, e.id, 0, 'review', true, 1, get_byte(uuid_send(e.scope_id), 15) %% 2 = 0,
  ARRAY['main', 'release/*'], 'user', %(user)s, now()
  FROM hub.event e WHERE e.kind = 'settings.workgroup' AND e.scope_id <> %(wg)s;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin, policy_version,
  idempotency_key, state, created_at, updated_at, ended_at, reason)
SELECT {V7}, {V7}, {V7}, 'dfxswiss/app', n, 'develop', repeat('a', 40), 'hub', 'auto_merge', 'v1', 'other-key-' || n,
  'refused', now(), now(), now(), 'assessment_failed' FROM generate_series(1, 20000) n;
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, %(repo)s, CASE WHEN n <= 60 THEN %(head)s ELSE md5(n::text) || repeat('0', 8) END,
  'check_run', 'check-' || n, 'completed', 'success', n, now() FROM generate_series(1, 20000) n;
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, created_at, updated_at, ended_at, reason, blockers)
SELECT {V7}, %(org)s, %(held)s, 'dfxswiss/held', n, 'develop', repeat('a', 40), 'user', %(user)s, 'api', {V7}, 'v1',
  'held-key-' || n, 'refused', now(), now(), now(), 'assessment_failed',
  ARRAY['merge_criteria', 'merge_criteria_stale'] FROM generate_series(1, 20000) n;
UPDATE hub.wg_merge_constraints_state SET state = 'stale', newest_seq = 2, since = now(), held_since = now()
  WHERE wg_id <> %(wg)s AND get_byte(uuid_send(wg_id), 14) %% 4 = 0;
ANALYZE hub.wg_merge_constraints_state;
ANALYZE hub.event;
ANALYZE hub.wg_merge_constraints;
ANALYZE hub.merge_request;
ANALYZE hub.core_check
"""
SEEDED = (
    "hub.event",
    "hub.wg_merge_constraints",
    "hub.wg_merge_constraints_state",
    "hub.merge_request",
    "hub.core_check",
)
HELD_WG = UUID("01a2cddd-0000-7000-8000-000000000001")
"""The workgroup whose 20,000 ordered merges were refused only for its constraints."""
EPOCH, LATER = datetime(1970, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC)
NUMBER = 77
JOB_CALLS = 200
"""Executions of each statement of the executor's check, as many as the calls of a route: `figures` takes the 99th
percentile by the exclusive method, which over 50 values lies beyond the slowest one."""
REPORT_WORKGROUPS = 200
"""The workgroups of one report's links that auto-merge's hand-over reads at once (`constraints.JUDGED`): more than a
device's report ever names."""


EVENTS = f"""
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref, epoch, ts, lh,
  header_text, ct, sig, size, received_at)
SELECT w, 10 * i + n, {V7}, 'wg', %(org)s, w, %(user)s, 'user',
  CASE WHEN n <= 1 THEN 'settings.workgroup' ELSE 'prompt' END, '', 1, now() - make_interval(secs => 9 - n), 0, '',
  '', %(sig)s, 0, now()
  FROM unnest(%(wgs)s::uuid[]) WITH ORDINALITY wgs(w, i) CROSS JOIN generate_series(0, 9) n
"""
"""Two settings events of each workgroup, the second signed after the first, and eight prompts after them, no number of
an event in two workgroups."""
CONSTRAINTS = """
INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile,
  checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by, published_at)
SELECT e.wg_id, e.org_id, e.scope_seq, e.id, 0, 'review', true, 1, e.wg_id = %(separate)s, ARRAY['main'], 'user',
  %(user)s, now() FROM hub.event e WHERE e.kind = 'settings.workgroup' AND e.scope_seq %% 10 = 1
"""
"""The constraints of each workgroup, kept for its newest settings event."""


def test_the_selected_settings_event_is_read_by_primary_keys(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`constraints.NEWEST` and `constraints.JUDGED` find the selected settings event of a workgroup in its stored
    state, by the primary key, never by a walk of the scope's events, and `constraints.judged` leaves out the
    workgroup that asks for separate duties."""
    wgs = [UUID(str(uuid7())) for _ in range(400)]
    report = wgs[:10]
    values = {"org": uuid7(), "user": uuid7(), "sig": bytes(64), "wgs": wgs, "separate": wgs[1]}
    for statement in (EVENTS, CONSTRAINTS):
        owner.execute(statement, values)
    owner.execute("ANALYZE hub.event, hub.wg_merge_constraints, hub.wg_merge_constraints_state")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
        for position, wg in enumerate(report, start=1):
            [newest] = writer.execute(constraints.NEWEST, (wg,)).fetchall()
            assert newest[0] == 10 * position + 1  # its own second settings event, though eight events came after it
        assert constraints.judged(writer, report) == {*report} - {wgs[1]}
        for statement, params in ((constraints.NEWEST, (wgs[0],)), (constraints.JUDGED, (report,))):
            plan = " ".join(str(row[0]) for row in writer.execute(f"EXPLAIN {statement}", params))
            assert "wg_merge_constraints_state_pkey" in plan, plan
            assert "Seq Scan" not in plan, plan


HELD_REQUESTS = f"""
INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin, grant_id,
  policy_version, idempotency_key, state, created_at, updated_at, ended_at, reason, blockers)
SELECT {V7}, %(org)s, CASE WHEN n %% 2 = 0 THEN %(held)s ELSE %(other)s END, 'dfxswiss/held', n, 'develop',
  repeat('a', 40), 'user', %(user)s, 'api', {V7}, 'v1', 'held-key-' || n, 'refused', %(at)s, %(at)s, %(at)s,
  'assessment_failed', ARRAY['merge_criteria', 'merge_criteria_stale'] FROM generate_series(1, 4000) n
"""
"""2,000 ordered merges each of two workgroups, refused only for the constraints and all at one instant."""


def enters_at_the_place(plan: list[Any]) -> bool:
    """Whether the plan of `resume._PAGE` enters the index at the pair of end and ID: the pair is a condition of the
    index, not a filter of what was read."""
    lines = [str(row[0]).strip() for row in plan]
    return any(line.startswith("Index Cond:") and "ROW(ended_at, id) > ROW(" in line for line in lines)


def test_a_page_of_refused_merges_enters_its_index_at_the_place(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`resume._PAGE` starts strictly behind the pair of end and ID within `merge_request_held` and needs no sort, also
    when every refusal of the workgroup ended at the same instant; its pages hold each of them once."""
    at = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
    values = {"org": uuid7(), "user": uuid7(), "held": HELD_WG, "other": uuid7(), "at": at}
    owner.execute(HELD_REQUESTS, values)
    owner.execute("ANALYZE hub.merge_request")
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer:
        found: list[UUID] = []
        while page := writer.execute(resume._PAGE, (HELD_WG, at, found[-1] if found else resume.FIRST, 300)).fetchall():
            found += [row[0] for row in page]
        assert len(found) == 2000
        assert found == sorted(set(found))
        params = (HELD_WG, at, found[999], resume.PER_PASS)
        rows = writer.execute(f"EXPLAIN {resume._PAGE}", params).fetchall()
    plan = " ".join(str(row[0]) for row in rows)
    assert "merge_request_held" in plan, plan
    assert enters_at_the_place(rows), plan
    assert "Sort" not in plan, plan
    assert "Seq Scan" not in plan, plan


def body(seq: int, event: str | None) -> dict[str, Any]:
    return {
        "scope_seq": seq,
        "event_id": event,
        "merge_criteria": {
            "passed_verdicts": 0,
            "verdict_profile": "review",
            "checks_green": True,
            "github_approvals": 1,
        },
        "separate_duties": False,  # the measured request passes: separate duties are never met on the hub
        "protected_branches": ["main", "release/*"],
    }


REF = constraints.reference(constraints.Constraints(0, "review", True, 1, False, ("main", "release/*")))
"""The signed `ref` of a settings event with the constraints of `body`: the measured publications are compared with
it."""


def other(seq: int, event: str | None) -> dict[str, Any]:
    """Other constraints than `body` for the same event: a publication that disputes the kept ones."""
    return {**body(seq, event), "merge_criteria": {**body(seq, event)["merge_criteria"], "github_approvals": 0}}


def answered(response: Any, status: int) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def prepare(checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Bench:
    """Seed the volume, the measured request and its facts, and put the timer around the app (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene_, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    pull(checkpoints, NUMBER)
    [(start,)] = desk.rows("SELECT COALESCE(max(scope_seq), 0) FROM hub.event WHERE scope_id = %s", desk.wg)
    values = {
        "wg": str(desk.wg),
        "org": str(desk.org),
        "user": scene_.writer.id,
        "held": HELD_WG,
        "sig": bytes(64),
        "start": int(start) + 1,  # the settings event below takes the first number
        "repo": repo_id(checkpoints),
        "head": HEAD,
    }
    latest: dict[str, Any] = {}

    agent = stored_agent(hub, UUID(scene_.writer.id))  # the writer's own connected agent (`constraints.OWN_AGENT`)

    def settings_event(kind: str = "user") -> None:
        event = uuid7()
        owner.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
            " epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT %(wg)s, max(scope_seq) + 1, %(id)s, 'wg',"
            " %(org)s, %(wg)s, %(author)s, %(kind)s, 'settings.workgroup', %(ref)s, 1, clock_timestamp(), 0, '', '',"
            " %(sig)s, 0, clock_timestamp() FROM hub.event WHERE scope_id = %(wg)s",
            {
                **values,
                "id": event,
                "author": agent.agent_id if kind == "agent" else scene_.writer.id,
                "kind": kind,
                "ref": REF,
            },
        )
        [(seq,)] = owner.execute(
            "SELECT scope_seq FROM hub.event WHERE scope_id = %s AND id = %s", (desk.wg, event)
        ).fetchall()
        latest.update(seq=int(seq), event=str(event))

    owner.execute(
        "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
        " epoch, ts, lh, header_text, ct, sig, size, received_at) VALUES (%(wg)s, %(start)s, %(id)s, 'wg', %(org)s,"
        " %(wg)s,"
        " %(user)s, 'user', 'settings.workgroup', '', 1, now(), 0, '', '', %(sig)s, 0, now())",
        {**values, "id": uuid7()},
    )
    for statement in VOLUME.split(";"):
        owner.execute(statement, values if "%(" in statement else None)
    settings_event()
    request = uuid7()
    owner.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " policy_version, idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s,"
        " 'develop', %s, 'hub', 'auto_merge', 'v1', 'measured', 'queued', now(), now())",
        (request, desk.org, desk.wg, NUMBER, HEAD),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, %s, now() + interval '1 day')",
        (values["repo"], NUMBER, desk.org, HEAD, Jsonb({"approvals": 1, "heavy_rows_v2": "success"}), hub.clock()),
    )
    path = f"/v1/workgroups/{desk.wg}/merge-constraints"
    writer, reader = scene_.writer.browser, scene_.reader.browser
    stranger = scene_.admin.browser  # a writer who did not write the settings events

    def ticked(call: Any) -> Any:
        def run() -> Any:
            hub.clock.advance(1)  # no two signed requests carry the same time
            return call()

        return run

    def kept_by_author() -> None:
        settings_event()
        hub.clock.advance(1)
        answered(writer.put(path, json=body(latest["seq"], latest["event"])), 200)

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)
    bench.routes = {
        "GET /v1/workgroups/{wg}/merge-constraints": ticked(lambda: answered(reader.get(path), 200)),
        "PUT /v1/workgroups/{wg}/merge-constraints (new)": ticked(
            lambda: answered(writer.put(path, json=body(latest["seq"], latest["event"])), 200)
        ),
        "PUT /v1/workgroups/{wg}/merge-constraints (new, the agent's)": ticked(
            lambda: answered(writer.put(path, json=body(latest["seq"], latest["event"])), 200)
        ),
        "PUT /v1/workgroups/{wg}/merge-constraints (unchanged)": ticked(
            lambda: answered(writer.put(path, json=body(latest["seq"], latest["event"])), 200)
        ),
        "PUT /v1/workgroups/{wg}/merge-constraints (stale)": ticked(
            lambda: answered(writer.put(path, json=body(0, None)), 409)
        ),
        "PUT /v1/workgroups/{wg}/merge-constraints (not author)": ticked(
            lambda: answered(stranger.put(path, json=body(latest["seq"], latest["event"])), 409)
        ),
        "PUT /v1/workgroups/{wg}/merge-constraints (disputed)": ticked(
            lambda: answered(stranger.put(path, json=other(latest["seq"], latest["event"])), 409)
        ),
        "PUT /v1/workgroups/{wg}/merge-constraints (disputed already)": ticked(
            lambda: answered(stranger.put(path, json=other(latest["seq"], latest["event"])), 409)
        ),
    }
    bench.resets = {
        "PUT /v1/workgroups/{wg}/merge-constraints (new)": settings_event,
        "PUT /v1/workgroups/{wg}/merge-constraints (new, the agent's)": lambda: settings_event("agent"),
        "PUT /v1/workgroups/{wg}/merge-constraints (not author)": settings_event,
        "PUT /v1/workgroups/{wg}/merge-constraints (disputed)": kept_by_author,
    }
    bench.task = str(request)
    bench.session = str(agent.agent_id)
    return bench


@pytest.mark.timing
def test_every_route_and_statement_of_the_merge_constraints_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, monkeypatch)
    quiet(migrated_db, *SEEDED)
    measured = {name: bench.measure(name) for name in bench.routes}
    hub, wg = checkpoints.outbox.hub, checkpoints.outbox.desk.wg
    bench.resets["PUT /v1/workgroups/{wg}/merge-constraints (disputed)"]()  # undisputed, kept by the author
    others = owner.execute(
        "SELECT wg_id FROM hub.wg_merge_constraints WHERE wg_id <> %s LIMIT %s", (wg, REPORT_WORKGROUPS - 1)
    ).fetchall()
    report = [UUID(str(wg)), *(UUID(str(row[0])) for row in others)]
    named: dict[str, Any] = {"wg": wg, "org": checkpoints.outbox.desk.org, "base": "develop"}
    named |= {"repo": "dfxswiss/agent", "number": NUMBER}
    statements: dict[str, tuple[str, Any]] = {
        "constraints.NEWEST": (constraints.NEWEST, (wg,)),
        "constraints.KEPT": (constraints.KEPT, (bench.task,)),
        "constraints.FACTS": (constraints.FACTS, (bench.task,)),
        # the same judgement before a release is ordered (`hold_before_order`)
        "constraints.KEPT_BEFORE": (constraints.KEPT_BEFORE, named),
        "constraints.FACTS_BEFORE": (constraints.FACTS_BEFORE, named),
        # auto-merge's hand-over: the workgroups of one report's links at once (`store._judged`)
        "constraints.JUDGED": (constraints.JUDGED, (report,)),
        # why their constraints are not current, read once per report or refused request
        "constraints.CAUSES": (constraints.CAUSES, (report,)),
        # whether the settings event's author is an agent of the publishing person
        "constraints.OWN_AGENT": (
            constraints.OWN_AGENT,
            (bench.session, checkpoints.scene.writer.id, ORCHESTRATOR),
        ),
        # the admins the notification worker tells (`agent_hub.notifications.constraints.rule`)
        "notifications.constraints.STATE": (alarm._STATE, (wg,)),
        "notifications.constraints.ADMINS": (alarm._ADMINS, (wg,)),
        # what every pass of `automerge.hub_decide` asks: whom to tell, and which refused merges to take up again
        "notifications.constraints.UNTOLD": (alarm._UNTOLD, (LATER, alarm.PER_PASS)),
        "resume.RESTS": (resume._RESTS, (resume.WORKGROUPS,)),
        "resume.PAGE": (resume._PAGE, (HELD_WG, EPOCH, resume.FIRST, resume.PER_PASS)),
    }
    with hub.pool.connection() as connection:
        for name, (statement, params) in statements.items():
            durations = []
            for _ in range(JOB_CALLS):
                with connection.transaction(force_rollback=True):
                    started = time.perf_counter()
                    assert connection.execute(statement, params).fetchall()
                    durations.append(time.perf_counter() - started)
            measured[name] = durations
        plan = connection.execute(f"EXPLAIN {constraints.NEWEST}", (wg,)).fetchall()
        assert "wg_merge_constraints_state_pkey" in " ".join(str(row[0]) for row in plan)
        plan = connection.execute(f"EXPLAIN {constraints.JUDGED}", (report,)).fetchall()
        assert "wg_merge_constraints_state_pkey" in " ".join(str(row[0]) for row in plan)
        plan = connection.execute(f"EXPLAIN {resume._PAGE}", (HELD_WG, EPOCH, resume.FIRST, resume.PER_PASS)).fetchall()
        assert "merge_request_held" in " ".join(str(row[0]) for row in plan)
        assert enters_at_the_place(plan)
        judged = constraints.judged(connection, report)
        assert report[0] in judged  # about half of the others ask for separate duties
        assert 0 < len(judged) < len(report)
    # the calls advanced the hub's clock: the facts are built again for the check of the measured request
    owner.execute("UPDATE hub.core_pull_facts SET built_at = %s WHERE number = %s", (hub.clock(), NUMBER))
    with hub.pool.connection() as connection:
        found = constraints.KeptCriteria(hub.clock)(connection, _pinned(bench.task))
    assert found is None  # the measured request passes every kept constraint
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}


def _pinned(request: str) -> Any:
    from agent_hub.merging.policy import Pinned  # noqa: PLC0415

    return Pinned(request, "dfxswiss/agent", NUMBER, "develop", HEAD, "v1", 0, origin="auto_merge", person=False)
