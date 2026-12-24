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
hub's process caches emptied, the kept signature checks among them, and new connections), without the job. The bound
is asserted on every one of them by the hub's measure, strict, as on every other timed request of this file; in its
own runs it took 42.1 to 88.7 ms by the hub's measure on 3a2fc45, 43c0321 and 09cb6de, but a review measured it on
3a2fc45 at 78.9, 46.1 and 165.1 ms (1 of 3 at 100 ms or more), recorded in V7 of `docs/platform/hub-call-inventory.md`
as a violation until a CI run measures the state within the bound. This file lists nothing as a known violation, so
such a request fails it. The cold first request of a scene that was never warmed (174dbc0, the
client's measure, 84.3 to 202.9 ms) stays recorded in V7 of `docs/platform/hub-call-inventory.md` as a violation with
its figures; it is not the state this test measures."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.features import ADMIN_PRIVATE, MODEL_ACCESS_ORDER
from agent_hub.http import timing
from agent_hub.models import access
from agent_hub.operations import placement
from agent_hub.scheduler import reach, settings
from agent_hub.subscriptions import shared, verdict
from agent_hub.urgency import store as urgency_store
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _decide, _further, _private_org, _session, _task
from tests.platform.hub.models.test_access_candidates_timing import HUB_LINE, _restart
from tests.platform.hub.models.test_admin_private_access import _holds_key, _pin, _program_record
from tests.platform.hub.models.test_review_child import ASTRA, _accepted, _main
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import usage_body
from tests.platform.hub.quiet import quiet

ANY_LINE = re.compile(r"hub\.request method=\w+ route=(\S+) kind=\w+ status=(\d+) ms=([0-9.]+)")
"""The hub's line of one request of any method (`HUB_LINE` names `POST` only): the picker's `GET` (`_hub_each`)."""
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


def _warmed(keys: Keys, records: int = ADMIN_ORGS * RELEASED) -> None:
    """The signature checks of every stored record made before the first timed call, as production has them made by
    the write path and the job `subscriptions.warm_signatures` (module docstring, "Warm as production is warm"): the
    job's own work, `verdict.warm`, outside the fixture's setup, so the statement budget judges its statements as a
    job's; at least `records` are judged."""
    judged = verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key)
    assert judged >= records, judged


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
    *,
    line: re.Pattern[str] = HUB_LINE,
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
        found_lines = [hit for record in caplog.records if (hit := line.search(record.getMessage())) is not None]
        assert len(found_lines) == 1, [record.getMessage() for record in caplog.records]
        found.append((float(found_lines[0].group(3)) / 1000, client))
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
    keys: Keys, estate: tuple[str, list[str], str, str], caplog: pytest.LogCaptureFixture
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
    with keys.hub.pool.connection() as connection:
        figures["urgency live_figures (the job, with the admin's organizations)"] = _slowest(
            lambda: urgency_store.live_figures(connection, T0, None, admin=True)
        )
    # every request by the hub's own measure of each single request (`_hub_each`, `ANY_LINE`); the client's is printed
    # beside it, ancillary
    record = str(order.key)
    body = {**usage_body(session, requests=1, input_tokens=10), "subscription_id": record}
    pushed: list[tuple[str, str | None]] = []
    requests = {
        "GET /v1/orgs/{org}/models (private organization)": lambda: _ok(
            writer.browser.get(f"/v1/orgs/{private}/models")
        ),
        "GET /v1/orgs/{org}/quotas (private organization)": lambda: _ok(
            writer.browser.get(f"/v1/orgs/{private}/quotas")
        ),
        # the explanation of the decision (`models.explain.shown`: `serving` for a member of the session's organization)
        "GET /v1/sessions/{session} (private organization)": lambda: _ok(writer.browser.get(f"/v1/sessions/{session}")),
        "POST /v1/device/outbox (usage of the private organization's session)": lambda: pushed.append(
            keys.bill.meter.status("usage", dict(body), keys.device)
        ),
    }
    measured = {name: _hub_each(call, caplog, line=ANY_LINE) for name, call in requests.items()}
    # each usage push was taken and kept on the record under the private organization
    assert pushed == [("ok", None)] * TRIES, pushed
    [(kept,)] = keys.rows("SELECT sum(requests) FROM hub.subscription_usage WHERE org_id = %s", UUID(private))
    assert kept == TRIES
    print("".join(f"\nE-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    print(
        "".join(
            f"\nE-87 {name}: hub {max(hub for hub, _client in found) * 1000:.1f} ms (slowest); every request hub ms"
            f" {_ms(found, 0)}, client ms {_ms(found, 1)}"
            for name, found in measured.items()
        )
    )
    print(json.dumps({"admin_orgs": ADMIN_ORGS, "released": ADMIN_ORGS * RELEASED, "noise_orgs": 2 * NOISE}))
    assert all(seconds < BOUND for seconds in figures.values()), figures
    assert all(hub < BOUND for found in measured.values() for hub, _client in found), {
        name: _ms(found, 0) for name, found in measured.items()
    }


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


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_new_task_of_the_private_organization_beside_a_private_only_device_is_measured(
    keys: Keys, private_estate: str, caplog: pytest.LogCaptureFixture
) -> None:
    """#2397: `POST /v1/tasks` in the private organization's workgroup while the scene's other device - which acts in
    the private organization only, in none of the admin organizations - is online beside the scene's device. The
    placement judges both candidates by the one rule of the decision (`agent_hub.scheduler.reach.admin_subscriptions`:
    the rule per device, the volume bound over each device's set and the releases of the private organization and its
    admin organizations at the volume bound of 180 candidates) and places every new main session on the scene's
    device, where its decision has the source `shared` (`_each_decided_shared`); none is placed on the other device.
    Every one of `TRIES` requests by the hub's own measure (`_hub_each`), held to `BOUND` each; the client's is printed
    beside it."""
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    other = keys.bill.scene.other_device
    desk.online(other)
    tasks: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        tasks.append(str(response.json()["task"]["task_id"]))

    found = _hub_each(created, caplog, after=_each_decided_shared(keys))
    figure = max(hub for hub, _client in found)
    placed = keys.rows(
        "SELECT device_id::text, count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0"
        " GROUP BY device_id",
        tasks,
    )
    print(
        f"\nE-87 POST /v1/tasks (private organization, a private-only device beside): hub {figure * 1000:.1f} ms"
        f" (slowest); placed {placed}; every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert placed == [(keys.device.id, TRIES)], placed
    assert figure < BOUND, f"POST /v1/tasks beside a private-only device: slowest {figure * 1000:.1f} ms (hub)"


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_new_task_of_the_private_organization_before_the_signature_job(
    keys: Keys, private_cold: str, caplog: pytest.LogCaptureFixture
) -> None:
    """`POST /v1/tasks` in the private organization's workgroup right after a restart before the job
    `subscriptions.warm_signatures` has run (module docstring, "The state before the job"): each of `BEFORE_JOB`
    requests after `_restart`, so its decision checks every candidate's signature itself. Each request is judged by the
    hub's own measure and must stay below `BOUND`, strict, as every other timed request of this file. As in the warm
    test, the other device is offline and each request's decision must have the source `shared`."""
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    kinds: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        kinds.append(response.json()["task"]["combination"]["access_kind"])

    _only_scene_device(keys)
    found = _hub_each(created, caplog, BEFORE_JOB, lambda: _restart(keys), _each_decided_shared(keys))
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/tasks (private organization), after a restart before the job: hub {figure * 1000:.1f} ms"
        f" (slowest); every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert set(kinds) == {"subscription"}
    assert figure < BOUND, f"POST /v1/tasks after a restart before the job: slowest {figure * 1000:.1f} ms (hub)"


def _ended(keys: Keys) -> str:
    """A task of the private organization's workgroup whose main session ran and stopped: its next prompt starts a new
    main session (`POST /v1/tasks/{task}/prompts`, V6)."""
    desk = keys.bill.meter.desk
    task, session = desk.started(keys.bill.scene.writer)
    [(placed,)] = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)
    device = next(actor for actor in (keys.device, keys.bill.scene.other_device) if actor.id == placed)
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle", "stopping", "stopped", device=device)
    return str(task)


@pytest.fixture
def ended_tasks(keys: Keys, private_estate: str) -> list[str]:
    """`TRIES` tasks of `_ended`, built in the fixture's setup inside `statement_budget.fixture_setup` with the scene's
    other device offline (`_only_scene_device`): a slow statement of the test's own SQL there (a slow `COMMIT` of its
    writes) is reported, not failed. Only the setup or teardown of a fixture counts as fixture setup, never a test's
    call (`statement_budget.IN_CALL`), so these tasks are built here and not in the test; a statement of a hub request
    or of the hub's own code fails here as anywhere."""
    with statement_budget.fixture_setup("ended_tasks"):
        _only_scene_device(keys)
        return [_ended(keys) for _ in range(TRIES)]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_follow_up_and_a_subagent_of_the_private_organization_answer_within_100_ms(
    keys: Keys, ended_tasks: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The two other calls that run the decision of a new session of the private organization inside the request,
    each within 100 ms on every single request (neither is an open call, ADR-1191 section 5): `POST
    /v1/tasks/{task}/prompts` to a task whose main session stopped (V6 of `docs/platform/hub-call-inventory.md`) and
    `POST /v1/device/operations` with a `subagent.request` of such a session (V33). Each new session is placed on one
    of the admin organizations' released subscriptions. Each request is judged by the hub's own measure (`_hub_each`);
    the client's is printed beside it. The tasks whose main session ran and stopped come from the fixture `ended_tasks`,
    whose setup builds them inside `statement_budget.fixture_setup` with the other device offline: a slow statement of
    the test's own SQL there is reported, not failed; every statement of this test's call is judged as always."""
    writer, desk, ops = keys.bill.scene.writer, keys.bill.meter.desk, keys.bill.meter.ops
    tasks = ended_tasks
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


def _judged(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], bool]]:
    """`(devices, served)` of every call of `shared.admin_orgs_by_device` (which still runs whole): the devices the
    placement judged by the one rule, and whether the rule served an organization on one of them."""
    calls: list[tuple[list[str], bool]] = []
    original = shared.admin_orgs_by_device

    def counted(connection: Any, org: Any, owner: Any, devices: Any, *, on: bool) -> dict[str, tuple[str, ...]]:
        found = original(connection, org, owner, devices, on=on)
        calls.append((sorted(devices), bool(found)))
        return found

    monkeypatch.setattr(shared, "admin_orgs_by_device", counted)
    return calls


def _followed_beside(
    keys: Keys, tasks: list[str], caplog: pytest.LogCaptureFixture, after: Callable[[], object]
) -> tuple[list[tuple[float, float]], list[tuple[str, int]]]:
    """`POST /v1/tasks/{task}/prompts` to each of `tasks` (their main session stopped, so each starts a new main
    session) while the scene's other device - which acts in the private organization only - is online beside the scene's
    device: every placement has both as candidates, so `agent_hub.scheduler.load._reached` reads `PRIVATE_ORG_OF` and
    judges them by the one rule (`reach.admin_subscriptions`). The hub's and the client's seconds of each request
    (`_hub_each`) and the main sessions of `tasks` by device."""
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    # the signed prompt events and both devices' heartbeats are made before the timed calls
    prompts = iter([(task, desk.prompt_event(writer, task)) for task in tasks])
    desk.online(keys.bill.scene.other_device)
    desk.online(keys.device)

    def followed() -> None:
        task, event = next(prompts)
        _ok(desk.prompt(writer, task, event))

    found = _hub_each(followed, caplog, len(tasks), after=after)
    placed = keys.rows(
        "SELECT device_id::text, count(*) FROM hub.session WHERE task_id = ANY(%s::uuid[]) AND depth = 0"
        " GROUP BY device_id",
        tasks,
    )
    return found, [(str(device), int(count)) for device, count in placed]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_follow_up_of_the_private_organization_beside_a_private_only_device_is_measured(
    keys: Keys, ended_tasks: list[str], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2397 (V6 of `docs/platform/hub-call-inventory`): `POST /v1/tasks/{task}/prompts` to a task of the private
    organization whose main session stopped, while the scene's other device - which acts in the private organization
    only - is online beside the scene's device. The follow-up places its new main session (`sessions.prompts`,
    `load.decide`, `load.choose_reaching`) over both candidates, so with the switch on its placement reads
    `PRIVATE_ORG_OF` and judges them by the one rule: `ADMIN_ORGS_BY_DEVICE`, the count of the volume bound over each
    distinct set (`shared.withheld_sets`) and the bounded `released_in` over the private organization and the
    organizations served, at the volume bound of 180 candidates (`_judged`: once per request, over both devices, an
    organization served). Every new main session lands on the scene's device, where its decision has the source `shared`
    (`_each_decided_shared`). Every one of `TRIES` requests by the hub's own measure (`_hub_each`), held to `BOUND`
    each; the client's is printed beside it. A follow-up places no subagent: `subagent.request` places its child on the
    parent's device (`agent_hub.operations.placement`, V33), without this placement."""
    judged = _judged(monkeypatch)
    found, placed = _followed_beside(keys, ended_tasks, caplog, _each_decided_shared(keys))
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/tasks/{{task}}/prompts (private organization, a private-only device beside): hub"
        f" {figure * 1000:.1f} ms (slowest); placed {placed}; every request hub ms {_ms(found, 0)}, client ms"
        f" {_ms(found, 1)}"
    )
    both = sorted([keys.device.id, keys.bill.scene.other_device.id])
    assert judged == [(both, True)] * TRIES, judged
    # the tasks' first sessions (placed with the other device offline) and their follow-ups
    assert placed == [(keys.device.id, 2 * TRIES)], placed
    assert figure < BOUND, f"a follow-up beside a private-only device: slowest {figure * 1000:.1f} ms (hub)"


@pytest.fixture
def program_ended_tasks(keys: Keys, program_task_scene: tuple[str, str]) -> tuple[str, str, list[str]]:
    """`program_task_scene` with `TRIES` tasks of `_ended` (pinned to the second program's subscription, the
    workgroup's default), built in the fixture's setup with the scene's other device offline (as `ended_tasks`); the
    other device then announces the program's runtime, so it is a candidate of each follow-up beside the scene's device,
    acting in the private organization only. `(the scene's name, the record every decision takes, the tasks)`."""
    scene, record = program_task_scene
    with statement_budget.fixture_setup("program_ended_tasks"):
        _only_scene_device(keys)
        keys.bill.meter.desk.online(keys.device)
        tasks = [_ended(keys) for _ in range(TRIES)]
        keys.execute(
            "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s",
            [MODEL_ACCESS_ORDER, "agent.codex-app-server"],
            keys.bill.scene.other_device.id,
        )
    return scene, record, tasks


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_second_program_follow_up_beside_a_private_only_device_is_measured(
    keys: Keys,
    program_ended_tasks: tuple[str, str, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2397 (V6): the follow-up of the test before for a task pinned to the second program's subscription
    (`PROGRAM_ORGS`): its placement judges both candidates by the
    one rule and reads the records of the organizations served (`shared.admin_records`, bound and fail closed) and the
    primary records of the private organization and the owner (`reach._PRIMARY`) - `reach._further_admin` once per
    request. Every new main session lands on the scene's device and orders the record of the first free organization
    (`_each_ordered`). Every one of `TRIES` requests by the hub's own measure, held to `BOUND` each."""
    scene, record, tasks = program_ended_tasks
    judged = _judged(monkeypatch)
    further: list[int] = []
    original = reach._further_admin

    def counted(*args: Any, **options: Any) -> reach.Subscriptions:
        found = original(*args, **options)
        further.append(len(found.released))
        return found

    monkeypatch.setattr(reach, "_further_admin", counted)
    found, placed = _followed_beside(keys, tasks, caplog, _each_ordered(keys, record))
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/tasks/{{task}}/prompts (private organization, second program, {scene}, a private-only device"
        f" beside): hub {figure * 1000:.1f} ms (slowest); placed {placed}; every request hub ms {_ms(found, 0)}, client"
        f" ms {_ms(found, 1)}"
    )
    both = sorted([keys.device.id, keys.bill.scene.other_device.id])
    assert judged == [(both, True)] * TRIES, judged
    assert len(further) == TRIES, further
    assert all(further), further
    assert placed == [(keys.device.id, 2 * TRIES)], placed
    assert figure < BOUND, f"a second program's follow-up, {scene}: slowest {figure * 1000:.1f} ms (hub)"


VOLUME = ((shared.ADMIN_PRIVATE_LIMIT - 1, "just-below"), (shared.ADMIN_PRIVATE_LIMIT + 1, "just-above"))
"""The private organization's candidates around the volume bound (`shared.ADMIN_PRIVATE_LIMIT`); `_private_scene` holds
exactly the bound."""


@pytest.fixture(params=VOLUME, ids=lambda param: param[1])
def volume_scene(request: pytest.FixtureRequest, keys: Keys, private_estate: str) -> int:
    """`private_estate` with one release of an admin organization withdrawn (just below the bound) or one more (just
    above it, the record's signature check made as the job makes it); the private organization's candidates."""
    candidates = int(request.param[0])
    writer = keys.bill.scene.writer.id
    [(org,)] = keys.rows(
        "SELECT org_id::text FROM hub.org_member WHERE principal_id = %s AND role = 'admin' AND org_id <> %s"
        " ORDER BY org_id LIMIT 1",
        writer,
        keys.org,
    )
    with statement_budget.fixture_setup("volume_scene"):
        if candidates < shared.ADMIN_PRIVATE_LIMIT:
            keys.execute(
                "DELETE FROM hub.credential WHERE id = (SELECT credential_id FROM hub.subscription_use"
                " WHERE orgs ? %s ORDER BY credential_id LIMIT 1)",
                org,
            )
        else:
            _further(keys, writer, 50.0, orgs=[org])
    _warmed(keys, candidates)
    return candidates


def _decided(keys: Keys, shared_now: bool) -> Callable[[], object]:
    """An `after` of `_hub_each`: the request just measured made exactly one decision of a new main session, with the
    source `shared` (`shared_now`, the admin organizations' subscriptions serve it) or another one (withheld)."""
    if shared_now:
        return _each_decided_shared(keys)
    seen = [sum(_shared_starts(keys).values())]

    def check() -> None:
        now = _shared_starts(keys)
        assert sum(now.values()) == seen[0] + 1, now
        assert now.get(access.SHARED, 0) == 0, now
        seen[0] = sum(now.values())

    return check


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_new_task_just_below_and_just_above_the_volume_bound_is_measured(
    keys: Keys, volume_scene: int, caplog: pytest.LogCaptureFixture
) -> None:
    """The volume bound (ADR-1907 section 7) around its threshold: just below it (179 candidates) `POST /v1/tasks` of
    the private organization walks the admin organizations' subscriptions; just above it (181) the private organization
    is withheld and its new session gets none of them. The count itself (`shared.candidates_of`, one statement, `TRIES`
    calls), `POST /v1/tasks` and the private organization's quotas, which name the state, each within 100 ms by the
    hub's own measure of every single request; the client's is printed beside it."""
    candidates = volume_scene
    below = candidates < shared.ADMIN_PRIVATE_LIMIT
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    with keys.hub.pool.connection() as connection:
        served = {keys.org: shared.admin_orgs(connection, keys.org, writer.id, on=True, devices=False)}
        assert shared.candidates_of(connection, served) == {keys.org: candidates}
        count = _slowest(lambda: shared.candidates_of(connection, served))
    states: list[str] = []

    def quotas() -> None:
        response = writer.browser.get(f"/v1/orgs/{keys.org}/quotas")
        _ok(response)
        states.append(response.json()["admin_private"]["state"])

    _only_scene_device(keys)
    measured = {
        "POST /v1/tasks": _hub_each(lambda: _ok(desk.create(writer)), caplog, after=_decided(keys, below)),
        "GET /v1/orgs/{org}/quotas": _hub_each(quotas, caplog, line=ANY_LINE),
    }
    label = f"private organization, {candidates} candidates"
    print(f"\nE-87 CANDIDATES (the count of the volume bound, {label}): {count * 1000:.1f} ms (slowest of {TRIES})")
    print(
        "".join(
            f"\nE-87 {name} ({label}): hub {max(hub for hub, _client in found) * 1000:.1f} ms (slowest); every request"
            f" hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
            for name, found in measured.items()
        )
    )
    assert set(states) == {"served" if below else "withheld"}
    assert count < BOUND, f"the count: slowest {count * 1000:.1f} ms"
    assert all(hub < BOUND for found in measured.values() for hub, _client in found), {
        name: _ms(found, 0) for name, found in measured.items()
    }


def _key_holder(keys: Keys, orgs: list[str]) -> None:
    """The release of the second program's records (ADR-1882 amendment of 2026-12-23, the one rule
    `access.released_owners`): the scene's device, assigned to a workgroup of each organization of `orgs`, holds the
    current epoch of each one's credential key (a wrap each, `eligibility.ORG_KEY_HOLDER`). Nothing of the release is
    replaced: the decision reads it itself."""
    for org in orgs:
        _holds_key(keys, org, keys.device)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_decision_of_the_private_organization_answers_within_100_ms(
    keys: Keys,
    estate: tuple[str, list[str], str, str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decision of a session of the private organization pinned to the second program's subscription (ADR-1907
    with ADR-1882 as amended): each of the `ADMIN_ORGS` organizations holds its own record of it, and the session's
    device holds each one's credential key (`_key_holder`, no stub). So the decision reads the rule with the device
    (`admin_served`), the records of the organizations served for (`shared.admin_records`, one statement with the
    volume bound of ADR-1907 section 7a, run pinned: three statements), their release once (`_admin_released`: one
    batched call of the one rule `released_owners`, two statements) and the step of the
    first free record - the extra
    reading of this change - next to a session of one of
    them pinned the same way (before), each call of `access.decide` timed on its own around the hub's function (no
    request carries it here) and held to `BOUND` each; and the model picker of the private organization, which probes
    their records (`choice._admin_record`), by the hub's own measure of each request (`_hub_each`), held to `BOUND`
    each."""
    private, orgs, session, theirs = estate
    _key_holder(keys, orgs)
    # the private organization stays at the volume bound (`shared.ADMIN_PRIVATE_LIMIT`): one release of each
    # organization gives way to its record of the second program, a candidate of its own
    keys.execute(
        "DELETE FROM hub.credential WHERE id IN (SELECT DISTINCT ON (o.value) u.credential_id FROM hub.subscription_use"
        " u, jsonb_array_elements_text(u.orgs) o(value) WHERE o.value = ANY(%s::text[]) ORDER BY o.value,"
        " u.credential_id)",
        orgs,
    )
    records = {org: _program_record(keys, org) for org in orgs}
    with keys.hub.pool.connection() as connection:
        served = {private: shared.admin_orgs(connection, private, keys.bill.scene.writer.id, on=True, devices=False)}
        assert shared.candidates_of(connection, served) == {private: shared.ADMIN_PRIVATE_LIMIT}
    for pinned in (session, theirs):
        _pin(keys, pinned)
    # every timed decision of the private organization's session reads the release of the organizations served for
    # (counted around the hub's function, which still runs whole)
    released: list[int] = []
    read_released = access._admin_released

    def counted(*args: Any) -> Any:
        found = read_released(*args)
        released.append(sum(1 for held in found.values() if held))
        return found

    monkeypatch.setattr(access, "_admin_released", counted)
    moments = iter(T0 + timedelta(milliseconds=step) for step in range(10 * TRIES))
    orders: dict[str, list[Any]] = {theirs: [], session: []}
    decided = {
        "decide, second program, a session of the organization (before)": _each(
            lambda: orders[theirs].append(_decide(keys, theirs, next(moments)))
        ),
        "decide, second program, a session of the private organization (after)": _each(
            lambda: orders[session].append(_decide(keys, session, next(moments)))
        ),
    }
    # every timed decision ordered the record: the session of X its own organization's, the
    # private organization's session the record of the first organization it is served for
    first = sorted(orgs)[0]
    assert orders[theirs] == [access.Order("subscription", access.SHARED, records[keys.org])] * TRIES
    assert orders[session] == [access.Order("subscription", access.SHARED, records[first])] * TRIES
    # each of them found the session's device holding the key of every organization served for
    assert released == [ADMIN_ORGS] * TRIES, released
    writer = keys.bill.scene.writer
    picker = _hub_each(lambda: _ok(writer.browser.get(f"/v1/orgs/{private}/models")), caplog, line=ANY_LINE)
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms (slowest); every call ms {[round(s * 1000, 1) for s in found]}"
            for name, found in decided.items()
        )
        + f"\nE-87 GET /v1/orgs/{{org}}/models (private organization, second program): hub"
        f" {max(hub for hub, _client in picker) * 1000:.1f} ms (slowest); every request hub ms {_ms(picker, 0)},"
        f" client ms {_ms(picker, 1)}"
    )
    assert all(seconds < BOUND for found in decided.values() for seconds in found), decided
    assert all(hub < BOUND for hub, _client in picker), _ms(picker, 0)


PROGRAM_ORGS = ((3, "first"), (20, "first"), (20, "last"))
"""The scenes of `test_a_second_program_task_of_the_private_organization_is_measured`: how many organizations the writer
is an active admin of, each holding its own subscription of the second program, and which of their records is free -
the first (the lazy walk reads one record's step) or only the last (it reads every record's step, the most a decision
reads)."""


def _program_task_scene(keys: Keys, count: int, *, default: bool = True) -> list[str]:
    """The scene's organization as the writer's private organization (as `_private_scene`), whose workgroup's default
    combination is the second program's subscription (not without `default`); `count` organizations the writer is an
    active admin of, each holding its own record of that subscription; the scene's device holding all their keys
    (`_key_holder`); the scene's device announcing the program's runtime and admitting such orders; the noise
    organizations. The organizations."""
    writer = keys.bill.scene.writer.id
    keys.execute("UPDATE hub.org SET private = true WHERE id = %s", keys.org)
    keys.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND kind = 'user'"
        " AND principal_id <> %s AND removed_seq IS NULL",
        keys.org,
        writer,
    )
    orgs = [_admin_org(keys, writer) for _ in range(count)]
    for org in orgs:
        _program_record(keys, org)
    keys.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s",
        [ADMIN_PRIVATE, MODEL_ACCESS_ORDER, "agent.codex-app-server"],
        keys.device.id,
    )
    if default:
        keys.execute(
            "INSERT INTO hub.wg_agent_default (wg_id, org_id, agent_program, provider_family, access_kind, set_by,"
            " set_at) VALUES (%s, %s, 'codex-app-server', 'openai', 'subscription', %s, %s)",
            keys.bill.meter.desk.wg,
            keys.org,
            writer,
            T0,
        )
    _key_holder(keys, orgs)
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_NOISE, {"t0": T0, "count": 2 * NOISE})
        connection.execute("ANALYZE " + ", ".join(SEEDED))
    return orgs


@pytest.fixture(params=PROGRAM_ORGS, ids=lambda param: f"{param[0]}-orgs-{param[1]}-free")
def program_task_scene(
    keys: Keys, migrated_db: HubDatabase, bound: None, request: pytest.FixtureRequest
) -> tuple[str, str]:
    """`_program_task_scene` of `PROGRAM_ORGS` organizations, loaded as the fixture's setup
    (`statement_budget.fixture_setup`): its bulk loads are test data, never a call of the hub. With `last` every record
    but the last organization's is used up (a limit the hub keeps under its ID, until long after the test). `(the
    scene's name, the record every decision takes)`."""
    count, free = request.param
    with statement_budget.fixture_setup("program_task_scene"):
        orgs = sorted(_program_task_scene(keys, count))
        records = [
            keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", org)[
                0
            ][0]
            for org in orgs
        ]
        if free == "last":
            _exhausted(keys, orgs, records[:-1])
        quiet(migrated_db, *SEEDED)
    return f"{count} admin organizations with a record, the {free} free", records[0 if free == "first" else -1]


def _each_ordered(keys: Keys, record: str) -> Callable[[], object]:
    """An `after` of `_hub_each`: the request just measured placed exactly one new main session of the private
    organization, ordered the second program's subscription of `record` (`shared` with its ID; the decision log names
    no source for a further family's session, ADR-1882 as amended, so the order is read)."""
    query = (
        "SELECT count(*) FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
        " WHERE s.org_id = %s AND a.kind = 'subscription' AND a.source = 'shared' AND a.key = %s"
    )
    seen = [keys.rows(query, keys.org, record)[0][0]]

    def check() -> None:
        [(now,)] = keys.rows(query, keys.org, record)
        assert now == seen[0] + 1, (seen[0], now)
        seen[0] = now

    return check


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_second_program_task_of_the_private_organization_is_measured(
    keys: Keys, program_task_scene: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """`POST /v1/tasks` of a task of the private organization pinned to the second program's subscription (its
    workgroup's default), the request that carries the extended decision (ADR-1907, "The organization's own
    subscription of the second program"): its
    placement decides the new main session over the records of `count` organizations the writer is an active admin of,
    each holding its own record, released to the session's device by its keys (`_key_holder`, no stub). Every one of
    `TRIES` requests by
    the hub's own measure (`_hub_each`), held to `BOUND` each; each placed one new main session ordered the record of
    the first free organization (`_each_ordered`). The private organization holds no record of its own, so each
    decision reads the records' statement, their release once and the steps of the records up to the free one - one with
    the first free, all of them with only the last free (`PROGRAM_ORGS`)."""
    scene, record = program_task_scene
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    combinations: list[tuple[str, str]] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        found = response.json()["task"]["combination"]
        combinations.append((found["provider_family"], found["access_kind"]))

    _only_scene_device(keys)
    desk.online(keys.device)
    found = _hub_each(created, caplog, after=_each_ordered(keys, record))
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/tasks (private organization, second program, {scene}):"
        f" hub {figure * 1000:.1f} ms (slowest); every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert set(combinations) == {("openai", "subscription")}
    assert figure < BOUND, f"POST /v1/tasks, second program, {scene}: slowest {figure * 1000:.1f} ms (hub)"


REVIEW_ORGS = ((3, "first", "limits"), (3, "last", "limits"), (20, "last", "limits"), (20, "last", "readings"))
"""The scenes of `test_a_preferred_reviewer_of_the_private_organization_is_measured`: how many organizations the writer
is an active admin of, each holding its own subscription of the second program; which of their records is free - the
first, or only the last (every earlier one used up, so the reviewer's walk checks each record's quota); and what used
the earlier ones up. `review2_fallback.quota_used_up` reads the record's limits first (one statement) and stops there
when a stored limit (`exhausted`, `blocked`, a refused model) already holds; only otherwise it reads the newest family
reading (a second statement). So with `limits` each used-up record costs one statement, with `readings` - no limit
stored, the newest reading's window used up - two, the expensive path."""


def _exhausted(keys: Keys, orgs: list[str], records: list[str]) -> None:
    """Every record of `records` used up: a limit the hub keeps under its ID, until long after the test."""
    session, now = _session(keys, keys.device, org_id=orgs[0]), keys.hub.clock()
    for used in records:
        keys.execute(
            "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id,"
            " created_at) VALUES (%s, %s, 'exhausted', %s, %s, %s, %s, %s, %s)",
            new_id(), used, now - timedelta(minutes=1), now + timedelta(days=365), orgs[0], session,
            keys.device.id, now,
        )  # fmt: skip


def _read_up(keys: Keys, orgs: list[str], records: list[str]) -> None:
    """Every record of `records` used up by its newest reading only (no limit kept): the week's window at 100 %,
    resetting long after the test (`hub.subscription_quota`, read by `subscriptions.store.family_reading`)."""
    now = keys.hub.clock()
    windows = json.dumps(
        [{"window": "seven_day", "used_percent": 100.0, "resets_at": format_time(now + timedelta(days=365))}]
    )
    for org, used in zip(orgs, records, strict=False):
        keys.execute(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " VALUES (%s, %s, %s, false, %s, %s)",
            used,
            org,
            windows,
            now,
            keys.device.id,
        )


def _also_acts_in(keys: Keys, device: Any, orgs: list[str]) -> None:
    """`device` - where a review child of the second program runs, never its parent's device - acts in each of `orgs`
    as the scene's device does (`_admin_org`: a device member, assigned to its workgroup), holds each one's credential
    key and admits the orders of an admin's private organization (`model.admin_private`)."""
    member = (
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 0)"
    )
    for org in orgs:
        keys.execute(member, org, device.id)
        keys.execute(
            "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) SELECT default_wg, %s, 0 FROM hub.org"
            " WHERE id = %s",
            device.id,
            org,
        )
        _holds_key(keys, org, device)
    keys.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [ADMIN_PRIVATE], device.id)


@pytest.fixture(params=REVIEW_ORGS, ids=lambda param: f"{param[0]}-orgs-{param[1]}-free-by-{param[2]}")
def review_scene(
    keys: Keys, migrated_db: HubDatabase, bound: None, request: pytest.FixtureRequest
) -> tuple[str, str, str]:
    """The private organization of `_program_task_scene` with `REVIEW_ORGS` organizations, without the second program
    as its workgroup's default (its task is a first-program task, whose Review 2 the preferred model of the second
    program takes), and a working main session of such a task (`test_review_child._main`: the other device has room
    for review children and runs the program); that device acts in every admin organization (`_also_acts_in`). With
    `last` every record but the last organization's is used up - by a stored limit (`limits`, `_exhausted`: one
    statement of `quota_used_up` per record) or by its newest reading alone (`readings`, `_read_up`: two statements per
    record). Loaded as the fixture's setup. `(the scene's name, the parent session, the record every reviewer
    takes)`."""
    count, free, by = request.param
    with statement_budget.fixture_setup("review_scene"):
        orgs = sorted(_program_task_scene(keys, count, default=False))
        records = [
            keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'", org)[
                0
            ][0]
            for org in orgs
        ]
        if free == "last":
            (_exhausted if by == "limits" else _read_up)(keys, orgs[:-1], records[:-1])
        _task, parent, _ops = _main(keys)
        _also_acts_in(keys, keys.issuer, orgs)
        quiet(migrated_db, *SEEDED)
    scene = f"{count} admin organizations with a record, the {free} free"
    if free == "last":
        scene += f", the others used up by {'stored limits' if by == 'limits' else 'their newest readings'}"
    return scene, parent, records[0 if free == "first" else -1]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_preferred_reviewer_of_the_private_organization_is_measured(
    keys: Keys, review_scene: tuple[str, str, str], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /v1/device/operations` with a Review 2 `subagent.request` for the preferred model of the second program
    (ADR-1882 decision 4) of a task of the private organization, which holds no record of its own (V33): the
    registration's reviewer decision (`review_child._access`) walks the admin organizations' records in the access
    walk's order, checking each one's quota (`review2_fallback.quota_used_up`: its limits, and its newest family reading
    only when no stored limit holds) up to the first free one - one with the first free, all of them with only the last
    free, the others used up by stored limits or by their readings alone (`REVIEW_ORGS`) - and the
    child's own access decision runs the walk again on its device. Every one of `TRIES` requests by the hub's own
    measure (`_hub_each`), held to `BOUND` each; each accepted, with no fallback: the child runs the preferred model on
    the second program's subscription, ordered the free organization's record."""
    scene, parent, record = review_scene
    _accepted(monkeypatch, accepted=True)
    desk, ops = keys.bill.meter.desk, keys.bill.meter.ops
    room = {**CAPACITY, "vm_memory_budget_mib": 1 << 20, "memory_free_mib": int(2 * TRIES * placement.CHILD_MIB)}
    desk.set_capacity(keys.issuer, room)
    # the test's own work - the operation bodies, the device's heartbeat - before the timed calls
    bodies = [
        {**ops.request(parent, "subagent.request"), "child_model": ASTRA, "child_profile": "review"}
        for _ in range(TRIES)
    ]
    operations = [str(body["operation_id"]) for body in bodies]
    pending = iter(bodies)
    children: list[str] = []
    desk.online(keys.issuer, room)

    def requested() -> None:
        response = ops.register(next(pending))
        _ok(response)
        children.append(str(response.json()["child_session_id"]))

    found = _hub_each(requested, caplog)
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/device/operations (subagent.request, preferred reviewer, private organization, {scene}):"
        f" hub {figure * 1000:.1f} ms (slowest); every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert [ops.state(operation) for operation in operations] == ["accepted"] * TRIES
    assert keys.rows("SELECT count(*) FROM hub.review2_fallback WHERE operation_id = ANY(%s::uuid[])", operations) == [
        (0,)
    ]
    combined = keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id, count(*) FROM hub.session_combination"
        " WHERE session_id = ANY(%s::uuid[]) GROUP BY 1, 2, 3, 4",
        children,
    )
    assert combined == [("codex-app-server", "openai", "subscription", ASTRA, TRIES)], combined
    ordered = keys.rows(
        "SELECT source, key, count(*) FROM hub.session_access WHERE session_id = ANY(%s::uuid[]) GROUP BY 1, 2",
        children,
    )
    assert ordered == [(access.SHARED, record, TRIES)], ordered
    assert figure < BOUND, f"subagent.request, preferred reviewer, {scene}: slowest {figure * 1000:.1f} ms (hub)"
