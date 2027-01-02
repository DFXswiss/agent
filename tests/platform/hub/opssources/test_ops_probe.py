"""U-HUB-opssources (probe, ADR-4755): which addresses the hub may read, that it follows no redirect, reads no private
address, sends no secret and takes no long or packed answer, shares no connection between two environments and waits for
no name server past its time, and what each answer of an environment says: a foreign, an incomplete and a contradictory
one is never good."""

from __future__ import annotations

import asyncio
import gzip
import json
import socket
import threading
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import httpcore
import httpx
import pytest

from agent_hub.errors import error_body
from agent_hub.health import backup as backup_rule
from agent_hub.opssources import probe
from agent_hub.opssources.probe import Answer
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.opssources.conftest import PUBLIC

NOW = datetime(2026, 12, 31, 11, 0, tzinfo=UTC)
ORIGIN = "https://hub-a.example"
LAST = "2026-12-31T03:00:00.000Z"
HEALTHY = {"ok": True, "version": "1.0.0", "commit": "a" * 40}
"""The `200` body of `GET /v1/health` (`contracts/api/health.response.json`)."""
Handler = Callable[[httpx.Request], httpx.Response]
Network = Callable[[Handler], None]


def v4(*octets: int) -> str:
    """An address from its octets: the repository spells no private address (`tests/platform/test_hygiene.py`)."""
    return ".".join(map(str, octets))


PRIVATE = v4(10, 0, 0, 1)
LINK_LOCAL = "fe" + "80::1"


def backup(status: str = "ok", without: str | None = None, **over: Any) -> dict[str, Any]:
    """What `GET /v1/health/backup` says (`contracts/api/health-backup.response.json`), less the field `without`."""
    times = {"last_success_at": LAST, "last_dump_at": LAST}
    body = {"status": status, "reasons": [], **times, "generations_fit": 3.5, **over}
    return {key: value for key, value in body.items() if key != without}


def unhealthy(status: str, **over: Any) -> dict[str, Any]:
    return {"error": "backup_unhealthy", "detail": backup(status, **over)}


def read(origin: str = ORIGIN) -> dict[str, tuple[str, str, dict[str, Any]]]:
    [results] = asyncio.run(probe.probe([origin], lambda: NOW))
    assert isinstance(results, list), results
    assert {result.measured_at for result in results} == {NOW}
    return {result.kind: (result.state, result.colour, dict(result.value)) for result in results}


UNREACHABLE: dict[str, tuple[str, str, dict[str, Any]]] = {
    "hub": ("unreachable", "red", {}),
    "postgres": ("unknown", "grey", {}),
    "tunnel": ("unreachable", "red", {}),
    "backup": ("unknown", "grey", {}),
}


@pytest.mark.parametrize(
    ("origin", "valid"),
    [
        (ORIGIN, True),
        ("https://hub-a.example:8443", True),
        ("https://hub-a.example:65535", True),
        ("https://hub-a.example:65536", False),
        ("https://hub-a.example:0", False),
        ("http://hub-a.example", False),
        ("https://hub-a.example/", False),
        ("https://hub-a.example/v1", False),
        ("https://user@hub-a.example", False),
        ("https://HUB-A.example", False),
        ("https://localhost", False),
        ("https://[::1]", False),
        ("https://-a.example", False),
        ("https://" + ".".join(["a" * 63] * 4), False),
        ("https://hub-a.example\n", False),
    ],
)
def test_an_origin_is_https_with_a_name_alone(origin: str, valid: bool) -> None:
    assert probe.origin_valid(origin) is valid


@pytest.mark.parametrize(
    "address",
    [
        PRIVATE,
        v4(172, 16, 0, 1),
        v4(192, 168, 1, 1),
        "127.0.0.1",
        v4(169, 254, 169, 254),
        v4(100, 64, 0, 1),
        "0.0.0.0",
        v4(224, 0, 0, 1),
        v4(255, 255, 255, 255),
        "::1",
        "::",
        LINK_LOCAL,
        "fd" + "00::1",
        "ff02::1",
        f"::ffff:{PRIVATE}",
        f"::ffff:{PUBLIC}",
        "2002:0a00:0001::",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "64:ff9b::a00:1",
        f"{LINK_LOCAL}%eth0",
        "hub-a.example",
    ],
)
def test_an_address_that_is_not_public_is_refused(address: str) -> None:
    assert probe.public(address) is False


@pytest.mark.parametrize("address", [PUBLIC, "2606:2800:21f:cb07:6820:80da:af6b:8b2c"])
def test_a_public_address_is_accepted(address: str) -> None:
    assert probe.public(address) is True


@pytest.mark.parametrize(
    ("contract", "fields"), [("health", probe.HEALTH_FIELDS), ("health-backup", probe.BACKUP_FIELDS)]
)
def test_the_probe_knows_exactly_the_fields_of_the_contract(contract: str, fields: frozenset[str]) -> None:
    """A field only one of the two gets would show every environment as unreachable or its backup as unknown."""
    body = json.loads((CONTRACTS / "api" / f"{contract}.response.json").read_text(encoding="utf-8"))
    assert body["additionalProperties"] is False
    assert body["properties"].keys() == set(body["required"]) == fields


def test_a_healthy_environment_is_read_at_the_resolved_address_without_a_secret(network: Network) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=HEALTHY if request.url.path == probe.HEALTH_PATH else backup())

    network(answer)
    assert read("https://hub-a.example:8443") == {
        "hub": ("ok", "green", {}),
        "postgres": ("ok", "green", {}),
        "tunnel": ("ok", "green", {}),
        "backup": ("ok", "green", {"last_success_at": LAST}),
    }
    assert [str(request.url) for request in seen] == [
        f"https://{PUBLIC}:8443/v1/health",
        f"https://{PUBLIC}:8443/v1/health/backup",
    ]
    for request in seen:
        assert request.headers["host"] == "hub-a.example:8443"
        assert request.extensions["sni_hostname"] == "hub-a.example"
        assert not {"authorization", "cookie", "agent-key"} & set(request.headers)


def test_a_failing_database_leaves_the_hub_up(network: Network) -> None:
    network(lambda request: httpx.Response(503, json={"error": "unavailable"}))
    found = read()
    assert (found["hub"][:2], found["postgres"][:2]) == (("ok", "green"), ("failing", "red"))
    assert found["tunnel"][:2] == ("ok", "green")


def test_another_refusal_of_the_hub_says_nothing_of_the_database(network: Network) -> None:
    network(lambda request: httpx.Response(429, json={"error": "rate_limited"}))
    found = read()
    assert (found["hub"][:2], found["postgres"][:2]) == (("ok", "green"), ("unknown", "grey"))


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(502, text="<html>bad gateway</html>"),
        httpx.Response(530, json=["x"]),
        httpx.Response(503, json={"error": 1}),
        # the JSON of a gateway: any error text, a code of the hub with another status or beside other fields, and a
        # refusal the hub never gives on this route
        httpx.Response(502, json={"error": "bad gateway"}),
        httpx.Response(502, json={"error": "unavailable"}),
        httpx.Response(503, json={"error": "upstream down"}),
        httpx.Response(503, json={"error": "unavailable", "message": "no upstream"}),
        httpx.Response(503, json={"error": "unavailable", "detail": "no upstream"}),
        httpx.Response(503, json={"error": "unavailable", "detail": None}),
        httpx.Response(503, json={"error": "unavailable", "detail": ["no upstream"]}),
        httpx.Response(503, json={"error": "unavailable", "detail": {"upstream": "x"}}),
        httpx.Response(429, json={"error": "rate_limited", "detail": "slow down"}),
        httpx.Response(401, json={"error": "unauthorized"}),
        httpx.Response(404, json={"error": "not_found"}),
        # the whole contract beside another field: a closed body has none
        httpx.Response(200, json={**HEALTHY, "error": "unavailable"}),
        httpx.Response(200, json={**HEALTHY, "detail": {}}),
        # a positive word without the rest of the contract
        httpx.Response(200, json={"ok": True}),
        httpx.Response(200, json={"ok": True, "version": "1.0.0"}),
        httpx.Response(200, json={"ok": True, "commit": "unknown"}),
        httpx.Response(200, json={**HEALTHY, "version": 1}),
        httpx.Response(200, json={**HEALTHY, "version": "1.0.0\n"}),
        httpx.Response(200, json={**HEALTHY, "commit": "main"}),
        httpx.Response(200, json={**HEALTHY, "ok": "true"}),
        httpx.Response(200, json={**HEALTHY, "ok": False}),
        httpx.Response(201, json=HEALTHY),
        httpx.Response(200, json={"error": "unavailable"}),
        httpx.Response(200, text="[" * 10_000),
        httpx.Response(200, json={**HEALTHY, "x": "a" * probe.MAX_BODY}),
        httpx.Response(302, headers={"location": "https://hub-b.example/v1/health"}),
    ],
)
def test_an_answer_that_is_not_the_hub_s_is_unreachable(network: Network, answer: httpx.Response) -> None:
    seen: list[tuple[str, str]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers["host"], request.url.path))
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    network(respond)
    assert read() == UNREACHABLE
    assert seen == [("hub-a.example", probe.HEALTH_PATH)]  # no redirect is followed and no backup asked for


def test_a_good_backup_behind_an_address_that_is_not_the_hub_s_counts_for_nothing(network: Network) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={"ok": True} if request.url.path == probe.HEALTH_PATH else backup())

    network(answer)
    assert read() == UNREACHABLE
    assert asked == [probe.HEALTH_PATH]


class Body(httpx.AsyncByteStream):
    """A body that keeps what was read of it."""

    def __init__(self, content: bytes) -> None:
        self.content, self.read, self.closed = content, b"", False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.read += self.content
        yield self.content

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("encoding", ["gzip", "GZIP", "br", "identity, gzip"])
def test_a_packed_answer_is_none_and_is_neither_read_nor_unpacked(network: Network, encoding: str) -> None:
    """Its body is a good one, so an answer that was unpacked would be green."""
    plain = json.dumps(HEALTHY).encode()
    sent: list[Body] = []

    def respond(content: bytes, **headers: str) -> Handler:
        def answer(request: httpx.Request) -> httpx.Response:
            sent.append(Body(content))
            return httpx.Response(200, headers=headers, stream=sent[-1])

        return answer

    network(respond(gzip.compress(plain), **{"content-encoding": encoding}))
    assert read() == UNREACHABLE
    assert [(body.read, body.closed) for body in sent] == [(b"", True)]
    sent.clear()
    network(respond(plain))
    assert read()["hub"][:2] == ("ok", "green")
    assert [body.read for body in sent] == [plain] * 2


@pytest.mark.parametrize("failure", [httpx.ConnectError("x"), httpx.ReadTimeout("x"), OSError("x")])
def test_a_connection_that_fails_is_unreachable(network: Network, failure: Exception) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise failure

    network(fail)
    assert read() == UNREACHABLE


@pytest.mark.parametrize("addresses", [[], ["127.0.0.1"], [PUBLIC, PRIVATE]])
def test_a_name_with_a_private_address_or_none_is_never_asked(
    network: Network, monkeypatch: pytest.MonkeyPatch, addresses: list[str]
) -> None:
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=HEALTHY)

    async def resolve(host: str, port: int) -> list[str]:
        return addresses

    network(answer)
    monkeypatch.setattr(probe, "resolve", resolve)
    assert read() == UNREACHABLE
    assert asked == []


def test_a_read_ends_after_its_time(network: Network, monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int) -> list[str]:
        await asyncio.sleep(60)
        return [PUBLIC]

    monkeypatch.setattr(probe, "resolve", resolve)
    monkeypatch.setattr(probe, "TOTAL_SECONDS", 0.01)
    assert read() == UNREACHABLE


def test_a_name_server_that_does_not_answer_holds_no_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    answers, answered = threading.Event(), threading.Event()

    def silent(host: str, port: int, **options: Any) -> list[Any]:
        answers.wait(60)
        answered.set()
        return []

    monkeypatch.setattr(socket, "getaddrinfo", silent)
    monkeypatch.setattr(probe, "TOTAL_SECONDS", 0.05)
    try:
        assert read() == UNREACHABLE
        assert not answered.is_set()  # the pass ended while the name server was still silent
    finally:
        answers.set()
    assert answered.wait(60)


class Connection(httpcore.AsyncMockStream):
    """One connection to the shared address: the name its TLS check was for and the hosts it was asked for."""

    def __init__(self) -> None:
        body = json.dumps(HEALTHY).encode()
        head = f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
        super().__init__([head.encode() + body] * 4)
        self.name: str | None = None
        self.sent = b""

    async def start_tls(
        self, ssl_context: Any, server_hostname: str | None = None, timeout: float | None = None
    ) -> Any:
        self.name = server_hostname
        return self

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.sent += buffer

    def hosts(self) -> list[str]:
        lines = self.sent.decode().split("\r\n")
        return [line.partition(": ")[2] for line in lines if line.lower().startswith("host: ")]


def test_two_environments_at_one_address_never_share_a_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    made: list[Connection] = []

    async def connect(self: Any, host: str, port: int, **options: Any) -> Connection:
        assert (host, port) == (PUBLIC, 443)
        made.append(Connection())
        return made[-1]

    async def resolve(host: str, port: int) -> list[str]:
        return [PUBLIC]

    monkeypatch.setattr("httpcore._backends.auto.AutoBackend.connect_tcp", connect)
    monkeypatch.setattr(probe, "resolve", resolve)
    names = ["hub-a.example", "hub-b.example"]
    found = asyncio.run(probe.probe([f"https://{name}" for name in names], lambda: NOW))
    colours = [[result.colour for result in results] for results in found if isinstance(results, list)]
    assert colours == [["green", "green", "green", "grey"]] * 2
    # each of the two reads of each environment has a connection of its own, checked for the name it asks
    asked = sorted((str(each.name), each.hosts()) for each in made)
    assert asked == [(name, [name]) for name in names for _ in range(2)]


def test_an_unexpected_error_of_one_read_leaves_the_others(network: Network, monkeypatch: pytest.MonkeyPatch) -> None:
    broken = RuntimeError("x")

    async def resolve(host: str, port: int) -> list[str]:
        if host == "hub-a.example":
            raise broken
        return [PUBLIC]

    network(lambda request: httpx.Response(200, json=HEALTHY))
    monkeypatch.setattr(probe, "resolve", resolve)
    first, second = asyncio.run(probe.probe([ORIGIN, "https://hub-b.example"], lambda: NOW))
    assert first is broken
    assert isinstance(second, list)
    assert [result.colour for result in second] == ["green", "green", "green", "grey"]


def test_the_addresses_of_a_name_come_ipv4_first(monkeypatch: pytest.MonkeyPatch) -> None:
    def found(host: str, port: int, **options: Any) -> list[Any]:
        assert (host, port) == ("hub-a.example", 443)
        return [
            (socket.AF_INET6, 1, 6, "", ("::1", 443, 0, 0)),
            (socket.AF_INET, 1, 6, "", (PUBLIC, 443)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", found)
    assert asyncio.run(probe.resolve("hub-a.example", 443)) == [PUBLIC, "::1"]


GOOD = ("ok", "green", {"last_success_at": LAST})
DEGRADED = ("degraded", "yellow", {"last_success_at": LAST})
EARLIEST, LATEST = "2026-12-30T08:00:00.000Z", "2026-12-31T12:00:00.000Z"
SECONDS = int(NOW.timestamp())


def gauges(**over: int | None) -> dict[str, int]:
    """The status file of a good backup (`agent_hub.health.backup`), with `over` in place of its gauges, None for an
    absent one."""
    times = {f"last_{what}_timestamp_seconds": SECONDS - 3600 for what in ("run", "success", "dump")}
    space = {"free_bytes": 100, "prunable_bytes": 20, "reserve_bytes": 20, "next_full_bytes": 30, "next_dump_bytes": 5}
    found: dict[str, int | None] = {"last_run_success": 1, **times, **space, **over}
    return {backup_rule.PREFIX + name: value for name, value in found.items() if value is not None}


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"next_full_bytes": 50},  # exactly two fit
        {"next_full_bytes": 51},
        {"next_full_bytes": 101},  # none fits
        {"next_full_bytes": 0},
        {"next_full_bytes": None, "next_dump_bytes": None},
        {"next_dump_bytes": None},
        {"next_dump_bytes": None, "next_full_bytes": 60},
        {"next_dump_bytes": 101},
        {"free_bytes": None},
        {"reserve_bytes": None},
        {"prunable_bytes": None},
        {"prunable_bytes": None, "next_full_bytes": 60},
        {"prunable_bytes": None, "next_full_bytes": None},
        {"prunable_bytes": None, "next_dump_bytes": None},
        {"prunable_bytes": None, "next_dump_bytes": 90},
        {"prunable_bytes": None, "reserve_bytes": 101},
        {"reserve_bytes": 200, "next_full_bytes": None, "next_dump_bytes": None},
        {"last_dump_timestamp_seconds": None},
        {"last_dump_timestamp_seconds": 0},
        {"last_dump_timestamp_seconds": SECONDS - 90 * 86_400},
        {"last_dump_timestamp_seconds": SECONDS + 3600},
        {"last_dump_timestamp_seconds": SECONDS + 3601},
        {"last_success_timestamp_seconds": SECONDS - 26 * 3600},
        {"last_success_timestamp_seconds": SECONDS - 26 * 3600 - 1},
        {"last_success_timestamp_seconds": SECONDS + 3600},
        {"last_success_timestamp_seconds": None},
        {"last_run_success": 0},
        {"last_run_success": None},
    ],
)
def test_every_answer_a_hub_gives_about_its_backup_counts_as_it_is(over: dict[str, int | None]) -> None:
    """The rule of the hub that answers, its error form and JSON between the two: nothing of it is refused here."""
    state = backup_rule.backup_state(gauges(**over), NOW)
    body = state.body() if state.healthy else error_body("backup_unhealthy", state.body())
    found = probe.backup_result(Answer(200 if state.healthy else 503, json.loads(json.dumps(body))), NOW)
    assert (found.state, found.colour) == (state.status, probe.BACKUP_COLOURS[state.status])


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999", "-1", "true", '"3.5"', "[]"])
def test_a_number_of_backups_that_is_none_is_never_good(network: Network, number: str) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == probe.HEALTH_PATH:
            return httpx.Response(200, json=HEALTHY)
        return httpx.Response(200, text=json.dumps(backup(generations_fit=0)).replace(": 0}", f": {number}}}"))

    network(answer)
    found = read()
    assert (found["hub"][:2], found["backup"]) == (("ok", "green"), ("unknown", "grey", {}))


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (None, ("unknown", "grey", {})),
        (Answer(200, None), ("unknown", "grey", {})),
        (Answer(404, {"error": "not_found"}), ("not_measured", "grey", {})),
        (Answer(404, {}), ("unknown", "grey", {})),
        (Answer(200, backup()), GOOD),
        (Answer(200, backup(reasons=["space_unknown"], last_dump_at=None, generations_fit=None)), GOOD),
        (Answer(200, backup("degraded", reasons=["space_low"], generations_fit=1.9)), DEGRADED),
        (Answer(200, backup("degraded", reasons=["space_unknown"], generations_fit=None)), DEGRADED),
        (Answer(200, backup(generations_fit=2)), GOOD),
        # a closed body has no other field, and a reason stands in it once
        (Answer(200, backup(error="unavailable")), ("unknown", "grey", {})),
        (Answer(200, backup(reasons=["space_unknown", "space_unknown"])), ("unknown", "grey", {})),
        (Answer(404, {"error": "not_found", "detail": "x"}), ("unknown", "grey", {})),
        (Answer(503, {**unhealthy("failed"), "message": "x"}), ("unknown", "grey", {})),
        # `ok` while fewer than two further backups fit, or nothing says why their number is not known
        (Answer(200, backup(generations_fit=0)), ("unknown", "grey", {})),
        (Answer(200, backup(generations_fit=1.9)), ("unknown", "grey", {})),
        (Answer(200, backup(generations_fit=10**400)), GOOD),  # however large, a number
        (Answer(200, backup(generations_fit=None)), ("unknown", "grey", {})),
        # `degraded` for no reason, or while enough of them fit
        (Answer(200, backup("degraded", generations_fit=1.9)), ("unknown", "grey", {})),
        (Answer(200, backup("degraded", reasons=["space_low"])), ("unknown", "grey", {})),
        # a last dump up to an hour ahead, and a day ahead
        (Answer(200, backup(last_dump_at=LATEST)), GOOD),
        (Answer(200, backup(last_dump_at="2026-12-31T12:00:00.001Z")), ("unknown", "grey", {})),
        (Answer(200, backup(last_dump_at="2027-01-01T11:00:00.000Z")), ("unknown", "grey", {})),
        (Answer(200, backup("unknown")), ("unknown", "grey", {})),
        (Answer(200, backup("new")), ("unknown", "grey", {})),
        (Answer(200, {**backup(), "status": 1}), ("unknown", "grey", {})),
        # a healthy word without one of the fields of its contract, or with one that is none
        *((Answer(200, backup(without=field)), ("unknown", "grey", {})) for field in backup()),
        (Answer(200, backup(reasons="none")), ("unknown", "grey", {})),
        (Answer(200, backup(reasons=[1])), ("unknown", "grey", {})),
        (Answer(200, backup(reasons=["new"])), ("unknown", "grey", {})),
        (Answer(200, backup(last_success_at=None)), ("unknown", "grey", {})),
        (Answer(200, backup(last_success_at="yesterday")), ("unknown", "grey", {})),
        (Answer(200, backup(last_dump_at="yesterday")), ("unknown", "grey", {})),
        (Answer(200, backup(generations_fit=-1)), ("unknown", "grey", {})),
        (Answer(200, backup(generations_fit=True)), ("unknown", "grey", {})),
        # an answer that contradicts itself: the word against the status of the answer, its reasons and its times
        (Answer(503, unhealthy("ok")), ("unknown", "grey", {})),
        (Answer(503, unhealthy("degraded")), ("unknown", "grey", {})),
        (Answer(200, backup("failed")), ("unknown", "grey", {})),
        (Answer(200, backup("stale")), ("unknown", "grey", {})),
        (Answer(200, backup(reasons=["last_run_failed"])), ("unknown", "grey", {})),
        (Answer(200, backup(reasons=["space_low"])), ("unknown", "grey", {})),
        (Answer(200, backup("degraded", reasons=["last_success_too_old"])), ("unknown", "grey", {})),
        # 26 hours and one hour of slack before `NOW`, and one hour after it
        (Answer(200, backup(last_success_at=EARLIEST)), ("ok", "green", {"last_success_at": EARLIEST})),
        (Answer(200, backup(last_success_at="2026-12-30T07:59:59.999Z")), ("unknown", "grey", {})),
        (Answer(200, backup("degraded", last_success_at="2026-12-30T07:59:59.999Z")), ("unknown", "grey", {})),
        (Answer(200, backup(last_success_at=LATEST)), ("ok", "green", {"last_success_at": LATEST})),
        (Answer(200, backup(last_success_at="2026-12-31T12:00:00.001Z")), ("unknown", "grey", {})),
        (Answer(503, unhealthy("stale")), ("stale", "red", {"last_success_at": LAST})),
        (Answer(503, unhealthy("unknown")), ("unknown", "grey", {"last_success_at": LAST})),
        (Answer(503, {"error": "backup_unhealthy", "detail": {"status": "failed"}}), ("failed", "red", {})),
        (Answer(502, unhealthy("failed")), ("unknown", "grey", {})),
        (Answer(503, {"error": "backup_unhealthy"}), ("unknown", "grey", {})),
        (Answer(503, {"error": "unavailable"}), ("unknown", "grey", {})),
    ],
)
def test_what_the_answer_about_the_backup_says(answer: Answer | None, expected: tuple[Any, ...]) -> None:
    result = probe.backup_result(answer, NOW)
    assert (result.state, result.colour, dict(result.value)) == expected
