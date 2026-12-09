"""Operator subscriptions: the operator's Claude subscriptions for approved organizations (05-runner.md sections 1.3,
10.1, 10.2; ADR-052; KOR-23).

The operator puts access tokens of Claude subscriptions into `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR`, one file
`<name>.token` per subscription holding one line. The files are replaced from outside (atomically, `rename`) whenever
the token is renewed. Sessions of the organizations the verified platform log grants the operator's subscriptions
(`org_operator_subscriptions`, root-signed, ADR-079) may use this pool; an organization without such an entry may use
it while it is listed in `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS` (the list of ADR-052, kept for the move into the
log; an explicit entry of the log wins over it). A change of the log takes effect at the runner's next refresh of
the platform log, without a restart; for every other organization nothing changes. Towards the hub and the web
client the access kind is `claude_subscription` (`subscription`); that the operator's pool was used is only in the
runner log and the metrics.

- **Files** (`Pool.scan`): the directory must be a directory of the runner account, not a symbolic link, with no
  rights for group and others (0700); otherwise the whole pool is unusable. A token file must be a regular file of the
  runner account with no rights for group and others (0600); it is opened with `O_NOFOLLOW` and checked with `fstat`
  before a single byte is read, so a symbolic link, a file of another owner, a wider mode or anything else than a
  regular file is ignored, reported once in the log (`runner.model operator_file_ignored file=<name>
  reason=<reason>`) and never read. The content must be one access token of a Claude subscription (`sk-ant-oatNN-…`,
  the format check of the subscription login); a refresh token or anything else is ignored with `reason=format`.
  A file is read again only when its identity (device, inode, modification time, size) changed, so a renewed token is
  picked up at the next scan and an unchanged file costs one `open`/`fstat`.
- **Choice** (`Pool.choose`, ADR-081 section 3): among the usable files (not used up, ADR-081) the one with the
  lowest **estimated load** (`Pool.load`): the `used_percent` of its fullest window of the last reading
  (`quota.operator`) plus `START_SHARE` points for each session bound to it since that reading (not yet in the
  figure) and `LIVE_SHARE` points for each other session bound to it (it keeps drawing until the next reading). A file
  without a reading (its usage endpoint refused the token, or the reading had no window of the whole subscription)
  is on the same scale: it starts from the mean `used_percent` of the usable files with a reading (0 without any),
  and every session bound to it in this daemon counts `START_SHARE` (no figure ever contains it). Then the one with
  the fewest bound sessions, then the one unused the longest (bound or answered last), then by name. The estimate
  only orders the usable files: it never excludes one (no cap per file), so when only one file has room every start
  goes there. A session waits on a used-up entry (`used_up`, `model.access`) only while no entry it may use is usable
  (2026-12-01: "es gibt keine knappheit"); when there is none, `pick` logs every entry with the reason it is no
  choice (`operator_pool_empty ... skipped=<name>:<reason>,...`, `Pool.skipped`).
- **Binding** (`bind`, table `runner.operator_binding`): a session is bound to a file, never to a value. The gateway
  of the guest holds the token it was provisioned with; whenever the identity of the bound file changes the runner
  provisions the current content again (`model.gateways`, the task `operator_subscriptions` checks every
  `tasks.TICK_S`), so a short-lived token replaced in the file never ends the session. The binding survives a restart
  of the daemon.
- **Refusals** (`observed`, from the gateway's `usage` record of each request): `401`/`403` for the content the
  session was provisioned with blocks the file until its next change (not within `GRACE_S` after the session's gateway
  got a token, so a late record of a replaced token blocks nothing; at most one block or deferral per session within
  `LIMIT_S`, so a forged record of an untrusted guest cannot take the whole pool); the session's next renewal moves it
  to another usable file when there is one. `429` defers the file for `DEFER_S` for new choices only (the runner sees
  the status, not the `retry-after` header; a running session stays on its file, ADR-052 section 6). A `429` that is
  held against the file also counts towards its streak (`observe` answers True; `model.exhaustion`, ADR-081 section
  2): further `429` of the session that deferred the file count against the same file, never against another one
  within `LIMIT_S`. The blocks are kept in `runner.access_limit` with the file's identity (`model.limits`), so a
  restart keeps them until the file changes.
- **Used up** (ADR-081): a file whose access key `operator:<name>` is marked used up (`model.limits`) is
  `exhausted`: no new binding, and a bound session is moved to another usable file by its renewal (in place, the
  model stays); without one the gateway keeps what it holds and the reconcile step `model_fallback` pauses the
  session.
- **Models not in the plan** (HOT-26): an entry whose provider refused a model ("usage credits are required for this
  model", `model.limits.Limits.refuses`, for the content that was refused) is not chosen for a session on that model
  (`choose`/`pick`/`peek`/`used_up` with `model`); a session bound to it moves to another entry that is not known to
  refuse the model, by its renewal (`model.gateways.operator_target`); without one it keeps what it holds and waits
  (`model.fallback.renew`). It still serves other models.
- **The week of a required model** (ADR-641 section 6): for a session with a required model (`week` of
  `choose`/`pick`/`peek`/`used_up`) an entry whose latest reading shows the week of that model's family used up
  (`model.limits.Limits.week_until`, `Pool.week_full`) is no choice and is used up for that session until the week's
  reset (the release time of its wait; `held` starts a waiting session on it). Sessions without a required model count
  the whole windows only, as before.
- **Shared subscriptions** (KOR-69, ADR-090 section 3): further Claude subscriptions of users that the desired state
  lists (`subscriptions.shared`) join the pool as entries named `sub-<record ID>` (`refresh_shared`): the record is
  fetched and verified like every record of its owner (`credentials.subscriptions`) and used only for a session of an
  organization that both the hub releases it for - `orgs` of its row, the one rule of the hub's list and of this
  placement (ADR-788; a row without valid `orgs` releases nothing for a new session, `Pool.former`) - and its
  **sealed** `use` allows - `orgs` names
  it, or `pool` and the owner holds the platform role `operator` while the organization may use the operator's pool by
  the rule of the token files (`allows`). The hub names an organization for the pool only while the verified platform
  log grants it, so an organization the environment list alone grants gets the token files only (ADR-788 section 2 c,
  which ends the widening of 2026-12-01). A record without a token, without a use or that does not open is no entry.
  A session
  bound to an entry that is no longer released for its organization (`Pool.ended`: the hub's list no longer names the
  organization for this device - also when the device lost the owner's key eligibility, ADR-788 section 2 h -, or the
  sealed use no longer allows it) moves to another usable entry at its renewal; without one its
  access is withdrawn at once and it is paused or fails as a removed access (`model.gateways`, ADR-788 section 4) - it
  never keeps the token of a subscription the list no longer shows. The entry's identity is its record version, so a
  new login ends a block like a renewed file; the choice, binding, blocks, deferrals and exhaustion are those of the
  files. A pool exists without the directory once the desired state lists a shared subscription (`ensure`); metrics,
  `doctor`
  and `operator_quota` show the token files only; the quota of a shared entry is read like a file's (`quota.operator`)
  for the choice and the exhaustion. A token file named `sub-...` is no part of the pool (the prefix is reserved).
  The device's copy of a record is not trusted beyond its token (HOT-26): when the token's `expires_at` passed or the
  provider refused it, the record is fetched from the hub before the entry is used again (at most every
  `FETCH_RETRY_S`) - a renewal of the measuring device whose `credentials` hint this device missed would else hand
  every new or resumed session the expired token ("401 OAuth access token has expired"). While the hub has nothing
  newer an expired entry is no entry (sessions move to another one or wait).
- Tokens are kept in memory only (the cache of the current content of each file) and handed to the guest in the
  provisioning body; they never appear in a log line, a metric, an error or the store.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from agent_runner.credentials import subscriptions
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.crypto.log.platform import PlatformState
from agent_runner.model import limits, orders
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session

ATTRIBUTE = "model_operator_pool"
SUFFIX = ".token"
NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]{0,63})\.token$")
TOKEN_PREFIX = "sk-" + "ant-oat"
TOKEN_RE = re.compile(re.escape(TOKEN_PREFIX) + r"[0-9]{2}-[A-Za-z0-9_-]{16,4000}")
"""The access token of a Claude subscription (the format check of `login.setup_token.TOKEN_RE`)."""
MAX_BYTES = 4096
DEFER_S = 300.0
GRACE_S = 60.0
"""A refusal within this time after the session's gateway got a token is not held against the file: the record may
belong to a request sent with the token before (a late record of an expired, already replaced token)."""
LIMIT_S = 600.0
"""One session blocks or defers at most one file within this time (the guest is untrusted: a forged refusal cannot
take the whole pool away)."""
START_SHARE = 10.0
"""Points of a file's fullest window one session bound since the file's last reading is expected to draw before the
next reading (ADR-081 section 3: eleven sessions filled a five-hour window in about 90 minutes, roughly 9 points
each; another window rose 39 points in one hour)."""
LIVE_SHARE = 2.0
"""Points a session bound before the file's last reading is expected to draw until the next one (its start, the
expensive part, is in the figure already)."""
REFUSED = frozenset({401, 403})
LIMITED = 429
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

USABLE = "usable"
BLOCKED = "blocked"
EXHAUSTED = "exhausted"
DEFERRED = "deferred"
IGNORED = "ignored"
STATES = (USABLE, BLOCKED, EXHAUSTED, DEFERRED, IGNORED)

Identity = tuple[int, int, int, int]
"""Device, inode, modification time (ns) and size of a token file (a shared subscription: `(0, 0, version, 0)`)."""
SHARED_PREFIX = "sub-"
OPERATOR_ROLE = "operator"
FETCH_RETRY_S = 60.0
"""A shared subscription's record is fetched from the hub at most once in this time (a failed fetch, a stale token)."""
EXPIRY_MARGIN_S = 60.0
"""A shared token this close to its `expires_at` counts as expired (a request takes a while)."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


@dataclass(frozen=True)
class Use:
    """The sealed use of a shared subscription: its owner, `pool` and the organizations."""

    owner: str
    pool: bool
    orgs: frozenset[str]
    version: int


def identity_text(identity: Identity) -> str:
    return ":".join(str(part) for part in identity)


def parse_identity(text: str) -> Identity:
    first, second, third, fourth = (int(part) for part in text.split(":"))
    return first, second, third, fourth


@dataclass(frozen=True)
class Entry:
    """One `<name>.token` of the last scan: its identity and token, or the reason it is ignored."""

    identity: Identity | None
    token: str | None
    reason: str | None

    def __repr__(self) -> str:
        return f"Entry(identity={self.identity!r}, token=<redacted>, reason={self.reason!r})"


@dataclass(frozen=True)
class Summary:
    """What the metrics and `doctor` show: no token, no organization."""

    problem: str | None
    states: dict[str, int]
    sessions: dict[str, int]
    newest_age_s: float | None


def parse_token(data: bytes) -> str | None:
    """The token of a file's content (one line), or None."""
    if len(data) > MAX_BYTES:
        return None
    try:
        text = data.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return text if TOKEN_RE.fullmatch(text) else None


def _identity(info: os.stat_result) -> Identity:
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def problem_of(info: os.stat_result, uid: int) -> str | None:
    """Why an opened directory or token file must not be used (owner, rights), or None."""
    if info.st_uid != uid:
        return "owner"
    if info.st_mode & 0o077:
        return "mode"
    return None


DIRECTORY_ERRORS = {errno.ENOENT: "missing", errno.ENOTDIR: "not_directory"}


@dataclass
class Pool:
    """The operator's pool of token files of one daemon (module docstring)."""

    directory: Path | None
    orgs: frozenset[str]
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    log: Callable[[str], None] = lambda _text: None
    uid: int = field(default_factory=os.geteuid)
    files: dict[str, Entry] = field(default_factory=dict)
    problem: str | None = None
    blocked: dict[str, Identity] = field(default_factory=dict)
    deferred: dict[str, float] = field(default_factory=dict)
    last_used: dict[str, float] = field(default_factory=dict)
    bindings: dict[str, str] = field(default_factory=dict)
    """Session ID -> file name (mirror of `runner.operator_binding`)."""
    loaded: bool = False
    delivered_at: dict[str, float] = field(default_factory=dict)
    """Session ID -> time its gateway last got a token of the pool."""
    acted_at: dict[str, float] = field(default_factory=dict)
    """Session ID -> time a refusal of its requests last blocked or deferred a file."""
    acted_on: dict[str, str] = field(default_factory=dict)
    """Session ID -> the file of that last block or deferral."""
    exhausted: Callable[[str], bool] = lambda _name: False
    """The file's access is marked used up (`model.limits`; wired by `pool_for`)."""
    refuses: Callable[[str, str | None], bool] = lambda _name, _model: False
    """The file's current content refused the model ("not in the plan", `model.limits.Limits.refuses`; HOT-26)."""
    week_full: Callable[[str, str | None], float | None] = lambda _name, _model: None
    """The reset of the week of the model's family that the entry's latest reading shows used up, else None
    (`model.limits.Limits.week_until`; ADR-641 section 6, wired by `attach`)."""
    quota: dict[str, float] = field(default_factory=dict)
    """File name -> `used_percent` of its fullest window of the last reading (`model.limits.fullest`)."""
    measured: dict[str, float] = field(default_factory=dict)
    """File name -> time (`clock`) of the reading behind `quota` (`measure`)."""
    bound_at: dict[str, float] = field(default_factory=dict)
    """Session ID -> time (`clock`) of its binding; a binding loaded from the store has none (older than any reading
    of this daemon)."""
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
        return f"Pool(files={sorted(self.files)!r}, shared={sorted(self.shared)!r}, problem={self.problem!r})"

    def entries(self) -> dict[str, Entry]:
        """The token files and the shared subscriptions."""
        return {**self.files, **self.shared}

    def allowed(self, name: str, org_id: str | None) -> bool:
        """`name` may serve a session of `org_id`: a file when the organization may use the pool (`allows`), a shared
        subscription when the hub releases it for the organization and its sealed use allows the organization as well
        (module docstring)."""
        use = self.uses.get(name)
        if use is None:
            return name in self.files and self.allows(org_id)
        return self._listed(name, org_id) and self._sealed(use, org_id)

    def former(self, name: str, org_id: str | None) -> bool:
        """A session of `org_id` already running on `name` may stay on it by the former rules: the list names it in a
        row without valid `orgs` (`unknown`, a hub before ADR-788) and its sealed use allows the organization. Never a
        choice for a new session (`allowed`)."""
        use = self.uses.get(name)
        return name in self.unknown and use is not None and self._sealed(use, org_id)

    def _listed(self, name: str, org_id: str | None) -> bool:
        """The hub's list releases the shared entry for the organization (ADR-788)."""
        return self.released is not None and org_id in self.released.get(name, frozenset())

    def _sealed(self, use: Use, org_id: str | None) -> bool:
        """The sealed use allows the organization (ADR-090 section 3); never a session without one (`allows`)."""
        if org_id in use.orgs:
            return True
        state = self.platform()
        # the sealed use's pool by the rule of the token files (`allows`); which organizations the pool may serve at
        # all is the hub's: its row names only organizations the platform log grants (`_listed`, ADR-788 section 2 c)
        return use.pool and state is not None and state.has_role(use.owner, OPERATOR_ROLE) and self.allows(org_id)

    def ended(self, name: str, org_id: str | None) -> bool:
        """The shared entry `name` is no longer released for a session of `org_id` (ADR-788 section 4): the hub's list,
        once read, does not release it for the organization, or its sealed use no longer allows it. A token file, an
        entry that is still released but cannot be opened right now (a failed fetch, an expired token), an entry the
        list names without valid `orgs` (`unknown`), an entry a list with an unreadable row does not name (`partial`)
        and a pool that has read no list yet are never ended: their sessions keep the existing rules."""
        if not name.startswith(SHARED_PREFIX) or self.released is None or name in self.unknown or self.unsettled(name):
            return False
        if not self._listed(name, org_id):
            return True
        use = self.uses.get(name)
        return use is not None and not self._sealed(use, org_id)

    def unsettled(self, name: str) -> bool:
        """The shared entry `name` is not named by a list that held a row the runner cannot read (`partial`): it may be
        that row, so neither its end nor its revocation is known - its sessions keep what they hold."""
        listed = self.released is not None and name in self.released
        return name.startswith(SHARED_PREFIX) and self.partial and not listed

    def serves(self, org_id: str | None) -> bool:
        """The organization may use the files or a shared subscription of the pool."""
        return self.allows(org_id) or any(self.allowed(name, org_id) for name in self.shared)

    def allows(self, org_id: str | None) -> bool:
        """The organization may use the pool: by its latest `org_operator_subscriptions` in the verified platform log,
        and without one by the environment list (ADR-079 section 3)."""
        if org_id is None:
            return False
        state = self.platform()
        if state is not None and org_id in state.operator_subscriptions:
            return state.operator_subscribed(org_id)
        return org_id in self.orgs

    def note(self, key: str, value: object, text: str) -> None:
        """Log `text` when `key` changes to `value` (one line per change, not per scan)."""
        if self.reported.get(key) != value:
            self.reported[key] = value
            if value is not None:
                self.log(f"runner.model {text}")

    # -- files -------------------------------------------------------------------------------------------------------

    def scan(self) -> None:
        """Read the directory again (module docstring); without a directory there are no files."""
        if self.directory is None:
            self.files = {}
            known = self.shared
            self.blocked = {n: i for n, i in self.blocked.items() if n in known and known[n].identity == i}
            self.deferred = {n: until for n, until in self.deferred.items() if n in known and until > self.clock()}
            return
        try:
            descriptor = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as exc:
            link = self.directory.is_symlink()  # macOS answers ENOTDIR for O_DIRECTORY | O_NOFOLLOW on a link
            self._unusable("symlink" if link else DIRECTORY_ERRORS.get(exc.errno or 0, "unreadable"))
            return
        try:
            problem = problem_of(os.fstat(descriptor), self.uid)
            if problem is not None:
                self._unusable(problem)
                return
            found: dict[str, Entry] = {}
            for entry in sorted(os.listdir(descriptor)):
                match = NAME_RE.fullmatch(entry)
                if match is not None and not match.group(1).startswith(SHARED_PREFIX):
                    found[match.group(1)] = self._entry(descriptor, entry, self.files.get(match.group(1)))
        finally:
            os.close(descriptor)
        self.problem = None
        self.note("dir", None, "")
        self.files = found
        for name in [*self.reported]:
            if name.startswith("file:") and name[5:] not in found:
                del self.reported[name]
        for name, item in found.items():
            self.note(f"file:{name}", item.reason, f"operator_file_ignored file={name} reason={item.reason}")
        now = self.clock()
        known = {**found, **self.shared}
        self.blocked = {n: i for n, i in self.blocked.items() if n in known and known[n].identity == i}
        self.deferred = {n: until for n, until in self.deferred.items() if n in known and until > now}

    def _unusable(self, problem: str) -> None:
        self.problem = problem
        self.files = {}
        self.note("dir", problem, f"operator_dir_unusable reason={problem}")

    def _entry(self, directory: int, entry: str, cached: Entry | None) -> Entry:
        try:
            descriptor = os.open(entry, FLAGS, dir_fd=directory)
        except OSError as exc:
            return Entry(None, None, "symlink" if exc.errno == errno.ELOOP else "unreadable")
        try:
            info = os.fstat(descriptor)
            identity = _identity(info)
            problem = "not_regular" if not stat.S_ISREG(info.st_mode) else problem_of(info, self.uid)
            if problem is not None:
                return Entry(identity, None, problem)
            if cached is not None and cached.identity == identity and cached.reason is None:
                return cached
            data = os.read(descriptor, MAX_BYTES + 1)
        finally:
            os.close(descriptor)
        token = parse_token(data)
        return Entry(identity, token, None if token is not None else "format")

    def state(self, name: str) -> str:
        entry = self.entries().get(name)
        if entry is None or entry.token is None:
            return IGNORED
        if self.blocked.get(name) == entry.identity:
            return BLOCKED
        if self.exhausted(name):
            return EXHAUSTED
        if self.deferred.get(name, 0.0) > self.clock():
            return DEFERRED
        return USABLE

    def current(self, name: str) -> tuple[str, Identity] | None:
        """The current token of a file a session may stay on (usable, or deferred by a `429`), else None."""
        entry = self.entries().get(name)
        if self.state(name) not in (USABLE, DEFERRED):
            return None
        assert entry is not None
        assert entry.token is not None
        assert entry.identity is not None
        return entry.token, entry.identity

    def choose(
        self, exclude: Iterable[str] = (), org_id: str | None = None, model: str | None = None, week: str | None = None
    ) -> str | None:
        """The usable entry for a new binding of a session of `org_id` (module docstring), or None; without an
        organization the token files only (their organizations were checked by the caller). With `model` an entry
        that refused that model is left out (HOT-26); with `week` (a required model, ADR-641 section 6) an entry whose
        week of that model's family is used up (`week_full`)."""
        skipped = set(exclude)
        usable = [
            name
            for name in self.entries()
            if name not in skipped
            and self.state(name) == USABLE
            and (name in self.files if org_id is None else self.allowed(name, org_id))
            and not self.refuses(name, model)
            and self.week_full(name, week) is None
        ]
        if not usable:
            return None
        counts = Counter(self.bindings.values())
        base = self.base(usable)

        def order(name: str) -> tuple[float, int, float, str]:
            return (self.load(name, base), counts[name], self.last_used.get(name, float("-inf")), name)

        return min(usable, key=order)

    def skipped(self, org_id: str | None = None, model: str | None = None, week: str | None = None) -> dict[str, str]:
        """Why each entry is no choice of `choose` for a session of `org_id` on `model`: `not_allowed`, its state
        (`exhausted`, `blocked`, `deferred`, `ignored`), `refuses_model` (HOT-26) or `model_week` (the week of the
        required model `week` used up, ADR-641 section 6); the usable ones are left out."""
        found: dict[str, str] = {}
        for name in self.entries():
            state = self.state(name)
            if not (name in self.files if org_id is None else self.allowed(name, org_id)):
                found[name] = "not_allowed"
            elif state != USABLE:
                found[name] = state
            elif self.refuses(name, model):
                found[name] = "refuses_model"
            elif self.week_full(name, week) is not None:
                found[name] = "model_week"
        return found

    def base(self, names: Iterable[str]) -> float:
        """The `used_percent` an entry without a reading counts with: the mean of the known ones among `names`, 0.0
        without any (module docstring)."""
        known = [self.quota[name] for name in names if name in self.quota]
        return sum(known) / len(known) if known else 0.0

    def load(self, name: str, base: float | None = None) -> float:
        """The estimated load of an entry for the choice (module docstring); without a reading of its own the entry
        starts from `base` (by default that of the usable entries)."""
        used = self.quota.get(name)
        if used is None:
            used = self.base(n for n in self.entries() if self.state(n) == USABLE) if base is None else base
        since = self.measured.get(name, float("-inf"))
        fresh = live = 0
        for session_id, bound in self.bindings.items():
            if bound != name:
                continue
            if self.bound_at.get(session_id, float("-inf")) > since:
                fresh += 1
            else:
                live += 1
        return used + START_SHARE * fresh + LIVE_SHARE * live

    def measure(self, name: str, used: float | None) -> None:
        """A quota reading of `name`: the `used_percent` of its fullest window, None when not readable; the bindings
        made until now are in the figure from here on."""
        if used is None:
            self.quota.pop(name, None)
            self.measured.pop(name, None)
        else:
            self.quota[name] = used
            self.measured[name] = self.clock()

    # -- refusals ----------------------------------------------------------------------------------------------------

    def observe(self, name: str, status: object, provisioned: Identity | None, session_id: str) -> bool:
        """The upstream answered a request of `session_id`, bound to `name`, with `status`; `provisioned` is the
        identity of the content that session's gateway holds (module docstring: refusals). True when a `429` is held
        against the file (it counts towards the file's streak)."""
        now = self.clock()
        self.last_used[name] = now
        if isinstance(status, bool) or not isinstance(status, int) or (status not in REFUSED and status != LIMITED):
            return False
        if now - self.delivered_at.get(session_id, float("-inf")) < GRACE_S:
            return False
        last = self.acted_at.get(session_id)
        acting = last is not None and now - last < LIMIT_S
        repeated = acting and status == LIMITED and self.acted_on.get(session_id) == name
        if acting and not repeated:
            self.note(f"limited:{session_id}", last, f"operator_refusal_ignored session_id={session_id} file={name}")
            return False
        self.scan()
        entry = self.entries().get(name)
        if entry is None or entry.identity is None:
            return False
        if status == LIMITED:
            if not repeated:
                self.deferred[name] = now + DEFER_S
                self.acted_at[session_id] = now
                self.acted_on[session_id] = name
                self.log(
                    f"runner.model operator_file_deferred file={name} seconds={int(DEFER_S)} session_id={session_id}"
                )
            return True
        if entry.identity == provisioned:
            self.blocked[name] = entry.identity
            self.acted_at[session_id] = now
            self.acted_on[session_id] = name
            self.log(f"runner.model operator_file_blocked file={name} status={status} session_id={session_id}")
        return False

    # -- summary -----------------------------------------------------------------------------------------------------

    def summary(self) -> Summary:
        states = dict.fromkeys(STATES, 0)
        for name in self.files:
            states[self.state(name)] += 1
        sessions = Counter({name: 0 for name in self.files if self.files[name].token is not None})
        sessions.update(self.bindings.values())
        stamps = [entry.identity[2] for entry in self.files.values() if entry.identity is not None]
        newest = None if not stamps else max(self.wall() - max(stamps) / 1e9, 0.0)
        return Summary(problem=self.problem, states=states, sessions=dict(sessions), newest_age_s=newest)


def configured(config: Any) -> tuple[Path, frozenset[str]] | None:
    """The directory and the environment's organizations of a configuration with the pool on (a directory), else
    None."""
    directory = getattr(config, "operator_subscription_dir", None)
    if not isinstance(directory, Path):
        return None
    return directory, frozenset(getattr(config, "operator_subscription_orgs", None) or ())


def platform_of(context: Any) -> Callable[[], PlatformState | None]:
    """The verified platform state of the daemon's book (`orgs.book`); always None for a context without identity."""
    if getattr(context, "identity", None) is None:
        return lambda: None
    return lambda: book_for(context).platform_state


def pool_for(context: Any) -> Pool | None:
    """The pool of a daemon context, built at first use; None when it is not configured."""
    if context is None:
        return None
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Pool):
        return found
    settings = configured(getattr(context, "config", None))
    if settings is None:
        return None

    def log(text: str) -> None:
        context.log.write(text + "\n")
        context.log.flush()

    created = Pool(directory=settings[0], orgs=settings[1], log=log, platform=platform_of(context))
    attach(context, created)
    setattr(context, ATTRIBUTE, created)
    return created


def attach(context: Any, pool: Pool) -> None:
    """Wire the pool to the daemon's limits (`model.limits`): a file marked used up is `exhausted`."""
    found = limits.limits_for(context)
    pool.exhausted = lambda name: found.active(limits.operator_key(name)) is not None

    def refuses(name: str, model: str | None) -> bool:
        entry = pool.entries().get(name)
        identity = None if entry is None or entry.identity is None else identity_text(entry.identity)
        return found.refuses(limits.operator_key(name), model, identity)

    pool.refuses = refuses
    pool.week_full = lambda name, model: found.week_until(limits.operator_key(name), model)


# -- bindings (`runner.operator_binding`) ------------------------------------------------------------------------------


async def load(context: Any, pool: Pool, conn: Any = None) -> None:
    """The bindings and the persisted blocks of the store, once per daemon; on `conn` when the caller holds one
    (`limits.on`)."""
    if pool.loaded:
        return
    async with limits.on(context, conn) as db:
        cursor = await db.execute("SELECT session_id::text, file_name FROM runner.operator_binding")
        rows = await cursor.fetchall()
    pool.bindings.update({row[0]: row[1] for row in rows})
    found = await limits.load(context, conn)
    for name, identity in found.blocks().items():
        pool.blocked.setdefault(name, parse_identity(identity))
    pool.loaded = True


async def keep_blocks(context: Any, pool: Pool, conn: Any = None) -> None:
    """Persist the pool's blocks (`runner.access_limit`): new ones are written, ended ones (a renewed or removed
    file, `scan`) are deleted."""
    found = await limits.load(context, conn)
    stored = found.blocks()
    for name, identity in pool.blocked.items():
        text = identity_text(identity)
        if stored.get(name) != text:
            limit = limits.Limit(
                key=limits.operator_key(name),
                kind=limits.BLOCKED,
                until=None,
                readable=False,
                limited_at=found.wall(),
                identity=text,
            )
            await limits.mark(context, limit, conn)
    await limits.release(context, [limits.operator_key(name) for name in stored if name not in pool.blocked], conn)


async def bound(context: Any, session_id: str, conn: Any = None) -> str | None:
    """The file `session_id` is bound to; None when the pool is off or the session is not bound. The pool is that of
    `ensure`: after a restart one made of shared subscriptions only exists before its first choice as well, so the
    binding of a session still running on it is seen."""
    pool = ensure(context)
    if pool is None:
        return None
    await load(context, pool, conn)
    return pool.bindings.get(session_id)


async def bind(context: Any, pool: Pool, session_id: str, name: str) -> None:
    await load(context, pool)
    pool.bindings[session_id] = name  # before the store's round trip: a concurrent start sees it
    pool.last_used[name] = pool.delivered_at[session_id] = pool.bound_at[session_id] = pool.clock()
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
        # a session on the pool moved to another entry in place: the access key its next resolution checks is the new
        # entry's (`model.access.stored_access`; a resolution writes label and key itself)
        await conn.execute(
            "UPDATE runner.session SET model_key = %s WHERE id = %s AND model_label = 'operator'",
            (limits.operator_key(name), session_id),
        )


def delivered(context: Any, session_id: str) -> None:
    """The gateway of a bound session got the current content of its file (starts the grace time)."""
    pool = pool_for(context)
    assert pool is not None  # only a provisioning from the pool is reported
    pool.delivered_at[session_id] = pool.clock()


async def unbind(context: Any, session_id: str) -> None:
    """The session no longer uses the pool (a resume chose another access)."""
    pool = pool_for(context)
    if pool is None:
        return
    await load(context, pool)
    pool.bound_at.pop(session_id, None)
    if pool.bindings.pop(session_id, None) is None:
        return
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.operator_binding WHERE session_id = %s", (session_id,))


async def prune(context: Any, keep: set[str]) -> None:
    """Drop the bindings of sessions that are no longer live (they count no more for the choice)."""
    pool = pool_for(context)
    if pool is None:
        return
    await load(context, pool)
    await keep_blocks(context, pool)
    gone = [sid for sid in pool.bindings if sid not in keep]
    if not gone:
        return
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.operator_binding WHERE session_id = ANY(%s::uuid[])", (gone,))
    for sid in gone:
        del pool.bindings[sid]
        pool.reported.pop(f"exhausted:{sid}", None)
        pool.reported.pop(f"limited:{sid}", None)
        pool.delivered_at.pop(sid, None)
        pool.bound_at.pop(sid, None)
        pool.acted_at.pop(sid, None)
        pool.acted_on.pop(sid, None)


async def observed(
    context: Any, session_id: str, status: object, provisioned: Identity | None, conn: Any = None
) -> tuple[str, bool] | None:
    """The gateway's `usage` record of a request of `session_id` (module docstring: refusals): the file the session
    is bound to and whether a `429` counts towards its streak; None when the session is not bound. `conn`: the journal
    consumer's connection, so the bindings and blocks never need a second one (review of HOT-42)."""
    name = await bound(context, session_id, conn)
    if name is None:
        return None
    pool = pool_for(context)
    assert pool is not None
    blocked = dict(pool.blocked)
    counts = pool.observe(name, status, provisioned, session_id)
    if pool.blocked != blocked:
        await keep_blocks(context, pool, conn)
    return name, counts


async def pick(
    context: Any, org_id: str, model: str | None = None, week: str | None = None
) -> tuple[str, str, Identity] | None:
    """A usable entry for a new session of `org_id` on `model`: `(name, token, identity)`; None when the organization
    may use neither the files nor a shared subscription, or none is usable (an entry that refused the model is
    none; with `week`, a required model, neither is one whose week of that model is used up, ADR-641 section 6)."""
    pool = await refreshed(context)
    if pool is None or not pool.serves(org_id):
        return None
    name = pool.choose(org_id=org_id, model=model, week=week)
    if name is None:
        # every entry with the reason it is no choice, so a wait on a used-up entry explains itself in the log
        why = ",".join(f"{entry}:{reason}" for entry, reason in sorted(pool.skipped(org_id, model, week).items()))
        pool.log(f"runner.model operator_pool_empty problem={pool.problem or 'none'}{f' skipped={why}' if why else ''}")
        return None
    current = pool.current(name)
    assert current is not None
    return name, *current


async def peek(context: Any, org_id: str, model: str | None = None, week: str | None = None) -> str | None:
    """The entry `pick` would take for a session of `org_id` on `model` (with `week`: a required model) now, without
    binding or logging (ADR-081: what a resume would get)."""
    pool = await refreshed(context)
    if pool is None or not pool.serves(org_id):
        return None
    return pool.choose(org_id=org_id, model=model, week=week)


STARTABLE = frozenset({EXHAUSTED, USABLE, DEFERRED})
"""The states of an entry whose week of a required model counts (`used_up`, `held`): its token is current and not
blocked."""


def used_up(context: Any, org_id: str, model: str | None = None, week: str | None = None) -> list[tuple[float, str]]:
    """`(release time, name)` of the used-up entries of the pool for a session of `org_id` on `model`, earliest first;
    empty when the organization may use none of them (ADR-081 section 3: the pool's step waits for the earliest
    release; an entry that refused the model is no release, HOT-26). With `week` (a required model, ADR-641 section 6)
    an entry whose week of that model's family is used up is used up as well, until that week's reset (an exhausted
    one until the later of both)."""
    pool = pool_for(context)
    if pool is None:
        return []
    found = limits.limits_for(context)
    released: list[tuple[float, str]] = []
    for name in pool.entries():
        if not pool.allowed(name, org_id) or pool.refuses(name, model):
            continue
        state = pool.state(name)
        limit = found.active(limits.operator_key(name))
        whole = limit.until if state == EXHAUSTED and limit is not None else None
        weekly = pool.week_full(name, week) if state in STARTABLE else None
        if state == EXHAUSTED and whole is not None:
            released.append((max(whole, weekly or whole), name))
        elif state != EXHAUSTED and weekly is not None:
            released.append((weekly, name))
    return sorted(released)


def held(context: Any, name: str, week: str | None = None) -> tuple[str, Identity] | None:
    """The token and identity of a used-up entry a waiting session starts on (ADR-081 section 3; with `week`, a
    required model, also a usable or deferred one whose week of that model is used up, ADR-641 section 6), else
    None."""
    pool = pool_for(context)
    entry = None if pool is None else pool.entries().get(name)
    if pool is None or entry is None:
        return None
    state = pool.state(name)
    if state != EXHAUSTED and (state not in STARTABLE or pool.week_full(name, week) is None):
        return None
    assert entry.token is not None
    assert entry.identity is not None
    return entry.token, entry.identity


# -- shared subscriptions (KOR-69, ADR-090 section 3) ------------------------------------------------------------


def _org_ids(value: object) -> frozenset[str] | None:
    if not isinstance(value, list) or not all(isinstance(org, str) and _UUID_RE.fullmatch(org) for org in value):
        return None
    return frozenset(value)


def _shared_rows(desired: Mapping[str, Any] | None) -> list[Any] | None:
    section = None if desired is None else desired.get("subscriptions")
    rows = section.get("shared") if isinstance(section, Mapping) else None
    return rows if isinstance(rows, list) else None


def listed_shared(desired: Mapping[str, Any] | None) -> list[tuple[str, str, frozenset[str] | None]] | None:
    """`(record ID, owner, organizations)` of `subscriptions.shared` of the desired state, None when the desired state
    has no such list. Malformed rows are left out (`Pool.partial`); a row without valid `orgs` (a hub before ADR-788)
    has None for them: the runner never widens a release to organizations the hub did not name (`refresh_shared`)."""
    rows = _shared_rows(desired)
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


def ensure(context: Any) -> Pool | None:
    """The pool of the daemon; one without the directory is made once the desired state lists a shared
    subscription (module docstring)."""
    found = pool_for(context)
    if found is not None or context is None or getattr(context, "identity", None) is None:
        return found
    if not listed_shared(_desired(context)):
        return None

    def log(text: str) -> None:
        context.log.write(text + "\n")
        context.log.flush()

    created = Pool(directory=None, orgs=frozenset(), log=log, platform=platform_of(context))
    attach(context, created)
    setattr(context, ATTRIBUTE, created)
    return created


def _use(owner: str, version: int, value: object) -> Use | None:
    if not isinstance(value, Mapping) or not isinstance(value.get("pool"), bool):
        return None
    orgs = _org_ids(value.get("orgs"))
    if orgs is None:
        return None
    return Use(owner=owner, pool=value["pool"], orgs=orgs, version=version)


def _stale(pool: Pool, name: str) -> bool:
    """The entry's token cannot be good any more: its expiry passed (with `EXPIRY_MARGIN_S`) or the provider refused
    the content the pool holds (`401`/`403` block). A renewal at the hub then has a newer record (HOT-26)."""
    expiry = pool.expires.get(name)
    expired = expiry is not None and pool.wall() >= expiry - EXPIRY_MARGIN_S
    entry = pool.shared.get(name)
    refused = entry is not None and pool.blocked.get(name) == entry.identity
    return expired or refused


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


async def _shared_entry(context: Any, pool: Pool, record_id: str, owner: str) -> bool:
    """Read one listed shared subscription into the pool; True when it is an entry now. A token that expired or was
    refused is never handed out again from the device's copy: the record is fetched from the hub first (a renewal on
    another device whose hint this device missed, HOT-26); while the hub has nothing newer the entry stays out (an
    expired token) or blocked (a refused one)."""
    name = SHARED_PREFIX + record_id
    async with store_session(context.pool) as conn:
        found = await subscriptions.cached(conn, record_id)
    if found is None:
        found = await _fetch(context, pool, record_id, stale=False)
    elif _stale(pool, name):
        found = await _fetch(context, pool, record_id, stale=True) or found
    if found is None or found.owner != owner or found.primary:
        return False
    known = pool.uses.get(name)
    if known is not None and known.version == found.version and name in pool.shared:
        # the same version is not opened again, but its author is checked again: one a new pairing replaced or the
        # person revoked since is no writer any more, and the entry leaves the pool (ADR-082 section 9.14)
        try:
            await subscriptions.verify(context, record_id, owner, found.record)
        except RecordRefused:
            pool.note(f"shared:{record_id}", "invalid", f"shared_unusable id={record_id} reason=invalid")
            return False
        return not _expired(pool, name)
    try:
        async with subscriptions.opened(context, found) as body:
            token, use = parse_token(str(body.get("token", "")).encode()), _use(owner, found.version, body.get("use"))
            expiry = _expiry(body.get("expires_at"))
    except CredentialUnavailable as exc:
        pool.note(f"shared:{record_id}", exc.reason, f"shared_unusable id={record_id} reason={exc.reason}")
        return False
    if token is None or use is None:
        pool.note(f"shared:{record_id}", "unused", f"shared_unusable id={record_id} reason=unused")
        return False
    pool.shared[name] = Entry((0, 0, found.version, 0), token, None)
    pool.uses[name] = use
    if expiry is None:
        pool.expires.pop(name, None)
    else:
        pool.expires[name] = expiry
    pool.reported.pop(f"shared:{record_id}", None)
    return not _expired(pool, name)


def _expired(pool: Pool, name: str) -> bool:
    """The entry's token expired and the hub had nothing newer: no entry (logged once per expiry)."""
    expiry = pool.expires.get(name)
    if expiry is None or pool.wall() < expiry - EXPIRY_MARGIN_S:
        return False
    pool.note(f"expired:{name}", expiry, f"shared_unusable id={name[len(SHARED_PREFIX) :]} reason=expired")
    return True


async def refresh_shared(context: Any, pool: Pool) -> None:
    """The shared subscriptions of the desired state as entries of the pool, with the organizations the hub releases
    each for (`Pool.released`; module docstring). Towards a hub that decides the model access (`orders.obeys`) only
    the records an access order of this device names are opened (`orders.records`, ADR-090 section 3 as amended by
    ADR-818 section 5): a listed record nobody is ordered onto is no entry and its record is never opened."""
    desired = _desired(context)
    found = listed_shared(desired)
    listed = found or []
    released = {SHARED_PREFIX + record: orgs for record, _owner, orgs in listed if orgs is not None}
    pool.released = None if found is None else released
    # a row left out as unreadable may be the one of a running session: no known end for what the list does not name
    pool.partial = len(listed) < len(_shared_rows(desired) or [])
    # a row without `orgs` releases nothing for a new session (`allowed`), but its entry is read, so a session already
    # running on it keeps the former rules (`former`) and has no known end (`ended`)
    pool.unknown = frozenset(SHARED_PREFIX + record for record, _owner, orgs in listed if orgs is None)
    # towards a hub that decides the model access only the ordered records are opened (ADR-818 section 5)
    ordered = orders.records(context, desired) if orders.obeys(desired) else None
    kept = {
        SHARED_PREFIX + record_id
        for record_id, owner, _orgs in listed
        if (ordered is None or record_id in ordered) and await _shared_entry(context, pool, record_id, owner)
    }
    for name in [name for name in pool.shared if name not in kept]:
        del pool.shared[name]
        pool.uses.pop(name, None)


async def refreshed(context: Any) -> Pool | None:
    """The pool (`ensure`) with its bindings and blocks loaded, the directory scanned and the shared subscriptions
    read again."""
    pool = ensure(context)
    if pool is None:
        return None
    await load(context, pool)
    await refresh_shared(context, pool)
    pool.scan()
    return pool
