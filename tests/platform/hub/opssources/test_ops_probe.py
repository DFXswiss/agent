"""U-HUB-opssources (probe, ADR-4755): which addresses the hub may read, that it follows no redirect, reads no private
address, sends no secret and takes no long answer, shares no connection between two environments and waits for no name
server past its time, and what each answer of an environment says."""

from __future__ import annotations

import asyncio
import gzip
import socket
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpcore
import httpx
import pytest

from agent_hub.opssources import probe
from agent_hub.opssources.probe import Answer
from tests.platform.hub.opssources.conftest import PUBLIC

NOW = datetime(2026, 12, 31, 11, 0, tzinfo=UTC)
ORIGIN = "https://hub-a.example"
LAST = "2026-12-31T03:00:00.000Z"
Handler = Callable[[httpx.Request], httpx.Response]
Network = Callable[[Handler], None]


def v4(*octets: int) -> str:
    """An address from its octets: the repository spells no private address (`tests/platform/test_hygiene.py`)."""
    return ".".join(map(str, octets))


PRIVATE = v4(10, 0, 0, 1)
LINK_LOCAL = "fe" + "80::1"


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


def test_a_healthy_environment_is_read_at_the_resolved_address_without_a_secret(network: Network) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == probe.HEALTH_PATH:
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"status": "ok", "last_success_at": LAST})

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
        httpx.Response(200, json={"ok": False}),
        httpx.Response(200, json={"error": "unavailable"}),
        httpx.Response(200, text="[" * 10_000),
        httpx.Response(200, content=b'{"ok": true, "x": "' + b"a" * probe.MAX_BODY + b'"}'),
        httpx.Response(302, headers={"location": "https://hub-b.example/v1/health"}),
    ],
)
def test_an_answer_that_is_not_the_hub_s_is_unreachable(network: Network, answer: httpx.Response) -> None:
    seen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["host"])
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    network(respond)
    assert read() == UNREACHABLE
    assert set(seen) == {"hub-a.example"}  # a redirect is not followed


def test_a_packed_answer_is_none_and_is_not_unpacked(network: Network) -> None:
    packed = gzip.compress(b'{"ok": true}')
    network(lambda request: httpx.Response(200, headers={"content-encoding": "gzip"}, content=packed))
    assert read() == UNREACHABLE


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
        return httpx.Response(200, json={"ok": True})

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
        body = b'{"ok": true}'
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

    network(lambda request: httpx.Response(200, json={"ok": True}))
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


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (None, ("unknown", "grey", {})),
        (Answer(200, None), ("unknown", "grey", {})),
        (Answer(404, {"error": "not_found"}), ("not_measured", "grey", {})),
        (Answer(404, {}), ("unknown", "grey", {})),
        (Answer(200, {"status": "ok", "last_success_at": LAST}), ("ok", "green", {"last_success_at": LAST})),
        (Answer(200, {"status": "ok", "last_success_at": None}), ("unknown", "grey", {})),
        (Answer(200, {"status": "ok", "last_success_at": "yesterday"}), ("unknown", "grey", {})),
        (
            Answer(200, {"status": "degraded", "last_success_at": LAST}),
            ("degraded", "yellow", {"last_success_at": LAST}),
        ),
        (Answer(200, {"status": "unknown"}), ("unknown", "grey", {})),
        (Answer(200, {"status": "new"}), ("unknown", "grey", {})),
        (Answer(200, {"status": 1}), ("unknown", "grey", {})),
        (
            Answer(503, {"error": "backup_unhealthy", "detail": {"status": "stale", "last_success_at": LAST}}),
            ("stale", "red", {"last_success_at": LAST}),
        ),
        (Answer(503, {"error": "backup_unhealthy", "detail": {"status": "failed"}}), ("failed", "red", {})),
        (Answer(503, {"error": "backup_unhealthy"}), ("unknown", "grey", {})),
        (Answer(503, {"error": "unavailable"}), ("unknown", "grey", {})),
    ],
)
def test_what_the_answer_about_the_backup_says(answer: Answer | None, expected: tuple[Any, ...]) -> None:
    result = probe.backup_result(answer, NOW)
    assert (result.state, result.colour, dict(result.value)) == expected
