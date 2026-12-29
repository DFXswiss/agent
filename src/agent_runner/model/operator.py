"""The organization's pool: further subscriptions shared with it (05-runner.md sections 10.1, 10.2; ADR-090 section 3;
ADR-538).

Sessions of an organization may run on a further subscription of a user that is shared with it, or that the
operator shares with every organization the verified platform log grants the operator's subscriptions
(`org_operator_subscriptions`, root-signed, ADR-079). A change of the log takes effect at the runner's next refresh of
the platform log, without a restart. Towards the hub and the web client the access kind is `claude_subscription`
(`subscription`); that the pool was used is only in the runner log.

- **No token files** (ADR-538, owner rule of 2026-12-27: a subscription always has a mail address): until then the
  operator put token files into `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR`. A token file is no subscription and no access
  any more: none is read, measured or reported, an order that names one is refused (`missing`, `model.ordered.entry`),
  and a gateway that still holds the token of one gets the test of an ended release (`Pool.ended`). A further
  subscription with `use: pool` replaces it. The two settings are accepted and ignored (`config.RETIRED_NAMES`), and
  the runner deletes no file.
- **No choice** (KONZEPT E-73, ADR-818 sections 1 and 10): the hub decides which subscription a session runs on and
  sends it as the session's access order (`model.orders`). This device ranks no entry, estimates no load, keeps no
  block, no deferral and no exhaustion of an entry and moves no session to another one: it reads the entries, checks
  the ordered one (`model.ordered.entry`) and reports what its gateway observed (`model.orders.observed`).
- **Binding** (`bind`, table `runner.operator_binding`): the entry a session's gateway was provisioned from - its name,
  never a value. The gateway of the guest holds the token it was provisioned with; whenever the version of the bound
  record changes the runner provisions the current token again (`model.gateways`, the task `operator_subscriptions`
  checks every `tasks.TICK_S`), so a renewed short-lived token never ends the session. The binding survives a restart
  of the daemon. It records what was carried out (the usage of the session names the subscription that served it,
  `model.served`); nothing is decided with it.
- **Shared subscriptions** (KOR-69, ADR-090 section 3): further subscriptions of users that the desired state
  lists (`subscriptions.shared`) are the pool's entries named `sub-<record ID>` (`refresh_shared`) - **only the
  records an access order of this device names** (`orders.records`, ADR-090 section 3 as amended by ADR-818 section 5)
  **and the records its live sessions are bound to or hold as their installed holder** (`_installed`: the gateway of
  such a session may hold the record's token - a binding is written before a delivery and proves none, so the holder
  a session's row keeps counts as well -, and its sealed use is checked for as long as it may - also without an
  order): a listed record nobody is ordered onto, bound to or holds is never opened. The record is fetched and
  verified like every record of its owner (`credentials.subscriptions`) and used only for a session of an
  organization that both the hub releases it for - `orgs` of its row, the one rule of the hub's list and of the
  placement (ADR-788; a row without valid `orgs` releases nothing for a new session, `Pool.former`) - and its
  **sealed** `use` allows - `orgs` names it (a record of the organization itself without a use: that organization), or
  `pool` and the owner holds the platform role `operator` while the organization may use the operator's pool
  (`allows`). The hub names an organization for the pool only while the verified platform log grants it (ADR-788
  section 2 c). A record without a token, with a use out of form or that does not open is no entry. The list names the
  second program's records too, each with its `kind`: they never enter the pool (`shared_rows`), and `model.ordered`
  checks their release and sealed use by the same two rules. A session bound to an entry that is no longer
  released for its organization (`Pool.ended`: the hub's list no longer names the organization for this device - also
  when the device lost the owner's key eligibility, ADR-788 section 2 h -, or the sealed use no longer allows it)
  loses its access at once (`model.gateways`, ADR-788 section 4) - it never keeps the token of a subscription the
  list no longer shows; what it runs on next is the hub's order. The entry's identity is its record version. A pool
  exists once the desired state lists a shared subscription (`ensure`).
  **The own sessions** (ADR-1882, "Built: the own sessions as a use"): a use that names the record's owner itself serves
  every session of that person, in whatever organization, and nobody else's (`own`). The hub's row then names the owner
  among `orgs`, and the session is served for `own:<its owner>` besides its organizations (`hosted.served_for`), so the
  same two checks hold: the list names the person, and the sealed use of a record of exactly that person does.
  The device's copy of a record is not trusted
  beyond its token (HOT-26): when the token's `expires_at` passed, the record is fetched from the hub before the entry
  is used again (at most every `FETCH_RETRY_S`) - a renewal of the measuring device whose `credentials` hint this
  device missed would else hand a session the expired token ("401 OAuth access token has expired"). While the hub has
  nothing newer an expired entry is no entry: the runner's check refuses the order for it (`token_expired`).
- Tokens are kept in memory only and handed to the guest in the provisioning body; they never appear in a log line, a
  metric, an error or the store.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from agent_runner.credentials import cache, subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.log.platform import PlatformState
from agent_runner.model import limits, orders, provision
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions import records as session_records

ATTRIBUTE = "model_operator_pool"
TOKEN_PREFIX = "sk-" + "ant-oat"
TOKEN_RE = re.compile(re.escape(TOKEN_PREFIX) + r"[0-9]{2}-[A-Za-z0-9_-]{16,4000}")
"""The access token of a Claude subscription (the format check of `login.setup_token.TOKEN_RE`)."""
MAX_BYTES = 4096


Identity = tuple[int, int, int, int]
"""`(0, 0, version, turn)`: the record version of an entry and how often another login took the record's place at the
same or a lower version (`_turned`), so a gateway never keeps the token of the one before; the first two places held a
token file's identity."""
SHARED_PREFIX = "sub-"
OPERATOR_ROLE = "operator"
FETCH_RETRY_S = 60.0
"""A shared subscription's record is fetched from the hub at most once in this time (a failed fetch, a stale token)."""
EXPIRY_MARGIN_S = 60.0
"""A shared token this close to its `expires_at` counts as expired (a request takes a while)."""
OWN_PREFIX = "own:"
"""What a session is served for as one of its owner's own (`own`): never an organization, so no check of an
organization ever takes a person's ID for one."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
USE_ORGS_MAX = 50
"""The most organizations a sealed use names (its contract's `maxItems`)."""


@dataclass(frozen=True)
class Use:
    """The sealed use of a shared subscription: its owner, `pool` and the organizations."""

    owner: str
    pool: bool
    orgs: frozenset[str]
    version: int
    stated: bool = field(default=True, compare=False)
    """The record has a sealed use; without one it serves its owner only when that is an organization (`_use`)."""


@dataclass(frozen=True)
class Entry:
    """The current token of a further subscription and the identity of the record version that holds it."""

    identity: Identity
    token: str

    def __repr__(self) -> str:
        return f"Entry(identity={self.identity!r}, token=<redacted>)"


def parse_token(data: bytes) -> str | None:
    """The access token of a record's body (one line), or None."""
    if len(data) > MAX_BYTES:
        return None
    try:
        text = data.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return text if TOKEN_RE.fullmatch(text) else None


@dataclass
class Pool:
    """The organization's pool of one daemon (module docstring)."""

    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    log: Callable[[str], None] = lambda _text: None
    bindings: dict[str, str] = field(default_factory=dict)
    """Session ID -> entry name (mirror of `runner.operator_binding`)."""
    loaded: bool = False
    reported: dict[str, object] = field(default_factory=dict)
    platform: Callable[[], PlatformState | None] = lambda: None
    """The verified platform state of the daemon (`orgs.book`), None before the first verification."""
    shared: dict[str, Entry] = field(default_factory=dict)
    """`sub-<record ID>` -> the entry of a shared subscription (`refresh_shared`)."""
    uses: dict[str, Use] = field(default_factory=dict)
    failed: dict[str, float] = field(default_factory=dict)
    """Record ID -> time its last fetch failed."""
    checked: dict[str, float] = field(default_factory=dict)
    """Record ID -> time it was last fetched because the token the pool held was stale (HOT-26, `_fetch`)."""
    expires: dict[str, float] = field(default_factory=dict)
    """`sub-<record ID>` -> wall time its access token expires (`expires_at` of a full login, ADR-092)."""
    lapsed: set[str] = field(default_factory=set)
    """`sub-<record ID>` whose record was opened and verified by the last `refresh_shared` but whose token expired
    (`_expired`): no entry - its token is offered to nobody -, but its verified sealed use stays in `uses`, so an ended
    release it shows is still known (`ended`; Review 2 of #2371 at 24fb8e53, finding 2)."""
    handed_over: dict[str, int] = field(default_factory=dict)
    """`sub-<record ID>` -> the highest record version a renewal of this device handed over (`renewed`): no refresh
    publishes a lower version of the record, whether the handed-over token is usable or not - the provider replaced
    the lower version's token. The mark goes once a record of at least that version was verified, or another login that
    was stored again under the ID (`_shared_entry`, `handed_at`), or the release of the record ended
    (`_forget_ended`); the verified release decision stays (`lapsed`; Review 2 of #2371 at 3ef3e7ad)."""
    handed_at: dict[str, str] = field(default_factory=dict)
    """`sub-<record ID>` -> the time (`ts` of the header) at which the login was signed that the renewal of
    `handed_over` replaced. A record at a lower version that was signed later is no former version of it: the record
    was removed and stored again, which begins at version 1 (`credentials.cache.stored_again`)."""
    read: dict[str, str | None] = field(default_factory=dict)
    """`sub-<record ID>` -> the signature of the record this pool opened last: another one at the same version is
    another login and is opened (`_shared_entry`)."""
    published: dict[str, tuple[int, int, str]] = field(default_factory=dict)
    """`sub-<record ID>` -> the version, the turn and the digest of the token that entered the pool last (`_turned`).
    Kept after the end of a release as well, so no turn comes twice while the daemon runs."""
    refreshing: asyncio.Lock = field(default_factory=asyncio.Lock)
    """Held by `refresh_shared` for its whole run: two refreshes never overlap, so neither discards the other's
    verified release decisions (`uses`, `lapsed`) nor removes an entry the other has just verified (Review 2 of #2371
    at 2fa4fcf3, finding 3)."""
    released: dict[str, frozenset[str]] | None = None
    """`sub-<record ID>` -> the organizations the hub releases it for (`orgs` of its row of `subscriptions.shared`,
    the one rule of list and placement, ADR-788); None while no desired state with that list was read."""
    unknown: frozenset[str] = frozenset()
    """`sub-<record ID>` listed in a row without valid `orgs` (a hub before ADR-788): read, but released for no new
    session; a session already running on it stays by the former rules (`former`) and has no known end (`ended`)."""
    partial: bool = False
    """The list held a row the runner cannot read (not an object, a malformed record or owner ID): it is no complete
    projection, so an entry it does not name has no known end (`ended`, REVIEW.md "An automatic write on uncertain
    data")."""

    def __repr__(self) -> str:
        return f"Pool(shared={sorted(self.shared)!r})"

    def allowed(self, name: str, org_id: str | None) -> bool:
        """`name` may serve a session of `org_id`: the hub releases it for the organization and its sealed use allows
        the organization as well (module docstring)."""
        return self.lists(name, org_id) and self.seals(name, org_id)

    def former(self, name: str, org_id: str | None) -> bool:
        """A session of `org_id` already running on `name` may stay on it by the former rules: the list names it in a
        row without valid `orgs` (`unknown`, a hub before ADR-788) and its sealed use allows the organization. Never a
        choice for a new session (`allowed`)."""
        use = self.uses.get(name)
        return name in self.unknown and use is not None and self._sealed(use, org_id)

    def lists(self, name: str, org_id: str | None) -> bool:
        """The hub's list releases the shared entry for the organization (ADR-788), or names the person of the own
        sessions (`own`)."""
        return self.released is not None and listed_as(org_id) in self.released.get(name, frozenset())

    def seals(self, name: str, org_id: str | None) -> bool:
        """The sealed use of the shared entry allows the organization (`_sealed`); never an entry without a use."""
        use = self.uses.get(name)
        return use is not None and self._sealed(use, org_id)

    def _sealed(self, use: Use, org_id: str | None) -> bool:
        """The sealed use allows the organization (`sealed_allows`, ADR-090 section 3)."""
        return sealed_allows(self.platform(), use, org_id)

    def ended(self, name: str, org_id: str | None) -> bool:
        """The entry `name` is no longer released for a session of `org_id` (ADR-788 section 4): the hub's list,
        once read, does not release it for the organization, or its sealed use no longer allows it. A token file is
        released for nobody (ADR-538): a session still bound to one, or whose gateway holds one, always gets True. An
        entry that is still released but cannot be opened right now (a failed fetch, an expired token), an entry the
        list names without valid `orgs` (`unknown`), an entry a list with an unreadable row does not name (`partial`)
        and a pool that has read no list yet are never ended: their sessions keep the existing rules."""
        if not name.startswith(SHARED_PREFIX):
            return True
        if self.released is None or name in self.unknown or self.unsettled(name):
            return False
        if not self.lists(name, org_id):
            return True
        use = self.uses.get(name)
        return use is not None and not self._sealed(use, org_id)

    def unsettled(self, name: str) -> bool:
        """The shared entry `name` is not named by a list that held a row the runner cannot read (`partial`): it may be
        that row, so neither its end nor its revocation is known - its sessions keep what they hold."""
        listed = self.released is not None and name in self.released
        return name.startswith(SHARED_PREFIX) and self.partial and not listed

    def serves(self, org_id: str | None) -> bool:
        """The organization may use the operator's pool (`allows`) or a shared subscription of this device."""
        return self.allows(org_id) or any(self.allowed(name, org_id) for name in self.shared)

    def releases_nothing(self, org_id: str | None) -> bool:
        """Every entry of the pool has ended for a session of `org_id`, whichever it may hold: a complete list was read
        (not `partial`, no row without valid `orgs`) that releases no shared entry for the organization. The verified
        end for a gateway whose entry is not known (an unknown holder with only its origin on the pool,
        `model.gateways._origin_ended`); never a guess."""
        if self.released is None or self.partial or self.unknown:
            return False
        return not any(listed_as(org_id) in orgs for orgs in self.released.values())

    def allows(self, org_id: str | None) -> bool:
        """The organization may use the operator's pool by the verified platform log (`pool_allows`)."""
        return pool_allows(self.platform(), org_id)

    def note(self, key: str, value: object, text: str) -> None:
        """Log `text` when `key` changes to `value` (one line per change, not per refresh)."""
        if self.reported.get(key) != value:
            self.reported[key] = value
            if value is not None:
                self.log(f"runner.model {text}")

    def lapses(self, name: str) -> bool:
        """The token of the shared entry `name` cannot be good any more: its `expires_at` passed, with
        `EXPIRY_MARGIN_S` (HOT-26). Asked when a token is read into the pool (`_stale`, `_expired`) and again when it is
        handed out (`current`), so a token accepted early in a refresh that expires while the refresh waits for other
        records is never handed out (Review 2 of #2371 at aadebc80, finding 3)."""
        expiry = self.expires.get(name)
        return expiry is not None and self.wall() >= expiry - EXPIRY_MARGIN_S

    def current(self, name: str) -> tuple[str, Identity] | None:
        """The current token of an entry this device reads one from, else None: also None for a shared entry whose
        token lapsed since it entered the pool (`lapses`). The one read of a token every consumer takes
        (`gateways.bound_target`, `ordered.entry`); the verified sealed use of the record stays for the release
        decision (`uses`, `ended`)."""
        entry = self.shared.get(name)
        if entry is None or self.lapses(name):
            return None
        return entry.token, entry.identity


def own(owner_id: str) -> str:
    """What a session of `owner_id` is served for besides its organizations: its owner's own sessions (module
    docstring)."""
    return OWN_PREFIX + owner_id


def listed_as(served: str | None) -> str | None:
    """How a row of `subscriptions.shared` names `served` in `orgs`: an organization by its ID, the own sessions of a
    person (`own`) by that person's."""
    return None if served is None else served.removeprefix(OWN_PREFIX)


def platform_of(context: Any) -> Callable[[], PlatformState | None]:
    """The verified platform state of the daemon's book (`orgs.book`); always None for a context without identity."""
    if getattr(context, "identity", None) is None:
        return lambda: None
    return lambda: book_for(context).platform_state


def pool_allows(state: PlatformState | None, org_id: str | None) -> bool:
    """The organization may use the operator's pool: by its latest `org_operator_subscriptions` in the verified platform
    log `state` (ADR-079 section 3). The rule of `Pool.allows`; a central executor applies it too."""
    return org_id is not None and state is not None and state.operator_subscribed(org_id)


def sealed_allows(state: PlatformState | None, use: Use, org_id: str | None) -> bool:
    """The sealed use of a further subscription allows the organization (ADR-090 section 3): it names it, or its `pool`
    is set, its owner holds the role `operator` in the verified platform log and the organization may use the pool
    (`pool_allows`). Which organizations the pool may serve at all is the hub's: its row names only organizations the
    platform log grants (`Pool.lists`, ADR-788 section 2 c). The own sessions of a person (`own`) only a record of that
    person whose sealed use names it. The rule of `Pool.seals`, of the relay and of the second program's records
    (`sealed_use_allows`)."""
    if org_id is not None and org_id.startswith(OWN_PREFIX):
        return use.stated and use.owner in use.orgs and org_id == own(use.owner)
    if org_id in use.orgs:
        return True
    if not use.pool or state is None or not state.has_role(use.owner, OPERATOR_ROLE):
        return False
    return pool_allows(state, org_id)


def sealed_use_allows(context: Any, owner: str, value: object, org_id: str) -> bool:
    """The sealed use `value` of a subscription of `owner`, of either program, allows `org_id` on this device:
    `sealed_allows` with the daemon's verified platform state (`platform_of`; ADR-538 section 3a). A use out of form
    allows nothing, and none at all what `_use` says."""
    use = _use(owner, 0, value)
    return use is not None and sealed_allows(platform_of(context)(), use, org_id)


def serves_owner(owner: str, kind: str, body: Mapping[str, Any]) -> bool:
    """The opened record `body` of `kind` of `owner` may serve the owner's own sessions, on every path that gives its
    token to them (`model.access.owner_opened`, `relay.resolver`). The hub alone says which record is the primary one,
    so without this check it could give the own sessions a subscription its owner only measures or released to others.

    A sealed use decides alone: it has to name the owner. The pool, which serves organizations, a use out of the form
    of its contract (`in_form`) and a null one name nobody. Without a use a record serves its owner, but not one of
    the first program with a name or a note (`provision.unchosen`): that is the body of a further subscription without
    a chosen use, which is measured only. The clients seal the owner's permission with the first name or note of a
    primary record. One of the second program with a name and without a use still serves, because such primary records
    are in use from before the clients sealed it."""
    if "use" not in body:
        return not provision.unchosen(kind, body)
    use = body["use"]
    return in_form(use) and owner in use["orgs"]


def in_form(use: Any) -> bool:
    """The sealed use has exactly the form of its contract (`contracts/credentials/claude_subscription.json`, the same
    for the second program): `pool` and at most `USE_ORGS_MAX` different IDs in `orgs`."""
    if not isinstance(use, Mapping) or set(use) != {"pool", "orgs"} or not isinstance(use["pool"], bool):
        return False
    orgs = use["orgs"]
    return (
        isinstance(orgs, list)
        and len(orgs) <= USE_ORGS_MAX
        and all(is_uuid7(org) for org in orgs)
        and len(set(orgs)) == len(orgs)
    )


def pool_for(context: Any) -> Pool | None:
    """The pool of a daemon context (`ensure` makes it), None without one."""
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, Pool) else None


# -- bindings (`runner.operator_binding`) ------------------------------------------------------------------------------


@asynccontextmanager
async def _on(context: Any, held: Any = None) -> AsyncIterator[Any]:
    """`held` when the caller holds a store connection (the journal consumer in its transaction), else one of the
    pool: a task that holds one connection never waits for a second one (review of HOT-42)."""
    if held is not None:
        yield held
        return
    async with store_session(context.pool) as conn:
        yield conn


async def load(context: Any, pool: Pool, conn: Any = None) -> None:
    """The bindings of the store, once per daemon; on `conn` when the caller holds one (`_on`)."""
    if pool.loaded:
        return
    async with _on(context, conn) as db:
        cursor = await db.execute("SELECT session_id::text, file_name FROM runner.operator_binding")
        rows = await cursor.fetchall()
    pool.bindings.update({row[0]: row[1] for row in rows})
    pool.loaded = True


async def bound(context: Any, session_id: str, conn: Any = None) -> str | None:
    """The entry `session_id` is bound to; None without a pool or when the session is not bound. The pool is that of
    `ensure`: after a restart it exists before its first use as well, so the binding of a session still running on it
    is seen."""
    pool = ensure(context)
    if pool is None:
        return None
    await load(context, pool, conn)
    return pool.bindings.get(session_id)


async def stored_binding(context: Any, session_id: str) -> str | None:
    """The entry the store binds `session_id` to (`runner.operator_binding`), read without a pool: after a restart
    no pool may exist yet whose bindings `bound` reads (`gateways._pool_evidence`)."""
    async with store_session(context.pool) as conn:
        cursor = await conn.execute(
            "SELECT file_name FROM runner.operator_binding WHERE session_id = %s", (session_id,)
        )
        row = await cursor.fetchone()
    return None if row is None else str(row[0])


async def used_pool(context: Any, session_id: str) -> bool:
    """The session was bound to an entry of the pool once (`runner.operator_origin`, written by `bind` and kept by
    `unbind`): durable evidence that its guest may still hold such an entry when an order that moved it off the pool
    unbound it and cleared its holder before a delivery that never completed (`gateways._pool_evidence`)."""
    async with store_session(context.pool) as conn:
        cursor = await conn.execute("SELECT 1 FROM runner.operator_origin WHERE session_id = %s", (session_id,))
        row = await cursor.fetchone()
    return row is not None


async def bind(context: Any, pool: Pool, session_id: str, name: str) -> None:
    await load(context, pool)
    pool.bindings[session_id] = name
    async with store_session(context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.operator_binding (session_id, file_name) VALUES (%s, %s) "
            "ON CONFLICT (session_id) DO UPDATE SET file_name = EXCLUDED.file_name, bound_at = now()",
            (session_id, name),
        )
        # the origin outlives the binding: usage processed after the session ended is still charged (KOR-31)
        await conn.execute(
            "INSERT INTO runner.operator_origin (session_id) VALUES (%s) ON CONFLICT DO NOTHING", (session_id,)
        )
        # a session on the pool provisioned from another entry in place: its access key names the new entry
        # (`model.access.stored_access`; a start or resume writes label and key itself)
        await conn.execute(
            "UPDATE runner.session SET model_key = %s WHERE id = %s AND model_label = 'operator'",
            (limits.operator_key(name), session_id),
        )


async def unbind(context: Any, session_id: str) -> None:
    """The session no longer uses the pool (its order names another access). Without a pool - none is made while the
    desired state lists no shared subscription - the row of an earlier daemon goes all the same: a pool made later
    would else load the stale binding (`load`) and take the session for one of that entry."""
    pool = pool_for(context)
    if pool is not None:
        await load(context, pool)
        if pool.bindings.pop(session_id, None) is None:
            return
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.operator_binding WHERE session_id = %s", (session_id,))


async def prune(context: Any, keep: set[str]) -> None:
    """Drop the bindings of sessions that are no longer live (no gateway holds their token any more)."""
    pool = pool_for(context)
    if pool is None:
        return
    await load(context, pool)
    gone = [sid for sid in pool.bindings if sid not in keep]
    if not gone:
        return
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.operator_binding WHERE session_id = ANY(%s::uuid[])", (gone,))
    for sid in gone:
        del pool.bindings[sid]
        pool.reported.pop(f"kept:{sid}", None)


# -- shared subscriptions (KOR-69, ADR-090 section 3) ------------------------------------------------------------


def _org_ids(value: object) -> frozenset[str] | None:
    if not isinstance(value, list) or not all(isinstance(org, str) and _UUID_RE.fullmatch(org) for org in value):
        return None
    return frozenset(value)


def listed_shared(
    desired: Mapping[str, Any] | None, kind: str | None = None
) -> list[tuple[str, str, frozenset[str] | None]] | None:
    """`(record ID, owner, organizations)` of `subscriptions.shared` of the desired state for the program of `kind`
    (None: the first one), None when the desired state has no such list. Malformed rows are left out
    (`Pool.partial`); a row without valid `orgs` (a hub before ADR-788) has None for them: the runner never widens a
    release to organizations the hub did not name (`refresh_shared`)."""
    rows = subscriptions.shared_rows(desired, kind)
    if rows is None:
        return None
    found: list[tuple[str, str, frozenset[str] | None]] = []
    for row in rows:
        record = row.get("subscription_id") if isinstance(row, Mapping) else None
        owner = row.get("owner_id") if isinstance(row, Mapping) else None
        if (
            isinstance(record, str)
            and isinstance(owner, str)
            and _UUID_RE.fullmatch(record)
            and _UUID_RE.fullmatch(owner)
        ):
            assert isinstance(row, Mapping)  # a record ID was read from it
            # an empty `orgs` is no release either (the contract asks for at least one): unknown, never an end
            found.append((record, owner, _org_ids(row.get("orgs")) or None))
    return found


def _desired(context: Any) -> Mapping[str, Any] | None:
    from agent_runner.model.gateways import running_service  # noqa: PLC0415 - gateways imports this module

    service = running_service(context)
    return None if service is None else service.env.desired


def ensure(context: Any, *, held: bool = False) -> Pool | None:
    """The pool of the daemon, made once the desired state lists a shared subscription (module docstring), or - `held`:
    a session of this device holds or is bound to an entry by its persisted state (`gateways._pool_evidence`) - once the
    desired state has the complete list, also an empty one, so a daemon restarted after the list dropped that entry
    evaluates the list against what the session holds (Review 2 of #2371, finding 1)."""
    found = pool_for(context)
    if found is not None or context is None or getattr(context, "identity", None) is None:
        return found
    listed = listed_shared(_desired(context))
    if not listed and not (held and listed is not None):
        return None

    def log(text: str) -> None:
        context.log.write(text + "\n")
        context.log.flush()

    created = Pool(log=log, platform=platform_of(context))
    setattr(context, ATTRIBUTE, created)
    return created


def _use(owner: str, version: int, value: object) -> Use | None:
    """The sealed use of a record. A body without one names its owner alone: an organization's subscription then serves
    that organization, as the hub's default mirror says (ADR-1882, amendment of 2026-12-27), and a person's serves
    nobody, since no organization has a person's ID; one out of form is None."""
    if value is None:
        return Use(owner=owner, pool=False, orgs=frozenset({owner}), version=version, stated=False)
    if not isinstance(value, Mapping) or not isinstance(value.get("pool"), bool):
        return None
    orgs = _org_ids(value.get("orgs"))
    if orgs is None:
        return None
    return Use(owner=owner, pool=value["pool"], orgs=orgs, version=version)


def _stale(pool: Pool, name: str) -> bool:
    """The entry's token cannot be good any more: its expiry passed (with `EXPIRY_MARGIN_S`). A renewal at the hub
    then has a newer record (HOT-26)."""
    return pool.lapses(name)


async def _fetch(context: Any, pool: Pool, record_id: str, *, stale: bool) -> subscriptions.Subscription | None:
    """The record from the hub; None when it cannot be had now. Not again within `FETCH_RETRY_S` after a failed
    fetch, nor - for a stale token (`stale`) - after the last fetch for it."""
    now = pool.clock()
    if now - pool.failed.get(record_id, float("-inf")) < FETCH_RETRY_S:
        return None
    if stale:
        if now - pool.checked.get(record_id, float("-inf")) < FETCH_RETRY_S:
            return None
        pool.checked[record_id] = now
    try:
        return await subscriptions.fetch(context, record_id)
    except Exception as exc:
        pool.failed[record_id] = now
        pool.note(f"shared:{record_id}", type(exc).__name__, f"shared_unusable id={record_id} reason=fetch")
        return None


def _expiry(value: object) -> float | None:
    try:
        return None if not isinstance(value, str) else datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


async def _present_login(context: Any, pool: Pool, record_id: str) -> subscriptions.Subscription | None:
    """The present login of a listed shared subscription: the device's copy, read anew when its token expired or this
    device knows a newer login of the record (`cache.superseded`). None without one, also while the hub answers a
    former login."""
    name = SHARED_PREFIX + record_id
    async with store_session(context.pool) as conn:
        held = found = await subscriptions.cached(conn, record_id)
        behind = held is not None and await cache.superseded(conn, held.record)
    if held is None or behind:
        pool.shared.pop(name, None)  # before the read: the token may be withdrawn, and the read may be cancelled
        found = await _fetch(context, pool, record_id, stale=behind)
    elif _stale(pool, name):
        found = await _fetch(context, pool, record_id, stale=True) or held
    if found is None or found is held:
        return found
    async with store_session(context.pool) as conn:
        behind = await cache.superseded(conn, found.record)
    if behind:
        pool.note(f"shared:{record_id}", "former", f"shared_unusable id={record_id} reason=former")
    return None if behind else found


async def _still_entry(context: Any, pool: Pool, found: subscriptions.Subscription) -> bool | None:
    """Whether the entry of `found`, the record the pool read before, stays. The same record is not opened again, but
    its author is checked again: one a new pairing replaced or the person revoked since is no writer any more, and the
    entry leaves the pool (ADR-082 section 9.14). None: another read brought a withdrawal or the deletion of the
    record meanwhile."""
    record_id = found.id
    try:
        await subscriptions.verify(context, record_id, found.owner, found.record)
    except RecordRefused:
        pool.note(f"shared:{record_id}", "invalid", f"shared_unusable id={record_id} reason=invalid")
        return False
    async with store_session(context.pool) as conn:
        serves = await cache.serves(conn, found.record)
    return not _expired(pool, SHARED_PREFIX + record_id) if serves else None


async def _shared_entry(context: Any, pool: Pool, record_id: str, owner: str) -> bool:
    """Read one listed shared subscription into the pool (`_entry`); True when it is an entry now. A record that changed
    while its author was checked is out of the pool at once and is read a second and last time."""
    stays = await _entry(context, pool, record_id, owner)
    if stays is None:
        pool.shared.pop(SHARED_PREFIX + record_id, None)
        stays = await _entry(context, pool, record_id, owner)
    return stays is True


async def _entry(context: Any, pool: Pool, record_id: str, owner: str) -> bool | None:
    """One read of `_shared_entry`; None when the record changed while its author was checked. A token that expired is
    never handed out again from the device's copy: the record is fetched from the hub first (a renewal on another device
    whose hint this device missed, HOT-26); while the hub has nothing newer the entry stays out. Neither is one of a
    login this device knows a newer one of an entry (`_present_login`). An entry whose login this device knows to be no
    longer the present one leaves the pool before the record is read again. The entry of a login the copy already
    replaced gives way once that copy is opened, or leaves when the opening fails or is cancelled."""
    name = SHARED_PREFIX + record_id
    found = await _present_login(context, pool, record_id)
    if found is None or found.owner != owner or found.primary:
        return False
    known, (_version, sig) = pool.uses.get(name), found.state
    same = known is not None and known.version == found.version and pool.read.get(name, sig) == sig
    if same and name in pool.shared:
        return await _still_entry(context, pool, found)
    try:
        async with subscriptions.opened(context, found, serving=True) as body:
            token, use = parse_token(str(body.get("token", "")).encode()), _use(owner, found.version, body.get("use"))
            expiry = _expiry(body.get("expires_at"))
    except CredentialUnavailable as exc:
        pool.note(f"shared:{record_id}", exc.reason, f"shared_unusable id={record_id} reason={exc.reason}")
        return False
    except BaseException:  # also a cancelled read: a former login of the record never stays in the pool
        pool.shared.pop(name, None)
        raise
    if token is None or use is None:
        pool.note(f"shared:{record_id}", "unused", f"shared_unusable id={record_id} reason=unused")
        return False
    pool.reported.pop(f"shared:{record_id}", None)
    pool.read[name] = sig
    if found.version >= pool.handed_over.get(name, found.version) or _signed_later(pool, name, found.record):
        # a verified record of at least the handed-over version, or a login stored again after the one it renewed
        pool.handed_over.pop(name, None)
        pool.handed_at.pop(name, None)
    return _published(pool, name, Entry((0, 0, found.version, 0), token), use, expiry)


def _signed_later(pool: Pool, name: str, record: Mapping[str, Any]) -> bool:
    """The verified `record` was signed later than the login the last hand-over replaced (`Pool.handed_at`)."""
    before = pool.handed_at.get(name)
    return before is not None and str(record["header"]["ts"]) > before  # one fixed form of time


def _turned(pool: Pool, name: str, entry: Entry) -> Entry:
    """`entry` with its turn (`Identity`): one more than that of the entry published before it when this one has a lower
    version, or another token at the same version. Both are another login under the same record ID."""
    version, digest = entry.identity[2], hashlib.sha256(entry.token.encode()).hexdigest()
    turn, before = 0, pool.published.get(name)
    if before is not None:
        other = version < before[0] or (version == before[0] and digest != before[2])
        turn = before[1] + (1 if other else 0)
    pool.published[name] = version, turn, digest
    return replace(entry, identity=(0, 0, version, turn))


def _published(pool: Pool, name: str, entry: Entry, use: Use, expiry: float | None) -> bool:
    """The opened and verified record `name` with its sealed use and the end of its token: the use is kept, and the
    token enters the pool only when it has not expired - decided before it is published, so an expired token is never
    in the pool, not even for the rest of the refresh, while the verified use of its record stays (`Pool.lapsed`;
    Review 2 of #2371 at 2fa4fcf3, finding 3). A version below the one a renewal of this device handed over
    (`Pool.handed_over`) is never published: its token was replaced at the provider, and the end the renewal brought
    stays."""
    pool.uses[name] = use
    if entry.identity[2] < pool.handed_over.get(name, entry.identity[2]):
        pool.lapsed.add(name)
        return False
    if expiry is None:
        pool.expires.pop(name, None)
    else:
        pool.expires[name] = expiry
    if _expired(pool, name):
        return False
    pool.shared[name] = _turned(pool, name, entry)
    return True


def renewed(pool: Pool, name: str, entry: Entry, expires_at: str | None) -> bool:
    """The token a renewal of this device hands over (`model.gateways.hand_over`) under the rule of an opened record
    (`_published`): it enters the pool with its end (`expires_at` of the renewal) only when it has not expired, and the
    verified sealed use of its record stays whatever the token is - so a renewed token that expires within
    `EXPIRY_MARGIN_S` is never handed out (`Pool.current`; Review 2 of #2371 at 016dd173, finding 1). False without a
    verified use of the record. Whatever the new token is, its version is marked handed over (`Pool.handed_over`) and
    the former entry leaves the pool, so no later refresh publishes a lower version of the device's copy again
    (Review 2 of #2371 at 3ef3e7ad)."""
    handed(pool, name, entry.identity[2])
    use = pool.uses.get(name)
    if use is not None and _published(pool, name, entry, use, _expiry(expires_at)):
        return True
    pool.shared.pop(name, None)
    return False


def handed(pool: Pool, name: str, version: int, at: str | None = None) -> None:
    """A renewal of this device handed over `version` of the shared entry `name`, made of the login signed `at`: the
    highest such version is kept (`Pool.handed_over`), whatever its token is, until a login signed later is renewed:
    its version counts, also when the record was stored again and the version is lower."""
    before = pool.handed_at.get(name)
    if at is not None and before is not None and at > before:
        pool.handed_over.pop(name, None)
    if at is not None and (before is None or at > before):
        pool.handed_at[name] = at
    pool.handed_over[name] = max(pool.handed_over.get(name, version), version)


def _expired(pool: Pool, name: str) -> bool:
    """The entry's token expired and the hub had nothing newer: no entry (logged once per expiry), but the record was
    verified, so its sealed use stays (`Pool.lapsed`)."""
    if not pool.lapses(name):
        return False
    pool.lapsed.add(name)
    expiry = pool.expires[name]
    pool.note(f"expired:{name}", expiry, f"shared_unusable id={name[len(SHARED_PREFIX) :]} reason=expired")
    return True


async def refresh_shared(context: Any, pool: Pool) -> None:
    """The shared subscriptions of the desired state as entries of the pool, with the organizations the hub releases
    each for (`Pool.released`; module docstring). Only the records an access order of this device names
    (`orders.records`, ADR-090 section 3 as amended by ADR-818 section 5), the records its live sessions are
    bound to (`Pool.bindings`) and those their gateways hold by their rows (`_installed`) are opened: a listed
    record nobody is ordered onto and no session runs on is no entry and its record is never opened. A bound or held
    record is opened without an order - a hub that sends none (`orders.obeys`), a session whose entry carries none, a
    subagent whose order waits without an access -, because the session's gateway holds its token: only the opened
    record says whether its sealed use still allows the session's organization (`Pool.ended`, ADR-788 section 4).
    Opening it offers it to nobody: this device chooses no entry. Refreshes never overlap (`Pool.refreshing`), and an
    entry whose check fails leaves the pool at once (`_refresh`)."""
    async with pool.refreshing:
        await _refresh(context, pool)


async def _refresh(context: Any, pool: Pool) -> None:
    """`refresh_shared` under its lock: a record whose check fails - it does not verify, open or carry a token, or its
    token expired - is out of `Pool.shared` the moment its check ends, never only at the end of the refresh, so its
    token is offered to nobody while the other records are read (Review 2 of #2371 at 2fa4fcf3, finding 3)."""
    desired = _desired(context)
    found = listed_shared(desired)
    listed = found or []
    released = {SHARED_PREFIX + record: orgs for record, _owner, orgs in listed if orgs is not None}
    pool.released = None if found is None else released
    # a row left out as unreadable may be the one of a running session: no known end for what the list does not name
    pool.partial = len(listed) < len(subscriptions.shared_rows(desired, None) or [])
    # a row without `orgs` releases nothing for a new session (`allowed`), but its entry is read, so a session already
    # running on it keeps the former rules (`former`) and has no known end (`ended`)
    pool.unknown = frozenset(SHARED_PREFIX + record for record, _owner, orgs in listed if orgs is None)
    _forget_ended(pool, {SHARED_PREFIX + record for record, _owner, _orgs in listed})
    ordered = orders.records(context, desired) if orders.obeys(desired) else frozenset()
    held = {name[len(SHARED_PREFIX) :] for name in pool.bindings.values() if name.startswith(SHARED_PREFIX)}
    if listed:
        held |= await _installed(context)
    pool.lapsed = set()
    kept: set[str] = set()
    for record_id, owner, _orgs in listed:
        if record_id not in ordered | held:
            continue
        if await _shared_entry(context, pool, record_id, owner):
            kept.add(SHARED_PREFIX + record_id)
        else:
            pool.shared.pop(SHARED_PREFIX + record_id, None)
    for name in [name for name in pool.shared if name not in kept]:
        del pool.shared[name]
    # an expired token leaves the pool, the verified release decision of its record does not: a sealed use without
    # the session's organization ends its release (`ended`) also when the new version's token cannot be handed out
    for name in [name for name in pool.uses if name not in kept and name not in pool.lapsed]:
        del pool.uses[name]


def _forget_ended(pool: Pool, names: set[str]) -> None:
    """The mark of a handed-over version (`Pool.handed_over`, `handed_at`) goes when the release of its record ended: a
    complete list was read (`Pool.released`, not `partial`) that does not name the record. A list the runner could not
    read completely, or none, ends nothing, so the mark stays."""
    if pool.released is None or pool.partial:
        return
    for name in [name for name in pool.handed_over if name not in names]:
        del pool.handed_over[name]
        pool.handed_at.pop(name, None)


INSTALLED_SQL = (
    "SELECT DISTINCT substr(held_holder, %s) FROM runner.session"
    " WHERE starts_with(held_holder, %s) AND NOT (state = ANY(%s))"
)
"""The records of the shared entries the gateways of sessions that have not ended hold by their rows."""


async def _installed(context: Any) -> set[str]:
    """The records of the shared subscriptions whose entry the gateway of a session that has not ended holds - the
    holder its row keeps (`runner.session.held_holder` `entry:sub-<record ID>`, written by `model.access.keep_held`
    once the guest took the entry, and kept across a restart of the daemon): opened by `refresh_shared` whatever the
    binding says now, so a binding an order replaced or dropped before a delivery that did not complete never hides the
    entry the guest holds, and its sealed use is still checked for the session's organization (Review 2 of #2349,
    finding 2)."""
    prefix = "entry:" + SHARED_PREFIX
    async with store_session(context.pool) as conn:
        cursor = await conn.execute(INSTALLED_SQL, (len(prefix) + 1, prefix, sorted(session_records.FINAL)))
        rows = await cursor.fetchall()
    return {str(row[0]) for row in rows}


async def refreshed(context: Any) -> Pool | None:
    """The pool (`ensure`) with its bindings loaded and the shared subscriptions read again."""
    pool = ensure(context)
    if pool is None:
        return None
    await load(context, pool)
    await refresh_shared(context, pool)
    return pool
