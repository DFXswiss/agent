"""What a subscription needs before it can be measured again (05-runner.md section 10.6a; the class "not readable",
2026-12-01: ""nicht lesbar" darf es nicht geben").

A subscription that cannot be measured always has a cause and either the platform is at work on it or something stops
the platform, which a person then has to do. The device that measures the owner judges both from the opened record
and from what it saw (`judge`), sends them with every reading of the record (`quota.need`, only to a hub whose device
state carries `subscriptions.api >= API`) and keeps them for the monitoring (`Watch`, `agent_runner.metrics`):

- **cause** (why the subscription is, or soon will be, not measurable):
  - `token_expiring`: the access token ends within `EXPIRING_S` and the platform cannot renew it with a refresh token
    (a `login_token` of the owner's agent tool, a full login without refresh token) - the person is asked before it
    ends, never after;
  - `token_expired`: the access token has ended (`expires_at` passed);
  - `token_refused`: the usage endpoint answers `401` for a token that has not ended by its own time and that nothing
    can renew (a token whose expiry the record does not name, a login without refresh token);
  - `renewal_failed`: the renewal with the refresh token failed - the provider refused it (`relogin:
    "renewal_refused"`, the record holds no token any more) or the endpoint still refuses the renewed login (`401`);
  - `address_unknown` (ADR-1892 section 6e): a record from before without its account's address, which neither the
    record nor the provider names (`quota.addresses`) - its owner logs it in once (`manual`). It counts only while the
    token needs nothing (`with_address`), goes only to a hub that takes it (`takes_address`), and never starts a login
    of the platform or an alert of the monitoring: the record may well be measurable;
  - `login_incomplete` (ADR-1892 section 6e, `with_address`; `manual`): the record holds no login and nothing a
    login left (`Facts.empty`). That is all this device says, in the round it opened the record: **the hub decides**
    when no login can fill it any more and removes it, while the version the need names, the one this device opened, is
    still the stored one. The hub needs a report clearly later than the last write of the record, so this one is
    repeated every `REPEAT_S` (`told`), and every one rests on the record read from the hub again (`reread`): another
    login may be stored under the same ID and version, and that one is measured as a new version is, once the address
    round judged it (`waits`).
    It is reported before every other cause, always by the ID of the record; it goes only to a hub that takes it, like
    `address_unknown`. A record that was written again since is never one. A login that completed and has ended since is
    never one, whatever its age and whoever names its account: its record keeps its name, use and history, and its
    owner's next login brings it back.
  - `login_ending` (ADR-092 section 2, `with_end`; `manual`): the record keeps when its login itself ends
    (`login_ends_at`), and that is near. It counts only while the record needs nothing else and the usage endpoint
    took the token of this version, so it stands behind every other cause, and goes only to a hub
    that says how long before the end it wants to hear of it (`lead`). The hub keeps another cause until it knows that
    the login worked since, so this need is repeated every `REPEAT_S` (`told`). The login still works, so the record
    stays in service, the monitoring does not count it, and no login of the platform starts for it: the time is the word
    of a provider that was never verified against a live answer, and a wrong one would log the record in again and
    again.

  A `403` of the usage endpoint is no cause: it refuses the reading, not the login (a setup token never may read its
  quota and works, 05-runner.md section 10.6). The record is reported `unavailable` without a need for it and stays in
  service, for both programs; what the record's own time says and what a `401` for the same version showed before still
  holds. Only the monitoring names it (`UNREADABLE`).
- **blocker** (what stops the platform; `None`: the platform renews the login itself, `login.unattended`):
  - `mailbox_missing`: the record holds no mailbox (and the owner has no single one), so the platform cannot sign in
    by itself;
  - `human_check`: the platform's own login stopped at a check for humans; only the owner can pass it (ADR-100
    section 4) - the owner's next login starts a fresh check;
  - `login_failed`: the platform's own login failed otherwise (no sandbox, an unknown page, no mail in time, the
    automation switched off);
  - `manual`: only its owner can log the record in (the first program's primary record towards a hub that takes no
    login of the platform for it, `subscription.accepts_renewal`; `address_unknown`, `login_incomplete` and
    `login_ending`).

A record without token and without `relogin` was logged out by its owner, or its login never completed. A logged-out
one needs nothing, the owner decides: it still holds what its login left (`LEFT`, or the kind of a pasted token), which
a record written before its login does not. A full login with a refresh token is renewed before its end (`renewal`), so
only its failure is a cause.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from agent_runner.credentials import cache, subscriptions
from agent_runner.login.automation import mailbox_fields
from agent_runner.login.full_login import LOGIN_END
from agent_runner.quota import renewal
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError

API = 4
"""`subscriptions.api` from which the hub accepts `quota.need`."""
EXPIRING_S = 6 * 3600.0
"""How long before the end of a token without refresh token the platform logs a subscription with a mailbox in again
by itself, and asks the person for one without."""
ADDRESS_UNKNOWN = "address_unknown"
LOGIN_INCOMPLETE = "login_incomplete"
LOGIN_ENDING = "login_ending"
CAUSES = (
    "token_expiring",
    "token_expired",
    "token_refused",
    "renewal_failed",
    ADDRESS_UNKNOWN,
    LOGIN_INCOMPLETE,
    LOGIN_ENDING,
)
LEFT = frozenset(
    {
        "token",
        "refresh_token",
        "relogin",
        "expires_at",
        "scopes",
        "subscription_type",
        "rate_limit_tier",
        "account_id",
        LOGIN_END,
    }
)
"""The body fields only a completed login writes; a logout leaves some of them or says why there is none (`relogin`)."""
FULL_LOGIN = "oauth_login"
REPEAT_S = 900.0
"""How often a need of `REPEATED` is reported again while it lasts (`told`), as often as a record is read."""
REPEATED = (LOGIN_INCOMPLETE, LOGIN_ENDING)
"""The needs the hub may leave out although it accepted the item, which tells this device nothing: `login_incomplete`
too soon after the last write of the record, `login_ending` while it keeps another cause and knows of no reading that
worked since."""
BLOCKERS = ("mailbox_missing", "human_check", "login_failed", "manual")


def api(desired: Mapping[str, Any] | None) -> bool:
    """The hub announces `subscriptions.api >= API` in its device state."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= API


def takes_address(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes the causes `address_unknown` and `login_incomplete` (`subscriptions.addresses` of its device
    state)."""
    found = None if desired is None else desired.get("subscriptions")
    return api(desired) and isinstance(found, Mapping) and found.get("addresses") is True


def lead(desired: Mapping[str, Any] | None) -> int | None:
    """How many seconds before the end of a login the hub wants to hear of it (`subscriptions.login_ends_lead_s` of its
    device state); None for a hub that does not take `login_ending`."""
    found = None if desired is None else desired.get("subscriptions")
    told = found.get("login_ends_lead_s") if api(desired) and isinstance(found, Mapping) else None
    return told if isinstance(told, int) and not isinstance(told, bool) else None


@dataclass(frozen=True)
class Facts:
    """What the judgement reads of one record version (the body itself is never kept)."""

    token: bool
    expires: float | None
    """The end of the access token (seconds), None when the record names none."""
    renewable: bool
    """A full login with both tokens and a readable end: renewed with the refresh token (`renewal.expires`)."""
    relogin: bool
    """The provider refused the refresh token (`relogin: "renewal_refused"`)."""
    mailbox: bool
    """The record holds a well-formed mailbox of its own."""
    empty: bool = False
    """The record is still its first version and holds no login and nothing a login left (`LEFT`). A later version
    proves nothing: its writer may have taken a completed login away (`relay.secrets.import_pool` of a withdrawn
    secret)."""
    ends: float | None = None
    """When the login itself ends (`login_ends_at`, seconds), None when the record does not say."""


def _time(value: object) -> float | None:
    try:
        return datetime.fromisoformat(str(value)).astimezone(UTC).timestamp()
    except (ValueError, OverflowError, OSError):  # no time, or one whose UTC lies outside the years 1 to 9999
        return None


def facts(body: Mapping[str, Any], record: Mapping[str, Any] | None = None) -> Facts:
    """The facts of an opened body; `record`: the sealed record it was opened from, whose header names its
    version."""
    token = body.get("token")
    expires = _time(body["expires_at"]) if "expires_at" in body else None
    header = None if record is None else record.get("header")
    first = isinstance(header, Mapping) and header.get("version") == 1
    empty = first and body.get("kind", FULL_LOGIN) == FULL_LOGIN and not any(name in body for name in LEFT)
    box = body.get("mailbox")
    return Facts(
        token=isinstance(token, str) and bool(token),
        expires=expires,
        renewable=renewal.expires(body) is not None,
        relogin=body.get("relogin") == renewal.RELOGIN,
        mailbox=isinstance(box, dict) and mailbox_fields(box) is not None,
        empty=empty,
        ends=ends_of(body),
    )


@dataclass(frozen=True)
class Need:
    """The cause and the blocker of one record (module docstring)."""

    cause: str
    blocker: str | None
    version: int | None = None
    """The version of the record this device opened, with `login_incomplete` alone."""

    def body(self) -> dict[str, Any]:
        """`quota.need`."""
        named = {} if self.version is None else {"version": self.version}
        return {"cause": self.cause, "blocker": self.blocker, **named}


Told = tuple[int, Need | None, float]
"""What was last reported of a record: the version, its need and when."""


def told(before: Told | None, version: int, wanted: Need | None, now: float) -> bool:
    """`wanted` of this version was reported already (`before`): a need once per version, none once, and one of
    `REPEATED` again after `REPEAT_S`."""
    if before is None or before[1] != wanted:
        return False
    if wanted is None:
        return True
    return before[0] == version and (wanted.cause not in REPEATED or now - before[2] < REPEAT_S)


REREADS = "subscription_rereads"
"""Record ID -> (version, failed rereads in a row, when it may be read again), on the runner's context."""


def _rereads(context: Any) -> dict[str, tuple[int, int, float]]:
    found = getattr(context, REREADS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, REREADS, found)
    return found


def again_at(context: Any, record_id: str, version: int, now: float) -> float | None:
    """When a failed `reread` of this version is tried again, None without one that waits."""
    kept = _rereads(context).get(record_id)
    return kept[2] if kept is not None and kept[0] == version and kept[2] > now else None


async def reread(
    context: Any, item: subscriptions.Subscription, now: float
) -> tuple[subscriptions.Subscription, Facts] | None:
    """The record `item` read from the hub now with its facts, None when it is not read or not that version any more.
    `login_incomplete` needs them: a record deleted and stored again has the same ID and version, so what this device
    cached may be the one before. The report's time is from before this read, so a later write is later.

    A read that gave nothing is tried again after `renewal.EARLY_RETRY_S`, then every `REPEAT_S`: each one asks the hub,
    and a record this device refuses leaves an audit row each time."""
    kept = _rereads(context)
    for record_id in [name for name, (_version, _tries, until) in kept.items() if now >= until + REPEAT_S]:
        del kept[record_id]  # nobody asks for it any more
    version, tries, until = kept.get(item.id, (item.version, 0, now))
    if version != item.version:
        tries, until = 0, now
    if now < until:
        return None
    found = await _reread(context, item)
    if found is None:
        after = renewal.EARLY_RETRY_S[tries] if tries < len(renewal.EARLY_RETRY_S) else REPEAT_S
        kept[item.id] = (item.version, tries + 1, now + after)
    else:
        kept.pop(item.id, None)
    return found


async def _reread(context: Any, item: subscriptions.Subscription) -> tuple[subscriptions.Subscription, Facts] | None:
    """One try of `reread`."""
    try:
        if item.primary:
            sealed: Mapping[str, Any] | None = await cache.fetch(context, item.owner, item.kind)
        else:
            found = await subscriptions.fetch(context, item.id, item.kind)
            sealed = None if found is None or found.owner != item.owner or found.primary else found.record
        if sealed is None or (sealed["header"]["id"], sealed["header"]["version"]) != (item.id, item.version):
            return None
        body = await cache.open_record(context, item.owner, item.kind, sealed)
    except (cache.CredentialUnavailable, cache.RecordRefused, HubRefusal, HubTransportError):
        return None
    try:
        return replace(item, record=sealed), facts(body, sealed)
    finally:
        body.clear()


WAITING = Need("renewal_failed", None)
"""What `Watch` names while a renewal fails for a passing reason (`renewal`, step 5a): the platform tries it again, and
nothing is reported to the hub."""
UNREADABLE = Need("token_refused", "manual")
"""What `Watch` names while the usage endpoint answers `403` (module docstring): no need is reported to the hub."""


def cause(found: Facts, now: float, *, refused: bool) -> str | None:
    """The cause of a record (module docstring), None when it needs nothing; `refused`: the usage endpoint refused
    the record's token (`401`), after its renewal where it can be renewed."""
    if not found.token:
        return "renewal_failed" if found.relogin else None
    ended = found.expires is not None and now >= found.expires
    if refused:
        return "renewal_failed" if found.renewable else "token_expired" if ended else "token_refused"
    if found.renewable or found.expires is None:
        return None
    if ended:
        return "token_expired"
    return "token_expiring" if now >= found.expires - EXPIRING_S else None


def judge(found: Facts, now: float, *, refused: bool, mailbox: bool, failed: str | None) -> Need | None:
    """The need of a record of either program (module docstring):
    `mailbox` - the record or its owner holds a mailbox the platform signs in with; `failed` - the blocker of the
    platform's last own login of this record version."""
    reason = cause(found, now, refused=refused)
    if reason is None:
        return None
    return Need(reason, "mailbox_missing" if not mailbox else failed)


def judge_primary(found: Facts, now: float, *, refused: bool) -> Need | None:
    """The need of the first program's primary record towards a hub that takes no login of the platform for it: its
    owner logs it in (`manual`)."""
    reason = cause(found, now, refused=refused)
    return None if reason is None else Need(reason, "manual")


UNNAMED, JUDGED = "subscription_unnamed", "subscription_judged"
States = dict[str, dict[str, subscriptions.State]]
"""Owner -> record ID -> version and signature: a record removed and stored again has the same ID and version."""


def _states(context: Any, name: str) -> States:
    found = getattr(context, name, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, name, found)
    return found


def unnamed(context: Any) -> States:
    """Every record the hub holds no address of and nobody names one for; kept by the address round
    (`quota.addresses`)."""
    return _states(context, UNNAMED)


def judged(context: Any) -> States:
    """Every login the address round has judged, for each owner it ran for (`quota.addresses`)."""
    return _states(context, JUDGED)


def _names(known: Mapping[str, subscriptions.State], login: subscriptions.Login) -> bool:
    """`known` holds this very login; where one side has no signature the version alone tells it, as in
    `subscriptions.stands`."""
    state = known.get(login[0])
    return state is not None and state[0] == login[1] and (None in (state[1], login[2]) or state[1] == login[2])


def waits(context: Any, desired: Mapping[str, Any] | None, owner: str, login: subscriptions.Login) -> bool:
    """The address round has not judged this `login` of the owner yet, so its reading waits for the round: sent now it
    would withdraw a need the login may still have. What the round said of a login before it under the same ID and
    version does not count."""
    known = judged(context).get(owner)
    return takes_address(desired) and known is not None and not _names(known, login)


def with_address(
    context: Any,
    desired: Mapping[str, Any] | None,
    owner: str,
    login: subscriptions.Login,
    wanted: Need | None,
    *,
    found: Facts,
) -> Need | None:
    """The need of the owner's `login` with the facts `found`, given what its token needs (`wanted`), towards a hub
    that takes it (module docstring): `login_incomplete`, else `wanted`, else `address_unknown`."""
    if not takes_address(desired):
        return wanted
    if found.empty:
        return Need(LOGIN_INCOMPLETE, "manual", login[1])
    nameless = _names(unnamed(context).get(owner, {}), login)
    return wanted if wanted is not None or not nameless else Need(ADDRESS_UNKNOWN, "manual")


def with_end(
    desired: Mapping[str, Any] | None, wanted: Need | None, now: float, *, found: Facts, read: bool
) -> Need | None:
    """`wanted`, or `login_ending` for a record with a token that needs nothing else and whose login ends within the
    `lead` of the hub (module docstring), also once that time has passed. `read`: the usage endpoint took the token of
    this version. Without that nothing shows that the login works, and the hub may know another cause, whose place this
    one would take."""
    before = lead(desired)
    if wanted is not None or before is None or not (read and found.token) or found.ends is None:
        return wanted
    return Need(LOGIN_ENDING, "manual") if now >= found.ends - before else None


def ends_of(body: Mapping[str, Any]) -> float | None:
    """When the login of an opened body itself ends (seconds), None when the record does not say."""
    return _time(body[LOGIN_END]) if LOGIN_END in body else None


def told_end(desired: Mapping[str, Any] | None, ends: float | None) -> dict[str, Any]:
    """`login_ends_at` of a reading (`quota`), null for a record that names no end; nothing for a hub that does not
    take it (`lead`). The hub cannot open the record, and its lists show the time."""
    return {} if lead(desired) is None else {LOGIN_END: None if ends is None else time_text(ends)}


@dataclass
class Watch:
    """Since when each record this device measures cannot be measured, with its need (`agent_runner.metrics`)."""

    since: dict[str, tuple[float, Need]]
    """Record ID -> (since, need) while the record cannot be measured."""

    def mark(self, record_id: str, need: Need | None, now: float, *, measured: bool) -> None:
        """A reading of the record: `measured` - the endpoint answered with windows."""
        if measured or need is None:
            self.since.pop(record_id, None)
            return
        known = self.since.get(record_id)
        self.since[record_id] = (now if known is None else known[0], need)

    def waits(self, record_id: str, now: float) -> None:
        """The record cannot be measured while its renewal is tried again (`WAITING`); what is known stays."""
        self.since.setdefault(record_id, (now, WAITING))

    def keep(self, records: set[str]) -> None:
        """Forget every record that is no longer measured here."""
        for record_id in [name for name in self.since if name not in records]:
            del self.since[record_id]


WATCH = "subscription_watch"


def watch_for(context: Any, name: str) -> Watch:
    """The `Watch` of one poller of the daemon (`further`: the further subscriptions by record ID, `primary`: the
    primary records by their record ID, `program`: the second program's by theirs)."""
    found = getattr(context, WATCH, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, WATCH, found)
    watch: Watch = found.setdefault(name, Watch({}))
    return watch


def forget(context: Any, record_id: str) -> None:
    """Another login was stored under the ID of a removed record (`replaced`): no reread of it failed yet, and every
    poller's `Watch` begins anew."""
    _rereads(context).pop(record_id, None)
    watches = getattr(context, WATCH, None)
    for watch in watches.values() if isinstance(watches, dict) else ():
        watch.since.pop(record_id, None)


def unmeasurable(context: Any) -> list[tuple[str, float, Need]]:
    """Every record of the daemon that cannot be measured: (record ID, since, need), by ID."""
    found = getattr(context, WATCH, None)
    watches = list(found.values()) if isinstance(found, dict) else []
    found_items = [(record, since, wanted) for watch in watches for record, (since, wanted) in watch.since.items()]
    return sorted(found_items, key=lambda entry: entry[0])
