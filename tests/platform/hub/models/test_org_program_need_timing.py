"""U-HUB-models (timing, rule E-87, ADR-1191 section 2): the requests that keep and read what an organization's
subscriptions of the second agent program need (ADR-1882, "Built: the runner keeps the records by ID", point 8) answer
within the maximum for every single request and every single statement, as the hub itself times them
(`agent_hub.http.timing`).

The volume: one organization with 201 records of the kind, the most it may hold - each with a limit that ended, a limit
that holds, a reading and a need; all but one are used up and need a login -, and beside them `OTHERS` records of other
owners with a limit and a need each. It is an estimate of production's: no production row was read. The sessions of many
owners are the volume of `test_org_program_records_timing.py`, not of this file.
Marked `timing`: it runs only in a measuring run."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, PROGRAM_RECORDS
from agent_hub.http import timing
from agent_hub.usage import binding
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys, stored_models
from tests.platform.hub.models.test_org_program_records_timing import _load, _records
from tests.platform.hub.models.test_pinned import CLAUDE_LOGIN, CODEX_LOGIN, _desk, _obeying, _pooled, _put
from tests.platform.hub.models.test_review_child_timing import (  # noqa: F401 - `bound` is a fixture
    BOUND,
    RUNTIME,
    TRIES,
    _other_device,
    bound,
)
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing, pytest.mark.timeout(900)]

OTHERS = 100_000
"""Records of other owners, each with a limit and a need."""
_OTHER_RECORDS = """
INSERT INTO hub.credential
SELECT (jsonb_populate_record(c, jsonb_build_object('id', gen_random_uuid(), 'owner_id', gen_random_uuid(),
  'owner_kind', CASE WHEN i %% 2 = 0 THEN 'org' ELSE 'user' END,
  'kind', CASE WHEN i %% 2 = 0 THEN c.kind ELSE 'claude_subscription' END))).*
FROM hub.credential c, generate_series(1, %(count)s) i
WHERE c.owner_id = %(org)s AND c.kind = 'openai_subscription' AND c.is_primary
"""
_OTHER_LIMITS = """
INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id, created_at)
SELECT gen_random_uuid(), c.id::text, 'blocked', %(now)s - interval '1 hour', NULL, NULL, c.owner_id,
  gen_random_uuid(), %(device)s, %(now)s
FROM hub.credential c WHERE c.owner_id <> %(org)s AND c.kind IN ('claude_subscription', 'openai_subscription')
"""
_NEEDS = """
INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)
SELECT c.id, c.owner_id, 'renewal_failed', 'manual', %(at)s, %(at)s, %(device)s
FROM hub.credential c WHERE c.kind IN ('claude_subscription', 'openai_subscription') AND c.id::text <> %(free)s
"""


@pytest.fixture
def free(keys: Keys, migrated_db: HubDatabase) -> Iterator[str]:
    """The volume (module docstring), loaded as the fixture's setup; the one record that needs nothing."""
    binding.bind(keys.hub.config)
    with statement_budget.fixture_setup("free"):
        found = _records(keys)
        now = keys.hub.clock()
        values = {"org": _desk(keys).org, "now": now, "device": keys.device.id, "count": OTHERS}
        _load(keys, _OTHER_RECORDS, **values)
        _load(keys, _OTHER_LIMITS, **values)
        _load(keys, _NEEDS, at=now - timedelta(minutes=5), device=keys.device.id, free=found)
        # the needs count: they were reported since the newest version of each record was stored
        keys.execute("UPDATE hub.credential SET updated_at = %s", now - timedelta(minutes=10))
        quiet(migrated_db, "hub.credential", "hub.access_limit", "hub.subscription_quota", "hub.subscription_need")
    yield found
    binding.unbind()


class Each(timing.Timings):
    """The hub's figures with every request's duration in seconds, in the order they ended."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[float] = []

    def request(self, method: str, route: str, kind: str, seconds: float) -> None:
        super().request(method, route, kind, seconds)
        self.requests.append(seconds)


class Measured:
    """The figures of the hub itself: per name the slowest of `TRIES` requests (each counts, no percentile) and the
    slowest statement of their route, in seconds."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.found: list[tuple[str, float, float]] = []

    def requests(self, name: str, method: str, route: str, call: Callable[[int], object]) -> None:
        figures = Each()
        with self.monkeypatch.context() as patched:
            patched.setattr(timing, "TIMINGS", figures)
            patched.setattr(timing, "SLOW_SECONDS", BOUND)  # a request over the bound says where its time went
            for number in range(TRIES):
                call(number)
            # the hub counts a request once it is over, which may be just after its answer arrived
            deadline = time.monotonic() + 10
            while sum(item.count for item in figures.snapshot().routes) < TRIES and time.monotonic() < deadline:
                time.sleep(0.01)
            kept = figures.snapshot()
        [request] = kept.routes
        assert (request.method, request.route, request.count) == (method, route, TRIES)
        owned = [item for item in kept.statements if item.owner.startswith(f"{method} {route}")]
        owned.sort(key=lambda item: -item.largest)
        label, statement = f"{method} {route} ({name})", owned[0].largest
        self.found.append((label, request.largest, statement))
        print(f"\nE-87 {label}: slowest request {request.largest * 1000:.1f} ms, statement {statement * 1000:.1f} ms")
        print(f"E-87 every request, ms: {[round(seconds * 1000, 1) for seconds in figures.requests]}")
        for item in owned[:3]:
            mean = item.seconds / item.count * 1000
            print(
                f"E-87 statement {item.largest * 1000:.1f} ms, mean {mean:.1f}, x{item.count}: {item.shape.text[:150]}"
            )

    def hold(self) -> None:
        """Hold every figure to the bound."""
        assert all(request < BOUND and statement < BOUND for _name, request, statement in self.found), self.found


def _parent(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> str:
    """A working main session that asks for reviewers; both devices run the second program and open further records."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == "codex-app-server")
    monkeypatch.setattr(policy, "gates_take_decision", lambda: True)  # every gate-work device takes it (ADR-1932)
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, RUNTIME, PROGRAM_RECORDS)
    task, session = desk.started(program=CLAUDE_LOGIN)  # a review of its own program is one of a first-program task
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _other_device(keys, MODEL_ACCESS_ORDER, PROGRAM_RECORDS)
    return str(session)


def test_the_requests_that_keep_and_read_the_needs_of_201_program_records_answer_within_the_maximum(
    keys: Keys, free: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk, meter, session = _desk(keys), keys.bill.meter, _parent(keys, monkeypatch)
    # the one device the hub elects renews the organization's records and reports their needs
    [elected] = [device for device in (meter.low, meter.high) if desk.org in meter.poll_owners(device)]
    measured = Measured(monkeypatch)
    measure = measured.requests

    def register(_number: int) -> None:
        ops = meter.ops
        body = {**ops.request(session, "subagent.request"), "child_model": "gpt-6.3-astra", "child_profile": "review"}
        response = ops.register(body)
        assert response.status_code == 200, response.text

    def read(path: str) -> Callable[[int], object]:
        def call(_number: int) -> None:
            response = keys.bill.scene.reader.browser.get(path)
            assert response.status_code == 200, response.text

        return call

    measure("the reviewer's request", "POST", "/v1/device/operations", register)
    # every record but the free one needs a login, so each reviewer runs on that one
    assert keys.rows(
        "SELECT DISTINCT a.key FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
        " WHERE s.parent_session_id = %s",
        session,
    ) == [(free,)]
    assert _put(keys, CODEX_LOGIN).status_code == 200
    started: list[str] = []
    measure("a task on the second program", "POST", "/v1/tasks", lambda _number: started.append(desk.started()[1]))
    assert keys.rows("SELECT DISTINCT key FROM hub.session_access WHERE session_id = ANY(%s::uuid[])", started) == [
        (free,)
    ]
    measure("the reviewer's device", "GET", "/v1/device/state", lambda _number: meter.state(keys.issuer))
    # the row the job `models.lists` keeps, which the request reads (ADR-5092)
    assert stored_models(keys.hub, keys.bill.scene.reader, desk.org).status_code == 200
    measure("model picker", "GET", "/v1/orgs/{org}/models", read(f"/v1/orgs/{desk.org}/models"))
    measure("a member", "GET", "/v1/me/subscriptions", read("/v1/me/subscriptions"))
    measure("a member", "GET", "/v1/me/subscriptions/summary", read("/v1/me/subscriptions/summary"))

    records = [
        record
        for (record,) in keys.rows(
            "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'"
            " AND id::text <> %s ORDER BY id LIMIT %s",
            desk.org, free, TRIES,
        )
    ]  # fmt: skip
    kept = "SELECT count(*) FROM hub.subscription_need WHERE credential_id = ANY(%s::uuid[])"

    def report(ago: int, need: dict[str, Any] | None) -> Callable[[int], object]:
        def call(number: int) -> None:
            body: dict[str, Any] = {
                "owner_id": desk.org,
                "unavailable": True,
                "fetched_at": meter.time(-ago),
                "subscription_id": records[number],
                **({} if need is None else {"need": need}),
            }
            assert meter.status("quota", body, elected) == ("ok", None)

        return call

    wanted = {"cause": "renewal_failed", "blocker": "manual"}
    measure("a record needs nothing any more", "POST", "/v1/device/outbox", report(30, None))
    assert keys.rows(kept, records) == [(0,)]
    measure("a record needs a login", "POST", "/v1/device/outbox", report(20, wanted))
    measure("the same need again", "POST", "/v1/device/outbox", report(10, wanted))
    assert keys.rows(kept, records) == [(TRIES,)]

    measured.hold()
