"""U-HUB-loki (ADR-1191 section 4, accept and return; contracts/changes/LOKI-PENDING.md): a device that announced
`loki.pending` gets `pending` as soon as its attempt is admitted; the query runs after the request, and the device asks
again with the same body for the answer, which lies only in the memory of the process and is handed out once, and only
while the query would still be allowed."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from agent_hub.app import create_app
from agent_hub.config import HubConfig
from agent_hub.device.features import LOKI_PENDING
from agent_hub.loki import client, pending, routes, service
from tests.platform.hub.conftest import FixedClock
from tests.platform.hub.core.test_read_log_wait import audit_lock_held, waiting_rows
from tests.platform.hub.loki.support import QUERY, TARGET, Logs, LogStore
from tests.platform.hub.loki.test_query import failed, ready
from tests.platform.hub.orgs.support import new_id

PENDING = {"outcome": "pending"}


def accepting(logs: Logs) -> tuple[str, str]:
    """A session with an accepted `loki.query` on a device that announced `loki.pending`."""
    _task, session, operation = ready(logs)
    logs.announce(LOKI_PENDING)
    return operation, session


def ended() -> None:
    """Wait until every accepted query of the process ended."""
    until = time.monotonic() + 20
    while not all(query.done() for query in list(pending._ACCEPTED.values())):
        assert time.monotonic() < until
        time.sleep(0.01)


def test_the_query_runs_after_the_request_and_its_answer_is_handed_out_once(logs: Logs, store: LogStore) -> None:
    operation, session = accepting(logs)
    store.seconds = 0.5
    assert logs.answer(operation, session) == PENDING
    # admitted and recorded, not ended: the request did not wait for the store
    assert logs.queries() == [(operation, 1, QUERY, 50, "backward", None, None, False)]
    assert logs.answer(operation, session) == PENDING
    answer = logs.fetched(operation, session)
    assert answer["outcome"] == "ok"
    assert [entry["line"] for entry in answer["result"]["entries"]] == ["third", "second", "first"]
    assert logs.queries() == [(operation, 1, QUERY, 50, "backward", "ok", 3, True)]
    assert [(row[0], row[4]["outcome"]) for row in logs.audits()] == [("ok", "started"), ("ok", "ok")]
    assert len(store.requests) == 1
    # taken: nothing of it is held any more, and the attempt ran
    assert pending._ACCEPTED == {}
    assert logs.answer(operation, session) == failed("upstream_error", service.REPEATED, True)
    assert len(store.requests) == 1


def test_a_refusal_needs_no_second_request(logs: Logs, store: LogStore) -> None:
    operation, session = accepting(logs)
    logs.desk.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", session)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_PERMITTED)
    assert store.requests == []
    assert pending._ACCEPTED == {}


def test_a_failure_of_the_store_is_the_answer(logs: Logs, store: LogStore) -> None:
    operation, session = accepting(logs)
    store.raises = httpx.ReadTimeout("slow")
    assert logs.answer(operation, session) == PENDING
    assert logs.fetched(operation, session) == failed("timeout", routes.SLOW, True)
    assert logs.queries()[0][5:] == ("timeout", 0, True)


def test_a_session_that_left_the_permitted_access_before_the_answer_was_taken_withholds_it(
    logs: Logs, store: LogStore
) -> None:
    """ADR-775 section 3: the check runs in the request that hands the answer out."""
    operation, session = accepting(logs)
    assert logs.answer(operation, session) == PENDING
    ended()
    logs.desk.execute("UPDATE hub.session SET state = 'resuming' WHERE id = %s", session)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_PERMITTED)
    assert logs.queries()[0][5:] == ("ok", 3, True)  # the store answered the hub
    assert len(store.requests) == 1


def test_another_device_never_gets_the_answer(logs: Logs) -> None:
    operation, session = accepting(logs)
    assert logs.answer(operation, session) == PENDING
    assert logs.ask(operation, session, device=logs.scene.other_device).status_code == 404
    assert logs.fetched(operation, session)["outcome"] == "ok"


def test_an_answer_nobody_takes_is_dropped(logs: Logs, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pending, "KEEP_SECONDS", 0.0)
    operation, session = accepting(logs)
    assert logs.answer(operation, session) == PENDING
    until = time.monotonic() + 20
    while pending._ACCEPTED:
        assert time.monotonic() < until
        time.sleep(0.01)
    # as after a restart of the hub: the operation goes on with its next attempt
    assert logs.answer(operation, session) == failed("upstream_error", service.REPEATED, True)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("unreleased", service.NOT_RELEASED),
        ("finished", service.NOT_OPEN),
        ("session_ended", service.ENDED_TEXT),
        ("task_closed", service.ENDED_TEXT),
        ("platform", service.NOT_PERMITTED),
    ],
)
def test_an_answer_the_hub_would_no_longer_admit_is_withheld(
    logs: Logs, store: LogStore, change: str, message: str
) -> None:
    """The release, the operation, its session, its task or the access ended between the admission and the ask that
    would take the answer: nothing of it leaves the hub, now or later."""
    task, session, operation = ready(logs)
    logs.announce(LOKI_PENDING)
    assert logs.answer(operation, session) == PENDING
    ended()
    changes = {
        "unreleased": ("UPDATE hub.logs_release SET enabled = false WHERE wg_id = %s", logs.scene.wg),
        "session_ended": ("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", session),
        "task_closed": ("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task),
        "platform": ("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", session),
    }
    if change == "finished":
        logs.ops.finish(operation)
    else:
        logs.desk.execute(*changes[change])
    assert logs.answer(operation, session) == failed("rights_denied", message)
    assert pending._ACCEPTED == {}
    assert logs.queries()[0][5:] == ("ok", 3, True)  # the store answered the hub
    assert len(store.requests) == 1


@pytest.mark.parametrize("own", [True, False])
def test_a_session_without_a_known_access_that_stops_during_the_check_withholds_the_answer(
    logs: Logs, own: bool
) -> None:
    """The check judges one snapshot: the session of the query, or another one of its task, has no known access and
    stops right after the first statement of the check."""
    _task, session, operation = ready(logs)
    unknown = session if own else new_id()
    if own:
        logs.desk.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", session)
    else:
        logs.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
            " model_access, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working',"
            " NULL, created_at FROM hub.session WHERE id = %s",
            unknown,
            session,
        )
    asked = service.Request(UUID(operation), UUID(session), 1, {})
    with logs.ops.hub.pool.connection() as connection:
        real = connection.execute

        def execute(*args: Any, **kwargs: Any) -> Any:
            answer = real(*args, **kwargs)
            logs.desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", unknown)
            return answer

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(connection, "execute", execute)
            refused = service.withheld(connection, UUID(logs.ops.device.id), asked)
    assert refused is not None
    assert (refused.code, refused.message) == ("rights_denied", service.NOT_PERMITTED)


def test_an_older_runners_answer_is_withheld_when_the_release_ended_while_the_query_ran(
    logs: Logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session, operation = ready(logs)
    real = client.fetch

    async def meanwhile(*args: Any) -> Any:
        logs.desk.execute("UPDATE hub.logs_release SET enabled = false WHERE wg_id = %s", logs.scene.wg)
        return await real(*args)

    monkeypatch.setattr(client, "fetch", meanwhile)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_RELEASED)


def test_the_asks_for_an_answer_are_audited(logs: Logs, store: LogStore) -> None:
    """ADR-063 section 1: an ask changes nothing, so the first one of a window is a row `request.write` and the others
    are counted; the one that takes the answer is among them."""
    operation, session = accepting(logs)
    store.seconds = 0.5
    assert logs.answer(operation, session) == PENDING
    written = (
        "SELECT actor_kind, actor_id::text, result FROM hub.audit WHERE action = 'request.write'"
        " AND detail->>'route' = %s ORDER BY seq"
    )
    logs.ops.hub.flush_read_log()
    assert logs.desk.rows(written, TARGET) == []  # the admission wrote a row of its own
    assert logs.answer(operation, session) == PENDING
    ended()
    assert logs.answer(operation, session)["outcome"] == "ok"
    logs.ops.hub.flush_read_log()
    assert [tuple(row) for row in logs.desk.rows(written, TARGET)] == [("device", logs.ops.device.id, "ok")]
    repeats = logs.desk.rows(
        "SELECT r.detail->'repeats' FROM hub.audit r JOIN hub.audit w ON w.seq = (r.detail->>'first_seq')::bigint"
        " WHERE r.action = 'audit.repeat' AND w.detail->>'route' = %s",
        TARGET,
    )
    assert [tuple(row) for row in repeats] == [(1,)]


def test_an_ask_never_waits_for_a_writer_of_the_audit_chain(
    logs: Logs, hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """The first ask of a window takes the answer while another transaction holds the audit lock: its row waits,
    committed, and reaches the chain once the lock is free."""
    operation, session = accepting(logs)
    assert logs.answer(operation, session) == PENDING
    ended()
    logs.ops.hub.flush_read_log()
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub_pool):
        asked = worker.submit(logs.answer, operation, session)
        assert asked.result(timeout=10)["outcome"] == "ok"  # a regression waits for the lock here
        assert [row[1:] for row in waiting_rows(hub_pool)] == [("request.write", None)]
    logs.ops.hub.flush_read_log()
    written = "SELECT result FROM hub.audit WHERE action = 'request.write' AND detail->>'route' = %s"
    assert [tuple(row) for row in logs.desk.rows(written, TARGET)] == [("ok",)]


def test_the_process_keeps_a_bounded_number_of_answers(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Answers of several owners nobody takes: the next admission is refused, and no kept answer is dropped for it."""
    monkeypatch.setattr(pending, "MAX_KEPT", 2)
    first, session = accepting(logs)
    other_task, other_session = logs.session()
    logs.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", logs.scene.admin.id, other_task)
    second = logs.accepted(other_session)
    third = logs.accepted(session)
    for operation, asking in ((first, session), (second, other_session)):
        assert logs.answer(operation, asking) == PENDING
        ended()
    assert logs.answer(third, session) == failed("limit_exceeded", service.BUSY, True)
    assert len(store.requests) == 2
    assert [row[0] for row in logs.queries()] == [first, second]
    assert (logs.audits()[-1][0], logs.audits()[-1][4]["outcome"]) == ("denied", "limit_exceeded")
    # the kept ones are still there; a taken one frees its place for the next attempt
    assert logs.answer(second, other_session)["outcome"] == "ok"
    assert logs.answer(third, session, attempt=2) == PENDING
    assert logs.answer(first, session)["outcome"] == "ok"
    assert logs.fetched(third, session, attempt=2)["outcome"] == "ok"
    assert not pending._RESERVED


def test_admissions_that_are_decided_at_once_share_the_places(monkeypatch: pytest.MonkeyPatch) -> None:
    """An admission holds its place while it is decided, so a second one at the same moment counts it."""
    monkeypatch.setattr(pending, "MAX_KEPT", 1)
    with pending.place() as first:
        with pending.place() as second:
            assert (first, second) == (True, False)
        # the refused one held nothing, so it freed nothing
        with pending.place() as third:
            assert third is False
    with pending.place() as later:
        assert later is True


def test_an_older_runner_needs_no_place(logs: Logs, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pending, "MAX_KEPT", 0)
    _task, session, operation = ready(logs)
    assert logs.answer(operation, session)["outcome"] == "ok"


def _portal(logs: Logs) -> Any:
    """The way onto the event loop of the test's hub."""
    portal = logs.ops.hub.base.portal
    assert portal is not None
    return portal


def test_a_hub_that_stops_ends_its_running_queries_with_their_record(logs: Logs, store: LogStore) -> None:
    operation, session = accepting(logs)
    store.seconds = 15.0
    assert logs.answer(operation, session) == PENDING
    started = time.monotonic()
    _portal(logs).call(pending.stop)
    assert time.monotonic() - started < 10  # it does not wait for the store
    assert pending._ACCEPTED == {}
    assert logs.queries()[0][5:] == ("upstream_error", 0, True)
    assert [(row[0], row[4]["outcome"]) for row in logs.audits()] == [("ok", "started"), ("failed", "upstream_error")]


def test_a_hub_that_stops_waits_for_an_outcome_that_is_being_recorded(
    logs: Logs, monkeypatch: pytest.MonkeyPatch
) -> None:
    operation, session = accepting(logs)
    writing, go = threading.Event(), threading.Event()
    real = routes._finish

    def held(*args: Any) -> None:
        writing.set()
        assert go.wait(20)
        real(*args)

    monkeypatch.setattr(routes, "_finish", held)
    assert logs.answer(operation, session) == PENDING
    assert writing.wait(20)
    stopping = _portal(logs).start_task_soon(pending.stop)
    time.sleep(0.1)
    assert not stopping.done()
    go.set()
    stopping.result(20)
    assert logs.queries()[0][5:] == ("ok", 3, True)


def test_the_orderly_stop_of_the_hub_ends_the_queries_before_its_pool_closes(
    hub_config: HubConfig,
    clock: FixedClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hub opens its own pool here, as the served one does: only that pool is closed by its stop."""
    app = create_app(hub_config, clock=clock, run_jobs=False)
    seen: list[bool] = []

    async def stopped() -> None:
        seen.append(app.state.hub.pool.closed)

    monkeypatch.setattr(pending, "stop", stopped)
    with TestClient(app, base_url=hub_config.public.origin):
        assert seen == []
    assert seen == [False]
    assert app.state.hub.pool.closed
