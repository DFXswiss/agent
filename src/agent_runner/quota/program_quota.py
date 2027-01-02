"""Quota polling of the second agent program's subscription login (`openai_subscription`; owner decision of 2026-12-14:
its credentials are handled exactly like the first program's, so its quota is read like the first program's,
`quota.subscription`).

`ProgramQuotaPoller.tick(desired, now)` (task `quota`, beside `subscription.SubscriptionPoller` and after the renewal
of the same logins, `program_renewal.ProgramRenewer`) reads the usage endpoint `config.PROGRAM_USAGE_URL` for every
record that is due - every `openai_subscription` record of an owner is measured alike, each by its ID:

- **where**: on the device the hub elected for the owner, as the first program's quota: a central executor wherever one
  is eligible, else the owner's elected online device (`agent_hub.usage.polling`, one election for both programs). A hub
  that takes the reading from every device it elects says so (`subscriptions.family_elected`, `here`); an older hub
  refuses it from any device but a central executor, so towards it only a central executor reads;
- **who**: the owners named in `quota_poll_owners` of the last desired state (the hub's one election of the device that
  measures and renews an owner's subscriptions, `agent_hub.usage.polling`), and of each every record this device
  caches: the one of `credentials.cache` (fetched from the hub at most once per `POLL_S` when it is not cached here)
  and those of `credentials.subscriptions`, which the renewal's list and the change notices keep current;
- **towards which hub**: only one that accepts the item's `family` (`subscriptions.api >= FAMILY_API`); an older hub
  would refuse the item form, so nothing is read for it. One below `RECORDS_API` takes no record ID with it: there
  only the record of `credentials.cache` is read and reported without its ID, as before;
- **when**: as the first program's subscriptions (`further.FurtherPoller`), every `POLL_S` per record; a version this
  device has not read yet - a new record, a new login, a renewal - at once; after `429` not before `max(Retry-After,
  300 s)` from the arrival of that answer (`waited`), also for a new version; a login the address round has not judged
  yet is measured once it has, as every login of the first program (`need.waits`; `quota.after_login` runs a whole
  round at once for a new login); a refusal of the login (`refused`) holds nothing back, so a passing one ends with the
  next reading. When the first reading of a version fails for a passing reason (a transport error, another status, an
  invalid document or one without windows) it is tried again after `renewal.EARLY_RETRY_S`, once until a reading
  settles, then with every round; a record that does not open yet (its key is not synced) is tried again at the next
  tick;
- **how**: `GET` with the header set the pinned program's own client sends (tag `rust-v0.166.0`,
  `codex-rs/backend-client/src/client.rs` lines 257 and 294-313): its `User-Agent` (`user_agent`, the form of
  `codex-rs/login/src/auth/default_client.rs` lines 152-178 for the pinned version `config.PROGRAM_VERSION`, with the
  host's operating system as the client's `os_info` names it, `os_part`: a Linux distribution by `/etc/os-release`),
  `Authorization: Bearer <access token>` and `ChatGPT-Account-Id: <account>` (the record's account,
  `provision.owner_account`) - no `Accept` of its own; 8 s timeout, no redirects. The record is opened for this
  request only (`credentials.subscriptions.opened`); the token and the account are never logged, stored or put into an
  error or an item;
- **result**: `200` with a valid document -> `parsers.program_windows` -> one outbox item `quota {owner_id, family:
  "openai", subscription_id, account_ref, windows, fetched_at}` (none when the document names no window); a refusal of
  the login - `401`, or a `403` whose body is the endpoint's JSON error (`refused`) - -> `quota {owner_id, family,
  subscription_id, unavailable: true, fetched_at}`; a `403` with any other body (a page of an edge in front of the
  endpoint, a challenge) says nothing about the login and is a failed read like a malformed document, another status
  or a transport error: logged (status or error type only) and read again after the interval (the first reading of a
  version earlier, above), and its cause is told to the hub (`quota.outcome`).
- **whose account**: the reading names the login's account (`account_ref`, `quota.program_account.ref_of`: read from the
  opened record, no request of its own) only towards a hub of `ACCOUNT_API`, as `quota.account` does for the first
  program;
- **need**: every reading that settled - windows, a refusal, or a login that cannot be read - is handed to the renewal
  of the same logins (`settle`, `program_renewal.ProgramRenewer.usage_settled`), which reports by record ID what the
  login needs in an item of its own; after a `401` it renews the login once first, and then the new version is read
  instead of reporting the refusal; while that renewal fails for a passing reason no refusal is reported, only the
  cause of the missing reading, and the login is read again after `EARLY_RETRY_S`, then with its round; a `403` names
  no need, so only the item above is sent and the record stays in service (`quota.need`); a record that does not open
  in this read hands nothing over;
- **no limits** (KONZEPT E-73, ADR-818 section 6): a reading marks nothing on this device; the hub keeps the readings
  under each record's own keys (`agent_hub.subscriptions.store.record_keys`) and decides from them.
"""

from __future__ import annotations

import platform
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from agent_runner.central import role
from agent_runner.config import PROGRAM_USAGE_URL, PROGRAM_VERSION
from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.subscriptions import Subscription
from agent_runner.model import provision
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import ahead, need, outcome, program_account, unopened
from agent_runner.quota import reading as read_of
from agent_runner.quota.further import owners
from agent_runner.quota.parsers import UsageInvalid, program_windows
from agent_runner.quota.reader import ClientFactory, backoff, default_client
from agent_runner.quota.renewal import EARLY_RETRY_S, Outcome
from agent_runner.quota.subscription import POLL_S, OwnerState
from agent_runner.sessions.records import time_text
from agent_runner.sync.runtime import runtime

KIND = provision.CREDENTIAL_KINDS[provision.OPENAI]["subscription"]
FAMILY = provision.OPENAI
FAMILY_API = 8
"""`subscriptions.api` from which the hub accepts `quota.family` (`contracts/api/device-state.response.json`,
`agent_hub.subscriptions.device_state`)."""
RECORDS_API = 10
"""`subscriptions.api` from which the hub accepts `quota.family` together with the `subscription_id` of the record."""
ACCOUNT_API = 11
"""`subscriptions.api` from which the hub accepts `quota.family` together with `quota.account_ref`."""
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


def _level(desired: Mapping[str, Any] | None) -> int:
    """`subscriptions.api` of the desired state, 0 without one."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return version if isinstance(version, int) and not isinstance(version, bool) else 0


def accepted(desired: Mapping[str, Any] | None) -> bool:
    """The hub accepts `quota.family` (`subscriptions.api >= FAMILY_API`, module docstring)."""
    return _level(desired) >= FAMILY_API


def by_id(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes the reading of each record by its ID (`subscriptions.api >= RECORDS_API`, module docstring)."""
    return _level(desired) >= RECORDS_API


def here(context: Any, desired: Mapping[str, Any] | None) -> bool:
    """This device reads the quota the hub elects it for (module docstring, "where"): towards a hub that takes the
    reading from every device it elects, else only as a central executor (`agent_runner.central.role.acting`)."""
    found = None if desired is None else desired.get("subscriptions")
    if isinstance(found, Mapping) and found.get("family_elected") is True:
        return True
    return role.acting(context, desired)


def by_account(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes the account of a reading (`subscriptions.api >= ACCOUNT_API`, module docstring)."""
    return _level(desired) >= ACCOUNT_API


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


SPENT = len(EARLY_RETRY_S) + 1


@dataclass
class RecordState(OwnerState):
    """The schedule of one record (module docstring, "when")."""

    owner: str = ""
    read: int | None = None
    """The version of the last read whose record opened; another version is read at once."""
    sig: str | None = None
    """The signature of that record: another one of the same version is a login its owner stored again under the same
    ID, since every other write of a record makes a new version."""
    failures: int | None = None
    """The passing failures of the first reading of the version so far, None once it settled, `SPENT` once its early
    tries are used up (no new ones until a reading settles)."""
    unopened: tuple[subscriptions.State, bool] | None = None
    """The login that did not open in the last read (logged once per login), None when it opened."""
    ref: str | None = None
    """The account of the login the last read sent (`program_account.ref_of`), None for one that names none."""
    ends: float | None = None
    """When that login itself ends (`need.ends_of`)."""


@dataclass
class ProgramQuotaPoller:
    context: Any
    url: str = PROGRAM_USAGE_URL
    client: ClientFactory = default_client
    records: dict[str, RecordState] = field(default_factory=dict)
    """Record ID -> its schedule."""
    desired: Mapping[str, Any] | None = None
    """The desired state of the last `tick`."""
    named: bool = False
    """The hub takes the reading of a record by its ID (`by_id` of the last `tick`)."""
    told: bool = False
    """The hub takes the cause of a read without a reading (`outcome.accepted` of the last `tick`)."""
    accounts: bool = False
    """The hub takes the account of a reading (`by_account` of the last `tick`)."""
    fetched: dict[str, float] = field(default_factory=dict)
    """Owner -> the last fetch of a named owner's record that was not cached (the `now` of `tick`)."""
    central: Callable[[Any, Mapping[str, Any] | None], bool] = here
    """Whether this device reads the quota of the owners the desired state names it for (`here`);
    only then does the poller read (module docstring, "where")."""
    clock: Callable[[], float] = time.monotonic
    """Seconds that only run forward: how long the round has taken when an answer arrives (`waited`)."""
    began: float | None = None
    """The `clock` at the start of the running round."""
    settle: Callable[[Subscription, float, int | None], Awaitable[Outcome]] | None = None
    """Takes every settled reading (module docstring, "need") and says what became of a refused one."""

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.quota {text}\n")
        self.context.log.flush()

    def hasten(self, record_id: str, now: float) -> bool:
        """The record is read in the next round (`quota.after_limit`: the read after a `429` of the access); False
        when this device does not measure it or a wait holds (`OwnerState.hasten`)."""
        state = self.records.get(record_id)
        return state is not None and state.hasten(now)

    def settled(self, record_id: str) -> float:
        """The time of the record's last read the usage endpoint answered, `-inf` without one."""
        state = self.records.get(record_id)
        return float("-inf") if state is None else state.settled_at

    def waited(self, now: float) -> float:
        """The time an answer arrived: `now` is the start of the round, and slow records before this one, or a slow
        answer, move the wait a `429` demands by as much."""
        return now if self.began is None else now + max(0.0, self.clock() - self.began)

    async def tick(self, desired: Mapping[str, Any] | None, now: float) -> None:
        self.began = self.clock()
        read_of.begin_round(self.context, now)
        if not accepted(desired) or not self.central(self.context, desired):
            self.records.clear()  # no read here: neither a login is opened nor the endpoint asked (module docstring)
            self.fetched.clear()
            return
        self.desired, self.named, self.accounts = desired, by_id(desired), by_account(desired)
        self.told = outcome.accepted(desired)
        polled = owners(desired)
        for owner in [name for name in self.fetched if name not in polled]:
            del self.fetched[owner]
        self._forget({record_id for record_id, state in self.records.items() if state.owner not in polled})
        for owner in polled:
            try:
                held = await self._held(owner, now)
            except Exception as exc:  # one owner never stops the others
                self.line(f"program_poll_failed owner={owner} error={type(exc).__name__}")
                continue
            ids = {item.id for item in held}
            self._forget({key for key, state in self.records.items() if state.owner == owner and key not in ids})
            for item in held:
                try:
                    await self._due(item, now)
                except Exception as exc:  # one record never stops the others
                    self.line(f"program_poll_failed owner={owner} error={type(exc).__name__} id={item.id}")

    def _forget(self, gone: set[str]) -> None:
        for record_id in gone:
            del self.records[record_id]

    async def _held(self, owner: str, now: float) -> list[Subscription]:
        """The owner's records this device caches: the one under the owner and the kind, fetched from the hub at most
        once per `POLL_S` when it is not cached here or its last fetch was refused, and - towards a hub that takes their
        readings (`by_id`) - every one by its ID (module docstring); a record both caches hold is measured as the login
        the address round judges (`subscriptions.one_copy_each`)."""
        async with store_session(self.context.pool) as conn:
            current = await cache.cached(conn, owner, KIND)
        unread = current is None or (owner, KIND) in cache.refused(self.context)
        if unread and now - self.fetched.get(owner, -POLL_S) >= POLL_S:
            self.fetched[owner] = now
            try:
                current = await cache.again(self.context, owner, KIND)
            except Exception as exc:
                self.line(f"program_credential_fetch_failed owner={owner} error={type(exc).__name__}")
        copies: list[Subscription] = []
        if self.named:
            async with store_session(self.context.pool) as conn:
                copies = await subscriptions.cached_of(conn, owner, KIND)
        found = subscriptions.one_copy_each(owner, current, copies)
        return [found[record_id] for record_id in sorted(found)]

    async def _due(self, item: Subscription, now: float) -> None:
        if need.waits(self.context, self.desired, item.owner, item.login):
            return  # measured once the address round judged this login
        state = self.records.setdefault(item.id, RecordState(owner=item.owner))
        another = self._another(item, state)  # a new record or a new login: read at once, but never within a wait
        if now < (state.limited_until if another else state.next_at):
            return
        old = not another or ahead.renewed(self.context, item.login)
        if old and not ahead.takes(self.context, f"read:{item.id}"):  # a new login goes first
            return
        await self.poll(item, state, now)

    @staticmethod
    def _another(item: Subscription, state: RecordState) -> bool:
        """The record is not the one of the last read that opened."""
        return (state.read, state.sig) != (item.version, item.record.get("sig"))

    async def _login(self, item: Subscription, state: RecordState, now: float) -> Login | None:
        """The record's access token and account, opened for this read only; None when the record does not open (tried
        again at the next tick, logged once per login) or is no login that can be read (no token or no account)."""
        try:
            async with subscriptions.opened(self.context, item) as body:
                token = provision.owner_secret(KIND, body)
                account = provision.owner_account(KIND, body)
                state.ref, state.ends = program_account.ref_of(body), need.ends_of(body)
        except cache.CredentialUnavailable as exc:
            told = (item.state, self.told)  # told again once the hub takes the cause
            if state.unopened != told:
                self.line(f"program_credential_unusable owner={item.owner} reason={exc.reason} id={item.id}")
                await self.gave_none(item, outcome.UNOPENED, now)
            state.unopened = told
            await unopened.failed(
                self.context, self.desired, owner=item.owner, login=item.login, primary=item.primary, now=now
            )
            return None
        state.unopened = None
        unopened.opened(self.context, item.login)
        if self._another(item, state):
            state.read, state.sig, state.failures = item.version, item.record.get("sig"), 0
        if token is None or account is None:
            state.failures = None  # settled: such a login is not read
            self.line(f"program_login_unreadable owner={item.owner} id={item.id}")
            await self.gave_none(item, outcome.NO_LOGIN, now)
            return None
        return Login(token, account)

    def _again(self, item: Subscription, state: RecordState, now: float) -> None:
        """After a passing failure: the first reading of a version is tried again after `EARLY_RETRY_S`, bounded; any
        other reading waits for its round (`POLL_S`; `further.FurtherPoller.again`)."""
        if state.failures is None or state.failures >= SPENT:
            return
        if state.failures >= len(EARLY_RETRY_S):
            self.line(f"program_early_read_failed owner={item.owner} tries={state.failures + 1} id={item.id}")
            state.failures = SPENT
            return
        after = EARLY_RETRY_S[state.failures]
        state.failures += 1
        state.next_at = now + after
        self.line(f"program_early_read_again owner={item.owner} after={after:.0f} id={item.id}")

    async def poll(self, item: Subscription, state: RecordState, now: float) -> None:
        state.next_at = now + POLL_S
        read_of.begin(self.context)
        login = await self._login(item, state, now)
        if login is None:
            if state.unopened is None:
                await self._settled(item, now, None)  # it opened in this read, but it is no login that is read
            return
        try:
            async with self.client() as client:
                response = await client.get(self.url, headers=login.headers())
        except httpx.HTTPError as exc:
            self.line(f"program_poll_failed owner={item.owner} error={type(exc).__name__} id={item.id}")
            await self.gave_none(item, outcome.UNREACHABLE, now)
            self._again(item, state, now)
            return
        await self.answer(item, state, response, now)

    async def answer(self, item: Subscription, state: RecordState, response: httpx.Response, now: float) -> None:
        """Act on the endpoint's answer (module docstring); `item` is the record version whose token was sent."""
        owner, status = item.owner, response.status_code
        reading: dict[str, Any] = {"owner_id": owner, "family": FAMILY}
        if self.named:
            reading["subscription_id"] = item.id
        reading |= need.told_end(self.desired, state.ends)
        if refused(response):
            await self._refused(item, state, reading, status, now=now)
            return
        if status == 429:
            arrived = self.waited(now)
            state.next_at = state.limited_until = arrived + backoff(response, arrived)
            state.failures = None  # settled: the wait decides the next reading
            self.line(f"program_rate_limited owner={owner} id={item.id}")
            await self.gave_none(item, outcome.RATE_LIMITED, now)
            return
        if status != 200:
            self.line(f"program_poll_failed owner={owner} status={status} id={item.id}")
            await self.gave_none(item, outcome.PROVIDER_ERROR, now)
            self._again(item, state, now)
            return
        try:
            windows = program_windows(response.json())
        except (UsageInvalid, ValueError) as exc:
            detail = exc.field if isinstance(exc, UsageInvalid) else "json"
            self.line(f"program_usage_invalid owner={owner} field={detail} id={item.id}")
            await self.gave_none(item, outcome.INVALID_ANSWER, now)
            self._again(item, state, now)
            return
        if not windows:
            self.line(f"program_no_windows owner={owner} id={item.id}")
            await self.gave_none(item, outcome.NO_WINDOWS, now)
            self._again(item, state, now)
            return
        state.settled_at, state.failures = now, None
        if self.accounts and state.ref is not None:
            reading["account_ref"] = state.ref
        at = time_text(read_of.at(self.context, now))
        if await self.enqueue(item, {**reading, "windows": windows, "fetched_at": at}):
            self.line(f"program_reported owner={owner} windows={len(windows)} id={item.id}")
        await self._settled(item, now, None)

    async def _refused(
        self, item: Subscription, state: RecordState, reading: Mapping[str, Any], status: int, *, now: float
    ) -> None:
        """The endpoint refused the login (`refused`; module docstring, "result" and "need")."""
        became = await self._settled(item, now, status)
        if became in (Outcome.RENEWED, Outcome.REPLACED):
            state.next_at, state.failures = now, None  # its new login is read at the next tick
            return
        if became is Outcome.WAITS:
            self.line(f"program_renewal_waits owner={item.owner} id={item.id}")
            await self.gave_none(item, outcome.PROVIDER_ERROR, now)
            state.failures = state.failures or 0  # a new early sequence only when the last reading settled
            self._again(item, state, now)
            return
        state.settled_at, state.failures = now, None
        self.line(f"program_quota_unavailable owner={item.owner} status={status} id={item.id}")
        at = time_text(read_of.at(self.context, now))
        await self.enqueue(item, {**reading, "unavailable": True, "fetched_at": at})

    async def _settled(self, item: Subscription, now: float, refusal: int | None) -> Outcome:
        """Hand a settled reading over (`settle`): what became of it."""
        return Outcome.SETTLED if self.settle is None else await self.settle(item, now, refusal)

    async def gave_none(self, item: Subscription, cause: str, now: float) -> None:
        """Tell a hub that takes it why this read of the record gave no reading (`quota.outcome`)."""
        if self.told:
            base: dict[str, Any] = {"owner_id": item.owner, "family": FAMILY}
            if self.named:
                base["subscription_id"] = item.id
            await self.enqueue(item, outcome.failure(base, cause, read_of.at(self.context, now)))

    async def enqueue(self, item: Subscription, reading: dict[str, Any]) -> bool:
        """One `quota` outbox item; False without a sync runtime (not enrolled). The hub counts it for the login the
        record holds, or without a record ID (an older hub) for the one the owner holds: nothing is sent once another
        login took the place of `item`, under its ID or another one."""
        sync = runtime(self.context)
        if sync is None:
            return False
        async with store_session(self.context.pool) as conn, conn.transaction():
            if not await subscriptions.stands(conn, item.owner, item.login, primary=item.primary):
                self.line(f"program_item_dropped owner={item.owner} id={item.id}")
                return False
            await sync.enqueue(conn, "quota", {**reading, **read_of.copy_of(self.desired, item.record)})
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
