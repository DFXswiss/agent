"""U-HUB-loki (ADR-1191 section 4, accept and return; contracts/changes/LOKI-PENDING.md): a device that announced
`loki.pending` gets `pending` as soon as its attempt is admitted; the query runs after the request, and the device asks
again with the same body for the answer, which lies only in the memory of the process and is handed out once."""

from __future__ import annotations

import time

import httpx
import pytest

from agent_hub.device.features import LOKI_PENDING
from agent_hub.loki import pending, routes, service
from tests.platform.hub.loki.support import QUERY, Logs, LogStore
from tests.platform.hub.loki.test_query import failed, ready

PENDING = {"outcome": "pending"}


def accepting(logs: Logs) -> tuple[str, str]:
    """A session with an accepted `loki.query` on a device that announced `loki.pending`."""
    _task, session, operation = ready(logs)
    logs.announce(LOKI_PENDING)
    return operation, session


def ended() -> None:
    """Wait until every accepted query of the process ended."""
    until = time.monotonic() + 20
    while not all(item.query.done() for item in list(pending._ACCEPTED.values())):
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
