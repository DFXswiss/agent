"""U-HUB-models (timing, rule E-87, ADR-1191 section 6), ADR-1907: the selection path of a session of an admin's
private organization answers within 100 ms for every single call - the one rule (`shared.ADMIN_ORGS`, with and without
the device, and its readings the other way), the release over the private organization and every organization its
owner is an admin of (`released_in`), a whole decision of the session's access, the model picker of the private
organization and a `usage` push of such a session - with the owner an active admin of `ADMIN_ORGS` organizations of
`RELEASED` released subscriptions each, among `NOISE` other organizations and as many private ones in the membership
table. The same decision for a session of one of the admin's organizations (the path that exists already) is measured
next to it: the figures "before" and "after" of the pull request. The volume is an estimate, not a reading of
production.

**The measure.** `POST /v1/tasks`, `POST /v1/tasks/{task}/prompts` and `POST /v1/device/operations` with
`subagent.request` are judged by the hub's own measure of every single request, as ADR-1191 section 2 measures and as
#1942's timing test does (`_hub_each`: the line `hub.request ... ms=` of `agent_hub.http.timing`); strict, no retry, no
percentile. The client's measure of each request is printed beside it.

**Warm as production is warm.** The scenes write their subscription records with SQL, not through the credential
routes, so neither of the two places where production makes the signature checks of a record runs for them: the write
path (`agent_hub.subscriptions.verdict.prepare`, in a worker outside the request) and the job
`subscriptions.warm_signatures` (`verdict.warm`, right after a start and every hour, pull request #1942). Without them
the first decision of a scene checks every candidate's signature itself inside the request (180 checks, about 14 ms)
together with the other costs of a first call, and measures the state right after a restart before that job has run,
not the warm state the bound of these tests is about: on 174dbc0 that first `POST /v1/tasks` was the slowest of its 20
in every one of ten runs (84.3 to 202.9 ms; the others 36.6 to 88.4 ms). So each scene runs the job's work,
`verdict.warm` over every stored record (`_warmed`), after its seed and before the first timed call, and every timed
call still must stay below `BOUND`.

**The state before the job.** `test_a_new_task_of_the_private_organization_before_the_signature_job` measures that
state on its own: `BEFORE_JOB` requests of `POST /v1/tasks`, each right after `_restart` of #1942's timing test (the
hub's process caches emptied, the kept signature checks among them, and new connections), without the job. It is part
of the known violation V7 that #1942 records for that state (`docs/platform/hub-call-inventory.md`; the owner's
decisions on #1942 of 2026-12-21 and 2026-12-22: measured and recorded, an open priority 1 defect, never called solved,
no limit raised; follow-up #1963), so its row in `KNOWN_OVER` makes it decide no verdict of this test: every request is
measured and printed with its count at 100 ms or more. `tests/platform/test_access_candidates_known_over.py` keeps the
row honest (its entry and evidence word for word in the inventory), and this test checks the row as the process holds
it (`known_rows_hold`). No other call or state is listed."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db.pool import transaction
from agent_hub.device.features import ADMIN_PRIVATE
from agent_hub.http import timing
from agent_hub.models import access
from agent_hub.operations import placement
from agent_hub.scheduler import settings
from agent_hub.subscriptions import shared, verdict
from agent_hub.urgency import store as urgency_store
from tests.platform import test_access_candidates_known_over as known_check
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _decide, _further, _private_org, _session, _task
from tests.platform.hub.models.test_access_candidates_timing import HUB_LINE, Known, _restart
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import usage_body
from tests.platform.hub.quiet import quiet

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
ADMIN_ORGS = 3
"""The organizations the owner is an active admin of (the scene's and two more)."""
RELEASED = 60
"""Released subscriptions per organization (production: "a few dozen", ADR-788 consequences): the private
organization's session has three times the candidates of a session of one of them. The decision costs about 0.1 ms
per candidate in the hub's own code, more right after a restart (the verdict of each record,
`agent_hub.subscriptions.verdict`), for a session of any organization alike: with 5 x 200 the private organization's
decision took 257.5 ms on develop's release statement and 125.9 ms with the one of pull request #1930 on a work VM with
one core (earlier runs 289 to 456 and 97 to 203 ms), recorded as violations of the calls that run the decision
(`docs/platform/hub-call-inventory.md`, V6, V7 and V33); this test therefore does not assert that volume."""
NOISE = 20_000
"""Other organizations with three members each, and as many private organizations of one user each."""
SEEDED = ("hub.org", "hub.org_member", "hub.credential", "hub.subscription_use", "hub.subscription_quota")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
BEFORE_JOB = 3
"""Requests of the series right after a restart before the job (module docstring, "The state before the job")."""
CALLS = {"POST /v1/tasks": "V7"}
"""The call of this test that `KNOWN_OVER` may list (`METHOD route`, as the inventory's section "Routes" lists it) with
its entry in `docs/platform/hub-call-inventory.md`."""
KNOWN_OVER: dict[tuple[str, str], Known] = {
    ("POST /v1/tasks", "after a restart before the job"): Known(
        "V7",
        "2026-12-22, 174dbc0, 3 of 10 after a restart before the job (the client's measure, the first POST /v1/tasks of"
        " the private organization's scene before any signature check, ten runs; slowest 202.9 ms)",
    ),
}
"""The one known violation of this test (module docstring, "The state before the job"): the state before the job of
#1942's recorded known violation V7, an open priority 1 defect, not solved; its follow-up is #1963. Checked by
`tests/platform/test_access_candidates_known_over.py`."""

_NOISE = """
WITH o AS (
  INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)
  SELECT gen_random_uuid(), i %% 2 = 0, gen_random_uuid(), gen_random_uuid(), %(t0)s, 0, 'h'
  FROM generate_series(1, %(count)s) i RETURNING id, private
)
INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)
SELECT o.id, gen_random_uuid(), 'user', CASE WHEN n = 1 THEN 'admin' ELSE 'member' END, 0
FROM o, generate_series(1, 3) n WHERE NOT o.private OR n = 1
"""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def estate(keys: Keys, migrated_db: HubDatabase, bound: None) -> tuple[str, list[str], str, str]:
    """The volume (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`): its bulk loads
    are test data, never a call of the hub."""
    with statement_budget.fixture_setup("estate"):
        found = _estate(keys)
        quiet(migrated_db, *SEEDED)
    _warmed(keys)
    return found


def _warmed(keys: Keys) -> None:
    """The signature checks of every stored record made before the first timed call, as production has them made by
    the write path and the job `subscriptions.warm_signatures` (module docstring, "Warm as production is warm"): the
    job's own work, `verdict.warm`, outside the fixture's setup, so the statement budget judges its statements as a
    job's."""
    judged = verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key)
    assert judged >= ADMIN_ORGS * RELEASED, judged


def _admin_org(keys: Keys, owner: str) -> str:
    """Another organization the scene's device is assigned in, `owner` an active admin with write access to its
    workgroup (so the device is eligible for the owner's `CK` through it)."""
    org, wg, device = new_id(), new_id(), keys.device.id
    keys.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        org,
        wg,
        owner,
        T0,
    )
    keys.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", wg, org)
    member = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    keys.execute(member, org, device, "device", "device")
    keys.execute(member, org, owner, "user", "admin")
    keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device)
    keys.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, owner
    )
    return org


def _estate(keys: Keys) -> tuple[str, list[str], str, str]:
    """The volume (module docstring); `(private organization, the admin's organizations, a session of the private
    organization, a session of the scene's organization)`."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    keys.execute("UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s", keys.org, writer)
    orgs = [keys.org, *(_admin_org(keys, writer) for _ in range(ADMIN_ORGS - 1))]
    for index, org in enumerate(orgs):
        owner = reader if index == 0 else writer
        for number in range(RELEASED):
            _further(keys, owner, float(number % 90), orgs=[org])
    private = _private_org(keys, keys.device)
    # the device's runner admits the orders of an admin's private organization (`shared.ON_DEVICE`)
    keys.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [ADMIN_PRIVATE], keys.device.id
    )
    session = _session(keys, keys.device, org_id=private)
    _task(keys, session, org_id=private)
    theirs = _session(keys)
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_NOISE, {"t0": T0, "count": 2 * NOISE})
        connection.execute("ANALYZE " + ", ".join(SEEDED))
    return private, orgs, session, theirs


def _each(call: Callable[[], object], tries: int = TRIES, before: Callable[[], object] = lambda: None) -> list[float]:
    """The seconds of each of `tries` calls, each measured on its own (ADR-1191 section 2: every single call); `before`
    runs ahead of each, outside the measure."""
    found = []
    for _ in range(tries):
        before()
        started = time.perf_counter()
        call()
        found.append(time.perf_counter() - started)
    return found


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (`_each`)."""
    return max(_each(call))


def _hub_each(
    call: Callable[[], object],
    caplog: pytest.LogCaptureFixture,
    tries: int = TRIES,
    before: Callable[[], object] = lambda: None,
    after: Callable[[], object] = lambda: None,
) -> list[tuple[float, float]]:
    """`(hub, client)` seconds of each of `tries` requests, as #1942's timing test measures them: the hub's own measure
    of the request (ADR-1191 section 2, the line `hub.request ... ms=` of `agent_hub.http.timing`: from the hand-over of
    the request to the last byte of its answer) and the client's; `before` and `after` run around each, outside the
    measure. Each call makes exactly one request."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    found = []
    for _ in range(tries):
        before()
        caplog.clear()
        started = time.perf_counter()
        call()
        client = time.perf_counter() - started
        lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
        assert len(lines) == 1, [record.getMessage() for record in caplog.records]
        found.append((float(lines[0].group(3)) / 1000, client))
        after()
    return found


def _only_scene_device(keys: Keys) -> None:
    """Only the scene's device acts in the admin organizations: the other one goes offline, so every new session is
    placed where its decision runs over their released subscriptions."""
    keys.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s AND disconnected_at IS NULL",
        keys.hub.clock(),
        keys.bill.scene.other_device.id,
    )


def _shared_starts(keys: Keys) -> dict[str, int]:
    """The private organization's decisions of a new main session (`hub.access_decision`, trigger start) by source."""
    return dict(
        keys.rows(
            "SELECT source, count(*) FROM hub.access_decision WHERE org_id = %s AND trigger = %s GROUP BY source",
            keys.org,
            access.START,
        )
    )


def _each_decided_shared(keys: Keys) -> Callable[[], object]:
    """An `after` of `_hub_each`: the request just measured made exactly one decision of a new main session, and its
    source is `shared`, so the request walked the admin organizations' released subscriptions."""
    seen = [_shared_starts(keys)]

    def check() -> None:
        now = _shared_starts(keys)
        before = seen[0]
        grown = {source: count - before.get(source, 0) for source, count in now.items() if count != before.get(source)}
        assert grown == {access.SHARED: 1}, grown
        seen[0] = now

    return check


def _ms(found: list[tuple[float, float]], index: int) -> list[float]:
    """The hub's (`index` 0) or the client's (`index` 1) milliseconds of each request of `_hub_each`."""
    return [round(item[index] * 1000, 1) for item in found]


def _plan(keys: Keys, statement: str, params: Any) -> str:
    with keys.hub.pool.connection() as connection:
        found = connection.execute(f"EXPLAIN {statement}", params).fetchall()
    return "\n".join(str(row[0]) for row in found)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_selection_of_an_admins_private_organization_answers_within_100_ms(
    keys: Keys, estate: tuple[str, list[str], str, str]
) -> None:
    private, orgs, session, theirs = estate
    writer = keys.bill.scene.writer
    names = {"org": private, "owner": writer.id, "device": keys.device.id, **shared.FEATURE_NAMES}
    for condition in (shared.ON_DEVICE, shared.ON_ORG_DEVICE):
        plan = _plan(keys, shared.ADMIN_ORGS + condition, names)
        assert "Seq Scan on org_member" not in plan, plan
    with keys.hub.pool.connection() as connection:
        assert shared.admin_orgs(connection, private, writer.id, on=True, device=keys.device.id) == sorted(orgs)
        assert len(shared.released_in(connection, [private, *orgs], None)) == ADMIN_ORGS * RELEASED
        figures = {
            "ADMIN_ORGS (with the device)": _slowest(
                lambda: shared.admin_orgs(connection, private, writer.id, on=True, device=keys.device.id)
            ),
            "ADMIN_ORGS": _slowest(lambda: shared.admin_orgs(connection, private, writer.id, on=True)),
            "ADMIN_PRIVATE_OF": _slowest(lambda: shared.admin_private_of(connection, orgs, on=True)),
            "ADMIN_ORGS_OF": _slowest(lambda: shared.admin_orgs_of(connection, [private], on=True)),
            "released_in (one organization, before)": _slowest(
                lambda: shared.released_in(connection, [keys.org], None)
            ),
            "released_in (private + admin organizations, after)": _slowest(
                lambda: shared.released_in(connection, [private, *orgs], None)
            ),
        }
    moments = iter(T0 + timedelta(seconds=second) for second in range(10 * TRIES))
    figures["decide, a session of the organization (before)"] = _slowest(lambda: _decide(keys, theirs, next(moments)))
    figures["decide, a session of the private organization (after)"] = _slowest(
        lambda: _decide(keys, session, next(moments))
    )
    order = _decide(keys, session, next(moments))
    assert order is not None
    assert order.source == access.SHARED
    figures["GET /v1/orgs/{org}/models (private organization)"] = _slowest(
        lambda: _ok(writer.browser.get(f"/v1/orgs/{private}/models"))
    )
    figures["GET /v1/orgs/{org}/quotas (private organization)"] = _slowest(
        lambda: _ok(writer.browser.get(f"/v1/orgs/{private}/quotas"))
    )
    # the explanation of the decision (`models.explain.shown`: `serving` for a member of the session's organization)
    figures["GET /v1/sessions/{session} (private organization)"] = _slowest(
        lambda: _ok(writer.browser.get(f"/v1/sessions/{session}"))
    )
    with keys.hub.pool.connection() as connection:
        figures["urgency live_figures (the job, with the admin's organizations)"] = _slowest(
            lambda: urgency_store.live_figures(connection, T0, None, admin=True)
        )
    record = str(order.key)
    body = {**usage_body(session, requests=1, input_tokens=10), "subscription_id": record}
    figures["POST /v1/device/outbox (usage of the private organization's session)"] = _slowest(
        lambda: keys.bill.meter.status("usage", dict(body), keys.device)
    )
    [(kept,)] = keys.rows("SELECT count(*) FROM hub.subscription_usage WHERE org_id = %s", UUID(private))
    assert kept >= 1
    print("".join(f"\nE-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    print(json.dumps({"admin_orgs": ADMIN_ORGS, "released": ADMIN_ORGS * RELEASED, "noise_orgs": 2 * NOISE}))
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _ok(response: Any) -> None:
    assert response.status_code == 200, response.text


def _private_scene(keys: Keys) -> str:
    """The volume of the module docstring around the scene's own organization as the writer's private organization (a
    real one, whose workgroup takes new tasks): private, the writer its only active user member, with a live DFX key;
    `ADMIN_ORGS` further organizations the writer is an active admin of, each releasing `RELEASED` subscriptions of the
    writer, the scene's device acting in each and admitting such orders; the noise organizations. The workgroup."""
    writer = keys.bill.scene.writer.id
    keys.execute("UPDATE hub.org SET private = true WHERE id = %s", keys.org)
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND kind = 'user'"
        " AND principal_id <> %s AND removed_seq IS NULL",
        keys.org,
        writer,
    )
    for org in [_admin_org(keys, writer) for _ in range(ADMIN_ORGS)]:
        for number in range(RELEASED):
            _further(keys, writer, float(number % 90), orgs=[org])
    keys.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [ADMIN_PRIVATE], keys.device.id
    )
    keys.execute(
        "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at) VALUES (%s, %s, %s, %s)",
        new_id(),
        keys.org,
        keys.device.id,
        T0,
    )
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_NOISE, {"t0": T0, "count": 2 * NOISE})
        connection.execute("ANALYZE " + ", ".join(SEEDED))
    return str(keys.bill.meter.desk.wg)


@pytest.fixture
def private_cold(keys: Keys, migrated_db: HubDatabase, bound: None) -> str:
    """`_private_scene`, loaded as the fixture's setup (`statement_budget.fixture_setup`), with no signature check made
    yet (module docstring, "The state before the job")."""
    with statement_budget.fixture_setup("private_estate"):
        found = _private_scene(keys)
        quiet(migrated_db, *SEEDED)
    return found


@pytest.fixture
def private_estate(keys: Keys, private_cold: str) -> str:
    """`private_cold` with every signature check made (`_warmed`), as production is warm."""
    _warmed(keys)
    return private_cold


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_new_task_of_the_private_organization_is_measured(
    keys: Keys, private_estate: str, caplog: pytest.LogCaptureFixture
) -> None:
    """`POST /v1/tasks` in the private organization's workgroup answers within 100 ms for every single request: while
    the switch is on its default access kind (`agents.defaults._pooled` through `shared.serving`) reads the rule and a
    wider `released_in`, and its placement decides the session's access over the admin organizations' subscriptions.
    The route is no open call (ADR-1191 section 5), so it carries the whole bound; at this volume (180 candidates) the
    decision is cheap enough with pull request #1942, merged before this test's; at 1,000 candidates it is not, this
    feature's own overrun until option C (#1963, `docs/platform/hub-call-inventory.md`, V7; ADR-1907 section 7). Each
    request is judged by the hub's own measure (`_hub_each`); the client's is printed beside it. The scene's other
    device is offline (`_only_scene_device`), and each timed request's decision of its new main session must have the
    source `shared` (`_each_decided_shared`): every request walks the admin organizations' released subscriptions."""
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    kinds: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        kinds.append(response.json()["task"]["combination"]["access_kind"])

    _only_scene_device(keys)
    found = _hub_each(created, caplog, after=_each_decided_shared(keys))
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/tasks (private organization): hub {figure * 1000:.1f} ms (slowest); access kinds"
        f" {sorted(set(kinds))}; every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert set(kinds) == {"subscription"}
    assert figure < BOUND, f"POST /v1/tasks of the private organization: slowest {figure * 1000:.1f} ms (hub)"


def known_rows_hold() -> None:
    """The rows of `KNOWN_OVER` as this process holds them pass the light check's row check (`row_problems` of
    `tests/platform/test_access_candidates_known_over.py`), as in #1942's timing test."""
    text = known_check.INVENTORY.read_text(encoding="utf-8")
    problems = [
        problem
        for key, row in KNOWN_OVER.items()
        for problem in known_check.row_problems(key, row.entry, row.evidence, CALLS, text)
    ]
    assert problems == [], f"rows of KNOWN_OVER that stand for no known violation: {problems}"


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_new_task_of_the_private_organization_before_the_signature_job(
    keys: Keys, private_cold: str, caplog: pytest.LogCaptureFixture
) -> None:
    """`POST /v1/tasks` in the private organization's workgroup right after a restart before the job
    `subscriptions.warm_signatures` has run (module docstring, "The state before the job"): each of `BEFORE_JOB`
    requests after `_restart`, so its decision checks every candidate's signature itself. Listed in `KNOWN_OVER` as
    part of #1942's known violation V7 of that state: measured and printed, deciding no verdict; were it not listed, a
    request at 100 ms or more would fail. As in the warm test, the other device is offline and each request's decision
    must have the source `shared`."""
    known_rows_hold()
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    kinds: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        kinds.append(response.json()["task"]["combination"]["access_kind"])

    _only_scene_device(keys)
    found = _hub_each(created, caplog, BEFORE_JOB, lambda: _restart(keys), _each_decided_shared(keys))
    call, state = "POST /v1/tasks", known_check.STATES[2]
    count, slowest = sum(1 for hub, _client in found if hub >= BOUND), max(hub for hub, _client in found) * 1000
    row = KNOWN_OVER.get((call, state))
    print(
        f"\nE-87 {call} (private organization), {state}: hub {slowest:.1f} ms (slowest); every request hub ms"
        f" {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    if row is not None:
        print(
            f"E-87 known violation {row.entry} (open priority 1 defect, not solved; follow-up #1963) {call}, {state}:"
            f" {count} of {len(found)} at 100 ms or more in this run, slowest {slowest:.1f} ms"
        )
    assert set(kinds) == {"subscription"}
    known_rows_hold()  # again right before the verdict: the rows that decide what it leaves out, as held now
    assert row is not None or count == 0, f"{call}, {state}: {count} of {len(found)} at 100 ms or more"


def _ended(keys: Keys) -> str:
    """A task of the private organization's workgroup whose main session ran and stopped: its next prompt starts a new
    main session (`POST /v1/tasks/{task}/prompts`, V6)."""
    desk = keys.bill.meter.desk
    task, session = desk.started(keys.bill.scene.writer)
    [(placed,)] = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)
    device = next(actor for actor in (keys.device, keys.bill.scene.other_device) if actor.id == placed)
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle", "stopping", "stopped", device=device)
    return str(task)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_follow_up_and_a_subagent_of_the_private_organization_answer_within_100_ms(
    keys: Keys, private_estate: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The two other calls that run the decision of a new session of the private organization inside the request,
    each within 100 ms on every single request (neither is an open call, ADR-1191 section 5): `POST
    /v1/tasks/{task}/prompts` to a task whose main session stopped (V6 of `docs/platform/hub-call-inventory.md`) and
    `POST /v1/device/operations` with a `subagent.request` of such a session (V33). Each new session is placed on one
    of the admin organizations' released subscriptions. Each request is judged by the hub's own measure (`_hub_each`);
    the client's is printed beside it."""
    writer, desk, ops = keys.bill.scene.writer, keys.bill.meter.desk, keys.bill.meter.ops
    _only_scene_device(keys)
    tasks = [_ended(keys) for _ in range(TRIES)]
    _task, parent = ops.session(keys.device)
    desk.set_capacity(
        keys.device,
        {**CAPACITY, "vm_memory_budget_mib": 1 << 20, "memory_free_mib": int(2 * TRIES * placement.CHILD_MIB)},
    )
    # the test's own work - the signed prompt events, the operation bodies, the device's heartbeat - is done before the
    # timed calls, so each figure is the hub's request alone
    prompts = iter([(task, desk.prompt_event(writer, task)) for task in tasks])
    bodies = [ops.request(parent, "subagent.request") for _ in range(TRIES)]
    operations = [str(body["operation_id"]) for body in bodies]
    pending = iter(bodies)
    desk.online(keys.device)

    def followed() -> None:
        task, event = next(prompts)
        _ok(desk.prompt(writer, task, event))

    def requested() -> None:
        _ok(ops.register(next(pending)))

    each = {"POST /v1/tasks/{task}/prompts": _hub_each(followed, caplog)}
    each["POST /v1/device/operations (subagent.request)"] = _hub_each(requested, caplog)
    figures = {name: max(hub for hub, _client in found) for name, found in each.items()}
    print(
        "".join(
            f"\nE-87 {name} (private organization): hub {figures[name] * 1000:.1f} ms (slowest); every request hub ms"
            f" {_ms(found, 0)}, client ms {_ms(found, 1)}"
            for name, found in each.items()
        )
    )
    # every new session's decision named a released subscription (`hub.access_decision`, by its trigger)
    placed = dict(
        keys.rows(
            "SELECT trigger, count(*) FROM hub.access_decision WHERE org_id = %s AND source = %s GROUP BY trigger",
            keys.org,
            access.SHARED,
        )
    )
    assert placed.get(access.CHILD, 0) == TRIES, placed
    assert placed.get(access.START, 0) == 2 * TRIES, placed  # the tasks' first sessions and their follow-ups
    assert [ops.state(operation) for operation in operations] == ["accepted"] * TRIES
    assert all(seconds < BOUND for seconds in figures.values()), figures
