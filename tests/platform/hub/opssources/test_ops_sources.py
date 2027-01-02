"""U-HUB-opssources (routes, store and job, ADR-4755; 03-api.md section 4.11c): only an operator registers and retires a
source and only a platform admin reads the list; the token is answered once and only its digest is stored; a report is
refused alike for a missing, unknown, retired or foreign token; an old or missing result is never green, also between
two passes of the job; the pages are told of every stored result; one source that fails holds up no other; and no error
names a source."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from agent_hub.opssources import jobs, probe, reports, routes, store
from agent_hub.stream import publish
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.ops.support import person
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import audit_rows

PATH = "/v1/platform/ops-sources"
REPORTS = "/v1/ops/reports"
ORIGIN = "https://hub-a.example"
NO_CONTRACT = {"contract": False}
Network = Callable[[Callable[[httpx.Request], httpx.Response]], None]


def add(user: Actor, name: str = "hub-env-a", kind: str = "hub_env", **over: Any) -> dict[str, Any]:
    body = {"kind": kind, "name": name, **({"origin": ORIGIN} if kind == "hub_env" else {}), **over}
    response = user.browser.post(PATH, json=body)
    assert response.status_code == 200, response.text
    return dict(response.json())


def send(watch: Watch, token: str | None, body: Any, *, checked: bool = True, scheme: str = "Bearer") -> httpx.Response:
    headers = {} if token is None else {"Authorization": f"{scheme} {token}"}
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    extensions = {} if checked else NO_CONTRACT
    response: httpx.Response = watch.hub.anon.post(REPORTS, content=content, headers=headers, extensions=extensions)
    return response


def host(watch: Watch, cpu: float = 0.25, **over: Any) -> dict[str, Any]:
    sizes = {"mem_used_bytes": 10, "mem_total_bytes": 100, "disk_used_bytes": 10, "disk_total_bytes": 100}
    return {"kind": "host", "at": format_time(watch.now()), "cpu_ratio": cpu, **sizes, **over}


def log_access(watch: Watch, ok: Any = True, **over: Any) -> dict[str, Any]:
    return {"kind": "log_access", "at": format_time(watch.now()), "ok": ok, **over}


def live(watch: Watch, exit_code: int = 0, passed: int = 3, failed: int = 0, **over: Any) -> dict[str, Any]:
    at = format_time(watch.now())
    counts = {"exit_code": exit_code, "passed": passed, "failed": failed}
    return {"kind": "live_tests", "environment": "hub-env-a", "started_at": at, "ended_at": at, **counts, **over}


def single(name: str, result: str = "passed", **over: Any) -> dict[str, Any]:
    return {"name": name, "group": "pages", "result": result, "duration_ms": 1200, **over}


def items(user: Actor) -> dict[str, dict[str, Any]]:
    """The results of the only source of the list by their kind."""
    [source] = user.browser.get(PATH).json()["sources"]
    return {item["kind"]: item for item in source["items"]}


def frames(published: publish.MemoryPublisher) -> list[UUID]:
    """Who was told since the last call; the frame itself names nothing."""
    found = [item for item in published.items() if item.frame == store.FRAME]
    published.clear()
    assert all(item.data == {} and item.audience.kind == "user" for item in found)
    return [item.audience.id for item in found]


def job(watch: Watch) -> bool:
    return jobs.run(watch.hub.app.state.hub)


HEALTHY = {"ok": True, "version": "1.0.0", "commit": "a" * 40}
"""The `200` body of `GET /v1/health`."""


def backup_body(status: str = "ok") -> dict[str, Any]:
    """What `GET /v1/health/backup` says: the `200` body of a healthy one, else the detail of the refusal."""
    last = "2026-11-21T03:00:00.000Z"
    return {"status": status, "reasons": [], "last_success_at": last, "last_dump_at": last, "generations_fit": 3.5}


def healthy(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=backup_body() if request.url.path.endswith("/backup") else HEALTHY)


def test_only_an_operator_registers_and_retires_and_only_an_admin_reads(watch: Watch) -> None:
    operator, inviter = admin(watch), admin(watch, "inviter")
    source = add(operator)
    retire = f"{PATH}/{source['id']}/retire"
    for user in (watch.admin, inviter):
        for path, body in ((PATH, {"kind": "live_tests", "name": "live-a"}), (retire, {})):
            refused = user.browser.post(path, json=body)
            assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    assert watch.admin.browser.get(PATH).status_code == 403
    assert inviter.browser.get(PATH).status_code == 200
    assert watch.hub.anon.get(PATH).status_code == 401
    assert watch.hub.anon.post(PATH, json={"kind": "live_tests", "name": "live-a"}).status_code == 401
    assert watch.hub.anon.post(retire, json={}).status_code == 401


def test_the_list_of_an_empty_database_is_empty_and_the_job_reads_nothing(
    watch: Watch, network: Network, published: publish.MemoryPublisher
) -> None:
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing is registered")

    network(never)
    found = admin(watch).browser.get(PATH).json()
    assert found == {"as_of": format_time(watch.now()), "sources": [], "truncated": False}
    assert job(watch) is False
    assert frames(published) == []


def test_what_this_hub_answers_about_its_health_is_good_for_the_probe(watch: Watch, network: Network) -> None:
    """The real body of the route: a field it gets and the probe does not know would show every hub as unreachable."""
    answer = watch.hub.anon.get("/v1/health")
    assert (answer.status_code, answer.json().keys()) == (200, probe.HEALTH_FIELDS)
    operator = admin(watch)
    add(operator)
    network(lambda request: httpx.Response(200, json=answer.json()))
    assert job(watch) is True
    assert (items(operator)["hub"]["state"], items(operator)["hub"]["colour"]) == ("ok", "green")


def test_a_new_source_answers_its_token_once_and_begins_grey(watch: Watch) -> None:
    operator = admin(watch)
    source = add(operator)
    token = source.pop("token")
    assert source == {"id": source["id"], "kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN}
    [(digest, creator)] = watch.desk.rows("SELECT token_sha256, created_by FROM hub.ops_source")
    assert (bytes(digest), creator) == (hashlib.sha256(token.encode()).digest(), UUID(operator.id))
    listed = operator.browser.get(PATH)
    assert token not in listed.text
    assert "token" not in listed.text
    [found] = listed.json()["sources"]
    assert (found["name"], found["origin"], found["retired_at"]) == ("hub-env-a", ORIGIN, None)
    assert [item["kind"] for item in found["items"]] == list(store.EXPECTED["hub_env"])
    assert {(item["state"], item["colour"], item["stale_at"]) for item in found["items"]} == {
        ("not_reported", "grey", None)
    }
    assert audit_rows(watch.desk, "ops_source.create") == [
        ("user", UUID(operator.id), source["id"], {"kind": "hub_env"})
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "hub_env", "name": "hub-env-a"},
        {"kind": "live_tests", "name": "live-a", "origin": ORIGIN},
        {"kind": "hub_env", "name": "hub-env-a", "origin": "http://hub-a.example"},
        {"kind": "hub_env", "name": "hub-env-a", "origin": "https://hub-a.example:70000"},
        {"kind": "hub_env", "name": "hub-env-a", "origin": "https://127.0.0.1/x"},
        {"kind": "hub_env", "name": "Hub A", "origin": ORIGIN},
        {"kind": "other", "name": "a"},
        {"kind": "live_tests", "name": "live-a", "token": "x"},
        {"kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN, "interval_seconds": 300},
        {"kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN, "log_store": "no"},
        {"kind": "live_tests", "name": "live-a", "log_store": False},
        {"kind": "live_tests", "name": "live-a", "interval_seconds": 59},
        {"kind": "live_tests", "name": "live-a", "interval_seconds": 86_401},
        # a null is no value and not the default: neither for the kind that has the field nor for the other one
        {"kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN, "log_store": None},
        {"kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN, "interval_seconds": None},
        {"kind": "live_tests", "name": "live-a", "interval_seconds": None},
        {"kind": "live_tests", "name": "live-a", "log_store": None},
        {"kind": "live_tests", "name": "live-a", "origin": None},
    ],
)
def test_a_source_out_of_form_is_refused_without_naming_it(watch: Watch, body: dict[str, Any]) -> None:
    refused = admin(watch).browser.post(PATH, json=body, extensions=NO_CONTRACT)
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert "hub-a" not in refused.text
    assert watch.desk.rows("SELECT id FROM hub.ops_source") == []


def test_a_name_is_taken_once_and_at_most_the_bound_is_live(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    operator = admin(watch)
    first = add(operator)
    again = operator.browser.post(PATH, json={"kind": "hub_env", "name": "hub-env-a", "origin": ORIGIN})
    assert (again.status_code, again.json()["error"]) == (409, "conflict")
    assert "hub-env-a" not in again.text
    monkeypatch.setattr(store, "MAX_LIVE", 1)
    more = operator.browser.post(PATH, json={"kind": "live_tests", "name": "live-a"})
    assert (more.status_code, more.json()["error"]) == (413, "quota_exceeded")
    assert operator.browser.post(f"{PATH}/{first['id']}/retire", json={}).status_code == 200
    add(operator)  # the name of a retired source is free


def test_retiring_ends_the_token_and_keeps_the_rows(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    operator = admin(watch)
    source = add(operator)
    assert send(watch, source["token"], host(watch)).json() == {"status": "stored"}
    # the whole address, by which `scripts/measure_response_time.py` finds this test for the endpoint
    retired = operator.browser.post(f"/v1/platform/ops-sources/{source['id']}/retire", json={})
    assert retired.json() == {"id": source["id"], "retired": True}
    assert send(watch, source["token"], host(watch)).status_code == 401
    for missing in (source["id"], uuid7()):
        assert operator.browser.post(f"{PATH}/{missing}/retire", json={}).status_code == 404
    assert operator.browser.post(f"{PATH}/nope/retire", json={}, extensions=NO_CONTRACT).status_code == 404
    assert audit_rows(watch.desk, "ops_source.retire") == [
        ("user", UUID(operator.id), source["id"], {"kind": "hub_env"})
    ]
    # its last results turn grey like every other, and the live source stands first
    watch.hub.clock.advance(180)
    assert job(watch) is True
    assert {item["colour"] for item in items(operator).values()} == {"grey"}
    add(operator, "z-env")
    listed = operator.browser.get(PATH).json()
    assert [(item["name"], item["retired_at"] is None) for item in listed["sources"]] == [
        ("z-env", True),
        ("hub-env-a", False),
    ]
    monkeypatch.setattr(store, "MAX_LISTED", 1)
    cut = operator.browser.get(PATH).json()
    assert ([item["name"] for item in cut["sources"]], cut["truncated"]) == (["z-env"], True)


def test_every_token_that_may_not_store_gets_the_same_refusal(watch: Watch) -> None:
    operator = admin(watch)
    env, tests = add(operator), add(operator, "live-a", "live_tests")
    ended = add(operator, "hub-env-b")
    operator.browser.post(f"{PATH}/{ended['id']}/retire", json={})
    refusals = [
        send(watch, None, host(watch)),
        send(watch, "A" * 43, host(watch)),
        send(watch, "A" * 201, host(watch)),
        send(watch, "", host(watch)),
        send(watch, env["token"], host(watch), scheme="Basic"),
        send(watch, ended["token"], host(watch)),
        send(watch, env["token"], live(watch)),
        send(watch, tests["token"], host(watch)),
        send(watch, "A" * 43, b"{}", checked=False),  # an unknown token learns nothing of its body
    ]
    told = {(item.status_code, item.json()["error"], item.headers["www-authenticate"]) for item in refusals}
    assert told == {(401, "unauthorized", "Bearer")}
    for refused in refusals:
        assert not any(name in refused.text for name in ("hub-env", "live-a", "hub-a.example", env["id"]))
        assert "detail" not in refused.json()
    assert watch.desk.rows("SELECT kind FROM hub.ops_report WHERE measured_at IS NOT NULL") == []


def test_a_report_out_of_form_is_refused(watch: Watch) -> None:
    token = add(admin(watch))["token"]
    late = format_time(watch.now() + timedelta(minutes=5, seconds=1))
    wrong: list[Any] = [
        b"",
        b"no json",
        {"kind": "other"},
        host(watch, name="hub-env-a"),
        host(watch, cpu=1.5),
        host(watch, mem_used_bytes=101),
        host(watch, disk_used_bytes=101),
        host(watch, disk_total_bytes=0),
        host(watch, mem_used_bytes="1"),
        host(watch, at="now"),
        host(watch, at=late),
        log_access(watch, ok="yes"),
        live(watch, started_at=late),
        live(watch, tests=None),
        live(watch, tests=[single("a", "skipped")]),
        live(watch, tests=[single("")]),
        live(watch, tests=[single("a" * 121)]),
        live(watch, tests=[single("a", group="g" * 61)]),
        live(watch, tests=[single("a\x00b")]),
        live(watch, tests=[single("a", duration_ms=-1)]),
        live(watch, tests=[single("a", address="x")]),
        live(watch, tests=[single("a", "failed")]),  # more failed ones than the run counted
        live(watch, passed=1, tests=[single("a"), single("b")]),
        live(watch, passed=1000, tests=[single("a")] * (reports.MAX_LISTED + 1)),
    ]
    for body in wrong:
        refused = send(watch, token, body, checked=False)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), body
        assert "hub-env-a" not in refused.text
    big = send(watch, token, b" " * (routes.MAX_BODY + 1), checked=False)
    assert big.status_code == 413
    assert watch.desk.rows("SELECT kind FROM hub.ops_report WHERE measured_at IS NOT NULL") == []


def test_a_single_test_with_a_control_character_is_refused(watch: Watch) -> None:
    """Of a source that may send the report, so that nothing but the character refuses it."""
    operator = admin(watch)
    token = add(operator, "live-a", "live_tests")["token"]
    for control in ("\x1f", "\x7f", "\x80", "\x85", "\x9f"):
        for test in (single(f"a{control}b"), single("a", group=f"g{control}h")):
            refused = send(watch, token, live(watch, tests=[test]), checked=False)
            assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), test
    assert items(operator)["live_tests"]["state"] == "not_reported"


@pytest.mark.parametrize(
    ("cpu", "over", "state", "colour"),
    [
        (0.0, {}, "ok", "green"),
        (0.79, {}, "ok", "green"),
        (0.791, {}, "high", "yellow"),
        (0.1, {"mem_used_bytes": 80}, "high", "yellow"),
        (0.1, {"disk_used_bytes": 90}, "full", "red"),
        (1, {}, "full", "red"),
    ],
)
def test_the_worst_figure_of_a_host_decides(
    watch: Watch, cpu: float, over: dict[str, int], state: str, colour: str
) -> None:
    operator = admin(watch)
    assert send(watch, add(operator)["token"], host(watch, cpu, **over)).status_code == 200
    found = items(operator)["host"]
    assert (found["state"], found["colour"]) == (state, colour)


@pytest.mark.parametrize(
    ("exit_code", "passed", "failed", "state", "colour"),
    [
        (0, 3, 0, "passed", "green"),
        (0, 0, 0, "not_checked", "grey"),
        (3, 0, 0, "not_checked", "grey"),
        (3, 5, 0, "not_checked", "grey"),
        (0, 3, 1, "failed", "red"),
        (1, 3, 1, "failed", "red"),
        (1, 0, 0, "not_checked", "grey"),
        (1, 0, 1, "failed", "red"),
        (1, 3, 0, "failed", "red"),
    ],
)
def test_the_end_of_the_live_tests(
    watch: Watch, exit_code: int, passed: int, failed: int, *, state: str, colour: str
) -> None:
    operator = admin(watch)
    token = add(operator, "live-a", "live_tests")["token"]
    assert send(watch, token, live(watch, exit_code, passed, failed)).status_code == 200
    found = items(operator)["live_tests"]
    assert (found["state"], found["colour"]) == (state, colour)
    assert (found["value"]["passed"], found["value"]["exit_code"]) == (passed, exit_code)


def test_an_environment_without_a_log_store_has_no_result_of_it(watch: Watch, network: Network) -> None:
    """It is neither grey nor green there, and its line on the operations page is as good as what is measured."""
    operator = admin(watch)
    token = add(operator, log_store=False)["token"]
    [source] = operator.browser.get(PATH).json()["sources"]
    assert (source["log_store"], source["interval_seconds"]) == (False, None)
    assert list(items(operator)) == ["hub", "postgres", "tunnel", "backup", "host"]
    refused = send(watch, token, log_access(watch))
    assert (refused.status_code, refused.json()["error"]) == (401, "unauthorized")
    assert list(items(operator)) == ["hub", "postgres", "tunnel", "backup", "host"]
    assert send(watch, token, host(watch)).json() == {"status": "stored"}
    network(healthy)
    assert job(watch) is True
    assert {item["colour"] for item in items(operator).values()} == {"green"}


def test_a_source_registered_before_these_fields_stays_as_it_was(watch: Watch) -> None:
    operator = admin(watch)
    env, tests = add(operator), add(operator, "live-a", "live_tests")
    listed = {source["name"]: source for source in operator.browser.get(PATH).json()["sources"]}
    assert (listed["hub-env-a"]["log_store"], listed["live-a"]["interval_seconds"]) == (True, store.DAY)
    watch.desk.execute("UPDATE hub.ops_source SET log_store = NULL, interval_seconds = NULL")
    assert send(watch, env["token"], log_access(watch)).json() == {"status": "stored"}
    assert send(watch, tests["token"], live(watch)).json() == {"status": "stored"}
    [(stale,)] = watch.desk.rows("SELECT stale_at FROM hub.ops_report WHERE kind = 'live_tests'")
    assert stale == watch.now() + timedelta(hours=26)


@pytest.mark.parametrize(
    ("interval", "counts"),
    [(60, 180), (300, 900), (28_800, 86_400), (43_200, 93_600), (86_400, 93_600)],
)
def test_live_tests_that_stop_are_seen_after_three_intervals(watch: Watch, interval: int, counts: int) -> None:
    """At most 26 hours, the bound of daily tests."""
    operator = admin(watch)
    token = add(operator, "live-a", "live_tests", interval_seconds=interval)["token"]
    assert send(watch, token, live(watch)).status_code == 200
    found = items(operator)["live_tests"]
    assert (found["colour"], found["stale_at"]) == ("green", format_time(watch.now() + timedelta(seconds=counts)))
    watch.hub.clock.advance(counts - 1)
    reader = admin(watch)  # the first sign-in does not last that long
    assert items(reader)["live_tests"]["colour"] == "green"
    watch.hub.clock.advance(1)
    ended = items(reader)["live_tests"]
    assert (ended["state"], ended["colour"]) == ("outdated", "grey")


def test_a_run_names_its_single_tests(watch: Watch) -> None:
    operator = admin(watch)
    source = add(operator, "live-a", "live_tests", interval_seconds=300)
    token = source["token"]
    run = [
        single("signs in"),
        single("opens the page", "failed", duration_ms=30_000),
        single("schließt", group="ä\xa0b"),
    ]
    assert send(watch, token, live(watch, 1, 7, 1, tests=run)).json() == {"status": "stored"}
    found = items(operator)["live_tests"]["value"]
    assert (found["passed"], found["failed"]) == (7, 1)  # the whole run, of which the report may name a part
    assert found["failed_tests"] == [{"name": "opens the page", "group": "pages", "duration_ms": 30_000}]
    assert found["passed_tests"] == [
        {"name": "signs in", "group": "pages", "duration_ms": 1200},
        {"name": "schließt", "group": "ä\xa0b", "duration_ms": 1200},  # the first character after the refused ones
    ]
    # the next run replaces both lists; the history keeps the failed tests, and the passed ones are not in it
    watch.hub.clock.advance(300)
    assert send(watch, token, live(watch, tests=[])).status_code == 200
    found = items(operator)["live_tests"]["value"]
    assert (found["failed_tests"], found["passed_tests"]) == ([], [])
    history = (
        "SELECT old_values::text FROM hub.row_history WHERE table_name = 'ops_report' ORDER BY changed_at DESC LIMIT 1"
    )
    [(kept,)] = watch.desk.rows(history)
    assert "opens the page" in kept
    assert "signs in" not in kept
    # a report without them stays valid and leaves none of an earlier run behind
    watch.hub.clock.advance(300)
    assert send(watch, token, live(watch)).status_code == 200
    assert not {"failed_tests", "passed_tests"} & set(items(operator)["live_tests"]["value"])
    # as many as a report may name fit into it, and a retired source is answered without the passed ones
    watch.hub.clock.advance(300)
    many = [single("n" * 120, group="g" * 60) for _ in range(reports.MAX_LISTED)]
    assert send(watch, token, live(watch, 1, 200, 200, tests=many)).status_code == 200
    assert len(items(operator)["live_tests"]["value"]["passed_tests"]) == reports.MAX_LISTED
    operator.browser.post(f"{PATH}/{source['id']}/retire", json={})
    found = items(operator)["live_tests"]["value"]
    assert (found["failed_tests"], "passed_tests" in found) == ([], False)


def test_an_older_report_never_replaces_a_newer_one(watch: Watch) -> None:
    operator = admin(watch)
    token = add(operator)["token"]
    old = log_access(watch)
    watch.hub.clock.advance(60)
    assert send(watch, token, log_access(watch, ok=False)).json() == {"status": "stored"}
    assert send(watch, token, old).json() == {"status": "superseded"}
    assert items(operator)["log_access"]["state"] == "failed"


def test_an_old_result_turns_grey_and_never_green(
    watch: Watch, network: Network, published: publish.MemoryPublisher
) -> None:
    operator = admin(watch)
    token = add(operator)["token"]
    # already old when it arrives: stored grey at once
    late = format_time(watch.now() - timedelta(minutes=3))
    assert send(watch, token, host(watch, at=late)).json() == {"status": "stored"}
    assert (items(operator)["host"]["state"], items(operator)["host"]["colour"]) == ("outdated", "grey")
    assert send(watch, token, host(watch)).status_code == 200
    # a clock ahead of the hub's does not lengthen the time a result counts
    ahead = format_time(watch.now() + timedelta(minutes=5))
    assert send(watch, token, log_access(watch, at=ahead)).status_code == 200
    found = items(operator)
    assert found["host"]["colour"] == found["log_access"]["colour"] == "green"
    assert found["log_access"]["stale_at"] == format_time(watch.now() + timedelta(minutes=15))
    network(healthy)
    assert job(watch) is True
    assert {item["colour"] for item in items(operator).values()} == {"green"}
    # the environment and its reporters fall silent, and so does the backup's own red word `stale`
    network(
        lambda request: (
            httpx.Response(503, json={"error": "backup_unhealthy", "detail": backup_body("stale")})
            if request.url.path.endswith("/backup")
            else healthy(request)
        )
    )
    watch.hub.clock.advance(60)
    job(watch)
    assert (items(operator)["backup"]["state"], items(operator)["backup"]["colour"]) == ("stale", "red")
    watch.desk.execute("UPDATE hub.ops_source SET retired_at = %s", watch.now())  # no probe renews its rows
    frames(published)
    watch.hub.clock.advance(15 * 60)
    assert job(watch) is True
    assert {(item["state"], item["colour"]) for item in items(operator).values()} == {("outdated", "grey")}
    assert frames(published) == [UUID(operator.id)]
    assert job(watch) is False
    assert frames(published) == []


def test_the_list_never_answers_a_result_past_its_end_as_good(watch: Watch) -> None:
    operator = admin(watch)
    token = add(operator)["token"]
    assert send(watch, token, host(watch)).status_code == 200
    assert send(watch, token, log_access(watch, ok=False)).status_code == 200
    watch.hub.clock.advance(3 * 60 - 1)
    assert (items(operator)["host"]["state"], items(operator)["host"]["colour"]) == ("ok", "green")
    watch.hub.clock.advance(1)  # `stale_at` itself; no pass of the job has run
    ended = items(operator)["host"]
    assert (ended["state"], ended["colour"]) == ("outdated", "grey")
    assert ended["stale_at"] == format_time(watch.now())
    assert watch.desk.rows("SELECT state, colour FROM hub.ops_report WHERE kind = 'host'") == [("ok", "green")]
    assert items(operator)["log_access"]["colour"] == "red"  # it counts for 15 minutes


def test_a_result_that_ended_changed_at_its_end_before_and_after_a_late_pass(watch: Watch) -> None:
    operator = admin(watch)
    source = add(operator)
    assert send(watch, source["token"], host(watch)).status_code == 200
    end = format_time(watch.now() + timedelta(minutes=3))
    assert items(operator)["host"]["stale_at"] == end != items(operator)["host"]["changed_at"]
    watch.desk.execute("UPDATE hub.ops_source SET retired_at = %s", watch.now())  # no probe renews its other rows
    for wait in (3 * 60, 60):  # the moment of the end, then a job that is a minute late
        watch.hub.clock.advance(wait)
        assert (items(operator)["host"]["state"], items(operator)["host"]["changed_at"]) == ("outdated", end)
    assert job(watch) is True
    stored = "SELECT state, changed_at = stale_at FROM hub.ops_report WHERE kind = 'host'"
    assert watch.desk.rows(stored) == [("outdated", True)]
    watch.hub.clock.advance(60)
    assert job(watch) is False
    found = items(operator)["host"]
    assert (found["state"], found["stale_at"], found["changed_at"]) == ("outdated", end, end)
    assert items(operator)["hub"]["changed_at"] != end  # a result that never came has no end


@pytest.mark.parametrize("passed", [False, True])
def test_a_result_that_arrives_after_its_end_changed_at_that_end(watch: Watch, *, passed: bool) -> None:
    """Also in place of one that had ended, with and without a pass of the job in between."""
    operator = admin(watch)
    token = add(operator)["token"]
    assert send(watch, token, host(watch)).status_code == 200
    watch.hub.clock.advance(10 * 60)
    if passed:
        assert job(watch) is True
    end = watch.now() - timedelta(minutes=1)
    late = host(watch, at=format_time(end - timedelta(minutes=3)))
    assert send(watch, token, late).json() == {"status": "stored"}
    found = items(operator)["host"]
    assert (found["state"], found["changed_at"]) == ("outdated", format_time(end))
    stored = "SELECT state, colour, stale_at, changed_at FROM hub.ops_report WHERE kind = 'host'"
    assert watch.desk.rows(stored) == [("outdated", "grey", end, end)]
    # an older one that ended as well takes no place
    older = host(watch, at=format_time(end - timedelta(minutes=4)))
    assert send(watch, token, older).json() == {"status": "superseded"}
    assert watch.desk.rows(stored) == [("outdated", "grey", end, end)]


@pytest.mark.parametrize("passed", [False, True])
def test_a_result_that_ended_and_came_back_has_changed(watch: Watch, *, passed: bool) -> None:
    """The same state before and after the end, with and without a pass of the job in between: it was grey meanwhile."""
    operator = admin(watch)
    token = add(operator)["token"]
    assert send(watch, token, host(watch)).status_code == 200
    first = items(operator)["host"]["changed_at"]
    watch.hub.clock.advance(3 * 60 - 1)
    assert send(watch, token, host(watch)).status_code == 200
    assert items(operator)["host"]["changed_at"] == first  # renewed in time
    watch.hub.clock.advance(3 * 60)
    assert items(operator)["host"]["state"] == "outdated"
    if passed:
        assert job(watch) is True
    assert send(watch, token, host(watch)).status_code == 200
    back = items(operator)["host"]
    assert (back["state"], back["changed_at"]) == ("ok", format_time(watch.now()))
    watch.hub.clock.advance(1)
    assert send(watch, token, host(watch)).status_code == 200
    assert items(operator)["host"]["changed_at"] == back["changed_at"]


def test_a_source_that_fails_holds_up_neither_the_others_nor_the_expiry(
    watch: Watch,
    network: Network,
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    operator = admin(watch)
    sources = []
    for letter in "abc":
        sources.append(add(operator, f"hub-env-{letter}"))
        watch.hub.clock.advance(1)  # the job reads them in the order they were registered
    unread, unstored, _good = sources
    for source in sources:
        assert send(watch, source["token"], host(watch)).status_code == 200
    watch.hub.clock.advance(3 * 60)
    published.clear()
    network(healthy)
    whole, put = probe.probe, store.put

    async def some(origins: list[str], clock: Any) -> list[list[store.Result] | Exception]:
        return [RuntimeError(ORIGIN), *(await whole(origins, clock))[1:]]

    def refuse(connection: Any, source: UUID, result: store.Result, now: datetime) -> bool:
        if str(source) == unstored["id"] and result.kind == "backup":
            raise ValueError(ORIGIN)
        return put(connection, source, result, now)

    monkeypatch.setattr(probe, "probe", some)
    monkeypatch.setattr(store, "put", refuse)
    with caplog.at_level(logging.ERROR, logger="agent_hub.opssources"):
        assert job(watch) is True
    told = [record.getMessage() for record in caplog.records if record.name == "agent_hub.opssources"]
    assert told == [
        f"ops.probe source={unread['id']} failed error=RuntimeError",
        f"ops.probe source={unstored['id']} failed error=ValueError",
    ]
    assert ORIGIN not in caplog.text
    states = {
        (str(source), kind): state
        for source, kind, state in watch.desk.rows("SELECT source_id, kind, state FROM hub.ops_report")
    }
    assert {states[source["id"], "host"] for source in sources} == {"outdated"}
    assert [states[source["id"], "hub"] for source in sources] == ["not_reported", "not_reported", "ok"]
    assert frames(published) == [UUID(operator.id)]


def test_the_pages_are_told_of_every_stored_result(
    watch: Watch, network: Network, published: publish.MemoryPublisher
) -> None:
    operator, inviter = admin(watch), admin(watch, "inviter")
    readers = sorted([UUID(operator.id), UUID(inviter.id)])
    person(watch.hub, "support")  # may not read the list, so is told nothing
    published.clear()
    source = add(operator)
    assert sorted(frames(published)) == readers
    first = host(watch, 0.2)
    assert send(watch, source["token"], first).status_code == 200
    assert sorted(frames(published)) == readers
    watch.hub.clock.advance(1)
    assert send(watch, source["token"], host(watch, 0.2)).status_code == 200  # the same again
    assert sorted(frames(published)) == readers
    assert send(watch, source["token"], first).json() == {"status": "superseded"}
    assert frames(published) == []
    network(healthy)
    assert job(watch) is True
    assert sorted(frames(published)) == readers
    before = items(operator)["hub"]
    watch.hub.clock.advance(60)
    assert job(watch) is True  # renewed unchanged: its new times reach the pages by the frame, once for the whole pass
    assert sorted(frames(published)) == readers
    renewed = items(operator)["hub"]
    assert (renewed["state"], renewed["changed_at"]) == (before["state"], before["changed_at"])
    assert renewed["stale_at"] == format_time(watch.now() + timedelta(minutes=3)) != before["stale_at"]
    network(lambda request: httpx.Response(502))
    watch.hub.clock.advance(60)
    assert job(watch) is True
    assert sorted(frames(published)) == readers
    found = items(operator)
    assert (found["hub"]["state"], found["tunnel"]["state"]) == ("unreachable", "unreachable")
    assert found["hub"]["changed_at"] == format_time(watch.now())
    operator.browser.post(f"{PATH}/{source['id']}/retire", json={})
    assert sorted(frames(published)) == readers


def test_a_source_retired_during_the_pass_gets_no_result(watch: Watch, network: Network) -> None:
    operator = admin(watch)
    add(operator)

    def retire(request: httpx.Request) -> httpx.Response:
        watch.desk.execute("UPDATE hub.ops_source SET retired_at = %s", watch.now())
        return healthy(request)

    network(retire)
    assert job(watch) is False
    assert {item["state"] for item in items(operator).values()} == {"not_reported"}


def test_a_replaced_result_is_kept_and_a_host_s_only_with_a_new_state(watch: Watch) -> None:
    token = add(admin(watch))["token"]

    def kept() -> int:
        return len(watch.desk.rows("SELECT 1 FROM hub.row_history WHERE table_name = 'ops_report'"))

    start = kept()
    assert send(watch, token, host(watch, 0.2)).status_code == 200
    first = kept()
    assert first == start + 1
    assert send(watch, token, host(watch, 0.3)).status_code == 200
    assert kept() == first
    assert send(watch, token, log_access(watch)).status_code == 200
    assert kept() == first + 1


def test_a_report_and_the_list_run_few_statements(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    operator = admin(watch)
    tokens = [add(operator, f"hub-env-{n}")["token"] for n in range(5)]
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    for token in tokens:
        assert send(watch, token, host(watch)).status_code == 200
    assert operator.browser.get(PATH).status_code == 200
    made = found.snapshot().statements
    # the token, the row and the readers told
    reports = sum(
        entry.count
        for entry in made
        if REPORTS in entry.owner and any(table in entry.shape.text for table in ("hub.ops_", "hub.platform_role"))
    )
    listed = timing.shape_of(store.LISTED).digest  # its shown text ends before its first table
    lists = sum(entry.count for entry in made if PATH in entry.owner and entry.shape.digest == listed)
    assert (reports, lists) == (3 * len(tokens), 1)  # the list whatever its length
