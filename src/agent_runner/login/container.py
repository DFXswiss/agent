"""One container per login on the central executor's Linux host (`LOGIN_SANDBOX=container`; ADR-538 section 2, ADR-100
section 3).

No login reaches it any more: a login runs in an ordinary work VM of a runner device (owner decision of 2027-01-02,
ADR-538 section 2), the hub sends the executor's host none and the executor starts none itself. A following change
removes this module, its image and its settings once every device runs that release.

The central executor's host is itself a VM, so a login cannot run in a nested login VM there. With this sandbox each
login's browser runs in a container of its own, started for the login and removed with it - on success, failure and
cancellation alike (`ContainerSandbox.close`, shielded) - and a container a former process left behind is removed before
the next login starts (`sweep`). Nothing else changes for the login: the token is still made by the login program in the
executor, never in the container.

The container (`run_argv`) has:

- the local image `LOGIN_CONTAINER_IMAGE`, named by its content ID and never pulled (`--pull never`); its label
  `LABEL_PLAYWRIGHT` must name the Playwright version of this installation, or the start is refused (`image_version`),
  and its label `LABEL_SCREEN` must say that its browser runs with a window on its own virtual display (`image_screen`
  otherwise: an image built before 2026-12-24 runs a headless browser, whose check for humans the provider repeats);
- an unprivileged user of its own (`CONTAINER_USER`), every capability dropped, `no-new-privileges`, a read-only root
  file system with private scratch space only, its own IPC namespace and bounds of memory, CPU and processes;
- no network of its own (`--network none`) and no mount but one directory of this login (`box`, `MOUNT`), read-only: no
  key, store, setting, home or socket of the executor, no Docker socket and no directory of another login, and no
  variable of the executor's environment - its one variable is the login's random token (`TOKEN_ENV`);
- two Unix sockets in that directory as its only ways out, both served by the executor, so the container creates,
  links or fills nothing there: `control.sock` (`Control`), which the container dials into once its browser server
  listens and the executor drives the browser through (`Bridge`, a loopback port that forwards only a request for the
  login's random path, which is also the only path the browser server answers), and `proxy.sock` (`Proxy`), the
  browser's only route to the internet.

`Proxy` is the sign-in boundary of ADR-538 section 2: it takes `CONNECT <host>:443` only (HTTPS), refuses every name
outside `SIGNIN_HOSTS` and the hosts the sign-in pages embed (`EMBEDDED_HOSTS`, `proxy_host`) before it is resolved,
and connects only when every address the name resolves to is a public internet address (`vaultuse.address.public`, the
rule of the vault's web requests), to the address it checked (no second resolution); TLS runs end to end between the
browser and the provider, the proxy never opens it. A login whose authorize URL is not HTTPS to one of `SIGNIN_HOSTS`
gets no container (`signin_url`).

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
back and removes it unless the engine applied every restriction above - the flags and the bounds of `LIMITS`, also in
the container's own cgroup (`confinement_faults`, `cgroup_applied`, `container_unconfined`) - before any page loads.

An image that also carries the label `LABEL_VNC` has the helper `VNC_HELPER` (`image/vnc.sh`), and the login offers its
screen to the person who takes a check for humans over (`login_screen`, `ContainerSandbox.screen`; ADR-106 section 2).
The helper is reached with `docker exec` only: its server listens on the container's own loopback, and the container
still has no network. An image without the label carries logins as before, with the picture with clicks alone.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import importlib.metadata
import json
import os
import platform
import re
import secrets
import shutil
import socket
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from agent_runner import spawner
from agent_runner.config import PRIVILEGED_GROUPS
from agent_runner.login.sandbox import ProcessSandbox, SandboxError
from agent_runner.vaultuse.address import public
from agent_runner.vnc.screen import Screen, ScreenError, Spawn, VmScreen
from agent_runner.workvm.jobs import ShellResult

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
MAX_BRIDGE_WAITING = 4
"""Local connections to a login's bridge that may wait for their first line at once (the client needs one); a further
one is closed at once, like a dial beyond `MAX_DIALED`."""
MAX_DIALED = 4
"""Connections the container dialed in that wait to be used; a further one is closed at once, so the container cannot
hold the executor's file descriptors (the image's two dialers keep at most two waiting)."""
HTTPS_PORT = 443
CONTAINER_USER = "65532:65532"
MOUNT = "/run/login"
CONTROL_SOCKET = "control.sock"
PROXY_SOCKET = "proxy.sock"
PROXY_IN_CONTAINER = "http://127.0.0.1:3128"
"""The browser's proxy inside the container: the image forwards it to `proxy.sock` (`src/agent_runner/login/image`)."""
LABEL = "agent.login"
LABEL_PLAYWRIGHT = "agent.login.playwright"
LABEL_SCREEN = "agent.login.screen"
SCREEN_WINDOW = "window"
"""The label of an image whose browser runs with a window on its own virtual display (`image/server.js`, 2026-12-24);
an image without it runs a headless browser, and the runner refuses it (`image_screen`)."""
LABEL_VNC = "agent.login.vnc"
VNC_SERVER = "x11vnc"
"""The label of an image that can serve its display by VNC (`image/vnc.sh`, 2026-12-27); a login in an image without it
offers no screen."""
VNC_HELPER = "/opt/login/vnc.sh"
VIEWPORT = {"width": 1280, "height": 800}
"""The page's viewport: the window `image/server.js` gives the browser (the login VM's, `workvm-browser`)."""
NAME_PREFIX = "agent-login-"
_REQUEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CONNECT_RE = re.compile(rb"^CONNECT ([A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\]):([0-9]{1,5}) HTTP/1\.[01]\r\n")
CPU_COUNT = 2
MEMORY_BYTES = 2 * 1024**3
PROCESS_COUNT = 512
SHM_BYTES = 512 * 1024**2
LIMITS = (
    "--memory",
    str(MEMORY_BYTES),
    "--memory-swap",
    str(MEMORY_BYTES),
    "--cpus",
    str(CPU_COUNT),
    "--pids-limit",
    str(PROCESS_COUNT),
    "--shm-size",
    str(SHM_BYTES),
)
"""The bounds of one login's container (2 cores, 2 GiB without swap, 512 processes, 512 MiB of shared memory); the
engine must apply them, read back from the container's own cgroup (`check_confined`)."""
TOKEN_ENV = "LOGIN_TOKEN"
"""The one variable a container gets: the random path of its browser server for this login (`Bridge`)."""
ARCHITECTURES = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64", "amd64": "amd64"}
SIGNIN_HOSTS = frozenset(
    {
        "claude.ai",
        "claude.com",
        "platform.claude.com",
        "console.anthropic.com",
        "auth.openai.com",
        "challenges.cloudflare.com",
    }
)
"""The only destinations of a login's browser (ADR-538 section 2: the provider's sign-in pages), exact names without
subdomains: the authorize and sign-in pages of the login programs' URLs and the magic link of their origin
(`automation`), the code page the authorize step redirects to, and the challenge the provider's pages embed
(`pages`). The login's mailbox is no destination: the executor reads it over IMAP (`requests`), never in the browser.
Every other name is refused before it is resolved, except the hosts the sign-in pages embed (`EMBEDDED_HOSTS`)."""
EMBEDDED_HOSTS = frozenset(
    {
        "assets-proxy.anthropic.com",
        "s-cdn.anthropic.com",
        "js.hcaptcha.com",
        "newassets.hcaptcha.com",
        "api.hcaptcha.com",
        "api2.hcaptcha.com",
        "auth-cdn.oaistatic.com",
        "sentinel.openai.com",
        "chatgpt.com",
        "ab.chatgpt.com",
    }
)
"""What the provider's sign-in page loads besides its own hosts (read on 2026-12-24 from `claude.ai/login` and the
authorize page in this image's browser): its scripts and pictures, and the hCaptcha that attests the request for the
sign-in mail. Without them the page has no scripts and the provider sends no sign-in mail; destinations of the proxy
only, never of a login's authorize URL (`signin_url`). The last four are what the sign-in page of the second agent
program loads (read on 2026-12-27 from `auth.openai.com/codex/device`, which leads to `/log-in` without a session)."""
EMBEDDED_HOST_RE = re.compile(r"^(?:imgs[0-9]?|[0-9a-f]{12}\.w)\.hcaptcha\.com$")
"""hCaptcha's hosts with names of their own per visit (its workers, `<12 hex>.w.hcaptcha.com`) and the hosts of the
pictures of a challenge it shows a person (`imgs`, `imgs3`)."""


def proxy_host(host: str) -> bool:
    """A destination of a login's browser (`Proxy`): a sign-in host, or a host the sign-in pages embed."""
    return host in SIGNIN_HOSTS or host in EMBEDDED_HOSTS or EMBEDDED_HOST_RE.fullmatch(host) is not None


_live: set[str] = set()
"""The containers of this process's running logins (`sweep` removes every other one)."""


class DockerError(Exception):
    """A Docker call that failed or did not end in time (`reason` for the log)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


Runner = Callable[..., Any]
"""`await run(argv, timeout[, env=...][, stdin=...][, limit=...]) -> (returncode, stdout)`: one Docker call
(`Docker.call`; tests replace it)."""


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

    async def start(
        self, argv: Sequence[str], env: Mapping[str, str] | None = None, *, stdin: int = asyncio.subprocess.PIPE
    ) -> asyncio.subprocess.Process:
        """The client's process of one command, after every check of the client, the account and the engine; without
        `stdin` with a pipe there (the long-lived `connect` of the login's screen, `login_screen`)."""
        trusted_client(self.program)
        account = self.account()
        check_account(account)
        engine = rootless_socket(account.uid) if self.engine is None else self.engine
        trusted_socket(engine, account.uid)
        try:
            return await spawner.start(
                [self.program, *argv],
                env={**(env or {}), **docker_env(self.config_dir, engine)},
                stdin=stdin,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            raise DockerError("docker_unavailable") from None

    async def call(
        self,
        argv: Sequence[str],
        timeout: float = DOCKER_TIMEOUT_S,
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        limit: int | None = None,
    ) -> tuple[int, str]:
        """One Docker call; `env` adds variables to the client's own environment (a value named by `--env NAME`
        without a value: never on a command line another account can read), `stdin` is its input (none without it).
        With `limit` a call that writes more bytes than that is ended at once (`docker_output`): what a program inside a
        container writes never fills the executor's memory."""
        process = await self.start(
            argv, env, stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE
        )
        try:
            out = await asyncio.wait_for(_output(process, stdin, limit), timeout)
        except TimeoutError:
            spawner.end(process)
            raise DockerError("docker_timeout") from None
        except DockerError:
            spawner.end(process)
            raise
        except asyncio.CancelledError:
            spawner.abandon(process)
            raise
        return int(process.returncode or 0), out.decode("utf-8", "replace")


OUTPUT_CHUNK = 65536


async def _output(process: asyncio.subprocess.Process, stdin: bytes | None, limit: int | None) -> bytes:
    """What the process writes up to its end; `DockerError("docker_output")` as soon as it is more than `limit`."""
    if limit is None:
        out, _ = await process.communicate(stdin)
        return out
    assert process.stdout is not None
    if stdin is not None:
        assert process.stdin is not None
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # it ended without reading its input
            process.stdin.write(stdin)
            await process.stdin.drain()
        process.stdin.close()
    kept = bytearray()
    while chunk := await process.stdout.read(OUTPUT_CHUNK):
        kept += chunk
        if len(kept) > limit:
            raise DockerError("docker_output")
    await process.wait()
    return bytes(kept)


def container_name(request_id: str) -> str:
    """The container of a login; `SandboxError("request_invalid")` for an ID Docker could not name."""
    if not _REQUEST_RE.fullmatch(request_id):
        raise SandboxError("request_invalid")
    return NAME_PREFIX + request_id


def run_argv(name: str, request_id: str, image: str, box: Path) -> list[str]:
    """`docker run` of one login's container (module docstring); nothing of it comes from the hub or a page. Its
    directory is mounted read-only: the container connects to the executor's two sockets there and writes nothing.
    `TOKEN_ENV` is named without its value; the value reaches the client through its environment (`_run_container`),
    never through a command line another account could read."""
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
        "--env",
        TOKEN_ENV,
        "--mount",
        f"type=bind,source={box},target={MOUNT},readonly",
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


async def ready(run: Runner, image: str, *, machine: str | None = None, version: str | None = None) -> bool:
    """The engine and the image may carry a login (module docstring); `SandboxError` with the first reason otherwise.
    Whether the image can also serve its screen by VNC (`LABEL_VNC`)."""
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
    if labels.get(LABEL_SCREEN) != SCREEN_WINDOW:
        raise SandboxError("image_screen")
    return bool(labels.get(LABEL_VNC) == VNC_SERVER)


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
    allowed: Callable[[str], bool] = proxy_host
    """Whether a name is a destination (tests replace it)."""
    server: asyncio.Server | None = None
    tunnels: set[asyncio.Task[None]] = field(default_factory=set)
    refused: dict[str, int] = field(default_factory=dict)
    """Refusals of this login by reason: each reason is logged once, the counts once at `close`, so a browser that
    sends refused requests in a loop cannot fill the executor's log."""

    async def start(self) -> None:
        self.server = await asyncio.start_unix_server(self._serve, path=str(self.path))
        os.chmod(self.path, 0o666)  # the container's user connects; only this login's directory holds it

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = cast(asyncio.Task[None], asyncio.current_task())  # a handler of the server always runs in its own task
        if len(self.tunnels) >= MAX_TUNNELS:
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
        try:
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
        except (ConnectionError, OSError):
            upstream[1].close()  # the browser went away before the tunnel: the provider's side ends too
            writer.close()
            return
        await _join((reader, writer), upstream)

    async def _destination(self, reader: asyncio.StreamReader) -> str:
        """The host of a `CONNECT` to port 443 of a destination (`allowed`; `_Refused` otherwise), before any
        resolution."""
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
        if not self.allowed(host):  # no other name is even looked up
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
        self.refused[reason] = self.refused.get(reason, 0) + 1
        if self.refused[reason] == 1:  # the first of each reason only; the counts follow once at `close`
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
        if any(count > 1 for count in self.refused.values()):  # one line of counts for the whole login
            counts = " ".join(f"{reason}={count}" for reason, count in sorted(self.refused.items()))
            self.log(f"proxy_refused_total {counts}")


def _public(address: str) -> bool:
    try:
        return public(address)
    except ValueError:
        return False


Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]
DIAL_FRESH_S = 20.0
"""A connection the container dialed in is used only this long after it arrived; an older one is dropped (the browser
server ends an idle connection on its own)."""


@dataclass
class Control:
    """`control.sock`, served by the executor: the container dials in to it, each connection already joined to its
    browser server on the container's own loopback (the image's dialer connects there first). So a dialed connection
    exists only while that server listens, and the container never creates or changes anything in its directory."""

    path: Path
    dialed: asyncio.Queue[tuple[float, Stream]] = field(default_factory=asyncio.Queue)
    server: asyncio.Server | None = None

    async def start(self) -> None:
        self.server = await asyncio.start_unix_server(self._serve, path=str(self.path))
        os.chmod(self.path, 0o666)  # the container's user connects; only this login's directory holds it

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        now = asyncio.get_running_loop().time()
        self._prune(now)  # a waiting connection the server ended, or a stale one, is no longer counted
        if self.dialed.qsize() >= MAX_DIALED:  # the container's dialers keep two; more only exhaust our descriptors
            writer.close()
            return
        self.dialed.put_nowait((now, (reader, writer)))

    def _prune(self, now: float) -> None:
        """Close and drop every waiting connection that ended or is older than `DIAL_FRESH_S`."""
        kept: list[tuple[float, Stream]] = []
        while not self.dialed.empty():
            at, stream = self.dialed.get_nowait()
            if now - at <= DIAL_FRESH_S and not stream[0].at_eof():
                kept.append((at, stream))
            else:
                stream[1].close()
        for item in kept:
            self.dialed.put_nowait(item)

    async def take(self, timeout: float) -> Stream:
        """A fresh connection to the browser server (`TimeoutError` when none comes within `timeout`)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            at, stream = await asyncio.wait_for(self.dialed.get(), max(deadline - loop.time(), 0.0))
            if loop.time() - at <= DIAL_FRESH_S and not stream[0].at_eof():
                return stream
            stream[1].close()

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
        while not self.dialed.empty():
            self.dialed.get_nowait()[1][1].close()


@dataclass
class Bridge:
    """A loopback port of the executor for Playwright's connection: it forwards only a request for the login's own
    random path (`token`), so another local account that finds the port reaches nothing, and joins it to a connection
    the container dialed in (`Control`)."""

    control: Control
    token: str
    server: asyncio.Server | None = None
    links: set[asyncio.Task[None]] = field(default_factory=set)
    waiting: int = 0
    """Connections that wait for their first line now; beyond `MAX_BRIDGE_WAITING` a new one is closed at once."""

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._serve, host="127.0.0.1", port=0)
        return int(self.server.sockets[0].getsockname()[1])

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.waiting >= MAX_BRIDGE_WAITING:  # another local account cannot hold our descriptors and buffers
            writer.close()
            return
        task = cast(asyncio.Task[None], asyncio.current_task())  # a handler of the server always runs in its own task
        self.links.add(task)
        try:
            self.waiting += 1
            try:
                line = await asyncio.wait_for(reader.readline(), HEAD_TIMEOUT_S)
                if not hmac.compare_digest(line, f"GET /{self.token} HTTP/1.1\r\n".encode()):
                    raise ConnectionError("foreign")
                inner = await self.control.take(PROBE_TIMEOUT_S)
            except (TimeoutError, OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                writer.close()
                return
            finally:
                self.waiting -= 1  # also when the login ends meanwhile (a cancel of this handler)
            inner[1].write(line)
            await _join((reader, writer), inner)
        finally:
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


async def _answers(control: Control) -> bool:
    """The browser server itself answers on a connection the container dialed in: an HTTP status line for `PROBE`."""
    try:
        reader, writer = await control.take(PROBE_TIMEOUT_S)
    except TimeoutError:
        return False
    try:
        writer.write(PROBE)
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), PROBE_TIMEOUT_S)
    except (TimeoutError, OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        return False  # `readline` raises ValueError for a line longer than the reader's limit
    finally:
        writer.close()
    return line.startswith(b"HTTP/1.")


async def wait_ready(control: Control, run: Runner, name: str, timeout: float = READY_TIMEOUT_S) -> None:
    """Wait until the browser server in the container answers (`_answers`); `SandboxError("container_start")` when the
    container ended or the time is up."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await _answers(control):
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
    options = [str(option) for option in host.get("SecurityOpt") or []]
    if "no-new-privileges" not in options:
        faults.append("no_new_privileges")
    if any("unconfined" in option for option in options):
        faults.append("profile_unconfined")
    bounds = {
        "NanoCpus": CPU_COUNT * 10**9,
        "Memory": MEMORY_BYTES,
        "MemorySwap": MEMORY_BYTES,
        "PidsLimit": PROCESS_COUNT,
        "ShmSize": SHM_BYTES,
    }
    if {key: host.get(key) for key in bounds} != bounds or "/tmp" not in (host.get("Tmpfs") or {}):
        faults.append("bounds")
    if host.get("PidMode") or host.get("UTSMode") or host.get("UsernsMode") or host.get("IpcMode") != "private":
        faults.append("namespaces")
    if host.get("Binds") or host.get("Devices") or host.get("VolumesFrom") or host.get("PortBindings"):
        faults.append("host_access")
    mounts = item.get("Mounts")
    wanted = {"Type": "bind", "Source": str(box), "Destination": MOUNT, "RW": False}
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
    if not faults:
        try:
            code, out = await run(["exec", name, "cat", *CGROUP_FILES], DOCKER_TIMEOUT_S)
        except DockerError as error:
            raise SandboxError(error.reason) from None
        faults = [] if code == 0 and cgroup_applied(out) else ["cgroup"]
    if faults:
        log(f"container_unconfined faults={','.join(faults)}")
        raise SandboxError("container_unconfined")


CGROUP_FILES = ("/sys/fs/cgroup/cpu.max", "/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/pids.max")
"""The container's own cgroup files of its bounds (cgroup v2): an engine whose user services lack the delegated
controllers records the bounds but cannot apply them, and these files tell."""


def cgroup_applied(text: str) -> bool:
    """`cpu.max`, `memory.max` and `pids.max` hold exactly the bounds of `LIMITS`."""
    words = text.split()
    if len(words) != 4 or not all(word.isdigit() for word in words):
        return False
    quota, period, memory, pids = (int(word) for word in words)
    return period > 0 and quota == CPU_COUNT * period and memory == MEMORY_BYTES and pids == PROCESS_COUNT


class ContainerSandbox(ProcessSandbox):
    """The browser of one login in its own container (module docstring); its page calls are `ProcessSandbox`'s.
    `screen` is what a check for humans offers to its owner (`login.requests.HumanCheck`), None when the image has no
    VNC server."""

    def __init__(self, manager: Any, context: Any, page: Any, timeout: float, end: Callable[[], Any]) -> None:
        super().__init__(manager, context, page, timeout)
        self.end = end
        self.screen: Screen | None = None

    async def close(self) -> None:
        try:
            await super().close()
        finally:
            await asyncio.shield(asyncio.ensure_future(self.end()))


def helper_argv(command: str) -> list[str]:
    return [VNC_HELPER, command]


def login_screen(run: Runner, spawn: Spawn, name: str) -> VmScreen:
    """The screen of the running container `name`: its helper through `docker exec`, as the container's own
    unprivileged user. `run` is one Docker call, `spawn` a long-lived one with pipes (`Docker.start`). The password
    reaches the helper on stdin only. A call that fails is `ScreenError`, a connection that cannot start `OSError`, as
    from a VM."""

    async def shell(argv: Sequence[str], *, stdin: bytes | None, timeout: float, limit: int) -> ShellResult:
        try:
            code, out = await run(["exec", "--interactive", name, *argv], timeout, stdin=stdin, limit=limit)
        except DockerError as error:  # also more output than `limit`
            raise ScreenError(error.reason) from None
        return ShellResult(code, out.encode(), False)

    async def connect(argv: Sequence[str]) -> Any:
        try:
            return await spawn(["exec", "--interactive", name, *argv])
        except DockerError as error:
            raise ConnectionError(error.reason) from None

    return VmScreen(shell, connect, helper_argv)


SOCKET_PATH_MAX = 103
"""The longest socket path bound here, in bytes: the size of `sun_path` on macOS (104 bytes) less its terminating zero,
a fixed property of the operating system's socket address and no tunable limit; macOS is the stricter of the two
platforms (Linux: 108 bytes)."""


def _private_dir(path: Path) -> bool:
    """`path` is a directory of this account that no other account may enter (not a link)."""
    try:
        found = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(found.st_mode) and found.st_uid == os.getuid() and not found.st_mode & 0o077


def _fits(box: Path) -> bool:
    return all(len(os.fsencode(box / "mount" / name)) <= SOCKET_PATH_MAX for name in (CONTROL_SOCKET, PROXY_SOCKET))


def box_path(workdir: Path, request_id: str, runtime: Path | None = None) -> Path:
    """The login's own directory, with a short name: beside its working directory when the paths of its sockets fit a
    Unix socket address there (`SOCKET_PATH_MAX`); else in the account's runtime directory (`runtime`, by default the
    directory of the rootless engine's socket, `/run/user/<uid>`, which the engine sees as well) when that is private to
    the account; else in the temporary directory when its paths fit there. A working directory under a long home or test
    path thus never makes the bind of a socket fail: where no place fits, the login is refused before anything starts
    (`SandboxError("box_invalid")`). On the Linux runner host (its unit has `PrivateTmp=yes`) the temporary directory is
    practically never reached, because `/run/user/<uid>` is private and short there. The name in the other two places
    also hashes the working directory, so two working directories never share a box there."""
    natural = workdir.parent / ("box-" + hashlib.sha256(request_id.encode()).hexdigest()[:12])
    if _fits(natural):
        return natural
    name = "box-" + hashlib.sha256(os.fsencode(workdir) + b"\0" + request_id.encode()).hexdigest()[:12]
    base = runtime if runtime is not None else rootless_socket().parent
    if _private_dir(base) and _fits(base / name):
        return base / name
    temporary = Path(tempfile.gettempdir()) / name
    if not _fits(temporary):
        raise SandboxError("box_invalid")
    return temporary


@dataclass
class Parts:
    """What one login's container holds open, released by `release` in reverse order."""

    run: Runner
    name: str
    box: Path
    proxy: Proxy | None = None
    control: Control | None = None
    bridge: Bridge | None = None
    started: bool = False

    async def release(self) -> None:
        try:
            if self.bridge is not None:
                await self.bridge.close()
            if self.started:
                await remove(self.run, self.name)
            if self.control is not None:
                await self.control.close()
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
    spawn: Spawn | None = None,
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
    docker = Docker(docker_dir)
    call = run if run is not None else docker.call
    parts = Parts(call, name, box)
    _live.add(name)
    try:
        served = await ready(call, image, machine=machine, version=version)
        if not served:
            log("container_without_vnc")
        await sweep(call, log)
        mount = box / "mount"
        mount.mkdir(mode=0o755)  # the executor's sockets only; mounted read-only, the container writes nothing here
        os.chmod(mount, 0o755)
        parts.proxy = Proxy(mount / PROXY_SOCKET, log, resolve)
        await parts.proxy.start()
        parts.control = Control(mount / CONTROL_SOCKET)
        await parts.control.start()
        token = secrets.token_hex(16)
        parts.started = True
        await _run_container(call, run_argv(name, request_id, image, mount), token)
        log("container_started")
        await check_confined(call, name, mount, log)
        await wait_ready(parts.control, call, name)
        parts.bridge = Bridge(parts.control, token)
        port = await parts.bridge.start()
        sandbox = await _connect(starter, f"ws://127.0.0.1:{port}/{token}", timeout, parts.release)
        if served:
            sandbox.screen = login_screen(call, spawn if spawn is not None else docker.start, name)
        return sandbox
    except BaseException:
        await asyncio.shield(asyncio.ensure_future(parts.release()))
        raise


async def _run_container(call: Runner, argv: list[str], token: str) -> None:
    """`docker run` with the token in the client's environment only, carried to its end even when the login is
    cancelled meanwhile (bounded by `DOCKER_TIMEOUT_S`), so the removal that follows never runs before the engine
    created the container."""
    task = asyncio.ensure_future(call(argv, DOCKER_TIMEOUT_S, env={TOKEN_ENV: token}))
    try:
        code, _ = await asyncio.shield(task)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await task
        raise
    except DockerError as error:
        raise SandboxError(error.reason) from None
    if code != 0:
        raise SandboxError("container_start")


async def _connect(
    starter: Callable[[], Any], endpoint: str, timeout: float, end: Callable[[], Any]
) -> ContainerSandbox:
    """Playwright's connection to the container's browser server. The browser there was launched with the container's
    proxy and a window of `VIEWPORT` (`image/server.js`); every page's context names that proxy and viewport as well."""
    manager = starter()
    proxy = {"server": PROXY_IN_CONTAINER}
    try:
        playwright = await manager.__aenter__()
        browser = await playwright.chromium.connect(endpoint, timeout=timeout * 1000)
        context = await browser.new_context(proxy=proxy, viewport=VIEWPORT)
        page = await context.new_page()
    except Exception as exc:
        with contextlib.suppress(Exception):
            await manager.__aexit__(None, None, None)
        raise SandboxError(type(exc).__name__) from None
    return ContainerSandbox(manager, context, page, timeout, end)
