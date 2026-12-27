"""HOT-63: the runner's HTTP clients share one TLS context and a guest socket's transport, and what a call sent and got
goes with its last use; httpcore finds sniffio."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import gc
import importlib.util
import tempfile
import time
import tomllib
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import certifi
import httpx
import pytest

from agent_runner import bulkio, httpshare
from agent_runner.dfxdebug import client as dfxdebug_client
from agent_runner.dfxdebug.access import SignIn
from agent_runner.github import a38, access, ops, pull_text, watch
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.guestlink.client import GuestClient
from agent_runner.loki import executors as loki
from agent_runner.operations import pipeline, records
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orchestrator.journal import Relay, forward
from agent_runner.quota import reader
from agent_runner.sync.http import HubTransportError

ROOT = Path(__file__).resolve().parents[3]


def test_one_tls_context_per_trust_setting_and_certificate_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpshare, "_contexts", {})
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    plain, trusted = httpshare.tls_context(trust_env=False), httpshare.tls_context()
    assert plain is httpshare.tls_context(trust_env=False)
    assert trusted is httpshare.tls_context()
    assert plain is not trusted
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    other = httpshare.tls_context()
    assert other is not trusted
    assert other is httpshare.tls_context()
    assert httpshare.tls_context(trust_env=False) is plain  # without trust_env the variables do not count
    assert len(httpshare._contexts) == 3


def test_guest_transports_are_shared_per_socket_and_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(httpshare, "_guests", OrderedDict())
    monkeypatch.setattr(httpshare, "GUEST_TRANSPORTS", 2)
    a = httpshare.guest_transport("/run/a.sock")
    b = httpshare.guest_transport("/run/b.sock")
    assert a is not httpshare.guest_transport("/run/a.sock")  # a fresh wrapper ...
    assert a.inner is httpshare.guest_transport("/run/a.sock").inner  # ... around the one transport; a is newest
    httpshare.guest_transport("/run/c.sock")  # the least recently used (b) goes
    assert list(httpshare._guests) == ["/run/a.sock", "/run/c.sock"]
    assert httpshare.guest_transport("/run/b.sock").inner is not b.inner


def test_the_clients_made_per_call_pass_the_shared_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """A client per call that leaves out `verify=` builds a TLS context with the CA bundle again (HOT-63): every such
    client of the runner hands httpx the process's context."""
    seen: list[object] = []
    real = httpx.AsyncClient.__init__

    def init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        seen.append(kwargs.get("verify"))
        real(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", init)
    refused = httpx.MockTransport(lambda _request: httpx.Response(403, stream=httpx.ByteStream(b"{}")))
    monkeypatch.setattr(dfxdebug_client, "transport", refused)
    env: Any = SimpleNamespace(transport=refused, timeout=5.0, hub_url="https://hub.example", line=lambda _text: None)
    relay = Relay(pending_id="p1", method="GET", target="/v1/health", headers={}, body=b"")
    sign_in = SignIn(record_id="r", owner_id="o", api_url="https://api.example", address="a", signature="s")

    async def body() -> None:
        await reader.default_client().aclose()
        await GitHubClient(
            api_url="https://api.example", web_url="https://example", token=None, wall=time.time, sleep=asyncio.sleep,
            gate=RateGate(),
        ).aclose()  # fmt: skip
        assert (await forward(env, relay))["status"] == 403
        with pytest.raises(dfxdebug_client.Refused):
            await dfxdebug_client.query(sign_in, {})

    asyncio.run(body())
    plain, trusted = httpshare.tls_context(trust_env=False), httpshare.tls_context()
    assert seen == [plain, plain, plain, trusted]


def test_sniffio_is_installed_with_the_runner() -> None:
    """httpcore imports sniffio on every request; without it the import is attempted again each time (HOT-63)."""
    assert importlib.util.find_spec("sniffio") is not None
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert any(item.startswith("sniffio") for item in project["dependencies"])  # every install of the runner
    package = ROOT / "scripts" / "macos-package"
    assert "sniffio>=1.3" in (package / "requirements.in").read_text(encoding="utf-8").splitlines()
    assert "sniffio==" in (package / "requirements.lock").read_text(encoding="utf-8")


CALLS = 20
"""How often a test repeats a call: one kept call of them is seen."""


def kept() -> int:
    """How many requests and answers of httpx the process holds."""
    return sum(isinstance(item, httpx.Request | httpx.Response) for item in gc.get_objects())


@contextlib.contextmanager
def nothing_kept() -> Iterator[None]:
    """Without a garbage collection the block leaves no request and no answer: a runner of many long-lived objects goes
    hours without a full one, and the bodies it would free wait for it (HOT-63)."""
    gc.collect()
    gc.disable()
    try:
        before = kept()
        yield
        assert kept() == before
    finally:
        gc.enable()


class Body(httpx.AsyncByteStream, httpx.SyncByteStream):
    """An answer's body in two pieces; `fails` breaks it off between them, `hangs` never sends the second."""

    def __init__(self, *, fails: bool = False, hangs: bool = False) -> None:
        self.fails, self.hangs = fails, hangs

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self:
            yield piece
            if self.hangs:
                await asyncio.Event().wait()

    def __iter__(self) -> Iterator[bytes]:
        yield b'{"message":'
        if self.fails:
            raise httpx.ReadError("broken off")
        yield b'"x"}'


def answer(request: httpx.Request) -> httpx.Response:
    """The answer the path of `request` asks for."""
    path = request.url.path
    status = {"/refused": 422, "/repos/o/closed": 403}.get(path, 200)
    headers = {"x-github-sso": "required"} if status == 403 else {}  # the runner answers it with a next step of its own
    return httpx.Response(status, headers=headers, stream=Body(fails=path == "/broken", hangs=path == "/hangs"))


def stream_of(response: httpx.Response) -> httpx.AsyncByteStream:
    assert isinstance(response.stream, httpx.AsyncByteStream)
    return response.stream


async def read_whole(client: httpx.AsyncClient) -> None:
    assert (await client.post("https://x.example/", content=b"sent")).json() == {"message": "x"}


async def read_in_pieces(client: httpx.AsyncClient) -> None:
    async with client.stream("POST", "https://x.example/", content=b"sent") as response:
        assert b"".join([piece async for piece in response.aiter_bytes()]) == b'{"message":"x"}'
    assert [piece async for piece in stream_of(response)] == []  # it let its stream go


async def left_early(client: httpx.AsyncClient) -> None:
    async with client.stream("GET", "https://x.example/") as response:
        assert response.status_code == 200


async def broken_off(client: httpx.AsyncClient) -> None:
    with contextlib.suppress(httpx.ReadError):
        await client.post("https://x.example/broken", content=b"sent")
        raise AssertionError("the broken answer passed")


async def cancelled(client: httpx.AsyncClient) -> None:
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(0.001):
            await client.get("https://x.example/hangs")
        raise AssertionError("the hanging answer passed")


@pytest.mark.parametrize("call", [read_whole, read_in_pieces, left_early, broken_off, cancelled])
def test_a_call_leaves_neither_its_request_nor_its_answer(call: Callable[[httpx.AsyncClient], Awaitable[None]]) -> None:
    async def body() -> None:
        async with httpshare.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await call(client)  # what the first call builds once
            await asyncio.sleep(0.01)  # the loop closes the generators of an answer left early, here and below
            with nothing_kept():
                for _ in range(CALLS):
                    await call(client)
                await asyncio.sleep(0.01)

    asyncio.run(body())


def test_httpx_itself_keeps_them() -> None:
    """Why the runner has its own clients: once this fails, httpx has no cycle any more and they can go."""

    async def body() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            with pytest.raises(AssertionError), nothing_kept():
                await read_whole(client)

    asyncio.run(body())


def test_a_call_of_a_thread_leaves_neither_its_request_nor_its_answer() -> None:
    def calls(client: httpx.Client) -> None:
        assert client.post("https://x.example/", content=b"sent").json() == {"message": "x"}
        with client.stream("GET", "https://x.example/") as response:
            assert b"".join(response.iter_bytes()) == b'{"message":"x"}'
        assert isinstance(response.stream, httpx.SyncByteStream)
        assert list(response.stream) == []  # it let its stream go
        with contextlib.suppress(httpx.ReadError):
            client.get("https://x.example/broken")
            raise AssertionError("the broken answer passed")

    with httpshare.Client(transport=httpx.MockTransport(answer)) as client:
        calls(client)
        with nothing_kept():
            for _ in range(CALLS):
                calls(client)


@pytest.mark.parametrize("path", ["/", "/refused", "/broken"])
def test_a_github_call_leaves_nothing_also_when_it_is_refused(path: str) -> None:
    """The failure's traceback holds the frame that raised it: a name of the failure in that frame keeps both bodies."""

    async def call(client: GitHubClient) -> None:
        with contextlib.suppress(GitHubError):
            await client.request("POST", path, body={"content": "sent"})

    async def body() -> None:
        client = GitHubClient(
            api_url="https://api.example", web_url="https://example", token="t", wall=time.time, sleep=asyncio.sleep,
            gate=RateGate(), transport=httpx.MockTransport(answer),
        )  # fmt: skip
        await call(client)
        with nothing_kept():
            for _ in range(CALLS):
                await call(client)
        await client.aclose()

    asyncio.run(body())


@pytest.mark.parametrize("download", ["location", "download"])
def test_a_refused_github_download_leaves_nothing(download: str) -> None:
    async def call(client: GitHubClient) -> None:
        with contextlib.suppress(GitHubError):
            if download == "location":
                await client.location("/refused")
            else:
                await client.download("/refused", lambda _piece: None, max_bytes=100)
            raise AssertionError("the refusal passed")

    async def body() -> None:
        client = GitHubClient(
            api_url="https://api.example", web_url="https://example", token="t", wall=time.time, sleep=asyncio.sleep,
            gate=RateGate(), transport=httpx.MockTransport(answer),
        )  # fmt: skip
        await call(client)
        with nothing_kept():
            for _ in range(CALLS):
                await call(client)
        await client.aclose()

    asyncio.run(body())


@pytest.mark.parametrize("path", ["/refused", "/repos/o/closed"])
def test_a_refused_operation_leaves_nothing(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The executor's own failure keeps GitHub's as its context, with the frames that hold both bodies: a name of it in
    the frame of the executor or of the pipeline that called it would keep them all."""
    client = GitHubClient(
        api_url="https://api.example", web_url="https://example", token="t", wall=time.time, sleep=asyncio.sleep,
        gate=RateGate(), transport=httpx.MockTransport(answer),
    )  # fmt: skip

    @contextlib.asynccontextmanager
    async def opened(*_args: object) -> AsyncIterator[GitHubClient]:
        yield client

    async def write(_ctx: object, github: GitHubClient) -> dict[str, Any]:
        await github.request("POST", path, body={"content": "sent"})
        raise AssertionError("the refusal passed")

    async def stored(*_args: object, **_fields: object) -> None: ...

    monkeypatch.setattr(ops, "data_client", opened)
    monkeypatch.setattr(records, "update", stored)
    context = SimpleNamespace(log=SimpleNamespace(write=lambda _line: None))
    env = SimpleNamespace(context=context, transaction=contextlib.nullcontext)
    op: Any = SimpleNamespace(id="o1", type="github.comment", session_id="s1", params={"repo": "o/closed"}, checked={})
    owner: Any = SimpleNamespace(env=env, line=lambda _line: None)
    session: Any = SimpleNamespace(id="s1")
    run = ops.executor(write)

    async def call() -> None:
        result, failure = await pipeline.Pipeline._attempts(owner, op, session, run)
        assert result is None
        assert failure is not None
        assert not failure.retryable

    async def body() -> None:
        await call()
        with nothing_kept():
            for _ in range(CALLS):
                await call()
        await client.aclose()

    asyncio.run(body())


def test_a_refused_read_of_a_precheck_leaves_nothing() -> None:
    async def call(client: GitHubClient) -> None:
        with contextlib.suppress(CheckFailed):
            await access.repository(client, "o/closed")
            raise AssertionError("the refusal passed")

    async def body() -> None:
        client = GitHubClient(
            api_url="https://api.example", web_url="https://example", token="t", wall=time.time, sleep=asyncio.sleep,
            gate=RateGate(), transport=httpx.MockTransport(answer),
        )  # fmt: skip
        await call(client)
        with nothing_kept():
            for _ in range(CALLS):
                await call(client)
        await client.aclose()

    asyncio.run(body())


def test_a_log_query_answered_after_an_unreached_hub_leaves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loki, "ASK_SECONDS", 0)
    asked = 0

    async def request(*_args: object) -> dict[str, Any]:
        nonlocal asked
        asked += 1
        sent = httpx.Request("POST", "https://hub.example/")
        if asked % 2:
            raise HubTransportError(f"{sent.method} broken off")
        return {"outcome": "ok"}

    async def body() -> None:
        sync = SimpleNamespace(client=SimpleNamespace(request=request))
        with nothing_kept():
            for _ in range(CALLS):
                assert await loki._asked_again(sync, {}) == {"outcome": "ok"}
        assert asked == 2 * CALLS

    asyncio.run(body())


@pytest.mark.parametrize("path", ["/refused", "/broken"])
def test_a_refused_read_of_a_rule_leaves_nothing(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    reads = 0

    async def read(client: GitHubClient, _repo: str, _ref: str) -> tuple[Any, str]:
        nonlocal reads
        reads += 1
        await asyncio.sleep(0)  # the other rounds start and wait for this read
        await client.request("GET", path)
        raise AssertionError("the refusal passed")

    monkeypatch.setattr(pull_text, "rule_with_digest", read)
    kept: Any = SimpleNamespace(rules={}, rules_asked=set())

    async def call(client: GitHubClient) -> None:
        before = reads
        rounds = [watch._rule_of(kept, client, "o/r", "develop", "tip") for _ in range(3)]
        kinds = {type(answer) for answer in await asyncio.gather(*rounds, return_exceptions=True)}
        assert kinds == {GitHubError}
        assert reads == before + 1  # one round read, two waited
        await asyncio.sleep(0.001)  # the loop ends the futures of the rounds

    async def body() -> None:
        client = GitHubClient(
            api_url="https://api.example", web_url="https://example", token="t", wall=time.time, sleep=asyncio.sleep,
            gate=RateGate(), transport=httpx.MockTransport(answer),
        )  # fmt: skip
        await call(client)
        with nothing_kept():
            for _ in range(CALLS):
                await call(client)
        await client.aclose()

    asyncio.run(body())


def test_a_failed_read_of_the_guard_leaves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard's code runs in a thread and gets GitHub's failure as `Transient`, whose failure is raised again."""
    monkeypatch.setattr(a38, "check_comment", lambda api, **_named: api.request("GET", "/broken"))
    ctx: Any = SimpleNamespace(operation=SimpleNamespace(id="o1", created_at=datetime.now(UTC)))

    async def call(client: GitHubClient) -> None:
        with contextlib.suppress(GitHubError):
            await a38.check(ctx, client, "o/r", 1, "text")
            raise AssertionError("the failure passed")

    async def body() -> None:
        client = GitHubClient(
            api_url="https://api.example", web_url="https://example", token="t", wall=time.time, sleep=asyncio.sleep,
            gate=RateGate(), transport=httpx.MockTransport(answer),
        )  # fmt: skip
        client.bot_id = 1
        await call(client)
        await asyncio.sleep(0.01)  # the thread lets its last work go, here and below
        with nothing_kept():
            for _ in range(CALLS):
                await call(client)
            await asyncio.sleep(0.01)
        await client.aclose()

    asyncio.run(body())


def test_a_failed_file_work_leaves_nothing() -> None:
    def work(_sent: httpx.Request) -> None:
        raise OSError("disk full")

    async def call() -> None:
        with contextlib.suppress(OSError):
            await bulkio.run(work, httpx.Request("POST", "https://x.example/", content=b"sent"))
            raise AssertionError("the failure passed")

    async def body() -> None:
        await call()
        await asyncio.sleep(0.01)  # the thread lets its last work go, here and below
        with nothing_kept():
            for _ in range(CALLS):
                await call()
            await asyncio.sleep(0.01)

    asyncio.run(body())


def may_be(value: ast.expr | None) -> set[str]:
    """The names whose object `value` may be itself."""
    if isinstance(value, ast.IfExp):
        return may_be(value.body) | may_be(value.orelse)
    if isinstance(value, ast.BoolOp):
        return {name for part in value.values for name in may_be(part)}
    return {value.id} if isinstance(value, ast.Name) else set()


def kept_names(source: str) -> list[int]:
    """The lines of `source` that keep a failure in the function's frame: they raise one the function named by an
    assignment, or give the one of an `except` clause a second name or a future, and no `finally` around a `raise`
    drops the name; or they raise a failure another one still holds. The name of an `except` clause Python drops
    itself."""
    found: list[int] = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        nodes = list(ast.walk(function))
        named = {
            name.id
            for node in nodes
            if isinstance(node, ast.Assign | ast.AnnAssign | ast.NamedExpr)
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            for name in ast.walk(target)
            if isinstance(name, ast.Name)
        }
        dropped = {
            (inner, target.id)
            for node in nodes
            if isinstance(node, ast.Try)
            for last in node.finalbody
            if isinstance(last, ast.Delete)
            for target in last.targets
            if isinstance(target, ast.Name)
            for statement in node.body
            for inner in ast.walk(statement)
        }
        found += [
            node.lineno
            for node in nodes
            if isinstance(node, ast.Raise)
            and isinstance(node.exc, ast.Name)
            and node.exc.id in named
            and (node, node.exc.id) not in dropped
        ]
        gone = {name for _, name in dropped}
        for handler in nodes:
            if not isinstance(handler, ast.ExceptHandler) or handler.name is None:
                continue
            for node in ast.walk(handler):
                holders: list[ast.expr] = []
                if isinstance(node, ast.Assign) and handler.name in may_be(node.value):
                    holders = node.targets
                elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and handler.name in may_be(node.value):
                    holders = [node.target]
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    given = node.func.attr == "set_exception" and handler.name in may_be(node.args[0])
                    holders = [node.func.value] if given else []
                found += [item.lineno for item in holders if isinstance(item, ast.Name) and item.id not in gone]
                if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Attribute):
                    found += [node.lineno] if may_be(node.exc.value) == {handler.name} else []
    return found


@pytest.mark.parametrize(
    "package",
    [
        *("cfpages", "ci", "credentials", "dfxdebug", "github", "loki", "mail"),
        *("operations", "prompts", "runplace", "telegram", "vaultuse", "vm"),
    ],
)
def test_no_module_that_calls_out_keeps_the_name_of_a_failure(package: str) -> None:
    kept_one = "def f():\n    code, e = 1, E()\n    raise e\n"
    typed = "def f():\n    e: E = E()\n    raise e\n"
    inline = "def f():\n    if e := g():\n        raise e\n"
    saved = "def f():\n    try:\n        g()\n    except E as e:\n        last = e\n"
    chosen = saved.replace("last = e", "last = e if e.x else E()")
    given = saved.replace("last = e", "future.set_exception(e)")
    inner = saved.replace("last = e", "raise e.error from None")
    dropped = "def f():\n    e = E()\n    try:\n        raise e\n    finally:\n        del e\n"
    caught = "def f():\n    try:\n        g()\n    except E as e:\n        raise e\n"
    assert [kept_names(source) for source in (kept_one, typed, inline)] == [[3], [3], [3]]
    assert [kept_names(source) for source in (saved, chosen, given, inner)] == [[5], [5], [5], [5]]
    assert [kept_names(source) for source in (dropped, caught)] == [[], []]
    folder = ROOT / "src" / "agent_runner" / package
    found = {
        f"{path.relative_to(folder)}:{line}"
        for path in folder.rglob("*.py")
        for line in kept_names(path.read_text(encoding="utf-8"))
    }
    assert found == set(), "`try: raise <name>` with `finally: del <name>`: its traceback holds the frame (HOT-63)"


def test_a_guest_call_leaves_nothing_over_its_socket() -> None:
    """A push into a work VM names the known files of the workspace (1 MiB for 30,000), a journal page is as large as
    its records: 128 sessions poll theirs all the time."""
    page = b'{"records": [], "head": 0}'

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(page) + page)
        await writer.drain()
        writer.close()

    async def body(path: str) -> None:
        async with await asyncio.start_unix_server(serve, path):
            for count in (1, CALLS):  # the first call builds the transport of the socket
                with nothing_kept() if count > 1 else contextlib.nullcontext():
                    for _ in range(count):
                        async with GuestClient(path, "t") as guest:
                            await guest.journal(0)

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:  # short: a socket's path has at most 104 bytes on macOS
        asyncio.run(body(f"{directory}/guest.sock"))


def own_clients(source: str) -> list[int]:
    """The lines of `source` that take a client or a call of httpx itself; naming its type is no use."""
    tree = ast.parse(source)
    types: set[ast.AST] = set()
    for node in ast.walk(tree):
        named = [getattr(node, "annotation", None), getattr(node, "returns", None)]
        named += [node.slice] if isinstance(node, ast.Subscript) else []
        types.update(part for item in named if item is not None for part in ast.walk(item))
    used = {"AsyncClient", "Client", "delete", "get", "head", "options", "patch", "post", "put", "request", "stream"}
    return [
        node.lineno
        for node in ast.walk(tree)
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "httpx"
            and node.attr in used
            and node not in types
        )
        or (isinstance(node, ast.ImportFrom) and node.module == "httpx")
    ]


def test_no_module_of_the_runner_uses_httpx_s_own_client() -> None:
    assert own_clients("import httpx\ndef f(c: httpx.Client) -> httpx.Client: ...\nF = list[httpx.Client]\n") == []
    assert own_clients("import httpx\nhttpx.AsyncClient()\ndef f(c=httpx.Client): ...\nhttpx.get('x')\n") == [2, 3, 4]
    assert own_clients("from httpx import Client\n") == [1]
    runner = ROOT / "src" / "agent_runner"
    found = {
        f"{path.relative_to(runner)}:{line}"
        for path in runner.rglob("*.py")
        if path != runner / "httpshare.py"
        for line in own_clients(path.read_text(encoding="utf-8"))
    }
    assert found == set(), "take `AsyncClient` or `Client` of `agent_runner.httpshare`"
