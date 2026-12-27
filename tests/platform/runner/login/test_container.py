"""The login container of the central executor's Linux host (`LOGIN_SANDBOX=container`, `login.container`; ADR-538
section 2, ADR-100 section 3): the container's isolation, the readiness checks that refuse it, the sign-in boundary
of its proxy and its lifecycle - removed on success, failure and cancellation. Synthetic doubles only: a recorded
Docker client and local sockets; no engine, image or provider is reached."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.metadata
import json
import os
import shutil
import socket
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, cast

import pytest

from agent_runner.login import container
from agent_runner.login.sandbox import SandboxError
from agent_runner.vnc.screen import ANSWER_LIMIT, ScreenError

IMAGE = "sha256:" + "ab" * 32
VERSION = "1.99.0"
PUBLIC = "1.1.1.1"
"""A public address (the one the hygiene rule allows); the private ones below are built from their octets, so no
literal of an internal network appears in the repository."""


def ip(*octets: int) -> str:
    return ".".join(str(octet) for octet in octets)


PRIVATE_10 = ip(10, 0, 0, 5)
PRIVATE_10_LITERAL = ip(10, 1, 2, 3)
PRIVATE_192 = ip(192, 168, 1, 2)
DOCKER_BRIDGE = ip(172, 17, 0, 1)
LINK_LOCAL = ip(169, 254, 169, 254)
SHARED = ip(100, 64, 0, 1)
UNIQUE_LOCAL_V6 = "fd" + "00::1"
MAPPED_PRIVATE_V6 = "::ffff:" + ip(10, 0, 0, 1)
URL = "https://claude.ai/oauth/authorize?code=true"
CGROUP = "200000 100000\n2147483648\n512\n"
"""`cpu.max`, `memory.max` and `pids.max` of a container the engine bounded as `LIMITS` asks."""


class FakeDocker:
    """A recorded Docker client: answers by the first word of the call; `run` can start a fake control socket."""

    def __init__(self, **answers: tuple[int, str]) -> None:
        self.calls: list[list[str]] = []
        self.answers = {
            "version": (0, "linux/arm64\n"),
            "info": (0, json.dumps(["name=seccomp,profile=builtin", "name=rootless", "name=cgroupns"])),
            "image": (0, json.dumps({container.LABEL_PLAYWRIGHT: VERSION, container.LABEL_SCREEN: "window"})),
            "ps": (0, ""),
            "run": (0, "c0ffee\n"),
            "inspect": (0, "true\n"),
            "exec": (0, CGROUP),
            "rm": (0, ""),
            **answers,
        }
        self.dialers: list[asyncio.Task[None]] = []
        self.envs: list[dict[str, str]] = []
        """The client environments the calls added (the token of `docker run`)."""
        self.stdins: list[bytes] = []
        """The inputs the calls got (the password of the screen's helper)."""
        self.limits: list[int] = []
        """The bounds of the output the calls named (the answers of the screen's helper)."""
        self.box: Path | None = None
        self.confinement: dict[str, Any] = {}
        """Changes of the container the fake engine reports back (`confined`)."""

    async def __call__(
        self,
        argv: Sequence[str],
        timeout: float,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
        limit: int | None = None,
    ) -> tuple[int, str]:
        self.calls.append(list(argv))
        if limit is not None:
            self.limits.append(limit)
        if stdin is not None:
            self.stdins.append(stdin)
        if env is not None:
            self.envs.append(dict(env))
        if argv[0] == "run":
            source = next(item for item in argv if item.startswith("type=bind,"))
            self.box = Path(source.split("source=", 1)[1].split(",", 1)[0])
        if argv[0] == "inspect" and "{{json .}}" in argv:
            return 0, json.dumps(confined(self.box, **self.confinement))
        return self.answers[argv[0]]

    def words(self) -> list[str]:
        return [call[0] for call in self.calls]


def confined(box: Path | None, **changes: Any) -> dict[str, Any]:
    """`docker inspect` of a container the engine started exactly as `run_argv` asks (with `changes` to HostConfig,
    or `Mounts`/`User` at their places)."""
    host: dict[str, Any] = {
        "Privileged": False,
        "NetworkMode": "none",
        "ReadonlyRootfs": True,
        "CapDrop": ["ALL"],
        "CapAdd": None,
        "SecurityOpt": ["no-new-privileges"],
        "PidMode": "",
        "UTSMode": "",
        "UsernsMode": "",
        "IpcMode": "private",
        "Binds": None,
        "Devices": [],
        "VolumesFrom": None,
        "PortBindings": {},
        "NanoCpus": 2 * 10**9,
        "Memory": 2 * 1024**3,
        "MemorySwap": 2 * 1024**3,
        "PidsLimit": 512,
        "ShmSize": 512 * 1024**2,
        "Tmpfs": {"/tmp": "rw,nosuid,nodev,size=1g"},
    }
    mounts: Any = [{"Type": "bind", "Source": str(box), "Destination": container.MOUNT, "RW": False}]
    user = container.CONTAINER_USER
    for key, value in changes.items():
        if key == "Mounts":
            mounts = value
        elif key == "User":
            user = value
        else:
            host[key] = value
    return {"HostConfig": host, "Mounts": mounts, "Config": {"User": user}}


class Serving(FakeDocker):
    """A fake engine whose `run` starts a container that came up: its two dialers connect into the executor's
    `control.sock`, each joined to the browser server (`_browser_server`), as the image's entrypoint does."""

    async def __call__(
        self,
        argv: Sequence[str],
        timeout: float,
        env: dict[str, str] | None = None,
        stdin: bytes | None = None,
        limit: int | None = None,
    ) -> tuple[int, str]:
        answer = await super().__call__(argv, timeout, env, stdin, limit)
        if argv[0] == "run":
            assert self.box is not None
            path = self.box / container.CONTROL_SOCKET
            self.dialers = [asyncio.ensure_future(_dialer(path)) for _ in range(2)]
        return answer

    def stop(self) -> None:
        for task in self.dialers:
            task.cancel()


async def _dialer(path: Path) -> None:
    """One dialer of the image: connect into the executor's socket, serve that connection, dial again."""
    while True:
        try:
            reader, writer = await asyncio.open_unix_connection(str(path))
        except OSError:
            await asyncio.sleep(0.01)
            continue
        await _browser_server(reader, writer)


async def _browser_server(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """The container's browser server behind `control.sock`: an HTTP answer to the readiness probe, else the bytes
    back (the Playwright connection of `FakeChromium`)."""
    first = await reader.read(1024)
    if not first:
        writer.close()
        return
    if first.startswith(b"GET / HTTP/1.1"):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 7\r\nConnection: close\r\n\r\nRunning")
        await writer.drain()
        writer.close()
        return
    writer.write(first)
    await _echo(reader, writer)


async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(1024):
        writer.write(data)
        await writer.drain()
    writer.close()


class FakePage:
    def __init__(self) -> None:
        self.viewport_size = {"width": 1, "height": 1}


class FakeContext:
    def __init__(self) -> None:
        self.closed = False

    async def new_page(self) -> FakePage:
        return FakePage()

    async def close(self) -> None:
        self.closed = True


class FakeBrowser:
    def __init__(self) -> None:
        self.context = FakeContext()
        self.proxy: object = None
        self.viewport: object = None

    async def new_context(self, proxy: object, viewport: object) -> FakeContext:
        self.proxy = proxy
        self.viewport = viewport
        return self.context


class FakeChromium:
    def __init__(self) -> None:
        self.browser = FakeBrowser()
        self.connected: dict[str, Any] = {}

    async def connect(self, endpoint: str, **options: Any) -> FakeBrowser:
        self.connected = {"endpoint": endpoint, **options}
        # the endpoint is the executor's loopback bridge with the login's path; it carries the request to the server
        address, path = endpoint.removeprefix("ws://").split("/", 1)
        host, port = address.split(":")
        reader, writer = await asyncio.open_connection(host, int(port))
        request = f"GET /{path} HTTP/1.1\r\nping".encode()
        writer.write(request)
        await writer.drain()
        assert await reader.readexactly(len(request)) == request
        writer.close()
        return self.browser


class FakeManager:
    def __init__(self) -> None:
        self.chromium = FakeChromium()
        self.exited = False

    async def __aenter__(self) -> FakeManager:
        return self

    async def __aexit__(self, *args: object) -> None:
        self.exited = True


REAL_ROOTLESS_SOCKET = container.rootless_socket
"""`rootless_socket` itself, before `own_runtime` replaces it for every test."""


@pytest.fixture(autouse=True)
def own_runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A short runtime directory of this account (0700) for each test in place of `/run/user/<uid>`: a box that does
    not fit beside a long `tmp_path` lands here, never in the machine's real runtime or temporary directory, and goes
    with the test."""
    runtime = Path(tempfile.mkdtemp(prefix="rt-"))
    monkeypatch.setattr(container, "rootless_socket", lambda uid=None: runtime / "docker.sock")
    try:
        yield runtime
    finally:
        shutil.rmtree(runtime, ignore_errors=True)


def workdir(tmp_path: Path) -> Path:
    found = tmp_path / "login-req1"
    found.mkdir(mode=0o700)
    return found


def start(docker: FakeDocker, tmp_path: Path, manager: FakeManager | None = None, **options: Any) -> Any:
    lines: list[str] = []

    async def go() -> Any:
        try:
            return await container.start(
                IMAGE,
                "req1",
                workdir(tmp_path),
                URL,
                starter=lambda: manager or FakeManager(),
                timeout=5.0,
                log=lines.append,
                run=docker,
                machine="aarch64",
                version=VERSION,
                **options,
            )
        finally:
            if isinstance(docker, Serving):
                docker.stop()

    return asyncio.run(go()), lines


def test_the_container_has_no_network_no_privilege_and_only_its_own_directory(tmp_path: Path) -> None:
    argv = container.run_argv("agent-login-req1", "req1", IMAGE, tmp_path / "box")
    # its one variable: the login's random path, named only - its value is on no command line
    assert argv.count("--env") == 1
    assert argv[argv.index("--env") + 1] == "LOGIN_TOKEN"
    argv = [word for word in argv if word not in ("--env", "LOGIN_TOKEN")]
    text = " ".join(argv)
    assert argv[0] == "run"
    assert argv[-1] == IMAGE
    for flag in (
        "--network none",
        "--cap-drop ALL",
        "--security-opt no-new-privileges",
        "--read-only",
        "--pull never",
        "--ipc private",
        "--rm",
        f"--user {container.CONTAINER_USER}",
        "--label agent.login=req1",
    ):
        assert flag in text
    assert not container.CONTAINER_USER.startswith("0:")
    assert argv.count("--mount") == 1
    assert f"type=bind,source={tmp_path / 'box'},target=/run/login,readonly" in argv
    for forbidden in ("--privileged", "--volume", "-v", "--env", "-e", "--cap-add", "docker.sock", "--network host"):
        assert forbidden not in argv
        assert forbidden not in text.replace("--network none", "")
    assert "--memory" in argv
    assert "--pids-limit" in argv
    assert "--cpus" in argv


def test_the_socket_paths_fit_a_unix_socket_address() -> None:
    home = Path("/home/runner-account/.local/share/agent-runner/tmp")
    request = "0193002d-0000-7000-8000-000000000042"
    socket_path = container.box_path(home / f"login-{request}", request) / "mount" / container.CONTROL_SOCKET
    assert len(str(socket_path).encode()) < 108
    assert container.box_path(home / "login-a", "a") != container.box_path(home / "login-b", "b")


def test_a_long_working_directory_puts_the_box_where_its_sockets_fit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = Path(tempfile.mkdtemp(prefix="rt-"))  # private to this account, like /run/user/<uid>
    try:
        long = tmp_path / ("x" * 60) / ("y" * 60) / "login-req1"
        box = container.box_path(long, "req1", runtime)
        assert box.parent == runtime
        assert len(str(box / "mount" / container.CONTROL_SOCKET).encode()) <= container.SOCKET_PATH_MAX
        assert container.box_path(tmp_path / ("z" * 120) / "login-req1", "req1", runtime) != box
        runtime.chmod(0o755)  # another account may enter it: not a place for a login's sockets
        elsewhere = container.box_path(long, "req1", runtime)
        assert elsewhere.parent == Path(tempfile.gettempdir())
        assert len(str(elsewhere / "mount" / container.CONTROL_SOCKET).encode()) <= container.SOCKET_PATH_MAX
        # no runtime directory at all: the temporary directory
        assert container.box_path(long, "req1", tmp_path / "missing").parent == Path(tempfile.gettempdir())
        # a link to a private directory is no runtime directory either
        runtime.chmod(0o700)
        link = runtime.parent / (runtime.name + "-link")
        link.symlink_to(runtime, target_is_directory=True)
        try:
            assert container.box_path(long, "req1", runtime).parent == runtime
            assert container.box_path(long, "req1", link).parent == Path(tempfile.gettempdir())
        finally:
            link.unlink()
        # without a runtime named: the directory of the rootless engine's socket
        monkeypatch.setattr(container, "rootless_socket", lambda uid=None: runtime / "docker.sock")
        assert container.box_path(long, "req1").parent == runtime
        # a private runtime directory whose paths do not fit: the temporary directory
        deep = tmp_path / ("r" * 100)
        deep.mkdir(mode=0o700)
        monkeypatch.setattr(container, "rootless_socket", lambda uid=None: deep / "docker.sock")
        assert container.box_path(long, "req1").parent == Path(tempfile.gettempdir())
        # not even the temporary directory fits: refused before anything starts
        far = str(tmp_path / ("t" * 100))
        monkeypatch.setattr(tempfile, "gettempdir", lambda: far)
        with pytest.raises(SandboxError) as caught:
            container.box_path(long, "req1")
        assert caught.value.reason == "box_invalid"
    finally:
        runtime.rmdir()


@pytest.mark.parametrize("request_id", ["", "../x", "a b", "-x", "x" * 65, "a;rm"])
def test_a_request_id_docker_cannot_name_is_refused(request_id: str) -> None:
    with pytest.raises(SandboxError) as caught:
        container.container_name(request_id)
    assert caught.value.reason == "request_invalid"


def test_the_docker_client_reads_no_login_and_talks_only_to_the_rootless_engine(tmp_path: Path) -> None:
    engine = Path("/run/user/1234/docker.sock")
    env = container.docker_env(tmp_path, engine)
    assert env == {
        "PATH": "/usr/bin:/bin",
        "DOCKER_CONFIG": str(tmp_path),
        "DOCKER_HOST": "unix:///run/user/1234/docker.sock",
        "LC_ALL": "C",
    }
    assert REAL_ROOTLESS_SOCKET(1234) == engine
    assert container.DOCKER.startswith("/")


@pytest.mark.parametrize(
    ("account", "reason"),
    [
        (container.Account(0, frozenset({"root"}), ()), "account_root"),
        (container.Account(1000, frozenset({"runner", "docker"}), ()), "account_privileged"),
        (container.Account(1000, frozenset({"runner", "sudo"}), ()), "account_privileged"),
        (container.Account(1000, frozenset({"runner", "wheel"}), ()), "account_privileged"),
        (container.Account(1000, frozenset({"lxd"}), ()), "account_privileged"),
    ],
)
def test_docker_is_refused_to_root_and_privileged_accounts(account: container.Account, reason: str) -> None:
    with pytest.raises(container.DockerError) as caught:
        container.check_account(account)
    assert caught.value.reason == reason


def test_docker_is_refused_while_the_system_engine_is_reachable(tmp_path: Path) -> None:
    reachable = tmp_path / "docker.sock"
    reachable.write_text("", encoding="utf-8")  # a path the account may open, as a reachable system socket would be
    with pytest.raises(container.DockerError) as caught:
        container.check_account(container.Account(1000, frozenset({"runner"}), (str(reachable),)))
    assert caught.value.reason == "rootful_reachable"
    container.check_account(container.Account(1000, frozenset({"runner"}), (str(tmp_path / "absent.sock"),)))


def test_the_rootless_engine_socket_must_be_the_accounts_own(tmp_path: Path) -> None:
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    engine = runtime / "docker.sock"
    uid = os.getuid()
    with pytest.raises(container.DockerError) as caught:
        container.trusted_socket(engine, uid)
    assert caught.value.reason == "engine_missing"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(engine))
    try:
        os.chmod(engine, 0o660)
        container.trusted_socket(engine, uid)
        with pytest.raises(container.DockerError) as caught:
            container.trusted_socket(engine, uid + 1)  # another account's socket
        assert caught.value.reason == "engine_unsafe"
        os.chmod(engine, 0o666)
        with pytest.raises(container.DockerError) as caught:
            container.trusted_socket(engine, uid)
        assert caught.value.reason == "engine_unsafe"
        os.chmod(engine, 0o660)
        os.chmod(runtime, 0o755)
        with pytest.raises(container.DockerError) as caught:
            container.trusted_socket(engine, uid)
        assert caught.value.reason == "engine_unsafe"
    finally:
        server.close()
    plain = runtime / "plain"
    plain.write_text("", encoding="utf-8")
    os.chmod(runtime, 0o700)
    with pytest.raises(container.DockerError) as caught:
        container.trusted_socket(plain, uid)
    assert caught.value.reason == "engine_unsafe"


def test_the_docker_client_checks_the_account_and_engine_before_it_starts_anything(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    # a root-owned program stands for the client; it would leave `marker` if it ever ran
    client = container.Docker(
        tmp_path,
        program="/bin/sh",
        account=lambda: container.Account(0, frozenset(), ()),
        engine=tmp_path / "none.sock",
    )
    with pytest.raises(container.DockerError) as caught:
        asyncio.run(client.call(["-c", f"touch {marker}"]))
    assert caught.value.reason == "account_root"
    client.account = lambda: container.Account(1000, frozenset({"runner"}), ())
    with pytest.raises(container.DockerError) as caught:
        asyncio.run(client.call(["-c", f"touch {marker}"]))
    assert caught.value.reason == "engine_missing"
    assert not marker.exists()


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ({"version": (1, "")}, "docker_unavailable"),
        ({"version": (0, "linux/amd64\n")}, "docker_platform"),
        ({"version": (0, "windows/arm64\n")}, "docker_platform"),
        ({"info": (0, json.dumps(["name=cgroupns"]))}, "docker_seccomp"),
        ({"info": (1, "")}, "docker_seccomp"),
        ({"info": (0, json.dumps(["name=seccomp,profile=builtin"]))}, "docker_not_rootless"),
        ({"image": (1, "")}, "image_missing"),
        ({"image": (0, json.dumps({container.LABEL_PLAYWRIGHT: "1.0.0"}))}, "image_version"),
        # an image built before 2026-12-24 runs a headless browser: the provider repeats its check for humans
        ({"image": (0, json.dumps({container.LABEL_PLAYWRIGHT: VERSION}))}, "image_screen"),
        (
            {"image": (0, json.dumps({container.LABEL_PLAYWRIGHT: VERSION, container.LABEL_SCREEN: "none"}))},
            "image_screen",
        ),
        ({"image": (0, "null")}, "image_version"),
    ],
)
def test_an_engine_or_image_that_cannot_carry_a_login_refuses_before_anything_starts(
    answers: dict[str, tuple[int, str]], reason: str, tmp_path: Path
) -> None:
    docker = FakeDocker(**answers)
    with pytest.raises(SandboxError) as caught:
        start(docker, tmp_path)
    assert caught.value.reason == reason
    assert "run" not in docker.words()
    assert not container.box_path(tmp_path / "login-req1", "req1").exists()


def test_a_docker_client_that_is_missing_or_hangs_refuses(tmp_path: Path) -> None:
    async def missing(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        raise container.DockerError("docker_unavailable")

    with pytest.raises(SandboxError) as caught:
        asyncio.run(container.ready(missing, IMAGE, machine="aarch64", version=VERSION))
    assert caught.value.reason == "docker_unavailable"
    client = container.Docker(tmp_path, program=str(tmp_path / "no-docker"))
    with pytest.raises(container.DockerError):
        asyncio.run(client.call(["version"]))


def test_a_login_gets_its_container_and_the_end_removes_it(tmp_path: Path) -> None:
    docker = Serving()
    manager = FakeManager()
    lines: list[str] = []
    seen: dict[str, object] = {}

    async def go() -> None:
        sandbox = await container.start(
            IMAGE,
            "req1",
            workdir(tmp_path),
            URL,
            starter=lambda: manager,
            timeout=5.0,
            log=lines.append,
            run=docker,
            machine="aarch64",
            version=VERSION,
        )
        seen["sandbox"] = sandbox
        seen["live"] = "agent-login-req1" in container._live
        seen["calls"] = list(docker.calls)
        await sandbox.close()
        docker.stop()

    asyncio.run(go())
    assert isinstance(seen["sandbox"], container.ContainerSandbox)
    assert seen["live"] is True
    docker_calls = seen["calls"]
    assert isinstance(docker_calls, list)
    assert [call[0] for call in docker_calls] == ["version", "info", "image", "ps", "run", "inspect", "exec"]
    run = next(call for call in docker.calls if call[0] == "run")
    assert "agent-login-req1" in run
    assert "--network" in run
    assert run[run.index("--env") + 1] == "LOGIN_TOKEN"
    assert len(docker.envs) == 1  # only `docker run` gets it, through the client's environment
    token = docker.envs[0]["LOGIN_TOKEN"]
    assert len(token) == 32
    assert all(token not in word for call in docker.calls for word in call)
    assert manager.chromium.connected["endpoint"].startswith("ws://127.0.0.1:")
    assert manager.chromium.connected["endpoint"].endswith(f"/{token}")
    assert set(manager.chromium.connected) == {"endpoint", "timeout"}  # the browser's proxy comes from server.js
    assert manager.chromium.browser.proxy == {"server": container.PROXY_IN_CONTAINER}
    assert manager.chromium.browser.viewport == {"width": 1280, "height": 800}  # the window of server.js
    assert "container_started" in lines
    assert docker.calls[-1] == ["rm", "--force", "agent-login-req1"]
    assert manager.exited
    assert manager.chromium.browser.context.closed
    assert "agent-login-req1" not in container._live
    assert not container.box_path(tmp_path / "login-req1", "req1").exists()


class Viewer:
    """The long-lived process of `docker exec ... vnc.sh connect`."""

    def __init__(self) -> None:
        self.stdout = asyncio.StreamReader()
        self.stdin = object()


async def _with_screen(docker: Serving, tmp_path: Path, use: Any, spawn: Any = None) -> None:
    """`use(screen, lines)` while a login's container runs, then its end."""
    lines: list[str] = []
    try:
        sandbox = await container.start(
            IMAGE,
            "req1",
            workdir(tmp_path),
            URL,
            starter=FakeManager,
            timeout=5.0,
            log=lines.append,
            run=docker,
            spawn=spawn,
            machine="aarch64",
            version=VERSION,
        )
        try:
            await use(sandbox.screen, lines)
        finally:
            await sandbox.close()
    finally:
        docker.stop()


def test_a_login_offers_its_screen_through_docker_exec_when_the_image_serves_it(tmp_path: Path) -> None:
    """ADR-106 section 2: the helper of an image with `LABEL_VNC` starts, connects and stops through `docker exec` as
    the container's own user; the password is on no command line. A call or a connection that fails is a failure of the
    screen, never of the login."""
    labels = {container.LABEL_PLAYWRIGHT: VERSION, container.LABEL_SCREEN: "window", container.LABEL_VNC: "x11vnc"}
    docker = Serving(image=(0, json.dumps(labels)))
    spawned: list[list[str]] = []
    helper = ["exec", "--interactive", "agent-login-req1", "/opt/login/vnc.sh"]

    async def spawn(argv: Sequence[str]) -> Any:
        spawned.append(list(argv))
        if len(spawned) > 1:
            raise container.DockerError("docker_unavailable")
        return Viewer()

    async def use(screen: Any, lines: list[str]) -> None:
        assert "container_without_vnc" not in lines
        docker.answers["exec"] = (0, '{"ok":true}\n')
        await screen.start("Ab3dEf7h")
        assert docker.calls[-1] == [*helper, "start"]
        local = await screen.connect()
        assert (local.reader, local.writer) == (local.process.stdout, local.process.stdin)
        with pytest.raises(ConnectionError):
            await screen.connect()
        await screen.stop()
        assert docker.calls[-1] == [*helper, "stop"]
        docker.answers["exec"] = (0, "x" * 50)  # not the helper's closed answer
        with pytest.raises(ScreenError):
            await screen.start("Ab3dEf7h")
        assert docker.limits == [ANSWER_LIMIT] * 3  # every answer of the helper is read up to its bound only

    asyncio.run(_with_screen(docker, tmp_path, use, spawn))
    assert spawned == [[*helper, "connect"]] * 2
    assert docker.stdins == [b"Ab3dEf7h\n"] * 2
    assert all("Ab3dEf7h" not in word for call in docker.calls for word in call)

    async def failing(
        argv: Sequence[str], timeout: float, stdin: bytes | None = None, limit: int | None = None
    ) -> tuple[int, str]:
        raise container.DockerError("docker_timeout")

    with pytest.raises(ScreenError) as caught:
        asyncio.run(container.login_screen(failing, spawn, "agent-login-req1").start("Ab3dEf7h"))
    assert caught.value.reason == "docker_timeout"


def test_a_login_in_an_image_without_the_vnc_server_offers_no_screen(tmp_path: Path) -> None:
    async def use(screen: Any, lines: list[str]) -> None:
        assert screen is None
        assert "container_without_vnc" in lines
        assert "container_started" in lines  # the login goes on, with the picture with clicks

    asyncio.run(_with_screen(Serving(), tmp_path, use))


@pytest.mark.parametrize(
    ("change", "fault"),
    [
        ({"Privileged": True}, "privileged"),
        ({"NetworkMode": "bridge"}, "network"),
        ({"NetworkMode": "host"}, "network"),
        ({"ReadonlyRootfs": False}, "rootfs"),
        ({"CapDrop": None}, "capabilities"),
        ({"CapAdd": ["SYS_ADMIN"]}, "capabilities"),
        ({"SecurityOpt": None}, "no_new_privileges"),
        ({"PidMode": "host"}, "namespaces"),
        ({"UsernsMode": "host"}, "namespaces"),
        ({"IpcMode": "host"}, "namespaces"),
        ({"Binds": ["/var/run/docker.sock:/var/run/docker.sock"]}, "host_access"),
        ({"Devices": [{"PathOnHost": "/dev/kvm"}]}, "host_access"),
        ({"Mounts": []}, "mounts"),
        ({"Mounts": [{"Type": "bind", "Source": "/", "Destination": container.MOUNT}]}, "mounts"),
        ({"Mounts": "writable"}, "mounts"),
        ({"User": "0:0"}, "user"),
        ({"User": ""}, "user"),
        ({"SecurityOpt": ["no-new-privileges", "seccomp=unconfined"]}, "profile_unconfined"),
        ({"SecurityOpt": ["no-new-privileges", "apparmor=unconfined"]}, "profile_unconfined"),
        ({"NanoCpus": 0}, "bounds"),
        ({"Memory": 0}, "bounds"),
        ({"MemorySwap": -1}, "bounds"),
        ({"PidsLimit": None}, "bounds"),
        ({"ShmSize": 67108864}, "bounds"),
        ({"Tmpfs": None}, "bounds"),
        ({"cgroup": "max 100000\nmax\nmax\n"}, "cgroup"),
        ({"cgroup": "100000 100000\n2147483648\n512\n"}, "cgroup"),
        ({"cgroup": ""}, "cgroup"),
    ],
)
def test_a_container_the_engine_did_not_confine_is_removed_before_any_page(
    change: dict[str, Any], fault: str, tmp_path: Path
) -> None:
    docker = Serving()
    if "cgroup" in change:  # the engine recorded the bounds but its cgroup does not hold them
        docker.answers["exec"] = (0, change["cgroup"])
    elif change.get("Mounts") == "writable":
        docker.confinement = {"Mounts": [{"Type": "bind", "Destination": container.MOUNT, "RW": True}]}
    else:
        docker.confinement = change
    manager = FakeManager()
    lines: list[str] = []
    with pytest.raises(SandboxError) as caught:
        asyncio.run(_start_logged(docker, tmp_path, manager, lines))
    assert caught.value.reason == "container_unconfined"
    assert any(line.startswith("container_unconfined faults=") and fault in line for line in lines)
    assert docker.calls[-1] == ["rm", "--force", "agent-login-req1"]
    assert manager.chromium.connected == {}
    assert not container.box_path(tmp_path / "login-req1", "req1").exists()


async def _start_logged(docker: FakeDocker, tmp_path: Path, manager: FakeManager, lines: list[str]) -> Any:
    try:
        return await container.start(
            IMAGE,
            "req1",
            workdir(tmp_path),
            URL,
            starter=lambda: manager,
            timeout=5.0,
            log=lines.append,
            run=docker,
            machine="aarch64",
            version=VERSION,
        )
    finally:
        if isinstance(docker, Serving):
            docker.stop()


def test_the_cgroup_read_back_takes_only_the_shipped_bounds() -> None:
    assert container.cgroup_applied(CGROUP)
    assert container.cgroup_applied("400000 200000\n2147483648\n512\n")  # another period, the same 2 cores
    for text in ("max 100000\n2147483648\n512\n", "200000 100000\nmax\n512\n", "200000 100000\n2147483648\nmax\n"):
        assert not container.cgroup_applied(text)
    assert not container.cgroup_applied("200000 0\n2147483648\n512\n")
    assert not container.cgroup_applied("200000 100000\n2147483648\n")


def test_the_confinement_read_back_names_every_fault(tmp_path: Path) -> None:
    assert container.confinement_faults([confined(tmp_path)], tmp_path) == []
    assert container.confinement_faults([], tmp_path) == ["inspect_invalid"]
    assert container.confinement_faults([None], tmp_path) == ["inspect_invalid"]
    both = container.confinement_faults([confined(tmp_path, Privileged=True, NetworkMode="host")], tmp_path)
    assert both == ["privileged", "network"]


def test_a_docker_client_another_account_may_change_is_refused(tmp_path: Path) -> None:
    program = tmp_path / "docker"
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o777)
    with pytest.raises(container.DockerError) as caught:
        container.trusted_client(str(program))  # writable by every account (and, outside root, not root's)
    assert caught.value.reason == "docker_client_unsafe"
    with pytest.raises(container.DockerError) as caught:
        container.trusted_client(str(tmp_path / "missing"))
    assert caught.value.reason == "docker_unavailable"


def test_ready_waits_for_the_browser_server_not_for_the_listening_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`control.sock` listens from the start, before the container's browser server is bound. Neither the listening
    socket nor a connection that is dropped unanswered (a server still starting) counts: ready is the server's own
    HTTP answer to the probe on a connection the container dialed in."""
    monkeypatch.setattr(container, "READY_POLL_S", 0.01)
    monkeypatch.setattr(container, "PROBE_TIMEOUT_S", 0.05)
    seen: list[str] = []

    async def go() -> None:
        control = container.Control(tmp_path / container.CONTROL_SOCKET)
        await control.start()
        polls: list[int] = []
        served: list[asyncio.Future[None]] = []

        async def running(argv: Sequence[str], timeout: float) -> tuple[int, str]:
            polls.append(1)
            if len(polls) in (3, 4):  # the server accepted but still starts: dropped without an answer
                _, writer = await asyncio.open_unix_connection(str(control.path))
                seen.append("dropped")
                writer.close()
            if len(polls) == 6:  # it listens: the container dials in, joined to it
                reader, writer = await asyncio.open_unix_connection(str(control.path))
                seen.append("answered")
                served.append(asyncio.ensure_future(_browser_server(reader, writer)))
            return 0, "true\n"

        try:
            await container.wait_ready(control, running, "agent-login-req1", timeout=5.0)
            seen.append(f"ready_after_polls={len(polls)}")
        finally:
            await control.close()

    asyncio.run(go())
    assert seen == ["dropped", "dropped", "answered", "ready_after_polls=6"]

    async def never(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        return 0, "true\n"  # running, but its server never comes up: nothing dials in

    async def stuck() -> None:
        control = container.Control(tmp_path / "other.sock")
        await control.start()
        try:
            await container.wait_ready(control, never, "agent-login-req1", timeout=0.3)
        finally:
            await control.close()

    with pytest.raises(SandboxError) as caught:
        asyncio.run(stuck())
    assert caught.value.reason == "container_start"


def test_the_bridge_forwards_only_the_logins_own_path(tmp_path: Path) -> None:
    """Another local account that finds the loopback port reaches nothing without the login's random path."""
    answers: list[bytes] = []

    async def go() -> None:
        control = container.Control(tmp_path / container.CONTROL_SOCKET)
        await control.start()
        dialer = asyncio.ensure_future(_dialer(control.path))
        bridge = container.Bridge(control, "f00d")
        port = await bridge.start()
        try:
            for line in (b"GET / HTTP/1.1\r\n", b"GET /f00e HTTP/1.1\r\n", b"GET /f00d HTTP/1.0\r\n", b"\r\n"):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(line + b"x")
                await writer.drain()
                answers.append(await asyncio.wait_for(reader.read(100), 2.0))
                writer.close()
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET /f00d HTTP/1.1\r\nping")
            await writer.drain()
            answers.append(await asyncio.wait_for(reader.read(100), 2.0))
            writer.close()
        finally:
            dialer.cancel()
            await bridge.close()
            await control.close()

    asyncio.run(go())
    assert answers[:4] == [b"", b"", b"", b""]  # closed unanswered
    assert answers[4].startswith(b"GET /f00d HTTP/1.1\r\n")  # forwarded to the container's server


def test_a_container_that_does_not_start_is_removed(tmp_path: Path) -> None:
    docker = FakeDocker(run=(125, ""))
    with pytest.raises(SandboxError) as caught:
        start(docker, tmp_path)
    assert caught.value.reason == "container_start"
    assert docker.calls[-1] == ["rm", "--force", "agent-login-req1"]
    assert not container.box_path(tmp_path / "login-req1", "req1").exists()
    assert "agent-login-req1" not in container._live


def test_a_container_that_ends_before_it_serves_is_removed(tmp_path: Path) -> None:
    docker = FakeDocker(inspect=(0, "false\n"))
    with pytest.raises(SandboxError) as caught:
        start(docker, tmp_path)
    assert caught.value.reason == "container_start"
    assert docker.calls[-1] == ["rm", "--force", "agent-login-req1"]


def test_a_browser_that_does_not_connect_removes_the_container(tmp_path: Path) -> None:
    class Refusing(FakeManager):
        async def __aenter__(self) -> Refusing:
            raise ConnectionError("version mismatch")

    docker = Serving()
    manager = Refusing()
    with pytest.raises(SandboxError) as caught:
        start(docker, tmp_path, manager)
    assert caught.value.reason == "ConnectionError"
    assert docker.calls[-1] == ["rm", "--force", "agent-login-req1"]
    assert manager.exited


def test_a_cancelled_login_removes_its_container(tmp_path: Path) -> None:
    docker = FakeDocker(inspect=(0, "true\n"))  # running, but its control socket never answers

    async def go() -> None:
        task = asyncio.ensure_future(
            container.start(
                IMAGE,
                "req1",
                workdir(tmp_path),
                URL,
                starter=FakeManager,
                timeout=5.0,
                log=lambda _: None,
                run=docker,
                machine="aarch64",
                version=VERSION,
            )
        )
        while "run" not in docker.words():
            await asyncio.sleep(0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert docker.calls[-1] == ["rm", "--force", "agent-login-req1"]
    assert not container.box_path(tmp_path / "login-req1", "req1").exists()


def test_the_sweep_removes_the_containers_of_a_former_process_only(tmp_path: Path) -> None:
    docker = FakeDocker(ps=(0, "agent-login-old\nagent-login-live\nsomething-else\n"))
    container._live.add("agent-login-live")
    lines: list[str] = []
    try:
        asyncio.run(container.sweep(docker, lines.append))
    finally:
        container._live.discard("agent-login-live")
    assert ["rm", "--force", "agent-login-old"] in docker.calls
    assert ["rm", "--force", "agent-login-live"] not in docker.calls
    assert ["rm", "--force", "something-else"] not in docker.calls
    assert lines == ["container_swept"]


# --- the sign-in boundary ---------------------------------------------------------------------------------------


def proxy_exchange(tmp_path: Path, request: bytes, addresses: list[str], send: bytes = b"") -> tuple[bytes, list[Any]]:
    """One request through the proxy: its answer, and the addresses it opened (to a local echo server)."""
    opened: list[Any] = []

    async def resolve(host: str, port: int) -> list[str]:
        opened.append(("resolved", host))
        return addresses

    async def go() -> bytes:
        echo = await asyncio.start_server(_echo, "127.0.0.1", 0)
        port = echo.sockets[0].getsockname()[1]

        async def opener(address: str, wanted: int) -> Any:
            opened.append((address, wanted))
            return await asyncio.open_connection("127.0.0.1", port)

        proxy = container.Proxy(tmp_path / "proxy.sock", lambda _: None, resolve, opener=opener)
        await proxy.start()
        try:
            reader, writer = await asyncio.open_unix_connection(str(tmp_path / "proxy.sock"))
            writer.write(request + send)
            await writer.drain()
            answer = await asyncio.wait_for(reader.read(4096), 2.0)
            if send and answer.startswith(b"HTTP/1.1 200"):
                answer += await asyncio.wait_for(reader.read(4096), 2.0)
            writer.close()
            return answer
        finally:
            await proxy.close()
            echo.close()

    return asyncio.run(go()), opened


@pytest.mark.parametrize("host", [*sorted(container.SIGNIN_HOSTS), "Claude.AI"])
def test_the_proxy_tunnels_https_of_a_signin_host_to_the_public_address_it_checked(tmp_path: Path, host: str) -> None:
    head = f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode()
    answer, opened = proxy_exchange(tmp_path, head, [PUBLIC], b"hello")
    assert answer == b"HTTP/1.1 200 Connection Established\r\n\r\nhello"
    # resolved once, then the address it checked is opened (no second resolution)
    assert opened == [("resolved", host.lower()), (PUBLIC, 443)]


@pytest.mark.parametrize(
    "host",
    [
        *sorted(container.EMBEDDED_HOSTS),
        "8e51d500fffd.w.hcaptcha.com",
        "imgs.hcaptcha.com",
        "imgs3.hcaptcha.com",
    ],
)
def test_the_proxy_tunnels_the_hosts_the_signin_page_embeds(tmp_path: Path, host: str) -> None:
    """2026-12-24: the provider's sign-in page loads its scripts from `assets-proxy.anthropic.com` and attests the
    request for the sign-in mail with hCaptcha; refused, the page had no scripts and could send no sign-in mail."""
    head = f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode()
    answer, opened = proxy_exchange(tmp_path, head, [PUBLIC], b"hello")
    assert answer == b"HTTP/1.1 200 Connection Established\r\n\r\nhello"
    assert opened == [("resolved", host), (PUBLIC, 443)]


@pytest.mark.parametrize("host", [*sorted(container.EMBEDDED_HOSTS), "8e51d500fffd.w.hcaptcha.com"])
def test_an_embedded_host_is_no_authorize_url(host: str) -> None:
    with pytest.raises(SandboxError) as caught:
        container.signin_url(f"https://{host}/oauth/authorize")
    assert caught.value.reason == "destination_not_allowed"


@pytest.mark.parametrize(
    "host",
    [
        "example.com",
        "www.claude.ai",
        "anthropic.com.example.com",
        "assets-proxy.anthropic.com.example.com",
        "w.hcaptcha.com",
        "8e51d500fffd.w.hcaptcha.com.example.com",
        "x.8e51d500fffd.w.hcaptcha.com",
        "evil.hcaptcha.com",
        "imgs33.hcaptcha.com",
        "hcaptcha.com.example.com",
        "evil-claude.ai",
        "claude.ai.example.com",
        "anthropic.com",
        "api.anthropic.com",
        "mail.google.com",
        "outlook.office365.com",
        "hcaptcha.com",
        "localhost",
        "metadata.google.internal",
        PUBLIC,  # an address literal is no sign-in host, public or not
        "[2001:db8::1]",
    ],
)
def test_the_proxy_refuses_every_other_destination_before_it_resolves(tmp_path: Path, host: str) -> None:
    answer, opened = proxy_exchange(tmp_path, f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode(), [PUBLIC])
    assert answer.startswith(b"HTTP/1.1 403 Forbidden")
    assert opened == []  # not even looked up


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        [PRIVATE_10],
        [PRIVATE_192],
        [DOCKER_BRIDGE],
        [LINK_LOCAL],
        [SHARED],
        ["::1"],
        [UNIQUE_LOCAL_V6],
        [MAPPED_PRIVATE_V6],
        ["64:ff9b::a00:1"],
        ["192.0.2.10"],
        [PUBLIC, PRIVATE_10],
        [],
    ],
)
def test_the_proxy_refuses_a_signin_host_that_resolves_to_an_address_that_is_not_public(
    tmp_path: Path, addresses: list[str]
) -> None:
    answer, opened = proxy_exchange(tmp_path, b"CONNECT claude.ai:443 HTTP/1.1\r\n\r\n", addresses)
    assert answer.startswith(b"HTTP/1.1 403 Forbidden")
    assert opened == [("resolved", "claude.ai")]  # resolved, never opened


@pytest.mark.parametrize(
    ("request_head", "status"),
    [
        (b"CONNECT claude.ai:80 HTTP/1.1\r\n\r\n", b"403"),
        (b"CONNECT claude.ai:22 HTTP/1.1\r\n\r\n", b"403"),
        (b"GET http://claude.ai/ HTTP/1.1\r\n\r\n", b"405"),
        (b"GET https://claude.ai/ HTTP/1.1\r\n\r\n", b"405"),
        (b"CONNECT claude_ai:443 HTTP/1.1\r\n\r\n", b"405"),
        (b"CONNECT [::1]:443 HTTP/1.1\r\n\r\n", b"403"),
        (f"CONNECT {PRIVATE_10_LITERAL}:443 HTTP/1.1\r\n\r\n".encode(), b"403"),
    ],
)
def test_the_proxy_takes_connect_to_port_443_only(tmp_path: Path, request_head: bytes, status: bytes) -> None:
    literal = PRIVATE_10_LITERAL.encode()
    addresses = ["::1"] if b"[::1]" in request_head else [PRIVATE_10_LITERAL] if literal in request_head else [PUBLIC]
    answer, opened = proxy_exchange(tmp_path, request_head, addresses)
    assert answer.startswith(b"HTTP/1.1 " + status)
    assert opened == []


@pytest.mark.parametrize(
    "url",
    [
        "http://claude.ai/oauth/authorize",
        "https://example.com/oauth/authorize",
        "https://claude.ai.example.com/oauth/authorize",
        "https://claude.ai:8443/oauth/authorize",
        "http://127.0.0.1:9/oauth/authorize",
    ],
)
def test_a_login_whose_authorize_url_is_no_signin_destination_gets_no_container(tmp_path: Path, url: str) -> None:
    docker = FakeDocker()

    async def go() -> None:
        await container.start(
            IMAGE,
            "req1",
            workdir(tmp_path),
            url,
            starter=FakeManager,
            timeout=5.0,
            log=lambda _: None,
            run=docker,
            machine="aarch64",
            version=VERSION,
        )

    with pytest.raises(SandboxError) as caught:
        asyncio.run(go())
    assert caught.value.reason == "destination_not_allowed"
    assert docker.calls == []
    container.signin_url("https://claude.ai/oauth/authorize?code=true")
    container.signin_url("https://platform.claude.com/oauth/code/callback")


def test_the_proxy_socket_is_only_in_the_logins_own_directory(tmp_path: Path) -> None:
    async def go() -> int:
        proxy = container.Proxy(tmp_path / "proxy.sock", lambda _: None)
        await proxy.start()
        mode = (tmp_path / "proxy.sock").stat().st_mode & 0o777
        await proxy.close()
        return mode

    assert asyncio.run(go()) == 0o666


def proxy_refusal(tmp_path: Path, proxy: container.Proxy, request: bytes, *, half_close: bool = False) -> bytes:
    """The answer of `proxy` to one `request` (with `half_close` the sender ends after it)."""

    async def go() -> bytes:
        await proxy.start()
        try:
            reader, writer = await asyncio.open_unix_connection(str(proxy.path))
            writer.write(request)
            await writer.drain()
            if half_close:
                writer.write_eof()
            answer = await asyncio.wait_for(reader.read(4096), 2.0)
            writer.close()
            return answer
        finally:
            await proxy.close()

    return asyncio.run(go())


def test_the_proxy_answers_every_failure_and_never_connects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[str] = []
    connect = b"CONNECT claude.ai:443 HTTP/1.1\r\n\r\n"

    async def no_name(host: str, port: int) -> list[str]:
        raise OSError("no such name")

    async def public_name(host: str, port: int) -> list[str]:
        return [PUBLIC]

    async def unreachable(address: str, port: int) -> Any:
        raise OSError("unreachable")

    path = tmp_path / "proxy.sock"
    answer = proxy_refusal(tmp_path, container.Proxy(path, lines.append), b"CONNECT claude.ai:443", half_close=True)
    assert answer.startswith(b"HTTP/1.1 400 Bad Request")
    assert proxy_refusal(tmp_path, container.Proxy(path, lines.append, no_name), connect).startswith(b"HTTP/1.1 502")
    unreached = container.Proxy(path, lines.append, public_name, opener=unreachable)
    assert proxy_refusal(tmp_path, unreached, connect).startswith(b"HTTP/1.1 502")
    monkeypatch.setattr(container, "MAX_TUNNELS", 0)
    busy = proxy_refusal(tmp_path, container.Proxy(path, lines.append, public_name), connect)
    assert busy.startswith(b"HTTP/1.1 503")
    reasons = [line.removeprefix("proxy_refused reason=") for line in lines]
    assert reasons == ["head_invalid", "resolve_failed", "connect_failed", "busy"]


def test_the_executors_own_account_is_read_from_the_process() -> None:
    account = container.own_account()
    assert account.uid == os.geteuid()
    assert account.groups  # at least its primary group
    assert account.rootful == container.ROOTFUL_SOCKETS


def engine_socket(tmp_path: Path) -> tuple[Path, socket.socket]:
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(runtime / "docker.sock"))
    os.chmod(runtime / "docker.sock", 0o660)
    return runtime / "docker.sock", server


def test_the_docker_client_runs_a_call_bounded_and_ends_it_on_timeout_and_cancellation(tmp_path: Path) -> None:
    """`Docker.call` through `spawner` with the client's environment, a call that does not end in time ended with
    `docker_timeout`, and a cancelled call that leaves no process behind (a root-owned shell stands for the client)."""
    engine, server = engine_socket(tmp_path)
    account = container.Account(os.getuid(), frozenset({"runner"}), ())
    client = container.Docker(tmp_path, program="/bin/sh", account=lambda: account, engine=engine)
    try:
        code, out = asyncio.run(client.call(["-c", 'printf "%s %s" "$DOCKER_HOST" "$DOCKER_CONFIG"']))
        assert (code, out) == (0, f"unix://{engine} {tmp_path}")
        # a value named by `--env NAME` reaches the client through its environment; it cannot replace the engine
        added = {"LOGIN_TOKEN": "f00d", "DOCKER_HOST": "unix:///var/run/docker.sock"}
        code, out = asyncio.run(client.call(["-c", 'printf "%s %s" "$LOGIN_TOKEN" "$DOCKER_HOST"'], env=added))
        assert (code, out) == (0, f"f00d unix://{engine}")
        # the input of a call (the screen's password); without one the client reads none
        assert asyncio.run(client.call(["-c", "cat"], stdin=b"Ab3dEf7h\n")) == (0, "Ab3dEf7h\n")
        assert asyncio.run(client.call(["-c", "cat"])) == (0, "")
        # a bounded output: read whole up to the bound, and a call that writes for ever ends there, not at its timeout
        assert asyncio.run(client.call(["-c", "cat; exit 3"], stdin=b"12345678", limit=8)) == (3, "12345678")
        assert asyncio.run(client.call(["-c", "exec true"], stdin=b"unread", limit=8)) == (0, "")
        for endless in ("printf 123456789; sleep 30", "while :; do echo xxxxxxxxxxxxxxxx; done"):
            with pytest.raises(container.DockerError) as caught:
                asyncio.run(client.call(["-c", endless], timeout=20.0, limit=8))
            assert caught.value.reason == "docker_output"

        async def joined() -> bytes:
            process = await client.start(["-c", "exec cat"])  # the long-lived `connect`: a pipe on both sides
            assert process.stdin is not None
            assert process.stdout is not None
            process.stdin.write(b"RFB")
            await process.stdin.drain()
            found = await asyncio.wait_for(process.stdout.readexactly(3), 5.0)
            process.stdin.close()
            await asyncio.wait_for(process.wait(), 5.0)
            return found

        assert asyncio.run(joined()) == b"RFB"
        unusable = container.Docker(tmp_path, program="/etc/hostname", account=lambda: account, engine=engine)
        if Path("/etc/hostname").is_file() and os.stat("/etc/hostname").st_uid == 0:
            with pytest.raises(container.DockerError) as caught:
                asyncio.run(unusable.call(["version"]))  # root's file, but no program: the start fails
            assert caught.value.reason == "docker_unavailable"
        with pytest.raises(container.DockerError) as caught:
            asyncio.run(client.call(["-c", "sleep 30"], timeout=0.2))
        assert caught.value.reason == "docker_timeout"
        marker = tmp_path / "late"

        async def cancelled() -> None:
            task = asyncio.ensure_future(client.call(["-c", f"sleep 1; touch {marker}"]))
            await asyncio.sleep(0.2)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            await asyncio.sleep(1.6)  # the abandoned process got SIGTERM and SIGKILL after the grace

        asyncio.run(cancelled())
        assert not marker.exists()
    finally:
        server.close()


def test_the_proxy_closes_the_providers_side_when_the_browser_leaves_before_the_tunnel() -> None:
    """The L5 path: the `200` cannot be written, so the upstream connection just opened is closed too."""
    closed: list[str] = []

    class Gone:
        def write(self, data: bytes) -> None:
            pass

        async def drain(self) -> None:
            raise ConnectionResetError

        def close(self) -> None:
            closed.append("browser")

    class Upstream:
        def close(self) -> None:
            closed.append("provider")

    async def public_name(host: str, port: int) -> list[str]:
        return [PUBLIC]

    async def opener(address: str, port: int) -> Any:
        return object(), Upstream()

    async def go() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(b"CONNECT claude.ai:443 HTTP/1.1\r\n\r\n")
        proxy = container.Proxy(Path("/unused"), lambda _: None, public_name, opener=opener)
        await proxy._tunnel(reader, cast(Any, Gone()))

    asyncio.run(go())
    assert closed == ["provider", "browser"]


def test_every_failure_of_the_read_back_refuses_and_removes(tmp_path: Path) -> None:
    async def failing(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        raise container.DockerError("docker_timeout")

    async def absent(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        return 1, ""

    def check(run: Any) -> str:
        with pytest.raises(SandboxError) as caught:
            asyncio.run(container.check_confined(run, "agent-login-req1", tmp_path, lambda _: None))
        return caught.value.reason

    assert check(failing) == "docker_timeout"
    assert check(absent) == "container_start"
    exec_fails = FakeDocker()
    exec_fails.box = tmp_path

    async def no_exec(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        if argv[0] == "exec":
            raise container.DockerError("docker_timeout")
        result: tuple[int, str] = await exec_fails(argv, timeout)
        return result

    assert check(no_exec) == "docker_timeout"


def test_the_wait_for_ready_refuses_when_the_engine_does_not_answer(tmp_path: Path) -> None:
    async def failing(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        raise container.DockerError("docker_timeout")

    async def go() -> None:
        control = container.Control(tmp_path / container.CONTROL_SOCKET)
        await control.start()
        try:
            await container.wait_ready(control, failing, "agent-login-req1", timeout=5.0)
        finally:
            await control.close()

    with pytest.raises(SandboxError) as caught:
        asyncio.run(go())
    assert caught.value.reason == "container_start"


def test_a_failing_docker_run_refuses_with_its_reason(tmp_path: Path) -> None:
    class RunFails(FakeDocker):
        async def __call__(
            self,
            argv: Sequence[str],
            timeout: float,
            env: dict[str, str] | None = None,
            stdin: bytes | None = None,
            limit: int | None = None,
        ) -> tuple[int, str]:
            if argv[0] == "run":
                self.calls.append(list(argv))
                raise container.DockerError("docker_timeout")
            return await super().__call__(argv, timeout, env, stdin, limit)

    docker = RunFails()
    with pytest.raises(SandboxError) as caught:
        start(docker, tmp_path)
    assert caught.value.reason == "docker_timeout"
    assert docker.calls[-1] == ["rm", "--force", "agent-login-req1"]


def test_a_login_directory_that_exists_already_refuses_before_anything_starts(tmp_path: Path) -> None:
    work = workdir(tmp_path)
    planted = container.box_path(work, "req1")  # beside the work directory or in this test's own runtime directory
    planted.write_text("", encoding="utf-8")  # not ours to replace
    docker = FakeDocker()

    async def go() -> None:
        await container.start(
            IMAGE, "req1", work, URL, starter=FakeManager, timeout=5.0, log=lambda _: None, run=docker
        )

    try:
        with pytest.raises(SandboxError) as caught:
            asyncio.run(go())
        assert caught.value.reason == "box_invalid"
        assert docker.calls == []
        assert planted.is_file()  # left as it was
    finally:
        planted.unlink(missing_ok=True)


def test_the_sweep_and_the_helpers_fail_quietly(monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        raise container.DockerError("docker_timeout")

    async def refused(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        return 1, "agent-login-old\n"

    lines: list[str] = []
    asyncio.run(container.sweep(failing, lines.append))
    asyncio.run(container.sweep(refused, lines.append))
    assert lines == []  # nothing removed, nothing claimed
    assert container._json("not json") is None
    assert container._public("not an address") is False
    assert "127.0.0.1" in asyncio.run(container.system_resolve("127.0.0.1", 443))

    def missing(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert container.playwright_version() is None


@pytest.mark.parametrize("answer", [b"x" * 70_000, b"", b"SSH-2.0-not-http\r\n"])
def test_a_probe_on_a_dialed_connection_that_does_not_answer_http_is_no_answer(
    tmp_path: Path, answer: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A connection the container dialed in that sends an endless line (beyond the reader's limit), says nothing until
    the probe's time is up, or speaks no HTTP is no ready server - never a failure of the login."""
    monkeypatch.setattr(container, "PROBE_TIMEOUT_S", 0.2)

    async def go() -> bool:
        control = container.Control(tmp_path / container.CONTROL_SOCKET)
        await control.start()
        try:
            _, writer = await asyncio.open_unix_connection(str(control.path))
            if answer:
                writer.write(answer)
                await writer.drain()
            await asyncio.sleep(0.05)
            ready = await container._answers(control)
            writer.close()
            return ready
        finally:
            await control.close()

    assert asyncio.run(go()) is False


def test_the_pipe_ends_at_the_end_and_on_a_broken_side() -> None:
    written: list[bytes] = []
    closed: list[str] = []

    class Sink:
        def __init__(self, fail: bool) -> None:
            self.fail = fail

        def write(self, data: bytes) -> None:
            written.append(data)

        async def drain(self) -> None:
            if self.fail:
                raise ConnectionResetError

        def close(self) -> None:
            closed.append("fail" if self.fail else "ok")

    async def go(fail: bool) -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(b"data")
        reader.feed_eof()
        await container._pipe(reader, cast(Any, Sink(fail)))

    asyncio.run(go(False))
    asyncio.run(go(True))
    assert written == [b"data", b"data"]
    assert closed == ["ok", "fail"]


def test_the_container_cannot_hold_more_than_a_few_dialed_connections(tmp_path: Path) -> None:
    """A compromised container that opens connection after connection on `control.sock` gets each beyond
    `MAX_DIALED` closed at once: the executor's file descriptors stay bounded."""

    async def go() -> tuple[int, int]:
        control = container.Control(tmp_path / container.CONTROL_SOCKET)
        await control.start()
        opened = [await asyncio.open_unix_connection(str(control.path)) for _ in range(container.MAX_DIALED + 20)]
        await asyncio.sleep(0.1)
        queued = control.dialed.qsize()
        dropped = 0
        for reader, writer in opened:
            with contextlib.suppress(TimeoutError):
                if await asyncio.wait_for(reader.read(1), 0.2) == b"":
                    dropped += 1
            writer.close()
        await control.close()
        return queued, dropped

    queued, dropped = asyncio.run(go())
    assert queued == container.MAX_DIALED
    assert dropped == 20


def test_ended_or_stale_waiting_connections_make_room_for_a_new_dial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Connections the browser server ended (or that waited too long) are dropped before the count, so a long login
    never fills the queue with dead ones and refuses every new dial."""

    async def fill_and_dial(end_them: bool) -> tuple[int, bool]:
        control = container.Control(tmp_path / f"{end_them}.sock")
        await control.start()
        opened = [await asyncio.open_unix_connection(str(control.path)) for _ in range(container.MAX_DIALED)]
        await asyncio.sleep(0.05)
        if end_them:
            for _, writer in opened:
                writer.close()  # the server ended each idle connection
            await asyncio.sleep(0.05)
        reader, writer = await asyncio.open_unix_connection(str(control.path))
        await asyncio.sleep(0.05)
        refused = False
        with contextlib.suppress(TimeoutError):
            refused = await asyncio.wait_for(reader.read(1), 0.2) == b""
        queued = control.dialed.qsize()
        writer.close()
        for _, other in opened:
            other.close()
        await control.close()
        return queued, refused

    assert asyncio.run(fill_and_dial(end_them=True)) == (1, False)  # the four ended ones dropped, the new one waits
    monkeypatch.setattr(container, "DIAL_FRESH_S", 0.0)
    assert asyncio.run(fill_and_dial(end_them=False)) == (1, False)  # the four stale ones dropped
    monkeypatch.setattr(container, "DIAL_FRESH_S", 20.0)
    assert asyncio.run(fill_and_dial(end_them=False)) == (container.MAX_DIALED, True)  # four live ones: refused


def test_the_bridge_lets_only_a_few_connections_wait_for_their_first_line(tmp_path: Path) -> None:
    """Another local account that opens connection after connection to the bridge's port gets each beyond
    `MAX_BRIDGE_WAITING` closed at once; the count falls back when they end, also when the login ends meanwhile."""

    async def go() -> tuple[int, int, int, int, int]:
        control = container.Control(tmp_path / container.CONTROL_SOCKET)
        await control.start()
        bridge = container.Bridge(control, "f00d")
        port = await bridge.start()
        silent = [await asyncio.open_connection("127.0.0.1", port) for _ in range(container.MAX_BRIDGE_WAITING + 10)]
        await asyncio.sleep(0.1)
        waiting, links = bridge.waiting, len(bridge.links)
        closed = 0
        for reader, _ in silent[container.MAX_BRIDGE_WAITING :]:
            with contextlib.suppress(TimeoutError):
                if await asyncio.wait_for(reader.read(1), 0.5) == b"":
                    closed += 1
        for _, writer in silent[:2]:  # two of the waiting ones end: room for two again
            writer.close()
        await asyncio.sleep(0.1)
        after_end = bridge.waiting
        await bridge.close()  # the login ends while the others still wait: their handlers are cancelled
        after_close = bridge.waiting
        for _, writer in silent:
            writer.close()
        await control.close()
        return waiting, links, closed, after_end, after_close

    waiting, links, closed, after_end, after_close = asyncio.run(go())
    assert (waiting, links) == (container.MAX_BRIDGE_WAITING, container.MAX_BRIDGE_WAITING)
    assert closed == 10
    assert after_end == container.MAX_BRIDGE_WAITING - 2
    assert after_close == 0


def test_the_proxy_logs_each_refusal_reason_once_and_the_counts_at_the_end(tmp_path: Path) -> None:
    """A browser that sends refused requests in a loop writes one line per reason and one line of counts, not one line
    per request."""
    lines: list[str] = []

    async def go() -> list[str]:
        proxy = container.Proxy(tmp_path / container.PROXY_SOCKET, lines.append)
        await proxy.start()
        for request in [b"CONNECT claude.ai:80 HTTP/1.1\r\n\r\n"] * 50 + [b"GET / HTTP/1.1\r\n\r\n"] * 3:
            reader, writer = await asyncio.open_unix_connection(str(proxy.path))
            writer.write(request)
            await writer.drain()
            await asyncio.wait_for(reader.read(), 2.0)
            writer.close()
        during = list(lines)
        await proxy.close()
        return during

    during = asyncio.run(go())
    assert during == ["proxy_refused reason=port", "proxy_refused reason=not_connect"]
    assert lines == [*during, "proxy_refused_total not_connect=3 port=50"]


def test_a_proxy_with_single_refusals_writes_no_summary(tmp_path: Path) -> None:
    lines: list[str] = []
    proxy = container.Proxy(tmp_path / container.PROXY_SOCKET, lines.append)
    answer = proxy_refusal(tmp_path, proxy, b"CONNECT claude.ai:80 HTTP/1.1\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")
    assert lines == ["proxy_refused reason=port"]


def test_closing_parts_that_never_started_changes_nothing(tmp_path: Path) -> None:
    async def go() -> None:
        control = container.Control(tmp_path / container.CONTROL_SOCKET)
        await container.Proxy(tmp_path / container.PROXY_SOCKET, lambda _: None).close()
        await control.close()
        await container.Bridge(control, "f00d").close()

    asyncio.run(go())
    assert list(tmp_path.iterdir()) == []


def test_a_cancelled_login_waits_for_its_docker_run_before_it_removes_the_container(tmp_path: Path) -> None:
    """The removal never runs before the engine created the container: a cancel during `docker run` waits for it."""
    order: list[str] = []

    class SlowRun(FakeDocker):
        def __init__(self) -> None:
            super().__init__()
            self.started = asyncio.Event()

        async def __call__(
            self,
            argv: Sequence[str],
            timeout: float,
            env: dict[str, str] | None = None,
            stdin: bytes | None = None,
            limit: int | None = None,
        ) -> tuple[int, str]:
            if argv[0] == "run":
                order.append("run_started")
                self.started.set()
                await asyncio.sleep(0.3)
                order.append("run_ended")
            if argv[0] == "rm":
                order.append("rm")
            return await super().__call__(argv, timeout, env, stdin, limit)

    async def go() -> None:
        docker = SlowRun()
        task = asyncio.ensure_future(
            container.start(
                IMAGE,
                "req1",
                workdir(tmp_path),
                URL,
                starter=FakeManager,
                timeout=5.0,
                log=lambda _: None,
                run=docker,
                machine="aarch64",
                version=VERSION,
            )
        )
        await docker.started.wait()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert order == ["run_started", "run_ended", "rm"]
    assert not container.box_path(tmp_path / "login-req1", "req1").exists()
