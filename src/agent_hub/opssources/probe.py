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

- `200` with every field of the hub's own body (`ok`, `version`, `commit`): hub, database and tunnel are good.
- `503 unavailable` in the hub's error form: the hub answers and its database fails.
- `429 rate_limited` in the hub's error form: the hub and the tunnel are up, nothing is known of the database.
- No connection, or an answer that is not the hub's (the page or the JSON of a gateway, a redirect, a body without one
  of the fields, a refusal this route of the hub never gives): hub and tunnel are `unreachable`, red. Seen from outside,
  a tunnel that is down and a hub that is down look the same, so both say "not reachable through its public address" and
  neither says which one it is; the database and the backup are `unknown`, grey, and the backup is not asked for.
- The backup by the `status` of its answer, `404` (no status directory configured) as `not_measured`, grey. An answer
  that contradicts itself is `unknown`, grey: a healthy status in a refusal or an unhealthy one in a `200`, or a healthy
  one the rule of the hub would not give for the rest of the answer (`_healthy`). An unhealthy status needs no proof.

Every body is closed, as its contract and `agent_hub.errors.error_body` have it: one with any other field is not the
hub's.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import httpx

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import DETAIL_KEYS
from agent_hub.health import backup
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
VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}|unknown")
"""`version` and `commit` of `GET /v1/health`, as its contract has them."""
HEALTH_FIELDS = frozenset({"ok", "version", "commit"})
BACKUP_FIELDS = frozenset(backup.UNREADABLE.body())
"""Every field of the two answers; neither has another one."""
REFUSALS = frozenset({(503, "unavailable"), (429, "rate_limited")})
"""The refusals the hub gives on `GET /v1/health`; every other one comes from something in front of it."""
BACKUP_AGE = timedelta(seconds=backup.STALE_AFTER_SECONDS)
BACKUP_SLACK = timedelta(seconds=backup.CLOCK_SKEW_SECONDS)
"""How old the last good backup behind a healthy status may be by the rule of the hub that answers, and the slack for
the clocks of the two hubs and an answer a cache kept."""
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
        """The code of an answer in the hub's error form (`error` and maybe `detail`, an object of the known keys, and
        nothing else), None for any other."""
        if self.body is None or self.status < 400 or not self.body.keys() <= {"error", "detail"}:
            return None
        detail = self.body.get("detail", {})
        if not isinstance(detail, dict) or not detail.keys() <= DETAIL_KEYS:
            return None
        code = self.body.get("error")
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


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _good(answer: Answer) -> bool:
    """The `200` of `GET /v1/health` with every field of its contract and no other."""
    body = answer.body
    return (
        answer.status == 200
        and body is not None
        and body.keys() == HEALTH_FIELDS
        and body.get("ok") is True
        and _matches(VERSION_RE, body.get("version"))
        and _matches(COMMIT_RE, body.get("commit"))
    )


def health_results(answer: Answer | None, now: datetime) -> list[Result]:
    """The results of the hub, its database and its tunnel from the answer of `GET /v1/health` (module docstring)."""
    if answer is not None and _good(answer):
        database = Result(POSTGRES, OK, GREEN, {}, now)
    elif answer is not None and (answer.status, answer.error) in REFUSALS:
        failing = answer.status == 503
        database = Result(POSTGRES, FAILING if failing else UNKNOWN, RED if failing else GREY, {}, now)
    else:
        return [
            Result(HUB, UNREACHABLE, RED, {}, now),
            Result(POSTGRES, UNKNOWN, GREY, {}, now),
            Result(TUNNEL, UNREACHABLE, RED, {}, now),
        ]
    return [Result(HUB, OK, GREEN, {}, now), database, Result(TUNNEL, OK, GREEN, {}, now)]


def _backup_time(text: object) -> datetime | None:
    """A time of the backup's answer, None for anything else."""
    try:
        return parse_time(text)
    except CryptoError:
        return None


def _healthy(state: Mapping[str, Any], status: str, now: datetime) -> bool:
    """A healthy `status` of the backup is borne out by the rest of its answer, by the rule `agent_hub.health.backup` gives
    it: the fields are those of the contract, each reason is a known one, named once and for no worse status, the last
    good backup is neither too old nor in the future, the last dump not in the future, and the space says the same
    (`_space_told`)."""
    reasons, last, dump = state.get("reasons"), _backup_time(state.get("last_success_at")), state.get("last_dump_at")
    dumped = _backup_time(dump)
    latest = now + BACKUP_SLACK
    return (
        state.keys() == BACKUP_FIELDS
        and isinstance(reasons, list)
        and all(isinstance(reason, str) and reason in backup.REASON_STATE for reason in reasons)
        and len(set(reasons)) == len(reasons)
        and all(_rank(backup.REASON_STATE[reason]) <= _rank(status) for reason in reasons)
        and last is not None
        and now - BACKUP_AGE - BACKUP_SLACK <= last <= latest
        and (dump is None or (dumped is not None and dumped <= latest))
        and _space_told(status, reasons, state["generations_fit"])
    )


def _space_told(status: str, reasons: Sequence[str], fit: object) -> bool:
    """Whether a healthy `status` follows from the further full backups that `fit`: `ok` from at least
    `backup.MIN_GENERATIONS`, `degraded` from fewer, which is `space_low`. Where their number is not known,
    `space_unknown` says so, and either status may follow."""
    if fit is None:
        return backup.SPACE_UNKNOWN in reasons
    # the JSON of Python may hold `NaN` and `Infinity`
    if isinstance(fit, bool) or not isinstance(fit, int | float) or not 0 <= fit < math.inf:
        return False
    enough = fit >= backup.MIN_GENERATIONS
    return enough if status == backup.OK else not enough and backup.SPACE_LOW in reasons


def _rank(status: str) -> int:
    return backup.SEVERITY.index(status)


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
    healthy = status in backup.HEALTHY
    if healthy != (answer.status == 200) or (healthy and not _healthy(state, status, now)):
        return Result(BACKUP, UNKNOWN, GREY, {}, now)
    last = _backup_time(state.get("last_success_at"))
    value = {} if last is None else {"last_success_at": format_time(last)}
    return Result(BACKUP, status, BACKUP_COLOURS[status], value, now)


async def probe(origins: list[str], clock: Callable[[], datetime]) -> list[list[Result] | Exception]:
    """The results of each origin, in their order, or the unexpected error its read ended with, which leaves the others
    alone. All are read side by side, so a pass ends after two reads at the latest however many do not answer."""
    resolver = resolve

    async def one(origin: str) -> list[Result] | Exception:
        try:
            health = await fetch(origin, HEALTH_PATH, resolver)
            results = health_results(health, clock())
            # behind an address that does not answer as the hub, no word about its backup is the hub's either
            reached = results[0].state == OK
            return [*results, backup_result(await fetch(origin, BACKUP_PATH, resolver) if reached else None, clock())]
        except Exception as failure:
            return failure

    return list(await asyncio.gather(*(one(origin) for origin in origins)))
