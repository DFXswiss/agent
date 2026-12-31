"""What the hub reads of a registered environment (ADR-4755): the two anonymous routes `GET /v1/health` and
`GET /v1/health/backup` of its public origin, and what the answers say about the hub, its database, its tunnel and its
backup.

**Outbound rules** (`fetch`): `https` only; the name is resolved once and every address it has must be a public one
(`public`), then the request goes to exactly that address with the name in `Host` and in the TLS check, so a second
answer of the name server changes nothing; no redirect is followed, no proxy of the process is used, no secret is sent;
the whole read ends after `TOTAL_SECONDS`, and an answer of more than `MAX_BODY` bytes or a packed one is
none. Each read has a client and so a connection of its own: a pool knows a connection by its address alone, so two
environments behind one public address could otherwise share one whose TLS check was for the other's name. The name is
resolved on threads of the probe's own (`_names`): a name server that does not answer cannot be interrupted, and the
default threads of the event loop would hold the end of the pass until it does.

**What an answer says** (`health_results`, `backup_result`):

- `200` with the hub's own body: hub, database and tunnel are good.
- `503 unavailable` in the hub's error form: the hub answers and its database fails.
- Any other answer in the hub's error form (such as `429`): the hub and the tunnel are up, nothing is known of the
  database.
- No connection, or an answer that is not the hub's (the page of a gateway, a redirect): hub and tunnel are
  `unreachable`, red. Seen from outside, a tunnel that is down and a hub that is down look the same, so both say "not
  reachable through its public address" and neither says which one it is; the database is `unknown`, grey.
- The backup by the `status` of its answer, `404` (no status directory configured) as `not_measured`, grey.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import httpx

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.loki.client import tls_context
from agent_hub.opssources.store import (
    BACKUP,
    GREEN,
    GREY,
    HUB,
    MAX_LIVE,
    POSTGRES,
    RED,
    TUNNEL,
    YELLOW,
    Result,
)

TOTAL_SECONDS = 8.0
"""The longest read of one route, name resolution and body included."""
MAX_BODY = 16 * 1024
HEALTH_PATH, BACKUP_PATH = "/v1/health", "/v1/health/backup"
ORIGIN_RE = re.compile(
    r"https://(?=[a-z0-9.-]{4,253}(?::|\Z))[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+(?::[1-9][0-9]{0,4})?"
)
"""`https://<name>[:<port>]` in lower case, the name with a dot, without a path, a user or a query."""
OK, UNREACHABLE, UNKNOWN, FAILING = "ok", "unreachable", "unknown", "failing"
NOT_MEASURED = "not_measured"
BACKUP_COLOURS: Mapping[str, str] = {"ok": GREEN, "degraded": YELLOW, "stale": RED, "failed": RED, "unknown": GREY}
"""The colour of each `status` of `GET /v1/health/backup` (`agent_hub.health.backup`)."""
NAT64 = ipaddress.ip_network("64:ff9b::/96")

transport: httpx.AsyncBaseTransport | None = None
"""The transport of the probe's clients; None: the network. Tests set one."""
_names = ThreadPoolExecutor(max_workers=MAX_LIVE, thread_name_prefix="ops-probe-name")
"""Where names are resolved (module docstring): a thread for each environment of a pass."""


def origin_valid(origin: str) -> bool:
    """`origin` is one an environment may be registered with (`ORIGIN_RE`, a port up to 65535)."""
    if ORIGIN_RE.fullmatch(origin) is None:
        return False
    port = origin.removeprefix("https://").partition(":")[2]
    return not port or int(port) <= 65535


def public(address: str) -> bool:
    """`address` is a public unicast address: no private, loopback, link-local, multicast or reserved one, also not
    inside an IPv6 form that carries an IPv4 address."""
    try:
        found = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(found, ipaddress.IPv6Address) and (
        found.ipv4_mapped is not None or found.sixtofour is not None or found.teredo is not None or found in NAT64
    ):
        return False
    return found.is_global and not found.is_multicast and not found.is_reserved


async def resolve(host: str, port: int) -> list[str]:
    """The addresses of `host`, IPv4 first; a caller that stops waiting goes on at once (`_names`)."""
    look = partial(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    found = await asyncio.get_running_loop().run_in_executor(_names, look)
    return [str(entry[4][0]) for entry in sorted(found, key=lambda entry: entry[0] != socket.AF_INET)]


Resolve = Callable[[str, int], Awaitable[list[str]]]


@dataclass(frozen=True)
class Answer:
    """The status and the JSON object of an answer; `body` None when it is no JSON object."""

    status: int
    body: Mapping[str, Any] | None

    @property
    def error(self) -> str | None:
        """The code of an answer in the hub's error form, None for any other."""
        code = None if self.body is None or self.status < 400 else self.body.get("error")
        return code if isinstance(code, str) else None


async def _read(origin: str, path: str, resolver: Resolve) -> Answer | None:
    parts = urlsplit(origin)
    host, port = str(parts.hostname), parts.port or 443
    addresses = await resolver(host, port)
    if not addresses or not all(public(address) for address in addresses):
        return None
    url = httpx.URL(scheme="https", host=addresses[0], port=port, path=path)
    headers = {"Host": parts.netloc, "Accept": "application/json", "Accept-Encoding": "identity"}
    async with (
        httpx.AsyncClient(
            transport=transport,
            timeout=TOTAL_SECONDS,
            follow_redirects=False,
            trust_env=False,
            verify=tls_context(),  # one per process, not one per client
        ) as client,
        client.stream("GET", url, headers=headers, extensions={"sni_hostname": host}) as response,
    ):
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            return None  # `aiter_bytes` decodes: a small packed answer could grow far past `MAX_BODY`
        raw = b""
        async for chunk in response.aiter_bytes():
            raw += chunk
            if len(raw) > MAX_BODY:
                return None
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    return Answer(response.status_code, body if isinstance(body, dict) else None)


async def fetch(origin: str, path: str, resolver: Resolve) -> Answer | None:
    """The answer of `origin` at `path` under the outbound rules (module docstring); None when there is none."""
    try:
        async with asyncio.timeout(TOTAL_SECONDS):
            return await _read(origin, path, resolver)
    except (OSError, UnicodeError, httpx.HTTPError, httpx.InvalidURL):  # TimeoutError is an OSError
        return None


def health_results(answer: Answer | None, now: datetime) -> list[Result]:
    """The results of the hub, its database and its tunnel from the answer of `GET /v1/health` (module docstring)."""
    body = None if answer is None else answer.body
    good = answer is not None and answer.status == 200 and body is not None and body.get("ok") is True
    if good:
        database = Result(POSTGRES, OK, GREEN, {}, now)
    elif answer is not None and answer.error is not None:
        failing = answer.status == 503 and answer.error == "unavailable"
        database = Result(POSTGRES, FAILING if failing else UNKNOWN, RED if failing else GREY, {}, now)
    else:
        return [
            Result(HUB, UNREACHABLE, RED, {}, now),
            Result(POSTGRES, UNKNOWN, GREY, {}, now),
            Result(TUNNEL, UNREACHABLE, RED, {}, now),
        ]
    return [Result(HUB, OK, GREEN, {}, now), database, Result(TUNNEL, OK, GREEN, {}, now)]


def _backup_time(text: object) -> str | None:
    """A time of the backup's answer as the hub writes one, None for anything else."""
    try:
        return format_time(parse_time(text))
    except CryptoError:
        return None


def backup_result(answer: Answer | None, now: datetime) -> Result:
    """The result of the backup from the answer of `GET /v1/health/backup` (module docstring); its value names the time
    of the last good backup where the answer has one."""
    if answer is None or answer.body is None:
        return Result(BACKUP, UNKNOWN, GREY, {}, now)
    if answer.status == 404 and answer.error == "not_found":
        return Result(BACKUP, NOT_MEASURED, GREY, {}, now)
    state: object = answer.body if answer.status == 200 else None
    if answer.status == 503 and answer.error == "backup_unhealthy":
        state = answer.body.get("detail")
    status = state.get("status") if isinstance(state, dict) else None
    if not isinstance(state, dict) or not isinstance(status, str) or status not in BACKUP_COLOURS:
        return Result(BACKUP, UNKNOWN, GREY, {}, now)
    last = _backup_time(state.get("last_success_at"))
    colour = BACKUP_COLOURS[status]
    if last is None and colour == GREEN:  # good data names the backup it speaks of
        return Result(BACKUP, UNKNOWN, GREY, {}, now)
    return Result(BACKUP, status, colour, {} if last is None else {"last_success_at": last}, now)


async def probe(origins: list[str], clock: Callable[[], datetime]) -> list[list[Result] | Exception]:
    """The results of each origin, in their order, or the unexpected error its read ended with, which leaves the others
    alone. All are read side by side, so a pass ends after two reads at the latest however many do not answer."""
    resolver = resolve

    async def one(origin: str) -> list[Result] | Exception:
        try:
            health = await fetch(origin, HEALTH_PATH, resolver)
            results = health_results(health, clock())
            backup = None if health is None else await fetch(origin, BACKUP_PATH, resolver)
            return [*results, backup_result(backup, clock())]
        except Exception as failure:
            return failure

    return list(await asyncio.gather(*(one(origin) for origin in origins)))
