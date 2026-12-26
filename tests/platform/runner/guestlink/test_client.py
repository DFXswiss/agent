"""U-RUN-guestlink client: the control protocol of 03-api.md section 7.1 over a real Unix socket (GST-01 guest), and
the request shapes and failure classes of every call (httpx mock transport for the endpoints later packages add to
the guest)."""

from __future__ import annotations

import asyncio
import json
import ssl
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_guest import profiler
from agent_guest.schema import SchemaSet
from agent_runner import bulkio, httpshare
from agent_runner.guestlink import client as client_module
from agent_runner.guestlink.client import FOLDER_KEY_HEADER, GuestClient, Health, JournalPage
from agent_runner.guestlink.errors import (
    GuestError,
    GuestProtocolError,
    GuestRefused,
    GuestUnauthorized,
    GuestUnreachable,
)

from .conftest import BOOT_ID, Guest

VM = "vm-0a1b2c3d"
ORG = "01930001-0000-7000-8000-000000000001"
WG = "01930002-0000-7000-8000-000000000002"
RULE = {"download_dir": ".browser/downloads", "image_placeholder": "-"}
"""An `exclude` as the runner passes it on (the guest checks its form)."""
SESSION = "01a1ee56-5e00-7003-8f1b-340691d99f03"
PREPARED = (
    b'{"workspace_max_bytes":5,"transcript_max_bytes":6,"trees":[{"dir":"repos/o/r","files":'
    b'{"a":"1111111111111111111111111111111111111111"},"format":"sha1"}]}'
)
"""An export request body as `contexts.offload.export_body` builds it (ADR-072 addendum 2026-12-12)."""


def run(coro: Any) -> Any:
    return asyncio.run(coro)


async def discard(_data: bytes) -> None:
    return None


def collector(chunks: list[bytes]) -> Callable[[bytes], Awaitable[None]]:
    """An awaitable `write` (HOT-49) that keeps the chunks."""

    async def write(data: bytes) -> None:
        chunks.append(data)

    return write


# -- real guest -------------------------------------------------------------------------------------------------


def test_health_and_assign(guest: Guest) -> None:
    async def body() -> Any:
        async with GuestClient(guest.socket, guest.token) as client:
            before = await client.health()
            await client.assign(VM, ORG, WG)
            await client.assign(VM, ORG, WG)  # the same assignment again is accepted
            with pytest.raises(GuestRefused) as refused:
                await client.assign(VM, ORG, "01930002-0000-7000-8000-000000000003")
            return before, await client.health(timeout=10), refused.value

    before, after, refused = run(body())
    assert before == Health(state="unassigned", guest_version=before.guest_version, claude_version="2.1.330",
                            landlock_abi=4, boot_id=BOOT_ID, org_id=None, wg_id=None, sessions=())  # fmt: skip
    assert (after.state, after.org_id, after.wg_id) == ("assigned", ORG, WG)
    assert (refused.code, refused.name, refused.status, refused.error) == (
        "guest_refused",
        "assign",
        409,
        "already_assigned",
    )


def test_many_clients_build_no_tls_context_and_share_the_socket_transport(
    guest: Guest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-63: a client per call built a TLS context with the whole CA bundle (2 ms, 700 KiB) and a connection pool;
    the runner grew by 14 MB/s. Now the clients of one socket share its transport and the process's one context; a
    closed client leaves the shared transport working for the others, also while they run."""
    built: list[object] = []
    real = ssl.create_default_context

    def counting(*args: Any, **kwargs: Any) -> ssl.SSLContext:
        built.append(args or kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(ssl, "create_default_context", counting)
    monkeypatch.setattr(httpshare, "_contexts", {})
    monkeypatch.setattr(httpshare, "_guests", OrderedDict())

    async def body() -> Any:
        clients = [GuestClient(guest.socket, guest.token) for _ in range(300)]
        clients += [GuestClient(f"{guest.socket}.{n}", guest.token) for n in range(3)]
        first, second = clients[0], clients[1]
        transports = {id(client._client._transport.inner) for client in clients[:300]}  # type: ignore[attr-defined]
        running = asyncio.ensure_future(second.journal(0, wait=1))
        await first.aclose()
        health = await second.health()
        await running
        for client in clients[1:]:
            await client.aclose()
        async with GuestClient(guest.socket, guest.token) as again:
            return transports, health, await again.health()

    transports, health, again = run(body())
    assert len(built) == 1  # the process's one context, built at the first client
    assert len(transports) == 1
    assert len(httpshare._guests) == 4
    assert health.boot_id == again.boot_id == BOOT_ID


def test_a_transport_handed_in_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: pytest.fail("TLS context built"))
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(401)

    async def body() -> None:
        async with GuestClient("/nonexistent.sock", "tok", transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(GuestUnauthorized):
                await client.health()

    run(body())
    assert seen == ["/v1/health"]


def test_wrong_token_and_missing_socket(guest: Guest) -> None:
    async def body() -> Any:
        async with GuestClient(guest.socket, "wrong") as client:
            with pytest.raises(GuestUnauthorized) as unauthorized:
                await client.health()
        async with GuestClient(guest.socket + ".none", guest.token) as client:
            with pytest.raises(GuestUnreachable) as unreachable:
                await client.health()
        return unauthorized.value, unreachable.value

    unauthorized, unreachable = run(body())
    assert (unauthorized.code, unauthorized.status) == ("guest_unauthorized", 401)
    assert (unreachable.code, unreachable.name, unreachable.status) == ("guest_unreachable", "health", None)
    # The token is never part of an error.
    assert guest.token not in str(unauthorized) + str(unreachable)


def test_journal_long_poll_and_ack(guest: Guest) -> None:
    for code in ("gateway_route", "recorder_failed", "scanner_failed"):
        guest.context.journal.append("guest.error", {"code": code})

    async def body() -> Any:
        async with GuestClient(guest.socket, guest.token) as client:
            page = await client.journal(0, limit=2, wait=0)
            await client.ack(page.records[-1].seq)
            rest = await client.journal(page.records[-1].seq, wait=99)
            with pytest.raises(GuestRefused) as beyond:
                await client.ack(rest.head + 5)
            waiter = asyncio.ensure_future(client.journal(rest.head, wait=5))
            await asyncio.sleep(0.2)
            guest.context.journal.append("guest.error", {"code": "pending_expired"})
            late = await asyncio.wait_for(waiter, 10)
            return page, rest, beyond.value, late

    page, rest, beyond, late = run(body())
    assert isinstance(page, JournalPage)
    assert [r.body["code"] for r in page.records] == ["gateway_route", "recorder_failed"]
    assert page.records[0].kind == "guest.error"
    assert page.records[0].session_id is None
    assert page.head == 3
    assert [r.body["code"] for r in rest.records] == ["scanner_failed"]
    assert beyond.error == "state_conflict"
    assert [r.body["code"] for r in late.records] == ["pending_expired"]


def test_pending_and_prompts_of_unknown_ids(guest: Guest) -> None:
    async def body() -> Any:
        async with GuestClient(guest.socket, guest.token) as client:
            with pytest.raises(GuestRefused) as pending:
                await client.answer_pending(
                    "0193aaaa-0000-7000-8000-000000000001",
                    {"status": "error", "error": {"error": "timeout", "message": "Timed out."}},
                )
            with pytest.raises(GuestRefused) as prompt:
                await client.register_prompt(SESSION, "0193aaaa-0000-7000-8000-000000000002", "hello")
            return pending.value.error, prompt.value.error

    assert run(body()) == ("not_found", "not_found")


# -- mock transport ---------------------------------------------------------------------------------------------


def mock(handler: Callable[[httpx.Request], httpx.Response]) -> GuestClient:
    return GuestClient("/nonexistent.sock", "tok", transport=httpx.MockTransport(handler))


def recorder(response: httpx.Response | None = None) -> tuple[list[httpx.Request], GuestClient]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response or httpx.Response(200, json={})

    return seen, mock(handler)


def test_a_purge_names_its_task() -> None:
    """ADR-776: `purge` sends the task the runner wipes, with the control call's timeout; no other action names a
    task."""
    seen, client = recorder()
    task = "01930004-0000-7000-8000-0000000000aa"

    async def body() -> None:
        async with client:
            await client.control(SESSION, "purge", task_id=task)
            await client.control(SESSION, "purge")
            with pytest.raises(GuestProtocolError):
                await client.control(SESSION, "stop", task_id=task)

    run(body())
    assert [json.loads(r.content) for r in seen] == [{"action": "purge", "task_id": task}, {"action": "purge"}]
    assert seen[0].extensions["timeout"]["read"] == client_module.DEFAULT_TIMEOUT_S


def test_session_endpoints_send_the_documented_requests() -> None:
    seen, client = recorder()

    async def body() -> None:
        async with client:
            assert await client.create_session({"session_id": SESSION}) == {}
            await client.put_credential(SESSION, {"auth_header": "x-api-key"})
            await client.register_prompt(SESSION, "p1", "text")
            await client.control(SESSION, "suspend")
            await client.register_prompt(SESSION, "p2", "more", "agent.dfx.swiss instruction from: x")
            await client.ping(SESSION, {"ping_id": "q", "kind": "whiteboard.entry"})
            await client.answer_pending("pend-1", {"status": "error", "error": {}})
            assert await client.metrics() == {}

    run(body())
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/v1/sessions"),
        ("PUT", f"/v1/sessions/{SESSION}/credential"),
        ("POST", f"/v1/sessions/{SESSION}/prompts"),
        ("POST", f"/v1/sessions/{SESSION}/control"),
        ("POST", f"/v1/sessions/{SESSION}/prompts"),
        ("POST", f"/v1/sessions/{SESSION}/pings"),
        ("POST", "/v1/pending/pend-1/answer"),
        ("GET", "/v1/metrics"),
    ]
    assert all(r.headers["Authorization"] == "Bearer tok" for r in seen)
    assert json.loads(seen[2].content) == {"prompt_id": "p1", "text": "text"}
    assert json.loads(seen[3].content) == {"action": "suspend"}
    # the sender line goes with the registration only when there is one (ADR-083 section 1)
    speaker = "agent.dfx.swiss instruction from: x"
    assert json.loads(seen[4].content) == {"prompt_id": "p2", "text": "more", "speaker": speaker}


def test_a_profile_waits_for_its_duration() -> None:
    """05-runner.md section 5.6: `POST /v1/profile`, read limit = duration (default 30 s) + margin; a dump none."""
    seen, client = recorder()

    async def body() -> None:
        async with client:
            await client.profile({"process": "control", "mode": "record", "seconds": 200})
            await client.profile({"process": "control", "mode": "record"})
            await client.profile({"process": "server", "mode": "dump"})

    run(body())
    assert [(r.method, r.url.path) for r in seen] == [("POST", "/v1/profile")] * 3
    assert json.loads(seen[2].content) == {"process": "server", "mode": "dump"}
    margin = client_module.PROFILE_MARGIN_S
    reads = [r.extensions["timeout"]["read"] for r in seen]
    assert reads == [200 + margin, profiler.DEFAULT_SECONDS + margin, margin]
    assert margin == profiler.GRACE_SECONDS + 30


def test_orchestrator_endpoints_send_the_documented_requests() -> None:
    """05-runner.md section 17.3 (KOR-57): keys, handover and the answer of a relay record."""
    seen, client = recorder()

    async def body() -> None:
        async with client:
            assert await client.orchestrator_keys(SESSION, {"hub_url": "https://hub.example"}) == {}
            await client.orchestrator_handover(SESSION, {"pairing_id": "p"})
            await client.orchestrator_end(SESSION, "p")
            await client.answer_relay("pend-2", {"error": "refused"})
            with pytest.raises(GuestProtocolError):
                await client.answer_relay("../x", {})
            # ADR-320 section 4: the state of the claimed orchestrator out of one VM and into another
            assert await client.orchestrator_export(SESSION) == {}
            await client.orchestrator_import(SESSION, {"pairing_id": "p", "files": {}})

    run(body())
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", f"/v1/sessions/{SESSION}/orchestrator/keys"),
        ("POST", f"/v1/sessions/{SESSION}/orchestrator/handover"),
        ("POST", f"/v1/sessions/{SESSION}/orchestrator/end"),
        ("POST", "/v1/relay/pend-2/answer"),
        ("POST", f"/v1/sessions/{SESSION}/orchestrator/export"),
        ("POST", f"/v1/sessions/{SESSION}/orchestrator/import"),
    ]
    assert json.loads(seen[0].content) == {"hub_url": "https://hub.example"}
    assert json.loads(seen[2].content) == {"pairing_id": "p"}
    assert json.loads(seen[3].content) == {"error": "refused"}
    assert json.loads(seen[4].content) == {}
    assert json.loads(seen[5].content) == {"pairing_id": "p", "files": {}}


def test_handover_endpoints_send_the_documented_requests() -> None:
    """03-api.md section 7.1 (ADR-538 section 4b, guest change `ADR-538-P4-transfer`): the executor of an operation,
    its `params` item and its sealed result; the operation ID is a checked path segment."""
    seen, client = recorder()
    operation = "01a27f01-0000-7000-8000-000000000002"
    request = {"executor": operation, "seq": 3, "kem": "k" * 43, "type": "github.commit"}

    async def body() -> None:
        async with client:
            await client.handover_executor(SESSION, operation, request)
            assert await client.handover_params(SESSION, operation, {"repo": "o/r"}) == {}
            assert await client.handover_result(SESSION, operation, "c2VhbGVk") == {}
            with pytest.raises(GuestProtocolError):
                await client.handover_result(SESSION, "../x", "c2VhbGVk")

    run(body())
    path = f"/v1/sessions/{SESSION}/handover/{operation}"
    assert [(r.method, r.url.path) for r in seen] == [
        ("PUT", path),
        ("POST", f"{path}/params"),
        ("POST", f"{path}/result"),
    ]
    assert [json.loads(r.content) for r in seen] == [request, {"params": {"repo": "o/r"}}, {"sealed": "c2VhbGVk"}]


def test_files_import_and_export() -> None:
    manifest = "a" * 64
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/import"):
            return httpx.Response(200, json={"files": 1, "bytes": 3})
        return httpx.Response(200, content=b"tar-bytes", headers={"X-Manifest-Sha256": manifest})

    async def body() -> Any:
        chunks: list[bytes] = []
        async with mock(handler) as client:
            imported = await client.import_files(SESSION, "work", b"abc", replace=True)
            got = await client.export_files(SESSION, "work", collector(chunks), paths=["a.txt"], head=4096)
            await client.export_files(SESSION, "out", collector(chunks))
            await client.export_files(SESSION, ".", collector(chunks), known=["0" * 32])
            await client.export_files(SESSION, ".", collector(chunks), exclude=RULE)
        return imported, got, b"".join(chunks)

    imported, got, data = run(body())
    assert imported == {"files": 1, "bytes": 3}
    assert got == manifest
    assert data == b"tar-bytes" * 4
    assert json.loads(seen[4].content) == {"dir": ".", "exclude": RULE}  # an export into the hub's storage
    assert json.loads(seen[3].content) == {"dir": ".", "known": ["0" * 32]}
    assert seen[0].url.params["dir"] == "work"
    assert seen[0].url.params["replace"] == "true"
    assert seen[0].headers["Content-Type"] == "application/x-tar"
    assert seen[0].content == b"abc"
    assert json.loads(seen[1].content) == {"dir": "work", "paths": ["a.txt"], "head": 4096}
    assert json.loads(seen[2].content) == {"dir": "out"}


def test_files_import_streams_with_its_length() -> None:
    # The guest takes no chunked body: a streamed import carries Content-Length and is sent piece by piece (A-27).
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"files": 1, "bytes": 6})

    async def pieces() -> Any:
        for piece in (b"ab", b"cd", b"ef"):
            yield piece

    async def body() -> Any:
        async with mock(handler) as client:
            imported = await client.import_files(SESSION, "work", pieces(), size=6)
            with pytest.raises(ValueError, match="size"):
                await client.import_files(SESSION, "work", pieces())
            with pytest.raises(ValueError, match="size"):
                await client.import_files(SESSION, "work", pieces(), size=-1)
        return imported

    assert run(body()) == {"files": 1, "bytes": 6}
    assert seen[0].headers["Content-Length"] == "6"
    assert "Transfer-Encoding" not in seen[0].headers
    assert seen[0].content == b"abcdef"
    assert len(seen) == 1


def test_streams_into_a_guest_go_piece_by_piece_in_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2026-12-26: the transfers of all sessions share what a pass of the loop takes (`bulkio.turn`), files and contexts.
    turns: list[int] = []

    async def turn(size: int) -> None:
        turns.append(size)

    monkeypatch.setattr(bulkio, "turn", turn)
    large = bytes(bulkio.TURN_BYTES + 1)

    async def pieces() -> Any:
        yield large

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.content == large
        return httpx.Response(200, json={"files": 1, "bytes": len(large)})

    async def body() -> None:
        async with mock(handler) as client:
            await client.import_files(SESSION, "work", pieces(), size=len(large))
            assert turns == [bulkio.TURN_BYTES, 1]
            await client.stage_context(SESSION, pieces(), len(large))

    run(body())
    assert turns == [bulkio.TURN_BYTES, 1] * 2


def test_export_failures() -> None:
    async def body(response: httpx.Response | Exception) -> Any:
        def handler(_request: httpx.Request) -> httpx.Response:
            if isinstance(response, Exception):
                raise response
            return response

        async with mock(handler) as client:
            with pytest.raises(GuestError) as caught:
                await client.export_files(SESSION, "work", discard)
            return caught.value

    refused = run(body(httpx.Response(404, json={"error": "not_found"})))
    assert isinstance(refused, GuestRefused)
    assert refused.error == "not_found"
    assert isinstance(run(body(httpx.Response(200, content=b"x"))), GuestProtocolError)
    assert isinstance(run(body(httpx.ConnectError("refused"))), GuestUnreachable)


def test_files_fetch_hands_over_the_link_and_answers_the_body_as_it_came(monkeypatch: pytest.MonkeyPatch) -> None:
    """ML-06 (`GUEST-FILES-FETCH`): the body names the directory, the link and the object format; the answer comes back
    unparsed (the checkout parses it in the pool), bounded by `FETCH_ANSWER_MAX_BYTES`; refusals keep their cause."""
    seen: list[httpx.Request] = []
    answers = [
        httpx.Response(200, content=b'{"files": 0}'),
        httpx.Response(503, json={"error": "unavailable", "detail": {"cause": "fetch_failed"}}),
        httpx.Response(200, content=b"x" * 11),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answers.pop(0)

    link = "https://codeload.github.com/o/r/legacy.tar.gz/" + "a" * 40

    async def body() -> Any:
        async with mock(handler) as client:
            raw = await client.fetch_files(SESSION, "repos/o/r", link, "sha1")
            with pytest.raises(GuestRefused) as refused:
                await client.fetch_files(SESSION, "repos/o/r", link, "sha1")
            monkeypatch.setattr(client_module, "FETCH_ANSWER_MAX_BYTES", 10)
            with pytest.raises(GuestProtocolError):
                await client.fetch_files(SESSION, "repos/o/r", link, "sha1")
            with pytest.raises(GuestProtocolError):
                await client.fetch_files("..", "repos/o/r", link, "sha1")
        return raw, refused.value

    raw, refused = run(body())
    assert raw == b'{"files": 0}'
    assert (refused.error, refused.cause) == ("unavailable", "fetch_failed")
    assert len(seen) == 3
    assert seen[0].url.path == f"/v1/sessions/{SESSION}/files/fetch"
    assert json.loads(seen[0].content) == {"dir": "repos/o/r", "url": link, "object_format": "sha1"}
    assert isinstance(run(fetch_unreachable()), GuestUnreachable)


async def fetch_unreachable() -> GuestError:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async with mock(handler) as client:
        with pytest.raises(GuestError) as caught:
            await client.fetch_files(SESSION, "repos/o/r", "https://codeload.github.com/x", "sha1")
        return caught.value


def test_error_bodies_and_bad_answers() -> None:
    cases: list[tuple[httpx.Response, type[Exception], str | None]] = [
        (httpx.Response(500, content=b"not json"), GuestRefused, "unknown"),
        (httpx.Response(400, json=["list"]), GuestRefused, "unknown"),
        (httpx.Response(400, json={"error": "Bad Code!"}), GuestRefused, "unknown"),
        (httpx.Response(503, json={"error": "unavailable"}), GuestRefused, "unavailable"),
        (httpx.Response(200, content=b"<html>"), GuestProtocolError, None),
        (httpx.Response(200, json=[1]), GuestProtocolError, None),
    ]
    for response, kind, error in cases:
        _, client = recorder(response)

        async def body(client: GuestClient = client, kind: type[Exception] = kind) -> Exception:
            async with client:
                with pytest.raises(kind) as caught:
                    await client.metrics()
                return caught.value

        caught = run(body())
        assert getattr(caught, "error", None) == error


def test_a_schema_refusal_keeps_the_fields_it_names() -> None:
    """A `400 request_invalid` names the failing fields of the request (`detail.pointers`); the refusal keeps them."""
    cases: list[tuple[httpx.Response, tuple[str, ...]]] = [
        (
            httpx.Response(400, json={"error": "request_invalid", "detail": {"pointers": ["/restore/note", 7]}}),
            ("/restore/note",),
        ),
        (httpx.Response(400, json={"error": "request_invalid", "detail": "x"}), ()),
        (httpx.Response(400, json={"error": "request_invalid"}), ()),
        (httpx.Response(500, content=b"not json"), ()),
    ]
    for response, pointers in cases:
        _, client = recorder(response)

        async def body(client: GuestClient = client) -> GuestRefused:
            async with client:
                with pytest.raises(GuestRefused) as caught:
                    await client.create_session({"session_id": SESSION})
                return caught.value

        assert run(body()).pointers == pointers


def test_a_refusal_keeps_the_cause_the_guest_names() -> None:
    """`detail.cause` (a failed context export names why it failed); an older guest sends none, and anything that is
    no code is left out."""
    cases: list[tuple[httpx.Response, str | None]] = [
        (httpx.Response(503, json={"error": "unavailable", "detail": {"cause": "enospc"}}), "enospc"),
        (httpx.Response(503, json={"error": "unavailable", "detail": {"cause": "No space"}}), None),
        (httpx.Response(503, json={"error": "unavailable"}), None),
    ]
    for response, cause in cases:
        _, client = recorder(response)

        async def body(client: GuestClient = client) -> GuestRefused:
            async with client:
                with pytest.raises(GuestRefused) as caught:
                    await client.create_session({"session_id": SESSION})
                return caught.value

        assert run(body()).cause == cause


def test_timeout_is_unreachable() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    async def body() -> Any:
        async with mock(handler) as client:
            with pytest.raises(GuestUnreachable) as caught:
                await client.journal(0)
            return caught.value.name

    assert run(body()) == "journal"


@pytest.mark.parametrize(
    "body",
    [
        {
            "state": "odd",
            "guest_version": "1",
            "claude_version": "1",
            "boot_id": "b",
            "landlock_abi": 4,
            "sessions": [],
        },
        {
            "state": "assigned",
            "guest_version": 1,
            "claude_version": "1",
            "boot_id": "b",
            "landlock_abi": 4,
            "sessions": [],
        },
        {
            "state": "assigned",
            "guest_version": "1",
            "claude_version": "1",
            "boot_id": "b",
            "landlock_abi": 4,
            "sessions": [],
            "wg_id": 5,
        },
        {
            "state": "assigned",
            "guest_version": "1",
            "claude_version": "1",
            "boot_id": "b",
            "landlock_abi": True,
            "sessions": [],
        },
        {"state": "assigned", "guest_version": "1", "claude_version": "1", "boot_id": "b", "landlock_abi": 4},
        {
            "state": "assigned",
            "guest_version": "1",
            "claude_version": "1",
            "boot_id": "b",
            "landlock_abi": 4,
            "sessions": ["x"],
        },
        {
            "state": "assigned",
            "guest_version": "1",
            "claude_version": "1",
            "boot_id": "b",
            "landlock_abi": 4,
            "sessions": [{"session_id": "s", "state": 1}],
        },
    ],
)
def test_invalid_health(body: dict[str, Any]) -> None:
    with pytest.raises(GuestProtocolError):
        Health.parse(body)


def test_health_with_sessions() -> None:
    health = Health.parse(
        {
            "state": "assigned",
            "guest_version": "1",
            "claude_version": "2",
            "boot_id": "b",
            "landlock_abi": 4,
            "org_id": ORG,
            "wg_id": WG,
            "sessions": [{"session_id": SESSION, "state": "working"}],
        }
    )
    assert health.sessions[0].session_id == SESSION
    assert health.sessions[0].state == "working"


@pytest.mark.parametrize(
    "answer",
    [
        {"records": {}, "head": 0},
        {"records": [], "head": "0"},
        {"records": ["x"], "head": 1},
        {"records": [{"seq": "1", "ts": "t", "session_id": None, "kind": "k", "body": {}}], "head": 1},
        {"records": [{"seq": 1, "ts": 1, "session_id": None, "kind": "k", "body": {}}], "head": 1},
        {"records": [{"seq": 1, "ts": "t", "session_id": 1, "kind": "k", "body": {}}], "head": 1},
        {"records": [{"seq": 1, "ts": "t", "session_id": None, "kind": 1, "body": {}}], "head": 1},
        {"records": [{"seq": 1, "ts": "t", "session_id": None, "kind": "k", "body": []}], "head": 1},
    ],
)
def test_invalid_journal_answers(answer: dict[str, Any]) -> None:
    _, client = recorder(httpx.Response(200, json=answer))

    async def body() -> None:
        async with client:
            with pytest.raises(GuestProtocolError):
                await client.journal(0)

    run(body())


def test_journal_parameters() -> None:
    seen, client = recorder(httpx.Response(200, json={"records": [], "head": 0}))

    async def body() -> None:
        async with client:
            await client.journal(7, limit=50, wait=-3)
            await client.journal(7)

    run(body())
    assert dict(seen[0].url.params) == {"after": "7", "limit": "50", "wait": "0"}
    assert dict(seen[1].url.params) == {"after": "7", "limit": "200", "wait": "25"}


def test_ids_and_actions_are_checked_before_sending() -> None:
    seen, client = recorder()

    async def body() -> None:
        async with client:
            for call in (
                client.put_credential("../x", {}),
                client.register_prompt("a/b", "p", "t"),
                client.control(SESSION, "kill"),
                client.control("", "stop"),
                client.ping("x y", {}),
                client.import_files("..", "d", b""),
                client.export_files("?", "d", discard),
                client.answer_pending("a/../b", {}),
            ):
                with pytest.raises(GuestProtocolError):
                    await call

    run(body())
    assert seen == []


def test_context_export_and_stage() -> None:
    # KOR-33: the context archive streams out to `write`; a stage streams in with its length
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/context/export"):
            return httpx.Response(200, content=b"tar-bytes", headers={"Content-Type": "application/x-tar"})
        return httpx.Response(200, json={"files": 2, "bytes": 4})

    async def pieces() -> Any:
        for piece in (b"ab", b"cd"):
            yield piece

    chunks: list[bytes] = []

    async def body() -> Any:
        async with mock(handler) as client:
            await client.export_context(
                SESSION, collector(chunks), workspace_max_bytes=5, transcript_max_bytes=6, exclude=RULE
            )
            staged = await client.stage_context(SESSION, pieces(), 4)
            # ADR-072 addendum 2026-12-12: a guest with CONTEXT-NO-WORKSPACE gets the repositories' trees, in a body
            # built once in a worker process and sent as these bytes (no second encode, no copy on the loop); the
            # body carries the rule itself, so `exclude` beside it is not added again
            await client.export_context(
                SESSION, collector([]), workspace_max_bytes=5, transcript_max_bytes=6, exclude=RULE, body=PREPARED
            )
            return staged

    assert run(body()) == {"files": 2, "bytes": 4}
    assert b"".join(chunks) == b"tar-bytes"
    assert seen[0].url.path == f"/v1/sessions/{SESSION}/context/export"
    assert json.loads(seen[0].content) == {"workspace_max_bytes": 5, "transcript_max_bytes": 6, "exclude": RULE}
    assert seen[1].url.path == f"/v1/contexts/{SESSION}/stage"
    assert seen[1].headers["Content-Length"] == "4"
    assert seen[1].content == b"abcd"
    assert seen[2].content == PREPARED  # the very bytes, as JSON
    assert seen[2].headers["Content-Type"] == "application/json"


def test_a_stage_names_the_folder_key_in_a_header_only() -> None:
    """ADR-776 section 4: the session's folder key goes in a header (`FOLDER_KEY_HEADER`), never in the path."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"files": 1, "bytes": 2})

    async def pieces() -> Any:
        yield b"ab"

    async def body() -> Any:
        async with mock(handler) as client:
            await client.stage_context(SESSION, pieces(), 2)
            return await client.stage_context(SESSION, pieces(), 2, folder_key="k" * 86)

    assert run(body()) == {"files": 1, "bytes": 2}
    assert FOLDER_KEY_HEADER not in seen[0].headers
    assert seen[1].headers[FOLDER_KEY_HEADER] == "k" * 86
    assert "k" * 86 not in str(seen[1].url)


def test_context_export_failures() -> None:
    seen_bodies: list[Any] = []

    async def body(response: httpx.Response | Exception) -> Any:
        def handler(_request: httpx.Request) -> httpx.Response:
            seen_bodies.append(json.loads(_request.content))
            if isinstance(response, Exception):
                raise response
            return response

        async with mock(handler) as client:
            with pytest.raises(GuestError) as caught:
                # a guest of an older golden gets no rule: the body has no `exclude`
                await client.export_context(SESSION, discard, workspace_max_bytes=0, transcript_max_bytes=1)
            return caught.value

    refused = run(body(httpx.Response(413, json={"error": "size_exceeded"})))
    assert isinstance(refused, GuestRefused)
    assert refused.error == "size_exceeded"
    assert isinstance(run(body(httpx.ConnectError("refused"))), GuestUnreachable)
    assert seen_bodies == [{"workspace_max_bytes": 0, "transcript_max_bytes": 1}] * 2


def test_monitor_endpoints_send_the_documented_requests() -> None:
    """ADR-940 P2: a check's file and a monitor's run, whose read limit is its time limit and the margin."""
    seen, client = recorder()

    async def body() -> None:
        async with client:
            assert await client.monitor_check(SESSION, "monitor/check.py") == {}
            assert await client.monitor_run(SESSION, {"run_id": "r"}, 60) == {}

    run(body())
    assert [(r.method, r.url.path, json.loads(r.content)) for r in seen] == [
        ("POST", f"/v1/sessions/{SESSION}/monitor/check", {"path": "monitor/check.py"}),
        ("POST", f"/v1/sessions/{SESSION}/monitor/run", {"run_id": "r"}),
    ]
    assert seen[1].extensions["timeout"]["read"] == 60 + client_module.MONITOR_MARGIN_S


def test_a_prompt_registered_first_names_it_and_no_other_does() -> None:
    """ADR-1088 section 6: the hub's priority-1 order goes to the guest with `first`; every other prompt without it, so
    an older guest refuses only the order (`400 request_invalid`), never a prompt of a person."""
    seen, client = recorder()

    async def body() -> None:
        async with client:
            await client.register_prompt(SESSION, "p1", "fix", "agent.dfx.swiss instruction from: x", first=True)
            await client.register_prompt(SESSION, "p2", "plain", first=False)

    run(body())
    speaker = "agent.dfx.swiss instruction from: x"
    assert json.loads(seen[0].content) == {"prompt_id": "p1", "text": "fix", "speaker": speaker, "first": True}
    assert json.loads(seen[1].content) == {"prompt_id": "p2", "text": "plain"}


def test_a_prompt_registered_with_a_turn_names_it_and_no_other_does() -> None:
    """#2335 (Review 1 of #2335 at 5706a02, finding 5): the hub's continuation of an early stop goes to the guest with
    its `turn`; a prompt without one sends no field, so an older guest never sees it."""
    seen, client = recorder()

    async def body() -> None:
        async with client:
            await client.register_prompt(SESSION, "p1", "Go on.", "agent.dfx.swiss instruction from: x", turn=3)
            await client.register_prompt(SESSION, "p2", "plain", turn=None)

    run(body())
    speaker = "agent.dfx.swiss instruction from: x"
    assert json.loads(seen[0].content) == {"prompt_id": "p1", "text": "Go on.", "speaker": speaker, "turn": 3}
    assert json.loads(seen[1].content) == {"prompt_id": "p2", "text": "plain"}


def test_a_registration_again_names_its_mark_and_no_other_does() -> None:
    """Review 1 of #2335 at 820195a, finding 1: the runner's registration again of a continuation goes to the guest
    with its `turn` and `again`; a registration without the mark sends no `again` field. Both bodies are requests of
    the guest's contract (`guest/session-prompts.request.json`)."""
    seen, client = recorder()
    again = "01a1ee56-5e00-7005-8f1b-340691d99f05"
    plain = "01a1ee56-5e00-7005-8f1b-340691d99f06"

    async def body() -> None:
        async with client:
            await client.register_prompt(SESSION, again, "Go on.", turn=3, again=True)
            await client.register_prompt(SESSION, plain, "Go on.", turn=3)

    run(body())
    sent = [json.loads(request.content) for request in seen]
    assert sent == [
        {"prompt_id": again, "text": "Go on.", "turn": 3, "again": True},
        {"prompt_id": plain, "text": "Go on.", "turn": 3},
    ]
    schemas = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
    assert [schemas.errors("guest/session-prompts.request.json", request) for request in sent] == [[], []]
