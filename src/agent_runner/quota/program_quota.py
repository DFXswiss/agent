"""Quota polling of the second agent program's subscription login (`openai_subscription`; owner decision of 2026-12-14:
its credentials are handled exactly like the first program's, so its quota is read like the first program's,
`quota.subscription`).

`ProgramQuotaPoller.tick(desired, now)` (task `quota`, beside `subscription.SubscriptionPoller` and after the renewal
of the same logins, `program_renewal.ProgramRenewer`) reads the usage endpoint `config.PROGRAM_USAGE_URL` for every
owner that is due:

- **where**: only on a central executor (`agent_runner.central.role.acting` by the desired state; ADR-538 section 1:
  the central executor runs on the hub host). On any other device - every device that provides VMs - the poller reads
  nothing: it never opens the login, never fetches its record for a read and never asks the endpoint (rule E-62;
  decision of 2026-12-22, variant B, ADR-1027: decision A of KONZEPT E-78 allows no further extension). The hub
  refuses such a reading from any other device as well (`agent_hub.usage.binding.family_refused`). Without a central
  executor nothing reads that quota and the hub keeps no quota limit of it; limits come from the provider's `429`
  answers;
- **who**: the owners named in `quota_poll_owners` of the last desired state (the hub's one election of the device that
  measures and renews an owner's subscriptions, `agent_hub.usage.polling`) whose `openai_subscription` record this
  device holds; an owner whose record is not cached here is fetched from the hub at most once per `POLL_S`;
- **towards which hub**: only one that accepts the item's `family` (`subscriptions.api >= FAMILY_API`); an older hub
  would refuse the item form, so nothing is read for it;
- **when**: as the first program's subscription, every `POLL_S` per owner; after `429` not before `max(Retry-After,
  300 s)`; after a refusal of the login (`refused`) the record version is not read again for `UNAVAILABLE_S` (a new
  login is read at once);
- **how**: `GET` with the header set the pinned program's own client sends (tag `rust-v0.166.0`,
  `codex-rs/backend-client/src/client.rs` lines 257 and 294-313): its `User-Agent` (`user_agent`, the form of
  `codex-rs/login/src/auth/default_client.rs` lines 152-178 for the pinned version `config.PROGRAM_VERSION`, with the
  host's operating system as the client's `os_info` names it, `os_part`: a Linux distribution by `/etc/os-release`),
  `Authorization: Bearer <access token>` and `ChatGPT-Account-Id: <account>` (the record's account,
  `provision.owner_account`) - no `Accept` of its own; 8 s timeout, no redirects. The record is opened for this
  request only (`credentials.cache.opened`); the token and the account are never logged, stored or put into an error
  or an item;
- **result**: `200` with a valid document -> `parsers.program_windows` -> one outbox item `quota {owner_id, family:
  "openai", windows, fetched_at}` (none when the document names no window); a refusal of the login - `401`, or a
  `403` whose body is the endpoint's JSON error (`refused`) - -> `quota {owner_id, family, unavailable: true,
  fetched_at}`; a `403` with any other body (a page of an edge in front of the endpoint, a challenge) says nothing
  about the login and is a failed read like a malformed document, another status or a transport error: logged
  (status or error type only) and read again after the interval.
- **no limits** (KONZEPT E-73, ADR-818 section 6): a reading marks nothing on this device; the hub keeps the readings
  under the family's own key (`own:<family>:<owner>`, `agent_hub.models.limits.own_key`) and decides from them.
"""

from __future__ import annotations

import platform
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from agent_runner.central import role
from agent_runner.config import PROGRAM_USAGE_URL, PROGRAM_VERSION
from agent_runner.credentials import cache
from agent_runner.model import provision
from agent_runner.orgs.db import session as store_session
from agent_runner.quota.further import owners
from agent_runner.quota.parsers import UsageInvalid, program_windows
from agent_runner.quota.reader import ClientFactory, backoff, default_client
from agent_runner.quota.subscription import POLL_S, UNAVAILABLE_S, OwnerState
from agent_runner.sessions.records import time_text
from agent_runner.sync.runtime import runtime

KIND = provision.CREDENTIAL_KINDS[provision.OPENAI]["subscription"]
FAMILY = provision.OPENAI
FAMILY_API = 8
"""`subscriptions.api` from which the hub accepts `quota.family` (`contracts/api/device-state.response.json`,
`agent_hub.subscriptions.device_state`)."""
ACCOUNT_HEADER = "ChatGPT-Account-Id"
"""The header name the pinned client sends the account with (`codex_http_client::CHATGPT_ACCOUNT_ID_HEADER`); HTTP
header names compare without case, so it is the gateway's `provision.ACCOUNT_HEADER`."""
ATTRIBUTE = "quota_program_poller"
ORIGINATOR = "codex_cli_rs"
"""The pinned client's default originator, the first word of its `User-Agent` (`default_client.rs` line 42)."""
TERMINAL = "unknown"
"""The terminal word of the `User-Agent` without a terminal (`codex-rs/terminal-detection/src/lib.rs` line 192): the
daemon has none."""
OS_NAMES = {"Darwin": "Mac OS"}
"""`platform.system()` -> the operating system's name in the `User-Agent` for a system that is no Linux
(`os_info::Type` `Macos`, shown `Mac OS`); a Linux host is named by its distribution (`LINUX_TYPES`)."""
OS_RELEASE = Path("/etc/os-release")
LINUX_TYPES = {
    "almalinux": "AlmaLinux",
    "alpine": "Alpine Linux",
    "amzn": "Amazon Linux AMI",
    "arch": "Arch Linux",
    "centos": "CentOS",
    "debian": "Debian",
    "fedora": "Fedora",
    "linuxmint": "Linux Mint",
    "ol": "Oracle Linux",
    "opensuse-leap": "openSUSE",
    "opensuse-tumbleweed": "openSUSE",
    "rhel": "Red Hat Enterprise Linux",
    "rocky": "Rocky Linux",
    "sles": "SUSE Linux Enterprise Server",
    "ubuntu": "Ubuntu",
}
"""`ID` of `/etc/os-release` -> the name `os_info` shows for it (its `linux/file_release.rs`, the `ID` match, and the
`Display` of `os_type.rs`), for the common distributions; any other `ID` - and a host without the file - is
`Linux Unknown`: `os_info` (3.14.0, the version the client pins) falls back to `Type::Linux` with `Version::Unknown`,
which the client formats `{} {}`."""
LINUX = "Linux"


def _release(path: Path) -> dict[str, str]:
    """The `KEY=value` lines of an `os-release` file (quotes removed); empty when it cannot be read."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    found: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            found[key] = value.strip().strip("\"'")
    return found


def os_version(text: str) -> str:
    """`os_info::Version::from_string` shown (its `version.rs`): `Unknown` for an empty string, `major.minor.patch`
    for a semantic version of at most three numbers (missing parts 0: `24.04` -> `24.4.0`, `12` -> `12.0.0`), else
    the string itself."""
    if not text:
        return "Unknown"
    parts = text.strip().split(".")
    while parts and parts[-1] == "":
        parts.pop()  # `split_terminator`: no empty part after a final dot
    numbers = [*parts[:1], *[*parts[1:], "0", "0"][:2]]
    if not parts or len(parts) > 3 or not all(part.isascii() and part.isdigit() for part in numbers):
        return text
    return ".".join(str(int(part)) for part in numbers)


def os_part(os_release: Path = OS_RELEASE) -> str:
    """The operating system of the `User-Agent` as `os_info` names it (module docstring): on Linux the distribution
    and its `VERSION_ID` (`LINUX_TYPES`, `os_version`), else `Linux Unknown`; on macOS `Mac OS <version>`."""
    system = platform.system()
    if system == "Linux":
        release = _release(os_release)
        name = LINUX_TYPES.get(release.get("ID", ""))
        if name is None:
            return f"{LINUX} Unknown"  # `Type::Linux` with `Version::Unknown`, shown `{} {}`
        return f"{name} {os_version(release.get('VERSION_ID', ''))}"
    version = platform.mac_ver()[0] if system == "Darwin" else platform.release()
    return f"{OS_NAMES.get(system, system or 'Unknown')} {version or 'Unknown'}"


def user_agent(os_release: Path = OS_RELEASE) -> str:
    """The `User-Agent` the pinned client sends: `<originator>/<version> (<os> <os version>; <architecture>)
    <terminal>` (`default_client.rs` lines 152-178), for the pinned version (`config.PROGRAM_VERSION`) on this host."""
    host = f"{os_part(os_release)}; {platform.machine() or 'unknown'}"
    return f"{ORIGINATOR}/{PROGRAM_VERSION} ({host}) {TERMINAL}"


def refused(response: httpx.Response) -> bool:
    """The endpoint refused the login (module docstring): a `401`, or a `403` whose body is the endpoint's JSON error
    (an object naming `error` or `detail`); a `403` with any other body is no answer about the login."""
    if response.status_code == 401:
        return True
    if response.status_code != 403:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and ("error" in body or "detail" in body)


def accepted(desired: Mapping[str, Any] | None) -> bool:
    """The hub accepts `quota.family` (`subscriptions.api >= FAMILY_API`, module docstring)."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= FAMILY_API


@dataclass(frozen=True, repr=False)
class Login:
    """What one read sends: the access token and the account; memory only, never shown."""

    token: str
    account: str

    def __repr__(self) -> str:
        return "Login(<redacted>)"

    def headers(self) -> dict[str, str]:
        """The header set of the pinned client's read (module docstring)."""
        return {"User-Agent": user_agent(), "Authorization": f"Bearer {self.token}", ACCOUNT_HEADER: self.account}


@dataclass
class ProgramQuotaPoller:
    context: Any
    url: str = PROGRAM_USAGE_URL
    client: ClientFactory = default_client
    owners: dict[str, OwnerState] = field(default_factory=dict)
    fetched: dict[str, float] = field(default_factory=dict)
    """Owner -> the last fetch of a named owner's record that was not cached (the `now` of `tick`)."""
    central: Callable[[Any, Mapping[str, Any] | None], bool] = role.acting
    """Whether this installation is a central executor now by the desired state (`agent_runner.central.role.acting`);
    only then does the poller read (module docstring, "where")."""

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.quota {text}\n")
        self.context.log.flush()

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        if not accepted(desired) or not self.central(self.context, desired):
            self.owners.clear()  # no read here: neither the login is opened nor the endpoint asked (module docstring)
            self.fetched.clear()
            return
        named = owners(desired)
        for owner in [name for name in self.fetched if name not in named]:
            del self.fetched[owner]
        for owner in [name for name in self.owners if name not in named]:
            del self.owners[owner]
        for owner in named:
            try:
                version = await self._version(owner, now)
                if version is not None:
                    await self._due(owner, version, now)
            except Exception as exc:  # one owner never stops the others
                self.line(f"program_poll_failed owner={owner} error={type(exc).__name__}")

    async def _version(self, owner: str, now: float) -> int | None:
        """The version of the owner's cached record, fetched from the hub at most once per `POLL_S` when it is not
        cached here (module docstring); None without one."""
        async with store_session(self.context.pool) as conn:
            current = await cache.cached(conn, owner, KIND)
        if current is None and now - self.fetched.get(owner, -POLL_S) >= POLL_S:
            self.fetched[owner] = now
            try:
                if await cache.fetch(self.context, owner, KIND) is not None:
                    async with store_session(self.context.pool) as conn:
                        current = await cache.cached(conn, owner, KIND)
            except Exception as exc:
                self.line(f"program_credential_fetch_failed owner={owner} error={type(exc).__name__}")
        return None if current is None else int(current[0])

    async def _due(self, owner: str, version: int, now: float) -> None:
        state = self.owners.setdefault(owner, OwnerState())
        if state.unavailable_version is not None:
            if state.unavailable_version == version and now < state.unavailable_until:
                return
            # a new login (record version) or the 24 h are over: read again now
        elif now < state.next_at:
            return
        await self.poll(owner, state, now, version)

    async def _login(self, owner: str) -> Login | None:
        """The owner's access token and account, opened for this read only; None when the record does not open or is
        no login that can be read (no token or no account)."""
        try:
            async with cache.opened(self.context, owner, KIND) as body:
                token = provision.owner_secret(KIND, body)
                account = provision.owner_account(KIND, body)
        except cache.CredentialUnavailable as exc:
            self.line(f"program_credential_unusable owner={owner} reason={exc.reason}")
            return None
        if token is None or account is None:
            self.line(f"program_login_unreadable owner={owner}")
            return None
        return Login(token, account)

    async def poll(self, owner: str, state: OwnerState, now: float, version: int) -> None:
        state.next_at = now + POLL_S
        state.unavailable_version = None
        login = await self._login(owner)
        if login is None:
            return
        try:
            async with self.client() as client:
                response = await client.get(self.url, headers=login.headers())
        except httpx.HTTPError as exc:
            self.line(f"program_poll_failed owner={owner} error={type(exc).__name__}")
            return
        await self.answer(owner, state, response, now, version)

    async def answer(self, owner: str, state: OwnerState, response: httpx.Response, now: float, version: int) -> None:
        """Act on the endpoint's answer (module docstring); `version` is the record version whose token was sent."""
        status = response.status_code
        if refused(response):
            state.unavailable_version = version
            state.unavailable_until = now + UNAVAILABLE_S
            state.settled_at = now
            self.line(f"program_quota_unavailable owner={owner} status={status}")
            await self.enqueue({"owner_id": owner, "family": FAMILY, "unavailable": True, "fetched_at": time_text(now)})
            return
        if status == 429:
            state.next_at = state.limited_until = now + backoff(response, now)
            self.line(f"program_rate_limited owner={owner}")
            return
        if status != 200:
            self.line(f"program_poll_failed owner={owner} status={status}")
            return
        try:
            windows = program_windows(response.json())
        except (UsageInvalid, ValueError) as exc:
            detail = exc.field if isinstance(exc, UsageInvalid) else "json"
            self.line(f"program_usage_invalid owner={owner} field={detail}")
            return
        state.settled_at = now
        if not windows:
            self.line(f"program_no_windows owner={owner}")
            return
        item = {"owner_id": owner, "family": FAMILY, "windows": windows, "fetched_at": time_text(now)}
        if await self.enqueue(item):
            self.line(f"program_reported owner={owner} windows={len(windows)}")

    async def enqueue(self, item: dict[str, Any]) -> bool:
        """One `quota` outbox item; False without a sync runtime (not enrolled)."""
        sync = runtime(self.context)
        if sync is None:
            return False
        async with store_session(self.context.pool) as conn, conn.transaction():
            await sync.enqueue(conn, "quota", item)
        sync.pusher.notify()
        return True


def poller(context: Any) -> ProgramQuotaPoller:
    """The poller of this daemon (one per context)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, ProgramQuotaPoller):
        return found
    created = ProgramQuotaPoller(context=context)
    setattr(context, ATTRIBUTE, created)
    return created
