"""One container per login on the central executor's Linux host (`LOGIN_SANDBOX=container`; ADR-538 section 2, ADR-100
section 3).

The central executor's host is itself a VM, so a login cannot run in a nested login VM there. With this sandbox each
login's browser runs in a container of its own, started for the login and removed with it - on success, failure and
cancellation alike (`ContainerSandbox.close`, shielded) - and a container a former process left behind is removed before
the next login starts (`sweep`). Nothing else changes for the login: the token is still made by the login program in the
executor, never in the container.

The container (`run_argv`) has:

- the local image `LOGIN_CONTAINER_IMAGE`, named by its content ID and never pulled (`--pull never`); its label
  `LABEL_PLAYWRIGHT` must name the Playwright version of this installation, or the start is refused (`image_version`);
- an unprivileged user of its own (`CONTAINER_USER`), every capability dropped, `no-new-privileges`, a read-only root
  file system with private scratch space only, its own IPC namespace and bounds of memory, CPU and processes;
- no network of its own (`--network none`) and no mount but one directory of this login (`box`, `MOUNT`): no key, store,
  setting, home or socket of the executor, no Docker socket and no directory of another login, and no variable of the
  executor's environment;
- two Unix sockets in that directory as its only ways out: `control.sock`, which the container serves and the executor
  drives the browser through (`Bridge`, the Playwright protocol over a loopback port of the executor), and
  `proxy.sock`, which the executor serves (`Proxy`) and the browser's only route to the internet.

`Proxy` is the sign-in boundary of ADR-538 section 2: it takes `CONNECT <host>:443` only (HTTPS), refuses every name
outside `SIGNIN_HOSTS` before it is resolved, and connects only when every address the name resolves to is a public
internet address (`vaultuse.address.public`, the rule of the vault's web requests), to the address it checked (no
second resolution); TLS runs end to end between the browser and the provider, the proxy never opens it. A login whose
authorize URL is not HTTPS to one of those names gets no container (`signin_url`).

Docker is the service account's own rootless engine, never the system engine: the client talks only to that account's
socket (`rootless_socket`, `docker_env` names it as `DOCKER_HOST`), which must be a socket of the account in a
directory only it may enter (`trusted_socket`), and the executor refuses to call Docker at all as root, in a group of
`PRIVILEGED_GROUPS` or while it could open the system engine's socket (`check_account`). So the executor has no control
of the host's Docker, and its containers run in the account's user namespace.

Before a container starts, `ready` checks the engine (reachable within `DOCKER_TIMEOUT_S`, Linux on this host's
architecture, seccomp on, rootless) and the image; a failure refuses the sandbox with a short reason (`SandboxError`),
and the login goes on as after any failed sandbox. Docker is called as `DOCKER` with an environment of its own
(`docker_env`): no registry login of the executor's account is read, and a client that is not a file of root, or that
another account may change, is refused (`trusted_client`). After the start the executor reads the running container
back and removes it unless the engine applied every restriction above (`confinement_faults`, `container_unconfined`),
before any page loads.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import socket
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_runner import spawner
from agent_runner.config import PRIVILEGED_GROUPS
from agent_runner.login.sandbox import ProcessSandbox, SandboxError
from agent_runner.vaultuse.address import public

DOCKER = "/usr/bin/docker"
"""The Docker client of the host (Docker's packages for Linux install it here); an absolute path, never the `PATH`."""
DOCKER_TIMEOUT_S = 30.0
"""The bound of one Docker call; a call that does not end in time is ended and refuses the sandbox."""
READY_TIMEOUT_S = 30.0
"""The bound of a container's start until its control socket answers."""
READY_POLL_S = 0.2
HEAD_TIMEOUT_S = 10.0
"""The bound of the request line and headers of one proxy request."""
CONNECT_TIMEOUT_S = 10.0
"""The bound of the resolution and the connection of one proxy request."""
HEAD_LIMIT = 8192
MAX_TUNNELS = 64
"""Proxy connections of one login at once; a further one is refused."""
HTTPS_PORT = 443
CONTAINER_USER = "65532:65532"
MOUNT = "/run/login"
CONTROL_SOCKET = "control.sock"
PROXY_SOCKET = "proxy.sock"
PROXY_IN_CONTAINER = "http://127.0.0.1:3128"
"""The browser's proxy inside the container: the image forwards it to `proxy.sock` (`src/agent_runner/login/image`)."""
LABEL = "agent.login"
LABEL_PLAYWRIGHT = "agent.login.playwright"
NAME_PREFIX = "agent-login-"
_REQUEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CONNECT_RE = re.compile(rb"^CONNECT ([A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\]):([0-9]{1,5}) HTTP/1\.[01]\r\n")
LIMITS = (
    "--memory",
    "2g",
    "--memory-swap",
    "2g",
    "--cpus",
    "2",
    "--pids-limit",
    "512",
    "--shm-size",
    "512m",
)
ARCHITECTURES = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64", "amd64": "amd64"}
SIGNIN_HOSTS = frozenset(
    {"claude.ai", "claude.com", "platform.claude.com", "console.anthropic.com", "challenges.cloudflare.com"}
)
"""The only destinations of a login's browser (ADR-538 section 2: the provider's sign-in pages), exact names without
subdomains: the authorize and sign-in pages of the login programs' URLs and the magic link of their origin
(`automation`), the code page the authorize step redirects to, and the challenge the provider's pages embed
(`pages`). The login's mailbox is no destination: the executor reads it over IMAP (`requests`), never in the browser.
Every other name is refused before it is resolved."""

_live: set[str] = set()
"""The containers of this process's running logins (`sweep` removes every other one)."""


class DockerError(Exception):
    """A Docker call that failed or did not end in time (`reason` for the log)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


Runner = Callable[[Sequence[str], float], Any]
"""`await run(argv, timeout) -> (returncode, stdout)`: one Docker call (`Docker.call`; tests replace it)."""


def rootless_socket(uid: int | None = None) -> Path:
    """The socket of the service account's own rootless engine (`dockerd-rootless`, a user service of that account):
    `$XDG_RUNTIME_DIR/docker.sock`, the runtime directory `/run/user/<uid>` of the account."""
    return Path(f"/run/user/{os.getuid() if uid is None else uid}/docker.sock")


def docker_env(config_dir: Path, engine: Path) -> dict[str, str]:
    """The Docker client's environment: a fixed `PATH`, an empty client configuration of the login (`config_dir`), so
    no registry login or context of the executor's account is read, and exactly the rootless engine's socket
    (`engine`) - never the system engine's default socket."""
    return {"PATH": "/usr/bin:/bin", "DOCKER_CONFIG": str(config_dir), "DOCKER_HOST": f"unix://{engine}", "LC_ALL": "C"}


ROOTFUL_SOCKETS = ("/var/run/docker.sock", "/run/docker.sock")
"""The system engine's sockets: the service account must not be able to open them."""


@dataclass(frozen=True)
class Account:
    """The process's own account as the checks see it (tests name it)."""

    uid: int
    groups: frozenset[str]
    rootful: tuple[str, ...] = ROOTFUL_SOCKETS


def own_account() -> Account:
    import grp  # noqa: PLC0415 - Linux and macOS only, like the runner

    names: set[str] = set()
    for gid in {os.getgid(), *os.getgroups()}:
        with contextlib.suppress(KeyError):
            names.add(grp.getgrgid(gid).gr_name)
    return Account(os.geteuid(), frozenset(names))


def check_account(account: Account) -> None:
    """The executor drives containers only as an unprivileged service account (`DockerError`): never as root
    (`account_root`), never in a group of `PRIVILEGED_GROUPS` (`account_privileged`), and never while it could open
    the system engine's socket (`rootful_reachable`), which would give it the host."""
    if account.uid == 0:
        raise DockerError("account_root")
    if account.groups & PRIVILEGED_GROUPS:
        raise DockerError("account_privileged")
    for path in account.rootful:
        if os.path.exists(path) and os.access(path, os.R_OK | os.W_OK):
            raise DockerError("rootful_reachable")


def trusted_socket(engine: Path, uid: int) -> None:
    """The rootless engine's socket is a socket of the account in a directory only it may enter (`DockerError`
    `engine_missing` or `engine_unsafe`)."""
    try:
        found, parent = engine.lstat(), engine.parent.lstat()
    except OSError:
        raise DockerError("engine_missing") from None
    if not stat.S_ISSOCK(found.st_mode) or found.st_uid != uid or found.st_mode & 0o007:
        raise DockerError("engine_unsafe")
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != uid or parent.st_mode & 0o077:
        raise DockerError("engine_unsafe")


def trusted_client(program: str) -> None:
    """The Docker client is a file of root that nobody else may change (`DockerError("docker_client_unsafe")`): a
    client another account could replace would get the engine's access through the executor's calls."""
    try:
        found = os.stat(program)
    except OSError:
        raise DockerError("docker_unavailable") from None
    if found.st_uid != 0 or found.st_mode & 0o022 or not os.path.isfile(program):
        raise DockerError("docker_client_unsafe")


@dataclass
class Docker:
    """The Docker client of the host, called through `spawner` (never a shell)."""

    config_dir: Path
    program: str = DOCKER
    account: Callable[[], Account] = own_account
    engine: Path | None = None
    """The rootless engine's socket (None: `rootless_socket` of the account)."""

    async def call(self, argv: Sequence[str], timeout: float = DOCKER_TIMEOUT_S) -> tuple[int, str]:
        trusted_client(self.program)
        account = self.account()
        check_account(account)
        engine = rootless_socket(account.uid) if self.engine is None else self.engine
        trusted_socket(engine, account.uid)
        try:
            process = await spawner.start(
                [self.program, *argv],
                env=docker_env(self.config_dir, engine),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            raise DockerError("docker_unavailable") from None
        try:
            out, _ = await asyncio.wait_for(process.communicate(), timeout)
        except TimeoutError:
            spawner.end(process)
            raise DockerError("docker_timeout") from None
        except asyncio.CancelledError:
            spawner.abandon(process)
            raise
        return int(process.returncode or 0), out.decode("utf-8", "replace")


def container_name(request_id: str) -> str:
    """The container of a login; `SandboxError("request_invalid")` for an ID Docker could not name."""
    if not _REQUEST_RE.fullmatch(request_id):
        raise SandboxError("request_invalid")
    return NAME_PREFIX + request_id


def run_argv(name: str, request_id: str, image: str, box: Path) -> list[str]:
    """`docker run` of one login's container (module docstring); nothing of it comes from the hub or a page."""
    return [
        "run",
        "--detach",
        "--rm",
        "--pull",
        "never",
        "--name",
        name,
        "--label",
        f"{LABEL}={request_id}",
        "--user",
        CONTAINER_USER,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--ipc",
        "private",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=1g",
        *LIMITS,
        "--mount",
        f"type=bind,source={box},target={MOUNT}",
        image,
    ]


def host_architecture(machine: str | None = None) -> str | None:
    """Docker's name of this host's architecture (`arm64`), None for one no image is built for."""
    return ARCHITECTURES.get((platform.machine() if machine is None else machine).lower())


def playwright_version() -> str | None:
    """The version of the `login` extra's Playwright (None without it)."""
    try:
        return importlib.metadata.version("playwright")
    except importlib.metadata.PackageNotFoundError:
        return None


async def ready(run: Runner, image: str, *, machine: str | None = None, version: str | None = None) -> None:
    """The engine and the image may carry a login (module docstring); `SandboxError` with the first reason otherwise."""
    try:
        code, out = await run(["version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"], DOCKER_TIMEOUT_S)
        if code != 0:
            raise SandboxError("docker_unavailable")
        if out.strip() != f"linux/{host_architecture(machine)}":
            raise SandboxError("docker_platform")
        code, out = await run(["info", "--format", "{{json .SecurityOptions}}"], DOCKER_TIMEOUT_S)
        options = _json(out) if code == 0 else None
        if not isinstance(options, list) or not any(str(item).startswith("name=seccomp") for item in options):
            raise SandboxError("docker_seccomp")
        if "name=rootless" not in [str(item) for item in options]:
            raise SandboxError("docker_not_rootless")
        code, out = await run(["image", "inspect", "--format", "{{json .Config.Labels}}", image], DOCKER_TIMEOUT_S)
    except DockerError as error:
        raise SandboxError(error.reason) from None
    if code != 0:
        raise SandboxError("image_missing")
    labels = _json(out)
    wanted = playwright_version() if version is None else version
    if not isinstance(labels, dict) or wanted is None or labels.get(LABEL_PLAYWRIGHT) != wanted:
        raise SandboxError("image_version")


def _json(text: str) -> object:
    try:
        return json.loads(text)
    except ValueError:
        return None


async def remove(run: Runner, name: str) -> None:
    """`docker rm --force` of one container; a container that is gone already counts as removed."""
    with contextlib.suppress(DockerError):
        await run(["rm", "--force", name], DOCKER_TIMEOUT_S)


async def sweep(run: Runner, log: Callable[[str], None]) -> None:
    """Remove every login container this process does not run (left by a former process of the executor)."""
    try:
        code, out = await run(["ps", "--all", "--filter", f"label={LABEL}", "--format", "{{.Names}}"], DOCKER_TIMEOUT_S)
    except DockerError:
        return
    if code != 0:
        return
    for name in out.split():
        if name.startswith(NAME_PREFIX) and name not in _live:
            await remove(run, name)
            log("container_swept")


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


async def _join(
    one: tuple[asyncio.StreamReader, asyncio.StreamWriter], two: tuple[asyncio.StreamReader, asyncio.StreamWriter]
) -> None:
    """Carry bytes both ways until either side ends; both ends are closed after."""
    await asyncio.gather(_pipe(one[0], two[1]), _pipe(two[0], one[1]))


class _Refused(Exception):
    """A proxy request that is refused with `status` (`reason` for the log)."""

    def __init__(self, status: bytes, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


Resolve = Callable[[str, int], Any]
"""`await resolve(host, port) -> [address, ...]` (tests replace the system's resolution)."""


async def system_resolve(host: str, port: int) -> list[str]:
    found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(item[4][0]) for item in found]


@dataclass
class Proxy:
    """The browser's only route out (module docstring): `CONNECT` to port 443 of public addresses only."""

    path: Path
    log: Callable[[str], None]
    resolve: Resolve = system_resolve
    opener: Callable[[str, int], Any] = asyncio.open_connection
    """Opens the connection to the checked address (tests replace it)."""
    hosts: frozenset[str] = SIGNIN_HOSTS
    server: asyncio.Server | None = None
    tunnels: set[asyncio.Task[None]] = field(default_factory=set)

    async def start(self) -> None:
        self.server = await asyncio.start_unix_server(self._serve, path=str(self.path))
        os.chmod(self.path, 0o666)  # the container's user connects; only this login's directory holds it

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if len(self.tunnels) >= MAX_TUNNELS or task is None:
            await self._refuse(writer, b"503 Service Unavailable", "busy")
            return
        self.tunnels.add(task)
        try:
            await self._tunnel(reader, writer)
        finally:
            self.tunnels.discard(task)

    async def _tunnel(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            host = await self._destination(reader)
            upstream = await self._upstream(host)
        except _Refused as refused:
            await self._refuse(writer, refused.status, refused.reason)
            return
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()
        await _join((reader, writer), upstream)

    async def _destination(self, reader: asyncio.StreamReader) -> str:
        """The host of a `CONNECT` to port 443 of one of `hosts` (`_Refused` otherwise), before any resolution."""
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT_S)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            raise _Refused(b"400 Bad Request", "head_invalid") from None
        found = _CONNECT_RE.match(head) if len(head) <= HEAD_LIMIT else None
        if found is None:
            raise _Refused(b"405 Method Not Allowed", "not_connect")
        host, port = found.group(1).decode("ascii").strip("[]").lower(), int(found.group(2))
        if port != HTTPS_PORT:
            raise _Refused(b"403 Forbidden", "port")
        if host not in self.hosts:  # no other name is even looked up
            raise _Refused(b"403 Forbidden", "destination_not_allowed")
        return host

    async def _upstream(self, host: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """The connection to the public address `host` resolves to (`_Refused` otherwise), without a second
        resolution."""
        try:
            addresses = await asyncio.wait_for(self.resolve(host, HTTPS_PORT), CONNECT_TIMEOUT_S)
        except (TimeoutError, OSError):
            raise _Refused(b"502 Bad Gateway", "resolve_failed") from None
        if not addresses or not all(_public(address) for address in addresses):
            raise _Refused(b"403 Forbidden", "address_not_public")
        try:
            opened: tuple[asyncio.StreamReader, asyncio.StreamWriter] = await asyncio.wait_for(
                self.opener(addresses[0], HTTPS_PORT), CONNECT_TIMEOUT_S
            )
        except (TimeoutError, OSError):
            raise _Refused(b"502 Bad Gateway", "connect_failed") from None
        return opened

    async def _refuse(self, writer: asyncio.StreamWriter, status: bytes, reason: str) -> None:
        self.log(f"proxy_refused reason={reason}")
        with contextlib.suppress(Exception):
            writer.write(b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
        with contextlib.suppress(Exception):
            writer.close()

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
        for task in list(self.tunnels):
            task.cancel()
        if self.tunnels:
            await asyncio.wait(list(self.tunnels), timeout=1.0)
        if self.server is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.server.wait_closed(), 1.0)


def _public(address: str) -> bool:
    try:
        return public(address)
    except ValueError:
        return False


@dataclass
class Bridge:
    """A loopback port of the executor that leads to the container's `control.sock` (the Playwright connection)."""

    path: Path
    server: asyncio.Server | None = None
    links: set[asyncio.Task[None]] = field(default_factory=set)

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._serve, host="127.0.0.1", port=0)
        return int(self.server.sockets[0].getsockname()[1])

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self.links.add(task)
        try:
            inner = await asyncio.open_unix_connection(str(self.path))
        except OSError:
            writer.close()
            return
        try:
            await _join((reader, writer), inner)
        finally:
            if task is not None:
                self.links.discard(task)

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
        for task in list(self.links):
            task.cancel()
        if self.links:
            await asyncio.wait(list(self.links), timeout=1.0)


PROBE = b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
"""A harmless request to the browser server: it starts no browser and changes nothing."""
PROBE_TIMEOUT_S = 2.0
"""The bound of one readiness probe."""


async def _answers(path: Path) -> bool:
    """The browser server itself answers through `control.sock`: an HTTP status line comes back for `PROBE`. A bare
    connection proves nothing - the container's forwarder accepts it before the server listens and then closes it."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(path)), PROBE_TIMEOUT_S)
    except (TimeoutError, OSError):
        return False
    try:
        writer.write(PROBE)
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), PROBE_TIMEOUT_S)
    except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        return False
    finally:
        writer.close()
    return line.startswith(b"HTTP/1.")


async def wait_ready(path: Path, run: Runner, name: str, timeout: float = READY_TIMEOUT_S) -> None:
    """Wait until the browser server in the container answers through `control.sock` (`_answers`);
    `SandboxError("container_start")` when the container ended or the time is up."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await _answers(path):
            return
        try:
            code, out = await run(["inspect", "--format", "{{.State.Running}}", name], DOCKER_TIMEOUT_S)
        except DockerError:
            raise SandboxError("container_start") from None
        if code != 0 or out.strip() != "true":
            raise SandboxError("container_start")
        await asyncio.sleep(READY_POLL_S)
    raise SandboxError("container_start")


def confinement_faults(found: object, box: Path) -> list[str]:
    """What of `run_argv`'s confinement the engine did not apply to the running container (`docker inspect` of it);
    empty when all of it holds. Read back, not trusted: an engine, a plugin or a client that dropped a flag would leave
    the browser with more than its own directory."""
    item = found[0] if isinstance(found, list) and len(found) == 1 else None
    if not isinstance(item, dict):
        return ["inspect_invalid"]
    found_host, found_config = item.get("HostConfig"), item.get("Config")
    host: dict[str, Any] = found_host if isinstance(found_host, dict) else {}
    config: dict[str, Any] = found_config if isinstance(found_config, dict) else {}
    faults: list[str] = []
    if host.get("Privileged") is not False:
        faults.append("privileged")
    if host.get("NetworkMode") != "none":
        faults.append("network")
    if host.get("ReadonlyRootfs") is not True:
        faults.append("rootfs")
    if [str(cap).upper() for cap in host.get("CapDrop") or []] != ["ALL"] or host.get("CapAdd"):
        faults.append("capabilities")
    if "no-new-privileges" not in (host.get("SecurityOpt") or []):
        faults.append("no_new_privileges")
    if host.get("PidMode") or host.get("UTSMode") or host.get("UsernsMode") or host.get("IpcMode") != "private":
        faults.append("namespaces")
    if host.get("Binds") or host.get("Devices") or host.get("VolumesFrom") or host.get("PortBindings"):
        faults.append("host_access")
    mounts = item.get("Mounts")
    wanted = {"Type": "bind", "Source": str(box), "Destination": MOUNT}
    if (
        not isinstance(mounts, list)
        or len(mounts) != 1
        or not isinstance(mounts[0], dict)
        or {key: mounts[0].get(key) for key in wanted} != wanted
    ):
        faults.append("mounts")
    if config.get("User") != CONTAINER_USER:
        faults.append("user")
    return faults


async def check_confined(run: Runner, name: str, box: Path, log: Callable[[str], None]) -> None:
    """`SandboxError("container_unconfined")` unless `confinement_faults` finds nothing."""
    try:
        code, out = await run(["inspect", "--format", "{{json .}}", name], DOCKER_TIMEOUT_S)
    except DockerError as error:
        raise SandboxError(error.reason) from None
    if code != 0:
        raise SandboxError("container_start")
    faults = confinement_faults([_json(out)], box)
    if faults:
        log(f"container_unconfined faults={','.join(faults)}")
        raise SandboxError("container_unconfined")


class ContainerSandbox(ProcessSandbox):
    """The browser of one login in its own container (module docstring); its page calls are `ProcessSandbox`'s."""

    def __init__(self, manager: Any, context: Any, page: Any, timeout: float, end: Callable[[], Any]) -> None:
        super().__init__(manager, context, page, timeout)
        self.end = end

    async def close(self) -> None:
        try:
            await super().close()
        finally:
            await asyncio.shield(asyncio.ensure_future(self.end()))


def box_path(workdir: Path, request_id: str) -> Path:
    """The login's own directory beside its working directory, with a short name: the paths of its sockets stay within
    the 108 bytes of a Unix socket address on Linux under the usual runner homes."""
    return workdir.parent / ("box-" + hashlib.sha256(request_id.encode()).hexdigest()[:12])


@dataclass
class Parts:
    """What one login's container holds open, released by `release` in reverse order."""

    run: Runner
    name: str
    box: Path
    proxy: Proxy | None = None
    bridge: Bridge | None = None
    started: bool = False

    async def release(self) -> None:
        try:
            if self.bridge is not None:
                await self.bridge.close()
            if self.started:
                await remove(self.run, self.name)
            if self.proxy is not None:
                await self.proxy.close()
        finally:
            _live.discard(self.name)
            shutil.rmtree(self.box, ignore_errors=True)


def signin_url(url: str) -> None:
    """The login's authorize URL is HTTPS to one of `SIGNIN_HOSTS` (`SandboxError("destination_not_allowed")`): a
    container is started only for a login its proxy can serve."""
    parts = urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() not in SIGNIN_HOSTS or parts.port not in (None, 443):
        raise SandboxError("destination_not_allowed")


async def start(
    image: str,
    request_id: str,
    workdir: Path,
    url: str,
    *,
    starter: Callable[[], Any],
    timeout: float,
    log: Callable[[str], None],
    run: Runner | None = None,
    resolve: Resolve = system_resolve,
    machine: str | None = None,
    version: str | None = None,
) -> ContainerSandbox:
    """The login's container with its browser page (module docstring); `SandboxError` when it cannot be had, after
    everything already started was removed."""
    name = container_name(request_id)
    signin_url(url)
    box = box_path(workdir, request_id)
    docker_dir = box / "docker"
    try:
        box.mkdir(mode=0o700)
        docker_dir.mkdir(mode=0o700)
    except OSError:
        raise SandboxError("box_invalid") from None
    call = run if run is not None else Docker(docker_dir).call
    parts = Parts(call, name, box)
    _live.add(name)
    try:
        await ready(call, image, machine=machine, version=version)
        await sweep(call, log)
        mount = box / "mount"
        mount.mkdir()
        os.chmod(mount, 0o777)  # the container's own user writes its control socket here; the parents are private
        parts.proxy = Proxy(mount / PROXY_SOCKET, log, resolve)
        await parts.proxy.start()
        parts.started = True
        try:
            code, _ = await call(run_argv(name, request_id, image, mount), DOCKER_TIMEOUT_S)
        except DockerError as error:
            raise SandboxError(error.reason) from None
        if code != 0:
            raise SandboxError("container_start")
        log("container_started")
        await check_confined(call, name, mount, log)
        await wait_ready(mount / CONTROL_SOCKET, call, name)
        parts.bridge = Bridge(mount / CONTROL_SOCKET)
        port = await parts.bridge.start()
        return await _connect(starter, f"ws://127.0.0.1:{port}/", timeout, parts.release)
    except BaseException:
        await asyncio.shield(asyncio.ensure_future(parts.release()))
        raise


async def _connect(
    starter: Callable[[], Any], endpoint: str, timeout: float, end: Callable[[], Any]
) -> ContainerSandbox:
    """Playwright's connection to the container's browser server, with the proxy of the container for every page."""
    manager = starter()
    proxy = {"server": PROXY_IN_CONTAINER}
    try:
        playwright = await manager.__aenter__()
        browser = await playwright.chromium.connect(
            endpoint,
            timeout=timeout * 1000,
            headers={"x-playwright-launch-options": json.dumps({"headless": True, "proxy": proxy})},
        )
        context = await browser.new_context(proxy=proxy)
        page = await context.new_page()
    except Exception as exc:
        with contextlib.suppress(Exception):
            await manager.__aexit__(None, None, None)
        raise SandboxError(type(exc).__name__) from None
    return ContainerSandbox(manager, context, page, timeout, end)
