"""U-HUB-gitmirror (ADR-4717): the signal to the Git mirror that a covered repository changed - which deliveries give
one, one `POST /v1/sync` with a ticket of its own per repository, and no failure that reaches the job that calls it."""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_hub.config import GitMirror, HubConfig, load_config
from agent_hub.gitmirror import signal
from tests.platform.hub.conftest import hub_environ
from tests.platform.hub.gitmirror.test_settings_and_ticket import claims

ONE, TWO = "example-org/one", "example-org/two"
ORIGIN = "http://mirror.example:8095"


def configured(origin: str = ORIGIN) -> HubConfig:
    return replace(load_config(hub_environ()), git_mirror=GitMirror(origin, frozenset({ONE, TWO})))


class Mirror:
    """The mirror's `POST /v1/sync`: the signals it got and what it answers."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.got: list[tuple[str, dict[str, Any]]] = []
        self.answer = answer or (lambda _request: httpx.Response(202))
        self.sender = signal.Sender(httpx.MockTransport(self.take))

    def take(self, request: httpx.Request) -> httpx.Response:
        repo = json.loads(request.content)["repo"]
        scheme, _, text = request.headers["Authorization"].partition(" ")
        assert (request.method, str(request.url), scheme) == ("POST", f"{ORIGIN}/v1/sync", "Bearer")
        self.got.append((repo, claims(text, configured().signer())))
        return self.answer(request)

    def counted(self, sent: int, failed: int) -> None:
        """Wait until the thread counted so many signals."""
        expected = [f'{signal.NAME}{{outcome="sent"}} {sent}', f'{signal.NAME}{{outcome="failed"}} {failed}']
        until = time.monotonic() + 10
        while self.sender.lines()[2:] != expected:
            assert time.monotonic() < until, self.sender.lines()
            time.sleep(0.005)


@pytest.fixture
def note(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Mirror]]:
    """The mirror behind the process's sender, whose thread starts at the first signal and ends with the test."""
    made: list[Mirror] = []

    def make(answer: Callable[[httpx.Request], httpx.Response] | None = None) -> Mirror:
        mirror = Mirror(answer)
        made.append(mirror)
        monkeypatch.setattr(signal, "SENDER", mirror.sender)
        return mirror

    yield make
    for mirror in made:
        mirror.sender.close()


@pytest.mark.parametrize(
    ("event", "action", "changes"),
    [
        ("push", None, True),
        ("create", None, True),
        ("delete", None, True),
        ("pull_request", "opened", True),
        ("pull_request", "reopened", True),
        ("pull_request", "synchronize", True),
        ("pull_request", "closed", False),
        ("pull_request", None, False),
        ("check_run", "completed", False),
        ("issues", "opened", False),
    ],
)
def test_a_delivery_signals_when_it_changes_refs(event: str, action: str | None, changes: bool) -> None:
    assert signal.changes(event, action) is changes


def test_a_change_of_a_covered_repository_is_one_signal_with_its_ticket(note: Callable[..., Mirror]) -> None:
    mirror, context = note(), SimpleNamespace(config=configured())
    before = int(time.time())
    signal.note(context, "push", None, ONE)
    mirror.counted(1, 0)
    ((repo, ticket),) = mirror.got
    assert (repo, ticket["use"], ticket["repo"]) == (ONE, "git.sync", ONE)
    assert before + 60 <= ticket["exp"] <= int(time.time()) + 60
    signal.note(context, "pull_request", "synchronize", TWO)
    mirror.counted(2, 0)  # the same thread goes on
    assert [found for found, _ticket in mirror.got] == [ONE, TWO]


def test_other_events_and_repositories_and_a_hub_without_a_mirror_signal_nothing(note: Callable[..., Mirror]) -> None:
    mirror, context = note(), SimpleNamespace(config=configured())
    signal.note(context, "check_run", "completed", ONE)
    signal.note(context, "push", None, "example-org/other")
    signal.note(context, "push", None, None)
    signal.note(SimpleNamespace(config=load_config(hub_environ())), "push", None, ONE)
    assert mirror.sender._thread is None  # nothing waits, no thread was started
    assert mirror.got == []


def test_repeated_changes_are_one_more_signal_after_the_rest_of_the_repository(
    note: Callable[..., Mirror], monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, go_on = threading.Event(), threading.Event()
    moments: list[float] = []

    def held(_request: httpx.Request) -> httpx.Response:
        moments.append(time.monotonic())
        entered.set()
        assert go_on.wait(10)
        return httpx.Response(202)

    assert signal.EVERY_S == 2.0
    monkeypatch.setattr(signal, "EVERY_S", 0.5)
    mirror, context = note(held), SimpleNamespace(config=configured())
    signal.note(context, "push", None, ONE)
    assert entered.wait(10)
    for repo in (ONE, TWO, ONE, ONE, TWO):  # one signal is on its way; what changes since waits, each repository once
        signal.note(context, "push", None, repo)
    go_on.set()
    mirror.counted(3, 0)
    assert [repo for repo, _ticket in mirror.got] == [ONE, TWO, ONE]  # the rest of one holds no other one up
    for _ in range(5):
        signal.note(context, "push", None, ONE)
    mirror.counted(4, 0)
    first, _other, second, third = moments
    assert second - first >= 0.5
    assert third - second >= 0.5
    assert mirror.sender._waiting == {}


def test_a_mirror_that_drips_its_answer_ends_at_the_deadline_and_the_next_signal_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A real connection: a byte every 20 ms keeps every single read far below its own limit, the head never ends."""
    assert (signal.CONNECT_S, signal.TOTAL_S) == (2.0, 5.0)
    monkeypatch.setattr(signal, "TOTAL_S", 2.0)  # room for a busy machine to connect and read more than five bytes
    dripped: list[float] = []

    def serve(listener: socket.socket) -> None:
        connection, _ = listener.accept()
        with connection, contextlib.suppress(OSError):  # the sender went away
            started = time.monotonic()
            connection.sendall(b"HTTP/1.1 202 Accepted\r\nX-Drip: ")
            while time.monotonic() - started < 10:
                connection.sendall(b"x")
                dripped.append(time.monotonic() - started)
                time.sleep(0.02)
        connection, _ = listener.accept()
        with connection:
            asked = b""
            while not asked.endswith(b"}") and (chunk := connection.recv(65536)):  # a close before the rest is a reset
                asked += chunk
            connection.sendall(b"HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n")

    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(20)
        server = threading.Thread(target=serve, args=(listener,))
        server.start()
        sender = signal.Sender()
        monkeypatch.setattr(signal, "SENDER", sender)
        context = SimpleNamespace(config=configured(f"http://127.0.0.1:{listener.getsockname()[1]}"))
        with caplog.at_level(logging.WARNING, logger="agent_hub.gitmirror"):
            signal.note(context, "push", None, ONE)
            signal.note(context, "push", None, TWO)
            server.join(20)
            until = time.monotonic() + 10
            while sender.lines()[2:] != [f'{signal.NAME}{{outcome="{name}"}} 1' for name in ("sent", "failed")]:
                assert time.monotonic() < until, sender.lines()
                time.sleep(0.005)
        sender.close()
    assert len(dripped) > 5
    assert dripped[-1] < 5
    assert [record.getMessage() for record in caplog.records] == [
        "gitmirror.signal failed (TimeoutError), 1 failed since the start"
    ]


def test_a_failure_is_counted_and_logged_once_a_minute_and_the_next_signal_goes_on(
    note: Callable[..., Mirror], caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[Exception | httpx.Response] = [
        httpx.ConnectError("no route"),
        httpx.Response(503),
        httpx.Response(202),
        httpx.Response(401),
    ]

    def answer(_request: httpx.Request) -> httpx.Response:
        found = answers.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(signal, "EVERY_S", 0.0)
    mirror, context = note(answer), SimpleNamespace(config=configured())
    with caplog.at_level(logging.WARNING, logger="agent_hub.gitmirror"):
        for sent, failed in ((0, 1), (0, 2), (1, 2)):
            signal.note(context, "push", None, ONE)
            mirror.counted(sent, failed)
        assert [record.getMessage() for record in caplog.records] == [
            "gitmirror.signal failed (ConnectError), 1 failed since the start"
        ]
        monkeypatch.setattr(signal, "LOG_EVERY_S", 0.0)
        signal.note(context, "push", None, ONE)
        mirror.counted(1, 3)
    assert caplog.records[-1].getMessage() == "gitmirror.signal failed (http_401), 3 failed since the start"
    assert not any(ONE in record.getMessage() for record in caplog.records)


def test_nothing_of_the_signal_reaches_the_job(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any) -> None:
        raise RuntimeError("no thread")

    monkeypatch.setattr(signal.SENDER, "add", broken)
    with caplog.at_level(logging.WARNING, logger="agent_hub.gitmirror"):
        signal.note(SimpleNamespace(config=configured()), "push", None, ONE)
        signal.note(SimpleNamespace(), "push", None, ONE)
    assert [record.getMessage() for record in caplog.records] == [
        "gitmirror.signal note failed (RuntimeError)",
        "gitmirror.signal note failed (AttributeError)",
    ]


def test_the_counter_starts_at_zero_with_both_outcomes() -> None:
    assert signal.Sender().lines() == [
        "# HELP agent_hub_git_mirror_signals_total Signals to the Git mirror that a covered repository changed, by"
        " outcome.",
        "# TYPE agent_hub_git_mirror_signals_total counter",
        'agent_hub_git_mirror_signals_total{outcome="sent"} 0',
        'agent_hub_git_mirror_signals_total{outcome="failed"} 0',
    ]
