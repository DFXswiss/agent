"""U-HUB-models (timing, rule E-87, ADR-1191 section 6), ADR-1907: the selection path of a session of an admin's
private organization answers within the maximum for every single call - the one rule (`shared.ADMIN_ORGS`, with and
without the device, and its readings the other way), the release over the private organization and every organization
its owner is an admin of (`released_in`), a whole decision of the session's access, the model picker of the private
organization and a `usage` push of such a session - with the owner an active admin of `ADMIN_ORGS` organizations of
`RELEASED` released subscriptions each, among `NOISE` other organizations and as many private ones in the membership
table. The same decision for a session of one of the admin's organizations (the path that exists already) is measured
next to it: the figures "before" and "after" of the pull request. The volume is an estimate, not a reading of
production.

**The measure.** `POST /v1/tasks`, `POST /v1/tasks/{task}/prompts`, `POST /v1/device/operations` with
`subagent.request` and, since #2397, `PUT /v1/tasks/{task}/model`, `POST /v1/device/outbox` and `POST
/v1/device/work-start` are judged by the hub's own measure of every single request, as ADR-1191 section 2 measures and
as #1942's timing test does (`_hub_each`: the line `hub.request ... ms=` of `agent_hub.http.timing`); strict, no
retry, no percentile. The client's measure of each request is printed beside it.

**Warm as production is warm.** The scenes write their subscription records with SQL, not through the credential
routes, so neither of the two places where production makes the signature checks of a record runs for them: the write
path (`agent_hub.subscriptions.verdict.prepare`, in a worker outside the request) and the job
`subscriptions.warm_signatures` (`verdict.warm`, right after a start and every hour, pull request #1942). Without them
the first decision of a scene checks every candidate's signature itself inside the request (180 checks, about 14 ms)
together with the other costs of a first call, and measures the state right after a restart before that job has run,
not the warm state the bound of these tests is about: on 174dbc0 that first `POST /v1/tasks` was the slowest of its 20
in every one of ten runs (84.3 to 202.9 ms; the others 36.6 to 88.4 ms). So each scene runs the job's work,
`verdict.warm` over every stored record (`_warmed`), after its seed and before the first timed call, and every timed
call still must stay below `BOUND`. For the same reason it then builds the prepared candidate lists as a start does
before it serves and as the write path does after its answer (`_started`, the job `access.candidate_rows`, ADR-1963):
without them the first request built three lists in the request (97 to 123 ms, tr-a09b0f6ef0fb).

**The state before the job.** `test_a_new_task_of_the_private_organization_before_the_signature_job` measures that
state on its own: `BEFORE_JOB` requests of `POST /v1/tasks`, each right after `_restart` of #1942's timing test (the
hub's process caches emptied, the kept signature checks among them, and new connections), without the job. The bound
is asserted on every one of them by the hub's measure, strict, as on every other timed request of this file; in its
own runs it took 42.1 to 88.7 ms by the hub's measure on 3a2fc45, 43c0321 and 09cb6de, but a review measured it on
3a2fc45 at 78.9, 46.1 and 165.1 ms (1 of 3 at 100 ms or more), recorded in V7 of `docs/platform/hub-call-inventory.md`
as a violation until a CI run measures the state within the bound. This file lists nothing as a known violation, so
such a request fails it. The cold first request of a scene that was never warmed (174dbc0, the
client's measure, 84.3 to 202.9 ms) stays recorded in V7 of `docs/platform/hub-call-inventory.md` as a violation with
its figures; it is not the state this test measures.

**What every test run judges.** The bound is judged only by a measuring run (ADR-3753). What eleven of these scenes
prove about the software - the plan of the rule, where a session is placed, what its access is, how often the rule is
read - stands in functions of its own, which a test without the mark `timing` runs as well, over the sizes of `SMALL`
(`small`)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.capacity import later
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.features import ADMIN_PRIVATE, MODEL_ACCESS_ORDER, TASK_MODEL
from agent_hub.http import maximum, timing
from agent_hub.models import access, jobs
from agent_hub.operations import placement
from agent_hub.scheduler import load, reach, sessionvms, settings
from agent_hub.subscriptions import shared, verdict
from agent_hub.urgency import store as urgency_store
from tests.platform.hub import statement_budget
from tests.platform.hub.capacity.test_work_start import PATH as WORK_START
from tests.platform.hub.capacity.test_work_start_disk import MINI_FULL, ROOMY, sized
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.models.candidate_support import pin as _pin
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_access import T0, _decide, _further, _private_org, _session, _task
from tests.platform.hub.models.test_access_candidates_timing import HUB_LINE, _restart
from tests.platform.hub.models.test_admin_private_access import _holds_key, _program_record
from tests.platform.hub.models.test_program_limits_timing import _plan
from tests.platform.hub.models.test_review_child import ASTRA, _accepted, _main
from tests.platform.hub.operations.support import CHILD_NEED
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import usage_body
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_placement_after_answer_timing import CREATE, PROMPT, watched
from tests.platform.hub.scheduler_hold import unwaited
from tests.platform.hub.tasks.test_model import OPUS_48

ANY_LINE = re.compile(r"hub\.request method=\w+ route=(\S+) kind=\w+ status=(\d+) ms=([0-9.]+)")
"""The hub's line of one request of any method (`HUB_LINE` names `POST` only): the picker's `GET` (`_hub_each`)."""
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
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
SMALL = {"TRIES": 2, "ADMIN_ORGS": 2, "RELEASED": 2, "NOISE": 2_000}
"""The sizes above for the tests that judge no time (`small`): two calls, so that what is counted per request differs
from what is counted once, and noise enough that a scan of the memberships would cost more than its index. The number of
calls does not show that a device is passed over: `private_only_first` does."""
CORES, FIRST_CORES = 16, 1024
"""The CPU cores a device and the private-only device report in the tests of `private_only_first`."""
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
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scenes of the test at the sizes of `SMALL`, analyzed but not quieted, as nothing is measured; requested ahead
    of the scene (`usefixtures`)."""

    def analyzed(database: HubDatabase, *tables: str) -> None:
        with database.admin() as admin:
            admin.execute("ANALYZE " + ", ".join(tables))

    for name, value in {**SMALL, "quiet": analyzed}.items():
        monkeypatch.setitem(globals(), name, value)


@pytest.fixture
def private_only_first(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The private-only device is the one the hub's order takes for every call, so only the rule moves a session off it:
    it reports far more cores than the others (`FIRST_CORES`; the order takes the fewest work units per core,
    `occupancy.after`), and no session placed before counts as one whose VM the next one joins (`sessionvms.AWAIT`),
    which would keep every later session on the first one's device. Requested ahead of the scene (`usefixtures`)."""
    desk, first = keys.bill.meter.desk, keys.bill.scene.other_device
    stored = desk.set_capacity

    def reported(device: Actor, capacity: Mapping[str, int]) -> None:
        stored(device, {**capacity, "cpus": FIRST_CORES if device.id == first.id else CORES})

    monkeypatch.setattr(desk, "set_capacity", reported)
    monkeypatch.setattr(sessionvms, "AWAIT", timedelta(0))
    for device in (keys.device, first):
        desk.online(device)


def _within(figures: dict[str, float]) -> None:
    """Every figure (the slowest call of its kind, in seconds) stays below `BOUND`."""
    assert all(seconds < BOUND for seconds in figures.values()), figures


@pytest.fixture
def estate(keys: Keys, migrated_db: HubDatabase, bound: None) -> tuple[str, list[str], str, str]:
    """The volume (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`): its bulk loads
    are test data, never a call of the hub."""
    with statement_budget.fixture_setup("estate"):
        found = _estate(keys)
        quiet(migrated_db, *SEEDED)
    _warmed(keys)
    return found


def _warmed(keys: Keys, records: int | None = None) -> None:
    """The signature checks of every stored record made before the first timed call, as production has them made by
    the write path and the job `subscriptions.warm_signatures` (module docstring, "Warm as production is warm"): the
    job's own work, `verdict.warm`, outside the fixture's setup, so the statement budget judges its statements as a
    job's; at least `records` (the scene's, where none is named) are judged."""
    _checked(keys, ADMIN_ORGS * RELEASED if records is None else records)
    _started(keys)


def _checked(keys: Keys, records: int) -> None:
    """`verdict.warm` over every stored record of both agent programs, at least `records` of them: it keeps the
    signature checks and, on its way, the verified membership logs of the records' owners, which a start verifies
    before the hub serves as well (`orgs.logs.warm_org_logs`)."""
    judged = verdict.warm(lambda: transaction(keys.hub.pool), keys.hub.config.platform_root_key)
    assert judged >= records, judged


def _started(keys: Keys) -> None:
    """The prepared candidate lists built as production builds them before a timed request: the pass of the job
    `access.candidate_rows` that a start runs before the hub serves (`at_start`, ADR-1963 section 2) and the write
    path's rebuild after its answer - the scenes write with SQL, so neither ran for them. A list of the scene the pass
    does not build leaves its candidates to the request, which the bound then judges."""
    jobs.candidate_rows_pass(keys.hub)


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


def _each(call: Callable[[], object]) -> list[float]:
    """The seconds of each of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call)."""
    found = []
    for _ in range(TRIES):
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
    tries: int | None = None,
    before: Callable[[], object] = lambda: None,
    after: Callable[[], object] = lambda: None,
    *,
    line: re.Pattern[str] = HUB_LINE,
) -> list[tuple[float, float]]:
    """`(hub, client)` seconds of each of `tries` requests (default `TRIES`), as #1942's timing test measures them: the
    hub's own measure of the request (ADR-1191 section 2, the line `hub.request ... ms=` of `agent_hub.http.timing`:
    from the hand-over of the request to the last byte of its answer) and the client's; `before` and `after` run around
    each, outside the measure. Each call makes exactly one request."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    found = []
    for _ in range(TRIES if tries is None else tries):
        before()
        caplog.clear()
        with unwaited():  # the client's time ends with the answer, not with the worker's placement after it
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


def _members_by_key(keys: Keys, statement: str, params: dict[str, Any]) -> None:
    """The plan of `statement` reads `hub.org_member`, and every read has an organization or a principal in its index
    condition: none is a sequential scan or an index read whole."""
    with keys.hub.pool.connection() as connection:
        nodes = _plan(connection, statement, params)
    reads = [node for node in nodes if node.get("Relation Name") == "org_member"]
    assert reads, nodes
    for node in reads:
        # a bitmap heap scan carries the condition of its index scan as its recheck condition
        condition = str(node.get("Index Cond") or node.get("Recheck Cond"))
        assert ".org_id = " in condition or ".principal_id = " in condition, node


def _selected(
    keys: Keys, estate: tuple[str, list[str], str, str], caplog: pytest.LogCaptureFixture
) -> dict[str, float]:
    private, orgs, session, theirs = estate
    writer = keys.bill.scene.writer
    names = {"org": private, "owner": writer.id, "device": keys.device.id, **shared.FEATURE_NAMES}
    for condition in (shared.ON_DEVICE, shared.ON_ORG_DEVICE):
        _members_by_key(keys, shared.ADMIN_ORGS + condition, names)
    with keys.hub.pool.connection() as connection:
        assert shared.admin_orgs(connection, private, writer.id, on=True, device=keys.device.id) == sorted(orgs)
        released = shared.released_in(connection, [private, *orgs], None, kinds=shared.KINDS)
        assert len(released) == ADMIN_ORGS * RELEASED
        figures = {
            "ADMIN_ORGS (with the device)": _slowest(
                lambda: shared.admin_orgs(connection, private, writer.id, on=True, device=keys.device.id)
            ),
            "ADMIN_ORGS": _slowest(lambda: shared.admin_orgs(connection, private, writer.id, on=True)),
            "ADMIN_PRIVATE_OF": _slowest(lambda: shared.admin_private_of(connection, orgs, on=True)),
            "ADMIN_ORGS_OF": _slowest(lambda: shared.admin_orgs_of(connection, [private], on=True)),
            "released_in (one organization, before)": _slowest(
                lambda: shared.released_in(connection, [keys.org], None, kinds=shared.KINDS)
            ),
            "released_in (private + admin organizations, after)": _slowest(
                lambda: shared.released_in(connection, [private, *orgs], None, kinds=shared.KINDS)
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
    _ok(stored_models(keys.hub, writer, private))  # the row the job `models.lists` keeps, which the request reads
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
    return {**figures, **{name: max(hub for hub, _client in found) for name, found in measured.items()}}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_selection_of_an_admins_private_organization_answers_within_the_maximum(
    keys: Keys, estate: tuple[str, list[str], str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """`_selected` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_selected(keys, estate, caplog))


@pytest.mark.usefixtures("small")
def test_the_selection_of_an_admins_private_organization_scans_no_membership_and_takes_the_admins_releases(
    keys: Keys, estate: tuple[str, list[str], str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """`_selected` in every test run."""
    _selected(keys, estate, caplog)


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
    """`POST /v1/tasks` in the private organization's workgroup answers within the maximum for every single request:
    while the switch is on its default access kind (`agents.defaults._pooled` through `shared.serving`) reads the rule
    and a wider `released_in`, and the worker's placement right after the answer (#2763) decides the session's access
    over the admin organizations' subscriptions (`test_the_placement_after_the_answer_of_the_private_organization`).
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


def _new_tasks_beside(keys: Keys, private_estate: str, caplog: pytest.LogCaptureFixture) -> dict[str, float]:
    """#2397: `POST /v1/tasks` in the private organization's workgroup while the scene's other device - which acts in
    the private organization only, in none of the admin organizations - is online beside the scene's device. The
    placement judges both candidates by the one rule of the decision (`agent_hub.scheduler.reach.subscriptions`:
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
    return {"POST /v1/tasks beside a private-only device": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_new_task_of_the_private_organization_beside_a_private_only_device_is_measured(
    keys: Keys, private_estate: str, caplog: pytest.LogCaptureFixture
) -> None:
    """`_new_tasks_beside` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_new_tasks_beside(keys, private_estate, caplog))


@pytest.mark.usefixtures("small", "private_only_first")
def test_a_new_task_of_the_private_organization_passes_over_a_private_only_device(
    keys: Keys, private_estate: str, caplog: pytest.LogCaptureFixture
) -> None:
    """`_new_tasks_beside` in every test run."""
    _new_tasks_beside(keys, private_estate, caplog)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_new_task_of_the_private_organization_before_the_signature_job(
    keys: Keys, private_cold: str, caplog: pytest.LogCaptureFixture
) -> None:
    """`POST /v1/tasks` in the private organization's workgroup right after a restart before the job
    `subscriptions.warm_signatures` has run (module docstring, "The state before the job"): each of `BEFORE_JOB`
    requests after `_restart` and the pass a start runs before it serves (`_started`: the job `access.candidate_rows`,
    `at_start`), so no kept signature check helps it and its decision reads the prepared lists, whose stored verdicts
    need no signature check (ADR-1963 section 3). Each request is judged by the
    hub's own measure and must stay below `BOUND`, strict, as every other timed request of this file. As in the warm
    test, the other device is offline and each request's decision must have the source `shared`."""
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    kinds: list[str] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        kinds.append(response.json()["task"]["combination"]["access_kind"])

    _only_scene_device(keys)

    def restarted() -> None:
        _restart(keys)
        _started(keys)  # what a start runs before it serves (`at_start`), not the signature job

    found = _hub_each(created, caplog, BEFORE_JOB, restarted, _each_decided_shared(keys))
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
def test_a_follow_up_and_a_subagent_of_the_private_organization_answer_within_the_maximum(
    keys: Keys, ended_tasks: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    """The two other calls whose new session of the private organization gets its access decided, each within the
    maximum on every single request (neither is an open call, ADR-1191 section 5): `POST /v1/tasks/{task}/prompts` to a
    task whose main session stopped (V6 of `docs/platform/hub-call-inventory.md`; since #2763 the scheduler's worker
    decides it right after the answer) and `POST /v1/device/operations` with a `subagent.request` of such a session
    (V33, decided in the request). Each new session is placed on one
    of the admin organizations' released subscriptions. Each request is judged by the hub's own measure (`_hub_each`);
    the client's is printed beside it. The tasks whose main session ran and stopped come from the fixture `ended_tasks`,
    whose setup builds them inside `statement_budget.fixture_setup` with the other device offline: a slow statement of
    the test's own SQL there is reported, not failed; every statement of this test's call is judged as always."""
    writer, desk, ops = keys.bill.scene.writer, keys.bill.meter.desk, keys.bill.meter.ops
    tasks = ended_tasks
    _task, parent = ops.session(keys.device)
    # room for every session of the scene on the scene's device, the only one online (`_only_scene_device`): the free
    # RAM of twice `TRIES` children and a VM slot for each new session, given with the heartbeat below, which stores
    # the capacity it carries (`Desk.online`) - a capacity set before it would be replaced by the default one, and with
    # the hub switch `child_anywhere` on the children after the first few would then wait or be refused
    capacity = {
        **CAPACITY,
        "vm_memory_budget_mib": 1 << 20,
        "memory_free_mib": int(2 * TRIES * CHILD_NEED),
    }
    # the test's own work - the signed prompt events, the operation bodies, the device's heartbeat - is done before the
    # timed calls, so each figure is the hub's request alone
    prompts = iter([(task, desk.prompt_event(writer, task)) for task in tasks])
    bodies = [ops.request(parent, "subagent.request") for _ in range(TRIES)]
    operations = [str(body["operation_id"]) for body in bodies]
    pending = iter(bodies)
    desk.online(keys.device, capacity)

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


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_placement_after_the_answer_of_the_private_organization(
    keys: Keys, ended_tasks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the scheduler's worker costs right after the answer of the two calls that create a main session (#2763,
    ADR-2431 decision 9 as amended), at the volume bound of 180 candidates: `POST /v1/tasks` and a follow-up to a task
    whose main session stopped, `TRIES` calls each. `Watched` prints each request at the hub, the statements of the
    route and of the worker, each hold of the global audit lock and the time until the device is told. No request and
    no hold reaches `BOUND`: every other writer waits for that lock in one statement, which would last as long. Every
    new main session is decided over the admin organizations' released subscriptions (`_shared_starts`)."""
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    # room for every session of the scene and of the calls on the scene's device, the only one online (`ended_tasks`)
    capacity = {
        **CAPACITY,
        "vm_memory_budget_mib": 1 << 20,
        "memory_free_mib": 1 << 20,
    }
    desk.online(keys.device, capacity)
    remaining = iter(ended_tasks)

    def created() -> str:
        response = desk.create(writer)
        _ok(response)
        return str(response.json()["session"]["session_id"])

    def followed() -> str:
        response = desk.prompt(writer, next(remaining))
        _ok(response)
        return str(response.json()["session_id"])

    before = _shared_starts(keys).get(access.SHARED, 0)
    with watched(keys.hub.app, monkeypatch) as placements:
        placements.measured(f"{CREATE} (private organization, 180 candidates)", CREATE, created)
        placements.measured(f"{PROMPT} (private organization, new main session, 180 candidates)", PROMPT, followed)
    assert _shared_starts(keys).get(access.SHARED, 0) == before + 2 * TRIES
    assert placements.over(BOUND) == {}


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
    judges them by the one rule (`reach.subscriptions`). The hub's and the client's seconds of each request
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


def _follow_ups_beside(
    keys: Keys, ended_tasks: list[str], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> dict[str, float]:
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
    return {"a follow-up beside a private-only device": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_follow_up_of_the_private_organization_beside_a_private_only_device_is_measured(
    keys: Keys, ended_tasks: list[str], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_follow_ups_beside` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_follow_ups_beside(keys, ended_tasks, caplog, monkeypatch))


@pytest.mark.usefixtures("small", "private_only_first")
def test_a_follow_up_of_the_private_organization_passes_over_a_private_only_device(
    keys: Keys, ended_tasks: list[str], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_follow_ups_beside` in every test run."""
    _follow_ups_beside(keys, ended_tasks, caplog, monkeypatch)


@pytest.fixture
def program_ended_tasks(keys: Keys, program_task_scene: tuple[str, list[str]]) -> tuple[str, list[str], list[str]]:
    """`program_task_scene` with `TRIES` tasks of `_ended` (pinned to the second program's subscription, the
    workgroup's default), built in the fixture's setup with the scene's other device offline (as `ended_tasks`); the
    other device then announces the program's runtime, so it is a candidate of each follow-up beside the scene's device,
    acting in the private organization only. `(the scene's name, the free records, the tasks)`."""
    scene, records = program_task_scene
    with statement_budget.fixture_setup("program_ended_tasks"):
        _only_scene_device(keys)
        keys.bill.meter.desk.online(keys.device)
        tasks = [_ended(keys) for _ in range(TRIES)]
        keys.execute(
            "UPDATE hub.device SET features = features || %s::text[] WHERE id = %s",
            [MODEL_ACCESS_ORDER, "agent.codex-app-server"],
            keys.bill.scene.other_device.id,
        )
    return scene, records, tasks


def _program_follow_ups_beside(
    keys: Keys,
    program_ended_tasks: tuple[str, list[str], list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, float]:
    """#2397 (V6): the follow-up of the test before for a task pinned to the second program's subscription
    (`PROGRAM_ORGS`): its placement judges both candidates by the one rule and reads the records of the private
    organization and of the organizations served (`reach._records`, `shared.admin_records` bound and fail closed) once
    per request. Every new main session lands on the scene's device and is ordered a free record (`_each_ordered`).
    Every one of `TRIES` requests by the hub's own measure, held to `BOUND` each."""
    scene, records, tasks = program_ended_tasks
    judged = _judged(monkeypatch)
    further: list[int] = []
    original = reach.subscriptions

    def counted(*args: Any, **options: Any) -> reach.Subscriptions:
        found = original(*args, **options)
        further.append(len(found.released))
        return found

    monkeypatch.setattr(reach, "subscriptions", counted)
    found, placed = _followed_beside(keys, tasks, caplog, _each_ordered(keys, records))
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
    return {f"a second program's follow-up, {scene}": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_second_program_follow_up_beside_a_private_only_device_is_measured(
    keys: Keys,
    program_ended_tasks: tuple[str, list[str], list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_program_follow_ups_beside` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_program_follow_ups_beside(keys, program_ended_tasks, caplog, monkeypatch))


@pytest.mark.parametrize("program_task_scene", [(3, "last")], indirect=True, ids=["3-orgs-last-free"])
@pytest.mark.usefixtures("small", "private_only_first")
def test_a_second_program_follow_up_passes_over_a_private_only_device(
    keys: Keys,
    program_ended_tasks: tuple[str, list[str], list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_program_follow_ups_beside` in every test run."""
    _program_follow_ups_beside(keys, program_ended_tasks, caplog, monkeypatch)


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
    calls), `POST /v1/tasks` and the private organization's quotas, which name the state, each within the maximum by the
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
def test_the_second_programs_decision_of_the_private_organization_answers_within_the_maximum(
    keys: Keys,
    estate: tuple[str, list[str], str, str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decision of a session of the private organization pinned to the second program's subscription (ADR-1907
    with ADR-1882 as amended): each of the `ADMIN_ORGS` organizations holds its own record of it, and the session's
    device holds each one's credential key (`_key_holder`, no stub). So the decision reads the rule with the device
    (`admin_served`), the records of the organizations served for (`shared.admin_records`, one statement with the
    volume bound of ADR-1907 section 7a, run pinned: three statements), their release once (one call of the one
    rule `released_owners`, two statements) and the limits, readings and needs of all of them at once - the extra
    reading - next to a session of one of
    them pinned the same way (before), each call of `access.decide` timed on its own around the hub's function (no
    request carries it here) and held to `BOUND` each; and the model picker of the private organization, which probes
    their records (`choice._family_pool`), by the hub's own measure of each request (`_hub_each`), held to `BOUND`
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
    _checked(keys, len(records))  # their logs and signatures as a start or the write path leaves them
    with keys.hub.pool.connection() as connection:
        served = {private: shared.admin_orgs(connection, private, keys.bill.scene.writer.id, on=True, devices=False)}
        assert shared.candidates_of(connection, served) == {private: shared.ADMIN_PRIVATE_LIMIT}
    for pinned in (session, theirs):
        _pin(keys, pinned)
    # every timed decision of the private organization's session reads the release of the organizations served for
    # (counted around the hub's function, which still runs whole)
    released: list[int] = []
    read_released = access.released_owners

    def counted(*args: Any) -> Any:
        found = read_released(*args)
        released.append(len(found))
        return found

    monkeypatch.setattr(access, "released_owners", counted)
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
    # private organization's session the first of the one ranking over all of them: no reading and no placement, so the
    # lower ID
    assert orders[theirs] == [access.Order("subscription", access.SHARED, records[keys.org])] * TRIES
    assert orders[session] == [access.Order("subscription", access.SHARED, min(records.values()))] * TRIES
    # each of them found the session's device holding the key of every organization whose record it asked for
    assert released == [1] * TRIES + [ADMIN_ORGS] * TRIES, released
    writer = keys.bill.scene.writer
    _ok(stored_models(keys.hub, writer, private))  # the row the job `models.lists` keeps, which the request reads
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


PROGRAM_ORGS = ((3, "all"), (20, "all"), (20, "last"))
"""The scenes of `test_a_second_program_task_of_the_private_organization_is_measured`: how many organizations the writer
is an active admin of, each holding its own subscription of the second program, and which of their records is free -
all of them (each new session takes the one with the fewest placements) or only the last. Either way the decision reads
all of them with the same statements."""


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
    _checked(keys, count)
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


def _free(which: str) -> str:
    """The words of a scene's name for the records that are free (`PROGRAM_ORGS`, `REVIEW_ORGS`)."""
    return "every one free" if which == "all" else "the last free"


@pytest.fixture(params=PROGRAM_ORGS, ids=lambda param: f"{param[0]}-orgs-{param[1]}-free")
def program_task_scene(
    keys: Keys, migrated_db: HubDatabase, bound: None, request: pytest.FixtureRequest
) -> tuple[str, list[str]]:
    """`_program_task_scene` of `PROGRAM_ORGS` organizations, loaded as the fixture's setup
    (`statement_budget.fixture_setup`): its bulk loads are test data, never a call of the hub. With `last` every record
    but the last organization's is used up (a limit the hub keeps under its ID, until long after the test). `(the
    scene's name, the free records, one of which every decision takes)`."""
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
    return f"{count} admin organizations with a record, {_free(free)}", records if free == "all" else records[-1:]


def _each_ordered(keys: Keys, records: list[str]) -> Callable[[], object]:
    """An `after` of `_hub_each`: the request just measured placed exactly one new main session of the private
    organization, ordered one of the second program's subscriptions `records` (`shared` with its ID), as its current
    order says."""
    query = (
        "SELECT count(*) FROM hub.session_access a JOIN hub.session s ON s.id = a.session_id"
        " WHERE s.org_id = %s AND a.kind = 'subscription' AND a.source = 'shared' AND a.key = ANY(%s::text[])"
    )
    seen = [keys.rows(query, keys.org, records)[0][0]]

    def check() -> None:
        [(now,)] = keys.rows(query, keys.org, records)
        assert now == seen[0] + 1, (seen[0], now)
        seen[0] = now

    return check


def _program_tasks(
    keys: Keys, program_task_scene: tuple[str, list[str]], caplog: pytest.LogCaptureFixture
) -> dict[str, float]:
    """`POST /v1/tasks` of a task of the private organization pinned to the second program's subscription (its
    workgroup's default), the request that carries the extended decision (ADR-1907, "The organization's own
    subscription of the second program"): its
    placement decides the new main session over the records of `count` organizations the writer is an active admin of,
    each holding its own record, released to the session's device by its keys (`_key_holder`, no stub). Every one of
    `TRIES` requests by
    the hub's own measure (`_hub_each`), held to `BOUND` each; each placed one new main session ordered a free
    record (`_each_ordered`). The private organization holds no record of its own, so each decision reads the records'
    statement, their release once and the limits, readings and needs of all of them at once (`PROGRAM_ORGS`)."""
    scene, records = program_task_scene
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    combinations: list[tuple[str, str]] = []

    def created() -> None:
        response = desk.create(writer)
        _ok(response)
        found = response.json()["task"]["combination"]
        combinations.append((found["provider_family"], found["access_kind"]))

    _only_scene_device(keys)
    desk.online(keys.device)
    found = _hub_each(created, caplog, after=_each_ordered(keys, records))
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/tasks (private organization, second program, {scene}):"
        f" hub {figure * 1000:.1f} ms (slowest); every request hub ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert set(combinations) == {("openai", "subscription")}
    return {f"POST /v1/tasks, second program, {scene}": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_second_program_task_of_the_private_organization_is_measured(
    keys: Keys, program_task_scene: tuple[str, list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    """`_program_tasks` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_program_tasks(keys, program_task_scene, caplog))


@pytest.mark.parametrize("program_task_scene", [(3, "last")], indirect=True, ids=["3-orgs-last-free"])
@pytest.mark.usefixtures("small")
def test_a_second_program_task_of_the_private_organization_is_ordered_the_free_record(
    keys: Keys, program_task_scene: tuple[str, list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    """`_program_tasks` in every test run."""
    _program_tasks(keys, program_task_scene, caplog)


REVIEW_ORGS = ((3, "all", "limits"), (3, "last", "limits"), (20, "last", "limits"), (20, "last", "readings"))
"""The scenes of `test_a_preferred_reviewer_of_the_private_organization_is_measured`: how many organizations the writer
is an active admin of, each holding its own subscription of the second program; which of their records is free -
all of them, or only the last (every earlier one used up, so the reviewer's request judges each organization's record);
and what used the earlier ones up: a stored limit, or - no limit stored - the newest reading's window.
`review2_fallback.judged` reads the limits, the needs and the readings of an organization's records with one statement
each."""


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
    """`device` - where a review child of the second program runs, here not its parent's device - acts in each of `orgs`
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
) -> tuple[str, str, list[str]]:
    """The private organization of `_program_task_scene` with `REVIEW_ORGS` organizations, without the second program
    as its workgroup's default (its task is a first-program task, whose Review 2 the preferred model of the second
    program takes), and a working main session of such a task (`test_review_child._main`: the other device has room
    for review children and runs the program); that device acts in every admin organization (`_also_acts_in`). With
    `last` every record but the last organization's is used up - by a stored limit (`limits`,
    `_exhausted`) or by its newest reading alone (`readings`, `_read_up`). Loaded as the fixture's setup. `(the scene's
    name, the parent session, the free records, one of which every reviewer takes)`."""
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
    scene = f"{count} admin organizations with a record, {_free(free)}"
    if free == "last":
        scene += f", the others used up by {'stored limits' if by == 'limits' else 'their newest readings'}"
    return scene, parent, records if free == "all" else records[-1:]


def _reviewers(
    keys: Keys,
    review_scene: tuple[str, str, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, float]:
    """`POST /v1/device/operations` with a Review 2 `subagent.request` for the preferred model of the second program
    (ADR-1882 decision 4) of a task of the private organization, which holds no record of its own (V33): the
    registration's reviewer decision (`review_child._access`) walks the admin organizations' records in the access
    walk's order, judging each organization's (`review2_fallback.judged`) up to the first free one - one with all of
    them free, all of them with only the last free, the others used up by stored limits or by their readings alone
    (`REVIEW_ORGS`) - and the child's own access decision runs the walk again on its device. Every one of `TRIES`
    requests by the hub's own measure (`_hub_each`), held to `BOUND` each; each accepted, with no fallback: the child
    runs the preferred model on the second program's subscription, ordered a free record."""
    scene, parent, records = review_scene
    _accepted(monkeypatch, accepted=True)
    desk, ops = keys.bill.meter.desk, keys.bill.meter.ops
    room = {**CAPACITY, "vm_memory_budget_mib": 1 << 20, "memory_free_mib": int(2 * TRIES * CHILD_NEED)}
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
        "SELECT source, key = ANY(%s::text[]), count(*) FROM hub.session_access WHERE session_id = ANY(%s::uuid[])"
        " GROUP BY 1, 2",
        records,
        children,
    )
    assert ordered == [(access.SHARED, True, TRIES)], ordered
    return {f"subagent.request, preferred reviewer, {scene}": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_preferred_reviewer_of_the_private_organization_is_measured(
    keys: Keys,
    review_scene: tuple[str, str, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_reviewers` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_reviewers(keys, review_scene, caplog, monkeypatch))


@pytest.mark.parametrize(
    "review_scene",
    [(3, "last", "limits"), (3, "last", "readings")],
    indirect=True,
    ids=["3-orgs-last-free-by-limits", "3-orgs-last-free-by-readings"],
)
@pytest.mark.usefixtures("small")
def test_a_preferred_reviewer_of_the_private_organization_takes_the_free_record_without_a_fallback(
    keys: Keys,
    review_scene: tuple[str, str, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_reviewers` in every test run, with the earlier records used up by stored limits and by their readings alone."""
    _reviewers(keys, review_scene, caplog, monkeypatch)


@dataclass(frozen=True)
class Trio:
    """The devices of `trio_estate` (#2397): `serving`, the scene's device, acting in every admin organization;
    `private_only`, the scene's other device, acting in the private organization only; and `source`, a third device of
    the workgroup acting in every admin organization as well, on which the sessions of a route's scene run and which
    every placement of the route leaves or passes. So `load.elsewhere` (which leaves the source out) and `load.decide`
    both keep the serving and the private-only device as usable candidates beside each other."""

    serving: Actor
    private_only: Actor
    source: Actor

    @property
    def beside(self) -> list[str]:
        """The two devices every placement of these tests judges by the one rule, sorted."""
        return sorted([self.serving.id, self.private_only.id])


def _joined_device(keys: Keys) -> Actor:
    """A third org device of the scene's organization assigned to its workgroup (as `capacity.test_moves.Moves.device`
    adds one), joined while the organization still has its founder, so it holds the workgroup's keys."""
    desk = keys.bill.meter.desk
    world = desk.scene.world
    found: Actor = world.device()
    world.join(desk.scene.draft, found, wgs={desk.wg: "device"})
    desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", desk.org, found.id)
    return found


def _serving(keys: Keys, device: Actor) -> None:
    """`device` acts in every admin organization of `_private_scene` as the scene's device does (`_admin_org`: a device
    member, assigned to its workgroup), admits the orders of an admin's private organization and holds a live DFX key of
    the private organization."""
    writer = keys.bill.scene.writer.id
    admin = keys.rows(
        "SELECT o.id::text, o.default_wg::text FROM hub.org o JOIN hub.org_member m ON m.org_id = o.id"
        " WHERE m.principal_id = %s AND m.kind = 'user' AND m.role = 'admin' AND m.removed_seq IS NULL AND o.id <> %s",
        writer,
        keys.org,
    )
    assert len(admin) == ADMIN_ORGS, admin
    member = "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, %s, %s, 0)"
    for org, wg in admin:
        keys.execute(member, org, device.id, "device", "device")
        keys.execute("INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) VALUES (%s, %s, 0)", wg, device.id)
    keys.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = %s", [ADMIN_PRIVATE], device.id)
    keys.execute(
        "INSERT INTO hub.dfx_key (request_id, org_id, device_id, requested_at) VALUES (%s, %s, %s, %s)",
        new_id(),
        keys.org,
        device.id,
        T0,
    )


@pytest.fixture
def trio_estate(keys: Keys, migrated_db: HubDatabase, bound: None) -> Trio:
    """`_private_scene` (the volume bound of 180 candidates) with a third device that serves the admin organizations
    (`_joined_device`, `_serving`), loaded as the fixture's setup, then warmed as production is (`_warmed`)."""
    with statement_budget.fixture_setup("trio_estate"):
        source = _joined_device(keys)
        _private_scene(keys)
        _serving(keys, source)
        quiet(migrated_db, *SEEDED)
    _warmed(keys)
    return Trio(keys.device, keys.bill.scene.other_device, source)


def _on_source(keys: Keys, trio: Trio, count: int) -> list[tuple[str, str]]:
    """`count` tasks of the private organization created through `POST /v1/tasks` while only the source is online, so
    every main session is placed there (`requested`); then the serving and the private-only device come online beside
    it. `(task, session)` each."""
    desk, writer = keys.bill.meter.desk, keys.bill.scene.writer
    desk.offline(trio.serving)
    desk.offline(trio.private_only)
    desk.online(trio.source)
    started = [desk.started(writer) for _ in range(count)]
    placed = keys.rows(
        "SELECT DISTINCT device_id::text FROM hub.session WHERE id = ANY(%s::uuid[])", [s for _, s in started]
    )
    assert placed == [(trio.source.id,)], placed
    desk.online(trio.serving)
    desk.online(trio.private_only)
    return [(str(task), str(session)) for task, session in started]


def _working(keys: Keys, trio: Trio, sessions: list[str], *more: str) -> None:
    """The sessions walked on the source to `working` (their first prompt delivered), then through `more`."""
    for session in sessions:
        keys.bill.meter.desk.walk(session, "vm_assigning", "prompt_delivering", "working", *more, device=trio.source)


def _newest_on(keys: Keys, tasks: list[str]) -> list[tuple[str, int]]:
    """The devices of the newest main session of each of `tasks`, with their counts."""
    found = keys.rows(
        "SELECT d, count(*) FROM (SELECT DISTINCT ON (task_id) device_id::text d FROM hub.session"
        " WHERE task_id = ANY(%s::uuid[]) AND depth = 0 ORDER BY task_id, created_at DESC, id DESC) n"
        " GROUP BY d ORDER BY d",
        tasks,
    )
    return [(str(device), int(count)) for device, count in found]


def _beside_each(trio: Trio, judged: list[tuple[list[str], bool]], *, exactly: bool) -> bool:
    """Every reading of `_judged` judged the serving and the private-only device by the one rule (`exactly`: those two
    alone; else the source may be judged beside them) and found an organization served."""
    return all(
        served and (devices == trio.beside if exactly else set(trio.beside) <= set(devices))
        for devices, served in judged
    )


@pytest.fixture
def model_tasks(keys: Keys, trio_estate: Trio) -> tuple[Trio, list[str]]:
    """`TRIES` tasks of `_on_source` whose main session waits to start (`requested`) on the source, which has not
    announced `task.model`; the serving and the private-only device announce it. Built in the fixture's setup."""
    trio = trio_estate
    with statement_budget.fixture_setup("model_tasks"):
        started = _on_source(keys, trio, TRIES)
        keys.execute(
            "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", TASK_MODEL, trio.source.id
        )
        keys.execute(
            "UPDATE hub.device SET features = features || %s::text[] WHERE id = ANY(%s::uuid[])",
            [TASK_MODEL],
            trio.beside,
        )
    return trio, [task for task, _ in started]


def _model_choices_beside(
    keys: Keys,
    model_tasks: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, float]:
    """#2397 (V25): `PUT /v1/tasks/{task}/model` of a task of the private organization whose main session waits to start
    on a device without `task.model` (`agent_hub.models.choice.replace_outdated`): the hub ends that start and places
    its successor for the task's model (`load.decide` with `model`, `load.choose_reaching`, `load._reached`). With the
    switch on, the placement reads `PRIVATE_ORG_OF` and judges the serving and the private-only device - both run the
    model, the source does not - by the one rule at the volume bound of 180 candidates (`_judged`: once per request,
    exactly those two, an organization served); every successor lands on the serving device. Every one of `TRIES`
    requests by the hub's own measure (`_hub_each`), held to `BOUND` each."""
    trio, tasks = model_tasks
    judged = _judged(monkeypatch)
    writer = keys.bill.scene.writer
    chosen = iter(tasks)

    def put() -> None:
        _ok(writer.browser.put(f"/v1/tasks/{next(chosen)}/model", json={"model_id": OPUS_48}))

    found = _hub_each(put, caplog, line=ANY_LINE)
    figure = max(hub for hub, _client in found)
    placed = _newest_on(keys, tasks)
    print(
        f"\nE-87 PUT /v1/tasks/{{task}}/model (private organization, a private-only device beside): hub"
        f" {figure * 1000:.1f} ms (slowest); placed {placed}; every request hub ms {_ms(found, 0)}, client ms"
        f" {_ms(found, 1)}"
    )
    assert len(judged) == TRIES, judged
    assert _beside_each(trio, judged, exactly=True), judged
    assert placed == [(trio.serving.id, TRIES)], placed
    return {"PUT /v1/tasks/{task}/model beside a private-only device": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_model_choice_of_the_private_organization_beside_a_private_only_device_is_measured(
    keys: Keys,
    model_tasks: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_model_choices_beside` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_model_choices_beside(keys, model_tasks, caplog, monkeypatch))


@pytest.mark.usefixtures("small", "private_only_first")
def test_the_successor_after_a_model_choice_passes_over_a_private_only_device(
    keys: Keys,
    model_tasks: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_model_choices_beside` in every test run."""
    _model_choices_beside(keys, model_tasks, caplog, monkeypatch)


RELEASE_ASKED = (
    "UPDATE hub.session SET release_requested_at = %s, release_cut = false, release_need_mib = 4096"
    " WHERE id = ANY(%s::uuid[])"
)
"""The hub asked the sessions to release for a move without a cut and without a stored target (ADR-631 section 3 step
1, the mark of `agent_hub.capacity.marks.request`), as test data of the fixture."""

OUTBOX_SERIES = ("refused", "interrupted", "released")
"""The three transitions of `test_the_outbox_transitions_of_the_private_organization_beside_a_private_only_device_are_
measured`: a start refused for capacity (`retry.start`), an interrupted session failed after a restart
(`transitions._continue`) and the end of a session a move released (`prompts.move_plan`, `room.plan`,
`load.elsewhere`, then `prompts.moved_to`)."""


@pytest.fixture
def outbox_tasks(keys: Keys, trio_estate: Trio) -> tuple[Trio, dict[str, list[tuple[str, str]]]]:
    """`TRIES` tasks of `_on_source` for each of `OUTBOX_SERIES`, built in the fixture's setup: `refused` waits to start
    on the source (`requested`, its prompt pending); `interrupted` works there and is marked interrupted (a device back
    after a restart, `failover.interrupted_main`); `released` works there, got a follow-up prompt while `idle`, then
    was asked to release (`release_requested_at`, ADR-631) and is `stopping`."""
    trio = trio_estate
    desk, writer = keys.bill.meter.desk, keys.bill.scene.writer
    with statement_budget.fixture_setup("outbox_tasks"):
        started = _on_source(keys, trio, len(OUTBOX_SERIES) * TRIES)
        groups = {name: started[index * TRIES : (index + 1) * TRIES] for index, name in enumerate(OUTBOX_SERIES)}
        _working(keys, trio, [session for _, session in groups["interrupted"]])
        keys.execute(
            "UPDATE hub.session SET interrupted_at = %s WHERE id = ANY(%s::uuid[])",
            keys.hub.clock(),
            [session for _, session in groups["interrupted"]],
        )
        released = [session for _, session in groups["released"]]
        _working(keys, trio, released, "idle")
        for task, _ in groups["released"]:
            _ok(desk.prompt(writer, task))
        keys.execute(RELEASE_ASKED, keys.hub.clock(), released)
        for session in released:
            desk.transition(session, "stopping", "device_short", device=trio.source)
    return trio, groups


def _pushed_each(
    keys: Keys, trio: Trio, started: list[tuple[str, str]], step: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> list[tuple[float, float]]:
    """`POST /v1/device/outbox` by the source with one `session_transition` `step` (state, reason) of each session of
    `started`, every request by the hub's own measure (`_hub_each`); each item taken (`ok`)."""
    outbox = keys.bill.meter.outbox
    seq = [outbox.position(trio.source)]
    sessions = iter(session for _, session in started)

    def pushed() -> None:
        seq[0] += 1
        response = outbox.push(outbox.transition(seq[0], next(sessions), *step), device=trio.source)
        _ok(response)
        assert response.json()["results"][0]["status"] == "ok", response.json()

    return _hub_each(pushed, caplog, len(started))


def _transitions_beside(
    keys: Keys,
    outbox_tasks: tuple[Trio, dict[str, list[tuple[str, str]]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, float]:
    """#2397 (V2): the runner's session transitions through `POST /v1/device/outbox` that place a session of the
    private organization inside the request (`OUTBOX_SERIES`): `failed` `capacity_exhausted` of a waiting start
    (`retry.start`, `load.decide`), `failed` `device_shutdown` of an interrupted session (`transitions._continue`,
    `load.decide`) and `stopped` `device_short` of a session a move released (`handlers_session.prepare`:
    `prompts.move_plan`, `room.plan`, `load.elsewhere`, `load.with_reach`, which judges every usable candidate; then
    `prompts.carry_over`, `moved_to`). With the switch on every placement judges the serving and the private-only device
    by the one rule at the volume bound of 180 candidates (`_judged`: at least once per request, an organization
    served; the source, which serves the admin organizations too, may be judged beside them where it is a candidate);
    no new main session lands on the private-only device. Every one of `TRIES` requests of each series by the hub's
    own measure (`_hub_each`), held to `BOUND` each."""
    trio, groups = outbox_tasks
    judged = _judged(monkeypatch)
    steps = {
        "refused": ("failed", "capacity_exhausted"),
        "interrupted": ("failed", "device_shutdown"),
        "released": ("stopped", "device_short"),
    }
    measured: dict[str, list[tuple[float, float]]] = {}
    readings: dict[str, list[tuple[list[str], bool]]] = {}
    placed: dict[str, list[tuple[str, int]]] = {}
    for name in OUTBOX_SERIES:
        judged.clear()
        measured[name] = _pushed_each(keys, trio, groups[name], steps[name], caplog)
        readings[name] = list(judged)
        placed[name] = _newest_on(keys, [task for task, _ in groups[name]])
    print(
        "".join(
            f"\nE-87 POST /v1/device/outbox ({' '.join(steps[name])}, private organization, a private-only device"
            f" beside): hub {max(hub for hub, _client in found) * 1000:.1f} ms (slowest); readings"
            f" {len(readings[name])}; placed {placed[name]}; every request hub ms {_ms(found, 0)}, client ms"
            f" {_ms(found, 1)}"
            for name, found in measured.items()
        )
    )
    for name in OUTBOX_SERIES:
        assert len(readings[name]) >= TRIES, (name, readings[name])
        assert _beside_each(trio, readings[name], exactly=False), (name, readings[name])
        assert sum(count for _, count in placed[name]) == TRIES, (name, placed[name])
        assert trio.private_only.id not in dict(placed[name]), (name, placed[name])
    return {name: max(hub for hub, _client in found) for name, found in measured.items()}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_outbox_transitions_of_the_private_organization_beside_a_private_only_device_are_measured(
    keys: Keys,
    outbox_tasks: tuple[Trio, dict[str, list[tuple[str, str]]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_transitions_beside` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_transitions_beside(keys, outbox_tasks, caplog, monkeypatch))


@pytest.mark.usefixtures("small", "private_only_first")
def test_the_successor_after_an_outbox_transition_passes_over_a_private_only_device(
    keys: Keys,
    outbox_tasks: tuple[Trio, dict[str, list[tuple[str, str]]]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_transitions_beside` in every test run."""
    _transitions_beside(keys, outbox_tasks, caplog, monkeypatch)


@pytest.fixture
def released_tasks(keys: Keys, trio_estate: Trio) -> tuple[Trio, list[str]]:
    """`TRIES` tasks of `_on_source` whose main session a move released and ended on the source with nothing to carry
    (`stopping`, `stopped` `device_short`), so no next session exists and a follow-up within `MOVE_COOLDOWN` is placed
    like that end (`prompts.pending_move`, `moved_to`). Built in the fixture's setup."""
    trio = trio_estate
    desk = keys.bill.meter.desk
    with statement_budget.fixture_setup("released_tasks"):
        started = _on_source(keys, trio, TRIES)
        sessions = [session for _, session in started]
        _working(keys, trio, sessions, "idle")
        keys.execute(RELEASE_ASKED, keys.hub.clock(), sessions)
        for session in sessions:
            desk.transition(session, "stopping", "device_short", device=trio.source)
            desk.transition(session, "stopped", "device_short", device=trio.source)
        assert _newest_on(keys, [task for task, _ in started]) == [(trio.source.id, TRIES)]
    return trio, [task for task, _ in started]


def _follow_ups_after_a_move(
    keys: Keys,
    released_tasks: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, float]:
    """#2397 (V6): `POST /v1/tasks/{task}/prompts` to a task whose main session a move released and ended without a next
    session: the request computes the room of the move before its locks (`prompts.task_move_plan`, `room.plan`,
    `load.elsewhere`, `load.with_reach`: every usable candidate but the source judged) and places the new main session
    like that end would have (`prompts.moved_to`, `room.pick`). With the switch on the serving and the private-only
    device are judged by the one rule at the volume bound of 180 candidates (`_judged`: at least once per request,
    exactly those two, an organization served); no new main session lands on the private-only device. Every one of
    `TRIES` requests by the hub's own measure (`_hub_each`), held to `BOUND` each."""
    trio, tasks = released_tasks
    judged = _judged(monkeypatch)
    writer, desk = keys.bill.scene.writer, keys.bill.meter.desk
    prompts = iter([(task, desk.prompt_event(writer, task)) for task in tasks])

    def followed() -> None:
        task, event = next(prompts)
        _ok(desk.prompt(writer, task, event))

    found = _hub_each(followed, caplog)
    figure = max(hub for hub, _client in found)
    placed = _newest_on(keys, tasks)
    print(
        f"\nE-87 POST /v1/tasks/{{task}}/prompts (after a move, private organization, a private-only device beside):"
        f" hub {figure * 1000:.1f} ms (slowest); readings {len(judged)}; placed {placed}; every request hub ms"
        f" {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert len(judged) >= TRIES, judged
    assert _beside_each(trio, judged, exactly=False), judged
    assert sum(count for _, count in placed) == TRIES, placed
    assert trio.private_only.id not in dict(placed), placed
    return {"a follow-up after a move beside a private-only device": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_follow_up_after_a_move_of_the_private_organization_beside_a_private_only_device_is_measured(
    keys: Keys,
    released_tasks: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_follow_ups_after_a_move` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_follow_ups_after_a_move(keys, released_tasks, caplog, monkeypatch))


@pytest.mark.usefixtures("small", "private_only_first")
def test_a_follow_up_after_a_move_passes_over_a_private_only_device(
    keys: Keys,
    released_tasks: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_follow_ups_after_a_move` in every test run."""
    _follow_ups_after_a_move(keys, released_tasks, caplog, monkeypatch)


@pytest.fixture
def start_sessions(keys: Keys, trio_estate: Trio) -> tuple[Trio, list[str]]:
    """`TRIES` main sessions of `_on_source` working on the source, each with a work VM, built in the fixture's setup;
    the three devices of the class sold (M6), the source with 8 GiB of disk left to promise (`MINI_FULL`, so a work VM
    of one core does not fit there), the serving and the private-only device with disk to spare (`ROOMY`)."""
    trio = trio_estate
    desk = keys.bill.meter.desk
    with statement_budget.fixture_setup("start_sessions"):
        sessions = [session for _, session in _on_source(keys, trio, TRIES)]
        _working(keys, trio, sessions)
        for session in sessions:
            keys.execute(
                "INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, mem_limit_bytes,"
                " reachable, state) VALUES ('workvm', %s, %s, %s, %s, %s, true, 'running')",
                "wvm-" + new_id().replace("-", "")[-8:],
                keys.hub.clock(),
                trio.source.id,
                session,
                4096 * 1024 * 1024,
            )
        keys.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = ANY(%s::uuid[])", [*trio.beside, trio.source.id])
        desk.online(trio.source, MINI_FULL)
        desk.online(trio.serving, ROOMY)
        desk.online(trio.private_only, ROOMY)
    return trio, sessions


def _work_starts_beside(
    keys: Keys,
    start_sessions: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, float]:
    """#2397 (V23): `POST /v1/device/work-start` of a main session of the private organization whose device has no disk
    for the start while other devices have it: the admission weighs a move (`capacity.starts._move`) and computes its
    plan (`room.plan`, `load.elsewhere`, `load.with_reach`), which judges every usable candidate but the source - the
    heaviest form of the placement. With the switch on the serving and the private-only device are judged by the one
    rule at the volume bound of 180 candidates (`_judged`: exactly once per start, exactly those two, an organization
    served). The hub's worker judges each of the `TRIES` starts after the answer to its first poll, and the second one
    tells it (`agent_hub.capacity.later`): every one of these requests by the hub's own measure (`_hub_each`), held to
    `BOUND` each; the answers of the second polls are printed (the first moves ask a release, later ones meet the bound
    of releases per source and round)."""
    trio, sessions = start_sessions
    judged = _judged(monkeypatch)
    client = keys.bill.meter.outbox.fleet.client(trio.source)
    states: list[str] = []

    def asked() -> Callable[[], None]:
        """One poll of the start of each session in turn."""
        pending = iter(sessions)

        def poll() -> None:
            response = client.post(WORK_START, json=sized(next(pending), 1, 1))
            _ok(response)
            states.append(str(response.json()["state"]))

        return poll

    # the first poll leaves its judgement to the hub's worker, done before the next request; the second tells it
    found = _hub_each(asked(), caplog, after=later.wait)
    assert set(states) == {"waiting"}, states
    states.clear()
    found += _hub_each(asked(), caplog, after=later.wait)
    figure = max(hub for hub, _client in found)
    print(
        f"\nE-87 POST /v1/device/work-start (private organization, a move weighed, a private-only device beside): hub"
        f" {figure * 1000:.1f} ms (slowest); answers {sorted(set(states))}; readings {len(judged)}; every request hub"
        f" ms {_ms(found, 0)}, client ms {_ms(found, 1)}"
    )
    assert len(judged) == TRIES, judged
    assert _beside_each(trio, judged, exactly=True), judged
    return {"POST /v1/device/work-start beside a private-only device": figure}


@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.usefixtures("work_starts_left")
def test_a_work_start_of_the_private_organization_beside_a_private_only_device_is_measured(
    keys: Keys,
    start_sessions: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_work_starts_beside` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_work_starts_beside(keys, start_sessions, caplog, monkeypatch))


@pytest.mark.usefixtures("small", "work_starts_left")
def test_a_work_start_judges_the_devices_beside_the_source_by_the_rule_once(
    keys: Keys,
    start_sessions: tuple[Trio, list[str]],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_work_starts_beside` in every test run."""
    _work_starts_beside(keys, start_sessions, caplog, monkeypatch)


@pytest.fixture
def placed_task(keys: Keys, trio_estate: Trio) -> tuple[Trio, str]:
    """One task of `_on_source`, built in the fixture's setup; all three devices online."""
    with statement_budget.fixture_setup("placed_task"):
        [(task, _session)] = _on_source(keys, trio_estate, 1)
    return trio_estate, task


def _placement_forms(keys: Keys, placed_task: tuple[Trio, str], monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """#2397: the two forms of the placement of a new session of the private organization, each call timed on its own
    around the hub's function at the volume bound of 180 candidates, with all three devices online: `load.decide` (its
    candidates the source, the serving and the private-only device; `load.choose_reaching` judges by the one rule once)
    and `load.elsewhere` off the source (`load.with_reach` judges the serving and the private-only device). The figures
    of the routes and jobs this file does not drive (ADR-1907 section 2, the hub-call inventory) rest on them: every
    caller of `load.decide`, `load.choose_reaching`, `load.elsewhere` or `room.plan` runs one of these two forms."""
    trio, task = placed_task
    judged = _judged(monkeypatch)
    writer, desk = keys.bill.scene.writer.id, keys.bill.meter.desk
    online = keys.hub.config.device_online_seconds
    source = load.Source(trio.source.id, "org", desk.org)

    def decided() -> object:
        with keys.hub.pool.connection() as connection, connection.transaction():
            return load.decide(connection, desk.wg, keys.hub.clock(), online, owner=writer, task=task)

    def elsewhere() -> object:
        with keys.hub.pool.connection() as connection, connection.transaction():
            return load.elsewhere(
                connection, desk.wg, source, keys.hub.clock(), task_id=task, owner=writer, online_seconds=online
            )

    figures = {"load.decide": _each(decided)}
    decide_readings = list(judged)
    judged.clear()
    figures["load.elsewhere"] = _each(elsewhere)
    print(
        "".join(
            f"\nE-87 {name} (private organization, a private-only device beside): {max(found) * 1000:.1f} ms (slowest);"
            f" every call ms {[round(seconds * 1000, 1) for seconds in found]}"
            for name, found in figures.items()
        )
    )
    assert len(decide_readings) == TRIES, decide_readings
    assert _beside_each(trio, decide_readings, exactly=False), decide_readings
    assert len(judged) == TRIES, judged
    assert _beside_each(trio, judged, exactly=True), judged
    return {name: max(found) for name, found in figures.items()}


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_placement_forms_of_the_private_organization_beside_a_private_only_device_are_measured(
    keys: Keys, placed_task: tuple[Trio, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_placement_forms` at the volume of the module docstring, each figure below `BOUND`."""
    _within(_placement_forms(keys, placed_task, monkeypatch))


@pytest.mark.usefixtures("small")
def test_both_placement_forms_judge_the_private_only_device_by_the_rule_once(
    keys: Keys, placed_task: tuple[Trio, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_placement_forms` in every test run."""
    _placement_forms(keys, placed_task, monkeypatch)
