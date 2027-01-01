"""What the central model relay serves now (ADR-538 section 3a): the hub's list, the grants and the opened credentials.

The relay's HTTP threads (`server`) read this book; the central executor's loop (`loop`) replaces its content as a
whole after every desired state and every pass of the credential resolution. Nothing here decides an access: a
session's access is the hub's order (`Listed.access`), and the book only holds what executing it needs.

- `listed(desired)` - the sessions of `central.relay.sessions` of the desired state, by session ID; an item out of
  form is left out (never a reason to drop the whole list).
- `Served` - one session the relay may serve now: its current grant, its family, its order's `seq` and kind, and
  either the injection with its opened credential and upstream, or the reason it serves nothing (`refusal`).
- `Book.find(token)` - the session a bearer token belongs to (by the token's SHA-256, constant-time compare), or
  the reason it does not: `grant_unknown` (no grant of this executor), `grant_ended` (the hub lists a newer grant or
  no longer lists the session). While the book is not loaded - no complete pass since the start of the daemon or since
  the device lost its certificate (`Book.unload`) - a token without an entry is `not_loaded`: nobody can say yet
  whether its grant is known.
- A placed test run with model access stands in the same book under the key `run:<attempt>` (`runs`, ADR-2970): its
  grant is one of its own, so neither its token nor its end touches the grant of its session.
- `Reports` - what the HTTP threads observed, for the loop to write to the outbox (thread-safe, bounded).
"""

from __future__ import annotations

import hmac
import re
import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_runner.relay import families
from agent_runner.relay.grants import digest

if TYPE_CHECKING:
    from agent_runner.relay.runs import Access, Meter

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
GRANT_UNKNOWN = "grant_unknown"
GRANT_ENDED = "grant_ended"
NOT_LOADED = "not_loaded"
NO_ACCESS = "no_access"
MAX_REPORTS = 4096


@dataclass(frozen=True)
class Listed:
    """One session of the hub's list (`central.relay.sessions[]`)."""

    session_id: str
    device_id: str
    org_id: str
    owner_id: str
    boot_key: str
    family: str
    access: Mapping[str, Any] | None
    grant_id: str | None

    @property
    def seq(self) -> int | None:
        found = None if self.access is None else self.access.get("seq")
        return found if isinstance(found, int) and not isinstance(found, bool) else None

    @property
    def kind(self) -> str | None:
        found = None if self.access is None else self.access.get("kind")
        return found if isinstance(found, str) else None


def _uuid(value: object) -> str | None:
    return value if isinstance(value, str) and UUID_RE.fullmatch(value) else None


def _item(value: object) -> Listed | None:
    if not isinstance(value, Mapping):
        return None
    ids = [_uuid(value.get(name)) for name in ("session_id", "device_id", "org_id", "owner_id")]
    boot_key, family, access = value.get("boot_key"), value.get("family"), value.get("access")
    grant_id = value.get("grant_id")
    if None in ids or not isinstance(boot_key, str) or not KEY_RE.fullmatch(boot_key):
        return None
    if not isinstance(family, str) or family not in families.FAMILIES:
        return None
    if access is not None and not isinstance(access, Mapping):
        return None
    if grant_id is not None and _uuid(grant_id) is None:
        return None
    session_id, device_id, org_id, owner_id = (str(item) for item in ids)
    return Listed(session_id, device_id, org_id, owner_id, boot_key, family, access, grant_id)


def _sessions(desired: Mapping[str, Any] | None) -> object:
    central = None if desired is None else desired.get("central")
    relay = central.get("relay") if isinstance(central, Mapping) else None
    return relay.get("sessions") if isinstance(relay, Mapping) else None


def present(desired: Mapping[str, Any] | None) -> bool:
    """The desired state carries the hub's list for this executor (`central.relay.sessions`); without it the hub said
    nothing about any session, so no grant is ended for it."""
    return isinstance(_sessions(desired), list)


def listed(desired: Mapping[str, Any] | None) -> dict[str, Listed]:
    """The sessions the hub lists to this central executor (module docstring)."""
    sessions = _sessions(desired)
    found: dict[str, Listed] = {}
    for value in sessions if isinstance(sessions, list) else []:
        item = _item(value)
        if item is not None:
            found[item.session_id] = item
    return found


@dataclass(frozen=True, repr=False)
class Served:
    """One session the relay serves now (module docstring); `secret` lives in memory only."""

    session_id: str
    grant_id: str
    family: families.Family
    seq: int | None
    kind: str | None
    owner_id: str
    subscription_id: str | None = None
    injection: families.Injection | None = None
    secret: families.Secret | None = None
    upstream: str | None = None
    refusal: str | None = None
    record_id: str | None = None
    """What the relay's answers name for the gateway (`server`): the subscription record `secret` was opened from, the
    owner's own included (`subscription_id` names only the one an order names), or `NO_SUBSCRIPTION` for an access
    without one. None: not known, or a run, whose program calls the relay itself and is told nothing (`runs`)."""
    run: Meter | None = None
    """The limits of a placed test run (`runs`, ADR-2970); None for a session."""
    run_access: Access | None = None
    """The access a run's request is sent on, for its usage."""

    def __repr__(self) -> str:
        return f"Served(session_id={self.session_id!r}, kind={self.kind!r}, refusal={self.refusal!r})"


@dataclass
class Book:
    """The relay's current state; read by the HTTP threads, replaced by the loop (module docstring)."""

    _lock: threading.Lock = field(default_factory=threading.Lock)
    _grants: dict[bytes, tuple[str, str]] = field(default_factory=dict)
    _served: dict[str, Served] = field(default_factory=dict)
    _loaded: bool = False

    def replace(
        self, grants: Mapping[bytes, tuple[str, str]], served: Mapping[str, Served], *, complete: bool = True
    ) -> None:
        """`grants`: token digest -> (grant ID, session ID) of every grant that has not ended; `served`: by session.
        Not `complete`: some grants could not be read yet, so a token without an entry stays `NOT_LOADED`."""
        with self._lock:
            self._grants = dict(grants)
            self._served = dict(served)
            self._loaded = complete

    def unload(self) -> None:
        """Serve nothing until the next `replace`, and until a complete one judge no token without an entry: a `replace`
        that is not `complete` already serves the grants it names."""
        self.replace({}, {}, complete=False)

    def amend(self, prefix: str, grants: Mapping[bytes, tuple[str, str]], served: Mapping[str, Served]) -> None:
        """Put `grants` and `served` in the place of every entry whose key begins with `prefix`; the others stay."""
        with self._lock:
            kept = {known: value for known, value in self._grants.items() if not value[1].startswith(prefix)}
            others = {key: value for key, value in self._served.items() if not key.startswith(prefix)}
            self._grants = {**kept, **grants}
            self._served = {**others, **served}

    def find(self, token: bytes | None) -> Served | str:
        if token is None:
            return GRANT_UNKNOWN
        wanted = digest(token)
        with self._lock:
            grants, served, loaded = self._grants, self._served, self._loaded
        hit = None
        for known, value in grants.items():
            if hmac.compare_digest(known, wanted):
                hit = value
        if hit is None:
            return GRANT_UNKNOWN if loaded else NOT_LOADED
        grant_id, session_id = hit
        found = served.get(session_id)
        if found is None or found.grant_id != grant_id:
            return GRANT_ENDED
        return found

    def sessions(self) -> list[str]:
        with self._lock:
            return sorted(self._served)


@dataclass(frozen=True)
class Observation:
    """What one answer said about a session's access (`access_observation`) or the windows it carried (`quota`)."""

    session_id: str
    seq: int | None
    record: Mapping[str, Any]
    at: str
    windows: tuple[Mapping[str, Any], ...] = ()
    owner_id: str = ""
    subscription_id: str | None = None
    kind: str | None = None
    copy: Mapping[str, Any] | None = None
    """The sealed record the answer's token was opened from, which a `quota` reading names (`quota.reading.copy_of`)."""


class Reports:
    """Observations of the HTTP threads for the loop; at most `MAX_REPORTS` wait (the oldest go first)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: deque[Observation] = deque(maxlen=MAX_REPORTS)
        self._dropped = 0

    def add(self, item: Observation) -> None:
        with self._lock:
            if len(self._items) == MAX_REPORTS:
                self._dropped += 1  # the oldest goes; counted, so the loop logs it
            self._items.append(item)

    def take(self) -> list[Observation]:
        with self._lock:
            items = list(self._items)
            self._items.clear()
            return items

    def dropped(self) -> int:
        """How many observations were dropped at the bound since the last call (counted down to zero)."""
        with self._lock:
            found, self._dropped = self._dropped, 0
            return found
