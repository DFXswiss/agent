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
  - `token_refused`: the usage endpoint refuses a token that has not ended by its own time (a setup token revoked by
    the provider, a token whose expiry the record does not name);
  - `renewal_failed`: the renewal with the refresh token failed - the provider refused it (`relogin:
    "renewal_refused"`, the record holds no token any more) or the endpoint still refuses the renewed login;
  - `address_unknown` (ADR-1892 section 6e): a record from before without its account's address, which neither the
    record nor the provider names (`quota.addresses`) - its owner logs it in once (`manual`). It counts only while the
    token needs nothing (`with_address`), goes only to a hub that takes it (`takes_address`), and never starts a login
    of the platform or an alert of the monitoring: the record may well be measurable;
  - `login_incomplete` (ADR-1892 section 6e, `with_address`; `manual`): the record is no subscription - its login never
    completed (`unfinished`), or it has ended for good (`ended`) and nobody names its account (as `address_unknown`).
    **The hub removes such a record** while the version the need names, the one this device opened, is still the stored
    one, so it is reported on proof alone and before every other cause; it goes only to a hub that takes it, like
    `address_unknown`. No proof is: a provider or a hub without an answer, a refusal of the access token (the provider
    refuses the profile and the usage also to setup tokens that work), a login the platform is at work on (no blocker,
    or a renewal the hub has not confirmed), a record that does not open, and one the address round has not judged yet
    (`waits`).
- **blocker** (what stops the platform; `None`: the platform renews the login itself, `login.unattended`):
  - `mailbox_missing`: the record holds no mailbox (and the owner has no single one), so the platform cannot sign in
    by itself;
  - `human_check`: the platform's own login stopped at a check for humans; only the owner can pass it (ADR-100
    section 4) - the owner's next login starts a fresh check;
  - `login_failed`: the platform's own login failed otherwise (no sandbox, an unknown page, no mail in time, the
    automation switched off);
  - `manual`: the subscription's way of logging in needs its owner (the primary record, logged in through the
    endpoints from before or the agent tool).

A record without token and without `relogin` was logged out by its owner, or its login never completed. A logged-out
one needs nothing, the owner decides: it still holds what its login left (`LEFT`, or the kind of a pasted token), which
a record written before its login does not. A full login with a refresh token is renewed before its end (`renewal`), so
only its failure is a cause.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_runner.login.automation import mailbox_fields
from agent_runner.quota import renewal

API = 4
"""`subscriptions.api` from which the hub accepts `quota.need`."""
EXPIRING_S = 6 * 3600.0
"""How long before the end of a token without refresh token the platform logs a subscription with a mailbox in again
by itself, and asks the person for one without."""
ADDRESS_UNKNOWN = "address_unknown"
LOGIN_INCOMPLETE = "login_incomplete"
CAUSES = ("token_expiring", "token_expired", "token_refused", "renewal_failed", ADDRESS_UNKNOWN, LOGIN_INCOMPLETE)
LOGIN_S = 1800.0
"""How old a record without a login must be to count as one whose login never completed: twice the 15 minutes a login
request lives, so a client that wrote the record before its login never loses it while that login runs."""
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
    }
)
"""The body fields only a completed login writes; a logout leaves some of them or says why there is none (`relogin`)."""
FULL_LOGIN = "oauth_login"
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


@dataclass(frozen=True)
class Facts:
    """What the judgement reads of one record version (the body itself is never kept)."""

    token: bool
    expires: float | None
    """The end of the access token (seconds), None when the record names none."""
    renewable: bool
    """A full login with both tokens: renewed with the refresh token (`renewal`)."""
    relogin: bool
    """The provider refused the refresh token (`relogin: "renewal_refused"`)."""
    mailbox: bool
    """The record holds a well-formed mailbox of its own."""
    empty_since: float | None = None
    """When this version was written, for a record that holds no login and nothing a login left (`LEFT`); None for every
    other record, and for one whose time is not known."""


def _time(value: object) -> float | None:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return None


def facts(body: Mapping[str, Any], record: Mapping[str, Any] | None = None) -> Facts:
    """The facts of an opened body; `record`: the sealed record it was opened from, whose header names its time."""
    token = body.get("token")
    expires = _time(body["expires_at"]) if "expires_at" in body else None
    header = None if record is None else record.get("header")
    empty = body.get("kind", FULL_LOGIN) == FULL_LOGIN and not any(name in body for name in LEFT)
    box = body.get("mailbox")
    return Facts(
        token=isinstance(token, str) and bool(token),
        expires=expires,
        renewable=renewal.renewable(body),
        relogin=body.get("relogin") == renewal.RELOGIN,
        mailbox=isinstance(box, dict) and mailbox_fields(box) is not None,
        empty_since=_time(header.get("ts")) if empty and isinstance(header, Mapping) else None,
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


def cause(found: Facts, now: float, *, refused: bool) -> str | None:
    """The cause of a record (module docstring), None when it needs nothing; `refused`: the usage endpoint refused
    the record's token (`401`/`403`)."""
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
    """The need of a further subscription (module docstring): `mailbox` - the record or its owner holds a mailbox
    the platform signs in with; `failed` - the blocker of the platform's last own login of this record version."""
    reason = cause(found, now, refused=refused)
    if reason is None:
        return None
    return Need(reason, "mailbox_missing" if not mailbox else failed)


def judge_primary(found: Facts, now: float, *, refused: bool) -> Need | None:
    """The need of a primary record: its owner logs it in (`manual`)."""
    reason = cause(found, now, refused=refused)
    return None if reason is None else Need(reason, "manual")


def unfinished(found: Facts, now: float) -> bool:
    """The login of the record never completed (`Facts.empty_since`), and no login that could fill it still runs."""
    return found.empty_since is not None and now >= found.empty_since + LOGIN_S


def ended(found: Facts, now: float) -> bool:
    """The record's login has ended for good: the provider refused its renewal, or its access token ended and nothing
    renews it. A renewable login has not ended before its renewal was refused (`renewal`), and a refused access token
    alone proves nothing (module docstring)."""
    if not found.token:
        return found.relogin
    return not found.renewable and found.expires is not None and now >= found.expires


UNNAMED, JUDGED = "subscription_unnamed", "subscription_judged"
Versions = dict[str, dict[str, int]]
"""Owner -> record ID -> version."""


def _versions(context: Any, name: str) -> Versions:
    found = getattr(context, name, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, name, found)
    return found


def unnamed(context: Any) -> Versions:
    """Every record the hub holds no address of and nobody names one for; kept by the address round
    (`quota.addresses`)."""
    return _versions(context, UNNAMED)


def judged(context: Any) -> Versions:
    """Every record version the address round has judged, for each owner it ran for (`quota.addresses`)."""
    return _versions(context, JUDGED)


def waits(context: Any, desired: Mapping[str, Any] | None, record: tuple[str, str, int]) -> bool:
    """The address round has not judged this version of `record` (owner, ID, version) yet, so its reading waits for the
    round: sent now it would withdraw a need the version may still have."""
    owner, record_id, version = record
    known = judged(context).get(owner)
    return takes_address(desired) and known is not None and known.get(record_id) != version


def with_address(
    context: Any,
    desired: Mapping[str, Any] | None,
    record: tuple[str, str, int],
    wanted: Need | None,
    *,
    found: Facts,
    now: float,
    alive: bool = False,
) -> Need | None:
    """The need of `record` (owner, ID, version) with the facts `found`, given what its token needs (`wanted`), towards
    a hub that takes it (module docstring): `login_incomplete`, else `wanted`, else `address_unknown`. `alive`: the
    login has not ended whatever the record says - the provider just answered its token, or this device holds a renewal
    of it the hub has not confirmed."""
    if not takes_address(desired):
        return wanted
    owner, record_id, version = record
    nameless = unnamed(context).get(owner, {}).get(record_id) == version
    at_work = wanted is not None and wanted.blocker is None
    if unfinished(found, now) or (nameless and ended(found, now) and not (alive or at_work)):
        return Need(LOGIN_INCOMPLETE, "manual", version)
    return wanted if wanted is not None or not nameless else Need(ADDRESS_UNKNOWN, "manual")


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

    def keep(self, records: set[str]) -> None:
        """Forget every record that is no longer measured here."""
        for record_id in [name for name in self.since if name not in records]:
            del self.since[record_id]


WATCH = "subscription_watch"


def watch_for(context: Any, name: str) -> Watch:
    """The `Watch` of one poller of the daemon (`further`: the further subscriptions by record ID, `primary`: the
    primary records by their record ID)."""
    found = getattr(context, WATCH, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, WATCH, found)
    watch: Watch = found.setdefault(name, Watch({}))
    return watch


def unmeasurable(context: Any) -> list[tuple[str, float, Need]]:
    """Every record of the daemon that cannot be measured: (record ID, since, need), by ID."""
    found = getattr(context, WATCH, None)
    watches = list(found.values()) if isinstance(found, dict) else []
    found_items = [(record, since, wanted) for watch in watches for record, (since, wanted) in watch.since.items()]
    return sorted(found_items, key=lambda entry: entry[0])
