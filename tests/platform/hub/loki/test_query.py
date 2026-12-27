"""U-HUB-loki (ADR-775 sections 3 to 5): `POST /v1/device/loki/query` - the hub runs one attempt of a session's
`loki.query` with its own login at the log store, relays the result from memory and keeps only the query's record and
the audit, never a line."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from agent_hub.loki import answer as shaping
from agent_hub.loki import client, routes, service
from tests.platform.hub.loki.support import PASSWORD, PATH, QUERY, URL, USER, Logs, LogStore, streams_body
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import new_id


def failed(code: str, message: str, retryable: bool = False) -> dict[str, Any]:
    return {"outcome": "failed", "code": code, "message": message, "retryable": retryable}


def ready(logs: Logs) -> tuple[str, str, str]:
    """A released workgroup, a task with a session on a permitted access and an accepted query: its IDs."""
    logs.released()
    task, session = logs.session()
    return task, session, logs.accepted(session)


def test_the_hub_runs_the_query_and_keeps_no_line(logs: Logs, store: LogStore) -> None:
    task, session, operation = ready(logs)
    answer = logs.answer(operation, session)
    assert answer == {
        "outcome": "ok",
        "result": {
            "result_type": "streams",
            "entries": [
                {"ts": "1764670000000000003", "labels": {"app": "api", "level": "info"}, "line": "third"},
                {"ts": "1764670000000000002", "labels": {"app": "api", "level": "error"}, "line": "second"},
                {"ts": "1764670000000000001", "labels": {"app": "api", "level": "info"}, "line": "first"},
            ],
            "series": [],
            "rows_total": 3,
            "truncated": False,
        },
    }
    # one GET of the one path, with the hub's login, the range in nanoseconds and the query's fields
    [(method, path, query, headers)] = store.requests
    assert (method, path) == ("GET", PATH)
    assert headers["authorization"] == "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    assert query["query"] == QUERY
    assert (query["limit"], query["direction"]) == ("50", "backward")
    assert int(query["end"]) - int(query["start"]) == 30 * 60 * 10**9
    assert "step" not in query
    assert logs.queries() == [(operation, 1, QUERY, 50, "backward", "ok", 3, True)]
    started, ended = logs.audits()
    assert started[:4] == ended[:4] == ("ok", "main_agent", session, operation)
    assert started[4] == {
        "operation_id": operation,
        "owner_id": logs.scene.writer.id,
        "attempt": 1,
        "outcome": "started",
        "range_start": started[4]["range_start"],
        "range_end": started[4]["range_end"],
        "range_seconds": 1800,
        "limit": 50,
        "direction": "backward",
        "logql_sha256": hashlib.sha256(QUERY.encode()).hexdigest(),
    }
    assert ended[4] == {
        "operation_id": operation,
        "owner_id": logs.scene.writer.id,
        "attempt": 1,
        "outcome": "ok",
        "entries": 3,
    }
    # pass-through only: no line of the result is stored anywhere in the hub's tables
    stored = json.dumps(
        logs.desk.rows(
            "SELECT (SELECT json_agg(a) FROM hub.audit a), (SELECT json_agg(q) FROM hub.log_query q),"
            " (SELECT json_agg(o) FROM hub.operation o)"
        ),
        default=str,
    )
    for line in ("first", "second", "third"):
        assert f'"{line}"' not in stored
    assert task


def test_a_range_a_step_and_forward(logs: Logs, store: LogStore) -> None:
    _task, session, operation = ready(logs)
    end = logs.ops.hub.clock() - timedelta(minutes=5)
    start = end - timedelta(hours=2)
    params = {
        "query": 'sum(rate({app="api"}[5m]))',
        "start": start.strftime("%Y-%m-%dT%H:%M:%S.") + "000Z",
        "end": end.strftime("%Y-%m-%dT%H:%M:%S.") + "000Z",
        "direction": "forward",
        "step": 60,
    }
    store.body = {"status": "success", "data": {"resultType": "matrix", "result": [{"metric": {}, "values": []}]}}
    answer = logs.answer(operation, session, params)
    assert answer["result"]["series"] == [{"labels": {}, "values": []}]
    [(_method, _path, query, _headers)] = store.requests
    assert (query["step"], query["direction"], query["limit"]) == ("60", "forward", "100")
    assert logs.queries()[0][3:5] == (100, "forward")


def test_unknown_and_foreign_operations_are_not_found(logs: Logs) -> None:
    _task, session, operation = ready(logs)
    _other_task, other_session = logs.session()
    comment, _answer = logs.ops.decide(session, "github.comment")
    cases = [
        (new_id(), session, None),  # no such operation
        (operation, other_session, None),  # the operation of another session
        (comment, session, None),  # not a loki.query
        (operation, session, logs.scene.other_device),  # another device
    ]
    for op, sess, device in cases:
        response = logs.ask(op, sess, device=device)
        assert response.status_code == 404, (op, sess, response.text)
    assert logs.store.requests == []
    assert logs.queries() == []
    assert logs.audits() == []


@pytest.mark.parametrize(
    ("change", "message", "retryable"),
    [
        ("unreleased", service.NOT_RELEASED, False),
        ("platform", service.NOT_PERMITTED, False),
        # an access the hub does not know yet: refused as well, but the runner's next attempt asks again
        ("unknown_access", service.NOT_KNOWN, True),
        ("resuming", service.NOT_KNOWN, True),
        ("subagent_outside", service.NOT_PERMITTED, False),
        ("third_program", service.NOT_PERMITTED, False),
        ("dfx_pin", service.NOT_PERMITTED, False),
        ("finished", service.NOT_OPEN, False),
        ("session_ended", service.ENDED_TEXT, False),
        ("task_closed", service.ENDED_TEXT, False),
    ],
)
def test_the_hub_refuses_what_it_may_not_run(logs: Logs, change: str, message: str, retryable: bool) -> None:
    task, session, operation = ready(logs)
    desk = logs.desk
    if change == "unreleased":
        assert logs.release(False).status_code == 200
    elif change == "platform":
        desk.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", session)
    elif change == "unknown_access":
        desk.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", session)
    elif change == "resuming":
        desk.execute("UPDATE hub.session SET state = 'resuming' WHERE id = %s", session)
    elif change == "subagent_outside":
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
            " state, model_access, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1,"
            " 'working', 'platform', created_at FROM hub.session WHERE id = %s",
            new_id(),
            session,
        )
    elif change in ("third_program", "dfx_pin"):
        # a family outside the permitted provider families (ADR-775 section 3 as amended on 2026-12-23): the relayed
        # third program, or DFX access over OpenRouter - its `api_key`/`subscription` names decide nothing
        program, family, kind = (
            ("antigravity-cli", "google", "subscription") if change == "third_program" else
            ("claude-code", "openrouter", "platform")
        )  # fmt: skip
        desk.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " VALUES (%s, %s, %s, %s, now())",
            task,
            program,
            family,
            kind,
        )
    elif change == "finished":
        logs.ops.finish(operation)
    elif change == "session_ended":
        desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", session)
    else:
        desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert logs.answer(operation, session) == failed("rights_denied", message, retryable)
    assert logs.store.requests == []
    assert logs.queries() == []
    [(result, _kind, actor, target, detail)] = logs.audits()
    assert (result, actor, target) == ("denied", session, operation)
    assert detail == {
        "operation_id": operation,
        "owner_id": logs.scene.writer.id,
        "attempt": 1,
        "outcome": "rights_denied",
    }


def test_a_query_before_the_start_report_is_retried_and_its_next_attempt_runs(logs: Logs, store: LogStore) -> None:
    """The session's reports reach the hub through the device's outbox, the query by its own request: a query sent
    right after the start arrives before the report that names the session's access. It is refused retryable and
    audited, reads nothing and leaves its next attempt free; once the report is applied, that attempt runs."""
    logs.released()
    _task, session = logs.session(model_access=None)
    operation = logs.accepted(session)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_KNOWN, True)
    assert store.requests == []
    assert logs.queries() == []
    # the start report arrives and is applied: it names the session's access
    logs.desk.execute("UPDATE hub.session SET model_access = 'subscription' WHERE id = %s", session)
    assert logs.answer(operation, session, attempt=2)["outcome"] == "ok"
    assert len(store.requests) == 1
    assert [row[:2] for row in logs.queries()] == [(operation, 2)]
    denied, started, ended = logs.audits()
    assert (denied[0], denied[4]["attempt"], denied[4]["outcome"]) == ("denied", 1, "rights_denied")
    assert (started[0], started[4]["attempt"], started[4]["outcome"]) == ("ok", 2, "started")
    assert (ended[0], ended[4]["outcome"]) == ("ok", "ok")


@pytest.mark.parametrize("outside", ["platform", "third_program", "claim"])
def test_a_session_really_outside_stays_final_next_to_one_whose_access_is_unknown(
    logs: Logs, store: LogStore, outside: str
) -> None:
    """An access not known yet makes the refusal retryable only when nothing else is against the query."""
    task, session, operation = ready(logs)
    child = new_id()
    logs.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " model_access, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working',"
        " NULL, created_at FROM hub.session WHERE id = %s",
        child,
        session,
    )
    if outside == "platform":
        logs.desk.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", session)
    elif outside == "third_program":
        logs.desk.execute(
            "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
            " VALUES (%s, 'antigravity-cli', 'google', 'subscription', now())",
            task,
        )
    else:
        logs.desk.execute(
            "UPDATE hub.session SET outside_claimed_at = now(), outside_claim_position = 1 WHERE id = %s", session
        )
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_PERMITTED)
    assert store.requests == []
    assert logs.queries() == []
    assert [row[0] for row in logs.audits()] == ["denied"]


def test_an_unknown_access_leaves_the_final_answer_of_invalid_parameters(logs: Logs) -> None:
    """No report can make the parameters valid: their refusal comes before the retryable one and stays final."""
    _task, session, operation = ready(logs)
    logs.desk.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", session)
    params = {"query": QUERY, "since_minutes": 1441}
    answer = logs.answer(operation, session, params, extensions=NOT_CONTRACT)
    assert answer == failed("params_invalid", service.INVALID)
    assert logs.store.requests == []


def test_an_unknown_access_leaves_the_answer_of_an_attempt_that_ran(logs: Logs, store: LogStore) -> None:
    """An attempt that ran already is answered as such, not as an access not reported yet."""
    _task, session, operation = ready(logs)
    assert logs.answer(operation, session)["outcome"] == "ok"
    logs.desk.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", session)
    assert logs.answer(operation, session) == failed("upstream_error", service.REPEATED, True)
    assert len(store.requests) == 1


def test_an_unknown_access_leaves_the_final_answer_without_a_login(ops: Ops, store: LogStore) -> None:
    """No report gives the hub a login at the log store: that refusal comes first and stays final."""
    logs = Logs(ops, store)
    _task, session, operation = ready(logs)
    logs.desk.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", session)
    assert logs.answer(operation, session) == failed("upstream_error", service.UNCONFIGURED)
    assert store.requests == []


def test_a_task_pinned_to_the_first_program_still_reads(logs: Logs, store: LogStore) -> None:
    task, session, operation = ready(logs)
    logs.desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, 'claude-code', 'claude', 'subscription', now())",
        task,
    )
    assert logs.answer(operation, session)["outcome"] == "ok"
    assert len(store.requests) == 1


def test_an_ended_subagent_outside_the_permitted_families_does_not_count(logs: Logs, store: LogStore) -> None:
    _task, session, operation = ready(logs)
    logs.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " model_access, created_at, ended_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1,"
        " 'stopped', 'platform', created_at, created_at FROM hub.session WHERE id = %s",
        new_id(),
        session,
    )
    assert logs.answer(operation, session)["outcome"] == "ok"
    assert len(store.requests) == 1


@pytest.mark.parametrize("change", ["resuming", "platform", "unknown"])
def test_a_session_that_leaves_the_permitted_access_while_the_query_runs_withholds_the_result(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """ADR-775 section 3: a child on another device learns `logs_read` only with its next desired state; one that began
    to resume, moved outside the permitted access or runs on an access not reported yet while the query ran gets
    nothing of the result."""
    _task, session, operation = ready(logs)
    child = new_id()
    logs.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " model_access, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'suspended',"
        " model_access, created_at FROM hub.session WHERE id = %s",
        child,
        session,
    )
    real = client.fetch

    async def meanwhile(*args: Any) -> Any:
        if change == "resuming":
            logs.desk.execute("UPDATE hub.session SET state = 'resuming' WHERE id = %s", child)
        elif change == "unknown":
            logs.desk.execute("UPDATE hub.session SET state = 'working', model_access = NULL WHERE id = %s", child)
        else:
            logs.desk.execute(
                "UPDATE hub.session SET state = 'working', model_access = 'platform' WHERE id = %s", child
            )
        return await real(*args)

    monkeypatch.setattr(client, "fetch", meanwhile)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_PERMITTED)
    assert len(store.requests) == 1
    # recorded as the store answered it: the task keeps `logs_read`, so the child is held from its next desired state
    assert logs.queries() == [(operation, 1, QUERY, 50, "backward", "ok", 3, True)]


def test_without_a_login_the_hub_reads_nothing(ops: Ops, store: LogStore) -> None:
    logs = Logs(ops, store)
    _task, session, operation = ready(logs)
    assert logs.answer(operation, session) == failed("upstream_error", service.UNCONFIGURED)
    assert store.requests == []
    assert logs.queries() == []
    assert logs.audits()[0][4]["outcome"] == "upstream_error"


@pytest.mark.parametrize(
    "params",
    [
        {"query": QUERY, "since_minutes": 1441},
        {"query": QUERY, "since_minutes": 5, "start": "2026-12-07T10:00:00.000Z", "end": "2026-12-07T11:00:00.000Z"},
        {"query": "", "limit": 10},
    ],
)
def test_parameters_the_hub_refuses(logs: Logs, params: dict[str, Any]) -> None:
    _task, session, operation = ready(logs)
    # a device outside the contract: the hub checks the parameters itself
    answer = logs.answer(operation, session, params, extensions=NOT_CONTRACT)
    assert answer == failed("params_invalid", service.INVALID)
    assert logs.store.requests == []
    assert logs.queries() == []


def test_each_attempt_runs_once(logs: Logs, store: LogStore) -> None:
    _task, session, operation = ready(logs)
    assert logs.answer(operation, session)["outcome"] == "ok"
    # a repeated body (the device's client repeats one after a broken reused connection) leaves the next attempt
    assert logs.answer(operation, session) == failed("upstream_error", service.REPEATED, True)
    assert logs.answer(operation, session, attempt=2)["outcome"] == "ok"
    assert [row[:2] for row in logs.queries()] == [(operation, 1), (operation, 2)]
    assert len(store.requests) == 2


@pytest.mark.parametrize(
    ("setup", "answer"),
    [
        ("open_all", failed("limit_exceeded", service.BUSY, True)),
        ("open_owner", failed("limit_exceeded", service.RUNNING)),
        ("owner_minute", failed("limit_exceeded", service.TOO_MANY)),
        ("task_minute", failed("limit_exceeded", service.TOO_MANY)),
    ],
)
def test_the_bounds(logs: Logs, setup: str, answer: dict[str, Any]) -> None:
    task, session, operation = ready(logs)
    owner, stranger = logs.scene.writer.id, new_id()
    if setup == "open_all":
        logs.earlier(owner=stranger, task=new_id(), count=service.MAX_OPEN)
    elif setup == "open_owner":
        logs.earlier(owner=owner, task=new_id(), count=service.MAX_OPEN_OWNER)
    elif setup == "owner_minute":
        logs.earlier(owner=owner, task=new_id(), count=service.MAX_PER_MINUTE_OWNER, finished=True)
    else:
        logs.earlier(owner=stranger, task=task, count=service.MAX_PER_MINUTE_TASK, finished=True)
    assert logs.answer(operation, session) == answer
    assert logs.store.requests == []
    assert logs.audits()[0][4]["outcome"] == "limit_exceeded"


@pytest.mark.parametrize(
    ("setup", "message", "retryable"),
    [
        ("open_all", service.BUSY, True),
        ("open_owner", service.RUNNING, False),
        ("owner_minute", service.TOO_MANY, False),
        ("task_minute", service.TOO_MANY, False),
    ],
)
def test_an_unknown_access_leaves_the_final_answer_of_a_bound(
    logs: Logs, setup: str, message: str, retryable: bool
) -> None:
    """No report lifts a bound: its own answer comes before the retryable refusal for an unknown access."""
    task, session, operation = ready(logs)
    logs.desk.execute("UPDATE hub.session SET model_access = NULL WHERE id = %s", session)
    owner, stranger = logs.scene.writer.id, new_id()
    if setup == "open_all":
        logs.earlier(owner=stranger, task=new_id(), count=service.MAX_OPEN)
    elif setup == "open_owner":
        logs.earlier(owner=owner, task=new_id(), count=service.MAX_OPEN_OWNER)
    elif setup == "owner_minute":
        logs.earlier(owner=owner, task=new_id(), count=service.MAX_PER_MINUTE_OWNER, finished=True)
    else:
        logs.earlier(owner=stranger, task=task, count=service.MAX_PER_MINUTE_TASK, finished=True)
    assert logs.answer(operation, session) == failed("limit_exceeded", message, retryable)
    assert logs.store.requests == []
    assert operation not in [row[0] for row in logs.queries()]
    assert logs.audits()[0][4]["outcome"] == "limit_exceeded"


def test_old_and_stale_queries_do_not_count(logs: Logs, store: LogStore) -> None:
    task, session, operation = ready(logs)
    owner = logs.scene.writer.id
    # unfinished beyond STALE (a hub restart under them) and finished beyond the minute
    logs.earlier(owner=owner, task=task, count=service.MAX_OPEN, age=service.STALE.total_seconds() + 1)
    logs.earlier(owner=owner, task=task, count=service.MAX_PER_MINUTE_OWNER, finished=True, age=61)
    assert logs.answer(operation, session)["outcome"] == "ok"


@pytest.mark.parametrize(
    ("status", "body", "outcome", "answer"),
    [
        (
            400,
            b"parse error at line 1, col 5: syntax error, login " + PASSWORD.encode() + b" \x01",
            "params_invalid",
            failed(
                "params_invalid",
                "The log store refused the query: parse error at line 1, col 5: syntax error, login [hidden].",
            ),
        ),
        (
            400,
            {"message": "bad query."},
            "params_invalid",
            failed("params_invalid", "The log store refused the query: bad query."),
        ),
        (
            400,
            {"error": "no", "message": 5},
            "params_invalid",
            failed("params_invalid", "The log store refused the query: no."),
        ),
        (400, [1], "params_invalid", failed("params_invalid", "The log store refused the query.")),
        (401, b"authentication required", "upstream_error", failed("upstream_error", routes.LOGIN)),
        (403, b"forbidden", "upstream_error", failed("upstream_error", routes.PATH)),
        (404, b"404 page not found", "upstream_error", failed("upstream_error", routes.BROKEN)),
        (302, b"", "upstream_error", failed("upstream_error", routes.BROKEN)),
        (429, b"too many", "upstream_error", failed("upstream_error", routes.BUSY, True)),
        (503, b"down", "upstream_error", failed("upstream_error", routes.BUSY, True)),
        (200, b"not json", "upstream_error", failed("upstream_error", routes.BROKEN)),
        (200, {"data": {"resultType": "streams"}}, "upstream_error", failed("upstream_error", routes.BROKEN)),
        (
            200,
            {"data": {"resultType": "scalar", "result": []}},
            "upstream_error",
            failed("upstream_error", routes.BROKEN),
        ),
    ],
)
def test_refusals_of_the_store_in_plain_words(
    logs: Logs, store: LogStore, *, status: int, body: Any, outcome: str, answer: dict[str, Any]
) -> None:
    _task, session, operation = ready(logs)
    store.status, store.body = status, body
    assert logs.answer(operation, session) == answer
    assert logs.queries() == [(operation, 1, QUERY, 50, "backward", outcome, 0, True)]
    [_started, (result, *_rest, detail)] = logs.audits()
    assert (result, detail["outcome"], detail["entries"]) == ("failed", outcome, 0)


@pytest.mark.parametrize(
    ("raises", "answer", "outcome"),
    [
        (httpx.ReadTimeout("slow"), failed("timeout", routes.SLOW, True), "timeout"),
        (httpx.ConnectError("refused"), failed("upstream_error", routes.BUSY, True), "upstream_error"),
    ],
)
def test_a_store_that_does_not_answer(
    logs: Logs, store: LogStore, raises: BaseException, answer: dict[str, Any], outcome: str
) -> None:
    _task, session, operation = ready(logs)
    store.raises = raises
    assert logs.answer(operation, session) == answer
    assert logs.queries()[0][5] == outcome


def test_a_body_that_does_not_decode(logs: Logs, store: LogStore) -> None:
    _task, session, operation = ready(logs)
    store.body, store.headers = b"no gzip stream", {"content-encoding": "gzip"}
    assert logs.answer(operation, session) == failed("upstream_error", routes.BROKEN)
    assert logs.queries() == [(operation, 1, QUERY, 50, "backward", "upstream_error", 0, True)]
    [_started, (result, *_rest, detail)] = logs.audits()
    assert (result, detail["outcome"], detail["entries"]) == ("failed", "upstream_error", 0)


def test_an_unexpected_failure_still_finishes_the_attempt(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session, operation = ready(logs)

    def broken(*_args: Any) -> None:
        raise RuntimeError("a defect of the hub")

    monkeypatch.setattr(shaping, "shape", broken)
    assert logs.ask(operation, session).status_code == 503
    assert len(store.requests) == 1
    assert logs.queries() == [(operation, 1, QUERY, 50, "backward", "upstream_error", 0, True)]
    [(started, *_one), (ended, *_two, detail)] = logs.audits()
    assert (started, ended, detail["outcome"], detail["entries"]) == ("ok", "failed", "upstream_error", 0)


def test_a_message_without_secrets(logs: Logs) -> None:
    login = logs.ops.hub.app.state.hub.config.loki
    assert routes.plain(None, login) == ""
    assert routes.plain(f"{USER}:{PASSWORD}\n" + "x" * 700, login) == "[hidden]:[hidden] " + "x" * 582
    assert routes.plain("refused " + PASSWORD, login) == "refused [hidden]"
    token = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    said = f"proxy {URL}/loki/api/v1/query_range at logs.example.com refused Basic {token}"
    assert routes.plain(said, login) == "proxy [hidden]/loki/api/v1/query_range at [hidden] refused Basic [hidden]"
    # a short message ending in the first letter of the user stays as the store sent it
    assert routes.plain("syntax error near a", login) == "syntax error near a"


def test_a_message_is_bounded_before_it_is_scrubbed() -> None:
    bound = client.MAX_MESSAGE_BYTES
    assert client._message(b"x" * (bound + 1000)) == "x" * bound
    assert client._message(json.dumps({"message": "y" * (bound + 1)}).encode()) == "y" * bound
    assert client._message(json.dumps({"error": "short"}).encode()) == "short"
    assert client._message(b"[1]") is None
    # a cut multi-byte character becomes one replacement character
    assert client._message(b"x" * (bound - 1) + "ä".encode()) == "x" * (bound - 1) + "�"


def test_a_cut_secret_does_not_reach_the_session(logs: Logs, store: LogStore) -> None:
    _task, session, operation = ready(logs)
    store.status, store.body = 400, b"x" * (client.MAX_MESSAGE_BYTES - 5) + PASSWORD.encode()
    message = logs.answer(operation, session)["message"]
    assert PASSWORD[:5] not in message
    assert message == "The log store refused the query: " + "x" * routes.MAX_MESSAGE + "."


def test_a_store_that_takes_too_long_ends_at_the_deadline(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session, operation = ready(logs)
    monkeypatch.setattr(client, "TIMEOUT_SECONDS", 0.05)

    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json=streams_body())

    monkeypatch.setattr(client, "transport", httpx.MockTransport(slow))
    assert logs.answer(operation, session) == failed("timeout", routes.SLOW, True)
    assert logs.queries()[0][5] == "timeout"


def test_an_answer_larger_than_the_hub_reads_is_refused(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session, operation = ready(logs)
    monkeypatch.setattr(client, "MAX_BODY_BYTES", 64)
    assert logs.answer(operation, session) == failed("upstream_error", routes.TOO_LARGE)
    assert logs.queries()[0][5:7] == ("upstream_error", 0)


def test_a_query_that_ran_is_in_the_audit_chain_also_when_the_hub_stops(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session, operation = ready(logs)

    def stopped(*_args: Any) -> None:
        raise RuntimeError("the hub stopped")

    monkeypatch.setattr(routes, "_finish", stopped)
    assert logs.ask(operation, session).status_code == 503  # the route failed after the store answered
    assert len(store.requests) == 1
    [(result, _kind, _actor, target, detail)] = logs.audits()
    assert (result, target, detail["outcome"], detail["logql_sha256"]) == (
        "ok",
        operation,
        "started",
        hashlib.sha256(QUERY.encode()).hexdigest(),
    )
    assert logs.queries()[0][5:] == (None, None, False)


@pytest.mark.parametrize("access", ["api_key", "subscription"])
def test_a_working_session_of_a_task_pinned_to_the_second_program_reads(
    logs: Logs, store: LogStore, access: str
) -> None:
    """ADR-775 section 3 as amended on 2026-12-23 (the first and the second agent program's provider families are
    treated alike): a task pinned to the second program
    runs its own `api_key` or `subscription` record of
    the family `openai`, a permitted provider family (`combinations.LOG_PROVIDERS`). Its working main session on either
    kind reads production logs exactly as a first-program session: admitted, the store asked, the query recorded."""
    logs.released()
    task, session = logs.session(access)
    operation = logs.accepted(session)
    logs.desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, 'codex-app-server', 'openai', %s, now())",
        task,
        access,
    )
    assert logs.answer(operation, session)["outcome"] == "ok"
    assert len(store.requests) == 1
    assert len(logs.queries()) == 1


def test_a_session_on_dfx_access_of_a_second_program_task_is_still_outside(logs: Logs, store: LogStore) -> None:
    """The family alone admits nothing: a session of a second-program task whose reported access is DFX access
    (`platform`) is outside, fail closed."""
    logs.released()
    task, session = logs.session("platform")
    operation = logs.accepted(session)
    logs.desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, 'codex-app-server', 'openai', 'subscription', now())",
        task,
    )
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_PERMITTED)
    assert store.requests == []


def test_an_admission_checks_outside_sessions_under_the_audit_lock(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 with ADR-775 section 3: a registration decides a review child of another provider under the global
    audit lock, and the admission of a log query holds that lock already when it checks for sessions outside the
    permitted provider families, so the two serialize. A session whose own
    combination names the second program's family is inside: the admission passes. The check before the result leaves
    the hub (`service.withheld`) admits nothing and takes no lock: it judges what is committed by then."""
    from agent_hub.audit.chain import AUDIT_LOCK  # noqa: PLC0415

    held: list[tuple[str, bool]] = []

    def watched(name: str) -> None:
        real = getattr(service, name)

        def checked(connection: Any, *arguments: Any) -> Any:
            answer = real(connection, *arguments)
            row = connection.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
                " AND granted AND classid = 0 AND objid = %s)",
                (AUDIT_LOCK,),
            ).fetchone()
            held.append((name, bool(row and row[0])))  # in the transaction of the check, after it
            return answer

        monkeypatch.setattr(service, name, checked)

    watched("gate")
    watched("withheld")
    _task, session, operation = ready(logs)
    logs.desk.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, 'codex-app-server', 'openai', 'subscription', 'gpt-6.3-astra', now())",
        session,
    )
    assert logs.answer(operation, session)["outcome"] == "ok"
    assert held == [("gate", True), ("withheld", False)]  # the admission, then the check before the result leaves
    assert len(store.requests) == 1
