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
    "renewal_refused"`, the record holds no token any more) or the endpoint still refuses the renewed login (`401`).

  A `403` of the usage endpoint is no cause: it refuses the reading, not the login (a setup token never may read its
  quota and works, 05-runner.md section 10.6). The record is reported `unavailable` without a need for it and stays in
  service, for both programs; what the record's own time says and what a `401` for the same version showed before still
  holds. Only the monitoring names it (`UNREADABLE`).
- **blocker** (what stops the platform; `None`: the platform renews the login itself, `login.unattended`):
  - `mailbox_missing`: the record holds no mailbox (and the owner has no single one, or neither its record nor its use
    says that the single one is of this account, `login.unattended.mailbox_of`), so the platform cannot sign in by
    itself;
  - `human_check`: the platform's own login stopped at a check for humans; only the owner can pass it (ADR-100
    section 4) - the owner's next login starts a fresh check;
  - `login_failed`: the platform's own login failed otherwise (no sandbox, an unknown page, no mail in time, the
    automation switched off);
  - `manual`: the subscription's way of logging in needs its owner (a record of the second program, and
    a record measured without its ID towards an older hub).

A record without token and without `relogin` was logged out by its owner (or never logged in): it needs nothing, the
owner decides. A full login with a refresh token is renewed before its end (`renewal`), so only its failure is a cause.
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
CAUSES = ("token_expiring", "token_expired", "token_refused", "renewal_failed")
BLOCKERS = ("mailbox_missing", "human_check", "login_failed", "manual")


def api(desired: Mapping[str, Any] | None) -> bool:
    """The hub announces `subscriptions.api >= API` in its device state."""
    found = None if desired is None else desired.get("subscriptions")
    version = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= API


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


def facts(body: Mapping[str, Any]) -> Facts:
    """The facts of an opened body."""
    token = body.get("token")
    try:
        expires = datetime.fromisoformat(str(body["expires_at"])).timestamp() if "expires_at" in body else None
    except ValueError:
        expires = None
    box = body.get("mailbox")
    return Facts(
        token=isinstance(token, str) and bool(token),
        expires=expires,
        renewable=renewal.expires(body) is not None,
        relogin=body.get("relogin") == renewal.RELOGIN,
        mailbox=isinstance(box, dict) and mailbox_fields(box) is not None,
    )


@dataclass(frozen=True)
class Need:
    """The cause and the blocker of one record (module docstring)."""

    cause: str
    blocker: str | None

    def body(self) -> dict[str, Any]:
        """`quota.need`."""
        return {"cause": self.cause, "blocker": self.blocker}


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
    """The need of a subscription the platform can sign in to (module docstring): `mailbox` - the record or its owner
    holds a mailbox the platform signs in with; `failed` - the blocker of the platform's last own login of this record
    version."""
    reason = cause(found, now, refused=refused)
    if reason is None:
        return None
    return Need(reason, "mailbox_missing" if not mailbox else failed)


def judge_manual(found: Facts, now: float, *, refused: bool) -> Need | None:
    """The need of a record only its owner logs in (`manual`)."""
    reason = cause(found, now, refused=refused)
    return None if reason is None else Need(reason, "manual")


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
    """The `Watch` of one poller of the daemon, each by record ID (`further`: `further.FurtherPoller`, `unnamed`:
    `subscription.SubscriptionPoller`, `program`: `program_renewal.ProgramRenewer`)."""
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
