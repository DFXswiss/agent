"""ADR-1191 section 6 (owner's rule of 2026-12-30: every request within the maximum response time of its endpoint): the
hub calls ADR-1148 adds to or changes answer every single request within the maximum at a volume like production's, and
so does every statement behind them.

- `GET /v1/tasks/{task}` of a held task (`urgency_hold`: the open hold and the stored figure of its organization,
  `agent_hub.urgency.store.task_hold`).
- `GET /v1/me/subscriptions/summary`, once without a variant and once per variant as the page reads it
  (`urgency_holds`: the held tasks of the caller's organizations and their stored figures, `store.summary_holds`).
- `PUT /v1/tasks/{task}/fields` that changes the urgency of a held task: the request only records the change, the
  decision runs right after the answer on the notification worker (`agent_hub.urgency.task_fields`,
  `agent_hub.urgency.signals`); that decision is reported beside the calls, not bound (no call).
- The statements behind them and behind the attention derivation of a held task (`store.held_sessions`,
  `store.task_hold`, `store.summary_holds`, `attention.store.refresh`, the decision's read `rule.kept_figure`, the
  devices of the live main sessions `rule.DEVICES`), each on its own, and the job's pass of one organization and its
  figures of one organization (`rule.org_figures`; reported, not bound).
- The calls that decide accesses: placement, consent, a change of the task's model, of the owner's settings, a
  credential store and an outbox push, with several live sessions of one owner in one organization, in two scenarios
  (ADR-1191 section 6: an open call must not become slower). STEADY, every session's order stays as it is in the
  call: with nothing held (`test_steady_decision_calls_with_nothing_held`) and with every session held and staying
  held (`test_steady_decision_calls_with_every_session_held`, in `test_timing_held.py`). CHANGE, the outbox push
  changes the order of every session (`test_change_decision_call`, in `test_timing_held.py`): a reading that uses
  the subscription up begins a quota wait of every session and the next one ends it - on the base's own code by that
  mechanism alone. With the rule a request only reads it
  (ADR-1148 section 4 point 4): where the quota wait would end the hold of a session, the request keeps the held order
  and leaves the end of the hold to the decision after its answer. Each row also names the access rows and the audit
  rows a request writes.

The volume (`VOLUME`) is that of the largest workgroup: `TASKS` tasks with `SESSIONS_PER_TASK` main sessions each
(200,000 sessions), a hold that ended for every second session (100,000 rows of `hub.urgency_hold`), `OPEN` live main
sessions held now, and `SUBSCRIPTIONS` further subscriptions released for the organization with a reading each, so the
figure is computed over as many rows as an organization has. Each request is measured on its own, from the client's
call to its answer through the hub app (signature and rights, the worker thread, every statement, the JSON answer and
the client's contract check, so the figure is an upper bound of section 2), and every single one must hold the bound -
no percentile and no second round (ADR-1191 section 2). Each call is sent once as a warm-up first, which is not
measured; every request after it is measured exactly once. Marked `timing`: it runs only in a measuring run
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import dataclasses
import secrets
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import store as attention
from agent_hub.config import HubConfig, load_config
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.features import Switches
from agent_hub.http import maximum, timing
from agent_hub.models import access
from agent_hub.notifications import signals as worker
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import lock_task
from agent_hub.urgency import jobs, rule
from agent_hub.urgency import store as urgency
from tests.platform.hub.conftest import HubDatabase, hub_environ, real_decisions
from tests.platform.hub.models.candidate_support import PROGRAM, pin
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import OPUS, _further, org_further
from tests.platform.hub.orgs.support import REGISTERED, Actor
from tests.platform.hub.quiet import quiet
from tests.platform.hub.urgency.support import now, recorded, started, subject
from tests.platform.hub.usage.support import window

SUBSCRIPTION = "claude_subscription"
"""The kind of a subscription record (the credential store's kind of `test_occasions`)."""

pytestmark = pytest.mark.timing

BOUND_MS = maximum.DEFAULT_MS
TASKS = 20_000
SESSIONS_PER_TASK = 10
"""200,000 main sessions of the workgroup."""
OPEN = 2_000
"""Live main sessions held now (one per task of the first `OPEN` tasks)."""
SUBSCRIPTIONS = 20
"""Subscriptions of each agent program the organization's sessions may use, each read once: further ones released for
it, and those of the second program it holds, the first of them its primary record."""
ROUNDS = 30
"""Measured requests of each call."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
VOLUME = f"""
CREATE TEMP TABLE volume_task AS SELECT {V7} AS id, i FROM generate_series(1, {TASKS}) i;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, 'idle', now() - make_interval(days => 1 + i %% 300),
  now() - make_interval(hours => i %% 2000), now() - make_interval(hours => i %% 2000) FROM volume_task;
CREATE TEMP TABLE volume_session AS SELECT {V7} AS id, t.id AS task_id, t.i, s
  FROM volume_task t CROSS JOIN generate_series(1, {SESSIONS_PER_TASK}) s;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)
SELECT id, task_id, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, %(device)s::uuid, 0,
  CASE WHEN s = 1 AND i <= {OPEN} THEN 'idle' ELSE 'stopped' END,
  now() - make_interval(hours => 100 - s), CASE WHEN s = 1 AND i <= {OPEN} THEN NULL
  ELSE now() - make_interval(hours => 99 - s) END FROM volume_session;
INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent, measured_at,
  held_at, released_at, release_cause, release_percent)
SELECT {V7}, id, task_id, %(org)s::uuid, 'normal', 6, 'general', 4.5, now() - make_interval(hours => 100 - s),
  now() - make_interval(hours => 100 - s), now() - make_interval(hours => 99 - s), 'figure', 7.5
FROM volume_session WHERE s %% 2 = 0;
INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent, measured_at,
  held_at)
SELECT {V7}, id, task_id, %(org)s::uuid, 'normal', 6, 'general', 4.5, now() - make_interval(mins => 5),
  now() - make_interval(mins => 5)
FROM volume_session WHERE s = 1 AND i <= {OPEN};
INSERT INTO hub.session_access (session_id, seq, kind, source, cause, applied, decided_at)
SELECT id, 1, 'subscription', 'shared', '{{}}', true, now() - make_interval(hours => 100 - s) FROM volume_session;
ANALYZE hub.task, hub.session, hub.session_access, hub.urgency_hold
"""
"""The history of `TASKS` further tasks of the workgroup (module docstring)."""
SEEDED = ("hub.task", "hub.session", "hub.session_access", "hub.urgency_hold")
"""The tables `VOLUME` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING): without
it the server's checkpoints and autovacuum of the 200,000 seeded sessions fell into the measured calls (staging
a97edc83, run 50267049231 on the x86_64 runners: `placement (decide_placed)` 157.3 and 106.9 ms where it takes 22 to
26 ms on a quiet server; with autovacuum started at once after the seed, `autovacuum_naptime` 1 s, its slowest call
doubled to 49.5 ms on a 4-core machine)."""


@pytest.fixture
def hub_config(scene_db: HubDatabase, start_credit: str, switches: Switches | None) -> HubConfig:
    """The billing suites' hub configuration with the feature switches of the test."""
    config = load_config(
        hub_environ(
            scene_db,
            AGENT_HUB_BILLING_START_CREDIT_USD=start_credit,
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="",
        )
    )
    return config if switches is None else dataclasses.replace(config, features=switches)


def timed(call: Callable[[], Any]) -> float:
    """The time of one call in ms."""
    start = time.perf_counter()
    call()
    return (time.perf_counter() - start) * 1000


def measured(call: Callable[[], Any], after: Callable[[], Any] = lambda: None) -> list[float]:
    """One warm-up, then `ROUNDS` calls measured each on its own; `after` runs after each call, outside its measure
    (the wait for the notification worker's decisions after the call's answer)."""
    call()
    after()
    found = []
    for _ in range(ROUNDS):
        found.append(timed(call))
        after()
    return found


WORKER = tuple(f"signal {lane}" for lane in worker.LANES)
"""The owners of the notification worker's statements in the hub's recording, one per lane
(`agent_hub.notifications.signals`)."""


def worker_figures() -> tuple[int, int, float]:
    """The statements of the notification worker the hub recorded so far: their count, how many took over the maximum
    and the longest in ms (`agent_hub.http.timing`)."""
    found = [item for item in timing.TIMINGS.snapshot().statements if item.owner in WORKER]
    return (
        sum(item.count for item in found),
        sum(item.over for item in found),
        max((item.largest for item in found), default=0.0) * 1000,
    )


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.usefixtures("bound")
def test_every_call_and_statement_holds_the_bound(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    for _ in range(SUBSCRIPTIONS):
        _further(keys, keys.bill.scene.writer.id, 95.0)
    for number in range(SUBSCRIPTIONS):
        org_further(keys, keys.bill.scene.admin, 95.0, PROGRAM, primary=number == 0)
    task, session = started(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER, PROGRAM_RECORDS],
        session,
    )
    assert recorded(keys, subject(keys, session, task), 5.0).hold
    [(wg, user, device)] = keys.rows("SELECT wg_id, owner_id, device_id FROM hub.session WHERE id = %s", session)
    params = {"org": keys.org, "wg": wg, "owner": user, "device": device}
    for statement in VOLUME.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    # the stored figure (ADR-1148 section 7): the job computes it, the reads only read it
    figures_of = {"urgency.sweep (figures, one organization)": measured(lambda: jobs.figures(keys.hub))}
    # the figure of one organization narrowed to the devices of its live main sessions (ADR-1148 amendment of
    # 2026-12-21): the job's work per organization, reported with the job
    with keys.hub.pool.connection() as connection:
        figures_of["urgency.rule.org_figures (one organization)"] = measured(
            lambda: rule.org_figures(connection, UUID(keys.org), now(keys), None)
        )
        found = rule.org_figures(connection, UUID(keys.org), now(keys), None)
        assert {found[variant].accounts for variant in rule.VARIANTS} == {SUBSCRIPTIONS}  # type: ignore[union-attr]
    browser = keys.bill.scene.writer.browser
    assert _ok(browser.get(f"/v1/tasks/{task}"))["urgency_hold"]["session_id"] == session
    [held] = _ok(browser.get("/v1/me/subscriptions/summary"))["urgency_holds"]["orgs"]
    assert held["held"] == OPEN + 1
    urgencies = iter(["low", "high"] * ROUNDS)
    figures: dict[str, list[float]] = {
        "GET /v1/tasks/{task}": measured(lambda: _ok(browser.get(f"/v1/tasks/{task}"))),
        "GET /v1/me/subscriptions/summary": measured(lambda: _ok(browser.get("/v1/me/subscriptions/summary"))),
        "GET /v1/me/subscriptions/summary?variant=general": measured(
            lambda: _ok(browser.get("/v1/me/subscriptions/summary", params={"variant": "general"}))
        ),
        "GET /v1/me/subscriptions/summary?variant=fable": measured(
            lambda: _ok(browser.get("/v1/me/subscriptions/summary", params={"variant": "fable"}))
        ),
        "PUT /v1/tasks/{task}/fields (urgency)": measured(
            lambda: _ok(browser.put(f"/v1/tasks/{task}/fields", json={"urgency": next(urgencies)}))
        ),
    }
    with keys.hub.pool.connection() as connection:
        statements: dict[str, Callable[[], Any]] = {
            "urgency.store.task_hold": lambda: urgency.task_hold(connection, task, now(keys)),
            "urgency.store.summary_holds": lambda: urgency.summary_holds(connection, user, now(keys)),
            "attention.store.refresh (held task)": lambda: attention.refresh(connection, task, now(keys), Effects()),
            "urgency.store.held_sessions": lambda: urgency.held_sessions(connection, [UUID(session)]),
            **{
                f"urgency.rule.kept_figure (the decision's read, {variant})": partial(
                    rule.kept_figure, connection, UUID(keys.org), now(keys), variant
                )
                for variant in rule.VARIANTS
            },
            "urgency.rule.DEVICES": lambda: connection.execute(rule.DEVICES, {"org": keys.org}).fetchall(),
        }
        for name, call in statements.items():
            with connection.transaction():
                figures[name] = measured(call)
    # the decision of a session of either program, held by the figure of its own (ADR-1148, both agent programs)
    for variant in ("general", "openai"):
        decided = _live(keys)
        if variant == "openai":
            pin(keys, decided)

        def decide(session: str = decided) -> None:
            with keys.hub.pool.connection() as connection, connection.transaction():
                at = keys.hub.clock()
                # as the jobs decide it, which begin the hold
                access.decide_again(
                    connection, [UUID(session)], at, trigger=access.TIMER, effects=Effects(), after_answer=True
                )

        figures[f"access.decide_again (one session, {variant})"] = measured(decide)
        assert keys.rows("SELECT variant FROM hub.urgency_hold WHERE session_id = %s", decided) == [(variant,)]
    report = "\n".join(
        f"| `{name}` | {ROUNDS} | {sorted(times)[len(times) // 2]:.1f} | {max(times):.1f} |"
        for name, times in {**figures, **figures_of}.items()
    )
    print("\nTIMING\n" + report)
    # the job is no call (ADR-1191 section 3): it is reported, not bound
    assert all(max(times) < BOUND_MS for times in figures.values()), report


LIVE = 10
"""Live main sessions of the owner, each of its own task, on the organization's subscriptions."""
MAINS = 5
"""Live main sessions of one task (a task restarted on several devices or continued in parallel)."""
DECISIONS_VOLUME = VOLUME.replace(f"i <= {OPEN}", "i <= 0")
"""`VOLUME` with every one of its sessions ended: the owner's live sessions are only those of the test."""


def _live(keys: Keys) -> str:
    _task, session = keys.bill.scene.start_session()
    return str(session)


def _mains(keys: Keys, first: str) -> list[str]:
    """`MAINS - 1` further live main sessions of the task of `first`, on its device."""
    added = [str(uuid7()) for _ in range(MAINS - 1)]
    for session in added:
        keys.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, 'idle', created_at FROM hub.session"
            " WHERE id = %s",
            session,
            first,
        )
    return [first, *added]


def _new_record(keys: Keys, writer: Actor, record_id: str) -> dict[str, Any]:
    """The body of `PUT /v1/subscriptions/{id}` for a new subscription record of `writer`, sealed under the owner's
    `CK` epoch 1 and signed by the owner's registered identity (as `tests.platform.hub.models.test_access._sealed`)."""
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        writer.id,
        keys.hub.clock(),
    )
    fields = credential_format.new_header(
        id=record_id,
        owner=writer.id,
        kind=SUBSCRIPTION,
        version=1,
        epoch=1,
        author=writer.id,
        ts=format_time(keys.hub.clock()),
    )
    sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", REGISTERED[writer.id].sig)
    return {"record": sealed, "expected_version": 0}


def _pushes(
    keys: Keys, writer: Actor, sessions: list[str], readings: tuple[float, float]
) -> tuple[Callable[[], None], Callable[[], None]]:
    """The two calls whose decisions run after their commit, through their routes: `POST /v1/device/outbox` with a
    reading of the subscription the sessions run on (`readings` in turn, so the hub decides again for all of them:
    `STEADY_READINGS` leave every order as it is, `CHANGE_READINGS` begin and end a quota wait of every session) and
    `PUT /v1/subscriptions/{id}` with a new record of the owner (the hub decides again for the owner's sessions)."""
    [(record,)] = keys.rows("SELECT DISTINCT key FROM hub.session_access WHERE session_id = ANY(%s)", sessions)
    meter = keys.bill.meter
    used = iter(list(readings) * ROUNDS)

    def push_reading() -> None:
        meter.desk.online(meter.low)  # the polling device is online at its reading
        resets = format_time(keys.hub.clock() + timedelta(hours=3))
        at = format_time(keys.hub.clock())
        body = meter.quota_body(writer.id, window("five_hour", next(used), resets), fetched=at)
        assert meter.status("quota", {**body, "subscription_id": record}, meter.low) == ("ok", None)

    def store_record() -> None:
        record_id = str(uuid7())
        _ok(writer.browser.put(f"/v1/subscriptions/{record_id}", json=_new_record(keys, writer, record_id)))

    return push_reading, store_record


def _job(keys: Keys) -> dict[str, list[float]]:
    """The job's pass at the volume (no call, ADR-1191 section 3: reported, not bound): its statement of the
    organizations to keep (`store.LIVE_ORGS`, over every session and its current order) and the whole pass."""
    params = {"ended": list(urgency.ENDED_STATES), "pooled": sorted(rule.POOLED)}
    with keys.hub.pool.connection() as connection:
        found = {"urgency.store.LIVE_ORGS": measured(lambda: connection.execute(urgency.LIVE_ORGS, params).fetchall())}
    found["urgency.sweep (figures, every organization with a live session on its subscriptions)"] = measured(
        lambda: jobs.figures(keys.hub)
    )
    return found


@pytest.fixture
def bound(keys: Keys) -> Iterator[None]:
    """The hub's configuration bound for the decisions a test makes itself, unbound afterwards."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


STEADY_READINGS = (40.0, 41.0)
"""Readings of the outbox push that leave every session's order as it is."""
CHANGE_READINGS = (100.0, 99.0)
"""Readings of the outbox push that begin (the subscription used up) and end a quota wait of every session."""
HELD_USED = 95.0
"""Use of each further subscription that puts the organization's figure below every threshold but `high`'s (5 %)."""
FREE_USED = 50.0
"""Use of each further subscription that puts the figure above every threshold (50 %): nothing is held."""
WRITES = "SELECT (SELECT count(*) FROM hub.session_access), (SELECT count(*) FROM hub.audit)"
"""The access rows and the audit rows written so far."""


def _writes(keys: Keys, call: Callable[[], Any]) -> tuple[list[float], float, float]:
    """`measured(call)` with the access rows and the audit rows a measured request and the decisions it leaves for
    right after its answer write, on average. The real notification worker makes those decisions
    (`agent_hub.models.pending`); each call's are awaited outside the call's measure."""
    [before] = keys.rows(WRITES)
    count, over, _longest = worker_figures()
    with real_decisions(keys.hub):
        times = measured(call, worker.wait)
    [after] = keys.rows(WRITES)
    # every statement of the worker's decisions holds the bound as well (ADR-1191 section 2)
    counted, overs, longest = worker_figures()
    ran = f"{counted - count} statements, {overs - over} over the maximum"
    print(f"worker after the call: {ran}, longest {longest:.1f} ms")
    assert overs == over, f"{overs - over} statements of the worker over the maximum, the longest {longest:.1f} ms"
    return times, (after[0] - before[0]) / (ROUNDS + 1), (after[1] - before[1]) / (ROUNDS + 1)


def _held(keys: Keys, sessions: list[str]) -> int:
    """How many of `sessions` have an open hold."""
    [(count,)] = keys.rows(
        "SELECT count(*) FROM hub.urgency_hold WHERE session_id = ANY(%s) AND released_at IS NULL", sessions
    )
    return int(count)


def _report(figures: dict[str, tuple[list[float], float, float]]) -> str:
    return "\n".join(
        f"| `{name}` | {ROUNDS} | {sorted(times)[len(times) // 2]:.1f} | {max(times):.1f} | {rows:.1f} | {audits:.1f} |"
        for name, (times, rows, audits) in figures.items()
    )


def _scene(
    keys: Keys,
    owner: psycopg.Connection[Any],
    used: float,
    database: HubDatabase,
    subscriptions: int = SUBSCRIPTIONS,
) -> tuple[Actor, str, list[str]]:
    """The scene of the decision calls at production's volume: `LIVE` + `MAINS` live sessions of one owner in one
    organization on its subscriptions, `subscriptions` further subscriptions each used `used` percent, every order
    decided and - with the rule - the figure kept by the job and the decisions made again on it; the seeded tables of
    `database` quieted last (`SEEDED`)."""
    writer = keys.bill.scene.writer
    for _ in range(subscriptions):
        _further(keys, writer.id, used)
    first = _live(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER, "task.model"],
        first,
    )
    [(wg, user, device, task)] = keys.rows(
        "SELECT wg_id, owner_id, device_id, task_id FROM hub.session WHERE id = %s", first
    )
    params = {"org": keys.org, "wg": wg, "owner": user, "device": device}
    for statement in DECISIONS_VOLUME.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)
    mains = _mains(keys, first)
    sessions = [*mains, *(_live(keys) for _ in range(LIVE))]
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, sessions, keys.hub.clock(), trigger=access.TIMER, effects=Effects())  # type: ignore[arg-type]
    assert jobs.figures(keys.hub) == 1  # urgency only: the job keeps the figure the decisions read
    with keys.hub.pool.connection() as connection, connection.transaction():  # urgency only
        access.decide_again(  # urgency only
            connection,  # urgency only
            sessions,  # type: ignore[arg-type]  # urgency only
            keys.hub.clock(),  # urgency only
            trigger=access.TIMER,  # urgency only
            effects=Effects(),  # urgency only
            after_answer=True,  # urgency only
        )  # urgency only
    quiet(database, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return writer, str(task), sessions


def _steady(keys: Keys, writer: Actor, task: str, sessions: list[str]) -> dict[str, tuple[list[float], float, float]]:
    """The calls that decide accesses with every session's order staying as it is: the settings and the model in turn,
    the urgency between `low` and `normal` (both above the figure of `HELD_USED`, so a held task stays held), a
    credential store and readings `STEADY_READINGS` of the subscription the sessions run on; then consent and
    placement of new sessions."""
    push_reading, store_record = _pushes(keys, writer, sessions, STEADY_READINGS)
    browser = writer.browser
    fallbacks = iter([True, False] * ROUNDS)
    models = iter([OPUS, None] * ROUNDS)
    urgencies = iter(["low", "normal"] * ROUNDS)

    def put_settings() -> None:
        fallback = next(fallbacks)
        body = {"model_access": "auto", "model_id": None, "locale": "en"}
        fallback_body = {"own_to_dfx": fallback, "operator_to_platform": fallback}
        _ok(browser.put("/v1/me/settings", json={**body, "fallback": fallback_body}))

    figures = {
        f"PUT /v1/me/settings ({len(sessions)} live sessions of the owner)": _writes(keys, put_settings),
        f"PUT /v1/tasks/{{task}}/model ({MAINS} live sessions)": _writes(
            keys, lambda: _ok(browser.put(f"/v1/tasks/{task}/model", json={"model_id": next(models)}))
        ),
        f"PUT /v1/tasks/{{task}}/fields (urgency, {MAINS} live sessions)": _writes(
            keys, lambda: _ok(browser.put(f"/v1/tasks/{task}/fields", json={"urgency": next(urgencies)}))
        ),
        f"PUT /v1/subscriptions/{{id}} (credential store, {len(sessions)} live sessions)": _writes(keys, store_record),
        f"POST /v1/device/outbox (reading, {len(sessions)} sessions on it)": _writes(keys, push_reading),
        # the status of the decisions left for after the answers (`access_decisions`, `agent_hub.models.pending`)
        "GET /v1/me (access_decisions)": _writes(keys, lambda: _ok(browser.get("/v1/me"))),
    }
    consents = iter([_live(keys) for _ in range(ROUNDS + 1)])

    def consent() -> None:
        [(of,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", next(consents))
        _ok(browser.post(f"/v1/tasks/{of}/model-consent", json={}))

    figures["POST /v1/tasks/{task}/model-consent"] = _writes(keys, consent)
    placed = iter([_live(keys) for _ in range(ROUNDS + 1)])

    def placement() -> None:
        session = next(placed)
        with keys.hub.pool.connection() as connection, connection.transaction():
            [(of,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
            lock_task(connection, of)
            access.decide_placed(connection, session, keys.hub.clock(), trigger=access.START)

    figures["placement (decide_placed)"] = _writes(keys, placement)
    return figures


def _bound(figures: dict[str, tuple[list[float], float, float]], report: str) -> None:
    """Every measured call holds the bound, every single request of it (ADR-1191 section 2), and so does every
    statement of the notification worker that made the decisions right after the answers (`agent_hub.models.pending`,
    one session per transaction, checked by `_writes` for each call): no call is left out."""
    assert all(max(times) < BOUND_MS for times, _rows, _audits in figures.values()), report


@pytest.mark.usefixtures("bound")
def test_steady_decision_calls_with_nothing_held(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """STEADY with the figure above every threshold: the rule holds nothing, each call leaves every order as it is."""
    writer, task, sessions = _scene(keys, owner, FREE_USED, migrated_db)
    assert _held(keys, sessions) == 0  # urgency only
    figures = _steady(keys, writer, task, sessions)
    assert _held(keys, sessions) == 0  # urgency only
    report = _report(figures)
    print("\nTIMING steady, nothing held\n" + report)
    _bound(figures, report)
