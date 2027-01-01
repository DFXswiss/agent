"""The HTTP API of the Git mirror against the real `git`: a hit, a commit fetched on demand, every refusal, the
bounds of a request and the figures."""

from __future__ import annotations

import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from agent_gitmirror import server, store, ticket
from agent_gitmirror.git import Done
from agent_gitmirror.server import MainHandler, Server, Site
from agent_runner.github import gitwire
from tests.platform.gitmirror.conftest import Start
from tests.platform.gitmirror.kit import REPO, SIGNING_KEY, Answer, Bench, Upstream, objects, payload, until

ABSENT = "1" * 40


@pytest.fixture
def head_of_one(upstream: Upstream) -> str:
    return upstream.create()


def metrics(bench: Bench) -> list[str]:
    with urlopen(f"http://127.0.0.1:{bench.service.figures.server_port}/metrics") as answer:
        return str(answer.read().decode()).splitlines()


def test_a_hit(upstream: Upstream, start: Start, caplog: pytest.LogCaptureFixture) -> None:
    first = upstream.create()
    second = upstream.branch("main", {"README.md": "second\n", "big": "line\n" * 50_000}, first)
    bench = start()
    caplog.set_level(logging.INFO, "agent_gitmirror")
    signed = ticket.sign(SIGNING_KEY, payload())
    found = objects(bench.fetch([second], signed=signed))
    assert sorted(kind for kind, _ in found.values()) == ["blob", "blob", "commit", "tree"]
    assert found[second][0] == "commit"
    assert first not in found
    alone = objects(bench.fetch([second], filtered=gitwire.COMMITS_ONLY))
    assert set(alone) == {second}
    whole = objects(bench.fetch([second], filtered=gitwire.NO_BLOBS, depth=None))
    assert {first, second} <= set(whole)
    assert {kind for kind, _ in whole.values()} == {"commit", "tree"}
    # the name of the repository counts without case, as at GitHub
    assert second in objects(bench.fetch([second], repo="Acme/Widgets"))
    until(lambda: bench.service.metrics.value("gitmirror_serves_running") == 0, "the end of the answers")
    lines = metrics(bench)
    assert f'gitmirror_requests_total{{repo="{REPO}",result="hit"}} 4' in lines
    assert f'gitmirror_serve_seconds_count{{repo="{REPO}"}} 4' in lines
    assert "gitmirror_serves_running 0" in lines
    text = caplog.text
    assert "request route=fetch repo=acme/widgets status=200 result=hit" in text
    assert signed not in text


def test_a_client_of_http_1_0(head_of_one: str, start: Start) -> None:
    """A proxy in front may speak HTTP/1.0: the answer then ends with the connection."""
    bench = start()
    body = gitwire.fetch_request([head_of_one], depth=1)
    signed = ticket.sign(SIGNING_KEY, payload())
    lines = [
        f"POST /{REPO}.git/git-upload-pack HTTP/1.0",
        f"Authorization: Bearer {signed}",
        "Git-Protocol: version=2",
        "Content-Type: application/x-git-upload-pack-request",
        f"Content-Length: {len(body)}",
    ]
    with socket.create_connection(("127.0.0.1", bench.service.main.server_port), timeout=30) as raw:
        raw.sendall("\r\n".join([*lines, "", ""]).encode() + body)
        answer = b"".join(iter(lambda: raw.recv(65536), b""))
    given, _, rest = answer.partition(b"\r\n\r\n")
    assert b"Transfer-Encoding" not in given
    kind = {"Content-Type": "application/x-git-upload-pack-result"}
    assert head_of_one in objects(Answer(int(given.split()[1]), rest, kind))


def test_a_missing_commit_is_fetched_once(upstream: Upstream, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    first = upstream.create()
    bench = start(fields={"miss_fetch_seconds": 30})
    late = upstream.commit({"README.md": "late\n"}, first)  # on no ref, as a commit whose branch moved on
    fetched: list[str] = []
    fetch = store.Store._fetch_commit

    def slow(self: store.Store, repo: str, sha: str, deadline: float) -> bool:
        fetched.append(sha)
        time.sleep(0.5)
        return fetch(self, repo, sha, deadline)

    monkeypatch.setattr(store.Store, "_fetch_commit", slow)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: bench.fetch([late, first]), range(4)))
    assert all({late, first} <= set(objects(answer)) for answer in answers)
    assert fetched == [late]
    assert late in objects(bench.fetch([late]))
    assert fetched == [late]
    count = bench.service.metrics.value
    until(lambda: count("gitmirror_requests_total", repo=REPO, result="fetched") >= 1, "the counted answer")
    assert bench.synced("miss") == 1


def test_a_commit_that_exists_nowhere(head_of_one: str, start: Start, upstream: Upstream) -> None:
    bench = start()
    for _ in range(2):
        answer = bench.fetch([head_of_one, ABSENT])
        assert (answer.status, answer.error) == (404, "commit_missing")
    # the second request found it in the negative cache
    assert bench.synced("miss", result="failed") == 1
    assert f'gitmirror_requests_total{{repo="{REPO}",result="miss"}} 2' in metrics(bench)
    tree = bench.service.git.run(
        [f"--git-dir={upstream.path()}", "rev-parse", f"{head_of_one}^{{tree}}"], timeout=30
    ).out.decode()
    assert bench.fetch([tree.strip()]).error == "commit_missing"
    assert bench.fetch(["2" * 64]).error == "commit_missing"


def test_the_time_of_a_miss_is_bounded(head_of_one: str, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whoever waits for another request's fetch waits no longer than its own time, and with no time left nothing is
    fetched; neither says the commit is absent."""
    bench = start()
    made = bench.service.store
    release = threading.Event()
    monkeypatch.setattr(made, "_fetch_commit", lambda *_args: release.wait(30))
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(made._bring, REPO, ABSENT, time.monotonic() + 30)
        until(lambda: made._flights, "the first request's fetch")
        assert not made._bring(REPO, ABSENT, time.monotonic() + 0.1)
        assert not made._bring(REPO, ABSENT, time.monotonic() - 1)
        release.set()
        assert first.result()
    assert not made._absent


def test_a_ticket_is_asked_for_before_anything_is_said(head_of_one: str, start: Start) -> None:
    """Every refusal of a ticket is the same for a covered repository, a foreign one, and a broken body."""
    bench = start()
    expired = ticket.sign(SIGNING_KEY, payload(life=-60))
    cases: list[tuple[str | None, int, str]] = [
        (None, 401, "ticket_missing"),
        ("no-ticket", 401, "ticket_invalid"),
        (ticket.sign(bytes(32), payload()), 401, "ticket_invalid"),
        (ticket.sign(SIGNING_KEY, payload(life=3600)), 401, "ticket_invalid"),
        (expired, 401, "ticket_expired"),
        (ticket.sign(SIGNING_KEY, payload(repo="acme/third")), 403, "ticket_repo"),
        (ticket.sign(SIGNING_KEY, payload(ticket.SYNC)), 403, "ticket_repo"),
    ]
    body = gitwire.fetch_request([head_of_one], depth=1)
    for signed, status, code in cases:
        answers = [
            bench.upload_pack(sent, repo=repo, signed=signed) for repo in (REPO, "acme/no") for sent in (body, b"")
        ]
        assert {(answer.status, answer.body) for answer in answers} == {(status, b'{"error":"%s"}' % code.encode())}
    basic = {"Authorization": "Basic eA=="}
    assert bench.ask("POST", f"/{REPO}.git/git-upload-pack", body, basic).error == "ticket_missing"
    lines = metrics(bench)
    assert 'gitmirror_tickets_refused_total{reason="ticket_expired"} 4' in lines
    assert f'gitmirror_requests_total{{repo="{REPO}",result="refused"}} 15' in lines
    assert 'gitmirror_requests_total{repo="other",result="refused"} 14' in lines


def test_a_repository_that_is_not_covered(head_of_one: str, start: Start) -> None:
    bench = start()
    answer = bench.fetch([head_of_one], repo="acme/no")
    assert (answer.status, answer.error) == (404, "not_covered")


def test_a_repository_before_its_first_fetch(upstream: Upstream, start: Start) -> None:
    bench = start(synced=False)
    until(lambda: bench.synced("start", result="failed"), "the failed first fetch")
    answer = bench.fetch([ABSENT])
    assert (answer.status, answer.error) == (503, "not_ready")
    health = bench.ask("GET", "/health")
    assert (health.status, health.body) == (503, b'{"status":"stale","repos":1,"stale":1}')
    assert not any("timestamp" in line and "#" not in line for line in metrics(bench))


def test_the_health(head_of_one: str, start: Start) -> None:
    bench = start(synced=False, REPOS=f"{REPO},acme/absent")
    until(lambda: bench.service.store.ready(REPO), "the first fetch")
    health = bench.ask("GET", "/health")
    assert (health.status, health.body) == (200, b'{"status":"ok","repos":2,"stale":1}')


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (gitwire.refs_request(["refs/heads/"]), {}),
        (b"0000", {}),
        (None, {"Git-Protocol": "version=1"}),
        (None, {"Content-Type": "text/plain"}),
        (None, {"Content-Encoding": "gzip"}),
        (None, {"Content-Length": "x"}),
        (None, {"Transfer-Encoding": "chunked"}),
    ],
)
def test_a_request_that_is_no_fetch(
    head_of_one: str, start: Start, body: bytes | None, headers: dict[str, str]
) -> None:
    bench = start()
    answer = bench.upload_pack(body or gitwire.fetch_request([head_of_one]), headers=headers)
    assert (answer.status, answer.error) == (400, "request_invalid")


def test_a_body_that_is_too_large(head_of_one: str, start: Start) -> None:
    """The refusal reaches a client that has sent the whole body before it reads."""
    bench = start()
    answer = bench.upload_pack(b"0" * (server.BODY_BYTES + 1))
    assert (answer.status, answer.error) == (413, "too_large")


def test_other_requests(head_of_one: str, start: Start) -> None:
    bench = start()
    service = f"/{REPO}.git/info/refs?service=git-upload-pack"
    for method, path in [("GET", "/"), ("GET", service), ("POST", "/"), ("PUT", "/health"), ("POST", "/a/..git/x")]:
        answer = bench.ask(method, path)
        assert (answer.status, answer.error) == (404, "not_found")
    figures = f"http://127.0.0.1:{bench.service.figures.server_port}"
    for address, data in ((f"{figures}/health", None), (f"{figures}/metrics", b"")):
        with pytest.raises(HTTPError, match="404") as refused:
            urlopen(address, data)
        refused.value.close()


def raw(bench: Bench, *pieces: bytes, close: bool = False) -> bytes:
    """What the main listener answers to `pieces`, sent as they are."""
    with socket.create_connection(("127.0.0.1", bench.service.main.server_port), timeout=30) as connection:
        for piece in pieces:
            connection.sendall(piece)
        if close:
            connection.shutdown(socket.SHUT_WR)
        return b"".join(iter(lambda: connection.recv(65536), b""))


def test_a_malformed_head_and_a_body_cut_short(head_of_one: str, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = start()
    assert b" 400 " in raw(bench, b"GET /health HTTP/9.9\r\n\r\n").partition(b"\r\n")[0]
    assert raw(bench, b"GET /" + b"x" * 70_000 + b" HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 400")
    signed = ticket.sign(SIGNING_KEY, payload(ticket.SYNC))
    start_line = f"POST /v1/sync HTTP/1.1\r\nAuthorization: Bearer {signed}\r\n"
    assert b"request_invalid" in raw(bench, f"{start_line}Content-Length: 9\r\n\r\n{{".encode(), close=True)
    assert b"request_invalid" in raw(bench, f"{start_line}\r\n".encode())
    monkeypatch.setattr(server, "UNREAD_SECONDS", 0.0)
    assert raw(bench, b"PUT / HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 404")


def test_a_slow_client_times_out(head_of_one: str, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "REQUEST_SECONDS", 2.0)  # room for a busy machine to read the head that did arrive
    monkeypatch.setattr(server, "UNREAD_SECONDS", 1.0)
    bench = start()
    assert raw(bench, b"GET /hea") == b""
    signed = ticket.sign(SIGNING_KEY, payload(ticket.SYNC))
    head = f"POST /v1/sync HTTP/1.1\r\nAuthorization: Bearer {signed}\r\nContent-Length: 9\r\n\r\n"
    assert b"request_timeout" in raw(bench, head.encode())


def test_a_request_has_one_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "REQUEST_SECONDS", -1.0)
    ours, theirs = socket.socketpair()
    with ours, theirs, pytest.raises(TimeoutError):
        server._Request(ours).readinto(bytearray(1))


def test_only_so_many_answers_at_once(head_of_one: str, start: Start) -> None:
    bench = start(MAX_SERVES="1")
    slots = bench.service.main.site.slots
    assert slots.acquire(blocking=False)
    answer = bench.fetch([head_of_one])
    assert (answer.status, answer.error) == (503, "busy")
    slots.release()
    assert bench.fetch([head_of_one]).status == 200


def test_only_so_many_connections_at_once(head_of_one: str, start: Start, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "CONNECTIONS", 1)
    bench = start()
    port = bench.service.main.server_port
    with socket.create_connection(("127.0.0.1", port), timeout=30) as first:
        until(lambda: bench.service.main._open, "the first connection")
        with socket.create_connection(("127.0.0.1", port), timeout=30) as second:
            assert second.recv(1) == b""
        first.sendall(b"GET /health HTTP/1.1\r\n\r\n")
        assert first.recv(65536).startswith(b"HTTP/1.1 200")


def test_the_stop_ends_open_connections(head_of_one: str, start: Start) -> None:
    bench = start()
    main = bench.service.main
    with socket.create_connection(("127.0.0.1", main.server_port), timeout=30) as waiting:
        until(lambda: main._open, "the connection")
        spare = Server(("127.0.0.1", 0), MainHandler, main.site)
        spare.start()
        with socket.create_connection(("127.0.0.1", spare.server_port), timeout=30) as other:
            until(lambda: spare._open, "the connection")
            spare.stop()
            assert other.recv(1) == b""
        ours, theirs = socket.socketpair()
        with ours, theirs:
            spare.finish_request(ours, ("127.0.0.1", 1))  # accepted while the listener stopped: not answered
        waiting.sendall(b"GET /health HTTP/1.1\r\n\r\n")
        assert waiting.recv(65536).startswith(b"HTTP/1.1 200")


def broken(command: str, tmp_path: Path) -> str:
    """A program that runs instead of `git`."""
    path = tmp_path / "broken"
    path.write_text(f"#!/bin/sh\n{command}\n", "utf-8")
    path.chmod(0o755)
    return str(path)


def test_an_upload_pack_that_fails(
    head_of_one: str, start: Start, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a byte of an answer the client gets `internal`; after the first byte the answer just ends early."""
    bench = start()
    monkeypatch.setattr(bench.service.store, "ensure", lambda *_args: "hit")
    monkeypatch.setattr(bench.service.git, "command", [broken("exit 3", tmp_path)])
    answer = bench.fetch([head_of_one])
    assert (answer.status, answer.error) == (500, "internal")
    monkeypatch.setattr(bench.service.git, "command", [broken("echo begun; exit 3", tmp_path)])
    with pytest.raises(Exception, match=r"IncompleteRead|bytes read"):
        bench.fetch([head_of_one])
    until(
        lambda: bench.service.metrics.value("gitmirror_requests_total", repo=REPO, result="error") == 2,
        "both failures",
    )


def test_objects_that_cannot_be_read(
    head_of_one: str, start: Start, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, "agent_gitmirror")
    bench = start()
    monkeypatch.setattr(bench.service.git, "run", lambda *_args, **_more: Done(128, b"", b"fatal: \xffbroken\n"))
    assert bench.fetch([head_of_one]).error == "internal"

    def failing(*_args: Any, **_more: Any) -> None:
        raise RuntimeError("a defect")

    monkeypatch.setattr(bench.service.store, "ensure", failing)
    assert bench.fetch([head_of_one]).error == "internal"
    until(lambda: "failed: RuntimeError" in caplog.text, "the log line")
    assert "ended: OSError" in caplog.text


def test_the_site_reads_the_clock_it_is_given(head_of_one: str, start: Start) -> None:
    """The age of a repository against the upstream, which an alarm watches."""
    bench = start()
    service = bench.service
    assert service.store.maintain(REPO)
    ended = service.store.last_sync(REPO)
    assert ended is not None
    parts = (service.settings, service.git, service.store, service.scheduler, service.metrics)
    later = Site(*parts, clock=lambda: ended + 901)
    lines = later.figures().splitlines()
    age = next(line for line in lines if line.startswith("gitmirror_repo_age_seconds{"))
    assert float(age.split()[1]) == pytest.approx(901, abs=0.01)
    assert {"gitmirror_up 1", "# TYPE gitmirror_serve_seconds summary"} <= set(lines)
    for name in ("gitmirror_disk_free_bytes ", "gitmirror_maintenance_last_timestamp_seconds{"):
        assert any(line.startswith(name) for line in lines)
    assert later.health() == (503, {"status": "stale", "repos": 1, "stale": 1})
